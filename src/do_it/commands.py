"""Line-command grammar, incremental parser and validation.

One command per line; a line is executed as soon as its newline arrives.

    move X Y            click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
    press KEY[+KEY]     hold KEY | release KEY                  wait MS
    hold mouse [left|right|middle] | release mouse
    inspect X Y W H     say "short spoken reply"                done "summary"
    task add "..." | task activate ID | task done ID | note "..."
    open "app"          focus "app or window title"
                        (start an installed app, or raise a window: one step, no typing)
    home | back | recents | transfer "path" | transfer clipboard | mirror on|off|left|center|right
                        (with on="phone" only: the phone's keys, a laptop file or the copied picture into its
                        gallery, and Do It's own mirror window shown, closed or moved; open "app" opens a phone app
                        there, and focus is refused)
    open "https://..."  (open a web page in a new tab of the browser in use)
    click @"Name"       click @"Name"#2
                        (the control of that name in the window in front, found right before the click)
    point X Y ["label"]   circle X Y R   arrow X1 Y1 X2 Y2   highlight X Y W H
    text "big text"       color NAME|#rrggbb                 clear
                          (draw on the overlay, never act)

Coordinates are screenshot pixels. The parser is lenient with what models
actually write: bullets, numbering, backticks, code fences, commas between
numbers, `click(10, 20)` and smart quotes are accepted. Prose lines that do
not start with a verb are ignored (kept in `LineParser.prose`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Union

from .act.keys import MODIFIERS, normalize_key, parse_combo

INK_VERBS = {"circle", "arrow", "highlight", "clear"}
VERBS = {
    "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
    "wait", "inspect", "say", "done", "task", "note", "point", "text", "color", "open", "focus",
} | INK_VERBS
VERB_ALIASES = {
    "doubleclick": "double", "double_click": "double", "dblclick": "double",
    "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
    "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait",
    "finish": "done", "write": "type", "colour": "color",
}
# Commands that change the outside world (used by safety and timing).
MUTATING = {"click", "double", "drag", "type", "press", "hold", "scroll"}
POINTER = {"move", "click", "double", "drag", "scroll", "inspect"}
SHOW_VERBS = {"point_at", "text", "color"} | INK_VERBS
COORD_VERBS = POINTER | {"point_at", "circle", "arrow", "highlight"}
STRING_VERBS = {"type", "say", "done", "note", "text"}
PHONE_VERBS = {"home", "back", "recents", "transfer", "mirror"}  # only with on="phone" (phone.OPS, with open)
LAPTOP_ONLY = {"focus"}  # the phone has no windows to raise
MIRROR_SIDES = {"left": "left", "center": "center", "centre": "center", "middle": "center", "right": "right"}
MAX_PATH_CHARS = 4096
MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_LABEL_CHARS = 120
MAX_APP_CHARS = 80
MAX_URL_CHARS = 2_000
# What reads as a link rather than an app's name: a scheme with //, or a scheme that runs or reads something.
URL_LIKE = re.compile(r"[a-z][a-z0-9+.-]*://|(?:javascript|data|file|mailto|vbscript|about|blob|chrome|view-source):", re.I)
MAX_TEXT_CHARS = 300
COLORS = {
    "blue": "#4285ff", "red": "#ea4335", "green": "#34a853", "yellow": "#fbbc04", "orange": "#fa7b17",
    "purple": "#a142f4", "pink": "#f538a0", "cyan": "#24c1e0", "white": "#ffffff", "black": "#202124",
}


@dataclass
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    # The line as the model wrote it, when `raw` was rewritten (coordinates
    # converted from the model's grid). Shown back to that model.
    source: str | None = None

    def summary(self) -> str:
        return self.raw

    @property
    def as_written(self) -> str:
        return self.source or self.raw


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Union[Command, Rejected]

_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")
_NUM = r"-?\d+(?:\.\d+)?"
_QUOTED = re.compile(r"""(?:^|(?<=[\s,]))(["'])(?:\\.|(?!\1).)*\1""")
_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})


def _unquote(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
        out, i = [], 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def quote(text: str) -> str:
    """Double-quoted, with the escapes `_unquote` reads."""
    s = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


def _clean(line: str) -> str:
    s = line.translate(_SMART).strip()
    s = _PREFIX.sub("", s, count=1)
    s = s.rstrip("`").strip()
    # click(10, 20) / click 10,20 -> click 10 20
    s = re.sub(r"^([A-Za-z_]+)\((.*)\)\s*;?$", r"\1 \2", s)
    return s


def _nums(tokens: list[str], n: int) -> list[int] | None:
    if len(tokens) < n:
        return None
    out = []
    for t in tokens[:n]:
        if not re.fullmatch(_NUM, t):
            return None
        value = float(t)
        if not -(2**31) <= value <= 2**31 - 1:
            return None
        out.append(round(value))
    return out


def _quoted(s: str) -> bool:
    return len(s) >= 2 and s[0] in "\"'" and s[-1] == s[0]


def _label(tail: str) -> str | None:
    """"" when absent, None when the tail is not one short quoted string."""
    tail = tail.strip()
    if tail.startswith(":"):
        tail = tail[1:].strip()
    if not tail:
        return ""
    if not _quoted(tail):
        return None
    text = " ".join(_unquote(tail).split())
    if len(text) > MAX_LABEL_CHARS or not text.isprintable():
        return None
    return text


def split_label(rest: str) -> tuple[str, str] | None:
    """The quoted label in `rest` and `rest` without it; "" for no label; None when the quoted string is not one
    short label."""
    if not (q := _QUOTED.search(rest)):
        return "", rest
    label = _label(q.group(0))
    return None if label is None else (label, rest[:q.start()] + rest[q.end():])


def _ink_line(verb: str, rest: str, raw: str, index: int, in_bounds) -> Parsed | None:
    """A line that does not start with a number ("Circle the total") is prose."""

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    if verb == "clear":
        return Command("clear", {}, raw, index) if not rest else None
    tokens = [t for t in re.split(r"[\s,]+", rest) if t]
    if not tokens or not re.match(_NUM, tokens[0]):
        return None
    n = {"circle": 3, "arrow": 4, "highlight": 4}[verb]
    v = _nums(tokens, n)
    if v is None or len(tokens) != n:
        return bad({"circle": "circle needs X Y R", "arrow": "arrow needs X1 Y1 X2 Y2",
                    "highlight": "highlight needs X Y W H"}[verb])
    if verb == "circle":
        if not in_bounds(v[0], v[1]):
            return bad(f"circle centre {v[0]},{v[1]} outside screenshot")
        if v[2] <= 0:
            return bad("circle needs a positive R")
        return Command("circle", {"x": v[0], "y": v[1], "r": v[2]}, raw, index)
    if verb == "arrow":
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("arrow point outside screenshot")
        if (v[0], v[1]) == (v[2], v[3]):
            return bad("arrow needs two different points")
        return Command("arrow", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)
    if not in_bounds(v[0], v[1]):
        return bad(f"highlight corner {v[0]},{v[1]} outside screenshot")
    if v[2] <= 0 or v[3] <= 0:
        return bad("highlight needs positive W H")
    return Command("highlight", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)


def _url(text: str, raw: str, index: int, bad) -> Parsed:
    """`open "https://..."`: a web page for the browser in use. Only http and https: a file, a script or another
    app's scheme is never opened."""
    from urllib.parse import urlsplit

    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https"):
        return bad(f"open takes an app's name or an http(s):// address; {parts.scheme or text.split(':')[0]}: is refused")
    if len(text) > MAX_URL_CHARS or not text.isprintable() or " " in text or not parts.hostname:
        return bad(f"open needs one http(s):// address of up to {MAX_URL_CHARS} characters, with a host and no spaces")
    return Command("open", {"url": text}, raw, index)


NAMED = re.compile(r"""@\s*(["'])((?:\\.|(?!\1).)*)\1(?:\s*#(\d{1,2}))?""")


def _named_click(rest: str, raw: str, index: int, bad) -> Parsed:
    """`click @"Name"` or `click @"Name"#2`: a control of the window in front by its accessible name, placed on the
    screen right before the batch runs (server/session.py place)."""
    m = NAMED.fullmatch(rest.strip())
    name = _label(f'"{m.group(2)}"') if m else None
    if not name:
        return bad(f'click @"Name" takes one control\'s name of up to {MAX_LABEL_CHARS} chars, then #N for the Nth of that name')
    return Command("click", {"control": name, "nth": int(m.group(3)) if m.group(3) else None, "button": "left", "count": 1},
                   raw, index)


def parse_line(line: str, *, width: int | None = None, height: int | None = None, index: int = 0,
               on: str = "") -> Parsed | None:
    """Parse one line. Returns None for blank lines and prose. `on="phone"`: a line for the phone, with its verbs."""
    s = _clean(line)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    m = re.match(r"([A-Za-z_]+)\b(.*)$", s)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    verb_raw = verb
    verb = VERB_ALIASES.get(verb, verb)
    if verb not in VERBS and not (on == "phone" and verb in PHONE_VERBS):
        return None
    # A capitalised prose sentence like "Move the mouse to..." has no numbers;
    # treat verb lines that clearly aren't commands as prose, not errors.
    raw = s

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    def in_bounds(x: int, y: int) -> bool:
        if width is None or height is None:
            return x >= 0 and y >= 0
        return 0 <= x < width and 0 <= y < height

    if on == "phone" and verb in LAPTOP_ONLY:
        return bad(f'{verb} works only on the laptop: on the phone, open "App" brings an app to the front')
    if on == "phone" and verb == "open" and URL_LIKE.match(_unquote(rest).strip()):
        return bad('open "https://..." works only on the laptop: on the phone, open the browser app and type the address')
    if verb == "transfer" and rest.lower() == "clipboard":
        return Command("transfer", {"clipboard": True}, raw, index)
    if verb == "transfer":
        quoted = re.fullmatch(r"([\"'])(?:\\.|(?!\1).)*\1", rest)
        path = _unquote(rest) if quoted else ""
        if not path or len(path) > MAX_PATH_CHARS or not path.isprintable():
            return bad('transfer needs one quoted path, transfer "/home/me/Videos/reel.mp4", or transfer clipboard')
        return Command("transfer", {"path": path}, raw, index)
    if verb == "mirror":
        said = rest.lower()
        if said in MIRROR_SIDES:
            return Command("mirror", {"on": True, "at": MIRROR_SIDES[said]}, raw, index)
        if said not in ("on", "off"):
            return None if m.group(1)[0].isupper() else bad(
                "mirror takes on, off, left, center or right: mirror off closes the mirror, mirror center moves it")
        return Command("mirror", {"on": said == "on"}, raw, index)
    if verb in PHONE_VERBS:
        if rest:
            return None if m.group(1)[0].isupper() else bad(f"{verb} takes nothing after it")
        return Command(verb, {}, raw, index)

    if verb == "point":
        if not re.match(_NUM, rest) and m.group(1)[0].isupper():
            return None  # "Point the cursor at..." is prose, not a command
        pm = re.match(rf"({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        xy = _nums([pm.group(1), pm.group(2)], 2) if pm else None
        if xy is None:
            return bad('point needs X Y: point X Y "label"')
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        label = _label(pm.group(3))
        if label is None:
            return bad(f'point X Y takes an optional quoted label (up to {MAX_LABEL_CHARS} chars): point X Y "label"')
        return Command("point_at", {"x": xy[0], "y": xy[1], "label": label}, raw, index)

    if verb in INK_VERBS:
        return _ink_line(verb, rest, raw, index, in_bounds)

    if verb == "color":
        name = rest.strip().strip("\"'").lower()
        if name in COLORS:
            return Command("color", {"color": COLORS[name]}, raw, index)
        if re.fullmatch(r"#[0-9a-f]{6}", name):
            return Command("color", {"color": name}, raw, index)
        return None if m.group(1)[0].isupper() else bad(f"unknown color {rest!r}: use #rrggbb or one of "
                                                        + ", ".join(COLORS))

    if verb in {"open", "focus"}:
        quoted = re.fullmatch(r"([\"'])(?:\\.|(?!\1).)*\1", rest)
        if not quoted and m.group(1)[0].isupper():
            return None  # "Open the file manager" is prose, not a command
        name = " ".join(_unquote(rest).split()) if quoted else ""
        if verb == "open" and URL_LIKE.match(name):
            return _url(name, raw, index, bad)
        if not name or len(name) > MAX_APP_CHARS or not name.isprintable():
            return bad(f'{verb} needs one quoted name of up to {MAX_APP_CHARS} characters: {verb} "kwrite"')
        return Command(verb, {"app": name}, raw, index)

    if verb in STRING_VERBS:
        if not _quoted(rest) and m.group(1)[0].isupper():
            return None  # "Type the query into..." is prose, not a command
        if rest.startswith(":"):
            rest = rest[1:].strip()
        if verb == "text" and not _quoted(rest):
            return bad('text needs quoted text: text "..."')
        text = _unquote(rest)
        if verb == "text" and not (text.strip() and len(text) <= MAX_TEXT_CHARS and text.isprintable()):
            return bad(f"text needs 1-{MAX_TEXT_CHARS} printable chars")
        if verb in {"type"} and not text:
            return bad("type needs text")
        if verb == "type" and len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        return Command(verb, {"text": text}, raw, index)

    if verb == "click" and rest.startswith("@"):
        return _named_click(rest, raw, index, bad)

    target = ""
    if verb in {"click", "double", "drag"}:
        if (got := split_label(rest)) is None:
            return bad(f'a click label is one short quoted string: {verb} X Y "what you are clicking"')
        target, rest = got
    labelled = {"target": target} if target else {}

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]
    if on == "phone" and verb in {"click", "double", "drag"} and not target and tokens and re.match(_NUM, tokens[0]):
        where = "X1 Y1 X2 Y2" if verb == "drag" else "X Y"
        return bad(f'on the phone every tap and drag says what it touches, so it can be judged: {verb} {where} "Share"')

    if verb in {"move", "double"}:
        xy = _nums(tokens, 2)
        if xy is None:
            return bad(f"{verb} needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        return Command(verb, {"x": xy[0], "y": xy[1], **labelled}, raw, index)

    if verb == "click":
        xy = _nums(tokens, 2)
        if xy is None:
            return bad("click needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        button = "right" if verb_raw in {"rightclick", "right_click"} else "left"
        count = 1
        for t in tokens[2:]:
            tl = t.lower()
            if tl in {"left", "right", "middle"}:
                button = tl
            elif re.fullmatch(r"x[1-3]", tl):
                count = int(tl[1:])
            else:
                return bad(f"unknown click option {t!r}")
        if not 1 <= count <= 3:
            return bad("click count must be 1-3")
        return Command("click", {"x": xy[0], "y": xy[1], "button": button, "count": count, **labelled}, raw, index)

    if verb == "drag":
        v = _nums(tokens, 4)
        if v is None:
            return bad("drag needs X1 Y1 X2 Y2")
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("drag point outside screenshot")
        return Command("drag", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3], **labelled}, raw, index)

    if verb == "scroll":
        v = _nums(tokens, 4)
        if v is None:
            return bad("scroll needs X Y DX DY")
        if not in_bounds(v[0], v[1]):
            return bad("scroll point outside screenshot")
        return Command("scroll", {"x": v[0], "y": v[1], "dx": v[2], "dy": v[3]}, raw, index)

    if verb == "inspect":
        v = _nums(tokens, 4)
        if v is None:
            return bad("inspect needs X Y W H")
        if v[2] <= 0 or v[3] <= 0:
            return bad("inspect needs positive W H")
        return Command("inspect", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "press":
        if not tokens:
            return bad("press needs KEY[+KEY]")
        combo = parse_combo(rest.replace(" ", "")) if "+" in rest else parse_combo(tokens[0])
        if combo is None:
            return bad(f"unknown key in {rest!r}")
        return Command("press", {"keys": combo}, raw, index)

    if verb in {"hold", "release"}:
        if not tokens:
            return bad(f"{verb} needs KEY")
        if tokens[0].lower() == "mouse":
            # hold mouse [left|right|middle] / release mouse: press or release a
            # button at the current pointer (pair with move for drags).
            button = tokens[1].lower() if len(tokens) > 1 else "left"
            if button not in {"left", "right", "middle"}:
                return bad(f"unknown mouse button {tokens[1]!r}")
            return Command(verb, {"key": "mouse", "button": button, "modifier": False}, raw, index)
        key = normalize_key(tokens[0])
        if key is None:
            if verb == "release" and tokens[0].lower() == "all":
                return Command("release", {"key": "all"}, raw, index)
            return bad(f"unknown key {tokens[0]!r}")
        return Command(verb, {"key": key, "modifier": key in MODIFIERS}, raw, index)

    if verb == "wait":
        v = _nums(tokens, 1)
        if v is None:
            return bad("wait needs MS")
        if not 0 <= v[0] <= MAX_WAIT_MS:
            return bad(f"wait must be 0-{MAX_WAIT_MS} ms")
        return Command("wait", {"ms": v[0]}, raw, index)

    if verb == "task":
        sub, _, tail = rest.partition(" ")
        sub = sub.lower()
        if sub == "add":
            text = _unquote(tail)
            if not text:
                return bad("task add needs text")
            return Command("task", {"op": "add", "text": text}, raw, index)
        if sub in {"activate", "done"}:
            tid = tail.strip().strip('"')
            if not re.fullmatch(r"[0-9]{1,18}", tid):
                return bad(f"task {sub} needs a numeric ID")
            return Command("task", {"op": sub, "id": int(tid)}, raw, index)
        return bad("task needs add|activate|done")

    return None


# --------------------------------------------------------------- coordinates
# How a model writes X and Y. "pixels": screenshot pixels (the grammar's
# native space). "norm1000": a 0-1000 grid over the screenshot, x then y,
# which Gemini models use whatever the prompt says. Lines in "norm1000" are
# validated on the grid, then converted to the frame's pixels (the whole
# display or the app crop, whichever the frame is) and rewritten, so the
# safety gate, the logs and the client only ever see pixels.
PIXELS, NORM1000 = "pixels", "norm1000"
COORDINATE_SPACES = (PIXELS, NORM1000)
GRID = 1000


def grid_to_px(value: int, size: int) -> int:
    """0-1000 grid -> [0, size - 1] pixels (same rule as Gemini computer use)."""
    v = max(0, min(GRID - 1, value))
    return max(0, min(size - 1, int(v / GRID * size)))


def grid_len_to_px(value: int, size: int) -> int:
    """A width or height on the grid -> pixels, at least 1."""
    return max(1, round(max(0, min(GRID, value)) / GRID * size))


def format_command(cmd: Command) -> str:
    """Canonical line for a pointer command (used after a coordinate change)."""
    a = cmd.args
    named = f" {quote(a['target'])}" if a.get("target") else ""
    if cmd.verb in {"move", "double"}:
        return f"{cmd.verb} {a['x']} {a['y']}{named}"
    if cmd.verb == "click":
        tail = f" {a['button']}" + (f" x{a['count']}" if a["count"] > 1 else "")
        return f"click {a['x']} {a['y']}{tail}{named}"
    if cmd.verb == "drag":
        return f"drag {a['x1']} {a['y1']} {a['x2']} {a['y2']}{named}"
    if cmd.verb == "scroll":
        return f"scroll {a['x']} {a['y']} {a['dx']} {a['dy']}"
    if cmd.verb in {"inspect", "highlight"}:
        return f"{cmd.verb} {a['x']} {a['y']} {a['w']} {a['h']}"
    if cmd.verb == "point_at":
        return f"point {a['x']} {a['y']}" + (f" {quote(a['label'])}" if a.get("label") else "")
    if cmd.verb == "circle":
        return f"circle {a['x']} {a['y']} {a['r']}"
    if cmd.verb == "arrow":
        return f"arrow {a['x1']} {a['y1']} {a['x2']} {a['y2']}"
    return cmd.raw


def grid_to_frame(cmd: Command, width: int, height: int) -> Command:
    """Convert a command written on the 0-1000 grid to frame pixels.

    Points, inspect and highlight sizes are scaled; a circle's radius uses
    the mean of width and height, since the grid stretches the two axes
    differently. Scroll amounts (DX DY) stay as they are, since
    the grammar defines them as an amount to scroll, not a place.
    """
    if cmd.verb not in COORD_VERBS or "control" in cmd.args:
        return cmd
    a = dict(cmd.args)
    for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
        if kx in a:
            a[kx], a[ky] = grid_to_px(a[kx], width), grid_to_px(a[ky], height)
    if cmd.verb in {"inspect", "highlight"}:
        a["w"], a["h"] = grid_len_to_px(a["w"], width), grid_len_to_px(a["h"], height)
    if cmd.verb == "circle":
        a["r"] = grid_len_to_px(a["r"], round((width + height) / 2))
    out = Command(cmd.verb, a, cmd.raw, cmd.index, source=cmd.raw)
    out.raw = format_command(out)
    return out


@dataclass
class LineParser:
    """Feed streamed text; get complete, validated commands back immediately.

    `width`/`height` are the frame's pixel size. With `space="norm1000"` the
    model's numbers are read on a 0-1000 grid and converted to that size.
    """

    width: int | None = None
    height: int | None = None
    buffer: str = ""
    count: int = 0
    in_fence: bool = False
    prose: list[str] = field(default_factory=list)
    space: str = PIXELS

    def __post_init__(self) -> None:
        if self.space not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {self.space!r}; use one of {COORDINATE_SPACES}")
        if self.space == NORM1000 and not (self.width and self.height and self.width > 0 and self.height > 0):
            # Without the frame size, grid points cannot be converted and
            # would reach the client as if they were pixels.
            raise ValueError(f"{NORM1000} needs the frame width and height, got {self.width}x{self.height}")

    def feed(self, chunk: str) -> list[Parsed]:
        self.buffer += chunk
        out: list[Parsed] = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            out.extend(self._line(line))
        return out

    def flush(self) -> list[Parsed]:
        line, self.buffer = self.buffer, ""
        return self._line(line) if line.strip() else []

    def _line(self, line: str) -> list[Parsed]:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_fence = not self.in_fence
            rest = stripped.lstrip("`").strip()
            # ```text  -> language tag, ignore; ```click 1 2``` -> command
            if not rest or re.fullmatch(r"[A-Za-z0-9_-]+", rest) and rest.lower() not in VERBS:
                return []
            line = rest
        if self.space == NORM1000:
            # Validate on the grid (0..1000 inclusive), then convert.
            p = parse_line(line, width=GRID + 1, height=GRID + 1, index=self.count)
            if isinstance(p, Command):
                p = grid_to_frame(p, self.width, self.height)
        else:
            p = parse_line(line, width=self.width, height=self.height, index=self.count)
        if p is None:
            if stripped:
                self.prose.append(stripped)
            return []
        if isinstance(p, Command) and "control" in p.args:
            p = Rejected(p.raw, 'click @"Name" works in do_it_act only: click X Y "what it is"', p.index)
        self.count += 1
        return [p]


def parse_all(text: str, *, width: int | None = None, height: int | None = None, space: str = PIXELS) -> list[Parsed]:
    p = LineParser(width=width, height=height, space=space)
    return p.feed(text) + p.flush()


def coordinate_space(provider, override: str | None = None) -> str:
    """The space a planner writes coordinates in: `override` (config) when it
    names a space, else the provider's own `coordinate_space`, else pixels."""
    if override and override != "auto":
        if override not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {override!r}; use auto or one of {COORDINATE_SPACES}")
        return override
    space = getattr(provider, "coordinate_space", PIXELS)
    return space if space in COORDINATE_SPACES else PIXELS


def model_space(model: str) -> str:
    """Convention by model id, for adapters that serve many vendors' models."""
    return NORM1000 if "gemini" in model.lower() else PIXELS
