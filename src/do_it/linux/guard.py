"""Keep Do It's input out of protected apps (Konsole by default) on KDE and Hyprland.

Before every event the compositor (KWin through a short script, Hyprland over
IPC) is asked which window is active and which window is on top at the event's
point, fresh each time: Hyprland reports no moves or resizes on its event
socket, so a cached desk goes stale. Keys and text are refused while a protected
app is active; presses, scrolls and drags are refused where a protected app is
on top. A window the user's own rules cover (an app they named, a file they named
in its title) is held the same way. If the compositor cannot answer, the event is
refused.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass, replace

from ..act.events import OSEvent
from ..safety.user_rules import UserRules, refusal as broken

IFACE = "dev.doit.Guard"
MODMASK = {"shift": 1, "control": 4, "option": 8, "cmd": 64}  # Hyprland's modmask bits
SCRIPT = """
const a = workspace.activeWindow;
const who = w => [String(w.resourceClass), String(w.desktopFileName)];
const which = w => [String(w.internalId), String(w.caption)];
const out = {active: a ? [...who(a), ...which(a)] : ["", ""], wins: []};
for (const w of workspace.stackingOrder) {
  if (w.minimized || w.hidden || w.dock || w.specialWindow) continue;
  if (!w.onAllDesktops && !w.desktops.includes(workspace.currentDesktop)) continue;
  const g = w.frameGeometry;
  out.wins.push([...who(w), g.x, g.y, g.width, g.height, ...which(w)]);
}
callDBus("%s", "/do_it", "%s", "report", JSON.stringify(out));
"""


@dataclass(frozen=True)
class Window:
    names: tuple[str, ...]  # resource class and desktop file name, lower case
    x: float
    y: float
    w: float
    h: float
    id: str = ""
    title: str = ""

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h


@dataclass(frozen=True)
class Desk:
    active: tuple[str, ...]
    windows: tuple[Window, ...]  # bottom to top
    # (modmask, key) combos the compositor keeps for itself, so they never reach the focused app.
    combos: frozenset[tuple[int, str]] = frozenset()
    # A shell surface (switcher, menu, prompt) holds the keyboard, so keys never reach the active window.
    keys_to_layer: bool = False
    focus: Window | None = None

    def top_at(self, px: float, py: float) -> Window | None:
        return next((w for w in reversed(self.windows) if w.contains(px, py)), None)


def parse_report(text: str) -> Desk:
    data = json.loads(text)
    lower = lambda names: tuple(n.lower() for n in names if n)  # noqa: E731
    windows = tuple(Window(lower(w[:2]), *map(float, w[2:6]), *w[6:8]) for w in data["wins"])
    active = data["active"]
    return Desk(lower(active[:2]), windows, focus=next((w for w in windows if active[2:3] == [w.id]), None))


def _load_combos() -> frozenset[tuple[int, str]]:
    try:
        from . import kwin

        return frozenset(
            (b["modmask"], b["key"].lower())
            for b in kwin.keybinds()
            if b.get("key") and not b.get("mouse") and not b.get("non_consuming") and not b.get("submap")
        )
    except Exception:
        return frozenset()


class KWinDesk:
    """Reads the desk from KWin with a one-shot script (a few ms)."""

    def __init__(self) -> None:
        from jeepney.io.blocking import open_dbus_connection

        self.conn = open_dbus_connection("SESSION")
        fd, self.path = tempfile.mkstemp(prefix="do-it-guard-", suffix=".js", dir=os.environ.get("XDG_RUNTIME_DIR"))
        with os.fdopen(fd, "w") as f:
            f.write(SCRIPT % (self.conn.unique_name, IFACE))
        self.name = "do-it-guard-" + self.conn.unique_name.lstrip(":").replace(".", "-")
        self.lock = threading.Lock()
        self.combos = _load_combos()

    def __call__(self) -> Desk:
        from jeepney import DBusAddress, MatchRule, new_method_call, new_method_return

        from .dbus import call

        scripting = DBusAddress("/Scripting", bus_name="org.kde.KWin", interface="org.kde.kwin.Scripting")
        with self.lock:
            call(self.conn, new_method_call(scripting, "unloadScript", "s", (self.name,)))
            (sid,) = call(self.conn, new_method_call(scripting, "loadScript", "ss", (self.path, self.name)))
            try:
                with self.conn.filter(MatchRule(type="method_call", interface=IFACE)) as queue:
                    script = DBusAddress(f"/Scripting/Script{sid}", bus_name="org.kde.KWin",
                                         interface="org.kde.kwin.Script")
                    self.conn.send_message(new_method_call(script, "run"))
                    msg = self.conn.recv_until_filtered(queue, timeout=2)
                    self.conn.send_message(new_method_return(msg))
            finally:
                call(self.conn, new_method_call(scripting, "unloadScript", "s", (self.name,)))
        desk = parse_report(msg.body[0])
        combos = getattr(self, "combos", frozenset())
        return replace(desk, combos=combos) if combos else desk

    def close(self) -> None:
        try:
            os.unlink(self.path)
        except OSError:
            pass
        self.conn.close()


class Guard:
    def __init__(self, protected, desk=None, rules=None) -> None:
        self.protected = {p.lower() for p in protected}
        self.desk = desk or KWinDesk()
        self.rules = rules or UserRules  # () -> the user's own rules now

    def _covered(self, w: Window | None, names=()) -> str | None:
        """Why the user's own rules keep input out of this window, or None."""
        names, title = (w.names, w.title) if w is not None else (names, "")
        r = self.rules().windows(names, title)
        return broken(r, f'The window {names[0] if names else ""} "{title[:60]}" is one it covers') if r else None

    def _is_protected(self, names) -> bool:
        return any(n in self.protected for n in names)

    def __call__(self, e: OSEvent, at: tuple[float, float] | None, mods: list[str], scope=None) -> str | None:
        if e.kind in ("key_down", "key_up") and (e.key or "").removeprefix("right") in MODMASK:
            return None  # a modifier alone types nothing
        keys = e.kind == "unicode" or e.kind == "key_down"
        points = e.kind in {"mouse_down", "mouse_drag", "scroll"}
        if not (keys or points):
            return None  # moves and releases never reach an app's input
        try:
            desk = self.desk()
        except Exception as exc:
            return f"cannot check which window would get this input ({exc})"
        if keys and not desk.keys_to_layer and not self._compositor_keeps(e, mods, desk):
            if self._is_protected(desk.active):
                return f"{desk.active[0]} is protected and has focus: click another window first"
            if why := self._covered(desk.focus, desk.active):
                return why
        if points:
            if at is None:
                return "unknown pointer position"
            top = desk.top_at(*at)
            if top and self._is_protected(top.names):
                return f"{top.names[0]} is protected and is on top at {at[0]:.0f},{at[1]:.0f}"
            if top and (why := self._covered(top)):
                return why
        return scope(e, at, mods, desk) if scope else None

    @staticmethod
    def _compositor_keeps(e: OSEvent, mods: list[str], desk: Desk) -> bool:
        mask = sum(MODMASK.get(m, 0) for m in {m.removeprefix("right") for m in mods})
        return e.kind == "key_down" and (mask, (e.key or "").lower()) in desk.combos

    def close(self) -> None:
        if hasattr(self.desk, "close"):
            self.desk.close()
