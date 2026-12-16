"""Hyprland: its IPC socket, the window stack for the protected-app guard,
and the key combos Hyprland keeps for itself."""
from __future__ import annotations

import dataclasses
import glob
import json
import os
import socket
from typing import Callable

from .guard import Desk, Window

def socket_path() -> str | None:
    """The running instance's request socket, or None when Hyprland is not running.
    HYPRLAND_INSTANCE_SIGNATURE can be missing (an app started outside Hyprland's
    environment), so fall back to the newest live instance."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    paths = [f"{runtime}/hypr/{sig}/.socket.sock"] if sig else []
    paths += sorted(glob.glob(f"{runtime}/hypr/*/.socket.sock"), key=os.path.getmtime, reverse=True)
    for path in paths:
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(1)
                s.connect(path)
            return path
        except OSError:
            continue
    return None


def ask(command: str, path: str | None = None):
    """One IPC request ("j/clients", ...) -> parsed JSON."""
    path = path or socket_path()
    if path is None:
        raise RuntimeError("Hyprland is not running")
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect(path)
        s.sendall(command.encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return json.loads(data)


def layout(monitors: list[dict]) -> tuple[float, float, float, float]:
    """Bounding box of all monitors in logical pixels: (x0, y0, width, height)."""
    boxes = []
    for m in monitors:
        w, h = m["width"] / m["scale"], m["height"] / m["scale"]
        if m.get("transform", 0) % 2:
            w, h = h, w
        boxes.append((m["x"], m["y"], m["x"] + w, m["y"] + h))
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return x0, y0, max(b[2] for b in boxes) - x0, max(b[3] for b in boxes) - y0


def _names(*names) -> tuple[str, ...]:
    return tuple(n.lower() for n in names if n)


def stack(monitors: list[dict], clients: list[dict]) -> list[dict]:
    """The windows on visible workspaces, bottom to top: tiled, floating, fullscreen, special workspace, pinned."""
    # By name: Hyprland 0.57 leaves "id" out of special workspaces.
    visible = {m["activeWorkspace"]["name"] for m in monitors}
    visible |= {m["specialWorkspace"]["name"] for m in monitors if m.get("specialWorkspace", {}).get("name")}
    shown = [c for c in clients if c.get("mapped", True) and not c.get("hidden") and c["workspace"]["name"] in visible]
    rank = lambda c: (bool(c.get("pinned")), c["workspace"]["name"].startswith("special:"),  # noqa: E731
                      bool(c.get("fullscreen")), bool(c.get("floating")), -c.get("focusHistoryID", 0))
    return sorted(shown, key=rank)


def build_desk(active: dict, monitors: list[dict], clients: list[dict], binds: list[dict]) -> Desk:
    """The stack of windows. Layers (bars, overlays, wallpaper) are left out on
    purpose: the IPC does not say which parts of a layer take clicks, and shells
    like quickshell keep click-through overlays over the whole screen, so a layer
    can never prove a click misses the window under it."""
    windows = tuple(Window(_names(c.get("class"), c.get("initialClass")), *c["at"], *c["size"],
                    c.get("address", ""), c.get("title", ""))
                    for c in stack(monitors, clients))
    combos = frozenset((b["modmask"], b["key"].lower()) for b in binds
                       if b.get("key") and not b.get("mouse") and not b.get("non_consuming") and not b.get("submap"))
    focus = next((w for w in windows if w.id and w.id == active.get("address")), None)
    return Desk(_names(active.get("class"), active.get("initialClass")), windows, combos, focus=focus)


def window_at(point: tuple[float, float] | None, path: str | None = None) -> dict | None:
    """The window on top at `point` (screen logical pixels), or the one with the keyboard when `point` is None.
    Do It's own windows are not counted."""
    path = path or socket_path()
    if point is None:
        return ask("j/activewindow", path) or None
    x, y = point
    return next((c for c in reversed(stack(ask("j/monitors", path), ask("j/clients", path)))
                 if not c.get("class", "").startswith("do-it-")
                 and c["at"][0] <= x < c["at"][0] + c["size"][0] and c["at"][1] <= y < c["at"][1] + c["size"][1]), None)


def cursor_at(path: str | None = None) -> tuple[float, float]:
    """The real pointer's position in screen logical pixels."""
    c = ask("j/cursorpos", path)
    return float(c["x"]), float(c["y"])


def order(command: str, path: str) -> str:
    """One IPC request that answers in words ("dispatch ...": "ok", or why not)."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect(path)
        s.sendall(command.encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return data.decode(errors="replace").strip()


class KeyboardStays:
    """With follow_mouse = 1 Hyprland gives the keyboard to the window under the pointer whenever it moves, so putting
    the user's pointer back after an act (act/borrow.py) would take the keyboard from the window Do It just clicked,
    and its next line would type somewhere else. This gives it back. `sync()` returns once the compositor has handled
    the input sent so far (a Wayland roundtrip on the virtual pointer's connection), so each read sees the act's own
    effect: a click that focused a window, the warp home that focused another."""

    def __init__(self, sync: Callable[[], None], path: str) -> None:
        self.sync, self.path = sync, path

    @classmethod
    def needed(cls, path: str) -> bool:
        """The pointer takes the keyboard with it, and focusing a window leaves the pointer where it is (with warps on
        Hyprland would move the user's pointer to the window it focuses)."""
        warps = ask("j/getoption cursor:no_warps", path)
        return ask("j/getoption input:follow_mouse", path).get("int") == 1 and bool(warps.get("bool", warps.get("int")))

    def _focused(self) -> str:
        self.sync()
        return (ask("j/activewindow", self.path) or {}).get("address", "")

    def before(self) -> str:
        return self._focused()

    def after(self, was: str) -> None:
        if self._focused() != was:
            order(f"dispatch focuswindow address:{was}", self.path)


MOD_NAMES = ((64, "super"), (4, "ctrl"), (8, "alt"), (1, "shift"))


def summary(path: str, keys: bool) -> dict:
    """Where the windows are, for the model: new apps can open on a workspace that is not on screen.
    With `keys`, the user's binds for reaching workspaces and windows, by their descriptions."""
    monitors, clients = ask("j/monitors", path), ask("j/clients", path)
    shown = {m["activeWorkspace"]["name"] for m in monitors}
    specials = [m["specialWorkspace"]["name"] for m in monitors if m.get("specialWorkspace", {}).get("name")]
    on_screen = ", ".join(f"workspace {m['activeWorkspace']['name']}" for m in monitors)
    if specials:
        on_screen += f", with {', '.join(specials)} open over it"
    theirs = [c for c in clients if c.get("mapped", True) and not c.get("class", "").startswith("do-it-")]
    newest = max(theirs, key=lambda c: int(c.get("stableId", "0"), 16), default=None)
    windows = []
    for c in sorted(theirs, key=lambda c: c.get("focusHistoryID", 0)):
        title = c.get("title", "")
        title = title[:40] + "…" if len(title) > 40 else title
        tags = [tag for tag, on in (("focused", c.get("focusHistoryID") == 0), ("newest", c is newest),
                                    ("on screen", c["workspace"]["name"] in shown | set(specials))) if on]
        where = f'{c.get("class", "")} "{title}" on {c["workspace"]["name"]}'
        windows.append(where + (f" ({', '.join(tags)})" if tags else ""))
    out = {"on_screen": on_screen, "windows": windows}
    if keys:
        out["keys"] = []
        for b in ask("j/binds", path):
            about = b.get("description", "")
            if b.get("mouse") or b["key"].startswith("mouse") or about.startswith("Move"):
                continue
            if any(w in about.lower() for w in ("workspace", "window switcher")):
                combo = "+".join([n for bit, n in MOD_NAMES if b["modmask"] & bit] + [b["key"].lower()])
                out["keys"].append(f"{combo}: {about}")
    return out


def key_plan(path: str | None = None):
    """Virtual key codes laid out like Hyprland's configured layout, which it
    reads key binds through, with spare codes kept off every bound key."""
    from .wlvirtual import KeyPlan
    from .xkb import keysym_from_name, layout_keys

    def option(name):
        value = ask(f"j/getoption input:{name}", path).get("str", "")
        return "" if value == "[[EMPTY]]" else value

    names = {f: option(f"kb_{f}") for f in ("rules", "model", "layout", "variant", "options")}
    file = option("kb_file")
    layout = layout_keys(text=open(os.path.expanduser(file)).read()) if file else layout_keys(names)
    syms, codes = set(), set()
    for b in ask("j/binds", path):
        key = b.get("key") or ""
        if b.get("mouse") or key.startswith("mouse"):
            continue
        if b.get("keycode"):
            codes.add(b["keycode"])
        if key.startswith("code:"):
            codes.add(int(key[5:]))
        elif key:
            syms.add(keysym_from_name(key))
    return KeyPlan(layout, frozenset(syms), frozenset(codes))


# Mapped layers with exclusive keyboard interactivity. While one is up Hyprland gives no window the keyboard
# (FocusState.cpp refuses window focus, the layer takes it on map). j/layers leaves interactivity out, so
# this asks Hyprland's Lua; it only reads. An on-demand layer (a launcher) may or may not hold the keyboard
# and Hyprland 0.57 says nothing about which, so those do not count.
EXCLUSIVE_LAYERS = ("repl local n = 0 for _, l in ipairs(hl.get_layers()) do "
                    "if l.mapped and l.keyboard_interactivity == 1 then n = n + 1 end end return n")


class HyprDesk:
    """The guard's view of Hyprland, read over IPC (well under a millisecond a request)."""

    def __init__(self) -> None:
        self.path = socket_path()
        if self.path is None:
            raise RuntimeError("Hyprland is not running")

    def __call__(self) -> Desk:
        desk = build_desk(*(ask(c, self.path) for c in ("j/activewindow", "j/monitors", "j/clients", "j/binds")))
        return dataclasses.replace(desk, keys_to_layer=int(ask(EXCLUSIVE_LAYERS, self.path)) > 0)
