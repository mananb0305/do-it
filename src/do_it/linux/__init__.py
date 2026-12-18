"""Linux backends: screen capture, input injection, the user-input monitor
(Esc twice, a key or click takes over) and AT-SPI accessibility, for X11 and Wayland.

Nothing here imports at package load time beyond the standard library, so
tests and macOS installs can import `do_it` without these dependencies.
"""
from __future__ import annotations

import os
import sys


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def session_type() -> str:
    """"wayland", "x11" or "unknown" (no graphical session: ssh, CI, tty)."""
    kind = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if kind in ("wayland", "x11"):
        return kind
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def desktop() -> str:
    """Lower-case desktop name: "kde", "gnome", "hyprland", ... or "". A running
    Hyprland wins over XDG_CURRENT_DESKTOP, which apps started from an earlier
    session (or a systemd user environment) can still carry."""
    from .hyprland import socket_path

    if socket_path():
        return "hyprland"
    for var in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        raw = os.environ.get(var, "").strip()
        if not raw:
            continue
        for part in raw.split(":"):
            name = part.strip().rsplit("/", 1)[-1].lower()
            if not name:
                continue
            return "kde" if name in ("plasma", "plasmawayland") else name
    return ""
