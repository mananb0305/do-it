"""The mirror: the user-facing scrcpy window, where the user watches the phone and where Do It's ink lands. Private to
do_it.phone.

It is never how Do It sees or touches the phone (that is our own server, _link.py), so it can be absent, moved or
covered without breaking a task. The laptop cannot act on it either: "scrcpy" is a protected app (config.py), so the
laptop guard refuses clicks and keys aimed at it. There is one way to touch the phone.

Do It launches it with pinned flags and owns the process by tracked handle:
    --shortcut-mod=rctrl   Do It's Alt and Super keys never reach scrcpy's shortcuts (MOD+q quits, MOD+p is POWER)
    --always-on-top, --stay-awake, --no-audio, --max-size, --window-title=TITLE
and places it floating and pinned at the right edge, the full work-area height, at the phone's aspect, clear of the
island at bottom centre.

Hyprland is reached only through four injected callables, so tests pass a fake desk:
    spawn(argv) -> Child        start scrcpy (subprocess.Popen in the app)
    clients() -> list[dict]     `hyprctl -j clients`
    monitors() -> list[dict]    `hyprctl -j monitors` (the focused one's work area: size / scale minus `reserved`)
    dispatch(command) -> object a Lua dispatch (Hyprland 0.57 takes only Lua: `hl.dsp.window.float(...)`)

The window's class. scrcpy 5.1 builds on SDL3 (app/meson.build: sdl3 >= 3.2.0) and never sets an app id: it sets only
SDL_HINT_APP_NAME "scrcpy" (app/src/sdl_hints.c), which names the app to PulseAudio, not to the compositor. SDL3 gives
the compositor SDL_GetAppID(): the SDL_APP_ID hint, else the executable's name, else "SDL_App" (the hint's doc in
/usr/include/SDL3/SDL_hints.h: "used by desktop compositors to identify and group windows"). So the class would follow
the binary's file name. Do It sets it: scrcpy runs under `env SDL_APP_ID=scrcpy` (env execs, so the pid is scrcpy's),
and the Wayland app id, which Hyprland reports as `class`, is SCRCPY_CLASS whatever the binary is called. That is the
class config.py protects and Session.frame_mask hides. Do It finds its own mirror by pid, never by class: the user's
own scrcpy has the same class.

The Lua argument names in `place` are read from the user's Hyprland 0.57 config (`window.float({ action = ... })`,
`window.resize({ x, y, "exact" })`) and the binary's Config::Actions (float/pin take a togglable action, move/resize a
vector). The exact move form is unverified until run with a phone: a refused dispatch is logged and the mirror is
shown where scrcpy put it.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from ..act.mapping import Mapping
from ._adb import Child, reap
from ._wire import Size

log = logging.getLogger(__name__)

TITLE = "Do It phone"
SCRCPY_CLASS = "scrcpy"  # the Wayland app id, set through SDL_APP_ID (see above)
MARGIN = 8.0  # points between the window and the monitor's right edge
MAX_WIDTH = 0.4  # of the work area: a landscape phone stays on the right, clear of the island at bottom centre
FIND_TIMEOUT_S = 5.0
FIND_POLL_S = 0.1

Rect = tuple[float, float, float, float]  # x, y, w, h in global logical points


@dataclass(frozen=True)
class Window:
    """Do It's mirror as Hyprland reports it."""
    address: str
    pid: int
    rect: Rect
    visible: bool  # mapped on a workspace that is shown (it is pinned, so normally always)


def scrcpy_args(serial: str, max_size: int, title: str = TITLE) -> list[str]:
    """The mirror's argv after the binary. Pure."""
    return [f"--serial={serial}", "--shortcut-mod=rctrl", "--always-on-top", "--stay-awake", "--no-audio",
            f"--max-size={max_size}", f"--window-title={title}"]


def content_rect(window: Rect, size: Size) -> Rect:
    """scrcpy's default letterbox: the picture of `size` fitted inside `window`, centred. Pure."""
    x, y, w, h = window
    scale = min(w / size.width, h / size.height)
    cw, ch = size.width * scale, size.height * scale
    return x + (w - cw) / 2, y + (h - ch) / 2, cw, ch


def placement(work_area: Rect, size: Size, margin: float = MARGIN) -> Rect:
    """Where the mirror goes: the right edge of the work area, as tall as it allows, at the phone's aspect, and no
    wider than MAX_WIDTH of it (then it sits at the top, shorter). Pure."""
    x, y, w, h = work_area
    height = h - 2 * margin
    width = height * size.width / size.height
    if width > w * MAX_WIDTH:
        width = w * MAX_WIDTH
        height = width * size.height / size.width
    return x + w - margin - width, y + margin, width, height


def work_area(monitors: list[dict]) -> Rect | None:
    """The focused monitor (else the first) in global logical points, less its reserved bands. Pure."""
    m = next((m for m in monitors if m.get("focused")), monitors[0] if monitors else None)
    if m is None:
        return None
    w, h = (m["height"], m["width"]) if m.get("transform", 0) % 2 else (m["width"], m["height"])
    scale = m.get("scale") or 1
    left, top, right, bottom = (list(m.get("reserved") or ()) + [0, 0, 0, 0])[:4]
    return m["x"] + left, m["y"] + top, w / scale - left - right, h / scale - top - bottom


def place(address: str, rect: Rect) -> list[str]:
    """The Lua dispatches that float, size, move and pin one window. Pure."""
    x, y, w, h = (round(v) for v in rect)
    window = f'window = "address:{address}"'
    return [f'hl.dsp.window.float({{ action = "enable", {window} }})',
            f'hl.dsp.window.resize({{ x = {w}, y = {h}, "exact", {window} }})',
            f'hl.dsp.window.move({{ x = {x}, y = {y}, "exact", {window} }})',
            f'hl.dsp.window.pin({{ action = "enable", {window} }})']


class Mirror:
    def __init__(self, serial: str, max_size: int, *, spawn: Callable[[list[str]], Child],
                 clients: Callable[[], list[dict]], dispatch: Callable[[str], object],
                 monitors: Callable[[], list[dict]], binary: str = "scrcpy") -> None:
        self.serial, self.max_size, self.binary = serial, max_size, binary
        self.spawn, self.clients, self.dispatch, self.monitors = spawn, clients, dispatch, monitors
        self._child: Child | None = None
        self._placed = ""  # the address Do It placed: never moved again, so the user's own move sticks

    def show(self) -> Window | str:
        """The mirror on screen: start it when our child is gone, find its client by pid (FIND_TIMEOUT_S), place it.
        Idempotent: a placed window is not moved again. A string is why it cannot be shown (no Hyprland, scrcpy
        missing, it did not appear): a draw line returns it as its result. Blocking."""
        try:
            win = self.window()
            if win is not None and win.address == self._placed:
                return win
            child = self._child
            if child is None or child.poll() is not None:
                try:
                    child = self._child = self.spawn(["env", f"SDL_APP_ID={SCRCPY_CLASS}", self.binary,
                                                      *scrcpy_args(self.serial, self.max_size)])
                except OSError as exc:
                    return f"could not start the phone mirror: {exc}"
            end = time.monotonic() + FIND_TIMEOUT_S
            while (win := self.window()) is None:
                code = child.poll()
                if code is not None:
                    return "scrcpy is not installed" if code == 127 else f"the phone mirror closed (scrcpy exit {code})"
                if time.monotonic() > end:
                    return "the phone mirror did not appear"
                time.sleep(FIND_POLL_S)
            area = work_area(self.monitors())
        except (OSError, ValueError, RuntimeError) as exc:
            log.info("the phone mirror cannot be shown: %s", exc)
            return "the phone mirror needs Hyprland"
        if area is None:
            return win
        rect = placement(area, Size(int(win.rect[2]), int(win.rect[3])))
        try:
            for command in place(win.address, rect):
                self.dispatch(command)
        except Exception as exc:  # a dispatch form Hyprland refuses: the mirror is still there to watch
            log.warning("could not place the phone mirror: %s", exc)
            return win
        self._placed = win.address
        return Window(win.address, win.pid, rect, win.visible)

    def window(self) -> Window | None:
        """Our child's client, or None. One `clients()` read."""
        child = self._child
        if child is None or child.poll() is not None:
            return None
        for c in self.clients():
            if c.get("pid") == child.pid:
                (x, y), (w, h) = c["at"], c["size"]
                visible = bool(c.get("mapped", True)) and not c.get("hidden") and bool(c.get("visible", True))
                return Window(c["address"], child.pid, (float(x), float(y), float(w), float(h)), visible)
        return None

    def mapping(self, size: Size) -> Mapping | None:
        """Phone frame pixels -> the global points where the mirror draws them: Mapping(shot = size, origin and size =
        content_rect of the window). None when the mirror is not on screen. Ink.apply(cmds, mapping) draws with it.
        Hyprland's client geometry is in logical points, so a HiDPI scale needs nothing here."""
        win = self.window()
        if win is None or not win.visible:
            return None
        x, y, w, h = content_rect(win.rect, size)
        return Mapping(size.width, size.height, x, y, w, h)

    def close(self) -> None:
        """End the scrcpy this started (its own handle, never a name match). Idempotent, any thread."""
        child, self._child = self._child, None
        self._placed = ""
        if child is not None:
            reap(child)
