"""AT-SPI (Linux accessibility) over D-Bus: the element under a point.

The Linux counterpart of act/ax.py. Fails soft: every function returns an
empty result when AT-SPI is off or an app does not answer, and the agent
keeps working from pixels. Only names, roles and descriptions are read,
never text values, so password fields stay unread.

Screen coordinates are reliable on X11. On Wayland many apps do not know
where their window is, so lookups there often find nothing. press_at asks in
window coordinates instead and places the window with the compositor's
geometry (Hyprland), so it can press a button without the real pointer.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from ..act.ax import AXElement
from .dbus import call

REGISTRY = "org.a11y.atspi.Registry"
ROOT = "/org/a11y/atspi/accessible/root"
NULL_PATH = "/org/a11y/atspi/null"
ACC = "org.a11y.atspi.Accessible"
COMP = "org.a11y.atspi.Component"
COORD_SCREEN = 0
STATE_ACTIVE, STATE_SHOWING = 1, 25
TIMEOUT = 0.4

_conn = None
_lock = threading.Lock()


def _bus():
    """Connection to the accessibility bus (cached), or None."""
    global _conn
    if _conn is not None:
        return _conn
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection

    with open_dbus_connection("SESSION") as s:
        (addr,) = call(s, new_method_call(DBusAddress("/org/a11y/bus", bus_name="org.a11y.Bus",
                                                      interface="org.a11y.Bus"), "GetAddress"), 2)
    _conn = open_dbus_connection(addr)
    return _conn


def _addr(ref: tuple[str, str], iface: str):
    from jeepney import DBusAddress

    return DBusAddress(ref[1], bus_name=ref[0], interface=iface)


def _m(ref, iface: str, method: str, sig: str | None = None, args: tuple = (), timeout: float = TIMEOUT):
    from jeepney import new_method_call

    return call(_bus(), new_method_call(_addr(ref, iface), method, sig, args), timeout)


def _prop(ref, name: str):
    from jeepney import Properties

    return call(_bus(), Properties(_addr(ref, ACC)).get(name), TIMEOUT)[0][1]


def has_state(states: list[int], state: int) -> bool:
    word = state // 32
    return word < len(states) and bool(states[word] >> (state % 32) & 1)


def _describe(ref) -> AXElement:
    out = AXElement(ref=ref)
    try:
        out.role = _m(ref, ACC, "GetRoleName")[0]
        out.title = _prop(ref, "Name") or ""
        out.description = _prop(ref, "Description") or ""
        out.x, out.y, out.w, out.h = (float(v) for v in _m(ref, COMP, "GetExtents", "u", (COORD_SCREEN,))[0])
    except Exception:
        pass
    return out


def _windows_at(gx: float, gy: float) -> list:
    """Showing top-level windows that contain the point, active ones first."""
    (apps,) = _m((REGISTRY, ROOT), ACC, "GetChildren")
    hits = []
    for app in apps:
        try:
            (wins,) = _m(tuple(app), ACC, "GetChildren")
        except Exception:
            continue
        for win in wins:
            win = tuple(win)
            try:
                states = _m(win, ACC, "GetState")[0]
                if not has_state(states, STATE_SHOWING):
                    continue
                if not _m(win, COMP, "Contains", "iiu", (int(gx), int(gy), COORD_SCREEN))[0]:
                    continue
                hits.append((not has_state(states, STATE_ACTIVE), win))
            except Exception:
                continue
    return [w for _, w in sorted(hits)]


def element_chain(gx: float, gy: float, depth: int = 4) -> list[AXElement]:
    """The deepest element at a global point plus up to `depth` ancestors."""
    with _lock:
        try:
            windows = _windows_at(gx, gy)
            if not windows:
                return []
            cur = windows[0]
            for _ in range(32):  # descend to the deepest child at the point
                child = tuple(_m(cur, COMP, "GetAccessibleAtPoint", "iiu", (int(gx), int(gy), COORD_SCREEN))[0])
                if child[1] == NULL_PATH or child == cur:
                    break
                cur = child
            chain = [_describe(cur)]
            for _ in range(depth):
                parent = tuple(_prop(cur, "Parent"))
                if parent[1] in (NULL_PATH, ROOT) or parent == cur:
                    break
                d = _describe(parent)
                if d.role == "application":
                    break
                chain.append(d)
                cur = parent
            return chain
        except Exception:
            return []


def press(element: AXElement) -> bool:
    """Run the element's first action (click / press). True on success."""
    with _lock:
        try:
            return bool(_m(element.ref, "org.a11y.atspi.Action", "DoAction", "i", (0,))[0])
        except Exception:
            return False


def status() -> tuple[bool, int]:
    """(AT-SPI bus reachable, number of apps that publish an accessibility tree)."""
    with _lock:
        try:
            (apps,) = _m((REGISTRY, ROOT), ACC, "GetChildren")
        except Exception:
            return False, 0
        n = 0
        for app in apps:
            try:
                if _m(tuple(app), ACC, "GetChildren")[0]:
                    n += 1
            except Exception:
                continue
        return True, n


def is_available() -> bool:
    return status()[0]


def warm() -> None:
    """Open the accessibility bus now, off the GTK thread, so the first press_at does not pay for it (8.5 ms)."""
    with _lock:
        try:
            _bus()
        except Exception:
            pass


# ----------------------------------------------------------------------------------------- press_at
# A model-planned click pressed through the app's accessibility instead of the real pointer. Every doubt returns
# None and the caller clicks with the pointer as before.
#
# Coordinates, measured on GTK 4.24, GTK 3.24 and Qt 6 under a Wayland compositor (KWin): GTK 4 answers every SCREEN
# extent as (0, 0, w, h); in WINDOW coordinates all three give boxes relative to the window's own geometry, which is
# what Hyprland reports as a client's `at` and `size`. So a global logical point maps to `point - at`, once the
# window's own box is (0, 0, size) give or take SLACK; any other box (a CSD shadow counted in, a scaled XWayland
# window) and nothing is pressed.
#
# GTK 4's GetAccessibleAtPoint does not see open popovers (menus, drop-downs): it finds the widget under them. A
# popover takes the keyboard when it opens, so a focused element whose branch covers the point, outside the found
# control's own branch, means something is on top and nothing is pressed. So only GTK 4 is pressed: GTK 3 has no
# cache to find focus in, and a Qt menu sits under its menu item where nothing shows it covering a button (Qt's
# presses themselves work); browsers and Electron are left out too, web content boxes are not reliable. A second
# window of the app more than the compositor maps for its process stops it too.
COORD_WINDOW = 1
ACTION = "org.a11y.atspi.Action"
APP = "org.a11y.atspi.Application"
CACHE = "org.a11y.atspi.Cache"
PROPS = "org.freedesktop.DBus.Properties"
STATE_BUSY, STATE_DEFUNCT, STATE_EDITABLE, STATE_FOCUSED, STATE_SENSITIVE = 3, 6, 7, 12, 24
# AtspiRole numbers: check box, check menu item, menu item, page tab, push button, radio button, radio menu item,
# toggle button, link.
PRESSABLE = frozenset({7, 8, 35, 37, 43, 44, 45, 62, 88})
# Parts of a control: a click on a button's label or icon presses the button. Filler, icon, image, label, panel
# (GTK 4's "generic" box), section, static.
PARTS = frozenset({20, 26, 27, 29, 39, 85, 116})
PRESS_ACTIONS = ("click", "press", "activate", "jump")
PRESS_TIMEOUT_S = 0.025  # the whole lookup; the press itself gets ACTION_TIMEOUT_S
ACTION_TIMEOUT_S = 0.5
MARGIN = 2.0  # the point must sit this far inside the control's box
SLACK = 2.0  # how far a window's own box may be from the compositor's geometry


@dataclass(frozen=True)
class Pressed:
    role: str
    name: str
    action: str
    box: tuple[float, float, float, float]  # the control, global logical pixels
    lookup_ms: float
    # False when the app did not answer the press in time: it may have pressed, so do not click again.
    answered: bool = True


def press_action(role: int, actions: list[str], states: list[int]) -> int | None:
    """The index of the action that presses this control, or None when it is not a plain pressable control that
    can be pressed now. GTK 4 never sets ENABLED, so SENSITIVE stands for both."""
    if role not in PRESSABLE or not (has_state(states, STATE_SHOWING) and has_state(states, STATE_SENSITIVE)):
        return None
    if any(has_state(states, s) for s in (STATE_BUSY, STATE_DEFUNCT, STATE_EDITABLE)):
        return None
    return next((i for i, a in enumerate(actions) if a.lower() in PRESS_ACTIONS), None)


def inside(box, x: float, y: float, margin: float = MARGIN) -> bool:
    bx, by, bw, bh = box
    return bx + margin <= x <= bx + bw - margin and by + margin <= y <= by + bh - margin


def toolkit_ok(name: str, version: str) -> bool:
    major = version.split(".")[0]
    return name.lower() == "gtk" and major.isdigit() and int(major) >= 4


def pick_window(windows: list[tuple[str, tuple]], client: dict, n_clients: int) -> int | None:
    """Which of an app's showing windows (name, window-coordinate box) is the compositor's `client`: as many windows
    as the compositor maps for the process (a menu open is one more), and one alone of the client's size and title."""
    if len(windows) != n_clients:
        return None
    w, h = client["size"]
    fits = [i for i, (_, box) in enumerate(windows) if abs(box[2] - w) <= SLACK and abs(box[3] - h) <= SLACK]
    if len(fits) > 1:
        fits = [i for i in fits if windows[i][0] == client.get("title")]
    if len(fits) != 1 or abs(windows[fits[0]][1][0]) > SLACK or abs(windows[fits[0]][1][1]) > SLACK:
        return None
    return fits[0]


def _desk() -> tuple[list[dict], list[dict]]:
    from . import hyprland

    path = hyprland.socket_path()
    if path is None:
        raise RuntimeError("Hyprland is not running")
    return hyprland.ask("j/monitors", path), hyprland.ask("j/clients", path)


_pids: dict[str, int] = {}  # a11y bus name -> pid; bus names are never reused
_kits: dict[str, bool] = {}  # a11y bus name -> toolkit_ok


def press_at(x: float, y: float, timeout_s: float = PRESS_TIMEOUT_S, protected=()) -> Pressed | None:
    """Press the button at the global logical point (x, y) through AT-SPI, leaving the pointer where it is. None
    when anything is unsure (the caller then clicks with the pointer): not Hyprland, a protected app or not the
    focused window, a toolkit left out, not a plain pressable control, or a lookup longer than `timeout_s`."""
    start = time.monotonic()
    if not _lock.acquire(timeout=timeout_s):
        return None
    try:
        found = _find(x, y, start + timeout_s, {p.lower() for p in protected})
        if found is None:
            return None
        ref, index, pressed = found
        took = (time.monotonic() - start) * 1000
        try:
            done = _m(ref, ACTION, "DoAction", "i", (index,), timeout=ACTION_TIMEOUT_S)[0]
        except TimeoutError:
            return Pressed(*pressed, lookup_ms=took, answered=False)
        return Pressed(*pressed, lookup_ms=took) if done else None
    except Exception:
        return None
    finally:
        _lock.release()


def _find(x: float, y: float, deadline: float, protected: set[str]):
    """(control, action index, (role, name, action, global box)) or None."""
    def m(ref, iface, method, sig=None, args=()):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("AT-SPI lookup over its budget")
        return _m(ref, iface, method, sig, args, timeout=left)

    def prop(ref, iface, name):
        return m(ref, PROPS, "Get", "ss", (iface, name))[0][1]

    from .hyprland import stack

    monitors, clients = _desk()
    client = next((c for c in reversed(stack(monitors, clients)) if inside((*c["at"], *c["size"]), x, y, 0)), None)
    if client is None or client.get("focusHistoryID") != 0:
        return None  # a pointer click would also bring the window forward and give it the keyboard
    names = {client.get("class", "").lower(), client.get("initialClass", "").lower()}
    if names & protected or any(n.startswith("do-it-") for n in names):
        return None
    pid = client.get("pid")
    apps = [tuple(a) for a in m((REGISTRY, ROOT), ACC, "GetChildren")[0]]
    for bus, _ in apps:
        if bus not in _pids:
            _pids[bus] = m(("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus",
                           "GetConnectionUnixProcessID", "s", (bus,))[0]
    mine = [a for a in apps if _pids[a[0]] == pid]
    if len(mine) != 1:
        return None
    app = mine[0]
    if app[0] not in _kits:
        _kits[app[0]] = toolkit_ok(prop(app, APP, "ToolkitName"), prop(app, APP, "Version"))
    if not _kits[app[0]]:
        return None
    windows = []
    for win in m(app, ACC, "GetChildren")[0]:
        win = tuple(win)
        if has_state(m(win, ACC, "GetState")[0], STATE_SHOWING):
            windows.append((win, prop(win, ACC, "Name"), tuple(m(win, COMP, "GetExtents", "u", (COORD_WINDOW,))[0])))
    n_clients = sum(1 for c in clients if c.get("pid") == pid and c.get("mapped", True))
    pick = pick_window([(n, b) for _, n, b in windows], client, n_clients)
    if pick is None:
        return None
    win = windows[pick][0]
    ax, ay = client["at"]
    lx, ly = x - ax, y - ay
    cur = win
    for _ in range(32):
        child = tuple(m(cur, COMP, "GetAccessibleAtPoint", "iiu", (int(lx), int(ly), COORD_WINDOW))[0])
        if child[1] == NULL_PATH or child == cur:
            break
        cur = child
    role = m(cur, ACC, "GetRole")[0]
    for _ in range(3):  # from a button's label or icon up to the button
        if role not in PARTS:
            break
        cur = tuple(prop(cur, ACC, "Parent"))
        role = m(cur, ACC, "GetRole")[0]
    if cur == win:
        return None
    actions = [a[0] for a in m(cur, ACTION, "GetActions")[0]]  # no Action interface raises: nothing is pressed
    index = press_action(role, actions, m(cur, ACC, "GetState")[0])
    box = tuple(m(cur, COMP, "GetExtents", "u", (COORD_WINDOW,))[0])
    if index is None or not inside(box, lx, ly):
        return None
    if _covered(m, prop, app, win, cur, lx, ly):
        return None
    pressed = (m(cur, ACC, "GetRoleName")[0], prop(cur, ACC, "Name") or "", actions[index],
               (box[0] + ax, box[1] + ay, float(box[2]), float(box[3])))
    return cur, index, pressed


def _covered(m, prop, app, win, control, lx: float, ly: float) -> bool:
    """GTK 4: True when a focused element's branch covers the point below where it meets the control's branch (an
    open popover). The focused elements, and most of their ancestors, come from GTK 4's cache in one call."""
    items = m((app[0], "/org/a11y/atspi/cache"), CACHE, "GetItems")[0]
    parents = {tuple(i[0]): tuple(i[2]) for i in items}

    def up(ref):
        return parents.get(ref) or tuple(prop(ref, ACC, "Parent"))

    for cur in [tuple(i[0]) for i in items if has_state(i[-1], STATE_FOCUSED)]:
        chain = []  # the focused element and its ancestors below the window
        for _ in range(64):
            if cur == win or cur[1] in (NULL_PATH, ROOT):
                break
            chain.append(cur)
            cur = up(cur)
        if cur != win:
            continue  # focus is in another window
        meet = control
        for _ in range(64):
            if meet == win or meet in chain:
                break
            meet = up(meet)
        if meet == control:
            continue  # focus is on the control or inside it
        below = chain[:chain.index(meet)] if meet in chain else chain
        if any(inside(tuple(m(n, COMP, "GetExtents", "u", (COORD_WINDOW,))[0]), lx, ly, 0) for n in below):
            return True
    return False
