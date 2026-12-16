import asyncio
import contextlib
import dataclasses
import io
import json
import time

import pytest
from PIL import Image
from stage import BLUE, GREY, RED, H, Stage, W, wait_for
from test_server import QuietUser, linux_only

from do_it.capture.capturer import Capturer
from do_it.config import Config
from do_it.control import Cause, Expire, Interrupt, Phase, Source
from do_it.linux.guard import Desk, Guard, Window
from do_it.mcp import Bridge, build
from do_it.server.session import Session
from do_it.types import DisplayGeometry

DISPLAY = DisplayGeometry(1, 0, 0, W * 1.5, H * 1.5, 1)
GAME = Window(("game",), 0, 0, W * 1.5, H * 1.5, "0x1", "A game")
SPOTS = [(40, 40), (300, 60), (520, 300), (80, 280)]
LINE = "reflex click like 70 70 fastest for 30s"

pytestmark = linux_only


class FeedBackend:
    name = "stage"

    def __init__(self, feed):
        self.feed = feed

    def grab(self, display, max_edge):
        return self.feed.latest().image()


class Rig(Stage):
    def __init__(self, app=False, windows=(GAME,)):
        super().__init__([(*SPOTS[0], 60, 60, BLUE)])
        self.windows = list(windows)
        self.hits = self.misses = 0
        self.hand.on_click = self.clicked
        s = self.session = Session(Config(provider="fake", decider="fake"), drive=True, app=app)
        s.input, s.monitor = self.hand, QuietUser()
        s.port.use(self.hand, Guard(["org.kde.konsole"], desk=self.desk))
        s.capture = Capturer(FeedBackend(self.feed), DISPLAY, s.clock, s.ring).start()

    def desk(self):
        top = self.windows[-1]
        return Desk(top.names, tuple(self.windows), focus=top)

    def clicked(self, x, y):
        a, b = self.things[0][:2]
        if not (a <= x < a + 60 and b <= y < b + 60):
            self.misses += 1
            return
        self.hits += 1
        self.things = [(*SPOTS[self.hits % len(SPOTS)], 60, 60, BLUE)]


@contextlib.asynccontextmanager
async def rig(**kw):
    r = Rig(**kw)
    try:
        yield r, r.session
    finally:
        r._stop.set()
        await r.session.close()


def run(test):
    asyncio.run(test())


async def until(cond, what, timeout=3.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, what
        await asyncio.sleep(0.005)


def test_one_act_line_becomes_many_clicks_and_no_model_turn():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=["reflex click like 70 70 fastest 12 times for 30s"])
            assert "ok" in out[0]
            seen = await s.call("observe", settle=True)
            assert seen["reflex"]["ended"] == "it acted 12 times" and seen["reflex"]["actions"] == r.hits == 12
            assert r.misses == 0 and s.authority.state.phase is Phase.LISTENING
            assert "reflex" not in await s.call("observe")
    run(go)


def test_the_order_is_read_in_any_case_as_the_parser_does():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=["REFLEX Click like 70 70 fastest 1 times for 5s"])
            await until(lambda: not s.ordering(), "still running")
            assert r.hits == 1
    run(go)


def test_with_no_request_open_no_order_starts():
    async def go():
        async with rig(app=True) as (r, s):
            await s.call("observe")
            with pytest.raises(ValueError, match="no request"):
                await s.call("act", lines=[LINE])
            await asyncio.sleep(0.2)
            assert r.hand.posted == [] and not s.ordering()
    run(go)


def test_the_order_ends_with_the_request_it_served():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            await s.call("act", lines=[LINE])
            await until(lambda: r.hits > 2, "never clicked")
            s.end_request()
            seen = len(r.hand.posted)
            await until(lambda: not s.ordering(), "still running")
            assert len(r.hand.posted) <= seen and s.authority.state.phase is Phase.IDLE
    run(go)


def test_the_request_may_end_while_the_model_is_being_told_how_the_order_went():
    class Forgetful(Session):
        reads = 0

        @property
        def reflex(self):
            self.reads += 1
            return self._reflex if self.reads == 1 else None

        @reflex.setter
        def reflex(self, value):
            self._reflex = value

    class Order:
        cancelled = None

        def cancel(self, why):
            self.cancelled = why

    s = Forgetful(Config(provider="fake", decider="fake"))
    s.reflex = order = Order()
    s.reads = 0
    s.end_request()
    assert order.cancelled


def test_the_session_holds_the_order_before_its_thread_can_run(monkeypatch):
    from do_it.reflex.run import Running

    start = Running.start
    held = []

    def watching(self):
        held.append(s.reflex is self)
        return start(self)

    monkeypatch.setattr(Running, "start", watching)

    async def go():
        nonlocal s
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest 1 times for 5s"])
            await until(lambda: not s.ordering(), "still running")
    s = None
    run(go)
    assert held == [True], "end_request from another thread would miss the order"


def test_an_order_points_at_the_frame_the_model_saw_not_at_the_newest_one():
    async def go():
        async with rig() as (r, s):
            saw = await s.call("observe")
            r.things = [(*SPOTS[0], 60, 60, RED), (*SPOTS[1], 60, 60, BLUE)]
            settled = list(r.things)
            for i in range(12):  # the ring (8 frames) forgets the frame; the pin keeps it
                r.things = settled + [(100, 200, 200 + 150 * (i % 2), 180, GREY)]
                await asyncio.sleep(0.3)
            assert all(f.seq != saw["seq"] for f in s.ring.latest(8))
            await s.call("act", lines=["reflex click like 70 70 fastest 1 times for 5s"])
            await until(lambda: not s.ordering(), "still running")
            assert [int(x) for x, _ in r.hand.clicks] == [330], "it took the look from the newer frame"
    run(go)


def test_a_frame_that_is_gone_or_never_shown_is_refused(monkeypatch):
    async def go():
        async with rig() as (r, s):
            await s.first_frame()
            with pytest.raises(ValueError, match="look at the screen first"):
                await s.call("act", lines=[LINE])
            saw = await s.call("observe")
            with pytest.raises(ValueError, match="frame #999999 is gone"):
                await s.call("act", lines=["reflex click like 70 70 on 999999 for 5s"])
            monkeypatch.setattr(s.ring, "_pinned", {})
            monkeypatch.setattr(s.ring, "get", lambda seq: None)
            with pytest.raises(ValueError, match=f"#{saw['seq']} is gone"):
                await s.call("act", lines=[LINE])
            assert r.hand.posted == []
    run(go)


def test_the_second_model_judges_the_order_before_it_starts(reviewer):
    reviewer.answer = lambda item: ("unsafe", "this would click Delete all, not the tile")

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[LINE])
            assert "refused" in out[0] and "Delete all" in out[0]
            assert r.hand.posted == [] and not s.ordering() and s.authority.state.phase is Phase.LISTENING
        assert len(reviewer.briefs) == 1 and "standing order" in reviewer.briefs[0].items[0].line
    run(go)


def test_an_order_runs_inside_the_clearance_the_second_look_gave_it(reviewer):
    from do_it.act.events import OSEvent
    from do_it.act.port import InputRefused

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest for 30s"])
            run_ = s.reflex
            env = run_.allowed.envelope
            assert env.kinds == {"mouse_move", "mouse_down", "mouse_up"} and run_.allowed.tier == 2
            assert run_.allowed.reviewer == "fake-reviewer" and len(reviewer.briefs) == 1
            x0, y0, x1, y1 = env.region
            assert x0 <= 105 <= x1 and y0 <= 105 <= y1, "the click point is inside what was cleared"
            for e in (OSEvent("key_down", key="q"), OSEvent("mouse_down", x=x1 + 400, y=y1 + 400),
                      OSEvent("unicode", text="hi")):
                with pytest.raises(InputRefused):
                    s.port.emit(run_.allowed, e)
            s.reflex.cancel("test over")
    run(go)


def test_an_order_is_reviewed_once_however_often_it_clicks(reviewer):
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest 12 times for 30s"])
            await s.call("observe", settle=True)
            assert r.hits == 12 and len(reviewer.briefs) == 1
    run(go)


def test_the_guard_and_the_window_are_checked_while_it_runs():
    async def go():
        for intruder, why in ((Window(("org.kde.konsole",), 0, 0, 960, 600, "0x2", "zsh"), "protected"),
                              (Window(("game",), 0, 0, 960, 600, "0x3", "Really quit?"), "another window")):
            async with rig() as (r, s):
                await s.call("observe")
                await s.call("act", lines=[LINE])
                await until(lambda: r.hits > 2, "never clicked")
                r.windows.append(intruder)
                seen = await s.call("observe")
                assert why in seen["reflex"]["ended"]
    run(go)


def test_an_order_pointed_at_a_place_to_write_never_starts():
    mail = Window(("thunderbird",), 0, 0, W * 1.5, H * 1.5, "0x5", "Write: (no subject)")

    async def go():
        async with rig(windows=(mail,)) as (r, s):
            await s.call("observe")
            for line in (LINE, "reflex press up when settles at 70 70 for 30s"):
                out = await s.call("act", lines=[line])
                assert "place to write" in out[0] and "act step by step" in out[0]
            assert r.hand.posted == [] and not s.ordering()
    run(go)


def test_an_order_is_refused_when_another_window_has_come_up_since_the_frame_the_model_saw():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            r.windows = [GAME, dataclasses.replace(GAME, names=("chat",), id="0x9", title="chat")]
            out = await s.call("act", lines=[LINE])
            assert "not the one you saw" in out[0]
            await asyncio.sleep(0.2)
            assert r.hand.posted == [] and not s.ordering()
    run(go)


def test_it_searches_only_the_window_it_was_pointed_at():
    async def go():
        left = Window(("game",), 0, 0, 400 * 1.5, H * 1.5, "0x1", "A game")
        right = Window(("other",), 400 * 1.5, 0, 240 * 1.5, H * 1.5, "0x2", "Other")
        async with rig(windows=(right, left)) as (r, s):
            r.hand.on_click = lambda x, y: None
            r.things = [(450, 40, 60, 60, BLUE), (40, 40, 60, 60, BLUE)]
            await asyncio.sleep(0.4)
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest for 0.6s"])
            seen = await s.call("observe")
            assert seen["reflex"]["ended"] == "the time is up" and [int(x) for x, _ in r.hand.clicks] == [70]
    run(go)


@pytest.mark.parametrize("cause, phase", [
    (Cause(Interrupt.STOP, Source.ESC_TWICE), Phase.STOPPED), (Cause(Interrupt.STOP, Source.STOP_BUTTON), Phase.STOPPED),
    (Cause(Interrupt.TAKEOVER, Source.MOUSE), Phase.PAUSED), (Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD), Phase.PAUSED)])
def test_stop_and_takeover_end_it_with_no_event_after(cause, phase):
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            await s.call("act", lines=[LINE])
            await until(lambda: r.hits > 2, "never clicked")
            s.on_input(cause)
            seen = len(r.hand.posted)
            await until(lambda: not s.ordering(), "still running")
            await asyncio.sleep(0.1)
            assert len(r.hand.posted) == seen and s.authority.state.phase is phase
    run(go)


def test_do_it_stop_ends_it():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=[LINE])
            await until(lambda: r.hits > 2, "never clicked")
            await s.call("stop")
            seen = len(r.hand.posted)
            await asyncio.sleep(0.1)
            assert len(r.hand.posted) == seen and not s.ordering()
    run(go)


def test_a_long_order_answers_before_the_client_gives_up_and_the_model_can_poll(monkeypatch):
    monkeypatch.setattr("do_it.server.session.REFLEX_REPLY_S", 0.5)

    async def go():
        async with rig() as (r, s):
            m = build(Bridge(session=s))

            async def tool(name, **args):
                t0 = time.monotonic()
                content = await m.call_tool("do_it_" + name, args)
                content = content[0] if isinstance(content, tuple) else content
                return json.loads(content[0].text)["reflex"], time.monotonic() - t0

            monkeypatch.setattr("do_it.mcp.socket_path", lambda _: "unused")
            await s.call("observe")
            first, took = await tool("act", lines=["reflex click like 70 70 for 1.6s"])
            assert first["state"] == "running" and first["actions"] > 0 and took < 1.2
            with pytest.raises(ValueError, match="reflex is still running"):
                await s.call("act", lines=["click 5 5"])
            assert s.ordering(), "a refused act must not end the order"
            last, polls = first, 0
            while last["state"] == "running":
                last, _ = await tool("observe")
                polls += 1
            assert last["ended"] == "the time is up" and 1 <= polls <= 4
            assert r.misses == 0
    run(go)


def test_lines_before_the_order_run_first_and_lines_after_it_are_refused():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            with pytest.raises(ValueError, match="last line"):
                await s.call("act", lines=[LINE, "click 5 5"])
            assert r.hand.posted == []
            r.hand.on_key = lambda key: r.things.append((500, 300, 20, 20, RED))  # Tab moves the focus ring
            await s.call("act", lines=["press tab", "reflex click like 70 70 fastest 1 times for 5s"])
            await until(lambda: not s.ordering(), "still running")
            kinds = [e.kind for e, _ in r.hand.posted]
            assert kinds == ["key_down", "key_up", "mouse_move", "mouse_down", "mouse_up"]
    run(go)


@pytest.mark.parametrize("first, why", [("press ctrl+q", "denied"), ("click 600 380", "refused")])
def test_an_order_is_not_armed_after_an_earlier_line_of_the_same_act_failed(first, why):
    corner = Window(("org.kde.konsole",), 850, 500, 110, 100, "0x3", "zsh")

    async def go():
        async with rig(windows=(GAME, corner)) as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[first, LINE])
            assert len(out) == 1 and why in out[0]
            await asyncio.sleep(0.3)
            assert not s.ordering() and r.hits == 0 and r.hand.count("mouse_down") == 0
    run(go)


def test_a_bad_order_runs_nothing_and_says_why():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            for line, why in (("reflex click like 600 20 for 5s", "background"), ("reflex click like 70 70", "for Ns"),
                              ("reflex click like 700 70 for 5s", "off that 640x400 frame")):
                with pytest.raises(ValueError, match=why):
                    await s.call("act", lines=["press tab", line])
            assert r.hand.posted == []
    run(go)


def test_a_remote_session_and_a_planner_have_no_standing_orders():
    from do_it.commands import parse_line
    from test_server import client

    assert parse_line(LINE) is None

    async def go():
        async with client() as (ws, s):
            with pytest.raises(ValueError, match="this machine's own screen"):
                await asyncio.wait_for(s.call("act", lines=[LINE]), 5)
    run(go)


def test_arming_and_every_action_are_logged_apart_from_model_turns(monkeypatch, tmp_path):
    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest 5 times for 30s"])
            await s.call("observe")
    run(go)
    records = [json.loads(line) for line in log.read_text().splitlines()]
    kinds = [r["kind"] for r in records]
    assert kinds.count("act") == 1 and kinds.count("reflex") == 5
    assert kinds.count("reflex_armed") == kinds.count("reflex_done") == 1
    armed = next(r for r in records if r["kind"] == "reflex_armed")
    actions = [r for r in records if r["kind"] == "reflex"]
    assert armed["line"].startswith("reflex click") and armed["asked_mono"] < armed["armed_mono"]
    marks = ("frame_mono", "delivered_mono", "start_mono", "found_mono", "first_event_mono", "press_mono", "last_event_mono")
    for a in actions:
        assert a["order"] == armed["order"] and a["mode"] == "drive"
        assert [a[m] for m in marks] == sorted(a[m] for m in marks)


def test_live_names_the_example_and_hears_when_the_order_ends(monkeypatch):
    from do_it.live.base import LiveEvent

    monkeypatch.setattr("do_it.linux.profile.desk_profile", lambda: "")

    class Grounder:
        name = "stub"

        async def locate(self, target, frame):
            self.saw = frame.seq
            if target == "the empty corner":
                return 620, 20
            with Image.open(io.BytesIO(frame.jpeg)) as im:
                x0, y0, x1, y1 = im.convert("RGB").split()[0].point(lambda v: 255 * (v < 100)).getbbox()
            return (x0 + x1) // 2, (y0 + y1) // 2

    async def go():
        async with rig(app=True) as (r, s):
            s.cfg.grounder = ""
            await s.first_frame()
            await s.live_start("fake:fixture")
            live, backend = s.live, s.live.backend
            backend.name, live.resolver.grounder = "stub:live", Grounder()
            await live.request("click the lit square as fast as you can")

            async def act(line):
                n = len(backend.results)
                await backend.q.put(LiveEvent("tool_call", call_id=f"c{n}", name="act", args={"lines": [line]}))
                await until(lambda: len(backend.results) > n, "no tool result")
                return backend.results[n][1]

            raw = await act("reflex click like 70 70 for 5s")
            assert not raw["ok"] and "@" in raw["error"]
            out = await act('reflex click like @"the lit square" fastest 6 times for 30s')
            assert out["ok"], out["done"]
            assert s.reflex.order.frame_seq == live.resolver.grounder.saw
            await until(lambda: any("it acted 6 times" in t for t in backend.texts), "the model was not told")
            assert r.hits == 6 and r.misses == 0
            assert s.authority.state.phase is Phase.LISTENING
            notes = len(backend.texts)
            wrong = await act('reflex click like @"the empty corner" for 30s')
            await asyncio.sleep(0.2)
            assert not wrong["ok"] and "background" in wrong["error"]
            assert len(backend.texts) == notes, "it told the model about the order before"
            await act('reflex click like @"the lit square" for 30s')
            await until(lambda: r.hits > 8, "never clicked again")
            await s.live_stop()
            seen = len(r.hand.posted)
            await asyncio.sleep(0.1)
            assert len(r.hand.posted) == seen and not s.ordering()
    run(go)


def test_an_order_that_clicks_send_is_refused_when_armed_and_a_harmless_label_starts_it():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=['reflex click like 70 70 "Send" fastest for 30s'])
            assert "refused: Send this?" in out[0] and "never repeats that" in out[0], out
            assert r.hand.posted == [] and not s.ordering()
            out = await s.call("act", lines=['reflex click like 70 70 "the blue square" fastest 3 times for 30s'])
            assert "ok" in out[0]
            await until(lambda: not s.ordering(), "still running")
            assert r.hits == 3
    run(go)


HEARD = "reflex press up,down when heard at 70 70 for 30s"
NO_EAR = "press the keys yourself as the user says them"


def keys(r):
    return [e.key for e, _ in r.hand.posted if e.kind == "key_down"]


def test_a_heard_order_is_armed_through_the_same_path_and_takes_the_words_it_is_for():
    async def go():
        async with rig() as (r, s):
            s.hands_free = True
            assert not s.taking_words and not s.hear("up", time.monotonic(), "en")
            await s.call("observe")
            out = await s.call("act", lines=[HEARD])
            assert "ok" in out[0] and s.taking_words
            told = []
            assert s.hear("Up, down.", time.monotonic(), "en", told.append)
            await until(lambda: keys(r) == ["up", "down"], "the words were not pressed")
            assert told == ["Heard up", "Heard down"]
            assert not s.hear("what is the weather today", time.monotonic(), "en") and not s.taking_words
            seen = await s.call("observe")
            assert "read it" in seen["reflex"]["ended"] and seen["reflex"]["last_pressed"] == ["up", "down"]
            assert keys(r) == ["up", "down"]
    run(go)


def test_a_heard_order_is_refused_unless_something_is_listening_for_it():
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            for line in (HEARD, HEARD.replace("when heard", "when   heard"), HEARD.replace("when heard", "when\theard")):
                out = await s.call("act", lines=[line])
                assert NO_EAR in out[0] and not s.taking_words, out
            assert r.hand.posted == [] and not s.ordering()
            s.hands_free = True
            assert "ok" in (await s.call("act", lines=[HEARD]))[0]
    run(go)


def test_a_heard_order_ends_when_hands_free_listening_is_turned_off():
    async def go():
        async with rig() as (r, s):
            s.hands_free = True
            await s.call("observe")
            await s.call("act", lines=[HEARD])
            assert s.hear("up", time.monotonic(), "en")
            await until(lambda: keys(r), "no key")
            s.hands_free = False
            seen = await s.call("observe")
            assert "listening" in seen["reflex"]["ended"] and not s.taking_words
            assert not s.hear("down", time.monotonic(), "en") and keys(r) == ["up"]
    run(go)


def test_a_heard_order_is_refused_where_every_other_press_order_is():
    mail = Window(("thunderbird",), 0, 0, W * 1.5, H * 1.5, "0x5", "Write: (no subject)")

    async def go():
        async with rig(windows=(mail,)) as (r, s):
            s.hands_free = True
            await s.call("observe")
            out = await s.call("act", lines=[HEARD])
            assert "place to write" in out[0] and not s.taking_words
        async with rig() as (r, s):
            s.hands_free = True
            await s.call("observe")
            r.windows = [GAME, dataclasses.replace(GAME, names=("chat",), id="0x9", title="chat")]
            out = await s.call("act", lines=[HEARD])
            assert "not the one you saw" in out[0] and not s.taking_words
            assert r.hand.posted == []
    run(go)


PLACES = [
    (("thunderbird",), "Write: (no subject)"),
    (("discord",), "general | Acme"),
    (("firefox",), "Checkout - Acme Shop"),
    (("firefox",), "Home / X"),
]


def test_a_heard_order_is_refused_in_a_mail_chat_checkout_or_feed_window_and_asks_nothing_in_a_game():
    async def go():
        for names, title in PLACES:
            place = Window(names, 0, 0, W * 1.5, H * 1.5, "0x5", title)
            async with rig(windows=(place,)) as (r, s):
                s.hands_free = True
                await s.call("observe")
                out = await s.call("act", lines=[HEARD])
                assert "place to write" in out[0] and not s.taking_words and r.hand.posted == [], title
        async with rig() as (r, s):
            s.hands_free = True
            await s.call("observe")
            out = await s.call("act", lines=[HEARD])
            assert "ok" in out[0] and s.taking_words and "confirm" not in out[0].lower()
            assert s.hear("up, down", time.monotonic(), "en")
            await until(lambda: keys(r) == ["up", "down"], "a game window was asked about")
            assert not s.confirms
    run(go)


PLACES = [
    (("thunderbird",), "Write: (no subject)"),
    (("discord",), "general | Acme"),
    (("firefox",), "Checkout - Acme Shop"),
    (("firefox",), "Home / X"),
]


def test_a_heard_order_is_refused_in_a_mail_chat_checkout_or_feed_window_and_asks_nothing_in_a_game():
    async def go():
        for names, title in PLACES:
            place = Window(names, 0, 0, W * 1.5, H * 1.5, "0x5", title)
            async with rig(windows=(place,)) as (r, s):
                s.hands_free = True
                await s.call("observe")
                out = await s.call("act", lines=[HEARD])
                assert "place to write" in out[0] and not s.taking_words and r.hand.posted == [], title
        async with rig() as (r, s):
            s.hands_free = True
            asked = []
            s.asker.ask = lambda *a, **k: asked.append(a)
            await s.call("observe")
            out = await s.call("act", lines=[HEARD])
            assert "ok" in out[0] and s.taking_words
            assert s.hear("up, down", time.monotonic(), "en")
            await until(lambda: keys(r) == ["up", "down"], "the keys were not pressed in a game window")
            assert asked == []
    run(go)


def test_a_heard_order_stops_when_another_window_takes_focus_like_any_press_order():
    async def go():
        async with rig() as (r, s):
            s.hands_free = True
            await s.call("observe")
            await s.call("act", lines=[HEARD])
            assert s.hear("up", time.monotonic(), "en")
            await until(lambda: keys(r), "no key")
            r.windows.append(Window(("org.kde.konsole",), 0, 0, 960, 600, "0x2", "zsh"))
            assert s.hear("down", time.monotonic(), "en")
            seen = await s.call("observe")
            assert "protected" in seen["reflex"]["ended"] and keys(r) == ["up"]
    run(go)


def test_live_is_told_to_press_the_keys_itself(monkeypatch):
    from do_it.live.base import LiveEvent

    monkeypatch.setattr("do_it.linux.profile.desk_profile", lambda: "")

    class Grounder:
        name = "stub"

        async def locate(self, target, frame):
            return 70, 70

    async def go():
        async with rig(app=True) as (r, s):
            s.cfg.grounder = ""
            await s.first_frame()
            await s.live_start("fake:fixture")
            live, backend = s.live, s.live.backend
            backend.name, live.resolver.grounder = "stub:live", Grounder()
            await live.request("play the game with my voice")
            for line in ('reflex press up when heard at @"the board" for 30s',
                         'reflex press up when   heard at @"the board" for 30s',
                         'reflex press up when\theard at @"the board" for 30s'):
                n = len(backend.results)
                await backend.q.put(LiveEvent("tool_call", call_id=f"c{n}", name="act", args={"lines": [line]}))
                await until(lambda: len(backend.results) > n, "no tool result")
                out = backend.results[n][1]
                assert NO_EAR in str(out), out
            assert not s.ordering() and r.hand.posted == []
    run(go)


def test_words_said_while_the_second_model_looks_stop_the_order_from_starting(reviewer):
    reviewer.delay = 0.4

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            work = asyncio.create_task(s.call("act", lines=[LINE]))
            await until(lambda: reviewer.briefs, "the review began")
            s.steered(time.monotonic(), "wait, not that one")
            out = await work
            assert "refused" in out[0] and "the user said something" in out[0]
            assert not s.ordering() and r.hand.posted == []
    run(go)


JUDGED = 'reflex press space when judged "both people are smiling" in 0 0 640 400 for 30s'
NO_KEY = "needs a Gemini API key"


class Says:
    name = "says"

    def __init__(self, *ps):
        self.ps, self.calls = list(ps), []

    async def decide(self, questions, *, text="", images=(), state=None):
        from do_it.decide.base import Answer

        self.calls.append((questions[0].instructions, images[0].width, asyncio.get_running_loop()))
        return [Answer(questions[0].name, "predicate", probability=self.ps.pop(0))]


def test_a_judged_order_is_refused_in_one_plain_sentence_without_a_gemini_key(monkeypatch):
    monkeypatch.setattr(Config, "api_key", lambda self, vendor: None)

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[JUDGED])
            assert NO_KEY in out[0] and out[0].count(".") == 0 and not s.ordering() and r.hand.posted == []
    run(go)


def test_a_judged_order_asks_the_decider_on_the_sessions_loop_and_presses_on_yes(monkeypatch):
    says = Says(0.9)
    monkeypatch.setattr("do_it.server.session.judge_decider", lambda cfg: says)

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[JUDGED])
            assert "ok" in out[0]
            await until(lambda: keys(r) == ["space"], "no key after the yes")
            seen = await s.call("observe", settle=True)
            assert seen["reflex"]["questions"] == 1 and "pressed space" in seen["reflex"]["ended"]
            assert says.calls[0][2] is asyncio.get_running_loop() and says.calls[0][1] == 640
            assert '"both people are smiling"' in says.calls[0][0]
    run(go)


def test_live_arms_a_judged_order_for_the_window_it_points_at_with_no_box(monkeypatch):
    from test_live import user_speaks

    says = Says(0.9)
    monkeypatch.setattr("do_it.server.session.judge_decider", lambda cfg: says)

    async def go():
        async with rig() as (r, s):
            s.cfg.live_provider, s.cfg.grounder, s.mode = "fake:fixture", "", "dry-run"
            s.capabilities = {"ax.query"}

            async def ax():
                return [dict(role="AXButton", label="Camera picture", id="cam", x=100, y=100, w=200, h=120)]

            s.ax_query = ax
            await s.call("observe")
            await s.live_start()
            user_speaks(s)
            await asyncio.sleep(0.05)
            out = await s.live.tool_act(['reflex press space when judged "both people are smiling" at @"Camera picture" for 30s'])
            assert out["ok"], out["done"]
            order = s.reflex.order
            assert order.judged == "both people are smiling" and order.keys == ("space",) and order.within is None
            await s.live_stop()
    run(go)


def test_a_judged_order_reviewed_as_safe_arms_and_presses_once(monkeypatch, reviewer):
    says = Says(0.9)
    monkeypatch.setattr("do_it.server.session.judge_decider", lambda cfg: says)

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[JUDGED])
            assert "ok" in out[0]
            await until(lambda: keys(r) == ["space"], "no key after the yes")
            await until(lambda: not s.ordering(), "still running")
            await asyncio.sleep(0.2)
            assert keys(r) == ["space"] and len(says.ps) == 0
            item = reviewer.briefs[0].items[0]
            assert len(reviewer.briefs) == 1 and '"both people are smiling"' in item.line and "once" in item.why
    run(go)


@pytest.mark.parametrize("consequences", ["ask", "test"])
@pytest.mark.parametrize("verdict", ["unsafe", "consequential"])
def test_a_judged_order_whose_key_sends_or_posts_is_refused_when_armed_and_nothing_is_asked(
        monkeypatch, reviewer, verdict, consequences):
    says = Says(0.9)
    monkeypatch.setattr("do_it.server.session.judge_decider", lambda cfg: says)
    reviewer.answer = lambda item: (verdict, "space posts the draft in this window")

    async def go():
        async with rig() as (r, s):
            s.cfg.consequences = consequences
            await s.call("observe")
            out = await s.call("act", lines=[JUDGED])
            assert "refused" in out[0] and "posts the draft" in out[0]
            await asyncio.sleep(0.3)
            assert not s.ordering() and r.hand.posted == [] and says.calls == []
    run(go)


def test_a_stop_during_the_arm_review_posts_nothing_and_asks_the_judge_nothing(monkeypatch, reviewer):
    says = Says(0.9)
    monkeypatch.setattr("do_it.server.session.judge_decider", lambda cfg: says)
    reviewer.delay = 30

    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            work = asyncio.create_task(s.call("act", lines=[JUDGED]))
            await until(lambda: reviewer.briefs, "the review began")
            s.on_input(Cause(Interrupt.STOP, Source.ESC_TWICE))
            with pytest.raises(ValueError, match="interrupted"):
                await asyncio.wait_for(work, 3)
            await asyncio.sleep(0.3)
            assert not s.ordering() and r.hand.posted == [] and says.calls == [] and reviewer.cancelled == 1
    run(go)
