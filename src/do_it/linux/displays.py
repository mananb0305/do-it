"""Display layout and cursor position on Linux.

Coordinates are the desktop's global logical pixels: origin at the top-left
of the layout, Y down. On X11 these are real pixels (scale 1). On Wayland they
are the compositor's logical (scaled) pixels, the space the RemoteDesktop
portal takes pointer positions in; `scale` is physical pixels per logical one.

Wayland has no API to read the cursor position, so `cursor_position` raises
there; callers treat the cursor as unknown rather than guess.
"""
from __future__ import annotations

import json
import shutil
import subprocess

from ..types import DisplayGeometry
from . import session_type



class CursorUnknown(RuntimeError):
    pass


def _sorted(displays: list[DisplayGeometry]) -> list[DisplayGeometry]:
    if displays and not any(d.is_main for d in displays):
        displays[0].is_main = True
    displays.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return displays


def parse_kscreen(data: dict) -> list[DisplayGeometry]:
    """`kscreen-doctor -j` (KDE Plasma). `size` is the mode in physical
    pixels before rotation; logical size = size / scale."""
    out = []
    for o in data.get("outputs", []):
        if not o.get("enabled") or not o.get("connected", True):
            continue
        w, h = o["size"]["width"], o["size"]["height"]
        if o.get("rotation") in (2, 8):  # left / right: portrait
            w, h = h, w
        scale = float(o.get("scale") or 1.0)
        out.append(DisplayGeometry(
            display_id=int(o.get("id", len(out))), x=float(o["pos"]["x"]), y=float(o["pos"]["y"]),
            width_pt=float(round(w / scale)), height_pt=float(round(h / scale)), scale=scale,
            is_main=o.get("priority") == 1 or bool(o.get("primary")),
        ))
    return _sorted(out)


def parse_wlr_randr(data: list) -> list[DisplayGeometry]:
    """`wlr-randr --json` (sway, Hyprland and other wlroots compositors)."""
    out = []
    for i, o in enumerate(data):
        if not o.get("enabled"):
            continue
        mode = next((m for m in o.get("modes", []) if m.get("current")), None)
        if mode is None:
            continue
        w, h = mode["width"], mode["height"]
        if str(o.get("transform", "normal")).endswith(("90", "270")):
            w, h = h, w
        scale = float(o.get("scale") or 1.0)
        pos = o.get("position", {"x": 0, "y": 0})
        out.append(DisplayGeometry(i + 1, float(pos["x"]), float(pos["y"]), float(round(w / scale)),
                                   float(round(h / scale)), scale, i == 0))
    return _sorted(out)


def _run_json(cmd: list[str]):
    if not shutil.which(cmd[0]):
        return None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def _x11_displays() -> list[DisplayGeometry]:
    from Xlib import display as xdisplay

    d = xdisplay.Display()
    try:
        root = d.screen().root
        out = []
        try:
            for i, m in enumerate(root.xrandr_get_monitors(is_active=True).monitors):
                out.append(DisplayGeometry(i + 1, float(m.x), float(m.y), float(m.width_in_pixels),
                                           float(m.height_in_pixels), 1.0, bool(m.primary)))
        except Exception:
            out = []
        if not out:
            s = d.screen()
            out = [DisplayGeometry(1, 0.0, 0.0, float(s.width_in_pixels), float(s.height_in_pixels), 1.0, True)]
        return _sorted(out)
    finally:
        d.close()


def list_displays() -> list[DisplayGeometry]:
    kind = session_type()
    if kind == "wayland":
        data = _run_json(["kscreen-doctor", "-j"])
        if data:
            found = parse_kscreen(data)
            if found:
                return found
        data = _run_json(["wlr-randr", "--json"])
        if data:
            found = parse_wlr_randr(data)
            if found:
                return found
        # GNOME and others: XWayland reports the logical layout.
        try:
            return _x11_displays()
        except Exception:
            return []
    if kind == "x11":
        return _x11_displays()
    return []


def cursor_position() -> tuple[float, float]:
    if session_type() == "x11":
        from Xlib import display as xdisplay

        d = xdisplay.Display()
        try:
            p = d.screen().root.query_pointer()
            return float(p.root_x), float(p.root_y)
        finally:
            d.close()
    raise CursorUnknown("Wayland does not let apps read the pointer position")
