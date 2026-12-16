"""Input for wlroots-style compositors (Hyprland, Sway) through the Wayland protocols
zwlr_virtual_pointer_unstable_v1 and zwp_virtual_keyboard_unstable_v1, spoken directly
over the Wayland socket. Opcodes follow the protocol XML (request order)."""
from __future__ import annotations

import array
import os
import socket
import struct
import time
from typing import Callable

POINTER_MANAGER = "zwlr_virtual_pointer_manager_v1"
KEYBOARD_MANAGER = "zwp_virtual_keyboard_manager_v1"

BTN_CODES = {"left": 0x110, "right": 0x111, "middle": 0x112}
MOD_MASKS = {0xFFE1: 1, 0xFFE2: 1, 0xFFE3: 4, 0xFFE4: 4, 0xFFE9: 8, 0xFFEA: 8, 0xFFEB: 64, 0xFFEC: 64}
SHIFT_L = 0xFFE1
WHEEL_NOTCH = 15
# Keys a keymap ties to modifiers, as a real keyboard's keymap does.
MODIFIER_MAP = {
    "Shift": (0xFFE1, 0xFFE2), "Lock": (0xFFE5,), "Control": (0xFFE3, 0xFFE4), "Mod1": (0xFFE9, 0xFFEA, 0xFFE7, 0xFFE8),
    "Mod2": (0xFF7F,), "Mod4": (0xFFEB, 0xFFEC, 0xFFED, 0xFFEE), "Mod5": (0xFE03, 0xFF7E),
}
# Latin-1 letters (ü é ñ ß ...) are placed when the keyboard starts, so typing
# them never switches keymaps (X11 apps under XWayland read a key sent right
# after a switch with the old map and drop it).
EXTRA_KEYSYMS = range(0xA0, 0x100)


def _spare(sym: int) -> bool:
    """A layout key that may carry another character instead: nothing on it,
    or a media/launcher (XF86) key or F13-F35 that nothing types."""
    return sym == 0 or 0x1008FE00 <= sym <= 0x1008FFFF or 0xFFCA <= sym <= 0xFFE0


class KeyPlan:
    """Which key code carries which keysym. Keys of the compositor's own layout
    keep their codes, so its key binds see the key an app sees (Hyprland reads
    binds through its configured layout, not the virtual keyboard's keymap).
    Other characters go on spare codes no bind uses."""

    def __init__(self, layout: dict[int, tuple[int, int]], avoid_syms=frozenset(), avoid_codes=frozenset()):
        self.keys: dict[int, list[int]] = {}  # xkb keycode -> keysyms by level
        self.where: dict[int, tuple[int, int]] = {}  # keysym -> (keycode, level)
        self.spare: list[int] = []
        self.extra: list[int] = []  # spare codes in use, oldest first
        for code in range(9, 256):
            syms = layout.get(code, (0, 0))
            if code not in avoid_codes and _spare(syms[0]) and syms[0] not in avoid_syms:
                self.spare.append(code)
                continue
            self.keys[code] = [s for s in syms if s] or [0]
            for level, sym in enumerate(syms):
                if sym:
                    self.where.setdefault(sym, (code, level))
        for sym in EXTRA_KEYSYMS:
            if sym not in self.where and self.spare:
                self.place(sym)

    def place(self, sym: int) -> None:
        """Put a keysym on a spare code, reusing the oldest one when none is free."""
        if self.spare:
            code = self.spare.pop(0)
        elif self.extra:
            code = self.extra.pop(0)
            self.where.pop(self.keys[code][0], None)
        else:
            raise RuntimeError("no key code is free for this character")
        self.keys[code] = [sym]
        self.where[sym] = (code, 0)
        self.extra.append(code)


def default_plan() -> KeyPlan:
    """The system's default layout (XKB_DEFAULT_LAYOUT, else us), nothing avoided."""
    from .xkb import layout_keys

    return KeyPlan(layout_keys())


def default_socket_path() -> str:
    display = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
    if os.path.isabs(display):
        return display
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), display)


def _now() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


def _pack(obj: int, op: int, sig: str, args) -> bytes:
    body = bytearray()
    for kind, value in zip(sig, args):
        if kind == "s":
            raw = value.encode() + b"\0"
            body += struct.pack("<I", len(raw)) + raw + b"\0" * (-len(raw) % 4)
        elif kind == "i":
            body += struct.pack("<i", value)
        elif kind == "f":
            body += struct.pack("<i", round(value * 256))
        else:
            body += struct.pack("<I", value)
    return struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body


def _string(data: bytes, at: int) -> tuple[str, int]:
    (n,) = struct.unpack_from("<I", data, at)
    text = data[at + 4 : at + 4 + n - 1].decode()
    return text, at + 4 + n + (-n % 4)


class _Connection:
    def __init__(self, socket_path: str | None) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            self.sock.connect(socket_path or default_socket_path())
        except OSError:
            self.sock.close()
            raise
        self.buf = b""
        self.last_id = 1
        self.waiting = 0
        self.globals: dict[str, tuple[int, int]] = {}
        self.registry = self.new_id()
        self.send(1, 1, "n", self.registry)
        self.roundtrip()

    def new_id(self) -> int:
        self.last_id += 1
        return self.last_id

    def send(self, obj: int, op: int, sig: str, *args, fd: int | None = None) -> None:
        msg = _pack(obj, op, sig, args)
        try:
            if fd is None:
                self.sock.sendall(msg)
            else:
                self.sock.sendmsg([msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])
        except OSError:
            self.dispatch(block=False)  # a compositor posts its error, then hangs up
            raise

    def roundtrip(self) -> None:
        self.waiting = self.new_id()
        self.send(1, 0, "n", self.waiting)
        while self.waiting:
            self.dispatch(block=True)

    def dispatch(self, block: bool) -> None:
        try:
            data, ancdata, _, _ = self.sock.recvmsg(65536, socket.CMSG_SPACE(16 * 4), 0 if block else socket.MSG_DONTWAIT)
        except BlockingIOError:
            return
        for level, kind, payload in ancdata:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                for fd in array.array("i", payload[: len(payload) - len(payload) % 4]):
                    os.close(fd)
        if not data:
            raise RuntimeError("the Wayland compositor closed the connection")
        self.buf += data
        while len(self.buf) >= 8:
            obj, word = struct.unpack_from("<II", self.buf)
            size, op = word >> 16, word & 0xFFFF
            if len(self.buf) < size:
                return
            body, self.buf = self.buf[8:size], self.buf[size:]
            self._event(obj, op, body)

    def _event(self, obj: int, op: int, body: bytes) -> None:
        if obj == 1 and op == 0:
            target, code = struct.unpack_from("<II", body)
            message, _ = _string(body, 8)
            raise RuntimeError(f"Wayland protocol error on object {target} (code {code}): {message}")
        if obj == self.registry and op == 0:
            (name,) = struct.unpack_from("<I", body)
            interface, at = _string(body, 4)
            (version,) = struct.unpack_from("<I", body, at)
            self.globals.setdefault(interface, (name, version))
        elif obj == self.waiting and op == 0:
            self.waiting = 0

    def bind(self, interface: str, version: int) -> int:
        name, _ = self.globals[interface]
        obj = self.new_id()
        self.send(self.registry, 0, "usun", name, interface, version, obj)
        return obj

    def close(self) -> None:
        self.sock.close()


def available_globals(socket_path: str | None = None) -> set[str]:
    conn = _Connection(socket_path)
    try:
        return set(conn.globals)
    finally:
        conn.close()


class VirtualInput:
    def __init__(self, layout: tuple[float, float, float, float], socket_path: str | None = None,
                 plan: KeyPlan | None = None) -> None:
        self.layout = layout
        self.closed = False
        self.plan = plan or default_plan()
        self.shifted: set[int] = set()  # keys pressed with an added Shift
        self.down: dict[int, int] = {}
        self.buttons: set[str] = set()
        self.mods = 0
        self.gate: Callable[[], None] = lambda: None
        self.conn = _Connection(socket_path)
        try:
            missing = [g for g in ("wl_seat", POINTER_MANAGER, KEYBOARD_MANAGER) if g not in self.conn.globals]
            if missing:
                raise RuntimeError(f"the Wayland compositor does not offer {', '.join(missing)}")
            seat = self.conn.bind("wl_seat", 1)
            self.pointer_manager = self.conn.bind(POINTER_MANAGER, 1)
            keyboard_manager = self.conn.bind(KEYBOARD_MANAGER, 1)
            self.pointer = self.conn.new_id()
            self.conn.send(self.pointer_manager, 0, "on", seat, self.pointer)
            self.keyboard = self.conn.new_id()
            self.conn.send(keyboard_manager, 0, "on", seat, self.keyboard)
            self.conn.roundtrip()
            self._upload_keymap()
        except BaseException:
            self.closed = True
            self.conn.close()
            raise

    def _send(self, obj: int, op: int, sig: str, *args, fd: int | None = None) -> None:
        try:
            self.conn.send(obj, op, sig, *args, fd=fd)
            self.conn.dispatch(block=False)
        except (OSError, RuntimeError):
            self.close()
            raise

    def pointer_to(self, gx: float, gy: float) -> None:
        self.gate()
        x0, y0, w, h = self.layout
        w, h = round(w), round(h)
        x = min(max(round(gx - x0), 0), w)
        y = min(max(round(gy - y0), 0), h)
        self._send(self.pointer, 1, "uuuuu", _now(), x, y, w, h)
        self._send(self.pointer, 4, "")

    def button(self, button: str, down: bool) -> None:
        self.gate()
        self._send(self.pointer, 2, "uuu", _now(), BTN_CODES[button], 1 if down else 0)
        self._send(self.pointer, 4, "")
        (self.buttons.add if down else self.buttons.discard)(button)

    def scroll(self, axis: int, steps: int) -> None:
        self.gate()
        self._send(self.pointer, 5, "u", 0)
        self._send(self.pointer, 7, "uufi", _now(), axis, WHEEL_NOTCH * steps, steps)
        self._send(self.pointer, 4, "")

    def keysym(self, keysym: int, down: bool) -> None:
        """Press or release the key for a keysym. A level-2 keysym (A, !) is
        typed as Shift plus its key, as on a real keyboard."""
        if keysym not in self.plan.where:
            self.gate()
            self.plan.place(keysym)
            self._upload_keymap()
        code, level = self.plan.where[keysym]
        if down and level == 1 and not self.mods & 1:
            self._key(self.plan.where[SHIFT_L][0], SHIFT_L, True)
            self.shifted.add(code)
        self._key(code, keysym, down)
        if not down and code in self.shifted:
            self.shifted.discard(code)
            self._key(self.plan.where[SHIFT_L][0], SHIFT_L, False)

    def _key(self, code: int, keysym: int, down: bool) -> None:
        self.gate()
        self._send(self.keyboard, 1, "uuu", _now(), code - 8, 1 if down else 0)
        if down:
            self.down[code] = keysym
        else:
            self.down.pop(code, None)
        mask = MOD_MASKS.get(keysym)
        if mask:
            self.mods = self.mods | mask if down else self.mods & ~mask
            self._send(self.keyboard, 2, "uuuu", self.mods, 0, 0, 0)

    def sync(self) -> None:
        """Return once the compositor has handled everything sent so far."""
        try:
            self.conn.roundtrip()
        except (OSError, RuntimeError):
            self.close()
            raise

    def release_all(self) -> None:
        for code, keysym in reversed(list(self.down.items())):
            self._key(code, keysym, False)
        self.shifted.clear()
        for button in list(self.buttons):
            self.button(button, False)

    def _upload_keymap(self) -> None:
        data = keymap_text(self.plan.keys).encode() + b"\0"
        fd = os.memfd_create("do-it-keymap", os.MFD_CLOEXEC)
        try:
            os.write(fd, data)
            self._send(self.keyboard, 0, "uu", 1, len(data), fd=fd)
        finally:
            os.close(fd)
        if self.mods:
            self._send(self.keyboard, 2, "uuuu", self.mods, 0, 0, 0)
        try:
            self.conn.roundtrip()
        except (OSError, RuntimeError):
            self.close()
            raise

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.conn.send(self.pointer, 8, "")
            self.conn.send(self.keyboard, 3, "")
            self.conn.send(self.pointer_manager, 1, "")
        except OSError:
            pass
        self.conn.close()


def keymap_text(keys: dict[int, list[int]]) -> str:
    """An xkb keymap with each keycode carrying its keysyms by level."""
    lines = ["xkb_keymap {", 'xkb_keycodes "(unnamed)" {', "minimum = 8;", "maximum = 255;"]
    lines += [f"<K{code}> = {code};" for code in keys]
    lines += ["};", 'xkb_types "(unnamed)" { include "complete" };', 'xkb_compatibility "(unnamed)" { include "complete" };']
    lines += ['xkb_symbols "(unnamed)" {']
    lines += [f"key <K{code}> {{[{', '.join(f'0x{s:08x}' for s in syms)}]}};" for code, syms in keys.items()]
    for name, mod_syms in MODIFIER_MAP.items():
        codes = [f"<K{code}>" for code, syms in keys.items() if syms[0] in mod_syms]
        if codes:
            lines.append(f"modifier_map {name} {{ {', '.join(codes)} }};")
    lines += ["};", "};", ""]
    return "\n".join(lines)
