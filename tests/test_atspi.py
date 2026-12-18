"""press_at: a button pressed through AT-SPI, no pointer. The decision table, then a fake accessibility bus shaped
like GTK 4's (window-relative WINDOW extents, a pick that does not see popovers, a cache of focused elements)."""
import time

import pytest

from do_it.linux import atspi
from do_it.linux.atspi import (ACTION, APP, CACHE, COMP, NULL_PATH, PROPS, REGISTRY, ROOT, inside, pick_window,
                                  press_action, toolkit_ok)

SHOWING, SENSITIVE, ENABLED, FOCUSED, EDITABLE, BUSY, DEFUNCT = 25, 24, 8, 12, 7, 3, 6
PUSH, TOGGLE, CHECK, RADIO, MENU_ITEM, LINK, TAB = 43, 62, 7, 44, 35, 88, 37
LABEL, PANEL, TEXT, SLIDER, CANVAS, ENTRY, WINDOW = 29, 39, 61, 51, 6, 79, 23


def states(*bits):
    words = [0, 0]
    for b in bits:
        words[b // 32] |= 1 << (b % 32)
    return words


LIVE = states(SHOWING, SENSITIVE)


# ------------------------------------------------------------------------------------------ decision table
@pytest.mark.parametrize("role,actions,st,want", [
    (PUSH, ["Click"], LIVE, 0),  # GTK 4: no ENABLED, SENSITIVE stands for it
    (PUSH, ["Click"], states(SHOWING, SENSITIVE, ENABLED), 0),
    (PUSH, ["Set Focus", "Press"], LIVE, 1),  # Qt lists focus first
    (TOGGLE, ["click"], LIVE, 0),
    (CHECK, ["activate"], LIVE, 0),
    (RADIO, ["Click"], LIVE, 0),
    (MENU_ITEM, ["Click"], LIVE, 0),
    (LINK, ["jump"], LIVE, 0),
    (TAB, ["Activate"], LIVE, 0),
    (CHECK, [], LIVE, None),  # GTK 4 check buttons have no action
    (PUSH, ["Show Menu"], LIVE, None),
    (PUSH, ["Click"], states(SHOWING), None),  # disabled
    (PUSH, ["Click"], states(SENSITIVE), None),  # not showing
    (PUSH, ["Click"], states(SHOWING, SENSITIVE, BUSY), None),
    (PUSH, ["Click"], states(SHOWING, SENSITIVE, DEFUNCT), None),
    (PUSH, ["Click"], states(SHOWING, SENSITIVE, EDITABLE), None),
    (TEXT, ["Activate"], LIVE, None),  # a text field takes a click as a caret position
    (ENTRY, ["activate"], LIVE, None),
    (SLIDER, ["Click"], LIVE, None),
    (CANVAS, ["Click"], LIVE, None),
    (LABEL, ["clipboard.copy"], LIVE, None),
    (WINDOW, ["window.close"], LIVE, None),
])
def test_press_action_presses_plain_controls_only(role, actions, st, want):
    assert press_action(role, actions, st) == want


def test_inside_keeps_a_margin_from_the_edges():
    box = (40, 86, 420, 34)
    assert inside(box, 250, 103)
    assert inside(box, 42, 88)
    assert not inside(box, 41, 103)  # within 2 px of the left edge
    assert not inside(box, 250, 119)
    assert inside(box, 40, 86, 0)
    assert not inside(box, 500, 103, 0)


@pytest.mark.parametrize("name,version,ok", [
    ("GTK", "4.24.2", True), ("gtk", "4.12", True), ("GTK", "5.0", True),
    ("gtk", "3.24.52", False),  # GTK 3: no cache to find focus in
    ("Qt", "6.10.1", False),  # Qt: a menu sits under its menu item, nothing shows it covering a button
    ("Gecko", "140", False), ("Chromium", "142.0", False), ("", "", False), ("GTK", "", False),
])
def test_toolkits(name, version, ok):
    assert toolkit_ok(name, version) is ok


CLIENT = {"at": [300, 236], "size": [500, 560], "title": "Editor"}


@pytest.mark.parametrize("windows,n,want", [
    ([("Editor", (0, 0, 500, 560))], 1, 0),
    ([("Editor", (1, -1, 501, 559))], 1, 0),  # within SLACK
    ([("Editor", (0, 0, 546, 606))], 1, None),  # a CSD shadow counted in
    ([("Editor", (300, 236, 500, 560))], 1, None),  # screen coordinates: not what GTK 4 gives, not trusted
    ([("Editor", (0, 0, 500, 560)), ("", (0, 0, 120, 200))], 1, None),  # a menu window the compositor does not map
    ([("Prefs", (0, 0, 300, 200)), ("Editor", (0, 0, 500, 560))], 2, 1),
    ([("Other", (0, 0, 500, 560)), ("Editor", (0, 0, 500, 560))], 2, 1),  # same size: the title decides
    ([("Editor", (0, 0, 500, 560)), ("Editor", (0, 0, 500, 560))], 2, None),
    ([], 1, None),
])
def test_pick_window(windows, n, want):
    assert pick_window(windows, CLIENT, n) == want


# ------------------------------------------------------------------------------------------ fake bus
class Node:
    def __init__(self, bus, path, role, name="", box=(0, 0, 0, 0), st=LIVE, actions=None, rolename=None,
                 pickable=True):
        self.ref = (bus, path)
        self.role, self.name, self.box, self.st, self.actions = role, name, box, st, actions
        self.rolename = rolename or {PUSH: "button", TOGGLE: "toggle button", LINK: "link"}.get(role, "generic")
        self.children, self.parent, self.pickable = [], None, pickable

    def add(self, *kids):
        for k in kids:
            k.parent = self
            self.children.append(k)
        return self


class FakeBus:
    """Answers the AT-SPI calls press_at makes, for apps built from Nodes; records every call."""

    def __init__(self):
        self.nodes, self.apps, self.pids, self.kits = {}, [], {}, {}
        self.calls, self.pressed, self.delay, self.press_answer = [], [], 0.0, True

    def app(self, bus, pid, kit=("GTK", "4.24.2")):
        root = Node(bus, ROOT, 75, "app")
        self.apps.append(root.ref)
        self.pids[bus], self.kits[bus] = pid, kit
        return root

    def register(self, node):
        self.nodes[node.ref] = node
        for k in node.children:
            self.register(k)

    def pick(self, node, x, y):
        """GTK 4's GetAccessibleAtPoint: the deepest element at the point, straight away; popovers unseen."""
        for k in reversed(node.children):
            if k.pickable and inside(k.box, x, y, 0):
                return self.pick(k, x, y)
        return node

    def m(self, ref, iface, method, sig=None, args=(), timeout=atspi.TIMEOUT):
        self.calls.append(method)
        if self.delay:
            time.sleep(self.delay)
            if self.delay > timeout:
                raise TimeoutError
        if ref == (REGISTRY, ROOT) and method == "GetChildren":
            return (self.apps,)
        if method == "GetConnectionUnixProcessID":
            return (self.pids[args[0]],)
        if method == "GetItems":
            return ([(n.ref, (n.ref[0], ROOT), n.parent.ref if n.parent else (n.ref[0], NULL_PATH), 0, 0, [],
                      n.name, n.role, "", n.st) for n in self.nodes.values() if n.ref[0] == ref[0] and n.st[0] >> FOCUSED & 1],)
        node = self.nodes[tuple(ref)]
        if method == "Get":
            what, name = args
            if what == APP:
                return (("s", self.kits[ref[0]][0 if name == "ToolkitName" else 1]),)
            if name == "Parent":
                return (("(so)", node.parent.ref if node.parent else (ref[0], NULL_PATH)),)
            return (("s", node.name),)
        if method == "GetChildren":
            return ([k.ref for k in node.children],)
        if method == "GetState":
            return (node.st,)
        if method == "GetExtents":
            assert args == (atspi.COORD_WINDOW,)
            return (node.box,)
        if method == "GetAccessibleAtPoint":
            x, y, coords = args
            assert coords == atspi.COORD_WINDOW
            hit = self.pick(node, x, y)
            return ((ref[0], NULL_PATH) if hit is node else hit.ref,)
        if method == "GetRole":
            return (node.role,)
        if method == "GetRoleName":
            return (node.rolename,)
        if method == "GetActions":
            if node.actions is None:
                raise RuntimeError("no Action interface")
            return ([(a, "", "") for a in node.actions],)
        if method == "DoAction":
            self.pressed.append((node.name, node.actions[args[0]]))
            if self.press_answer is None:
                raise TimeoutError
            return (self.press_answer,)
        raise AssertionError(f"unexpected call {iface}.{method}")

    def many(self, calls, timeout):
        """atspi._many: the calls one by one, each result its reply or what it raised; over `timeout` raises."""
        end, out = time.monotonic() + timeout, []
        for c in calls:
            if time.monotonic() > end:
                raise TimeoutError
            try:
                out.append(self.m(*c, timeout=max(0.0, end - time.monotonic())))
            except TimeoutError:
                raise
            except Exception as exc:
                out.append(exc)
        return out


def client(**kw):
    c = {"class": "org.gnome.Editor", "initialClass": "org.gnome.Editor", "pid": 4242, "title": "Editor",
         "at": [300, 236], "size": [500, 560], "mapped": True, "workspace": {"name": "1"}, "focusHistoryID": 0}
    c.update(kw)
    return c


@pytest.fixture
def bus(monkeypatch):
    fake = FakeBus()
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    monkeypatch.setattr(atspi, "_m", fake.m)
    monkeypatch.setattr(atspi, "_many", fake.many)
    monkeypatch.setattr(atspi, "_pids", {})
    monkeypatch.setattr(atspi, "_kits", {})
    fake.desk = ([{"activeWorkspace": {"name": "1"}}], [client()])
    monkeypatch.setattr(atspi, "_desk", lambda: fake.desk)
    return fake


def editor(bus, popover_open=False, win_box=(0, 0, 500, 560), kit=("GTK", "4.24.2")):
    """A GTK 4 window at (300, 236): Menu, Save (a label inside), Off (disabled), a text field, a link; the Menu's
    popover, when open, covers Save and holds the focus."""
    bus.app(":1.9", 1, ("GTK", "4.24.2"))  # another app first: its pid does not match
    app = bus.app(":1.7", 4242, kit)
    b = ":1.7"
    win = Node(b, "/w", 23, "Editor", win_box, actions=["window.close"])
    pop = Node(b, "/pop", PANEL, "", (88, 72, 324, 156), pickable=False).add(
        Node(b, "/pop/item", PUSH, "Popover item", (91, 86, 300, 120), states(SHOWING, SENSITIVE, FOCUSED), ["Click"]))
    menu = Node(b, "/menu", TOGGLE, "Menu", (40, 40, 420, 34), actions=["Click"]).add(
        Node(b, "/menu/label", LABEL, "Menu", (40, 40, 378, 24)))
    if popover_open:
        menu.add(pop)
    box = Node(b, "/box", PANEL, "", (40, 40, 420, 480)).add(
        menu,
        Node(b, "/save", PUSH, "Save", (40, 86, 420, 34), actions=["Click"]).add(
            Node(b, "/save/label", LABEL, "Save", (40, 86, 386, 24))),
        Node(b, "/off", PUSH, "Off", (40, 132, 420, 34), states(SHOWING), ["Click"]),
        Node(b, "/text", TEXT, "", (40, 178, 420, 34), states(SHOWING, SENSITIVE, EDITABLE), ["Activate"]),
        Node(b, "/link", LINK, "Docs", (40, 354, 420, 34), actions=["Click"]))
    app.add(win.add(box))
    bus.register(app)
    bus.register(Node(":1.9", ROOT, 75))
    return win


AT = (300, 236)


def g(x, y):
    return AT[0] + x, AT[1] + y


def test_presses_the_button_under_the_point_in_window_coordinates(bus):
    editor(bus)
    got = atspi.press_at(*g(200, 103))
    assert bus.pressed == [("Save", "Click")]
    assert (got.role, got.name, got.action, got.answered) == ("button", "Save", "Click", True)
    assert got.box == (340, 322, 420, 34)  # global: the window's at plus its WINDOW box
    assert 0 <= got.lookup_ms < 25


def test_a_click_on_a_buttons_label_presses_the_button(bus):
    editor(bus)
    assert atspi.press_at(*g(60, 98)).name == "Save"
    assert atspi.press_at(*g(60, 50)).name == "Menu"


@pytest.mark.parametrize("x,y,why", [
    (200, 149, "disabled"),
    (200, 195, "text field"),
    (10, 10, "window background"),
    (41, 103, "too near the edge"),
    (200, 300, "the box around the controls"),
])
def test_anything_else_falls_back_to_the_pointer(bus, x, y, why):
    editor(bus)
    assert atspi.press_at(*g(x, y)) is None, why
    assert bus.pressed == []


def test_only_the_focused_window_is_pressed(bus):
    editor(bus)
    bus.desk = (bus.desk[0], [client(focusHistoryID=1)])
    assert atspi.press_at(*g(200, 103)) is None
    assert bus.calls == []  # decided from the compositor alone


@pytest.mark.parametrize("cls", ["org.kde.konsole", "orca-ide", "do-it-panel"])
def test_protected_apps_and_do_its_own_windows_are_never_pressed(bus, cls):
    editor(bus)
    bus.desk = (bus.desk[0], [client(**{"class": cls, "initialClass": cls})])
    assert atspi.press_at(*g(200, 103), protected=("org.kde.konsole", "orca-ide")) is None
    assert bus.calls == []


def test_a_point_on_no_window_or_on_a_window_above_falls_back(bus):
    editor(bus)
    assert atspi.press_at(10, 10) is None
    above = client(pid=99, title="Dialog", at=[500, 300], size=[200, 200], focusHistoryID=1, floating=True)
    bus.desk = (bus.desk[0], [client(focusHistoryID=0), above])
    assert atspi.press_at(*g(250, 103)) is None  # the dialog is on top there and has no tree
    assert bus.pressed == []


def test_no_hyprland_falls_back(bus, monkeypatch):
    editor(bus)

    def gone():
        raise RuntimeError("Hyprland is not running")

    monkeypatch.setattr(atspi, "_desk", gone)
    assert atspi.press_at(*g(200, 103)) is None


@pytest.mark.parametrize("kit", [("gtk", "3.24.52"), ("Qt", "6.10.1"), ("Chromium", "142")])
def test_toolkits_left_out_fall_back(bus, kit):
    editor(bus, kit=kit)
    assert atspi.press_at(*g(200, 103)) is None
    assert bus.pressed == []


def test_a_window_box_that_is_not_the_compositors_falls_back(bus):
    editor(bus, win_box=(0, 0, 546, 606))
    assert atspi.press_at(*g(200, 103)) is None


def test_a_window_the_compositor_does_not_map_falls_back(bus):
    editor(bus)
    bus.nodes[(":1.7", ROOT)].add(Node(":1.7", "/menu-window", 23, "", (0, 0, 120, 200)))
    bus.register(bus.nodes[(":1.7", ROOT)])
    assert atspi.press_at(*g(200, 103)) is None


def test_an_open_popover_over_the_point_stops_the_press_and_one_elsewhere_does_not(bus):
    editor(bus, popover_open=True)
    assert atspi.press_at(*g(200, 103)) is None  # Save is under the popover: the pick still finds it
    assert atspi.press_at(*g(150, 100)) is None
    assert bus.pressed == []
    assert atspi.press_at(*g(200, 371)).name == "Docs"  # clear of the popover


def test_focus_on_the_control_itself_does_not_stop_it(bus):
    editor(bus)
    bus.nodes[(":1.7", "/save")].st = states(SHOWING, SENSITIVE, FOCUSED)
    assert atspi.press_at(*g(200, 103)).name == "Save"


def test_a_slow_app_falls_back_without_pressing(bus):
    editor(bus)
    bus.delay = 0.004
    assert atspi.press_at(*g(200, 103), timeout_s=0.02) is None
    assert bus.pressed == []


def test_a_press_the_app_does_not_answer_in_time_is_reported_as_maybe_done(bus):
    editor(bus)
    bus.press_answer = None
    got = atspi.press_at(*g(200, 103))
    assert got is not None and not got.answered  # the caller must not click again
    assert bus.pressed == [("Save", "Click")]


def test_a_press_the_app_refuses_falls_back(bus):
    editor(bus)
    bus.press_answer = False
    assert atspi.press_at(*g(200, 103)) is None


def test_a_busy_lock_falls_back(bus):
    editor(bus)
    atspi._lock.acquire()
    try:
        assert atspi.press_at(*g(200, 103), timeout_s=0.01) is None
    finally:
        atspi._lock.release()


def test_desk_and_stack_use_kwin_on_kde(monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    mons = [{"name": "eDP-1", "activeWorkspace": {"id": 1, "name": "1"}}]
    low = client(pid=10, address="{11111111-1111-1111-1111-111111111111}", focusHistoryID=0, keepAbove=False)
    high = client(pid=20, address="{22222222-2222-2222-2222-222222222222}", focusHistoryID=1, keepAbove=True)
    monkeypatch.setattr("do_it.linux.kwin.monitors", lambda: mons)
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [low, high])
    assert atspi._desk() == (mons, [low, high])
    assert atspi._stack(mons, [high, low]) == [low, high]


def test_press_at_and_button_name_work_on_kde(bus, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    editor(bus)
    kde_win = client(address="{ea23b062-1234-5678-9abc-def012345678}", focusHistoryID=0, keepAbove=False)
    bus.desk = (bus.desk[0], [kde_win])
    assert atspi.press_at(*g(200, 103)).name == "Save"
    assert atspi.button_name(*g(200, 103)) == "Save"

    above = client(pid=99, address="{99999999-9999-9999-9999-999999999999}", title="Dialog",
                   at=[500, 300], size=[200, 200], focusHistoryID=1, keepAbove=True)
    bus.desk = (bus.desk[0], [kde_win, above])
    assert atspi.press_at(*g(250, 103)) is None
