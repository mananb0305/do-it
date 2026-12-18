"""Exact spoken commands ("scroll down", "press enter", "go to workspace 3", "click Save", "go to example.com") that run
at once, with no model turn.

"click Downloads", "could you click Save?" and chains ("click Title then type 'x' then click Star") run when each name is
exactly one control of the window in front (linux/atspi.py): the act lines name them (`click @"Save"`), and the act
path finds them again right before the click. A name that is no control there, or several, sends the words to the model.

`match` is pure: the words alone, or None for anything that is not one of these commands word for word. Extra words, a
question, a "don't", a "no, ...", a "that" or an app this desk does not have all go to the model as before: a wrong act
done fast is worse than a right one done slowly. `plan` turns a match into act lines from what the desk says (its
Hyprland binds, the window in front, the pointer, the apps installed); the lines then take the model's own path: the
act grammar, the safeguard, the input port. `look` reads the desk for `plan`.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace

from ...act.keys import MODIFIERS, parse_combo
from ...act.mapping import Mapping
from ...commands import quote
from .state import APP_NAME

AGAIN_S = 15.0  # "a bit more" repeats a scroll made this long ago at most
NOTCH = 40  # screenshot pixels per wheel notch in the act grammar (act.events.SCROLL_PX_PER_LINE)
NOTCHES = {"little": 3, "": 6, "lot": 15}  # wheel notches for "a little", plain, and "a lot"
NUMBERS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
NUMBER_WORDS = {w: str(i) for w, i in NUMBERS.items()}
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
ON_PHONE = re.compile(r"(.+?) (?:on|in) (?:my|the) phone")
PHONE_KEYS = {"go back": "back", "back": "back", "go home": "home", "home": "home", "go to the home screen": "home",
              "home screen": "home", "recent apps": "recents", "show recent apps": "recents",
              "open recent apps": "recents", "recents": "recents"}
PHONE_DONE = {"back": "Went back on the phone", "home": "On the phone's home screen",
              "recents": "Showing the phone's recent apps"}
# Clicks by a control's name, and chains of them with typing and keys.
POLITE = re.compile(r"(?:(?:could|can|would|will) you (?:please )?|please )", re.I)
NOT = re.compile(r"\b(?:don'?t|do not|never|not|no|nope|wait|actually|instead)\b", re.I)
THEN = re.compile(r"\s*,?\s+(?:and )?then\s+", re.I)
CLICK_STEP = re.compile(r"(?:click|tap)(?: on)? (.+)", re.I)
TYPE_STEP = re.compile(r"type (.+)", re.I)
PRESS_STEP = re.compile(r"(?:press|hit) (?:the )?(.+?)(?: key)?", re.I)
ROLE_WORDS = re.compile(r"\s+(?:button|link|tab|check ?box|switch|toggle|menu|menu item|item|option|icon|field)$", re.I)
PRONOUNS = frozenset("that this it them those these one here there".split())
MAX_STEPS = 6
SHOW_NUMBERS = re.compile(r"(?:show|number) (?:me )?(?:the )?(?:numbers|controls|buttons)(?: on (?:the )?screen)?", re.I)
# "go to example.com": a page, said by its address. "open" also opens files, so it takes only a link-like address.
URL_VERB = re.compile(r"(?:go to|visit|navigate to|take me to|open|open up)\s+(\S+)", re.I)
ADDRESS = re.compile(r"(?:(https?)://)?((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(:\d{1,5})?([/?#]\S*)?", re.I)
WEB_TLDS = frozenset("com org net io dev app ai edu gov info co uk in de fr us ca au jp me tv xyz gg so ly".split())


@dataclass(frozen=True)
class Command:
    """What the words ask for. kind: scroll (value up/down, size little/""/lot), again (a scroll repeated; size),
    press (value: a chord the grammar takes; done: what to say after, for a shortcut asked for by name),
    workspace (value: its number), close_window, fullscreen, open and focus (value: the app as said),
    url (value: the address, with its scheme), labels (steps)."""
    kind: str
    value: str = ""
    size: str = ""
    done: str = ""
    steps: tuple = ()  # kind "labels": ("click", (names to try, most literal first)), ("type", text), ("press", chord)
    on: str = ""  # "phone": the words ended "on my phone"


@dataclass(frozen=True)
class Desk:
    """What `plan` reads: Hyprland's j/binds, j/activewindow and j/clients, the real pointer (screen logical pixels)
    and the installed apps (launch.Entry). Only what the command needs is read."""
    binds: tuple = ()
    active: dict | None = None
    cursor: tuple[float, float] | None = None
    clients: tuple = ()
    entries: tuple = ()
    controls: object = None  # linux.atspi.Scan of the window in front, for labels
    numbered: tuple = ()  # (name, nth) of each control "show numbers" put a badge on, while the badges show


@dataclass(frozen=True)
class Plan:
    lines: tuple[str, ...]
    done: str  # the line the user reads once it ran: "Scrolled down"
    op: str = "act"  # the session operation the lines go to: "numbers" draws the badges of "show numbers"
    on: str = ""  # "phone": the lines go to do_it_act(on="phone")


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


def address(text: str) -> str | None:
    """The web address said, with https:// added when none was: "example.com/x" -> "https://example.com/x"."""
    m = ADDRESS.fullmatch(text)
    if not m:
        return None
    scheme, host, port, rest = m.group(1), m.group(2).lower(), m.group(3) or "", m.group(4) or ""
    return f"{(scheme or 'https').lower()}://{host}{port}{rest}"


def url(utterance: str) -> Command | None:
    """ "go to example.com", "open https://example.com/x": the page, only from the words as said."""
    s = utterance.translate(str.maketrans({"’": "'", "‘": "'"})).strip().rstrip(".!")
    s = re.sub(r"^please\s+|\s+please$", "", s, flags=re.I)
    if not (m := URL_VERB.fullmatch(s)) or not (link := address(m.group(1).rstrip(","))):
        return None
    said = m.group(0).split()[0].lower()
    host = ADDRESS.fullmatch(m.group(1).rstrip(",")).group(2).lower()
    if said == "open" and "://" not in m.group(1) and not host.startswith("www.") and host.rsplit(".", 1)[-1] not in WEB_TLDS:
        return None  # "open notes.md" is a file
    return Command("url", link)


def names_to_try(said: str) -> tuple[str, ...]:
    """A control's name as said, then without "the" and a role word: "the Star button", "Star button", "Star"."""
    out = [said]
    bare = re.sub(r"^the\s+", "", said, flags=re.I)
    out.append(bare)
    out.append(ROLE_WORDS.sub("", bare))
    return tuple(dict.fromkeys(n for n in out if n))


def labels(utterance: str) -> Command | None:
    """ "click Save", "could you click the Star button?", "click Title then type 'x' then click Star": steps that each
    name one thing, all or nothing. None for anything else, a question, a negation or a correction."""
    s = utterance.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})).strip()
    polite = POLITE.match(s)
    s = s[polite.end():] if polite else s
    if s.endswith("?") and not polite:
        return None
    s = re.sub(r"[.!?]+$", "", s).strip()
    s = re.sub(r"^please\s+|\s+please$", "", s, flags=re.I)
    if NOT.search(s) or "?" in s or re.search(r"(?:^|\s)(?:then|and)$", s, re.I):
        return None  # a question, a correction, or words that were not finished
    steps = []
    for part in THEN.split(s):
        part = part.strip().rstrip(",")
        if m := CLICK_STEP.fullmatch(part):
            name = m.group(1).strip()
            if len(name) >= 2 and name[0] == name[-1] and name[0] in "\"'":
                name = name[1:-1].strip()
            if not name or set(name.lower().split()) & PRONOUNS:
                return None
            steps.append(("click", names_to_try(name)))
        elif m := TYPE_STEP.fullmatch(part):
            text = m.group(1).strip()
            if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
                text = text[1:-1]
            else:
                text = text.rstrip(".,")  # the stop a transcript puts between steps
            if not text:
                return None
            steps.append(("type", text))
        elif (m := PRESS_STEP.fullmatch(part)) and (keys := chord(m.group(1).lower())):
            steps.append(("press", keys))
        else:
            return None
    if not any(kind == "click" for kind, _ in steps) or len(steps) > MAX_STEPS:
        return None
    return Command("labels", steps=tuple(steps))


def match(utterance: str) -> Command | None:
    """The exact command these words are, or None: the model gets them."""
    if found := url(utterance):
        return found
    if SHOW_NUMBERS.fullmatch(utterance.strip().rstrip(".!")):
        return Command("numbers")
    s = spoken(utterance)
    if not s:
        return labels(utterance)
    if m := ON_PHONE.fullmatch(s):
        said = m.group(1)
        if said in PHONE_KEYS:
            return Command("key", PHONE_KEYS[said], on="phone")
        cmd = match(said)
        return replace(cmd, on="phone") if cmd and cmd.kind in ("scroll", "open") else None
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
    return labels(utterance)


def again(cmd: Command, last: tuple[Command, float] | None, now: float) -> Command | None:
    """ "A bit more": the last scroll once more, if it was made a moment ago; its size unless the words give one."""
    if cmd.kind != "again":
        return cmd
    if last is None or now - last[1] > AGAIN_S:
        return None
    return replace(last[0], size=cmd.size or last[0].size)


def phone_plan(cmd: Command, size: tuple[int, int] | None, apps) -> Plan | None:
    """`plan` on the phone: its keys, a swipe in the middle of the phone picture, or open by the app's name there. None
    when the phone cannot settle it (no picture, not one app by that name): the model gets the words."""
    match cmd.kind:
        case "key":
            return Plan((cmd.value,), PHONE_DONE[cmd.value], on="phone")
        case "scroll" if size:
            dy = NOTCHES[cmd.size] * NOTCH * (1 if cmd.value == "down" else -1)
            return Plan((f"scroll {size[0] // 2} {size[1] // 2} 0 {dy}",), f"Scrolled {cmd.value} on the phone",
                        on="phone")
        case "open":
            from ...phone.apps import resolve

            hits = resolve(cmd.value, apps)
            if len(hits) != 1:
                return None
            return Plan((f"open {quote(hits[0].package)}",), f"Opened {hits[0].named()} on the phone", on="phone")
    return None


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
            keys = bind(desk.binds, re.compile(rf"(?:switch to desktop |workspace ){cmd.value}"))
            return Plan((f"press {keys}",), f"On workspace {cmd.value}") if keys else None
        case "close_window":
            keys = bind(desk.binds, re.compile(r"(?:close (?:the )?(?:active |focused )?window|window close)"))
            return Plan((f"press {keys}",), "Closed the window") if keys else None
        case "fullscreen":
            keys = bind(desk.binds, re.compile(r"(?:(?:toggle )?full ?screen|window full ?screen)"))
            return Plan((f"press {keys}",), "Toggled fullscreen") if keys else None
        case "url":
            from ..launch import browser_window

            if browser_window(list(desk.clients)) is None:
                return None  # no browser open: the model decides which to start
            return Plan((f"open {quote(cmd.value)}",), f"Opened {cmd.value.split('://', 1)[1].split('/', 1)[0]}")
        case "labels":
            return clicks(cmd, desk.controls, desk.numbered)
        case "numbers":
            return Plan(("show numbers",), "Numbered the controls", op="numbers")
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


def clicks(cmd: Command, scan, numbered: tuple = ()) -> Plan | None:
    """Act lines for a labels command when every name it clicks is exactly one control of the window in front (the
    first way of saying it that names any control decides), or, while badges show, a number on one; None otherwise."""
    from ..atspi import named

    if (scan is None or not scan.complete) and not numbered:
        return None
    out, said = [], []
    for kind, value in cmd.steps:
        if kind == "click" and numbered and (n := NUMBER_WORDS.get(value[-1].lower(), value[-1])).isdigit():
            if not 1 <= int(n) <= len(numbered):
                return None
            name, nth = numbered[int(n) - 1]
            out.append(f"click @{quote(name)}" + (f"#{nth}" if nth else ""))
            said.append(f"clicked {n} ({name})")
            continue
        if kind == "click":
            hits = next((h for n in value if (h := named(scan.items, n))), [])
            if len(hits) != 1:
                return None
            out.append(f"click @{quote(hits[0].name)}")
            said.append(f"clicked {hits[0].name}")
        elif kind == "type":
            out.append(f"type {quote(value)}")
            said.append("typed")
        else:
            out.append(f"press {value}")
            said.append(f"pressed {value}")
    done = ", ".join(said)
    return Plan(tuple(out), done[:1].upper() + done[1:])


def look(host, cmd: Command) -> Plan | None:
    """`plan` with this desk read now over Hyprland's IPC or KDE KWin (the app list takes longer and is read only
    for open and focus). None on unsupported desktops."""
    if cmd.on == "phone":
        phone = host.session.phone
        frame = phone.look().frame if cmd.kind == "scroll" else None
        return phone_plan(cmd, (frame.width, frame.height) if frame else None, phone.apps)
    from .. import desktop, hyprland, kwin
    from ..launch import read_entries

    keys = cmd.kind in ("workspace", "close_window", "fullscreen")
    apps = cmd.kind in ("open", "focus")
    desk_kind = desktop()
    if desk_kind == "hyprland":
        path = hyprland.socket_path()
        if path is None:
            return None
        ask = lambda c: hyprland.ask(c, path)  # noqa: E731
        binds = tuple(ask("j/binds")) if keys else ()
        active = ask("j/activewindow") or None
        cursor = hyprland.cursor_at(path) if cmd.kind == "scroll" else None
        clients = tuple(ask("j/clients")) if cmd.kind in ("focus", "url") else ()
    elif desk_kind == "kde":
        binds = tuple(kwin.keybinds()) if keys else ()
        active = kwin.active_window() or None
        cursor = kwin.cursor_at() if cmd.kind == "scroll" else None
        clients = tuple(kwin.clients()) if cmd.kind in ("focus", "url") else ()
    else:
        return None
    desk = Desk(binds=binds, active=active, cursor=cursor, clients=clients,
                entries=tuple(read_entries()) if apps else (),
                controls=scan(host) if cmd.kind == "labels" else None,
                numbered=badges(host) if cmd.kind == "labels" else ())
    frame = host.session.ring.newest() if cmd.kind == "scroll" else None
    return plan(cmd, desk, Mapping.for_frame(frame) if frame else None)


def badges(host) -> tuple:
    """What "show numbers" numbered, while its badges still show; () after."""
    from ...server.session import NUMBERS_S

    when, names = getattr(host.session, "numbered", (0.0, ()))
    return names if time.monotonic() - when < NUMBERS_S else ()


def scan(host):
    """The controls of the window in front, read as the act path reads them to place a click by name; None where the
    session cannot read them (not driving, not Hyprland)."""
    from ...config import DEFAULT_PROTECTED_APPS
    from ...server.session import PLACE_BUDGET_S

    s = host.session
    if s.controls is None:
        return None
    return s.controls(None, PLACE_BUDGET_S, (*s.cfg.protected_apps, *DEFAULT_PROTECTED_APPS))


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
