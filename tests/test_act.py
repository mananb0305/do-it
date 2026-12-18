import asyncio
import time

import pytest

from do_it.act.events import MOD_HOLD_MS, DryRunBackend, HeldState, plan_events, release_all
from do_it.act.interrupt import UserInputMonitor
from do_it.act.keys import KEY_CODES, MODIFIER_FLAGS, parse_combo
from do_it.act.mapping import Mapping
from do_it.clock import SessionClock
from do_it.commands import parse_line
from do_it.types import DisplayGeometry, Frame

RETINA = Mapping(shot_w=1280, shot_h=831, origin_x=0, origin_y=0, width_pt=1512, height_pt=982)


def test_failed_chord_releases_only_posted_keys():
    import pytest

    class Failing(DryRunBackend):
        def post(self, event):
            if event.key == "a":
                raise RuntimeError("unavailable")
            super().post(event)

    from desk import granted

    backend = Failing()
    executor = granted(backend, SessionClock())
    with pytest.raises(RuntimeError):
        asyncio.run(executor.execute(parse_line("press cmd+a"), None))
    assert [(e.kind, e.key) for e in backend.posted] == [("key_down", "cmd"), ("key_up", "cmd")]
    assert not executor.held.keys


def test_retina_mapping_to_points():
    x, y = RETINA.to_global(640, 415)
    assert abs(x - 756.6) < 1 and abs(y - 491) < 1
    assert RETINA.to_global(0, 0) == (0.6, 0.6)
    # clamps outside points into the screenshot
    gx, gy = RETINA.to_global(5000, -5)
    assert gx < 1512 and gy < 1


def test_secondary_display_with_negative_origin():
    m = Mapping(1280, 720, origin_x=-1920, origin_y=-200, width_pt=1920, height_pt=1080)
    gx, gy = m.to_global(0, 0)
    assert gx < -1918 and gy < -198
    assert m.to_shot(gx, gy) == (0, 0)
    assert m.to_shot(10, 10) is None  # main display point, not on this one


def test_mapping_from_frame():
    d = DisplayGeometry(7, 100, 50, 1000, 500, 2.0)
    f = Frame(b"", 500, 250, 0.0, display=d)
    m = Mapping.for_frame(f)
    assert m.to_global(250, 125) == (601.0, 301.0)


def plan(line, held=None):
    return plan_events(parse_line(line), RETINA, held or HeldState())


def test_click_double_and_buttons():
    evs = plan("click 100 100 right x2")
    kinds = [e.kind for e in evs]
    assert kinds == ["mouse_move", "mouse_down", "mouse_up", "mouse_down", "mouse_up"]
    assert evs[3].click_state == 2 and evs[1].button == "right"
    assert [e.click_state for e in plan("double 1 1") if e.kind == "mouse_down"] == [1, 2]


def test_press_combo_flags_and_order():
    evs = plan("press cmd+shift+t")
    assert [(e.kind, e.key) for e in evs] == [
        ("key_down", "cmd"), ("key_down", "shift"), ("key_down", "t"), ("key_up", "t"),
        ("key_up", "shift"), ("key_up", "cmd"),
    ]
    t_down = evs[2]
    assert t_down.flags == MODIFIER_FLAGS["cmd"] | MODIFIER_FLAGS["shift"]
    assert t_down.keycode == KEY_CODES["t"]
    assert evs[-1].flags == 0


def test_the_modifier_hold_is_planned_only_for_a_backend_that_needs_it(monkeypatch):
    from do_it.linux import hyprland, inject, wlvirtual

    assert inject.XTestBackend.mod_hold_ms == DryRunBackend.mod_hold_ms == 0
    monkeypatch.setattr("do_it.linux.session_type", lambda: "wayland")
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    monkeypatch.setattr(hyprland, "ask", lambda cmd, path=None: [])
    monkeypatch.setattr(hyprland, "layout", lambda monitors: (0, 0, 1920, 1080))
    monkeypatch.setattr(hyprland, "key_plan", lambda: None)
    monkeypatch.setattr(wlvirtual, "VirtualInput", lambda layout, plan=None: object())
    hold = inject.make_live_backend().mod_hold_ms
    evs = plan_events(parse_line("press super"), RETINA, HeldState(), hold)
    assert [e.ms for e in evs if e.kind == "sleep"] == [MOD_HOLD_MS] and hold == MOD_HOLD_MS


def test_hold_applies_flags_to_clicks_and_release_all():
    held = HeldState()
    assert plan("hold cmd", held)[0].kind == "key_down"
    assert plan("hold cmd", held) == []  # idempotent
    click = plan("click 10 10", held)
    assert all(e.flags == MODIFIER_FLAGS["cmd"] for e in click)
    assert held.describe() == "cmd"
    evs = release_all(held)
    assert [(e.kind, e.key) for e in evs] == [("key_up", "cmd")]
    assert held.describe() == "none"


def test_type_chunks_and_scroll_direction():
    evs = plan('type "' + "x" * 45 + '"')
    assert [(e.kind, len(e.text or "")) for e in evs if e.kind == "unicode"] == [("unicode", 20), ("unicode", 20), ("unicode", 5)]
    sc = plan("scroll 10 10 0 400")[1]
    assert sc.kind == "scroll" and sc.dy < 0  # positive DY = scroll down = negative wheel
    assert plan("scroll 10 10 0 -5")[1].dy == 1


def test_drag_has_down_moves_up():
    evs = plan("drag 0 0 100 100")
    kinds = [e.kind for e in evs if e.kind != "sleep"]
    assert kinds[0] == "mouse_move" and kinds[1] == "mouse_down" and kinds[-1] == "mouse_up"
    assert kinds.count("mouse_drag") == 8
    assert evs[2].kind == "sleep" and evs[2].ms >= 80
    assert evs[-2].kind == "sleep" and evs[-2].ms >= 60


def test_parse_combo_aliases():
    assert parse_combo("ctrl+alt+del") == ["control", "option", "forwarddelete"]
    assert parse_combo("cmd+nope") is None


def test_dry_run_records_and_honours_a_stop():
    from desk import granted

    from do_it.control import Cause, Interrupt, Source

    async def go():
        backend = DryRunBackend()
        ex = granted(backend, SessionClock())
        frame = Frame(b"", 1280, 831, 0.0, display=DisplayGeometry(1, 0, 0, 1512, 982))
        r = await ex.execute(parse_line("click 10 10"), frame)
        assert r.error is None and not r.injected and len(backend.posted) == 3
        r = await ex.execute(parse_line('say "hi"'), frame)
        assert r.events == []
        ex.authority.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE))
        r = await ex.execute(parse_line("click 10 10"), frame)
        assert r.error == "refused: the user stopped this task" and len(backend.posted) == 3

    asyncio.run(go())


def test_input_monitor_turns_the_users_input_into_interrupts():
    from do_it.control import Interrupt, Source

    seen = []
    mon = UserInputMonitor(seen.append)
    mon.handle("mouse_move", None, tagged=True, now=0.0)  # our own event: ignored
    assert seen == []
    mon.handle("mouse_down", None, tagged=False, now=0.1)
    mon.handle("key_down", "escape", tagged=False, now=1.0)
    mon.handle("key_down", "escape", tagged=False, now=2.5)  # too slow for Esc twice
    mon.handle("key_down", "escape", tagged=False, now=3.2)
    assert [(c.interrupt, c.source, c.kernel_mono) for c in seen] == [
        (Interrupt.TAKEOVER, Source.MOUSE, 0.1),
        (Interrupt.TAKEOVER, Source.KEYBOARD, 1.0),
        (Interrupt.TAKEOVER, Source.KEYBOARD, 2.5),
        (Interrupt.STOP, Source.ESC_TWICE, 3.2),
    ]


def test_the_talk_chord_is_recognised_at_the_keyboard():
    from do_it.control import Interrupt

    seen = []
    mon = UserInputMonitor(seen.append)
    mon.handle("key_down", "super", tagged=False, now=0.0)
    mon.handle("key_down", "z", tagged=False, now=0.05)
    mon.handle("key_up", "super", tagged=False, now=0.2)
    mon.handle("key_down", "z", tagged=False, now=0.3)  # z alone types a z
    assert [c.interrupt for c in seen] == [Interrupt.TAKEOVER, Interrupt.TALK_PRESS, Interrupt.TAKEOVER]


def test_only_a_key_the_user_pressed_counts_as_physical_and_only_for_a_second():
    mon = UserInputMonitor(lambda cause: None)
    assert not mon.pressed_within(1.0)
    mon.handle("key_down", "a", tagged=True)
    mon.handle("mouse_down", None, tagged=False)
    mon.handle("scroll", None, tagged=False)
    assert not mon.pressed_within(1.0), "Do It's own keys and the mouse are not a key press"
    mon.handle("key_down", "a", tagged=False, now=time.monotonic() - 0.5)
    assert mon.pressed_within(1.0) and not mon.pressed_within(0.2)
    old = UserInputMonitor(lambda cause: None)
    old.handle("key_down", "a", tagged=False, now=time.monotonic() - 3)
    assert not old.pressed_within(1.0)
