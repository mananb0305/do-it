"""Exact spoken commands ("scroll down", "press enter", "go to workspace 3") that run at once, with no model turn.

`match` is pure: the words alone, or None for anything that is not one of these commands word for word. Extra words, a
question, a "don't", a "no, ...", a "that" or an app this desk does not have all go to the model as before: a wrong act
done fast is worse than a right one done slowly. `plan` turns a match into act lines from what the desk says (its
Hyprland binds, the window in front, the pointer, the apps installed); the lines then take the model's own path: the
act grammar, the safeguard, the input port. `look` reads the desk for `plan`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from ...act.keys import MODIFIERS, parse_combo
from ...act.mapping import Mapping
from ...commands import quote
from .state import APP_NAME

AGAIN_S = 15.0  # "a bit more" repeats a scroll made this long ago at most
NOTCH = 40  # screenshot pixels per wheel notch in the act grammar (act.events.SCROLL_PX_PER_LINE)
NOTCHES = {"little": 3, "": 6, "lot": 15}  # wheel notches for "a little", plain, and "a lot"
NUMBERS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
SHOWN = {"control": "ctrl", "cmd": "super", "option": "alt", "return": "enter"}  # grammar name -> what people say
# Shortcuts by their name. They are not run in a terminal, where ctrl+c ends a program and ctrl+w deletes a word.
SHORTCUTS = {
    "undo": ("ctrl+z", "Undone"),
    "copy": ("ctrl+c", "Copied"),
    "copy the selection": ("ctrl+c", "Copied"),
    "copy selection": ("ctrl+c", "Copied"),
    "paste": ("ctrl+v", "Pasted"),
    "select all": ("ctrl+a", "Selected all"),
    "select everything": ("ctrl+a", "Selected all"),
    "next tab": ("ctrl+tab", "Next tab"),
    "previous tab": ("ctrl+shift+tab", "Previous tab"),
    "prev tab": ("ctrl+shift+tab", "Previous tab"),
    "new tab": ("ctrl+t", "Opened a new tab"),
    "open a new tab": ("ctrl+t", "Opened a new tab"),
    "open new tab": ("ctrl+t", "Opened a new tab"),
    "close tab": ("ctrl+w", "Closed the tab"),
    "close this tab": ("ctrl+w", "Closed the tab"),
    "close the tab": ("ctrl+w", "Closed the tab"),
}
for _name in ("next tab", "previous tab"):
    for _verb in ("go to", "switch to"):
        SHORTCUTS[f"{_verb} {_name}"] = SHORTCUTS[f"{_verb} the {_name}"] = SHORTCUTS[_name]
SMALL = ("a little", "a little bit", "a bit", "a tiny bit", "slightly", "a little more", "a little bit more", "a bit more")
LARGE = ("a lot", "a lot more")
DOWN, UP = ("down", "neeche", "niche", "neche", "nichay"), ("up", "upar", "oopar", "uper")
SCROLL = re.compile(rf"scroll ({'|'.join(DOWN + UP)})(?: (more|{'|'.join(SMALL + LARGE)}))?(?: (?:karo|kar do|kardo))?")
HINGLISH_SCROLL = re.compile(rf"({'|'.join(DOWN[1:] + UP[1:])}) scroll(?: (?:karo|kar do|kardo))?")
AGAIN = {"more": "", "scroll more": "", "some more": "", "scroll some more": "", "keep scrolling": "",
         **{p: "little" for p in SMALL if p.endswith("more")}, "bit more": "little", "little more": "little",
         **{"scroll " + p: "little" for p in SMALL if p.endswith("more")},
         "a lot more": "lot", "scroll a lot more": "lot"}
WORKSPACE = re.compile(r"(?:(?:go|switch) to )?workspace (?:number )?(\w+)")
CLOSE_WINDOW = re.compile(r"close (?:this |the )?window")
FULLSCREEN = re.compile(r"(?:go |toggle )?full ?screen")
APP = re.compile(r"(open|switch to) ([a-z0-9][a-z0-9.+ ]{0,40})")
# Words that make "open X" more than an app's name: an article, a pronoun, a place, a joint.
NOT_A_NAME = frozenset("""
    a an the my your our his her their this that these those it its them me us here there
    to from in into on onto at by for with of and or but then about new next last previous file folder
    window workspace tab tabs email mail message link page""".split())
KEY_PHRASES = (("up arrow", "up"), ("down arrow", "down"), ("left arrow", "left"), ("right arrow", "right"),
               ("arrow up", "up"), ("arrow down", "down"), ("arrow left", "left"), ("arrow right", "right"),
               ("page up", "pageup"), ("page down", "pagedown"), ("space bar", "space"), ("back space", "backspace"))
PRESS = re.compile(r"(?:press|hit) (?:the )?(.+?)(?: key)?")


@dataclass(frozen=True)
class Command:
    """What the words ask for. kind: scroll (value up/down, size little/""/lot), again (a scroll repeated; size),
    press (value: a chord the grammar takes; done: what to say after, for a shortcut asked for by name),
    workspace (value: its number), close_window, fullscreen, open and focus (value: the app as said)."""
    kind: str
    value: str = ""
    size: str = ""
    done: str = ""


@dataclass(frozen=True)
class Desk:
    """What `plan` reads: Hyprland's j/binds, j/activewindow and j/clients, the real pointer (screen logical pixels)
    and the installed apps (launch.Entry). Only what the command needs is read."""
    binds: tuple = ()
    active: dict | None = None
    cursor: tuple[float, float] | None = None
    clients: tuple = ()
    entries: tuple = ()


@dataclass(frozen=True)
class Plan:
    lines: tuple[str, ...]
    done: str  # the line the user reads once it ran: "Scrolled down"


def spoken(text: str) -> str | None:
    """The words, lower case with no closing stop or commas and no "please"; None for a question."""
    s = text.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})).strip().lower()
    if "?" in s:
        return None
    s = re.sub(r"[.!,;:]+", " ", s)
    s = re.sub(r"(?<=[a-z])-(?=[a-z0-9])", " ", s)  # full-screen, control-t
    s = " ".join(s.split())
    s = re.sub(r"^please ", "", s)
    s = re.sub(r" please$", "", s)
    return s


def chord(text: str) -> str | None:
    """A key or chord as said ("ctrl t", "control+shift+t", "escape", "up arrow") in the grammar's terms, or None."""
    s = f" {text} "
    for said, key in KEY_PHRASES:
        s = s.replace(f" {said} ", f" {key} ")
    tokens = [t for t in re.split(r"[\s+]+", s) if t]
    if not 1 <= len(tokens) <= 4 or len(set(tokens)) != len(tokens):
        return None
    keys = parse_combo("+".join(tokens))
    if keys is None or len(keys) != len(tokens):
        return None
    if len(keys) > 1 and (any(k not in MODIFIERS for k in keys[:-1]) or keys[-1] in MODIFIERS):
        return None  # ctrl+shift+t: modifiers first, then one key
    return "+".join(SHOWN.get(k, k) for k in keys)


def match(utterance: str) -> Command | None:
    """The exact command these words are, or None: the model gets them."""
    s = spoken(utterance)
    if not s:
        return None
    if m := SCROLL.fullmatch(s) or HINGLISH_SCROLL.fullmatch(s):
        way = "down" if m.group(1) in DOWN else "up"
        amount = m.group(2) if m.re is SCROLL else None
        size = "little" if amount in SMALL else "lot" if amount in LARGE else ""
        return Command("scroll", way, size)
    if s in AGAIN:
        return Command("again", size=AGAIN[s])
    if s in SHORTCUTS:
        keys, done = SHORTCUTS[s]
        return Command("press", keys, done=done)
    if m := WORKSPACE.fullmatch(s):
        n = NUMBERS.get(m.group(1)) or (int(m.group(1)) if m.group(1).isdigit() else 0)
        return Command("workspace", str(n)) if 1 <= n <= 10 else None
    if CLOSE_WINDOW.fullmatch(s):
        return Command("close_window")
    if FULLSCREEN.fullmatch(s):
        return Command("fullscreen")
    if m := PRESS.fullmatch(s):
        keys = chord(m.group(1))
        return Command("press", keys) if keys else None
    if (keys := chord(s)) and "+" in keys:  # "ctrl t" alone; a lone key ("enter") is too easily something else
        return Command("press", keys)
    if m := APP.fullmatch(s):
        name = m.group(2).strip()
        words = name.split()
        if not 1 <= len(words) <= 3 or NOT_A_NAME & set(words):
            return None
        return Command("open" if m.group(1) == "open" else "focus", name)
    return None


def again(cmd: Command, last: tuple[Command, float] | None, now: float) -> Command | None:
    """ "A bit more": the last scroll once more, if it was made a moment ago; its size unless the words give one."""
    if cmd.kind != "again":
        return cmd
    if last is None or now - last[1] > AGAIN_S:
        return None
    return replace(last[0], size=cmd.size or last[0].size)


# ---------------------------------------------------------------- the desk


def bind(binds, desc: re.Pattern) -> str | None:
    """The keys of the one keyboard bind whose description is `desc`, as a chord the grammar takes."""
    from ..hyprland import MOD_NAMES

    found = []
    for b in binds:
        key = b.get("key") or ""
        if (not key or b.get("mouse") or key.startswith("mouse") or b.get("submap") or b.get("non_consuming")
                or not desc.fullmatch(b.get("description", "").strip().lower())):
            continue
        keys = chord("+".join([n for bit, n in MOD_NAMES if b.get("modmask", 0) & bit] + [key.lower()]))
        if keys and keys not in found:
            found.append(keys)
    return found[0] if len(found) == 1 else None


def in_terminal(active: dict | None) -> bool:
    from ..launch import TERMINALS

    names = {n.lower() for n in ((active or {}).get("class"), (active or {}).get("initialClass")) if n}
    names |= {n.rsplit(".", 1)[-1] for n in names}  # org.kde.konsole -> konsole
    return bool(names & TERMINALS) or any("term" in n for n in names)


def scroll_point(desk: Desk, mapping: Mapping) -> tuple[int, int] | None:
    """Where to scroll, in screenshot pixels: at the pointer when it is over the window in front, else that window's
    middle. None with no window in front or one off this screen."""
    a = desk.active or {}
    if not a.get("address") or not a.get("size"):
        return None
    (x, y), (w, h) = a["at"], a["size"]
    if desk.cursor and x <= desk.cursor[0] < x + w and y <= desk.cursor[1] < y + h:
        return mapping.to_shot(*desk.cursor)
    return mapping.to_shot(x + w / 2, y + h / 2)


def plan(cmd: Command, desk: Desk, mapping: Mapping | None) -> Plan | None:
    """The act lines for `cmd` on this desk, or None when the desk cannot settle it: the model gets the words."""
    from ..launch import Apps, find

    match cmd.kind:
        case "scroll":
            at = scroll_point(desk, mapping) if mapping else None
            if at is None:
                return None
            dy = NOTCHES[cmd.size] * NOTCH * (1 if cmd.value == "down" else -1)
            how = {"little": " a little", "lot": " a lot"}.get(cmd.size, "")
            return Plan((f"scroll {at[0]} {at[1]} 0 {dy}",), f"Scrolled {cmd.value}{how}")
        case "press":
            if cmd.done and in_terminal(desk.active):
                return None
            return Plan((f"press {cmd.value}",), cmd.done or f"Pressed {cmd.value}")
        case "workspace":
            keys = bind(desk.binds, re.compile(rf"workspace {cmd.value}"))
            return Plan((f"press {keys}",), f"On workspace {cmd.value}") if keys else None
        case "close_window":
            keys = bind(desk.binds, re.compile(r"close (?:the )?(?:active |focused )?window"))
            return Plan((f"press {keys}",), "Closed the window") if keys else None
        case "fullscreen":
            keys = bind(desk.binds, re.compile(r"(?:toggle )?full ?screen"))
            return Plan((f"press {keys}",), "Toggled fullscreen") if keys else None
        case "open" | "focus":
            hits, how = find(list(desk.entries), cmd.value)
            if len(hits) != 1 or how not in ("id", "name"):
                return None  # not an app of this desk by its own name: the model decides what was meant
            app = hits[0]
            if cmd.kind == "open":
                return Plan((f"open {quote(app.id)}",), f"Opened {app.name}")
            windows = [c for c in desk.clients if c.get("mapped", True) and not c.get("class", "").startswith("do-it-")]
            if not Apps.windows_named(windows, list(desk.entries), cmd.value):
                return None  # not open: the model may open it
            return Plan((f"focus {quote(cmd.value)}",), f"Switched to {app.name}")
    return None


def look(host, cmd: Command) -> Plan | None:
    """`plan` with this desk read now over Hyprland's IPC (well under a millisecond a request; the app list takes
    longer and is read only for open and focus). None off Hyprland."""
    from .. import hyprland
    from ..launch import read_entries

    path = hyprland.socket_path()
    if path is None:
        return None
    ask = lambda c: hyprland.ask(c, path)  # noqa: E731
    keys = cmd.kind in ("workspace", "close_window", "fullscreen")
    apps = cmd.kind in ("open", "focus")
    desk = Desk(binds=tuple(ask("j/binds")) if keys else (), active=ask("j/activewindow") or None,
                cursor=hyprland.cursor_at(path) if cmd.kind == "scroll" else None,
                clients=tuple(ask("j/clients")) if cmd.kind == "focus" else (),
                entries=tuple(read_entries()) if apps else ())
    frame = host.session.ring.newest() if cmd.kind == "scroll" else None
    return plan(cmd, desk, Mapping.for_frame(frame) if frame else None)


# ---------------------------------------------------------------- after it ran


def failure(lines, results) -> str:
    """Why the batch did not all run ("" when it did): the result of the first line that is not ok."""
    for i, line in enumerate(lines):
        said = results[i] if i < len(results) else ""
        if not said.startswith(f"{line} (ok"):
            why = said[len(line):].strip().removeprefix("(").removesuffix(")") if said.startswith(line) else said
            return why or "it did not run"
    return ""


def recap(task: str, lines, results, error: str) -> str:
    """What the model is told with its next request about words that never reached it."""
    ran = "; ".join(results) or "; ".join(lines)
    return (f'Earlier the user said "{task}", and {APP_NAME} ran it at once without asking you: {ran}.'
            + (f" It did not work: {error}." if error else ""))
