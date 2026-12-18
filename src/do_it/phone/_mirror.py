"""The mirror: the user-facing scrcpy window, where the user watches the phone and where Do It's ink lands. Private to
do_it.phone.

It is never how Do It sees or touches the phone (that is our own server, _link.py), so it can be absent, moved or
covered without breaking a task. The laptop cannot act on it either: "scrcpy" is a protected app (config.py), so the
laptop guard refuses clicks and keys aimed at it. There is one way to touch the phone. The model closes it, or shows it
again, only with the phone line `mirror off` / `mirror on` (Phone.op), which ends or starts this tracked child, and
moves it only with `mirror left` / `mirror center` / `mirror right`.

Do It launches it with pinned flags and owns the process by tracked handle:
    --shortcut-mod=rctrl   Do It's Alt and Super keys never reach scrcpy's shortcuts (MOD+q quits, MOD+p is POWER)
    --always-on-top, --stay-awake, --no-audio, --max-size, --window-title=the phone's name (TITLE without one)
    --window-borderless    SDL draws no title bar inside the window: all of it is the phone's picture
and places it floating and pinned at the right edge (or the side the model last moved it to), near the top, HEIGHT of
the work area tall, at the shape of the phone's frame (passed in, never read off the window, which is tiled to any shape
at first), clear of the island at bottom centre. Above it, inside the work area, it leaves `name_band`: neither Hyprland
nor a borderless scrcpy shows a title, so the app draws the phone's name there (linux/app/phone_name.py). Hyprland's
border lies outside the client size that `resize exact` sets, so the window shows the picture with no bars. It has the
phone's rounded corners and no border, so it looks like the phone: the phone's own corner (Adb.corner, read once per
link) at the mirror's size, held to CORNER, which is also the corner of a phone that declares none. Android's declared
curve reads rounder than the phone looks, so CORNER is tight.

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
from ._adb import WIFI_BIT_RATE, Child, on_wifi, reap
from ._wire import Size

log = logging.getLogger(__name__)

TITLE = "Do It phone"
SCRCPY_CLASS = "scrcpy"  # the Wayland app id, set through SDL_APP_ID (see above)
MARGIN = 8.0  # points between the window and the monitor's right edge
HEIGHT = 0.72  # of the work area: a portrait phone leaves most of the screen uncovered
NAME_H, NAME_GAP = 28.0, 6.0  # the phone's name above the mirror, and the space between them
MAX_WIDTH = 0.4  # of the work area: a landscape phone stays on the right, clear of the island at bottom centre
CORNER = 0.03  # of the mirror's shorter side: its corner radius at most, and with no phone corner (10 points at 349)
FIND_TIMEOUT_S = 5.0
FIND_POLL_S = 0.1
SIDES = ("left", "center", "right")  # where `mirror left|center|right` puts it

Rect = tuple[float, float, float, float]  # x, y, w, h in global logical points


@dataclass(frozen=True)
class Window:
    """Do It's mirror as Hyprland reports it."""
    address: str
    pid: int
    rect: Rect
    visible: bool  # mapped on a workspace that is shown (it is pinned, so normally always)


def scrcpy_args(serial: str, max_size: int, title: str = TITLE) -> list[str]:
    """The mirror's argv after the binary: 120 fps over USB (60 fps over Wi-Fi), H.264 with zero display buffer,
    OpenGL renderer, and no mipmaps so Hyprland/Wayland stays smooth. Pure."""
    wifi = on_wifi(serial)
    return [f"--serial={serial}", "--shortcut-mod=rctrl", "--always-on-top", "--stay-awake", "--no-audio",
            "--window-borderless", f"--max-size={max_size}", f"--max-fps={60 if wifi else 120}",
            "--video-codec=h264", "--video-buffer=0", "--render-driver=opengl", "--no-mipmaps",
            f"--window-title={title}",
            *([f"--video-bit-rate={WIFI_BIT_RATE}"] if wifi else [])]


def content_rect(window: Rect, size: Size) -> Rect:
    """scrcpy's default letterbox: the picture of `size` fitted inside `window`, centred. Pure."""
    x, y, w, h = window
    scale = min(w / size.width, h / size.height)
    cw, ch = size.width * scale, size.height * scale
    return x + (w - cw) / 2, y + (h - ch) / 2, cw, ch


def placement(work_area: Rect, size: Size, margin: float = MARGIN, side: str = "right") -> Rect:
    """Where the mirror goes: the `side` of the work area (one of SIDES; the right edge unless the user moved it) near
    its top, below its name_band, HEIGHT of it tall (less on a short one, so both fit), at the shape of the phone's
    frame `size`, and no wider than MAX_WIDTH of it (then it is shorter). Pure."""
    x, y, w, h = work_area
    top = margin + NAME_H + NAME_GAP
    height = min(h * HEIGHT, h - top - margin)
    width = height * size.width / size.height
    if width > w * MAX_WIDTH:
        width = w * MAX_WIDTH
        height = width * size.height / size.width
    left = {"left": x + margin, "center": x + (w - width) / 2, "right": x + w - margin - width}[side]
    return left, y + top, width, height


def name_band(window: Rect) -> Rect:
    """Where the phone's name is drawn: a NAME_H band as wide as the mirror, NAME_GAP above it. Pure."""
    x, y, w, _ = window
    return x, y - NAME_GAP - NAME_H, w, NAME_H


def work_area(monitors: list[dict]) -> Rect | None:
    """The focused monitor (else the first) in global logical points, less its reserved bands. Pure."""
    m = next((m for m in monitors if m.get("focused")), monitors[0] if monitors else None)
    if m is None:
        return None
    w, h = (m["height"], m["width"]) if m.get("transform", 0) % 2 else (m["width"], m["height"])
    scale = m.get("scale") or 1
    left, top, right, bottom = (list(m.get("reserved") or ()) + [0, 0, 0, 0])[:4]
    return m["x"] + left, m["y"] + top, w / scale - left - right, h / scale - top - bottom


def rounding(rect: Rect, corner: float | None) -> int:
    """The mirror's corner radius in points: the phone's `corner` (a share of its screen's shorter side, None when it
    declares none) of the mirror's shorter side, at most CORNER of it. Pure."""
    return round(min(corner or CORNER, CORNER) * min(rect[2], rect[3]))


def place(address: str, rect: Rect, radius: int) -> list[str]:
    """The Lua dispatches that float, size, move and pin one window, round its corners to `radius` points and take
    away its border. Pure."""
    x, y, w, h = (round(v) for v in rect)
    window = f'window = "address:{address}"'
    return [f'hl.dsp.window.float({{ action = "enable", {window} }})',
            f'hl.dsp.window.resize({{ x = {w}, y = {h}, "exact", {window} }})',
            f'hl.dsp.window.move({{ x = {x}, y = {y}, "exact", {window} }})',
            f'hl.dsp.window.pin({{ action = "enable", {window} }})',
            f'hl.dsp.window.set_prop({{ prop = "rounding", value = {radius}, {window} }})',
            f'hl.dsp.window.set_prop({{ prop = "border_size", value = 0, {window} }})']


class Mirror:
    def __init__(self, serial: str, max_size: int, *, spawn: Callable[[list[str]], Child],
                 clients: Callable[[], list[dict]], dispatch: Callable[[str], object] | None = None,
                 monitors: Callable[[], list[dict]], place_window: Callable[..., object] | None = None,
                 binary: str = "scrcpy", title: str = TITLE, corner: float | None = None) -> None:
        self.serial, self.max_size, self.binary, self.title, self.corner = serial, max_size, binary, title, corner
        self.spawn, self.clients, self.dispatch, self.monitors = spawn, clients, dispatch, monitors
        self.place_window = place_window
        self._child: Child | None = None
        self._placed = ""  # the address Do It placed: never moved again, so the user's own move sticks
        self.side = "right"  # where it is placed: the last `move`, kept for when it is shown again

    def show(self, size: Size | None) -> Window | str:
        """The mirror on screen: start it when our child is gone, find its client by pid (FIND_TIMEOUT_S), place it at
        the shape of the phone's frame `size` (None before the phone's first picture: left where it opened).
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
                                                      *scrcpy_args(self.serial, self.max_size, self.title)])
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
        except Exception as exc:
            log.info("the phone mirror cannot be shown: %s", exc)
            return "the phone mirror needs Hyprland or KDE KWin"
        if area is None or size is None:
            return win
        rect = placement(area, size, side=self.side)
        try:
            if self.place_window is not None:
                if self.place_window(win.address, *rect, pin=True, borderless=True, keep_above=True) is False:
                    log.warning("could not place the phone mirror")
                    return win
            elif self.dispatch is not None:
                for command in place(win.address, rect, rounding(rect, self.corner)):
                    self.dispatch(command)
        except Exception as exc:  # a dispatch form the compositor refuses: the mirror is still there to watch
            log.warning("could not place the phone mirror: %s", exc)
            return win
        self._placed = win.address
        return Window(win.address, win.pid, rect, win.visible)

    def move(self, size: Size | None, side: str) -> Window | str:
        """`show`, placed again at `side` (one of SIDES), where it is shown from then on. Blocking."""
        self.side, self._placed = side, ""
        return self.show(size)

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
