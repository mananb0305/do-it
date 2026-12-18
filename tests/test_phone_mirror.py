"""The mirror over a fake desk: scrcpy's pinned flags and app id, finding our window by pid, placing it once at the
right edge, the letterbox mapping ink draws with (portrait, landscape, HiDPI), and closing only our scrcpy."""
import re

import pytest

from do_it.config import PHONE_PROTECTED_APPS
from do_it.phone import _mirror
from do_it.phone._mirror import (HEIGHT, NAME_GAP, NAME_H, SCRCPY_CLASS, TITLE, Mirror, Window, content_rect, name_band,
                                 placement, scrcpy_args)
from do_it.phone._wire import Size
from do_it.phone.fakes import FakeChild

PORTRAIT = Size(720, 1560)
LANDSCAPE = Size(1560, 720)
S26 = Size(1440, 3120)  # the S26 Ultra's frame
LAPTOP = {"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1, "transform": 0,
          "reserved": [0, 30, 0, 0], "focused": True}
HIDPI = {"name": "eDP-1", "x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 2, "transform": 0,
         "reserved": [0, 30, 0, 0], "focused": True}


class Desk:
    """Hyprland as the mirror sees it: clients (the user's own scrcpy among them), monitors, and dispatches."""

    def __init__(self, monitors=(LAPTOP,), appear_after: int = 0, window_size=(360, 780), follow=False):
        """`follow`: our window goes where a move or a resize dispatch puts it (else it stays at 700,200)."""
        self.monitors_ = [dict(m) for m in monitors]
        self.follow, self.at = follow, [700, 200]
        self.spawned: list[list[str]] = []
        self.children: list[FakeChild] = []
        self.dispatched: list[str] = []
        self.others = [{"address": "0xuser", "pid": 1234, "class": "scrcpy", "at": [0, 0], "size": [300, 650],
                        "mapped": True, "hidden": False, "visible": True}]
        self.appear_after, self.reads, self.window_size = appear_after, 0, window_size
        self.exit_code: int | None = None

    def spawn(self, argv):
        self.spawned.append(argv)
        child = FakeChild(" ".join(argv))
        if self.exit_code is not None:
            child.kill()
            child._code = self.exit_code
        self.children.append(child)
        return child

    def clients(self):
        self.reads += 1
        ours = [{"address": "0xmirror", "pid": c.pid, "class": "scrcpy", "at": list(self.at),
                 "size": list(self.window_size), "mapped": True, "hidden": False, "visible": True}
                for c in self.children if c.poll() is None and self.reads > self.appear_after]
        return self.others + ours

    def monitors(self):
        return self.monitors_

    def dispatch(self, command):
        self.dispatched.append(command)
        if self.follow and (m := re.match(r"hl\.dsp\.window\.(move|resize)\(\{ x = (-?\d+), y = (-?\d+),", command)):
            if m[1] == "move":
                self.at = [int(m[2]), int(m[3])]
            else:
                self.window_size = (int(m[2]), int(m[3]))
        return "ok"


def _mirror_on(desk: Desk) -> Mirror:
    return Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=desk.clients, dispatch=desk.dispatch,
                  monitors=desk.monitors)


# ---- pure ------------------------------------------------------------------------------------------------------------
def test_the_mirror_runs_with_the_pinned_flags():
    args = scrcpy_args("R5CX00FAKE", 1600)
    for flag in ("--serial=R5CX00FAKE", "--shortcut-mod=rctrl", "--always-on-top", "--stay-awake", "--no-audio",
                 "--window-borderless", "--max-size=1600", "--max-fps=120", "--video-codec=h264",
                 "--video-buffer=0", "--render-driver=opengl", "--no-mipmaps", f"--window-title={TITLE}"):
        assert flag in args
    assert "--max-fps=60" in scrcpy_args("192.0.2.10:40123", 1280)
    assert "--window-title=Mine" in scrcpy_args("X", 800, title="Mine")


def test_the_mirrors_class_is_the_app_protected_while_a_phone_is_enabled():
    assert SCRCPY_CLASS == "scrcpy" and SCRCPY_CLASS in PHONE_PROTECTED_APPS


def test_a_portrait_phone_takes_the_right_edge_near_the_top_and_most_of_the_height():
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), S26)
    assert HEIGHT == 0.72 and (NAME_H, NAME_GAP) == (28.0, 6.0)
    assert (x, y, w, h) == pytest.approx((1563.08, 72.0, 348.92, 756.0), abs=0.01)
    assert w / h == pytest.approx(1440 / 3120)


def test_the_phones_name_sits_just_above_the_mirror_inside_the_work_area():
    rect = placement((0.0, 30.0, 1920.0, 1050.0), S26)
    x, y, w, h = name_band(rect)
    assert (x, w, h) == pytest.approx((rect[0], rect[2], NAME_H)) and y + h + NAME_GAP == pytest.approx(rect[1])
    assert y == pytest.approx(38.0), "the margin above it, below the bar"


def test_a_short_work_area_still_fits_the_name_and_the_mirror():
    x, y, w, h = placement((0.0, 0.0, 1000.0, 100.0), S26)
    assert y - NAME_GAP - NAME_H == pytest.approx(8.0) and y + h == pytest.approx(100.0 - 8.0)


def test_a_landscape_phone_is_held_to_the_right_side_clear_of_the_centre():
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), LANDSCAPE)
    assert w / h == pytest.approx(1560 / 720)
    assert x + w == pytest.approx(1912.0) and x > 1920 / 2 and y == pytest.approx(72.0)


def test_the_mirror_can_stand_at_the_left_the_centre_or_the_right_at_the_same_height():
    area = (0.0, 30.0, 1920.0, 1050.0)
    right = placement(area, S26)
    assert placement(area, S26, side="right") == right
    left, centre = placement(area, S26, side="left"), placement(area, S26, side="center")
    assert left[0] == pytest.approx(8.0) and left[1:] == right[1:]
    assert centre[0] + centre[2] / 2 == pytest.approx(960.0) and centre[1:] == right[1:]


def test_moving_the_mirror_places_it_again_and_it_stays_there_when_shown_again():
    desk = Desk(follow=True)
    m = _mirror_on(desk)
    m.show(S26)
    win = m.move(S26, "center")
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), S26, side="center")
    assert win.rect == pytest.approx((x, y, w, h)) and len(desk.spawned) == 1
    assert f'hl.dsp.window.move({{ x = {round(x)}, y = {round(y)}, "exact", window = "address:0xmirror" }})' \
        == desk.dispatched[-4]
    moved = len(desk.dispatched)
    assert m.show(S26).rect[0] == pytest.approx(round(x), abs=1) and len(desk.dispatched) == moved, "not moved back"
    m.close()
    m.show(S26)
    assert desk.dispatched[-4].startswith(f"hl.dsp.window.move({{ x = {round(x)},"), "shown again where it was put"


@pytest.mark.parametrize("window, size, picture", [
    ((1000.0, 0.0, 400.0, 1000.0), PORTRAIT, (1000.0, 66.67, 400.0, 866.67)),  # bars above and below
    ((0.0, 0.0, 400.0, 400.0), PORTRAIT, (107.69, 0.0, 184.62, 400.0)),  # bars left and right
    ((1500.0, 100.0, 400.0, 400.0), LANDSCAPE, (1500.0, 207.69, 400.0, 184.62)),  # a rotated phone in a square window
    ((10.0, 20.0, 360.0, 780.0), PORTRAIT, (10.0, 20.0, 360.0, 780.0)),  # the exact aspect: no bars
])
def test_the_picture_is_letterboxed_in_the_window(window, size, picture):
    assert content_rect(window, size) == pytest.approx(picture, abs=0.01)


# ---- show ------------------------------------------------------------------------------------------------------------
def test_show_starts_scrcpy_with_a_fixed_app_id_finds_ours_by_pid_and_places_it():
    desk = Desk(appear_after=2)
    m = _mirror_on(desk)
    win = m.show(PORTRAIT)
    assert isinstance(win, Window) and win.address == "0xmirror" and win.pid == desk.children[0].pid
    argv = desk.spawned[0]
    assert argv[:3] == ["env", f"SDL_APP_ID={SCRCPY_CLASS}", "scrcpy"] and argv[3:] == scrcpy_args("R5CX00FAKE", 1600)
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), PORTRAIT)
    assert win.rect == pytest.approx((x, y, w, h), abs=1)
    assert desk.dispatched == [
        'hl.dsp.window.float({ action = "enable", window = "address:0xmirror" })',
        f'hl.dsp.window.resize({{ x = {round(w)}, y = {round(h)}, "exact", window = "address:0xmirror" }})',
        f'hl.dsp.window.move({{ x = {round(x)}, y = {round(y)}, "exact", window = "address:0xmirror" }})',
        'hl.dsp.window.pin({ action = "enable", window = "address:0xmirror" })',
        'hl.dsp.window.set_prop({ prop = "rounding", value = 10, window = "address:0xmirror" })',
        'hl.dsp.window.set_prop({ prop = "border_size", value = 0, window = "address:0xmirror" })',
    ]
    assert all("0xuser" not in d for d in desk.dispatched)


def test_a_tiled_window_is_sized_to_the_phones_frame_so_the_picture_fills_it():
    desk = Desk(window_size=(770, 840))
    win = _mirror_on(desk).show(S26)
    assert win.rect[2] / win.rect[3] == pytest.approx(1440 / 3120)
    assert content_rect(win.rect, S26) == pytest.approx(win.rect), "no black bars"
    assert 'hl.dsp.window.resize({ x = 349, y = 756, "exact", window = "address:0xmirror" })' in desk.dispatched
    assert 'hl.dsp.window.move({ x = 1563, y = 72, "exact", window = "address:0xmirror" })' in desk.dispatched


def test_show_again_neither_starts_nor_moves_it():
    desk = Desk()
    m = _mirror_on(desk)
    m.show(PORTRAIT)
    again = m.show(PORTRAIT)
    assert isinstance(again, Window) and len(desk.spawned) == 1 and len(desk.dispatched) == 6


def test_a_mirror_that_died_is_started_again():
    desk = Desk()
    m = _mirror_on(desk)
    m.show(PORTRAIT)
    desk.children[0].kill()
    assert isinstance(m.show(PORTRAIT), Window) and len(desk.spawned) == 2


def test_hidpi_places_in_logical_points():
    desk = Desk(monitors=(HIDPI,))
    win = _mirror_on(desk).show(PORTRAIT)
    x, y, w, h = win.rect
    assert (y, h) == pytest.approx((72.0, HEIGHT * (1800 / 2 - 30))) and x + w == pytest.approx(2880 / 2 - 8)


def test_a_rotated_monitor_swaps_its_sides_and_a_narrow_one_keeps_most_of_its_width():
    desk = Desk(monitors=({**LAPTOP, "transform": 1},))
    x, y, w, h = _mirror_on(desk).show(PORTRAIT).rect
    assert x + w == pytest.approx(1080 - 8) and y == pytest.approx(72.0)
    assert w == pytest.approx(0.4 * 1080) and h == pytest.approx(w * 1560 / 720)


def test_scrcpy_that_exits_is_why_not(monkeypatch):
    desk = Desk()
    desk.exit_code = 127
    got = _mirror_on(desk).show(PORTRAIT)
    assert isinstance(got, str) and "scrcpy" in got and desk.dispatched == []


def test_no_hyprland_is_why_not():
    desk = Desk()

    def gone():
        raise OSError("no socket")

    m = Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=gone, dispatch=desk.dispatch, monitors=desk.monitors)
    got = m.show(PORTRAIT)
    assert isinstance(got, str) and "Hyprland" in got and "KWin" in got


def test_a_window_that_never_appears_is_why_not(monkeypatch):
    monkeypatch.setattr(_mirror, "FIND_TIMEOUT_S", 0.2)
    desk = Desk(appear_after=10 ** 6)
    got = _mirror_on(desk).show(PORTRAIT)
    assert isinstance(got, str) and desk.dispatched == []


def test_a_refused_dispatch_still_shows_the_mirror():
    desk = Desk()

    def refuse(command):
        raise RuntimeError("hyprland refused")

    m = Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=desk.clients, dispatch=refuse, monitors=desk.monitors)
    assert isinstance(m.show(PORTRAIT), Window)


# ---- corners ---------------------------------------------------------------------------------------------------------
def _rounding(desk: Desk) -> list[str]:
    return [d for d in desk.dispatched if 'prop = "rounding"' in d]


@pytest.mark.parametrize("corner, radius", [
    (29 / 1440, 7),  # a phone with tighter corners than the cap: its own, at the mirror's 349-point width
    (None, 10),  # a phone that declares none: 0.03 of the mirror's width
    (108 / 1440, 10),  # Android's reported curve reads rounder than the phone looks: held to 0.03 of the width
])
def test_the_mirror_has_the_phones_corners_held_to_a_tight_one(corner, radius):
    desk = Desk()
    Mirror("R5CX00FAKE", 1600, corner=corner, spawn=desk.spawn, clients=desk.clients, dispatch=desk.dispatch,
           monitors=desk.monitors).show(S26)
    assert _rounding(desk) == [
        f'hl.dsp.window.set_prop({{ prop = "rounding", value = {radius}, window = "address:0xmirror" }})']


def test_a_landscape_mirror_rounds_by_its_shorter_side():
    desk = Desk()
    win = _mirror_on(desk).show(LANDSCAPE)
    assert win.rect[3] < win.rect[2]
    assert f"value = {round(0.03 * win.rect[3])}," in _rounding(desk)[0]


def test_the_mirror_has_no_border_round_it():
    desk = Desk()
    _mirror_on(desk).show(S26)
    assert 'hl.dsp.window.set_prop({ prop = "border_size", value = 0, window = "address:0xmirror" })' \
        in desk.dispatched


# ---- mapping ---------------------------------------------------------------------------------------------------------
def test_a_closed_mirror_leaves_no_zombie():
    desk = Desk()
    mirror = _mirror_on(desk)
    assert mirror.show(PORTRAIT) is not None
    mirror.close()
    assert desk.children and all(c.poll() is not None and c.waited for c in desk.children)


def test_mapping_puts_phone_pixels_on_the_mirrors_picture():
    desk = Desk(window_size=(400, 1000))
    m = _mirror_on(desk)
    m.show(PORTRAIT)
    mapping = m.mapping(PORTRAIT)
    win = m.window()
    px, py, pw, ph = content_rect(win.rect, PORTRAIT)
    gx, gy = mapping.to_global(0, 0)
    assert px <= gx < px + 1 and py <= gy < py + 1
    gx, gy = mapping.to_global(PORTRAIT.width - 1, PORTRAIT.height - 1)
    assert px + pw - 1 < gx <= px + pw and py + ph - 1 < gy <= py + ph
    assert mapping.to_shot(px + pw / 2, py + ph / 2) == (PORTRAIT.width // 2, PORTRAIT.height // 2)


def test_mapping_of_a_landscape_phone_in_a_portrait_window():
    desk = Desk(window_size=(400, 1000))
    m = _mirror_on(desk)
    m.show(PORTRAIT)
    mapping = m.mapping(LANDSCAPE)
    win = m.window()
    x, y, w, h = win.rect
    gx, gy = mapping.to_global(LANDSCAPE.width // 2, LANDSCAPE.height // 2)
    assert gx == pytest.approx(x + w / 2, abs=1) and gy == pytest.approx(y + h / 2, abs=1)
    assert mapping.to_shot(x + w / 2, y + 5) is None  # the bar above the picture is not the phone


def test_no_mirror_on_screen_is_no_mapping():
    desk = Desk()
    m = _mirror_on(desk)
    assert m.window() is None and m.mapping(PORTRAIT) is None
    m.show(PORTRAIT)
    desk.children[0].kill()
    assert m.mapping(PORTRAIT) is None


def test_a_hidden_mirror_is_not_visible_and_has_no_mapping():
    desk = Desk()
    m = _mirror_on(desk)
    m.show(PORTRAIT)
    real = desk.clients
    desk.clients = lambda: [dict(c, visible=False) if c["address"] == "0xmirror" else c for c in real()]
    m.clients = desk.clients
    assert m.window().visible is False and m.mapping(PORTRAIT) is None


# ---- close -----------------------------------------------------------------------------------------------------------
def test_the_title_is_the_one_it_was_made_with():
    desk = Desk()
    Mirror("R5CX00FAKE", 1600, title="Galaxy S26 Ultra", spawn=desk.spawn, clients=desk.clients,
           dispatch=desk.dispatch, monitors=desk.monitors).show(PORTRAIT)
    assert "--window-title=Galaxy S26 Ultra" in desk.spawned[0]


def test_close_ends_only_our_scrcpy():
    desk = Desk()
    m = _mirror_on(desk)
    m.show(PORTRAIT)
    m.close()
    m.close()
    assert desk.children[0].poll() is not None and m.window() is None
    assert desk.others[0]["pid"] == 1234 and len(desk.children) == 1


# ---- KDE Plasma / KWin -----------------------------------------------------------------------------------------------
def test_kwin_mirror_places_moves_and_keeps_above_pinned_borderless():
    desk = Desk(appear_after=1)
    placed: list[tuple] = []

    def place_window(address, x, y, w, h, *, pin=True, borderless=True, keep_above=True):
        placed.append((address, x, y, w, h, pin, borderless, keep_above))
        desk.at = [round(x), round(y)]
        desk.window_size = (round(w), round(h))
        return True

    m = Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=desk.clients, monitors=desk.monitors,
               place_window=place_window)
    win = m.show(S26)
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), S26)
    assert isinstance(win, Window) and win.rect == pytest.approx((x, y, w, h))
    assert placed == [("0xmirror", x, y, w, h, True, True, True)]
    assert desk.dispatched == []

    # Idempotent show does not re-place:
    m.show(S26)
    assert len(placed) == 1

    # Move to center and close/re-show keeps center:
    win_center = m.move(S26, "center")
    cx, cy, cw, ch = placement((0.0, 30.0, 1920.0, 1050.0), S26, side="center")
    assert win_center.rect == pytest.approx((cx, cy, cw, ch))
    assert placed[-1] == ("0xmirror", cx, cy, cw, ch, True, True, True)
    m.close()
    m.show(S26)
    assert placed[-1] == ("0xmirror", cx, cy, cw, ch, True, True, True)


def test_kwin_place_window_failure_still_returns_window():
    desk = Desk()

    def refuse(*args, **kwargs):
        return False

    m = Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=desk.clients, monitors=desk.monitors,
               place_window=refuse)
    win = m.show(PORTRAIT)
    assert isinstance(win, Window) and m._placed == ""


def test_desk_mirror_wires_kde_hyprland_and_unsupported_cleanly(monkeypatch):
    from do_it.linux import hyprland, kwin
    from do_it.phone.phone import desk_mirror

    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    m_kde = desk_mirror("SER1", 1600, "Phone", None)
    assert isinstance(m_kde, Mirror)
    assert m_kde.clients is kwin.clients
    assert m_kde.monitors is kwin.monitors
    assert m_kde.place_window is kwin.place_window
    assert m_kde.dispatch is None

    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    m_hypr = desk_mirror("SER1", 1600, "Phone", None)
    assert isinstance(m_hypr, Mirror)
    assert m_hypr.dispatch is not None
    assert m_hypr.place_window is None
    _ = hyprland

    monkeypatch.setattr("do_it.linux.desktop", lambda: "gnome")
    assert desk_mirror("SER1", 1600, "Phone", None) is None
