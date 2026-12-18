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

import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field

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
    from . import desktop, hyprland, kwin

    if desktop() == "kde":
        return kwin.monitors(), kwin.clients()
    path = hyprland.socket_path()
    if path is None:
        raise RuntimeError("Hyprland is not running")
    return hyprland.ask("j/monitors", path), hyprland.ask("j/clients", path)


def _stack(monitors: list[dict], clients: list[dict]) -> list[dict]:
    from . import desktop, hyprland, kwin

    return kwin.stack(monitors, clients) if desktop() == "kde" else hyprland.stack(monitors, clients)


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

    monitors, clients = _desk()
    client = next((c for c in reversed(_stack(monitors, clients)) if inside((*c["at"], *c["size"]), x, y, 0)), None)
    if client is None or client.get("focusHistoryID") != 0:
        return None  # a pointer click would also bring the window forward and give it the keyboard
    if _refused(client, protected):
        return None
    found = _window_of(m, prop, client, clients, toolkit=True)
    if found is None:
        return None
    app, win = found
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


def _refused(client: dict, protected: set[str]) -> bool:
    """A protected app's window, or one of Do It's own."""
    names = {client.get("class", "").lower(), client.get("initialClass", "").lower()}
    return bool(names & protected) or any(n.startswith("do-it-") for n in names)


def _window_of(m, prop, client: dict, clients: list[dict], toolkit: bool):
    """(app, window) in the accessibility tree for the compositor's `client`, or None when it cannot be told for
    sure; with `toolkit` only an app whose toolkit press_at presses."""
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
    if toolkit:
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
    return None if pick is None else (app, windows[pick][0])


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


# ----------------------------------------------------------------------------------------- controls
# The named controls of the window in front, for a model to click by name (`click @"Save"`) and for the exact-label
# fast path. The window is found as press_at finds it (the compositor's client, its process's one accessible app, the
# one window of the client's size at (0, 0) in WINDOW coordinates), whatever the toolkit, and walked depth first in a
# time budget. Only roles, names, states and extents are read, never Text or Value: what a field holds and a password
# stay unread, and a name that looks like a code or a key is left out. A subtree that is not showing is skipped, as is
# a control that is insensitive or whose middle is outside the window or the scrolled view it sits in.
# AtspiRole -> what the list calls it. Roles not here are only walked through.
CONTROL_ROLES = {43: "button", 62: "toggle button", 129: "menu button", 7: "check box", 130: "switch",
                 44: "radio button", 37: "tab", 35: "menu item", 8: "menu item", 45: "menu item", 33: "menu",
                 88: "link", 11: "combo box", 79: "field", 61: "field", 40: "password field", 52: "spin button",
                 51: "slider", 32: "list item", 91: "tree item"}
# What the Live resolver (live/resolve.py) calls each, in the macOS client's terms.
AX_ROLES = {"button": "AXButton", "toggle button": "AXButton", "menu button": "AXMenuButton", "check box": "AXCheckBox",
            "switch": "AXCheckBox", "radio button": "AXRadioButton", "tab": "AXTab", "menu item": "AXMenuItem",
            "menu": "AXMenuBarItem", "link": "AXLink", "combo box": "AXPopUpButton", "field": "AXTextField",
            "password field": "AXTextField", "spin button": "AXTextField", "slider": "AXSlider", "list item": "AXRow",
            "tree item": "AXRow"}
LEAVES = frozenset({43, 62, 129, 7, 130, 44, 88, 79, 61, 40, 52, 51})  # nothing inside them is listed
CLIPS = frozenset({49, 68})  # scroll pane, viewport: what is inside shows only within them
STATE_CHECKED, STATE_EXPANDED, STATE_PRESSED, STATE_SELECTED = 4, 10, 20, 23
STATE_WORDS = ((STATE_FOCUSED, "focused"), (STATE_CHECKED, "checked"), (STATE_PRESSED, "pressed"),
               (STATE_SELECTED, "selected"), (STATE_EXPANDED, "expanded"))
CONTROLS_BUDGET_S = 0.04
CONTROLS_MAX = 60
NAME_CHARS = 60
NODES_MAX = 3000
NAMES_SHARE = 0.2  # of the budget, kept for reading the names of the controls found
SECRETISH = re.compile(r"\d{6,}|(?=\S*\d)(?=\S*[A-Za-z])\S{20,}")  # a code, a long key or token


@dataclass(frozen=True)
class Control:
    role: str  # of CONTROL_ROLES
    name: str
    box: tuple[float, float, float, float]  # global logical pixels
    states: tuple[str, ...] = ()
    ref: tuple = field(default=(), compare=False, repr=False)

    @property
    def middle(self) -> tuple[float, float]:
        x, y, w, h = self.box
        return x + w / 2, y + h / 2


@dataclass(frozen=True)
class Scan:
    """Every control the walk found, in tree order. `complete`: the whole window was walked, so a name found once is
    the only control of that name. `why`: what kept a window from being walked, for the model."""
    items: tuple[Control, ...] = ()
    complete: bool = False
    why: str = ""
    ms: float = 0.0
    nodes: int = 0


def norm(name: str) -> str:
    """A name as compared: case, width, punctuation and spacing ignored ("Save As…" is "save as"); a name of signs
    alone ("+", "÷") as it is, without spaces."""
    s = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(re.findall(r"\w+", s)) or "".join(c for c in s if c.isprintable() and not c.isspace())


def named(items, name: str) -> list[Control]:
    """The controls called exactly `name` (norm), in order."""
    key = norm(name)
    return [c for c in items if key and norm(c.name) == key]


def pick(scan: Scan, name: str, nth: int | None = None) -> tuple[Control | None, str]:
    """The one control `name` (and `nth`, 1-based, among several of that name) means, or None and why not."""
    if not scan.items and scan.why:
        return None, scan.why
    hits = named(scan.items, name)
    if not scan.complete:
        return None, "the window in front has more controls than can be read in time"
    if not hits:
        return None, f'no control named "{name}" in the window in front'
    if nth is not None:
        if not 1 <= nth <= len(hits):
            return None, f'there {"is one control" if len(hits) == 1 else f"are {len(hits)} controls"} named "{name}", not {nth}'
        return hits[nth - 1], ""
    if len(hits) > 1:
        return None, f'{len(hits)} controls are named "{name}": say which, as @"{name}"#1 to #{len(hits)}'
    return hits[0], ""


def listing(items, limit: int = CONTROLS_MAX) -> list[tuple[Control, int]]:
    """The first `limit` controls, each with its number among those of the same name (0 when its name is unique)."""
    counts: dict[str, int] = {}
    for c in items:
        counts[norm(c.name)] = counts.get(norm(c.name), 0) + 1
    seen: dict[str, int] = {}
    out = []
    for c in items[:limit]:
        k = norm(c.name)
        seen[k] = seen.get(k, 0) + 1
        out.append((c, seen[k] if counts[k] > 1 else 0))
    return out


def clip(a, b):
    """The overlap of two boxes, or None."""
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    return (x0, y0, x1 - x0, y1 - y0) if x1 > x0 and y1 > y0 else None


def clean_name(name: str) -> str:
    """The name as listed, or "" for none worth listing (empty, or what looks like a secret)."""
    name = " ".join((name or "").split())
    if not name or SECRETISH.search(name):
        return ""
    return name[:NAME_CHARS]


def scan(window: dict | None = None, budget_s: float = CONTROLS_BUDGET_S, protected=()) -> Scan:
    """The controls of `window` (a Hyprland client; the focused one when None), read within `budget_s`."""
    start = time.monotonic()
    if not _lock.acquire(timeout=budget_s):
        return Scan(why="accessibility is busy")
    try:
        return _scan(window, start, start + budget_s, {p.lower() for p in protected})
    except Exception as exc:
        return Scan(why=f"the window in front did not answer ({type(exc).__name__})", ms=(time.monotonic() - start) * 1000)
    finally:
        _lock.release()


def controls(window: dict | None = None, budget_s: float = CONTROLS_BUDGET_S, limit: int = CONTROLS_MAX,
             protected=()) -> list[Control]:
    """Up to `limit` controls of `window` (the focused one when None), in tree order; [] when none can be read."""
    return list(scan(window, budget_s, protected).items[:limit])


def _many(calls: list[tuple], timeout: float) -> list:
    """Many calls sent at once and their replies read as they come: an app answers the next while this reads the
    last, so a walk pays one round trip per level of the tree, not one per call. Each result is the reply body, or
    the exception the call raised. Over `timeout` raises TimeoutError; replies still on their way are skipped by
    the next call, which waits for its own serial."""
    from jeepney import new_method_call
    from jeepney.low_level import HeaderFields
    from jeepney.wrappers import unwrap_msg

    conn = _bus()
    deadline = time.monotonic() + timeout
    out: list = [None] * len(calls)
    for at in range(0, len(calls), BATCH):
        waiting = {}
        for i, (ref, iface, method, sig, args) in enumerate(calls[at:at + BATCH], at):
            serial = next(conn.outgoing_serial)
            conn.send(new_method_call(_addr(ref, iface), method, sig, args), serial=serial)
            waiting[serial] = i
        while waiting:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("AT-SPI walk over its budget")
            msg = conn.receive(timeout=left)
            i = waiting.pop(msg.header.fields.get(HeaderFields.reply_serial, -1), None)
            if i is not None:
                try:
                    out[i] = unwrap_msg(msg)
                except Exception as exc:
                    out[i] = exc
    return out


BATCH = 512  # calls in flight at once


def _scan(window: dict | None, start: float, deadline: float, protected: set[str]) -> Scan:
    def m(ref, iface, method, sig=None, args=()):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("AT-SPI walk over its budget")
        return _m(ref, iface, method, sig, args, timeout=left)

    def prop(ref, iface, name):
        return m(ref, PROPS, "Get", "ss", (iface, name))[0][1]

    def took():
        return (time.monotonic() - start) * 1000

    _, clients = _desk()
    client = window or next((c for c in clients if c.get("focusHistoryID") == 0), None)
    if client is None:
        return Scan(why="no window is in front", ms=took())
    if _refused(client, protected):
        return Scan(why="the window in front is a protected app", complete=True, ms=took())
    found = _window_of(m, prop, client, clients, toolkit=False)
    if found is None:
        return Scan(why="the window in front publishes no controls that can be placed", ms=took())
    _, win = found
    (ax, ay), (w, h) = client["at"], client["size"]
    # Breadth first, one batch of calls per level; each node keeps its path, so the list comes out in tree order.
    level = [(tuple(k), (0.0, 0.0, float(w), float(h)), (i,)) for i, k in enumerate(m(win, ACC, "GetChildren")[0])]
    hits: list[tuple] = []  # (path, ref, role, box, states)
    nodes, complete = 0, True
    names_by = deadline - (deadline - start) * NAMES_SHARE  # time kept for reading the names
    while level:
        nodes += len(level)
        if nodes > NODES_MAX or time.monotonic() >= names_by:
            complete = False
            break
        calls = [c for ref, _, _ in level for c in ((ref, ACC, "GetState", None, ()), (ref, ACC, "GetRole", None, ()),
                                                   (ref, COMP, "GetExtents", "u", (COORD_WINDOW,)),
                                                   (ref, ACC, "GetChildren", None, ()))]
        try:
            got = _many(calls, names_by - time.monotonic())
        except TimeoutError:
            complete = False
            break
        below = []
        for n, (ref, view, path) in enumerate(level):
            st, role, box, kids = got[4 * n:4 * n + 4]
            if isinstance(st, Exception) or isinstance(role, Exception):
                continue
            st, role = st[0], role[0]
            if not has_state(st, STATE_SHOWING) or has_state(st, STATE_DEFUNCT):
                continue  # and nothing inside it shows
            box = None if isinstance(box, Exception) else tuple(float(v) for v in box[0])
            if role in CLIPS and box and box[2] > 0 and box[3] > 0 and (view := clip(view, box)) is None:
                continue  # scrolled out of sight, and all inside it
            if role in CONTROL_ROLES and box and box[2] > 0 and box[3] > 0 and has_state(st, STATE_SENSITIVE) \
                    and inside(view, box[0] + box[2] / 2, box[1] + box[3] / 2, 0) \
                    and not (role == 61 and not has_state(st, STATE_EDITABLE)):
                hits.append((path, ref, role, box, st))
            if role not in LEAVES and not isinstance(kids, Exception):
                below += [(tuple(k), view, (*path, i)) for i, k in enumerate(kids[0])]
        level = below
    try:
        names = _many([(ref, PROPS, "Get", "ss", (ACC, "Name")) for _, ref, _, _, _ in hits], deadline - time.monotonic())
    except TimeoutError:
        return Scan((), False, "", took(), nodes)
    items = []
    for (path, ref, role, box, st), name in sorted(zip(hits, names), key=lambda pair: pair[0][0]):
        if not isinstance(name, Exception) and (name := clean_name(name[0][1])):
            items.append(Control(CONTROL_ROLES[role], name, (box[0] + ax, box[1] + ay, box[2], box[3]),
                                 tuple(word for s, word in STATE_WORDS if has_state(st, s)), ref))
    return Scan(tuple(items), complete, "", took(), nodes)


# ----------------------------------------------------------------------------------------- Chromium
# Chromium joins the accessibility bus only when the bus says accessibility is on (org.a11y.Status IsEnabled, which a
# screen reader sets), and publishes its web pages only with --force-renderer-accessibility (or a screen reader).
# Measured in a private KWin with Chromium 159: neither, no app at all; both, the frame and one page with its controls.
DOCUMENT_WEB = 95
WEB_NODES = 600  # a browser's own frame and toolbars come first; the page is found well within this


def web_pages(pid: int, budget_s: float = 0.5) -> int | None:
    """How many web pages the browser process `pid` publishes with something in them (a document with children), or
    None when the process has no accessibility tree at all. Read-only: roles, states and child lists."""
    start = time.monotonic()
    if not _lock.acquire(timeout=budget_s):
        return None
    try:
        deadline = start + budget_s
        apps = [tuple(a) for a in _m((REGISTRY, ROOT), ACC, "GetChildren")[0]]
        for bus, _ in apps:
            if bus not in _pids:
                _pids[bus] = _m(("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus",
                                "GetConnectionUnixProcessID", "s", (bus,))[0]
        level = [a for a in apps if _pids[a[0]] == pid]
        if not level:
            return None
        pages, seen = 0, 0
        while level and seen < WEB_NODES:
            seen += len(level)
            got = _many([c for ref in level for c in ((ref, ACC, "GetRole", None, ()), (ref, ACC, "GetChildren", None, ()))],
                        deadline - time.monotonic())
            below = []
            for n in range(len(level)):
                role, kids = got[2 * n:2 * n + 2]
                if isinstance(role, Exception) or isinstance(kids, Exception):
                    continue
                if role[0] == DOCUMENT_WEB:
                    pages += bool(kids[0])
                    continue
                below += [tuple(k) for k in kids[0]]
            level = below
        return pages
    except Exception:
        return 0
    finally:
        _lock.release()


def bus_enabled() -> bool | None:
    """org.a11y.Status IsEnabled on the session bus, read only; None when it cannot be read."""
    from jeepney import DBusAddress, Properties
    from jeepney.io.blocking import open_dbus_connection

    try:
        with open_dbus_connection("SESSION") as s:
            status = DBusAddress("/org/a11y/bus", bus_name="org.a11y.Bus", interface="org.a11y.Status")
            return bool(call(s, Properties(status).get("IsEnabled"), 2)[0][1])
    except Exception:
        return None


# ------------------------------------------------------------------------------------ what the safeguard reads
# Two facts for the safeguard (safety/rules.py), each within one budget, under the lock, and "not known" on any doubt:
# whether the keyboard is in a password field, from its role alone (its text is never read), and the name of the button
# at a click. A point maps to the window as in press_at, and only GTK and Qt are looked up at a point: their window
# boxes were measured, web content boxes are not reliable. A wrong answer only ever refuses an act, never allows one.
PASSWORD_TEXT = 40
NAMED = PRESSABLE - {88}  # a link's name is a page or a headline, not what the click does
POINT_KITS = ("gtk", "qt")


def _budget(deadline: float):
    """The calls of one lookup, each cut to what is left of its budget."""
    def m(ref, iface, method, sig=None, args=()):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("AT-SPI lookup over its budget")
        return _m(ref, iface, method, sig, args, timeout=left)

    def prop(ref, iface, name):
        return m(ref, PROPS, "Get", "ss", (iface, name))[0][1]

    return m, prop


def _app_of(m, pid):
    """The one accessible app of this process, or None."""
    apps = [tuple(a) for a in m((REGISTRY, ROOT), ACC, "GetChildren")[0]]
    for bus, _ in apps:
        if bus not in _pids:
            _pids[bus] = m(("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus",
                           "GetConnectionUnixProcessID", "s", (bus,))[0]
    mine = [a for a in apps if _pids[a[0]] == pid]
    return mine[0] if len(mine) == 1 else None


def _at_point(m, prop, app, client: dict, clients: list[dict], x: float, y: float):
    """(window, deepest element) at the global logical point in the compositor's `client`, or None when the app is not
    GTK or Qt, or has no one window that fits the client."""
    if prop(app, APP, "ToolkitName").lower() not in POINT_KITS:
        return None
    found = _window_of(m, prop, client, clients, toolkit=False)
    if found is None:
        return None
    win = cur = found[1]
    lx, ly = x - client["at"][0], y - client["at"][1]
    for _ in range(32):
        child = tuple(m(cur, COMP, "GetAccessibleAtPoint", "iiu", (int(lx), int(ly), COORD_WINDOW))[0])
        if child[1] == NULL_PATH or child == cur:
            break
        cur = child
    return win, cur


def password_field(at: tuple[float, float] | None, timeout_s: float = TIMEOUT) -> bool:
    """True when the keyboard is in a password field of the focused window: the focused element's role, from the app's
    cache, or where focus is not known there (GTK 3) the element at `at`, the last click. False on any doubt."""
    start = time.monotonic()
    if not _lock.acquire(timeout=timeout_s):
        return False
    try:
        m, prop = _budget(start + timeout_s)
        _, clients = _desk()
        client = next((c for c in clients if c.get("focusHistoryID") == 0), None)
        if client is None:
            return False
        app = _app_of(m, client.get("pid"))
        if app is None:
            return False
        try:  # (ref, app, parent, index, children, interfaces, name, role, description, states)
            focused = [i for i in m((app[0], "/org/a11y/atspi/cache"), CACHE, "GetItems")[0]
                       if has_state(i[-1], STATE_FOCUSED)]
        except Exception:  # no cache: the budget, if spent, stops the next call
            focused = []
        if focused:
            return any(i[7] == PASSWORD_TEXT for i in focused)
        if at is None or not inside((*client["at"], *client["size"]), *at, 0):
            return False
        found = _at_point(m, prop, app, client, clients, *at)
        if found is None:
            return False
        win, cur = found
        for _ in range(3):  # the field, or the text inside an entry
            if cur == win or cur[1] in (NULL_PATH, ROOT):
                break
            if m(cur, ACC, "GetRole")[0] == PASSWORD_TEXT:
                return True
            cur = tuple(prop(cur, ACC, "Parent"))
        return False
    except Exception:
        return False
    finally:
        _lock.release()


def button_name(x: float, y: float, timeout_s: float = TIMEOUT) -> str:
    """The name of the button, menu item, toggle or tab at the global logical point (x, y), focused window or not; ""
    when there is none or anything is unsure. GTK 4 is not named under an open popover, which its pick does not see."""
    start = time.monotonic()
    if not _lock.acquire(timeout=timeout_s):
        return ""
    try:
        m, prop = _budget(start + timeout_s)
        monitors, clients = _desk()
        client = next((c for c in reversed(_stack(monitors, clients)) if inside((*c["at"], *c["size"]), x, y, 0)), None)
        app = _app_of(m, client.get("pid")) if client is not None else None
        found = _at_point(m, prop, app, client, clients, x, y) if app is not None else None
        if found is None:
            return ""
        win, cur = found
        role = m(cur, ACC, "GetRole")[0]
        for _ in range(3):  # from a button's label or icon up to the button
            if role not in PARTS:
                break
            cur = tuple(prop(cur, ACC, "Parent"))
            role = m(cur, ACC, "GetRole")[0]
        if cur == win or role not in NAMED:
            return ""
        lx, ly = x - client["at"][0], y - client["at"][1]
        if toolkit_ok(prop(app, APP, "ToolkitName"), prop(app, APP, "Version")) and _covered(m, prop, app, win, cur, lx, ly):
            return ""
        return prop(cur, ACC, "Name") or ""
    except Exception:
        return ""
    finally:
        _lock.release()
