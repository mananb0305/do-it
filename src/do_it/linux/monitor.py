"""Watch the real keyboard and mouse: Esc twice stops, a key or a click pauses (see act/interrupt.py).

- evdev (X11 and Wayland): reads /dev/input/event* for keyboards, mice and
  touchpads, listen only. Needs read access to those files, which normally
  means membership of the `input` group. Do It's own input goes through
  XTEST or the compositor, never a kernel device, so everything seen here is
  the user's (or another tool's: virtual devices are kept, because Bluetooth
  LE keyboards and remappers like keyd live there, and a stray stop signal
  is safer than a missed one).
- XRecord (X11 only, no group needed): sees every input event, including
  ours, so events right after our own injections are skipped.

Each reader calls `feed(kind, key, tagged, t)` on its own thread.
"""
from __future__ import annotations

import fcntl
import math
import os
import selectors
import struct
import threading
import time
from typing import Callable, NamedTuple

from .keysyms import (
    BTN_MISC, EV_ABS, EV_KEY, EV_REL, EV_SYN, KEY_ESC, KEY_LEFTMETA, KEY_RIGHTMETA, KEY_Z, REL_HWHEEL, REL_WHEEL,
    SYN_REPORT,
)

EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux: timeval, type, code, value
Feed = Callable[[str, "str | None", bool, float], None]
RESCAN_S = 2.0  # look for keyboards and mice plugged in (or reconnected) since the start
EVIOCSCLOCKID = 0x400445A0  # _IOW('E', 0xa0, int)
EVIOCGABS = 0x80184540  # _IOR('E', 0x40 + axis, struct input_absinfo)
KEY_NAMES = {KEY_ESC: "escape", KEY_LEFTMETA: "super", KEY_RIGHTMETA: "super", KEY_Z: "z"}
BTN_TOOLS = range(0x140, 0x150)  # BTN_TOOL_PEN .. BTN_TOOL_QUADTAP, BTN_TOUCH: contact, not clicks
BTN_TOUCH, ABS_X, ABS_Y = 0x14A, 0, 1
MOVE_MM = 1.0
TAP_S = 0.25
UNITS_PER_MM = 12.0


class Device(NamedTuple):
    name: str
    path: str
    esc: bool  # has an Esc key, so it can send the stop signal


def parse_proc_devices(text: str) -> list[Device]:
    """/proc/bus/input/devices -> keyboards, mice and touchpads, virtual ones
    included (see the module docstring)."""
    out = []
    for block in text.strip().split("\n\n"):
        name, handlers, keys = "", [], ""
        for line in block.splitlines():
            if line.startswith("N: Name="):
                name = line.split("=", 1)[1].strip().strip('"')
            elif line.startswith("H: Handlers="):
                handlers = line.split("=", 1)[1].split()
            elif line.startswith("B: KEY="):
                keys = line.split("=", 1)[1].split()
        if not any(h == "kbd" or h.startswith("mouse") for h in handlers):
            continue
        event = next((h for h in handlers if h.startswith("event")), None)
        if event:
            esc = bool(keys) and bool(int(keys[-1], 16) >> KEY_ESC & 1)  # the bitmap's last word holds keys 0-63
            out.append(Device(name, f"/dev/input/{event}", esc))
    return out


def classify(etype: int, code: int, value: int) -> tuple[str, str | None] | None:
    if etype == EV_KEY:
        if code in BTN_TOOLS:
            return None
        if value == 0 and KEY_NAMES.get(code) == "super":
            return "key_up", "super"
        if value != 1:  # 0 = release, 2 = autorepeat
            return None
        if code >= BTN_MISC:
            return "mouse_down", None
        return "key_down", KEY_NAMES.get(code)
    if etype == EV_REL:
        return ("scroll", None) if code in (REL_WHEEL, REL_HWHEEL) else ("mouse_move", None)
    return None


class Touch:
    def __init__(self, units_per_mm_x: float, units_per_mm_y: float):
        self.per_mm = (units_per_mm_x or UNITS_PER_MM, units_per_mm_y or UNITS_PER_MM)
        self.pos: list[int | None] = [None, None]
        self.anchor: tuple[int, int] | None = None
        self.down_t: float | None = None
        self.travelled = False

    @classmethod
    def of(cls, fd: int) -> "Touch":
        res = []
        for axis in (ABS_X, ABS_Y):
            try:
                _, lo, hi, _, _, per_mm = struct.unpack("6i", fcntl.ioctl(fd, EVIOCGABS + axis, bytes(24)))
            except OSError:
                lo = hi = per_mm = 0
            res.append(per_mm or (hi - lo) / 100)
        return cls(*res)

    def feed(self, etype: int, code: int, value: int, t: float) -> str | None:
        if etype == EV_KEY and code == BTN_TOUCH:
            if value == 1:
                self.down_t, self.anchor, self.travelled = t, None, False
                return None
            tap = self.down_t is not None and t - self.down_t <= TAP_S and not self.travelled
            self.down_t = None
            return "mouse_down" if tap else None
        if etype == EV_ABS and code in (ABS_X, ABS_Y):
            self.pos[code] = value
        elif etype == EV_SYN and code == SYN_REPORT and None not in self.pos:
            here = (self.pos[0], self.pos[1])
            if self.anchor is None:
                self.anchor = here
                return None
            dx, dy = ((here[i] - self.anchor[i]) / self.per_mm[i] for i in (0, 1))
            if math.hypot(dx, dy) >= MOVE_MM:
                self.anchor, self.travelled = here, True
                return "mouse_move"
        return None


def input_devices() -> tuple[list[Device], list[Device]]:
    """(readable, unreadable) input devices."""
    try:
        with open("/proc/bus/input/devices") as f:
            devices = parse_proc_devices(f.read())
    except OSError:
        return [], []
    readable = [d for d in devices if os.access(d[1], os.R_OK)]
    return readable, [d for d in devices if d not in readable]


class EvdevReader:
    name = "evdev"

    def __init__(self, feed: Feed):
        self.feed = feed
        self.sel = selectors.DefaultSelector()
        self.open: dict[str, int] = {}  # device path -> fd
        self.touch: dict[int, Touch] = {}
        self.kernel_clock: set[int] = set()
        readable, unreadable = input_devices()
        if not readable:
            hint = " (add yourself to the input group)" if unreadable else ""
            raise PermissionError(f"cannot read any keyboard or mouse under /dev/input{hint}")
        opened = self._open_new(readable)
        if not any(d.esc for d in opened):
            for fd in self.open.values():
                os.close(fd)
            self.sel.close()
            raise PermissionError("cannot read a keyboard with an Esc key under /dev/input, so Esc twice could not stop")
        self.devices = len(self.open)
        self._stop = threading.Event()
        self._wake_r, self._wake_w = os.pipe()
        self.sel.register(self._wake_r, selectors.EVENT_READ)

    def _open_new(self, devices: list[Device]) -> list[Device]:
        opened = []
        for d in devices:
            if d.path in self.open:
                continue
            try:
                fd = os.open(d.path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            self.open[d.path] = fd
            self.sel.register(fd, selectors.EVENT_READ)
            self.touch[fd] = Touch.of(fd)
            try:
                fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
                self.kernel_clock.add(fd)
            except OSError:
                self.kernel_clock.discard(fd)
            opened.append(d)
        return opened

    def _drop(self, fd: int) -> None:
        self.sel.unregister(fd)
        self.open = {p: f for p, f in self.open.items() if f != fd}
        self.touch.pop(fd, None)
        self.kernel_clock.discard(fd)
        try:
            os.close(fd)
        except OSError:
            pass

    def run(self) -> None:
        try:
            self._loop()
        finally:
            for fd in (*self.open.values(), self._wake_r, self._wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.sel.close()

    def _loop(self) -> None:
        size = EVENT.size
        scanned = time.monotonic()
        while not self._stop.is_set():
            if time.monotonic() - scanned >= RESCAN_S:
                scanned = time.monotonic()
                self._open_new(input_devices()[0])
            for key, _ in self.sel.select(timeout=1.0):
                if key.fd == self._wake_r:
                    return
                try:
                    data = os.read(key.fd, size * 64)
                except BlockingIOError:
                    continue
                except OSError:  # unplugged: a reconnect shows up as a new device at the next rescan
                    self._drop(key.fd)
                    continue
                read_t = time.monotonic()
                for off in range(0, len(data) - size + 1, size):
                    sec, usec, etype, code, value = EVENT.unpack_from(data, off)
                    t = sec + usec / 1e6 if key.fd in self.kernel_clock else read_t
                    hit = classify(etype, code, value)
                    if hit is None and (kind := self.touch[key.fd].feed(etype, code, value, t)):
                        hit = (kind, None)
                    if hit:
                        self.feed(hit[0], hit[1], False, t)

    def stop(self) -> None:
        """Wake run(), which closes the devices itself."""
        self._stop.set()
        try:
            os.write(self._wake_w, b"x")
        except OSError:
            pass


INJECTION_GRACE_S = 0.15


class XRecordReader:
    """X11 RECORD extension. Cannot tell our events from the user's, so
    anything within INJECTION_GRACE_S of our last injection counts as ours,
    and an Esc only counts as ours if we just pressed Esc ourselves."""

    name = "xrecord"

    def __init__(self, feed: Feed):
        from Xlib import XK, X, display
        from Xlib.ext import record

        self.feed = feed
        self.X, self.record = X, record
        self.ctl = display.Display()
        self.rec = display.Display()
        if not self.rec.has_extension("RECORD"):
            raise RuntimeError("the X server has no RECORD extension")
        self.esc_codes = {c for c, _ in self.ctl.keysym_to_keycodes(XK.XK_Escape)}
        self.ctx = self.rec.record_create_context(0, [record.AllClients], [{
            "core_requests": (0, 0), "core_replies": (0, 0),
            "ext_requests": (0, 0, 0, 0), "ext_replies": (0, 0, 0, 0),
            "delivered_events": (0, 0), "device_events": (X.KeyPress, X.MotionNotify),
            "errors": (0, 0), "client_started": False, "client_died": False,
        }])

    def _callback(self, reply) -> None:
        from Xlib.protocol import rq

        from . import inject

        if reply.category != self.record.FromServer or reply.client_swapped or not reply.data:
            return
        data = reply.data
        X = self.X
        while data:
            ev, data = rq.EventField(None).parse_binary_value(data, self.rec.display, None, None)
            now = time.monotonic()
            kind = {X.KeyPress: "key_down", X.ButtonPress: "mouse_down", X.MotionNotify: "mouse_move"}.get(ev.type)
            if kind is None:
                continue
            if kind == "mouse_down" and ev.detail in (4, 5, 6, 7):
                kind = "scroll"
            esc = kind == "key_down" and ev.detail in self.esc_codes
            if esc:
                tagged = now - inject.last_escape_injection < INJECTION_GRACE_S
            else:
                tagged = now - inject.last_injection < INJECTION_GRACE_S
            self.feed(kind, "escape" if esc else None, tagged, now)

    def run(self) -> None:
        self.rec.record_enable_context(self.ctx, self._callback)
        self.rec.record_free_context(self.ctx)

    def stop(self) -> None:
        try:
            self.ctl.record_disable_context(self.ctx)
            self.ctl.flush()
        except Exception:
            pass


def make_reader(feed: Feed):
    """evdev first, then XRecord on X11. Raises with every reason on failure."""
    from . import session_type

    errors = []
    try:
        return EvdevReader(feed)
    except Exception as exc:
        errors.append(f"evdev: {exc}")
    if session_type() == "x11":
        try:
            return XRecordReader(feed)
        except Exception as exc:
            errors.append(f"xrecord: {exc}")
    raise RuntimeError("; ".join(errors))
