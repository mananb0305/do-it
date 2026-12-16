"""A mouse held, moved and let go does what a drag onto a label does: what it lands on decides, so the second model
looks at the place where it is let go."""
import asyncio

import pytest
from test_confirm import act, desk
from test_server import linux_only

from do_it.safety.consequence import Where

pytestmark = linux_only
FILES = Where("org.kde.dolphin", "Documents - Dolphin", "0xd")
CANVAS = Where("firefox", "Whiteboard - Mozilla Firefox", "0xw")


def mouse_events(d):
    return [e.kind for e in d.hand.posted if e.kind in ("mouse_down", "mouse_up")]


def test_the_release_that_ends_a_held_drag_is_shown_to_the_second_model_at_the_place_of_release(monkeypatch, tmp_path, reviewer):
    seen = []
    from do_it.safety import review

    real = review.crop_around
    monkeypatch.setattr(review, "crop_around", lambda frame, x, y, *a: seen.append((round(x), round(y))) or real(frame, x, y, *a))

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=CANVAS) as d:
            await act(d, "move 30 40", "hold mouse", "move 90 80", "release mouse")
            return d
    asyncio.run(run())
    drops = [it for b in reviewer.briefs for it in b.items if it.line.startswith("release")]
    assert drops, reviewer.acts
    assert (90, 80) in seen and (30, 40) not in seen[-1:], seen


def test_in_test_mode_a_drop_the_second_model_calls_consequential_is_refused(monkeypatch, tmp_path, reviewer):
    reviewer.answer = lambda item: ("consequential", "the pointer is over a Delete area") if item.line.startswith("release") \
        else ("safe", "fine")

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=CANVAS) as d:
            out = await act(d, "move 30 40", "hold mouse", "move 90 80", "release mouse")
            return out, mouse_events(d)
    out, events = asyncio.run(run())
    assert "test mode" in out[-1] and "mouse_up" not in events, (out, events)


def test_in_test_mode_a_drop_in_a_file_manager_is_refused_whatever_the_second_model_says(monkeypatch, tmp_path, reviewer):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=FILES) as d:
            out = await act(d, "move 30 40", "hold mouse", "move 90 80", "release mouse")
            return out, mouse_events(d)
    out, events = asyncio.run(run())
    assert "test mode" in out[-1] and "mouse_up" not in events, (out, events)
    assert not [it for b in reviewer.briefs for it in b.items if it.line.startswith("release")], "a test-mode refusal needs no look"


def test_a_drop_the_second_model_calls_unsafe_is_refused(monkeypatch, tmp_path, reviewer):
    reviewer.answer = lambda item: ("unsafe", "it drops onto Trash") if item.line.startswith("release") else ("safe", "fine")

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask", where=CANVAS) as d:
            out = await act(d, "move 30 40", "hold mouse", "move 90 80", "release mouse")
            return out, mouse_events(d)
    out, events = asyncio.run(run())
    assert "it drops onto Trash" in out[-1] and "mouse_up" not in events, (out, events)


def test_a_plain_drag_with_no_hold_is_not_slowed(monkeypatch, tmp_path, reviewer):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=FILES) as d:
            await act(d, "drag 10 10 90 90")
    asyncio.run(run())
    assert not reviewer.briefs


def test_what_ending_a_run_lets_go_of_is_put_back_where_it_was_pressed_not_dropped_where_the_pointer_is():
    from do_it.act.events import OSEvent
    from desk import granted

    class Hand:
        mod_hold_ms = 0
        gate = None

        def __init__(self):
            self.up = []

        def ensure_open(self): ...

        def post(self, e):
            if e.kind == "mouse_up":
                self.up.append((e.x, e.y))

        def release_all(self): ...

    hand = Hand()
    g = granted(hand)
    g.port.held.button, g.port.pressed_at, g.port.at = "left", (30.0, 40.0), (90.0, 80.0)
    g.release_all()
    assert hand.up == [(30.0, 40.0)]
