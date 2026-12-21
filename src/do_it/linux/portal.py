"""xdg-desktop-portal RemoteDesktop + ScreenCast session over D-Bus (jeepney).

This is how Do It injects input and streams the screen on Wayland, where
apps cannot read the screen or post events directly. The first start shows
the desktop's "share your screen / allow remote control" dialog. The portal
then returns a restore token, stored in ~/.local/state/do-it/portal.json
(mode 600), so later runs start without asking again until you revoke it.

Pointer positions are sent per stream: one stream per monitor, in logical
(scaled) pixels relative to that monitor's top-left corner.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path

from .dbus import call

BUS_NAME = "org.freedesktop.portal.Desktop"
OBJ_PATH = "/org/freedesktop/portal/desktop"
RD = "org.freedesktop.portal.RemoteDesktop"
SC = "org.freedesktop.portal.ScreenCast"

DEVICE_KEYBOARD, DEVICE_POINTER = 1, 2
SOURCE_MONITOR = 1
CURSOR_EMBEDDED = 2
PERSIST_UNTIL_REVOKED = 2

KWIN_NOTCH = 15
BTN_CODES = {"left": 0x110, "right": 0x111, "middle": 0x112}  # evdev BTN_LEFT/RIGHT/MIDDLE


class PortalError(RuntimeError):
    pass


@dataclass
class Stream:
    node_id: int
    x: int
    y: int
    width: int
    height: int

    def contains(self, gx: float, gy: float) -> bool:
        return self.x <= gx < self.x + self.width and self.y <= gy < self.y + self.height


def stream_for(streams: list[Stream], gx: float, gy: float) -> tuple[Stream, float, float]:
    """The stream under a global logical point and the point local to it.
    A point on no shared monitor is refused, never moved onto another one."""
    for s in streams:
        if s.contains(gx, gy):
            return s, gx - s.x, gy - s.y
    raise PortalError(f"({gx:.0f},{gy:.0f}) is not on a monitor shared with Do It; "
                      "share that monitor in the desktop's dialog")


def stream_for_display(streams: list[Stream], x: float, y: float) -> Stream:
    """The stream of the display whose top-left corner is at (x, y)."""
    for s in streams:
        if s.x == round(x) and s.y == round(y):
            return s
    raise PortalError(f"the monitor at ({x:.0f},{y:.0f}) was not shared in the desktop's dialog; "
                      "share it, or pick a shared one with --display")


def parse_streams(raw) -> list[Stream]:
    """a(ua{sv}) from Start -> Streams. Variants arrive as (signature, value)."""
    out = []
    for node_id, props in raw or []:
        pos = props.get("position", ("(ii)", (0, 0)))[1]
        size = props.get("size", ("(ii)", (0, 0)))[1]
        out.append(Stream(int(node_id), int(pos[0]), int(pos[1]), int(size[0]), int(size[1])))
    return out


def _state_file() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(base) / "do-it" / "portal.json"


def _load_token(kind: str) -> str | None:
    try:
        return json.loads(_state_file().read_text()).get(kind) or None
    except Exception:
        return None


def _save_token(kind: str, token: str | None) -> None:
    path = _state_file()
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except Exception:
        data = {}
    if token:
        data[kind] = token
    else:
        data.pop(kind, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def _props(iface: str) -> dict:
    """Portal interface properties, or {} if the interface is missing. No dialog."""
    try:
        from jeepney import DBusAddress, Properties
        from jeepney.io.blocking import open_dbus_connection

        with open_dbus_connection("SESSION") as conn:
            addr = DBusAddress(OBJ_PATH, bus_name=BUS_NAME, interface=iface)
            body = call(conn, Properties(addr).get_all(), 2)
            return {k: v[1] for k, v in body[0].items()}
    except Exception:
        return {}


def remote_desktop_info() -> dict:
    """{"version", "AvailableDeviceTypes"} of the RemoteDesktop portal, or {}."""
    return _props(RD)


def screencast_info() -> dict:
    return _props(SC)


def request(conn, lock, iface: str, method: str, sig: str, args: tuple, options: dict, timeout: float) -> dict:
    """Call a portal method that answers through a Request object's Response
    signal. Subscribes before calling, so the answer cannot race. `sig` is the
    signature of `args`; the options dict (a{sv}) is appended."""
    from jeepney import DBusAddress, MatchRule, new_method_call
    from jeepney.bus_messages import message_bus

    token = "do_it_" + secrets.token_hex(6)
    sender = conn.unique_name.lstrip(":").replace(".", "_")
    path = f"{OBJ_PATH}/request/{sender}/{token}"
    rule = MatchRule(type="signal", interface="org.freedesktop.portal.Request", member="Response", path=path)
    options = {**options, "handle_token": ("s", token)}
    addr = DBusAddress(OBJ_PATH, bus_name=BUS_NAME, interface=iface)
    with lock:
        call(conn, message_bus.AddMatch(rule), 5)
        try:
            with conn.filter(rule) as queue:
                call(conn, new_method_call(addr, method, sig + "a{sv}", (*args, options)), 10)
                try:
                    reply = conn.recv_until_filtered(queue, timeout=timeout)
                except TimeoutError:
                    raise PortalError(f"no answer to {method} within {timeout:.0f} s (dialog left open?)") from None
        finally:
            conn.send_message(message_bus.RemoveMatch(rule))
    code, results = reply.body
    if code == 1:
        raise PortalError(f"{method} was cancelled in the desktop's dialog")
    if code != 0:
        raise PortalError(f"{method} failed (portal response {code})")
    return {k: v[1] for k, v in results.items()}


class PortalSession:
    """One RemoteDesktop (with ScreenCast) or ScreenCast-only portal session."""

    def __init__(self, *, input: bool = True, timeout: float = 180.0):
        from jeepney.io.blocking import open_dbus_connection

        self.input = input
        self.kind = "remote_desktop" if input else "screencast"
        self._lock = threading.Lock()
        self.conn = open_dbus_connection("SESSION", enable_fds=True)
        self.handle: str | None = None
        self.streams: list[Stream] = []
        self.devices = 0
        self.closed = False
        try:
            self._start(timeout)
        except BaseException:
            self.close()
            raise

    # ---------------------------------------------------------------- d-bus
    def _addr(self, iface: str):
        from jeepney import DBusAddress

        return DBusAddress(OBJ_PATH, bus_name=BUS_NAME, interface=iface)

    def _call(self, iface: str, method: str, sig: str, *args, timeout: float = 5.0):
        from jeepney import new_method_call
        from jeepney.wrappers import DBusErrorResponse

        msg = new_method_call(self._addr(iface), method, sig, args)
        try:
            with self._lock:
                return call(self.conn, msg, timeout)
        except (DBusErrorResponse, ConnectionError, OSError) as exc:
            self.close()  # the desktop ended the session (revoked, monitor change): start a new one next time
            raise PortalError(f"the desktop ended the session ({exc})") from exc

    def _request(self, iface: str, method: str, sig: str, args: tuple, options: dict, timeout: float) -> dict:
        return request(self.conn, self._lock, iface, method, sig, args, options, timeout)

    def _start(self, timeout: float) -> None:
        iface = RD if self.input else SC
        info = remote_desktop_info() if self.input else screencast_info()
        if not info:
            raise PortalError(f"no {iface} portal on this desktop (install xdg-desktop-portal and your desktop's backend)")
        version = int(info.get("version", 1))
        res = self._request(iface, "CreateSession", "", (), {"session_handle_token": ("s", "do_it_" + secrets.token_hex(4))}, 30)
        self.handle = res["session_handle"]
        restore = _load_token(self.kind)
        if self.input:
            dev = {"types": ("u", DEVICE_KEYBOARD | DEVICE_POINTER)}
            if version >= 2:
                dev["persist_mode"] = ("u", PERSIST_UNTIL_REVOKED)
                if restore:
                    dev["restore_token"] = ("s", restore)
            self._request(RD, "SelectDevices", "o", (self.handle,), dev, 30)
        src = {"types": ("u", SOURCE_MONITOR), "multiple": ("b", True)}
        sc = screencast_info()
        if int(sc.get("AvailableCursorModes", 0)) & CURSOR_EMBEDDED:
            src["cursor_mode"] = ("u", CURSOR_EMBEDDED)
        if not self.input and int(sc.get("version", 1)) >= 4:
            src["persist_mode"] = ("u", PERSIST_UNTIL_REVOKED)
            if restore:
                src["restore_token"] = ("s", restore)
        self._request(SC, "SelectSources", "o", (self.handle,), src, 30)
        res = self._request(iface, "Start", "os", (self.handle, ""), {}, timeout)
        self.devices = int(res.get("devices", 0))
        self.streams = parse_streams(res.get("streams"))
        if self.input and not (self.devices & DEVICE_POINTER and self.devices & DEVICE_KEYBOARD):
            _save_token(self.kind, None)  # never remember a grant without control: ask again next time
            raise PortalError("keyboard and pointer control were not granted in the desktop's dialog")
        if not self.streams:
            _save_token(self.kind, None)
            raise PortalError("no monitor was shared in the desktop's dialog")
        _save_token(self.kind, res.get("restore_token"))

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self.handle:
                from jeepney import DBusAddress, new_method_call

                addr = DBusAddress(self.handle, bus_name=BUS_NAME, interface="org.freedesktop.portal.Session")
                with self._lock:
                    self.conn.send_and_get_reply(new_method_call(addr, "Close"), timeout=2)
        except Exception:
            pass
        try:
            self.conn.close()
        except Exception:
            pass

    # ---------------------------------------------------------------- input
    def pointer_to(self, gx: float, gy: float) -> None:
        stream, lx, ly = stream_for(self.streams, gx, gy)
        self._call(RD, "NotifyPointerMotionAbsolute", "oa{sv}udd", self.handle, {}, stream.node_id, float(lx), float(ly))

    def button(self, button: str, down: bool) -> None:
        self._call(RD, "NotifyPointerButton", "oa{sv}iu", self.handle, {}, BTN_CODES[button], 1 if down else 0)

    def scroll(self, axis: int, steps: int) -> None:
        """axis 0 = vertical, 1 = horizontal; positive steps scroll down / right.
        KWin passes discrete steps on as raw axis deltas, where a wheel notch is 15."""
        from . import desktop

        n = int(steps) * (KWIN_NOTCH if desktop() == "kde" else 1)
        self._call(RD, "NotifyPointerAxisDiscrete", "oa{sv}ui", self.handle, {}, axis, n)

    def keysym(self, keysym: int, down: bool) -> None:
        self._call(RD, "NotifyKeyboardKeysym", "oa{sv}iu", self.handle, {}, int(keysym), 1 if down else 0)

    def keysyms(self, pairs: list[tuple[int, bool]], timeout: float = 5.0) -> None:
        """Pipeline a sequence of keysyms with a single D-Bus reply fence at the end."""
        if not pairs:
            return
        if len(pairs) == 1:
            self.keysym(*pairs[0])
            return
        from jeepney import new_method_call
        from jeepney.low_level import MessageFlag
        from jeepney.wrappers import DBusErrorResponse

        addr = self._addr(RD)
        try:
            with self._lock:
                for sym, down in pairs[:-1]:
                    msg = new_method_call(addr, "NotifyKeyboardKeysym", "oa{sv}iu",
                                          (self.handle, {}, int(sym), 1 if down else 0))
                    msg.header.flags |= MessageFlag.no_reply_expected
                    self.conn.send(msg)
                sym, down = pairs[-1]
                last = new_method_call(addr, "NotifyKeyboardKeysym", "oa{sv}iu",
                                       (self.handle, {}, int(sym), 1 if down else 0))
                call(self.conn, last, timeout)
        except (DBusErrorResponse, ConnectionError, OSError) as exc:
            self.close()
            raise PortalError(f"the desktop ended the session ({exc})") from exc

    # -------------------------------------------------------------- capture
    def pipewire_fd(self) -> int:
        """A PipeWire remote fd for this session's streams. Caller owns it."""
        (fd,) = self._call(SC, "OpenPipeWireRemote", "oa{sv}", self.handle, {})
        return fd.to_raw_fd()


_shared: PortalSession | None = None
_shared_lock = threading.Lock()
_refused: PortalError | None = None  # the user said no: do not ask again in this process


def shared(*, input: bool) -> PortalSession:
    """The process-wide session. A capture-only session is replaced by one
    with input when input is asked for; an input session also serves capture.
    Once the dialog is cancelled or refused, every later call fails at once."""
    global _shared, _refused
    with _shared_lock:
        if _refused is not None:
            raise _refused
        if _shared is not None and not _shared.closed and (_shared.input or not input):
            return _shared
        if _shared is not None:
            _shared.close()
            _shared = None
        try:
            _shared = PortalSession(input=input)
        except PortalError as exc:
            _refused = exc
            raise
        return _shared


def refused() -> PortalError | None:
    return _refused


def ask_again() -> None:
    """Let the next capture or input request open the dialog once more."""
    global _refused
    _refused = None


def close_shared() -> None:
    """Close the session. Does not wait for a dialog that is still open."""
    global _shared
    if not _shared_lock.acquire(timeout=1.0):
        return  # a dialog is still open; exiting the process ends the session
    try:
        if _shared is not None:
            _shared.close()
            _shared = None
    finally:
        _shared_lock.release()
