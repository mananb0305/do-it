"""The Hyprland IPC the island and the panel need."""
from __future__ import annotations

import logging
import socket

from ...island.motion import CARD_W, Rect, Screen
from .state import OVERLAY_CLASS, PANEL_CLASS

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


def island_screen(hypr) -> Screen | None:
    """The monitor the island goes on, with its bar's band, its bottom reserved zone and the top of a dock over its
    centre column: the focused one on Hyprland, else the first GDK knows (nothing reserved, no dock). None when there
    is no monitor at all. Read-only IPC."""
    if hypr is not None:
        try:
            monitors = hypr.ask("j/monitors")
        except (OSError, ValueError, RuntimeError):
            log.warning("could not ask Hyprland for the monitors", exc_info=True)
            monitors = []
        m = next((m for m in monitors if m.get("focused")), monitors[0] if monitors else None)
        if m is not None:
            w, h = (m["height"], m["width"]) if m.get("transform", 0) % 2 else (m["width"], m["height"])
            scale = m.get("scale") or 1
            area = Rect(m["x"], m["y"], w / scale, h / scale)
            reserved = list(m.get("reserved") or (0, 0, 0, 0)) + [0, 0, 0, 0]
            try:
                layers = hypr.ask("j/layers")
            except (OSError, ValueError, RuntimeError):
                log.warning("could not ask Hyprland for the layers; the island keeps to the reserved zone", exc_info=True)
                layers = {}
            return Screen(m["name"], area, reserved[1], reserved[3], dock_top(layers, m["name"], area, CARD_W))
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


def give_back_focus(hypr) -> None:
    """The panel has the keyboard: hand it to the window the user was in before, on the same workspace."""
    clients = [c for c in hypr.ask("j/clients") if c.get("mapped", True)]
    panel = next((c for c in clients if c.get("class") == PANEL_CLASS and c.get("focusHistoryID") == 0), None)
    if panel is None:
        return
    before = min((c for c in clients if c.get("class") not in (PANEL_CLASS, OVERLAY_CLASS)
                  and c["workspace"]["name"] == panel["workspace"]["name"]),
                 key=lambda c: c.get("focusHistoryID", 0), default=None)
    if before:
        hypr.dispatch(f'hl.dsp.focus({{ window = "address:{before["address"]}" }})')


def active_window(hypr) -> tuple[float, float, float, float] | None:
    """Screen logical pixels."""
    if hypr is None:
        return None
    try:
        active = hypr.ask("j/activewindow")
    except (OSError, ValueError):
        log.warning("could not ask Hyprland for the active window", exc_info=True)
        return None
    if not active.get("size") or active.get("class") in (PANEL_CLASS, OVERLAY_CLASS):
        return None
    return (*map(float, active["at"]), *map(float, active["size"]))
