"""The two facts the safeguard asks AT-SPI for (linux/atspi.py): whether the keyboard is in a password field, and the
name of the button at a click. On the fake GTK 4 bus of test_atspi; every doubt is "not known"."""
import pytest
from test_atspi import FOCUSED, LINK, PUSH, SENSITIVE, SHOWING, TEXT, Node, bus, client, editor, g, states  # noqa: F401

from do_it.linux import atspi

PASSWORD = 40


def with_password(bus, focused=None):
    """The editor with a password field below its text field; `focused`: which of the two has the keyboard."""
    win = editor(bus)
    box = bus.nodes[(":1.7", "/box")]
    field = Node(":1.7", "/pw", PASSWORD, "Password", (40, 224, 420, 34), states(SHOWING, SENSITIVE), rolename="password text")
    box.add(field)
    bus.register(box)
    if focused:
        node = bus.nodes[(":1.7", focused)]
        node.st = states(SHOWING, SENSITIVE, FOCUSED)
    return win


# ------------------------------------------------------------------------------------------ a password field
def test_the_focused_password_field_is_found_from_the_cache_alone(bus):
    with_password(bus, focused="/pw")
    assert atspi.password_field(None) is True
    assert "GetAccessibleAtPoint" not in bus.calls


def test_focus_in_another_field_is_not_a_password_field(bus):
    with_password(bus, focused="/text")
    assert atspi.password_field(g(200, 241)) is False, "focus is known, so the point is not asked"


def test_with_no_focus_known_the_field_at_the_last_click_decides(bus):
    with_password(bus)
    assert atspi.password_field(g(200, 241)) is True
    assert atspi.password_field(g(200, 195)) is False  # the plain text field
    assert atspi.password_field(None) is False
    assert atspi.password_field((5, 5)) is False  # the last click was outside the focused window


def test_only_the_focused_window_is_asked_about(bus):
    with_password(bus, focused="/pw")
    bus.desk = (bus.desk[0], [client(focusHistoryID=1)])
    assert atspi.password_field(None) is False


@pytest.mark.parametrize("kit", [("Chromium", "142"), ("Gecko", "140")])
def test_web_content_is_not_looked_up_at_a_point(bus, kit):
    with_password(bus)
    bus.kits[":1.7"] = kit
    assert atspi.password_field(g(200, 241)) is False


def test_the_text_of_a_field_is_never_read(bus):
    with_password(bus)
    assert atspi.password_field(g(200, 241)) is True
    assert set(bus.calls) <= {"GetChildren", "GetConnectionUnixProcessID", "GetItems", "Get", "GetState", "GetExtents",
                              "GetAccessibleAtPoint", "GetRole"}, "roles, names and boxes only"


# ------------------------------------------------------------------------------------------ the name of a button
def test_the_name_of_the_button_at_a_point(bus):
    editor(bus)
    assert atspi.button_name(*g(200, 103)) == "Save"
    assert atspi.button_name(*g(60, 98)) == "Save", "a click on the button's label names the button"
    assert atspi.button_name(*g(60, 50)) == "Menu"


@pytest.mark.parametrize("x,y,why", [
    (200, 195, "a text field"),
    (200, 371, "a link: its name is a page, not what the click does"),
    (10, 10, "the window's background"),
    (200, 300, "the box around the controls"),
])
def test_no_button_no_name(bus, x, y, why):
    editor(bus)
    assert atspi.button_name(*g(x, y)) == "", why


def test_a_window_without_the_keyboard_is_named_too(bus):
    editor(bus)
    bus.desk = (bus.desk[0], [client(focusHistoryID=1)])
    assert atspi.button_name(*g(200, 103)) == "Save"


@pytest.mark.parametrize("kit,name", [(("gtk", "3.24.52"), "Save"), (("Qt", "6.10.1"), "Save"),
                                      (("Chromium", "142"), ""), (("Gecko", "140"), "")])
def test_gtk_and_qt_are_named_and_web_content_is_not(bus, kit, name):
    editor(bus, kit=kit)
    assert atspi.button_name(*g(200, 103)) == name


def test_gtk_4_is_not_named_under_an_open_popover(bus):
    editor(bus, popover_open=True)
    assert atspi.button_name(*g(200, 103)) == ""
    assert atspi.button_name(*g(60, 50)) == "Menu", "the popover's own button"


# ------------------------------------------------------------------------------------------ every doubt is "not known"
def test_no_hyprland_knows_nothing(bus, monkeypatch):
    with_password(bus, focused="/pw")

    def gone():
        raise RuntimeError("Hyprland is not running")

    monkeypatch.setattr(atspi, "_desk", gone)
    assert atspi.password_field(g(200, 241)) is False
    assert atspi.button_name(*g(200, 103)) == ""


def test_no_accessibility_bus_knows_nothing(bus, monkeypatch):
    with_password(bus, focused="/pw")

    def off(*a, **kw):
        raise ConnectionError("no accessibility bus")

    monkeypatch.setattr(atspi, "_m", off)
    assert atspi.password_field(g(200, 241)) is False
    assert atspi.button_name(*g(200, 103)) == ""


def test_a_slow_app_knows_nothing_within_the_budget(bus):
    import time

    with_password(bus, focused="/pw")
    bus.delay = 0.01
    start = time.monotonic()
    assert atspi.password_field(None, timeout_s=0.02) is False
    assert atspi.button_name(*g(200, 103), timeout_s=0.02) == ""
    assert time.monotonic() - start < 0.2


def test_a_busy_lock_knows_nothing(bus):
    with_password(bus, focused="/pw")
    atspi._lock.acquire()
    try:
        assert atspi.password_field(None, timeout_s=0.01) is False
        assert atspi.button_name(*g(200, 103), timeout_s=0.01) == ""
    finally:
        atspi._lock.release()

