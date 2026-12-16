"""Do It key names -> X keysyms, and Linux evdev codes we listen for.

Pure data. Key names are the canonical ones from `act/keys.py` (macOS
spelling: cmd = Super, option = Alt). Both X11 (XTest) and the Wayland
RemoteDesktop portal take keysyms, which follow the active keyboard layout,
so `press ctrl+z` means the key that types "z" on an AZERTY keyboard too.
"""
from __future__ import annotations

NAMED_KEYSYMS: dict[str, int] = {
    "return": 0xFF0D, "tab": 0xFF09, "space": 0x0020, "delete": 0xFF08, "escape": 0xFF1B,
    "forwarddelete": 0xFFFF, "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
    "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54, "help": 0xFF6A, "capslock": 0xFFE5,
    "f1": 0xFFBE, "f2": 0xFFBF, "f3": 0xFFC0, "f4": 0xFFC1, "f5": 0xFFC2, "f6": 0xFFC3, "f7": 0xFFC4,
    "f8": 0xFFC5, "f9": 0xFFC6, "f10": 0xFFC7, "f11": 0xFFC8, "f12": 0xFFC9,
    "volumeup": 0x1008FF13, "volumedown": 0x1008FF11, "mute": 0x1008FF12,
    # modifiers
    "cmd": 0xFFEB, "shift": 0xFFE1, "option": 0xFFE9, "control": 0xFFE3,
    "rightcmd": 0xFFEC, "rightshift": 0xFFE2, "rightoption": 0xFFEA, "rightcontrol": 0xFFE4,
}

# Keys with no Linux equivalent are skipped rather than mapped to something else.
UNMAPPED = frozenset({"fn"})

# Characters `type` sends as named keys rather than as text.
CHAR_KEYS = {"\n": "return", "\r": "return", "\t": "tab"}


def char_keysym(ch: str) -> int:
    """Keysym for one character: Latin-1 maps directly, the rest to the
    Unicode keysym range (0x01000000 + code point)."""
    if ch in CHAR_KEYS:
        return NAMED_KEYSYMS[CHAR_KEYS[ch]]
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x01000000 | cp


def keysym_for(key: str) -> int | None:
    """Keysym for a canonical Do It key name, or None if it has none."""
    if key in UNMAPPED:
        return None
    if key in NAMED_KEYSYMS:
        return NAMED_KEYSYMS[key]
    if len(key) == 1:
        return char_keysym(key)
    return None


# evdev (linux/input-event-codes.h)
EV_SYN, EV_KEY, EV_REL, EV_ABS = 0x00, 0x01, 0x02, 0x03
SYN_REPORT = 0
KEY_ESC, KEY_Z, KEY_LEFTMETA, KEY_RIGHTMETA = 1, 44, 125, 126
BTN_MISC = 0x100  # codes >= this are buttons (mouse, touchpad, stylus), not keys
REL_WHEEL, REL_HWHEEL = 0x08, 0x06
