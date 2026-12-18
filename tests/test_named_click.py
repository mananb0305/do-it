"""`click @"Name"`: a control of the window in front by its accessible name, placed on the screen right before the batch
runs and then clicked as any model click is: the gate (with the control's own name as the label), the target-moved
check, the press through AT-SPI first and the pointer after. Through the session, with a fake scan of the controls."""
import time

from stage import BLUE
from test_atspi_wire import Presser, looked, pointer
from test_reflex_session import rig, run, until
from test_server import linux_only

from do_it.linux.atspi import Control, Scan
from do_it.live.resolve import match_ax

pytestmark = linux_only

# The stage's blue square (40, 40, 60 x 60) in screen points: frame pixels x 1.5.
PLAY = Control("button", "Play", (60.0, 60.0, 90.0, 90.0))


class Controls:
    """atspi.scan's stand-in: the controls it was given, and every call."""

    def __init__(self, *items, complete=True, why=""):
        self.scan, self.calls = Scan(tuple(items), complete, why), []

    def __call__(self, window=None, budget_s=0.0, protected=()):
        self.calls.append((budget_s, tuple(protected)))
        return self.scan


def test_a_named_click_is_placed_on_the_control_and_pressed_like_any_click():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            s.controls = Controls(PLAY)
            await looked(s)
            out = await s.call("act", lines=['click @"play"'])
            assert out == ['click @"play" (ok)'] and r.hits == 1
            (x, y, protected), = press.calls
            assert (x, y) == (105.8, 105.8)  # the control's middle, through frame pixels 70 70
            assert {"orca-ide", "org.kde.konsole"} <= set(s.controls.calls[0][1])
    run(go)


def test_when_the_press_is_unsure_the_named_click_borrows_the_pointer():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at, s.controls = Presser(r, answer=None), Controls(PLAY)
            await looked(s)
            assert await s.call("act", lines=['click @"Play"']) == ['click @"Play" (ok)']
            assert r.hand.count("mouse_down") == 1 and r.hits == 1
    run(go)


def test_an_unknown_or_ambiguous_name_runs_nothing_of_the_batch():
    async def go():
        twin = Control("button", "Twin", (300.0, 300.0, 30.0, 30.0))
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            s.controls = Controls(PLAY, twin, twin)
            await looked(s)
            for line, why in (('click @"Stop"', 'no control named "Stop"'), ('click @"Twin"', '2 controls are named "Twin"'),
                              ('click @"Twin"#3', 'there are 2 controls named "Twin", not 3')):
                try:
                    await s.call("act", lines=["press f5", line])
                    raise AssertionError("ran")
                except ValueError as exc:
                    assert "nothing was run" in str(exc) and why in str(exc), exc
            assert press.calls == [] and r.hand.posted == []
            out = await s.call("act", lines=['click @"Twin"#2'])
            assert out[0] == 'click @"Twin"#2 (ok)' and press.calls[0][:2] == (315.8, 315.8)
            assert s.acted_near == (210, 210)
    run(go)


def test_a_window_whose_controls_cannot_all_be_read_names_nothing():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            s.controls = Controls(PLAY, complete=False)
            await looked(s)
            try:
                await s.call("act", lines=['click @"Play"'])
                raise AssertionError("ran")
            except ValueError as exc:
                assert "more controls than can be read" in str(exc)
            assert press.calls == []
    run(go)


def test_without_accessibility_a_named_click_says_so():
    async def go():
        async with rig(app=True) as (r, s):
            await looked(s)
            try:
                await s.call("act", lines=['click @"Play"'])
                raise AssertionError("ran")
            except ValueError as exc:
                assert "needs the Do It app driving" in str(exc)
    run(go)


def test_a_target_that_changed_since_the_look_is_not_clicked_by_name_either():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            s.controls = Controls(PLAY)
            await looked(s)
            seq = r.feed.seq
            r.things = [(40, 80, 60, 60, BLUE)]
            await until(lambda: r.feed.seq > seq + 1, "no frame of the change")
            out = await s.call("act", lines=['click @"Play"'])
            assert out[0].startswith("The target at 70,70 changed before the click") and press.calls == []
    run(go)


def test_the_gate_judges_a_named_click_on_the_controls_own_name_as_it_judges_the_same_click_written_out():
    """Safeguard parity: a click on "Send" in a mail window stops at the same question either way."""
    async def go():
        send = Control("button", "Send", PLAY.box)
        outs = []
        for line in ('click @"send"', 'click 70 70 "Send"'):
            async with rig(app=True) as (r, s):
                s.press_at = press = Presser(r)
                s.controls = Controls(send)
                s.windows = lambda point: {"class": "thunderbird", "title": "Write: hello", "address": "0x9"}
                await looked(s)
                outs.append((await s.call("act", lines=[line]))[0].removeprefix(line))
                assert press.calls == [] and pointer(r) == []
        assert outs[0] == outs[1] and "denied" in outs[0], outs
    run(go)


def test_observe_lists_the_controls_at_their_middles_in_frame_pixels():
    async def go():
        twin = Control("button", "Twin", (300.0, 300.0, 30.0, 30.0), ("focused",))
        async with rig(app=True) as (r, s):
            s.controls = Controls(PLAY, twin, twin)
            s.asked(time.monotonic())
            seen = await s.call("observe")
            assert seen["controls"] == ['button "Play" at 70 70', 'button "Twin"#1 at 210 210 (focused)',
                                        'button "Twin"#2 at 210 210 (focused)']
            again = await s.call("observe")
            assert "controls" not in again  # the same picture: nothing new to list
    run(go)


def test_observe_without_accessibility_has_no_controls():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            assert "controls" not in await s.call("observe")
    run(go)


def test_the_live_resolver_finds_a_control_by_its_name_on_linux():
    async def go():
        async with rig(app=True) as (r, s):
            s.controls = Controls(PLAY, Control("link", "Docs", (300.0, 300.0, 30.0, 30.0)))
            await s.call("observe")
            cands = await s.ax_here()
            assert cands[0] == {"role": "AXButton", "title": "Play", "x": 40.0, "y": 40.0, "w": 60.0, "h": 60.0}
            c, _ = match_ax("the docs link", cands)
            assert c["title"] == "Docs" and c["role"] == "AXLink"
            s.controls = Controls(why="the window in front publishes no controls that can be placed", complete=False)
            assert await s.ax_here() is None  # the resolver then goes to its grounder
    run(go)
