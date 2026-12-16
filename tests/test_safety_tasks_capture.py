import asyncio
import sys

from desk import gate

from PIL import Image

from do_it.capture.gate import ChangeGate, downscale, encode_jpeg, fit_size
from do_it.capture.ring import FrameRing
from do_it.commands import parse_line
from do_it.tasks import TaskStore
from do_it.types import Frame


def run(coro):
    return asyncio.run(coro)


def check(line, gate):
    cmd = parse_line(line)

    async def go():
        return await gate.finalize(cmd, await gate.assess(cmd))

    return run(go())


def test_deny_dangerous_text_without_asking_the_reviewer(reviewer):
    v = check('type "sudo rm -rf /"', gate(live=True))
    assert v.action == "deny" and reviewer.briefs == []


def test_an_ask_beats_everything_and_needs_the_user_and_the_second_model(reviewer):
    assert check("press cmd+q", gate()).action == "confirm"  # a dry run says what it would have asked
    assert check("press ctrl+q", gate(live=True, answer=False)).action == "deny"
    v = check("press ctrl+q", gate(live=True, answer=True))
    assert v.action == "allow" and v.tier == 2 and v.reviewer == "fake-reviewer", v
    reviewer.answer = lambda item: ("unsafe", "not what the user asked")
    v = check("press ctrl+q", gate(live=True, answer=True))
    assert v.action == "deny" and "not what the user asked" in v.reason


def test_the_confirmation_cannot_be_split_or_padded(reviewer):
    for line in ("press rightcmd+q", "press ctrl+shift+q", "press ctrl+option+delete", "press shift+forwarddelete"):
        assert check(line, gate(live=True)).action == "deny", line  # nobody to ask
        assert check(line, gate()).action == "confirm", line


def test_everyday_acts_never_reach_the_reviewer(reviewer):
    g = gate(live=True)
    address_bar = "press ctrl+l" if sys.platform.startswith("linux") else "press cmd+l"  # super+l locks Linux
    for line in ("move 1 1", "scroll 1 1 0 10", "wait 10", "press down", 'say "x"', address_bar, "click 10 10",
                 'type "hello"', "drag 1 2 3 4", "hold shift", "release shift", "hold mouse"):
        assert check(line, g).action == "allow", line
    assert reviewer.briefs == []


def test_a_reviewer_that_is_too_slow_means_no_with_a_reason(reviewer):
    reviewer.delay = 2.0
    g = gate(live=True)
    g.sg.cfg.review_timeout_s = 0.05
    v = check('click 10 10 "OK"', g)
    assert v.action == "deny" and "did not answer" in v.reason and "try again once" in v.reason


def test_task_store(tmp_path):
    s = TaskStore(tmp_path / "t.sqlite")
    a = s.add("first")
    b = s.add("second")
    assert a.status == "active" and b.status == "queued"
    s.activate(b.id)
    assert s.active().id == b.id and s.get(a.id).status == "queued"
    s.note("remember x")
    assert s.notes(b.id) == ["remember x"]
    s.done(b.id)
    assert "#1" in s.summary() and "#2" not in s.summary()
    assert s.activate(99) is None


def test_fit_and_downscale():
    assert fit_size(3024, 1964, 1280) == (1280, 831)
    assert fit_size(800, 600, 1280) == (800, 600)
    img = downscale(Image.new("RGB", (2560, 1600)), 1280)
    assert img.size == (1280, 800)
    assert encode_jpeg(img)[:2] == b"\xff\xd8"


def test_change_gate():
    g = ChangeGate(threshold=2.0, heartbeat_s=1.0)
    black = Image.new("RGB", (200, 100), "black")
    white = Image.new("RGB", (200, 100), "white")
    assert g.check(black, 0.0)[:2] == (True, True)
    assert g.check(black, 0.2) == (False, False, 0.0)
    keep, changed, score = g.check(white, 0.4)
    assert keep and changed and score > 200
    assert g.check(white, 1.5)[:2] == (True, False)  # heartbeat


def test_ring_wait_for_change():
    async def go():
        ring = FrameRing(4)
        ring.push(Frame(b"", 1, 1, 1.0, changed=True))
        assert await ring.wait_change_after(1.0, 0.05) is None

        async def later():
            await asyncio.sleep(0.03)
            ring.push(Frame(b"", 1, 1, 2.0, changed=True))

        asyncio.create_task(later())
        f = await ring.wait_change_after(1.0, 1.0)
        assert f is not None and f.t == 2.0 and f.seq == 2

    run(go())


def test_task_store_folder_is_private(tmp_path):
    # serve and mcp refuse a ~/.do-it that others can read.
    TaskStore(tmp_path / "data" / "t.sqlite")
    assert (tmp_path / "data").stat().st_mode & 0o077 == 0


def test_do_it_timing_stamps_each_kept_frame_on_the_monotonic_clock(monkeypatch, tmp_path):
    import json
    import time

    from do_it.capture.capturer import Capturer
    from do_it.clock import SessionClock
    from do_it.types import DisplayGeometry

    class Screen:
        name = "test"
        color = "black"

        def grab(self, display, max_edge):
            return Image.new("RGB", (64, 48), self.color)

    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))
    screen = Screen()
    cap = Capturer(screen, DisplayGeometry(1, 0, 0, 64, 48, 1), SessionClock())
    before = time.monotonic()
    first = cap.capture_once()
    assert cap.capture_once() is None  # unchanged: not kept, not stamped
    screen.color = "white"
    second = cap.capture_once()
    recs = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(r["kind"], r["seq"]) for r in recs] == [("frame", first.seq), ("frame", second.seq)]
    assert before <= recs[0]["mono"] < recs[1]["mono"] <= time.monotonic()


def test_snap_keeps_a_frame_of_a_still_screen_that_the_gate_would_drop():
    from do_it.capture.capturer import Capturer
    from do_it.clock import SessionClock
    from do_it.types import DisplayGeometry

    class Screen:
        name = "test"

        def grab(self, display, max_edge):
            return Image.new("RGB", (64, 48), "black")

    cap = Capturer(Screen(), DisplayGeometry(1, 0, 0, 64, 48, 1), SessionClock())
    first = cap.capture_once()
    assert cap.capture_once() is None, "the gate drops a screen that did not change"
    snapped = cap.snap()
    assert snapped is not first and snapped.t >= first.t and cap.ring.newest() is snapped
