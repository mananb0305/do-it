"""The scrcpy 5.1 control protocol, as pure functions. Private to do_it.phone.

No sockets and no I/O: `encode` turns a message into the bytes the server reads, `decode` turns them back (FakeLink
and the tests read messages, never bytes). The golden bytes are scrcpy's own, from
.audit/tmp/alts-src/scrcpy/app/tests/test_control_msg_serialize.c; a test per message type pins them.

The protocol is internal to scrcpy and changes between releases (doc/develop.md: the server refuses a client whose
version differs). `PROTOCOL` is the one version this module speaks. `_link` passes it as the server's first argument and
refuses a jar of any other version, so drift ends in the degraded mode (adb screencap + adb input), never a guess.

Positional messages carry the size of the picture the point was taken in. The server drops a touch or a scroll whose
size is not its current video size (Controller.java:498): a rotation between the look and the tap drops the tap
instead of landing it in the wrong place.

Integers are big endian. Field layouts (bytes after the 1-byte type):
    INJECT_KEYCODE       action u8, keycode u32, repeat u32, metastate u32
    INJECT_TEXT          length u32, utf-8 (at most INJECT_TEXT_MAX bytes)
    INJECT_TOUCH_EVENT   action u8, pointer u64, x u32, y u32, width u16, height u16, pressure u16 (1.0 = 0xffff),
                         action_button u32, buttons u32
    INJECT_SCROLL_EVENT  x u32, y u32, width u16, height u16, hscroll i16, vscroll i16 (both [-16, 16] scaled to
                         i16), buttons u32
    SET_CLIPBOARD        sequence u64, paste u8, length u32, utf-8 (at most CLIPBOARD_MAX bytes)
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import NamedTuple

PROTOCOL = "5.1"

# Message types (app/src/control_msg.h, the enum's order). Only what the phone's hands send is listed.
INJECT_KEYCODE = 0
INJECT_TEXT = 1
INJECT_TOUCH_EVENT = 2
INJECT_SCROLL_EVENT = 3
SET_CLIPBOARD = 9

# Device messages (server -> client on the control socket). With clipboard_autosync=false only ACK_CLIPBOARD arrives,
# once per SET_CLIPBOARD whose sequence is not 0.
DEVICE_CLIPBOARD = 0
DEVICE_ACK_CLIPBOARD = 1
DEVICE_UHID_OUTPUT = 2

DOWN, UP, MOVE = 0, 1, 2  # AMOTION_EVENT_ACTION_*
KEY_DOWN, KEY_UP = 0, 1  # AKEY_EVENT_ACTION_*
FINGER = 0xFFFFFFFFFFFFFFFE  # SC_POINTER_ID_GENERIC_FINGER: a touch, not a mouse
BUTTON_PRIMARY = 1
INJECT_TEXT_MAX = 300  # bytes of utf-8
CLIPBOARD_MAX = (1 << 18) - 14  # SC_CONTROL_MSG_CLIPBOARD_TEXT_MAX_LENGTH

# Do It's key names (act/keys.py KEY_CODES) -> Android key codes (android.view.KeyEvent). "home" is the keyboard's Home
# (start of line), as on the laptop; the phone's Home button is the adb op `home`, not a key.
ANDROID_KEYS: dict[str, int] = {
    **{chr(c): 29 + c - ord("a") for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 7 + d for d in range(10)},
    "return": 66, "tab": 61, "space": 62, "delete": 67, "forwarddelete": 112, "escape": 111,
    "home": 122, "end": 123, "pageup": 92, "pagedown": 93,
    "left": 21, "right": 22, "up": 19, "down": 20,
    ",": 55, ".": 56, "`": 68, "-": 69, "=": 70, "[": 71, "]": 72, "\\": 73, ";": 74, "'": 75, "/": 76,
    "volumeup": 24, "volumedown": 25, "mute": 164,
    "shift": 59, "rightshift": 60, "control": 113, "rightcontrol": 114, "option": 57, "rightoption": 58,
    "cmd": 117, "rightcmd": 118,
}
# The AMETA_* state a held modifier adds to a key event (android.view.KeyEvent): the side bit and the either-side bit.
ANDROID_META: dict[str, int] = {
    "shift": 0x41, "rightshift": 0x81, "option": 0x12, "rightoption": 0x22,
    "control": 0x3000, "rightcontrol": 0x5000, "cmd": 0x30000, "rightcmd": 0x50000,
}


class Size(NamedTuple):
    """A picture's size in pixels: the phone stream's frame (what the model sees and taps in) or the device screen."""
    width: int
    height: int


@dataclass(frozen=True)
class Touch:
    """One finger event. x, y are pixels of a picture of `size` (the phone frame the act was planned on)."""
    action: int  # DOWN, UP or MOVE
    x: int
    y: int
    size: Size
    pressure: float = 1.0  # 0.0 on UP
    pointer: int = FINGER
    action_button: int = 0
    buttons: int = 0


@dataclass(frozen=True)
class Scroll:
    x: int
    y: int
    size: Size
    h: float  # [-16, 16]
    v: float
    buttons: int = 0


@dataclass(frozen=True)
class Key:
    action: int  # KEY_DOWN or KEY_UP
    code: int  # an ANDROID_KEYS value
    repeat: int = 0
    meta: int = 0  # AMETA_* of the modifiers held


@dataclass(frozen=True)
class Text:
    """ASCII typed as key presses by the server. At most INJECT_TEXT_MAX bytes; longer text is several messages."""
    text: str


@dataclass(frozen=True)
class Paste:
    """SET_CLIPBOARD with paste=true: the server puts `text` in the phone's clipboard and presses paste. How the hands
    type every text: it lands in the field at once, in any language. The text stays in the phone's clipboard, readable by any app, so it is
    for captions and never secrets (tier 1 refuses a typed secret before it gets here). `sequence` != 0 asks the server
    for an ACK_CLIPBOARD carrying it."""
    text: str
    sequence: int = 0


Message = Touch | Scroll | Key | Text | Paste


_KEYCODE = struct.Struct(">BBIII")
_TOUCH = struct.Struct(">BBQiiHHHII")
_SCROLL = struct.Struct(">BiiHHhhI")
_TEXT = struct.Struct(">BI")
_CLIPBOARD = struct.Struct(">BQBI")
_U32 = struct.Struct(">I")


def _u16fp(f: float) -> int:
    """[0, 1] as scrcpy's u16 fixed point (util/binary.h): 1.0 is 0xffff."""
    return min(int(max(0.0, min(1.0, f)) * 0x10000), 0xFFFF)


def _i16fp(f: float) -> int:
    """[-1, 1] as scrcpy's i16 fixed point: 1.0 is 0x7fff."""
    return min(int(max(-1.0, min(1.0, f)) * 0x8000), 0x7FFF)


def _utf8(text: str, limit: int) -> bytes:
    data = text.encode("utf-8")
    if len(data) > limit:
        raise ValueError(f"{len(data)} bytes of text, over the {limit} one message carries")
    return data


def encode(m: Message) -> bytes:
    """One message as the server reads it. Raises ValueError for text over its limit (the planner chunks first)."""
    if isinstance(m, Touch):
        return _TOUCH.pack(INJECT_TOUCH_EVENT, m.action, m.pointer, m.x, m.y, m.size.width, m.size.height,
                           _u16fp(m.pressure), m.action_button, m.buttons)
    if isinstance(m, Scroll):
        return _SCROLL.pack(INJECT_SCROLL_EVENT, m.x, m.y, m.size.width, m.size.height, _i16fp(m.h / 16),
                            _i16fp(m.v / 16), m.buttons)
    if isinstance(m, Key):
        return _KEYCODE.pack(INJECT_KEYCODE, m.action, m.code, m.repeat, m.meta)
    if isinstance(m, Text):
        data = _utf8(m.text, INJECT_TEXT_MAX)
        return _TEXT.pack(INJECT_TEXT, len(data)) + data
    data = _utf8(m.text, CLIPBOARD_MAX)
    return _CLIPBOARD.pack(SET_CLIPBOARD, m.sequence, 1, len(data)) + data


def decode(b: bytes) -> Message:
    """The inverse of `encode`, for tests and FakeLink. Raises ValueError on a type this module does not send."""
    kind = b[0] if b else None
    try:
        if kind == INJECT_TOUCH_EVENT:
            _, action, pointer, x, y, w, h, pressure, action_button, buttons = _TOUCH.unpack(b)
            return Touch(action, x, y, Size(w, h), 1.0 if pressure == 0xFFFF else pressure / 0x10000, pointer,
                         action_button, buttons)
        if kind == INJECT_SCROLL_EVENT:
            _, x, y, w, h, hs, vs, buttons = _SCROLL.unpack(b)
            return Scroll(x, y, Size(w, h), *(16.0 if v == 0x7FFF else v / 0x8000 * 16 for v in (hs, vs)), buttons)
        if kind == INJECT_KEYCODE:
            _, action, code, repeat, meta = _KEYCODE.unpack(b)
            return Key(action, code, repeat, meta)
        if kind == INJECT_TEXT:
            _, n = _TEXT.unpack_from(b)
            return Text(b[_TEXT.size:_TEXT.size + n].decode("utf-8"))
        if kind == SET_CLIPBOARD:
            _, sequence, paste, n = _CLIPBOARD.unpack_from(b)
            if paste:
                return Paste(b[_CLIPBOARD.size:_CLIPBOARD.size + n].decode("utf-8"), sequence)
    except struct.error as exc:
        raise ValueError(f"a malformed control message: {exc}") from exc
    raise ValueError(f"not a control message this module sends: {b[:1].hex()}")


def device_message_length(b: bytes | bytearray) -> int | None:
    """The length of the device message at the front of `b` (app/src/device_msg.c), None while it is incomplete."""
    if not b:
        return None
    if b[0] == DEVICE_ACK_CLIPBOARD:
        n = 9
    elif b[0] == DEVICE_CLIPBOARD:
        n = 5 + _U32.unpack_from(b, 1)[0] if len(b) >= 5 else None
    elif b[0] == DEVICE_UHID_OUTPUT:
        n = 5 + int.from_bytes(b[3:5], "big") if len(b) >= 5 else None
    else:
        raise ValueError(f"an unknown device message type {b[0]}")
    return n if n is not None and len(b) >= n else None


def ack_sequence(b: bytes) -> int | None:
    """A device message -> the sequence of an ACK_CLIPBOARD, or None for any other device message."""
    if len(b) == 9 and b[0] == DEVICE_ACK_CLIPBOARD:
        return int.from_bytes(b[1:], "big")
    return None


def server_args(scid: int, max_size: int, max_fps: int = 15, bit_rate: int = 8_000_000) -> list[str]:
    """The `app_process` arguments after the class name for OUR server instance, so the user's scrcpy window (another
    client of another server) is never touched:
        PROTOCOL, scid=%08x, log_level=info, video=true, audio=false, control=true, raw_stream=true,
        send_dummy_byte=true, tunnel_forward=true, max_size, max_fps, video_bit_rate, video_codec=h264,
        capture_orientation=@0, clipboard_autosync=false, stay_awake=true, show_touches=false, cleanup=true,
        power_on=true.
    Every key is one scrcpy 5.1's Options.java reads; `scid` is 31 bits, printed as 8 hex digits. Options apply in
    order: raw_stream turns off the codec, size and frame headers and the dummy byte, and send_dummy_byte turns the
    byte back on. With tunnel_forward, adb accepts a connection before the server listens; that one byte is how
    `_link` tells a live server from adb's empty tunnel (DesktopConnection.java, app/src/server.c)."""
    return [PROTOCOL, f"scid={scid:08x}", "log_level=info", "video=true", "audio=false", "control=true",
            "raw_stream=true", "send_dummy_byte=true", "tunnel_forward=true", f"max_size={max_size}",
            f"max_fps={max_fps}", f"video_bit_rate={bit_rate}", "video_codec=h264", "capture_orientation=@0",
            "clipboard_autosync=false", "stay_awake=true", "show_touches=false", "cleanup=true", "power_on=true"]
