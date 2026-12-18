"""Android UI hierarchy (uiautomator XML) -> clickable controls and password-field detection. Private to do_it.phone.

Mirrors linux/atspi.py's control model: fails soft (empty on failure/timeout), strips secrets/password values, and
scales device pixel bounds `[x1,y1][x2,y2]` into phone frame pixels so `observe(on="phone")` and `click @"Name"` use
the exact same coordinates the vision model sees.
"""
from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from ._wire import Size

CONTROLS_MAX = 25
NAME_CHARS = 60
SECRETISH = re.compile(r"\d{6,}|(?=\S*\d)(?=\S*[A-Za-z])\S{20,}")
_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_ROLES = {
    "EditText": "field",
    "AutoCompleteTextView": "field",
    "MultiAutoCompleteTextView": "field",
    "Button": "button",
    "ImageButton": "button",
    "MaterialButton": "button",
    "FloatingActionButton": "button",
    "CheckBox": "check",
    "CheckedTextView": "check",
    "RadioButton": "radio",
    "Switch": "switch",
    "SwitchCompat": "switch",
    "ToggleButton": "switch",
    "SeekBar": "slider",
    "Spinner": "menu",
    "Tab": "tab",
}


@dataclass(frozen=True)
class PhoneControl:
    """One interactive Android UI element, in phone frame pixels."""
    role: str
    name: str
    box: tuple[int, int, int, int]  # x, y, w, h in phone frame pixels
    states: tuple[str, ...] = ()
    password: bool = False
    focused: bool = False

    @property
    def middle(self) -> tuple[int, int]:
        x, y, w, h = self.box
        return x + w // 2, y + h // 2


def norm(name: str) -> str:
    """Case-, punctuation- and spacing-insensitive key (matching linux/atspi.py)."""
    s = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(re.findall(r"\w+", s)) or "".join(c for c in s if c.isprintable() and not c.isspace())


def _clean(text: str) -> str:
    text = " ".join((text or "").split())
    if not text or SECRETISH.search(text):
        return ""
    return text[:NAME_CHARS]


def _bounds(raw: str) -> tuple[int, int, int, int] | None:
    m = _BOUNDS.fullmatch((raw or "").strip())
    if not m:
        return None
    x1, y1, x2, y2 = (int(m[i]) for i in range(1, 5))
    return (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None


def _role(cls: str, clickable: bool, editable: bool, scrollable: bool) -> str:
    tail = cls.rsplit(".", 1)[-1] if cls else ""
    if tail in _ROLES:
        return _ROLES[tail]
    if editable:
        return "field"
    if clickable:
        return "button"
    if scrollable:
        return "list"
    return "item"


def _xml_slice(raw: str) -> str:
    start = raw.find("<hierarchy")
    if start < 0:
        return ""
    end = raw.rfind("</hierarchy>")
    return raw[start:end + len("</hierarchy>")] if end > start else ""


def parse_ui(raw_xml: str, frame_size: Size, device_size: Size | None = None) -> tuple[PhoneControl, ...]:
    """Parse `uiautomator dump` XML into PhoneControls in `frame_size` pixels. Pure; returns () on bad XML."""
    xml_text = _xml_slice(raw_xml)
    if not xml_text or frame_size.width <= 0 or frame_size.height <= 0:
        return ()
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ()
    if device_size is None:
        first = root.find("node")
        rb = _bounds(first.attrib.get("bounds", "")) if first is not None else None
        device_size = Size(rb[2], rb[3]) if rb else frame_size
    sx = frame_size.width / max(1, device_size.width)
    sy = frame_size.height / max(1, device_size.height)

    out: list[PhoneControl] = []
    seen_boxes: set[tuple[str, tuple[int, int, int, int]]] = set()
    for node in root.iter("node"):
        a = node.attrib
        if a.get("enabled", "true") == "false":
            continue
        b = _bounds(a.get("bounds", ""))
        if b is None:
            continue
        cls = a.get("class", "")
        clickable = a.get("clickable") == "true"
        editable = "EditText" in cls or a.get("editable") == "true"
        scrollable = a.get("scrollable") == "true"
        password = a.get("password") == "true"
        focused = a.get("focused") == "true"
        if not (clickable or editable or password or focused or a.get("checkable") == "true"):
            continue
        role = _role(cls, clickable, editable, scrollable)
        if password:
            # Never expose typed password characters; keep only a non-secret content-desc or "password".
            name = _clean(a.get("content-desc", "")) or "password"
        else:
            name = _clean(a.get("content-desc", "")) or _clean(a.get("text", ""))
        if not name:
            continue
        x = max(0, round(b[0] * sx))
        y = max(0, round(b[1] * sy))
        w = max(1, min(frame_size.width - x, round((b[2] - b[0]) * sx)))
        h = max(1, min(frame_size.height - y, round((b[3] - b[1]) * sy)))
        box = (x, y, w, h)
        key = (norm(name), box)
        if key in seen_boxes:
            continue
        seen_boxes.add(key)
        states = tuple(s for s, on in (("focused", focused), ("checked", a.get("checked") == "true")) if on)
        out.append(PhoneControl(role, name, box, states, password=password, focused=focused))
    return tuple(out)


def listing(items: tuple[PhoneControl, ...], limit: int = CONTROLS_MAX) -> list[tuple[PhoneControl, int]]:
    """Number duplicate names as #1, #2... (0 when unique), capped to `limit`."""
    counts: dict[str, int] = {}
    for c in items:
        k = norm(c.name)
        counts[k] = counts.get(k, 0) + 1
    seen: dict[str, int] = {}
    out: list[tuple[PhoneControl, int]] = []
    for c in items[:limit]:
        k = norm(c.name)
        seen[k] = seen.get(k, 0) + 1
        out.append((c, seen[k] if counts[k] > 1 else 0))
    return out


def pick(items: tuple[PhoneControl, ...], name: str, nth: int | None = None) -> tuple[PhoneControl | None, str]:
    """Resolve `click @"Name"` or `click @"Name"#N` against parsed phone controls."""
    key = norm(name)
    hits = [c for c in items if key and norm(c.name) == key]
    if not hits:
        return None, f'no control named "{name}" on the phone'
    if nth is not None:
        if not 1 <= nth <= len(hits):
            return None, f'there {"is one control" if len(hits) == 1 else f"are {len(hits)} controls"} named "{name}", not {nth}'
        return hits[nth - 1], ""
    if len(hits) > 1:
        return None, f'{len(hits)} controls on the phone are named "{name}": say which, as @"{name}"#1 to #{len(hits)}'
    return hits[0], ""


def password_focused(items: tuple[PhoneControl, ...]) -> bool:
    """True when the focused Android UI node is a password field."""
    return any(c.password and c.focused for c in items)
