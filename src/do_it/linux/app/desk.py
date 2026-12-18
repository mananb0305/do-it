"""The compositor IPC (Hyprland or KWin) the island and the panel need."""
from __future__ import annotations

import logging
import socket

from ...island.motion import CARD_W, Rect, Screen
from .state import APP_ID, OVERLAY_CLASS, PANEL_CLASS

log = logging.getLogger(__name__)


class Hypr:
    """The Hyprland IPC the app needs: JSON queries, and dispatches (which answer a plain "ok").
    Hyprland 0.57 configures in Lua only: a dispatch is a Lua `hl.dsp...` expression."""

    def __init__(self) -> None:
        from ..hyprland import socket_path

        self.path = socket_path()
        if self.path is None:
            raise RuntimeError("Hyprland is not running")

    def ask(self, command: str):
        from ..hyprland import ask

        return ask(command, self.path)

    def dispatch(self, command: str) -> None:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            s.connect(self.path)
            s.sendall(f"/dispatch {command}".encode())
            reply = s.recv(4096).decode().strip()
        if reply != "ok":
            raise RuntimeError(f"hyprland refused {command!r}: {reply}")


class KWin:
    """The KWin Wayland IPC the app needs, delegating to `linux.kwin`."""

    def __init__(self) -> None:
        from .. import kwin

        if not kwin.is_available():
            raise RuntimeError("KWin is not running")

    def monitors(self) -> list[dict]:
        from .. import kwin

        return kwin.monitors()

    def clients(self) -> list[dict]:
        from .. import kwin

        return kwin.clients()

    def active(self) -> dict | None:
        from .. import kwin

        return kwin.active_window()

    def docks(self) -> list[dict]:
        from .. import kwin

        return kwin.docks()

    def focus(self, address: str) -> bool:
        from .. import kwin

        return kwin.focus_window(address)


def _monitor_area(m: dict) -> Rect:
    w, h = (m["height"], m["width"]) if m.get("transform", 0) % 2 else (m["width"], m["height"])
    scale = m.get("scale") or 1
    return Rect(m["x"], m["y"], w / scale, h / scale)


def _screen_from_monitor(m: dict, dock: float | None) -> Screen:
    reserved = list(m.get("reserved") or (0, 0, 0, 0)) + [0, 0, 0, 0]
    return Screen(m["name"], _monitor_area(m), reserved[1], reserved[3], dock)


def island_screen(desk) -> Screen | None:
    """The monitor the island goes on, with its bar's band, its bottom reserved zone and the top of a dock over its
    centre column: the focused one on Hyprland or KWin, else the first GDK knows (nothing reserved, no dock). None when
    there is no monitor at all. Read-only IPC."""
    if desk is not None:
        is_hypr = hasattr(desk, "ask")
        try:
            monitors = desk.ask("j/monitors") if is_hypr else desk.monitors()
        except Exception:
            log.warning("could not ask %s for the monitors", "Hyprland" if is_hypr else "KWin", exc_info=True)
            monitors = []
        m = next((m for m in monitors if m.get("focused")), monitors[0] if monitors else None)
        if m is not None:
            area = _monitor_area(m)
            if is_hypr:
                try:
                    layers = desk.ask("j/layers")
                except (OSError, ValueError, RuntimeError):
                    log.warning("could not ask Hyprland for the layers; the island keeps to the reserved zone",
                                exc_info=True)
                    layers = {}
                dock = dock_top(layers, m["name"], area, CARD_W)
            else:
                try:
                    docks = desk.docks()
                except Exception:
                    log.warning("could not ask KWin for the docks; the island keeps to the reserved zone",
                                exc_info=True)
                    docks = []
                dock = kwin_dock_top(docks, m["name"], area, CARD_W)
            return _screen_from_monitor(m, dock)
    from gi.repository import Gdk

    monitors = Gdk.Display.get_default().get_monitors()
    if monitors.get_n_items() == 0:
        return None
    first = monitors.get_item(0)
    g = first.get_geometry()
    return Screen(first.get_connector() or "", Rect(g.x, g.y, g.width, g.height), 0)


def dock_top(layers: dict, monitor: str, area: Rect, column: float) -> float | None:
    """The top (global y) of the highest layer that sits on `monitor`'s bottom edge over its centre `column` px, not
    ours, less than half the screen tall: a dock that reserves no room. None when there is none. `layers`: Hyprland's
    `j/layers`, whose geometry is global."""
    bottom, cx = area.y + area.h, area.x + area.w / 2
    tops = [float(layer["y"]) for level in (layers.get(monitor) or {}).get("levels", {}).values() for layer in level
            if not str(layer.get("namespace", "")).startswith("do-it")
            and 0 < layer.get("h", 0) < area.h / 2 and abs(layer["y"] + layer["h"] - bottom) <= 2
            and layer["x"] < cx + column / 2 and layer["x"] + layer.get("w", 0) > cx - column / 2]
    return min(tops, default=None)


def kwin_dock_top(docks: list[dict], monitor: str, area: Rect, column: float) -> float | None:
    """The top (global y) of the highest visible KWin dock on `monitor`'s bottom half over its centre `column` px, not
    ours, less than half the screen tall (covers floating Plasma panels). None when there is none."""
    bottom, cx = area.y + area.h, area.x + area.w / 2
    tops: list[float] = []
    for d in docks or ():
        if str(d.get("cls", "")).startswith("do-it"):
            continue
        out = d.get("output", "")
        if out and monitor and out != monitor:
            continue
        gx, gy, gw, gh = (float(v) for v in (d.get("geo") or (0, 0, 0, 0)))
        if (0 < gh < area.h / 2 and gy >= area.y + area.h / 2 and gy + gh <= bottom + 2
                and gx < area.x + area.w and gx + gw > area.x
                and gx < cx + column / 2 and gx + gw > cx - column / 2):
            tops.append(gy)
    return min(tops, default=None)


def give_back_focus(desk) -> None:
    """The panel has the keyboard: hand it to the window the user was in before, on the same workspace."""
    if hasattr(desk, "ask"):
        clients = [c for c in desk.ask("j/clients") if c.get("mapped", True)]
        panel = next((c for c in clients if c.get("class") == PANEL_CLASS and c.get("focusHistoryID") == 0), None)
        if panel is None:
            return
        before = min((c for c in clients if c.get("class") not in (PANEL_CLASS, OVERLAY_CLASS)
                      and c["workspace"]["name"] == panel["workspace"]["name"]),
                     key=lambda c: c.get("focusHistoryID", 0), default=None)
        if before:
            desk.dispatch(f'hl.dsp.focus({{ window = "address:{before["address"]}" }})')
        return
    clients = [c for c in desk.clients() if c.get("mapped", True)]
    panel = next((c for c in clients if c.get("class") in (PANEL_CLASS, APP_ID) and c.get("focusHistoryID") == 0),
                 None)
    if panel is None:
        return
    before = min((c for c in clients
                  if not str(c.get("class", "")).startswith("do-it-")
                  and c.get("class") != APP_ID
                  and c["workspace"]["name"] == panel["workspace"]["name"]),
                 key=lambda c: c.get("focusHistoryID", 0), default=None)
    if before:
        desk.focus(before["address"])


def active_window(desk) -> tuple[float, float, float, float] | None:
    """Screen logical pixels."""
    if desk is None:
        return None
    if hasattr(desk, "ask"):
        try:
            active = desk.ask("j/activewindow")
        except (OSError, ValueError):
            log.warning("could not ask Hyprland for the active window", exc_info=True)
            return None
    else:
        try:
            active = desk.active()
        except Exception:
            log.warning("could not ask KWin for the active window", exc_info=True)
            return None
    if (not active or not active.get("size")
            or active.get("class") in (PANEL_CLASS, OVERLAY_CLASS, APP_ID)
            or str(active.get("class", "")).startswith("do-it-")):
        return None
    return (*map(float, active["at"]), *map(float, active["size"]))
