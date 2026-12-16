"""The mirror over a fake desk: scrcpy's pinned flags and app id, finding our window by pid, placing it once at the
right edge, the letterbox mapping ink draws with (portrait, landscape, HiDPI), and closing only our scrcpy."""
import pytest

from do_it.config import PHONE_PROTECTED_APPS
from do_it.phone import _mirror
from do_it.phone._mirror import SCRCPY_CLASS, TITLE, Mirror, Window, content_rect, placement, scrcpy_args
from do_it.phone._wire import Size
from do_it.phone.fakes import FakeChild

PORTRAIT = Size(720, 1560)
LANDSCAPE = Size(1560, 720)
LAPTOP = {"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1, "transform": 0,
          "reserved": [0, 30, 0, 0], "focused": True}
HIDPI = {"name": "eDP-1", "x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 2, "transform": 0,
         "reserved": [0, 30, 0, 0], "focused": True}


class Desk:
    """Hyprland as the mirror sees it: clients (the user's own scrcpy among them), monitors, and dispatches."""

    def __init__(self, monitors=(LAPTOP,), appear_after: int = 0, window_size=(360, 780)):
        self.monitors_ = [dict(m) for m in monitors]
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
        ours = [{"address": "0xmirror", "pid": c.pid, "class": "scrcpy", "at": [700, 200],
                 "size": list(self.window_size), "mapped": True, "hidden": False, "visible": True}
                for c in self.children if c.poll() is None and self.reads > self.appear_after]
        return self.others + ours

    def monitors(self):
        return self.monitors_

    def dispatch(self, command):
        self.dispatched.append(command)
        return "ok"


def _mirror_on(desk: Desk) -> Mirror:
    return Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=desk.clients, dispatch=desk.dispatch,
                  monitors=desk.monitors)


# ---- pure ------------------------------------------------------------------------------------------------------------
def test_the_mirror_runs_with_the_pinned_flags():
    args = scrcpy_args("R5CX00FAKE", 1600)
    for flag in ("--serial=R5CX00FAKE", "--shortcut-mod=rctrl", "--always-on-top", "--stay-awake", "--no-audio",
                 "--max-size=1600", f"--window-title={TITLE}"):
        assert flag in args
    assert "--window-title=Mine" in scrcpy_args("X", 800, title="Mine")


def test_the_mirrors_class_is_the_app_protected_while_a_phone_is_enabled():
    assert SCRCPY_CLASS == "scrcpy" and SCRCPY_CLASS in PHONE_PROTECTED_APPS


def test_a_portrait_phone_takes_the_right_edge_full_height():
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), PORTRAIT)
    assert (y, h) == pytest.approx((38.0, 1034.0))
    assert w / h == pytest.approx(720 / 1560)
    assert x + w == pytest.approx(1920.0 - 8.0)


def test_a_landscape_phone_is_held_to_the_right_side_clear_of_the_centre():
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), LANDSCAPE)
    assert w / h == pytest.approx(1560 / 720)
    assert x + w == pytest.approx(1912.0) and x > 1920 / 2 and y == pytest.approx(38.0)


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
    win = m.show()
    assert isinstance(win, Window) and win.address == "0xmirror" and win.pid == desk.children[0].pid
    argv = desk.spawned[0]
    assert argv[:3] == ["env", f"SDL_APP_ID={SCRCPY_CLASS}", "scrcpy"] and argv[3:] == scrcpy_args("R5CX00FAKE", 1600)
    x, y, w, h = placement((0.0, 30.0, 1920.0, 1050.0), Size(360, 780))
    assert win.rect == pytest.approx((x, y, w, h), abs=1)
    assert desk.dispatched == [
        'hl.dsp.window.float({ action = "enable", window = "address:0xmirror" })',
        f'hl.dsp.window.resize({{ x = {round(w)}, y = {round(h)}, "exact", window = "address:0xmirror" }})',
        f'hl.dsp.window.move({{ x = {round(x)}, y = {round(y)}, "exact", window = "address:0xmirror" }})',
        'hl.dsp.window.pin({ action = "enable", window = "address:0xmirror" })',
    ]
    assert all("0xuser" not in d for d in desk.dispatched)


def test_show_again_neither_starts_nor_moves_it():
    desk = Desk()
    m = _mirror_on(desk)
    m.show()
    again = m.show()
    assert isinstance(again, Window) and len(desk.spawned) == 1 and len(desk.dispatched) == 4


def test_a_mirror_that_died_is_started_again():
    desk = Desk()
    m = _mirror_on(desk)
    m.show()
    desk.children[0].kill()
    assert isinstance(m.show(), Window) and len(desk.spawned) == 2


def test_hidpi_places_in_logical_points():
    desk = Desk(monitors=(HIDPI,))
    win = _mirror_on(desk).show()
    x, y, w, h = win.rect
    assert (y, h) == pytest.approx((38.0, 1800 / 2 - 30 - 16)) and x + w == pytest.approx(2880 / 2 - 8)


def test_a_rotated_monitor_swaps_its_sides_and_a_narrow_one_keeps_most_of_its_width():
    desk = Desk(monitors=({**LAPTOP, "transform": 1},))
    x, y, w, h = _mirror_on(desk).show().rect
    assert x + w == pytest.approx(1080 - 8) and y == pytest.approx(38.0)
    assert w == pytest.approx(0.4 * 1080) and h == pytest.approx(w * 780 / 360)


def test_scrcpy_that_exits_is_why_not(monkeypatch):
    desk = Desk()
    desk.exit_code = 127
    got = _mirror_on(desk).show()
    assert isinstance(got, str) and "scrcpy" in got and desk.dispatched == []


def test_no_hyprland_is_why_not():
    desk = Desk()

    def gone():
        raise OSError("no socket")

    m = Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=gone, dispatch=desk.dispatch, monitors=desk.monitors)
    got = m.show()
    assert isinstance(got, str) and "Hyprland" in got


def test_a_window_that_never_appears_is_why_not(monkeypatch):
    monkeypatch.setattr(_mirror, "FIND_TIMEOUT_S", 0.2)
    desk = Desk(appear_after=10 ** 6)
    got = _mirror_on(desk).show()
    assert isinstance(got, str) and desk.dispatched == []


def test_a_refused_dispatch_still_shows_the_mirror():
    desk = Desk()

    def refuse(command):
        raise RuntimeError("hyprland refused")

    m = Mirror("R5CX00FAKE", 1600, spawn=desk.spawn, clients=desk.clients, dispatch=refuse, monitors=desk.monitors)
    assert isinstance(m.show(), Window)


# ---- mapping ---------------------------------------------------------------------------------------------------------
def test_a_closed_mirror_leaves_no_zombie():
    desk = Desk()
    mirror = _mirror_on(desk)
    assert mirror.show() is not None
    mirror.close()
    assert desk.children and all(c.poll() is not None and c.waited for c in desk.children)


def test_mapping_puts_phone_pixels_on_the_mirrors_picture():
    desk = Desk(window_size=(400, 1000))
    m = _mirror_on(desk)
    m.show()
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
    m.show()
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
    m.show()
    desk.children[0].kill()
    assert m.mapping(PORTRAIT) is None


def test_a_hidden_mirror_is_not_visible_and_has_no_mapping():
    desk = Desk()
    m = _mirror_on(desk)
    m.show()
    real = desk.clients
    desk.clients = lambda: [dict(c, visible=False) if c["address"] == "0xmirror" else c for c in real()]
    m.clients = desk.clients
    assert m.window().visible is False and m.mapping(PORTRAIT) is None


# ---- close -----------------------------------------------------------------------------------------------------------
def test_close_ends_only_our_scrcpy():
    desk = Desk()
    m = _mirror_on(desk)
    m.show()
    m.close()
    m.close()
    assert desk.children[0].poll() is not None and m.window() is None
    assert desk.others[0]["pid"] == 1234 and len(desk.children) == 1
