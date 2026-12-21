"""Linux backends: pure parts only. No display, D-Bus, portal or /dev/input."""
from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest
from PIL import Image

from do_it.act.events import DryRunBackend, HeldState, OSEvent, plan_events
from do_it.act.mapping import Mapping
from do_it.commands import parse_line
from do_it.linux import displays as ldisplays
from do_it.linux import session_type
from do_it.linux.capture import crop_display
from do_it.linux.doctor import INPUT_GROUP_FIX, fix_for, notes
from do_it.linux.inject import PortalBackend
from do_it.linux.keysyms import EV_ABS, EV_KEY, EV_REL, KEY_ESC, REL_WHEEL, char_keysym, keysym_for
from do_it.linux.monitor import classify, parse_proc_devices
from do_it.linux.portal import PortalError, Stream, parse_streams, stream_for, stream_for_display
from do_it.safety.consequence import Where
from permit import allowed
from do_it.safety.rules import Act, Deny, Escalate, Pass, check
from do_it.types import DisplayGeometry

LINUX = sys.platform.startswith("linux")


# ------------------------------------------------------------------ keysyms
def test_keysyms_for_named_keys_letters_and_unicode():
    assert keysym_for("return") == 0xFF0D
    assert keysym_for("cmd") == 0xFFEB  # Super
    assert keysym_for("option") == 0xFFE9  # Alt
    assert keysym_for("control") == 0xFFE3
    assert keysym_for("a") == ord("a")
    assert keysym_for("fn") is None
    assert char_keysym("A") == 0x41
    assert char_keysym("é") == 0xE9  # Latin-1 maps directly
    assert char_keysym("€") == 0x01000000 | 0x20AC
    assert char_keysym("\n") == 0xFF0D and char_keysym("\t") == 0xFF09


# ----------------------------------------------------------------- displays
def test_kscreen_layout_is_logical_with_primary_first():
    data = {"outputs": [
        {"id": 1, "enabled": True, "connected": True, "pos": {"x": 0, "y": 0},
         "size": {"width": 2880, "height": 1800}, "scale": 2, "rotation": 1, "priority": 2},
        {"id": 2, "enabled": True, "connected": True, "pos": {"x": 1440, "y": 0},
         "size": {"width": 1920, "height": 1080}, "scale": 1, "rotation": 8, "priority": 1},
        {"id": 3, "enabled": False, "pos": {"x": 0, "y": 0}, "size": {"width": 1, "height": 1}, "scale": 1},
    ]}
    found = ldisplays.parse_kscreen(data)
    assert [d.display_id for d in found] == [2, 1]
    main, laptop = found
    assert main.is_main and (main.width_pt, main.height_pt) == (1080, 1920)  # rotated
    assert (laptop.width_pt, laptop.height_pt, laptop.scale) == (1440, 900, 2.0)


def test_wlr_randr_layout():
    data = [{"name": "DP-1", "enabled": True, "position": {"x": 0, "y": 0}, "scale": 1.5, "transform": "normal",
             "modes": [{"width": 3840, "height": 2160, "current": True}]},
            {"name": "HDMI-A-1", "enabled": False, "modes": []}]
    (d,) = ldisplays.parse_wlr_randr(data)
    assert (d.width_pt, d.height_pt, d.scale, d.is_main) == (2560, 1440, 1.5, True)


def test_wayland_cursor_is_unknown_not_guessed(monkeypatch):
    monkeypatch.setattr(ldisplays, "session_type", lambda: "wayland")
    with pytest.raises(ldisplays.CursorUnknown):
        ldisplays.cursor_position()


def test_crop_display_from_whole_desktop_screenshot():
    layout = [DisplayGeometry(1, 0, 0, 100, 50, 1.0, True), DisplayGeometry(2, 100, 0, 100, 50, 1.0, False)]
    img = Image.new("RGB", (400, 100))  # physical pixels at 2x
    img.paste((255, 0, 0), (200, 0, 400, 100))
    right = crop_display(img, layout[1], layout)
    assert right.size == (200, 100) and right.getpixel((5, 5)) == (255, 0, 0)
    assert crop_display(img, layout[0], layout).getpixel((5, 5)) == (0, 0, 0)


# ------------------------------------------------------------------ portal
def test_streams_map_global_points_and_refuse_unshared_ones():
    raw = [(41, {"position": ("(ii)", (0, 0)), "size": ("(ii)", (1920, 1080))}),
           (42, {"position": ("(ii)", (1920, 0)), "size": ("(ii)", (1280, 1024))})]
    streams = parse_streams(raw)
    assert streams == [Stream(41, 0, 0, 1920, 1080), Stream(42, 1920, 0, 1280, 1024)]
    s, x, y = stream_for(streams, 2000.5, 10)
    assert (s.node_id, x, y) == (42, 80.5, 10)
    with pytest.raises(PortalError, match="not on a monitor shared"):
        stream_for(streams, 5000, -20)  # never moved onto another monitor
    with pytest.raises(PortalError):
        stream_for([], 0, 0)
    assert stream_for_display(streams, 1920.0, 0.0).node_id == 42
    with pytest.raises(PortalError, match="was not shared"):
        stream_for_display(streams[:1], 1920.0, 0.0)  # only monitor 1 shared, monitor 2 picked


class FakeSession:
    closed = False

    def __init__(self):
        self.calls = []

    def pointer_to(self, x, y):
        self.calls.append(("move", x, y))

    def button(self, b, down):
        self.calls.append(("button", b, down))

    def scroll(self, axis, steps):
        self.calls.append(("scroll", axis, steps))

    def keysym(self, sym, down):
        self.calls.append(("key", sym, down))


def _post_line(backend, line, mapping=Mapping(1280, 720, 0, 0, 1920, 1080)):
    for ev in plan_events(parse_line(line), mapping, HeldState()):
        if ev.kind != "sleep":
            backend.post(ev)


@pytest.mark.parametrize("cut_after, typed", [(50, 25), (51, 26)])
def test_a_type_cut_off_midway_says_how_many_characters_went_out(cut_after, typed):
    """The 26th character is on screen once its key is down, even when the stop lands before its key is up."""
    import asyncio
    import time

    from do_it.act.port import InputPort
    from do_it.control import Asked, Authority, Cause, Grant, Interrupt, Source
    from do_it.types import DisplayGeometry, Frame

    class CutSession(FakeSession):
        def keysym(self, sym, down):
            self.gate()  # a stop is seen before each key goes out, as in VirtualInput
            super().keysym(sym, down)
            if len(self.calls) == cut_after:
                authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))

    text = "Dear Jev, the report is ready for you."
    session = CutSession()
    port = InputPort(PortalBackend(session=session))
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    lease = authority.post(Grant()).lease
    frame = Frame(b"", 1280, 720, 0.0, display=DisplayGeometry(1, 0, 0, 1280, 720))
    res = asyncio.run(port.execute(allowed(lease), parse_line(f'type "{text}"'), frame))
    assert res.error == f"the user took over; {typed} of 38 typed, up to {text[:typed][-20:]!r}"
    assert sum(1 for c in session.calls if c[2]) == typed  # the key downs that went out


def test_xtest_counts_a_character_once_its_key_is_down():
    from types import SimpleNamespace

    from do_it.linux.inject import XTestBackend

    posted = []

    def fake_input(display, kind, detail, **kw):
        if len(posted) == 2 * 12 + 1:  # the key down of the 13th character went out; its key up fails
            raise RuntimeError("X connection lost")
        posted.append((kind, detail))

    backend = XTestBackend.__new__(XTestBackend)
    backend.X = SimpleNamespace(KeyPress=2, KeyRelease=3)
    backend.xtest = SimpleNamespace(fake_input=fake_input)
    backend.d = SimpleNamespace(keysym_to_keycodes=lambda sym: [(sym % 200, 0)], sync=lambda: None)
    backend._shift = 50
    event = OSEvent("unicode", text="abcdefghijklmnopqrst")
    with pytest.raises(RuntimeError):
        backend.post(event)
    assert event.typed == 13


def test_portal_backend_click_type_press_and_scroll():
    s = FakeSession()
    b = PortalBackend(session=s)
    b.gate = lambda: None
    _post_line(b, "click 640 360")
    assert s.calls == [("move", 960.8, 540.8), ("move", 960.8, 540.8), ("button", "left", True),
                       ("move", 960.8, 540.8), ("button", "left", False)]
    s.calls.clear()
    _post_line(b, 'type "Hé"')
    assert s.calls == [("key", 0x48, True), ("key", 0x48, False), ("key", 0xE9, True), ("key", 0xE9, False)]
    s.calls.clear()
    _post_line(b, "press ctrl+l")
    assert s.calls == [("key", 0xFFE3, True), ("key", ord("l"), True), ("key", ord("l"), False), ("key", 0xFFE3, False)]
    s.calls.clear()
    _post_line(b, "scroll 640 360 0 120")  # 120 px down -> 3 lines down
    assert s.calls[-1] == ("scroll", 0, 3)
    s.calls.clear()
    b.post(OSEvent("key_down", key="fn", keycode=63))  # no Linux equivalent: skipped
    assert s.calls == []


def _bare_session(reply):
    from do_it.linux import portal

    class Conn:
        def send_and_get_reply(self, msg, timeout):
            return reply(msg)

        def close(self):
            pass

    s = object.__new__(portal.PortalSession)
    s.handle, s.closed, s.conn, s._lock = "", False, Conn(), __import__("threading").Lock()
    return s


def test_kde_scroll_sends_whole_wheel_notches(monkeypatch):
    sent = []
    s = _bare_session(lambda msg: sent.append(msg.body[-1]))
    monkeypatch.setattr("do_it.linux.portal.call", lambda conn, msg, t: conn.send_and_get_reply(msg, t))
    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: None)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    s.scroll(0, 3)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    s.scroll(0, 3)
    assert sent == [45, 3]


def test_an_ended_portal_session_is_replaced(monkeypatch):
    from desk import granted
    from do_it.control import Grant

    from jeepney.wrappers import DBusErrorResponse

    from do_it.linux import portal

    class Gone:
        header = type("H", (), {"fields": {}})()
        body = ("Invalid session",)

    def refuse(msg):
        raise DBusErrorResponse(Gone())

    dead = _bare_session(refuse)
    monkeypatch.setattr("do_it.linux.portal.call", lambda conn, msg, t: conn.send_and_get_reply(msg, t))
    with pytest.raises(portal.PortalError, match="ended the session"):
        dead.button("left", True)
    assert dead.closed
    fresh = FakeSession()
    b = PortalBackend(session=dead)
    hands = granted(b)
    port, lease = hands.port, hands.authority.post(Grant()).lease

    def shared(input):
        assert not port.lock.locked(), "the portal reopened under the port lock"
        return fresh

    monkeypatch.setattr(portal, "shared", shared)
    port.emit(allowed(lease), OSEvent("mouse_down", 1.0, 1.0, button="left"))
    assert b.s is fresh and fresh.calls[-1] == ("button", "left", True)


def test_portal_keysyms_pipelines_no_reply_except_final_fence(monkeypatch):
    from jeepney.low_level import MessageFlag

    from do_it.linux import portal

    sent, replied = [], []

    class Conn:
        def send(self, msg):
            sent.append((msg.header.flags, msg.body[2], msg.body[3]))

        def send_and_get_reply(self, msg, timeout):
            replied.append((msg.header.flags, msg.body[2], msg.body[3]))
            return ()

        def close(self):
            pass

    s = object.__new__(portal.PortalSession)
    s.handle, s.closed, s.conn, s._lock = "/s/1", False, Conn(), __import__("threading").Lock()
    monkeypatch.setattr("do_it.linux.portal.call", lambda conn, msg, t: conn.send_and_get_reply(msg, t))
    b = PortalBackend(session=s)
    b.gate = lambda: None
    ev = OSEvent("unicode", text="Hi")
    b.post(ev)
    assert ev.typed == 2
    assert sent == [
        (MessageFlag.no_reply_expected, ord("H"), 1),
        (MessageFlag.no_reply_expected, ord("H"), 0),
        (MessageFlag.no_reply_expected, ord("i"), 1),
    ]
    assert replied == [(MessageFlag(0), ord("i"), 0)]


# ----------------------------------------------------------------- monitor
PROC_DEVICES = """I: Bus=0011 Vendor=0001 Product=0001 Version=ab83
N: Name="AT Translated Set 2 keyboard"
S: Sysfs=/devices/platform/i8042/serio0/input/input3
H: Handlers=sysrq kbd leds event3
B: KEY=402000000 3803078f800d001 feffffdfffefffff fffffffffffffffe

I: Bus=0018 Vendor=06cb Product=ce26 Version=0100
N: Name="SYNA Touchpad"
S: Sysfs=/devices/pci0000:00/i2c/input/input12
H: Handlers=event9 mouse1
B: KEY=e520 10000 0 0 0 0

I: Bus=0003 Vendor=0000 Product=0000 Version=0000
N: Name="ydotoold virtual device"
S: Sysfs=/devices/virtual/input/input30
H: Handlers=sysrq kbd event20 mouse3
B: KEY=7 ffffffffffffffff ffffffffffffffff

I: Bus=0019 Vendor=0000 Product=0005 Version=0000
N: Name="Lid Switch"
S: Sysfs=/devices/LNXSYSTM:00/input/input0
H: Handlers=event0
"""


def test_proc_devices_keeps_keyboards_and_pointers_virtual_ones_too():
    # Bluetooth LE keyboards and keyd/kanata remappers are virtual devices:
    # dropping them would make Esc twice deaf to the user's real keyboard.
    assert parse_proc_devices(PROC_DEVICES) == [
        ("AT Translated Set 2 keyboard", "/dev/input/event3", True),
        ("SYNA Touchpad", "/dev/input/event9", False),
        ("ydotoold virtual device", "/dev/input/event20", True),
    ]


def _fifo_devices(tmp_path, monkeypatch, *devices):
    from do_it.linux import monitor

    listed = []
    for name, esc in devices:
        path = tmp_path / name
        os.mkfifo(path)
        listed.append(monitor.Device(name, str(path), esc))
    monkeypatch.setattr(monitor, "input_devices", lambda: (list(listed), []))
    return listed


def test_the_watcher_refuses_when_no_keyboard_with_esc_is_readable(tmp_path, monkeypatch):
    from do_it.linux.monitor import EvdevReader

    _fifo_devices(tmp_path, monkeypatch, ("touchpad", False))
    with pytest.raises(PermissionError, match="Esc"):
        EvdevReader(lambda *a: None)


def test_a_keyboard_plugged_in_later_can_still_stop_the_agent(tmp_path, monkeypatch):
    import threading

    from do_it.linux import monitor

    listed = _fifo_devices(tmp_path, monkeypatch, ("laptop keyboard", True))
    monkeypatch.setattr(monitor, "RESCAN_S", 0.05)
    seen = []
    reader = monitor.EvdevReader(lambda kind, key, tagged, t: seen.append((kind, key)))
    thread = threading.Thread(target=reader.run)
    thread.start()
    try:
        path = tmp_path / "bluetooth keyboard"
        os.mkfifo(path)
        listed.append(monitor.Device("bluetooth keyboard", str(path), True))
        writer = os.open(path, os.O_RDWR)
        time.sleep(0.3)
        os.write(writer, monitor.EVENT.pack(0, 0, EV_KEY, KEY_ESC, 1))
        deadline = time.monotonic() + 3
        while not seen and time.monotonic() < deadline:
            time.sleep(0.02)
        os.close(writer)
    finally:
        reader.stop()
        thread.join(3)
    assert seen == [("key_down", "escape")]


def test_a_watcher_that_dies_stops_the_agent(monkeypatch):
    from do_it.act.interrupt import UserInputMonitor
    from do_it.control import Interrupt, Source

    class Dies:
        name = "evdev"

        def run(self):
            raise OSError("device gone")

        def stop(self):
            pass

    monkeypatch.setattr("do_it.linux.monitor.make_reader", lambda feed: Dies())
    seen = []
    m = UserInputMonitor(seen.append).start()
    m._thread.join(2)
    assert [(c.interrupt, c.source) for c in seen] == [(Interrupt.STOP, Source.WATCHER_DIED)]
    assert "device gone" in m.error


def test_evdev_events_are_classified():
    assert classify(EV_KEY, KEY_ESC, 1) == ("key_down", "escape")
    assert classify(EV_KEY, KEY_ESC, 0) is None  # release
    assert classify(EV_KEY, KEY_ESC, 2) is None  # autorepeat
    assert classify(EV_KEY, 30, 1) == ("key_down", None)
    assert classify(EV_KEY, 125, 1) == ("key_down", "super") and classify(EV_KEY, 125, 0) == ("key_up", "super")
    assert classify(EV_KEY, 44, 1) == ("key_down", "z")
    assert classify(EV_KEY, 0x110, 1) == ("mouse_down", None)
    assert classify(EV_KEY, 0x14A, 1) is None  # BTN_TOUCH: a finger landing is not a click
    assert classify(EV_REL, REL_WHEEL, -1) == ("scroll", None)
    assert classify(EV_REL, 0, 3) == ("mouse_move", None)
    assert classify(EV_ABS, 0, 500) is None  # absolute travel is measured per device (Touch)
    assert classify(0, 0, 0) is None  # EV_SYN


def _touchpad_frames(touch, frames):
    """Feed (t, [(type, code, value), ...]) frames, each ended by SYN_REPORT; return what they meant."""
    out = []
    for t, events in frames:
        for etype, code, value in [*events, (0, 0, 0)]:
            if kind := touch.feed(etype, code, value, t):
                out.append((t, kind))
    return out


BTN_TOUCH, ABS_X, ABS_Y, ABS_MT_TRACKING_ID = 0x14A, 0, 1, 57


def test_a_finger_landing_or_resting_on_the_touchpad_is_not_input():
    from do_it.linux.monitor import Touch

    touch = Touch(12, 12)  # this laptop's touchpad: 12 units per mm
    lands = [(0.0, [(EV_ABS, ABS_MT_TRACKING_ID, 17), (EV_KEY, BTN_TOUCH, 1), (EV_ABS, ABS_X, 700), (EV_ABS, ABS_Y, 400)])]
    rests = [(0.4 + i * 0.01, [(EV_ABS, ABS_X, 700 + i % 3), (EV_ABS, ABS_Y, 400 - i % 2)]) for i in range(50)]
    lifts = [(1.5, [(EV_ABS, ABS_MT_TRACKING_ID, -1), (EV_KEY, BTN_TOUCH, 0)])]
    assert _touchpad_frames(touch, lands + rests + lifts) == []
    lands_far_away = [(2.0, [(EV_KEY, BTN_TOUCH, 1), (EV_ABS, ABS_X, 100), (EV_ABS, ABS_Y, 900)])]
    assert _touchpad_frames(touch, lands_far_away) == [], "a new touch is not travel from where the last one lifted"


def test_a_finger_moving_a_millimetre_on_the_touchpad_takes_over():
    from do_it.linux.monitor import Touch

    touch = Touch(12, 12)
    frames = [(0.0, [(EV_KEY, BTN_TOUCH, 1), (EV_ABS, ABS_X, 700), (EV_ABS, ABS_Y, 400)])]
    frames += [(0.01 * i, [(EV_ABS, ABS_X, 700 + 3 * i)]) for i in range(1, 6)]
    assert _touchpad_frames(touch, frames) == [(0.04, "mouse_move")]  # 12 units = 1 mm after 4 frames


def test_a_tap_on_the_touchpad_is_a_click():
    from do_it.linux.monitor import Touch

    touch = Touch(12, 12)
    tap = [(0.0, [(EV_KEY, BTN_TOUCH, 1), (EV_ABS, ABS_X, 700), (EV_ABS, ABS_Y, 400)]),
           (0.12, [(EV_KEY, BTN_TOUCH, 0)])]
    assert _touchpad_frames(touch, tap) == [(0.12, "mouse_down")]


@pytest.mark.skipif(not LINUX, reason="Linux reader path")
def test_monitor_esc_twice_stops_through_the_linux_reader(monkeypatch):
    from do_it.act.interrupt import UserInputMonitor
    from do_it.control import Interrupt, Source
    from do_it.linux import monitor as lmonitor

    class Reader:
        name = "fake"

        def __init__(self, feed):
            self.feed = feed

        def run(self):
            self.feed("mouse_move", None, False, 1.0)
            self.feed("key_down", "escape", True, 1.1)  # our own Esc: ignored
            self.feed("key_down", "escape", False, 1.2)
            self.feed("key_down", "escape", False, 1.3)

        def stop(self):
            pass

    monkeypatch.setattr(lmonitor, "make_reader", Reader)
    seen = []
    m = UserInputMonitor(seen.append).start()
    m._thread.join(2)
    assert m.error is None and m.backend == "fake"
    assert [(c.source, c.kernel_mono) for c in seen][-1] == (Source.ESC_TWICE, 1.3)
    assert seen[-1].interrupt is Interrupt.STOP and m.user_events == 3  # the move and both Escs


# ------------------------------------------------------------ doctor, safety
def test_linux_doctor_fixes_and_notes():
    assert INPUT_GROUP_FIX in fix_for("Input monitor", "wayland")
    assert "RemoteDesktop portal" in fix_for("Input control", "wayland")
    assert "XTEST" in fix_for("Input control", "x11")
    assert "gst-plugin-pipewire" in fix_for("Screen capture", "wayland")
    assert "ssh" in fix_for("Screen capture", "unknown")
    assert fix_for("Session", "wayland") is None
    out = notes([("Screen capture", "ok", "spectacle (one screenshot per frame)"),
                 ("Accessibility", "ok", "AT-SPI, 0 app(s) publish their controls")])
    assert len(out) == 2 and "pipewire" in out[0].lower() and "IsEnabled" in out[1]


@pytest.mark.skipif(not LINUX, reason="Linux doctor wording")
def test_doctor_fixes_on_linux_use_linux_words():
    from do_it.cli import doctor_fixes
    from do_it.config import Config

    perms = [("Session", "wayland", "kde"), ("Input monitor", "MISSING", ""), ("Accessibility", "ok", "")]
    fixes = doctor_fixes(perms, set(), {"ollama"}, Config(provider="ollama:llama3", decider="local"))
    assert fixes == [fix_for("Input monitor")]
    assert "System Settings" not in fixes[0]


def judged(line, where=Where()):
    return check(Act(parse_line(line), where))


def test_linux_shortcuts_pass_the_safety_rules():
    for line in ("press ctrl+q", "press shift+del", "press ctrl+alt+backspace", "press ctrl+alt+esc"):
        v = judged(line)
        assert isinstance(v, Escalate) and v.consequence, line
    for line in ("press ctrl+l", "press alt+tab", "press super", "press ctrl+shift+t", "press alt+f4"):
        assert judged(line) == Pass(), line  # alt+f4 asks the window to close: an app with unsaved work asks for itself
    if LINUX:  # middle click pastes the PRIMARY selection
        assert isinstance(judged("click 10 10 middle"), Escalate)


@pytest.mark.skipif(not LINUX, reason="Linux desktop shortcuts")
def test_desktop_shortcuts_that_lock_switch_or_log_out_need_confirmation():
    for line in ("press super+l", "press ctrl+alt+l", "press ctrl+alt+f3", "press alt+f2", "press alt+space",
                 "press ctrl+alt+t", "press ctrl+alt+shift+pagedown", "press ctrl+alt+shift+del"):
        v = judged(line)
        assert isinstance(v, Escalate) and v.consequence, line


def test_shell_text_that_wipes_or_escalates_is_refused():
    for text in ("rm -r -f ~", "rm --recursive --force /", "pkexec bash", "doas sh", "su -", "shutdown now",
                 "systemctl poweroff", "kill -9 -1", "chmod -R 777 /", "shred -u secrets"):
        assert isinstance(judged(f'type "{text}"'), Deny), text
    assert not isinstance(judged('type "supper at six"'), Deny)


def test_a_drag_stops_the_moment_the_user_grabs_the_mouse():
    import threading
    import time

    from desk import granted

    from do_it.act.events import DryRunBackend
    from do_it.control import Cause, Interrupt, Source
    from do_it.types import DisplayGeometry, Frame

    class Hand(DryRunBackend):
        def post(self, e):
            super().post(e)
            if len(self.posted) == 3:  # the input watcher's thread sees the user's mouse move, mid-write
                epoch = hands.authority.epoch
                threading.Thread(target=hands.authority.interrupt, args=(Cause(Interrupt.TAKEOVER, Source.MOUSE),)).start()
                while hands.authority.epoch == epoch:  # the bump needs no lock this write holds
                    time.sleep(0.001)

    hands = granted(Hand(), live=True)
    frame = Frame(b"", 100, 100, 0, display=DisplayGeometry(1, 0, 0, 100, 100, 1))
    res = asyncio.run(hands.execute(parse_line("drag 10 10 90 90"), frame))
    assert res.error == "the user took over"
    moves = [e for e in hands.port.backend.posted if e.kind == "mouse_drag"]
    assert len(moves) < 3 and hands.held.button is None


@pytest.mark.skipif(not LINUX, reason="Linux capture selection")
def test_linux_capture_never_ignores_exclude_app():
    from do_it.capture.backends import CaptureError, make_backend

    with pytest.raises(CaptureError, match="cannot hide single apps"):
        make_backend("auto", ["com.example.secret"])


def test_session_type_from_environment(monkeypatch):
    for var in ("XDG_SESSION_TYPE", "WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    assert session_type() == "unknown"
    monkeypatch.setenv("DISPLAY", ":0")
    assert session_type() == "x11"
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert session_type() == "wayland"
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    assert session_type() == "x11"


# ------------------------------------------------------------- portal state
def test_refused_dialog_is_not_shown_again(monkeypatch):
    from do_it.linux import portal

    calls = []

    def refuse(**kw):
        calls.append(kw)
        raise PortalError("Start was cancelled in the desktop's dialog")

    monkeypatch.setattr(portal, "_shared", None)
    monkeypatch.setattr(portal, "_refused", None)
    monkeypatch.setattr(portal, "PortalSession", refuse)
    for _ in range(3):
        with pytest.raises(PortalError, match="cancelled"):
            portal.shared(input=False)
    assert len(calls) == 1


def test_grant_without_control_is_not_remembered(monkeypatch, tmp_path):
    from do_it.linux import portal

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    portal._save_token("remote_desktop", "old")
    s = portal.PortalSession.__new__(portal.PortalSession)
    s.input, s.kind = True, "remote_desktop"
    answers = iter([{"session_handle": "/s"}, {}, {}, {"devices": 2, "streams": [(1, {})], "restore_token": "new"}])
    monkeypatch.setattr(s, "_request", lambda *a, **k: next(answers))
    monkeypatch.setattr(portal, "remote_desktop_info", lambda: {"version": 2, "AvailableDeviceTypes": 3})
    monkeypatch.setattr(portal, "screencast_info", lambda: {"version": 5})
    with pytest.raises(PortalError, match="not granted"):
        s._start(5)
    assert portal._load_token("remote_desktop") is None


# ------------------------------------------------------------- protected apps
def _desk(active, *wins):
    from do_it.linux.guard import parse_report

    return parse_report(__import__("json").dumps({"active": [active, ""], "wins": [list(w) for w in wins]}))


class Hand(DryRunBackend):
    name = "hand"


DESKTOP = ("plasmashell", "", 0, 0, 1920, 1080)
KONSOLE = ("konsole", "org.kde.konsole", 0, 32, 1920, 1048)
PANEL = ("plasmashell", "", 771, 1012, 378, 68)


def _guarded_by(desk, protected=("org.kde.konsole", "konsole")):
    from desk import granted

    from do_it.linux.guard import Guard

    hand = Hand()
    return granted(hand, guard=Guard(protected, desk=desk), live=True), hand


def _guarded(desk):
    return _guarded_by(lambda: desk)


def _run(hands, line):
    from do_it.types import Frame

    frame = Frame(b"", 1920, 1080, 0, display=DisplayGeometry(1, 0, 0, 1920, 1080, 1))
    return asyncio.run(hands.execute(parse_line(line), frame))


def test_nothing_is_typed_into_konsole_while_it_has_focus():
    backend, hand = _guarded(_desk("konsole", DESKTOP, KONSOLE, PANEL))
    for line in ('type "ls build"', "press ctrl+c", "press return"):
        res = _run(backend, line)
        assert res.error.startswith("refused: konsole is protected"), line
    assert not [e for e in hand.posted if e.kind == "unicode" or e.kind == "key_down" and e.key != "control"]


def test_clicks_on_konsole_are_refused_but_the_panel_above_it_is_fine():
    backend, hand = _guarded(_desk("konsole", DESKTOP, KONSOLE, PANEL))
    assert "protected" in _run(backend, "click 960 500").error
    assert "protected" in _run(backend, "scroll 960 500 0 200").error
    assert not [e for e in hand.posted if e.kind in ("mouse_down", "scroll")]
    assert _run(backend, "click 900 1040").error is None  # the dock, on top of Konsole
    assert [e.kind for e in hand.posted][-1] == "mouse_up"


def test_other_apps_are_driven_normally():
    firefox = ("firefox", "firefox", 0, 32, 1920, 1048)
    backend, hand = _guarded(_desk("firefox", DESKTOP, KONSOLE, firefox))
    assert _run(backend, "click 960 500").error is None
    assert _run(backend, 'type "weather"').error is None
    assert any(e.kind == "unicode" for e in hand.posted)


def test_when_kwin_cannot_answer_input_is_refused():
    def broken():
        raise TimeoutError("no reply")

    backend, hand = _guarded_by(broken, ["konsole"])
    assert "cannot check" in _run(backend, 'type "x"').error
    assert not [e for e in hand.posted if e.kind == "unicode"]


# ------------------------------------------------------------------- hyprland
WS1 = {"address": "1", "id": 1, "type": "normal", "name": "1"}
COMMS = {"address": "special:comms", "type": "special", "name": "special:comms"}
HYPR_MONITORS = [{"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1, "transform": 0,
                  "activeWorkspace": WS1, "specialWorkspace": {"address": "", "type": "", "name": ""}}]
HYPR_CLIENTS = [
    {"class": "chromium", "initialClass": "chromium", "at": [6, 46], "size": [949, 1028], "workspace": WS1,
     "floating": False, "pinned": False, "hidden": False, "mapped": True, "fullscreen": 0, "focusHistoryID": 1},
    {"class": "orca-ide", "initialClass": "orca-ide", "at": [6, 46], "size": [1908, 1028],
     "workspace": {"id": 2, "name": "2"}, "floating": False, "pinned": False, "hidden": False, "mapped": True,
     "fullscreen": 0, "focusHistoryID": 2},
    {"class": "org.kde.konsole", "initialClass": "org.kde.konsole", "at": [965, 46], "size": [949, 1028],
     "workspace": WS1, "floating": False, "pinned": False, "hidden": False, "mapped": True, "fullscreen": 0,
     "focusHistoryID": 0},
    # Hyprland 0.57 gives special workspaces no "id". Hidden, it must not block anything.
    {"class": "org.kde.konsole", "initialClass": "org.kde.konsole", "at": [0, 0], "size": [1920, 1080],
     "workspace": COMMS, "floating": False, "pinned": False, "hidden": False, "mapped": True, "fullscreen": 0,
     "focusHistoryID": 3},
]
HYPR_BINDS = [{"modmask": 64, "key": "2", "mouse": False, "non_consuming": False, "submap": ""},
              {"modmask": 64, "key": "mouse:272", "mouse": True, "non_consuming": False, "submap": ""}]


def _hypr_guard(active="org.kde.konsole", monitors=HYPR_MONITORS):
    from do_it.linux.hyprland import build_desk

    desk = build_desk({"class": active, "initialClass": active}, monitors, HYPR_CLIENTS, HYPR_BINDS)
    return _guarded(desk)


def test_hyprland_konsole_tiled_beside_chromium():
    backend, hand = _hypr_guard()
    assert "protected" in _run(backend, "click 1400 500").error  # Konsole's half
    assert "protected" in _run(backend, 'type "ls"').error  # Konsole has focus
    assert _run(backend, "click 400 500").error is None  # Chromium's half
    assert _run(backend, "click 1400 30").error is None  # above Konsole's top edge
    assert not [e for e in hand.posted if e.kind == "unicode"]


def test_hyprland_shown_special_workspace_covers_the_screen():
    backend, _ = _hypr_guard(active="chromium", monitors=[{**HYPR_MONITORS[0], "specialWorkspace": COMMS}])
    assert "protected" in _run(backend, "click 400 500").error


def test_hyprland_combos_hyprland_keeps_pass_even_with_konsole_focused():
    backend, hand = _hypr_guard()
    assert _run(backend, "press super+2").error is None  # switch workspace: never reaches Konsole
    assert "protected" in _run(backend, "press ctrl+c").error
    assert [e.key for e in hand.posted if e.kind == "key_down"] == ["cmd", "2", "control"]


def test_hyprland_names_the_window_under_a_point_and_the_one_with_the_keyboard(monkeypatch):
    from do_it.linux import hyprland

    ours = {**HYPR_CLIENTS[0], "class": "do-it-card", "at": [0, 0], "size": [1920, 1080], "focusHistoryID": -1}
    answers = {"j/monitors": HYPR_MONITORS, "j/clients": [*HYPR_CLIENTS, ours],
               "j/activewindow": {"class": "org.kde.konsole", "title": "zsh"}}
    monkeypatch.setattr(hyprland, "ask", lambda command, path=None: answers[command])
    assert hyprland.window_at((400, 500), "sock")["class"] == "chromium"
    assert hyprland.window_at((1400, 500), "sock")["class"] == "org.kde.konsole"
    assert hyprland.window_at((1915, 20), "sock") is None
    assert hyprland.window_at(None, "sock")["title"] == "zsh"


def test_hyprland_layout_spans_all_monitors():
    from do_it.linux.hyprland import layout

    mons = [{"x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 1.5, "transform": 0},
            {"x": -1080, "y": -200, "width": 1920, "height": 1080, "scale": 1, "transform": 1}]
    assert layout(mons) == (-1080, -200, 3000, 1920)


def test_desktop_prefers_a_running_hyprland(monkeypatch):
    from do_it.linux import desktop

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: "/run/hypr/x/.socket.sock")
    assert desktop() == "hyprland"
    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: None)
    assert desktop() == "kde"


def test_hyprland_key_plan_reads_its_layout_and_keeps_extras_off_bound_keys(monkeypatch):
    try:
        __import__("ctypes").CDLL("libxkbcommon.so.0")
    except OSError:
        pytest.skip("libxkbcommon not installed")
    from do_it.linux import hyprland
    from do_it.linux.xkb import keysym_from_name

    answers = {
        "j/getoption input:kb_layout": {"str": "us"}, "j/getoption input:kb_variant": {"str": "[[EMPTY]]"},
        "j/getoption input:kb_model": {"str": ""}, "j/getoption input:kb_options": {"str": "grp:alt_shift_toggle"},
        "j/getoption input:kb_rules": {"str": ""}, "j/getoption input:kb_file": {"str": "[[EMPTY]]"},
        "j/binds": [{"key": "XF86AudioMute", "modmask": 0, "mouse": False, "keycode": 0},
                    {"key": "code:172", "modmask": 0, "mouse": False, "keycode": 0},
                    {"key": "mouse:272", "modmask": 64, "mouse": True, "keycode": 0}],
    }
    monkeypatch.setattr(hyprland, "ask", lambda cmd, path=None: answers[cmd])
    plan = hyprland.key_plan()
    mute = keysym_from_name("XF86AudioMute")
    assert plan.where[0xFFEB] == (133, 0) and plan.where[0x70] == (33, 0)
    assert plan.where[mute][0] not in plan.extra and 172 not in plan.extra


def _hypr_desk(monkeypatch, exclusive_layers, active="org.kde.konsole"):
    """HyprDesk over a fake IPC; `exclusive_layers` is what Hyprland's Lua says, or an Exception."""
    from do_it.linux import hyprland

    answers = {"j/activewindow": {"class": active, "initialClass": active}, "j/monitors": HYPR_MONITORS,
               "j/clients": HYPR_CLIENTS, "j/binds": HYPR_BINDS}

    def ask(cmd, path=None):
        if cmd in answers:
            return answers[cmd]
        assert cmd.startswith("repl "), cmd  # j/layers leaves keyboard interactivity out; hl.get_layers() has it
        if isinstance(exclusive_layers, Exception):
            raise exclusive_layers
        return exclusive_layers

    monkeypatch.setattr(hyprland, "socket_path", lambda: "/run/hypr/x/.socket.sock")
    monkeypatch.setattr(hyprland, "ask", ask)
    return _guarded_by(hyprland.HyprDesk())


def test_hyprland_keys_go_to_a_layer_that_holds_the_keyboard_exclusively(monkeypatch):
    # The Alt+Tab switcher, a session menu or a polkit prompt: while one is up Hyprland gives no window the keyboard.
    backend, hand = _hypr_desk(monkeypatch, exclusive_layers=1)
    assert _run(backend, "press down").error is None
    assert _run(backend, 'type "firefox"').error is None
    assert "protected" in _run(backend, "click 1400 500").error  # the pointer still sees Konsole


def test_hyprland_keys_stay_refused_when_no_layer_surely_has_the_keyboard(monkeypatch):
    # An on-demand layer (the launcher) may or may not hold the keyboard; Hyprland does not say. Konsole stays safe.
    backend, hand = _hypr_desk(monkeypatch, exclusive_layers=0)
    assert "protected" in _run(backend, 'type "firefox"').error
    backend, hand = _hypr_desk(monkeypatch, exclusive_layers=ValueError("eval is only supported with lua"))
    assert "cannot check" in _run(backend, 'type "firefox"').error
    assert not [e for e in hand.posted if e.kind == "unicode"]


DESK_CLIENTS = [
    {"class": "orca-ide", "title": "Orca", "workspace": COMMS, "mapped": True, "focusHistoryID": 0, "stableId": "a"},
    {"class": "teams-for-linux", "title": "Chat | Radhika | Microsoft Teams with a very long title indeed",
     "workspace": {"id": 3, "name": "3"}, "mapped": True, "focusHistoryID": 1, "stableId": "9"},
    {"class": "do-it-overlay", "title": "do-it-overlay", "workspace": WS1, "mapped": True, "focusHistoryID": 2,
     "stableId": "1f"},
    {"class": "org.mozilla.firefox", "title": "Mozilla Firefox", "workspace": {"id": 4, "name": "4"}, "mapped": True,
     "focusHistoryID": 3, "stableId": "1e"},
    {"class": "code", "title": "notes.md", "workspace": WS1, "mapped": True, "focusHistoryID": 4, "stableId": "2"},
]
DESK_BINDS = [
    {"modmask": 64, "key": "1", "mouse": False, "description": "Workspace 1"},
    {"modmask": 64, "key": "4", "mouse": False, "description": "Workspace 4"},
    {"modmask": 65, "key": "4", "mouse": False, "description": "Move window to workspace 4"},
    {"modmask": 8, "key": "Tab", "mouse": False, "description": "Window switcher, every workspace"},
    {"modmask": 65, "key": "D", "mouse": False, "description": "Comms workspace"},
    {"modmask": 64, "key": "mouse_down", "mouse": False, "description": "Next workspace (scroll)"},
    {"modmask": 64, "key": "Return", "mouse": False, "description": "Terminal"},
    {"modmask": 64, "key": "Q", "mouse": False, "description": ""},
]


def test_hyprland_summary_says_where_each_window_is_and_how_to_get_there(monkeypatch):
    from do_it.linux import hyprland

    answers = {"j/clients": DESK_CLIENTS, "j/binds": DESK_BINDS,
               "j/monitors": [{**HYPR_MONITORS[0], "specialWorkspace": COMMS}]}
    monkeypatch.setattr(hyprland, "ask", lambda cmd, path=None: answers[cmd])
    desk = hyprland.summary("/run/hypr/x/.socket.sock", keys=True)
    assert desk["on_screen"] == "workspace 1, with special:comms open over it"
    # Most recently focused first; Do It's own windows left out; the newest app marked.
    assert desk["windows"] == [
        'orca-ide "Orca" on special:comms (focused, on screen)',
        'teams-for-linux "Chat | Radhika | Microsoft Teams with a …" on 3',
        'org.mozilla.firefox "Mozilla Firefox" on 4 (newest)',
        'code "notes.md" on 1 (on screen)',
    ]
    assert desk["keys"] == ["super+1: Workspace 1", "super+4: Workspace 4", "alt+tab: Window switcher, every workspace",
                            "super+shift+d: Comms workspace"]
    assert "keys" not in hyprland.summary("/run/hypr/x/.socket.sock", keys=False)



def test_the_real_pointer_is_read_from_hyprland_in_logical_pixels(monkeypatch):
    from do_it.linux import hyprland

    monkeypatch.setattr(hyprland, "ask", lambda command, path=None: {"x": 1200.0, "y": 540} if command == "j/cursorpos" else None)
    assert hyprland.cursor_at() == (1200.0, 540.0)
