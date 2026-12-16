"""A model's plain left click is first pressed through AT-SPI (linux/atspi.py press_at), leaving the user's pointer
alone; when press_at is unsure the click goes with the pointer as before. Through the session, with a fake press_at."""
import time

from stage import BLUE, RED
from test_atspi import bus, client, editor, g  # noqa: F401  (bus is a fixture)
from test_reflex_session import GAME, rig, run, until
from test_server import linux_only

from do_it.act.mapping import Mapping
from do_it.commands import parse_line
from do_it.config import DEFAULT_PROTECTED_APPS, Config
from do_it.linux import atspi
from do_it.linux.atspi import Pressed
from do_it.linux.guard import Window
from do_it.server import effect
from do_it.server.dispatch import WireSink
from do_it.server.session import Session

pytestmark = linux_only

SCALE = 1.5  # the stage's screen points to frame pixels


class Presser:
    """press_at's stand-in: records each call; `hit` presses the stage's target as the app would."""

    def __init__(self, r, answer="pressed", hit=True):
        self.r, self.answer, self.hit, self.calls = r, answer, hit, []

    def __call__(self, x, y, protected=()):
        self.calls.append((x, y, tuple(protected)))
        if self.answer is None:
            return None
        if self.hit:
            self.r.clicked(x / SCALE, y / SCALE)
        return Pressed("button", "Save", "Click", (x - 10, y - 10, 20, 20), 3.0, answered=self.answer == "pressed")


def pointer(r):
    return [e for e, _ in r.hand.posted if e.kind.startswith("mouse")]


async def looked(s):
    s.asked(time.monotonic())
    await s.call("observe")


def test_a_plain_click_is_pressed_without_the_pointer_and_the_cursor_glides_there_and_ripples():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            await looked(s)
            out = await s.call("act", lines=["click 70 70"])
            assert out == ["click 70 70 (ok)"] and r.hits == 1
            assert pointer(r) == [], "the user's pointer is never borrowed"
            (x, y, protected), = press.calls
            target = Mapping.for_frame(s.ring.newest()).to_global(70, 70)
            assert (x, y) == target
            assert {"orca-ide", "org.kde.konsole", "konsole"} <= set(protected)
            assert s.port.glide.b == target and s.port.press[1] == target and s.port.at == target
    run(go)


def test_the_effect_watch_still_judges_a_press_that_changed_nothing():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = Presser(r, hit=False)
            await looked(s)
            out = await s.call("act", lines=["click 300 300", "press f5"])
            assert out == ["click 300 300 (ok)", effect.no_change("click 300 300", ["press f5"])]
            assert pointer(r) == [] and r.hand.posted == []
    run(go)


def test_when_press_at_is_unsure_the_click_borrows_the_pointer_as_before():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r, answer=None)
            await looked(s)
            assert await s.call("act", lines=["click 70 70"]) == ["click 70 70 (ok)"]
            assert len(press.calls) == 1 and r.hand.count("mouse_down") == 1 and r.hits == 1
    run(go)


def test_a_press_the_app_did_not_answer_in_time_is_not_clicked_again():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r, answer="late")
            await looked(s)
            assert await s.call("act", lines=["click 70 70"]) == ["click 70 70 (ok)"]
            assert len(press.calls) == 1 and pointer(r) == [] and r.hits == 1
    run(go)


def test_only_a_plain_left_single_click_is_pressed():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r, hit=False)
            r.hand.on_click = lambda x, y: r.things.append((40 * len(r.things), 360, 20, 20, RED))  # away from the targets
            await looked(s)
            for line in ("click 300 300 right", "click 200 200 x2", "double 100 250"):
                assert "(ok)" in (await s.call("act", lines=[line]))[0], line
            assert press.calls == [] and r.hand.count("mouse_down") == 5
    run(go)


def test_a_held_key_sends_the_click_through_the_pointer():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            await looked(s)
            await s.call("act", lines=["hold shift", "click 70 70", "release shift"])
            assert press.calls == [] and r.hand.count("mouse_down") == 1
    run(go)


def test_a_protected_window_under_the_target_is_never_pressed():
    async def go():
        konsole = Window(("org.kde.konsole",), 0, 0, 960, 600, "0x2", "Konsole")
        async with rig(app=True, windows=(GAME, konsole)) as (r, s):
            s.press_at = press = Presser(r)
            await looked(s)
            out = await s.call("act", lines=["click 70 70"])
            assert "protected" in out[0] and press.calls == [] and r.hand.count("mouse_down") == 0
    run(go)


def test_a_target_that_moved_since_the_look_is_checked_before_any_press():
    async def go():
        async with rig(app=True) as (r, s):
            s.press_at = press = Presser(r)
            await looked(s)
            seq = r.feed.seq
            r.things = [(40, 80, 60, 60, BLUE)]
            await until(lambda: r.feed.seq > seq + 1, "no frame of the change")
            out = await s.call("act", lines=["click 70 70"])
            assert out[0].startswith("The target at 70,70 changed before the click") and press.calls == []
    run(go)


def test_a_standing_order_never_presses_through_accessibility():
    async def go():
        async with rig() as (r, s):
            s.press_at = press = Presser(r)
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest 2 times for 10s"])
            await until(lambda: not s.ordering(), "still running", timeout=8)
            assert r.hits == 2 and press.calls == [] and r.hand.count("mouse_down") == 2
    run(go)


def test_orca_and_konsole_are_refused_even_when_the_settings_protect_nothing(bus):  # noqa: F811
    editor(bus)
    s = Session(Config(provider="fake", decider="fake", protected_apps=[]), drive=True)
    s.input, s.mode, s.press_at = object(), "drive", atspi.press_at
    try:
        sink = WireSink(s)
        press = sink.presser(parse_line("click 10 10"))
        assert press(*g(200, 103)).name == "Save"
        for cls in ("orca-ide", "org.kde.konsole"):
            bus.desk = (bus.desk[0], [client(**{"class": cls, "initialClass": cls})])
            bus.pressed.clear()
            assert press(*g(200, 103)) is None and bus.pressed == []
        assert "orca-ide" in DEFAULT_PROTECTED_APPS
        s.press_at = None
        assert sink.presser(parse_line("click 10 10")) is None, "off Hyprland nothing changes"
    finally:
        s.tasks.close()


# ------------------------------------------------------------------ the port, with Do It's cursor drawn
def test_the_press_goes_when_the_drawn_cursor_arrives_and_a_stop_on_the_way_presses_nothing():
    import asyncio
    import threading

    from permit import allowed
    from test_borrow import HOME, Desk
    from test_port import FRAME, SlowHand, desk

    from do_it.control import Cause, Interrupt, Source

    hand = SlowHand(0)
    port, authority, lease = desk(hand)
    Desk(port, hand)
    calls = []

    def press(x, y):
        calls.append(time.monotonic())
        return Pressed("button", "Save", "Click", (x, y, 1, 1), 1.0)

    click = parse_line("click 400 300")
    res = asyncio.run(port.pressed(allowed(lease), click, FRAME, press))
    assert res.pressed and res.error is None and hand.posted == []
    assert port.glide.a == HOME and calls[0] >= port.glide.end, "it presses when the cursor arrives, not before"

    calls.clear()
    out = {}
    far = parse_line("click 10 10")
    t = threading.Thread(target=lambda: out.update(r=asyncio.run(port.pressed(allowed(lease), far, FRAME, press))))
    t.start()
    time.sleep(0.03)  # the cursor is on its way
    authority.interrupt(Cause(Interrupt.STOP, Source.STOP_BUTTON))
    t.join(3)
    assert out["r"].error and calls == [] and hand.posted == []
