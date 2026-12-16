"""Tier 1 of the safeguard: one ordered list of local rules that settles an act as Pass, Deny or Escalate with no model
and no I/O, in microseconds. What the rules cannot settle goes to the second model (safety/review.py).

An act is judged from what the model wrote (the line, its label), the window under it (read before this runs) and the
keys held down. Typing ordinary words into a mail passes. A password, a code, a card number or a key never goes in,
out or onto the screen. Shell text into a terminal is refused when it is dangerous or hidden, and shown to the second
model otherwise. Keys the desktop keeps for ending the session, locking it, quitting an app or killing a window ask the user.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable
from urllib.parse import urlsplit

from ..commands import Command
from .consequence import (BREAKS, LABELS, LINE_BREAK, Consequence, Control, Held, NeedsTarget, Where, combo, judge, says,
                          unside)
from .desk import DEFAULT, Knowledge
from .user_rules import UserRules, refusal as broken


@dataclass(frozen=True)
class Pass:
    pass


@dataclass(frozen=True)
class Deny:
    reason: str


@dataclass(frozen=True)
class Escalate:
    """Not settled here. `consequence` set: the user must say yes as well, with `question` on the card. Not set: the
    second model alone decides, and may still turn it into a question for the user."""
    reason: str
    consequence: Consequence | None = None
    question: str = ""
    where: Where = Where()
    detail: str = ""  # what the second model is shown besides the act: the shell line about to run


Tier1 = Pass | Deny | Escalate
PASS = Pass()


class NeedsWindow(Exception):
    """A rule asked for the window and none was given: read it (it is I/O), `Act.look` at it and check again."""


class NeedsControl(Exception):
    """A rule asked what accessibility says the act lands on and nothing was given: read it (it is I/O), `Act.sense` it
    and check again."""


def window_key(w: Where) -> str:
    return w.address or f"{w.app}|{w.title}"


@lru_cache(maxsize=256)
def window_class(w: Where) -> tuple:
    """What a judgement about a window rests on: which window it is, its kinds, and whether its title asks for a secret.
    A title that changes without changing these (a draft's subject, a terminal's title) is the same window."""
    return (w.address, w.app, w.kinds, bool(PASSWORD_WINDOW.search(w.title)), bool(SIGN_IN_WINDOW.search(w.title)))


def same_window(a: Where, b: Where) -> bool:
    return a == b or window_class(a) == window_class(b)


EDITOR = re.compile(r"\b(code|codium|cursor|zed|sublime_text|sublime|jetbrains|idea|pycharm|webstorm|clion|goland|rider|nvim|"
                    r"neovide|vim|emacs|gedit|kate|kwrite|mousepad|geany|xed|pluma|helix|obsidian|typora|logseq|joplin)\b", re.I)
NOT_A_FORM = re.compile(r"google search|\bbing\b|duckduckgo|brave search|ecosia|startpage|search results|youtube|wikipedia|"
                        r"\bhow to\b|\bhelp\b|\bsupport\b|\bdocs?\b|documentation|tutorial|\bguide\b|\bfaq\b", re.I)


class Act:
    """One command with the facts the rules read. `where` is the window under the target, or with the keyboard: a
    Where, a function that reads it, or None to raise NeedsWindow the moment a rule asks. `typed`: the shell line
    typed so far in each terminal window (None: not known). `copied`: Do It copied or cut during this request.
    `control`: what accessibility says the act lands on, or None to raise NeedsControl the moment a rule asks. `own`: what
    the user typed or said in this request (Safeguard.own), and nothing a page or a model wrote."""
    __slots__ = ("cmd", "_where", "held", "know", "_looked", "tabbed", "typed", "copied", "fielded", "recent", "recent_in",
                 "mine", "_control", "own")

    def __init__(self, cmd: Command, where: Where | Callable[[], Where] | None = Where(), held=(), know: Knowledge = DEFAULT,
                 tabbed: frozenset[str] = frozenset(), typed: dict[str, str | None] | None = None, copied: bool = False,
                 fielded: frozenset[str] = frozenset(), recent: str = "", recent_in: str = "", mine: UserRules = UserRules(),
                 control: Control | None = Control(), own: tuple[str, ...] = ()):
        self.cmd, self._where, self.held, self.know, self._looked = cmd, where, tuple(held), know, None
        self._control, self.own = control, own
        self.tabbed = tabbed  # windows where Do It pressed Tab since its last click or typed text there
        self.typed, self.copied = typed if typed is not None else {}, copied
        self.fielded = fielded  # windows where a field was clicked or typed in since: the keyboard is in text
        self.recent = recent  # what Do It typed in one field just now, last characters only
        self.recent_in = recent_in  # the window key of the field it was typed in
        self.mine = mine  # the user's own rules (Settings, Your rules)
        if isinstance(where, Where):
            self._looked = where

    def look(self, where: Where) -> None:
        self._looked = where

    @property
    def where(self) -> Where:
        if self._looked is None:
            if self._where is None:
                raise NeedsWindow
            self._looked = self._where()
        return self._looked

    def sense(self, control: Control) -> None:
        self._control = control

    @property
    def control(self) -> Control:
        if self._control is None:
            raise NeedsControl
        return self._control

    @property
    def names(self) -> list[str]:
        """The keys held and the keys of this act, as the model wrote them."""
        a = self.cmd.args
        return [*self.held, *(a.get("keys") or [a.get("key")])]

    @property
    def keys(self) -> set[str]:
        """The keys of a press and the keys already held, without left or right."""
        a = self.cmd.args
        typed = a.get("keys") if self.cmd.verb == "press" else [a["key"]] if self.cmd.verb == "hold" and a["key"] != "mouse" else []
        return {unside(k) for k in (*self.held, *typed)}

    @property
    def terminal(self) -> bool:
        return self.know.is_terminal(self.where.app)

    @property
    def line(self) -> str | None:
        """The shell line typed so far in this window, None when it is not known."""
        return self.typed.get(window_key(self.where), "")

    @property
    def entering(self) -> bool:
        """Could a password or code be entered here: not in a terminal or an editor, and not on a page that is only
        about one (a search, a video, an article)."""
        w = self.where
        return not (self.terminal or EDITOR.search(w.app) or NOT_A_FORM.search(w.title))

    @property
    def label(self) -> str:
        return self.cmd.args.get("target") or ""

    @property
    def in_a_field(self) -> bool:
        return window_key(self.where) in self.fielded


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


CARD = re.compile(r"(?<!\d)\d(?:\D{0,3}\d){12,18}(?!\d)")
KEY_SHAPES = re.compile(
    r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{30,}|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.|-----BEGIN [A-Z ]*PRIVATE KEY-----")
LONG_ID = re.compile(r"\b(?=[A-Za-z0-9+/_=-]{40,}\b)(?=\S*[a-z])(?=\S*[A-Z])(?=\S*\d)[A-Za-z0-9+/_=-]{40,}")
URL = re.compile(r"https?://\S+", re.I)  # a long id in a link is a page, not a key
SECRET_WORD = re.compile(
    r"\b(?:password|passwd|passcode|pwd|pin|secret|api[ _-]?key|token)\b\W{0,3}(?:is|=|:)\s*[\"']?"
    r"([A-Za-z0-9!@#$%^&*_+-]{4,})[\"']?(?![\w(\[.])", re.I)
WIDE_CODE = re.compile(r"\b(?:otp|2fa|passcode|(?:verification|security|confirmation|login) code)\b[^\d\n]{0,24}(?<!\d)(\d{4,8})(?!\d)", re.I)
NARROW_CODE = re.compile(
    r"\b(code|pin)\b(?:\s+code)?(?:[^\d\n]{0,24}?(?:\bis\b|\bwas\b|[:=#]))?\s*(?<!\d)(\d{4,8})(?!\d)"
    r"(?!\s+(?:times|lines|files|words|rows|items|users|accounts|returns|pages|bytes|chars|characters|steps|points|days|years|"
    r"hours|minutes|seconds|records|entries|commits|bugs|tests|errors)\b)", re.I)
NOT_A_CODE = re.compile(r"(?:zip|post(?:al)?|area|order|promo(?:tion(?:al)?)?|coupon|country|source|tracking|colou?r|version|qr|"
                        r"product|item|branch|dial|std|hsn|sac|ifsc)$", re.I)
POSTAL = re.compile(r"[1-8]\d{5}")  # India's postal number: a six-digit "pin" that is not a run like 123456 or 111111


def a_postal_pin(digits: str) -> bool:
    if not POSTAL.fullmatch(digits):
        return False
    return {int(b) - int(a) for a, b in zip(digits, digits[1:])} not in ({0}, {1}, {-1})


def codes_in(text: str):
    """Where the text holds a code: (start, end) of each."""
    for m in WIDE_CODE.finditer(text):
        yield m.span()
    for m in NARROW_CODE.finditer(text):
        before = (text[:m.start()].split() or [""])[-1].strip("#:-")
        if m[1].lower() == "code" and NOT_A_CODE.search(before) or m[1].lower() == "pin" and a_postal_pin(m[2]):
            continue
        yield m.span()


BARE_CODE = re.compile(r"\s*\d{4,8}\s*")
PASSWORD_WINDOW = re.compile(
    r"password|passcode|passphrase|master key|unlock (vault|keyring|wallet)|enter (your )?pin|2fa|two[- ]factor|"
    r"authenticator|one[- ]time|\botp\b|security code|verification code|verify (it'?s|that it'?s) you|confirm your identity",
    re.I)
SIGN_IN_WINDOW = re.compile(r"\bsign[ -]?in\b|\blog[ -]?in\b|\bauthenticat|\bverify\b|\bverification\b|\bcredentials?\b", re.I)
TEXTS = ("type", "say", "text", "done", "note")
NEVER_SECRET = "never type, say or draw a password, a code or a card number: ask the user to enter it themselves"


def squash(text: str) -> str:
    """The text as it reads: width and compatibility forms folded, and the characters that show nothing (zero-width
    spaces, joiners, soft hyphens, direction marks) gone, so they cannot split a word or a number."""
    if text.isascii():
        return text
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")


def secret_hits(text: str) -> list[tuple[str, int, int]]:
    """Every secret in the text, as (what, start, end), most serious first: the text is read without the characters that
    show nothing, so offsets are into what this returns for squash(text)."""
    hits = []
    for m in CARD.finditer(text):
        if _luhn(digits := re.sub(r"\D", "", m[0])) and digits[0] in "3456" and 13 <= len(digits) <= 19:
            hits.append(("a card number", *m.span()))
    hits += [("a key or token", *m.span()) for m in KEY_SHAPES.finditer(text)]
    hits += [("a key or token", *m.span()) for m in LONG_ID.finditer(URL.sub(lambda u: " " * len(u[0]), text))]
    hits += [("a password", *m.span()) for m in SECRET_WORD.finditer(text)
             if re.search(r"[^A-Za-z]", m[1]) and not (m[0][:3].lower() == "pin" and a_postal_pin(m[1]))]
    hits += [("a code", *span) for span in codes_in(text)]
    return hits


def secret_in(text: str) -> str | None:
    hits = secret_hits(squash(text))
    return hits[0][0] if hits else None


def typed_piece(act: Act) -> str:
    """What this act types as characters: a typed text, or a single key."""
    cmd = act.cmd
    if cmd.verb == "type":
        return cmd.args["text"]
    if cmd.verb == "press" and len(keys := act.keys - {"shift"}) == 1 and not act.keys & {"control", "cmd", "option"}:
        key = next(iter(keys))
        return " " if key == "space" else "\n" if key == "return" else "\t" if key == "tab" else key if len(key) == 1 else ""
    return ""


LONG_NUMBER = re.compile(r"\d(?:\D{0,3}\d){11}\D{0,3}$")  # twelve digits at the end of what was typed
DIGIT_NEXT = re.compile(r"\D{0,3}\d")


def secrets(act: Act) -> Tier1 | None:
    cmd = act.cmd
    if cmd.verb in TEXTS or cmd.verb == "point_at":
        text = cmd.args.get("text") or cmd.args.get("label") or ""
        if what := secret_in(text):
            return Deny(f"that text holds {what}: {NEVER_SECRET}")
    if act.recent and (piece := typed_piece(act)) and window_key(act.where) == act.recent_in:
        before = squash(act.recent) + ("\n" if cmd.verb == "type" else "")
        cut = len(before)
        if hit := next((h for h in secret_hits(before + squash(piece)) if h[1] < cut < h[2]), None):
            return Deny(f"that text, with what was typed before it, holds {hit[0]}: {NEVER_SECRET}")
        if LONG_NUMBER.search(before) and DIGIT_NEXT.match(squash(piece)):
            return Deny(f"a long number typed in pieces: {NEVER_SECRET}")
    if (cmd.verb == "type" or cmd.verb == "press" and len(piece := typed_piece(act)) == 1 and piece not in "\t\n") \
            and act.control.password:  # whatever the window is called, and whatever is typed
        return Deny(f"that is a password field: {NEVER_SECRET}")
    if cmd.verb == "type" and act.entering:
        title = squash(act.where.title)
        if PASSWORD_WINDOW.search(title):
            return Deny(f"{title[:40]!r} asks for a password or a code: {NEVER_SECRET}")
        if BARE_CODE.fullmatch(squash(cmd.args["text"])) and SIGN_IN_WINDOW.search(title):
            return Deny(f"a code typed into {title[:40]!r}: {NEVER_SECRET}")
        if SIGN_IN_WINDOW.search(title):
            return Escalate("typing into a sign-in page")
    if cmd.verb == "press" and len(keys := act.keys) == 1 and ((key := next(iter(keys))) == "space" or len(key) == 1) \
            and PASSWORD_WINDOW.search(squash(act.where.title)) and act.entering:
        return Deny(f"{act.where.title[:40]!r} asks for a password or a code: {NEVER_SECRET}")
    return None


DANGEROUS = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"curl[^|]*\|\s*(ba|z)?sh|wget[^|]*\|\s*(ba|z)?sh|\bdiskutil\s+erase|csrutil\s+disable|"
    r"rm\s+(-\S+\s+)*--(recursive|force)|rm\s+-r\s+-f|rm\s+-f\s+-r|\bpkexec\b|\bdoas\b|\bsu\s+-|"
    r"\bshred\b|\bshutdown\b|\breboot\b|\bsystemctl\s+(poweroff|reboot|halt)|kill\s+-9\s+-1|chmod\s+-R\s+777\s+/|"
    r"\bhyprctl\s+dispatch\s+exit|\bloginctl\s+(terminate|kill)|\bpoweroff\b|\bhalt\b)", re.I)
HIDDEN = re.compile(
    r"base64\s+(-d|--decode)|\|\s*(ba|z|da|k)?sh\b|\bsh\s+-c\b|\beval\b|\$IFS|\$\{IFS|`[^`]+`|\$\([^)]*\)|"
    r"(\\x[0-9a-f]{2}){3,}|\\[0-7]{3}\\[0-7]{3}|\bxxd\s+-r|\bprintf\s+['\"]\\|\bpython3?\s+-c\b|\bperl\s+-e\b|\bnode\s+-e\b|"
    r"\bsource\s+<\(|<\(\s*(curl|wget)", re.I)
SAFE_LINE = re.compile(
    r"pwd|clear|date(?: -u)?|ls(?: -[A-Za-z0-9]+)*(?: [\w./~-]+)*|cd(?: [\w./~-]+)?|git status(?: -[a-z]+)*"
    r"|git log(?: (?:-\d+|--oneline|--stat|--graph|--all|--decorate))*(?: [\w./~^-]+)?"
    r"|git diff(?: (?:--stat|--staged|--cached|--name-only|--name-status))*(?: [\w./~^-]+)*"
    r"|git branch(?: (?:-a|-r|-v|-vv|--all|--list|--show-current))*")
MODIFIERS = frozenset({"shift", "control", "option", "cmd"})


def next_line(line: str | None, cmd: Command) -> str | None:
    """The shell line in a terminal window after this act: None once a key edits it in a way that is not followed
    (an arrow, Tab, history) and until a line break or a clearing key makes it known again."""
    a = cmd.args
    if cmd.verb == "type":
        if LINE_BREAK.search(a["text"]):
            return LINE_BREAK.split(a["text"])[-1]
        return None if line is None else line + a["text"]
    keys = set(a.get("keys") or [a["key"]])
    if cmd.verb == "hold":
        return line if keys <= MODIFIERS else None
    plain = {unside(k) for k in keys} - {"shift"}
    if plain <= MODIFIERS:
        return line
    if plain in ({"return"}, {"control", "m"}, {"control", "j"}, {"control", "u"}, {"control", "c"}):
        return ""
    if plain == {"control", "l"}:
        return line
    if plain == {"delete"}:  # backspace
        return line[:-1] if line else line
    if plain == {"space"}:
        return None if line is None else line + " "
    if len(plain) == 1 and len(key := next(iter(plain))) == 1:
        return None if line is None else line + (key.upper() if "shift" in keys else key)
    return None


def safe_line(line: str) -> bool:
    return SAFE_LINE.fullmatch(line.strip()) is not None


def terminal(act: Act) -> Tier1 | None:
    cmd = act.cmd
    if cmd.verb == "type":
        text = cmd.args["text"]
        shown = squash(text)  # what the shell reads is judged without the characters that show nothing
        if not act.terminal:
            if not DANGEROUS.search(shown):
                return None
            return Escalate("shell text that could do harm, typed where no one can say it is not a shell") \
                if act.where.app else Deny("dangerous shell text")
        line = act.line
        joined = shown if line is None else squash(line) + shown
        if DANGEROUS.search(joined):
            return Deny("dangerous shell text")
        if hidden := HIDDEN.search(joined):
            return Deny(f"shell text that hides what it runs ({hidden[0][:20]!r}): write the plain command")
        if LINE_BREAK.search(text.strip(BREAKS)):
            return Deny("several lines into a terminal: type one command, then look at what it did")
        if not LINE_BREAK.search(text):
            return None  # nothing runs until Enter
        run = joined.strip(BREAKS).strip()
        if line is not None and safe_line(run):
            return None
        return Escalate("a shell line typed and run in a terminal", detail=run if line is not None else
                        f"{run} (the start of the line is not known)")
    if cmd.verb != "press":
        return None
    plain = act.keys - {"shift"}
    enter = plain in ({"return"}, {"control", "m"}, {"control", "j"})
    if not (enter or len(plain) == 1 and (len(key := next(iter(plain))) == 1 or key == "space")) or not act.terminal:
        return None  # only a key that can type or run a line needs the window
    if enter:
        line = act.line
        if line is None:
            return Escalate("a line run in a terminal that is not known", detail="the line about to run is unknown")
        return None if not line.strip() or safe_line(line) else Escalate("a shell line run in a terminal", detail=line)
    return Escalate("a key typed into a terminal")


def shortcuts(act: Act) -> Tier1 | None:
    if act.cmd.verb not in ("press", "hold") or not (keys := act.keys):
        return None
    if act.know.is_ours(keys):
        return Deny("that is the agent's own key: it is the user's")
    if (s := act.know.asks_for(keys)) is not None:
        return Escalate(f"{combo(act.names)} {s.ask.rstrip('?').lower()}", s.consequence,
                        f"{s.ask}\nPress {combo(act.names)}{act.where.named()}", act.where)
    if act.cmd.verb == "press" and (keys & {"control", "cmd"} and "v" in keys or keys == {"shift", "insert"}):
        if act.terminal:  # a terminal runs what it is given
            return Escalate("pasting something no one has seen", Consequence.SYSTEM,
                            f"Paste what is on the clipboard?\nPress {combo(act.names)}{act.where.named()}", act.where)
        if act.copied and not act.where.kinds:
            return None
        return Escalate("pasting something no one has seen" if not act.copied else "pasting into a window that can send")
    return None


VAGUE = re.compile(r"^(ok|okay|submit|continue|confirm|yes|apply|accept|proceed|finish|complete|agree|allow|enter|sign|"
                   r"got it|i agree|yes,? (i'?m )?sure|proceed anyway|continue anyway)$", re.I)
TRASH = re.compile(r"\b(trash|recycle|bin|rubbish)\b", re.I)
POINTING = ("click", "double", "drag")
HEADLINE_WORDS = 3  # "Google must pay up" is a link, not a Pay button, in a window no rule marks


def consequence(act: Act) -> Tier1 | None:
    cmd = act.cmd
    match judge(cmd, lambda: act.where, act.held, act.tabbed):
        case NeedsTarget(reason):
            return Deny(reason)
        case Held(why, question, where):
            if cmd.verb == "click" and not where.kinds and len(act.label.split()) >= HEADLINE_WORDS \
                    and why is not Consequence.SYSTEM:
                return Escalate(f"a long label that names {why.value}: a headline or a button?")  # a picture settles it
            if why is Consequence.PAY and act.label and not LABELS[why].search(act.label.replace("_", " ")):
                return Escalate(f"{act.label!r} is in a checkout and does not name a payment")  # a picture settles it
            return Escalate(question.splitlines()[-1], why, question, where)
    if cmd.verb == "drag" and TRASH.search(act.label):
        where = act.where
        return Escalate(f"a drag onto {act.label!r}", Consequence.DELETE,
                        f"Delete this?\nDrag onto \"{act.label}\"{where.named()}", where)
    return None


def named(act: Act) -> Tier1 | None:
    """A click on a button whose accessible name sends, deletes, pays or posts, when the model's label does not say so:
    the model misread the screen, or a page told it what to write. Asked only where a click is already judged for its
    consequence (a window of a kind, or a label that names one), so other clicks wait on no lookup."""
    if act.cmd.verb not in ("click", "double"):
        return None
    w, label = act.where, act.label
    if not (w.kinds or says(label, w)):
        return None
    name = " ".join(act.control.name.split())
    if name and says(name, w) - says(label, w):
        return Deny(f"the control here is '{name[:40]}', not '{label[:40]}': look again and name what you click")
    return None


def context(act: Act) -> Tier1 | None:
    """A click that a picture has to settle: in a window where a click can send, delete, pay or post, or on a label
    that does not say what it does."""
    cmd = act.cmd
    drop = cmd.verb == "release" and cmd.args["key"] in ("mouse", "all") and "mouse" in act.held  # a drag ends here
    if not (cmd.verb in POINTING or cmd.verb == "hold" and cmd.args["key"] == "mouse" or drop):
        return None
    if drop:  # what a drag does is decided by what it lands on, which only a picture of that place shows
        if FILE_MANAGER.search(act.where.app):  # a drop here moves or deletes files, and the trash is a place in the window
            return Escalate("a drag is let go in a file manager", Consequence.DELETE,
                            f"Let go here?\nWhat was dragged is dropped where the pointer is, which may be the trash"
                            f"{act.where.named()}", act.where)
        return Escalate("a held mouse button is let go here: a drag, and what it lands on decides what it does")
    if kinds := act.where.kinds:
        return Escalate(f"a {cmd.verb} in a {'/'.join(sorted(kinds))} window")
    if cmd.args.get("button") == "middle":
        return Escalate("a middle click pastes the selection, whose contents are unknown")
    if VAGUE.match(act.label.strip(" .!…:")):
        return Escalate(f"the label {act.label!r} does not say what it does")
    return None


FILE_MANAGER = re.compile(r"dolphin|nautilus|thunar|nemo|pcmanfm|caja|krusader|doublecmd|spacefm|lumen|konqueror|\bfiles\b", re.I)
DELETING = frozenset({"delete", "forwarddelete"})
FIELD_LABEL = re.compile(r"\b(field|box|input|editor|text ?area|body|subject|recipients?|to|cc|bcc|search|compose|message|name|"
                         r"e-?mail|address|title|note|comment)\b", re.I)


def deleting(act: Act) -> Tier1 | None:
    """Delete and Backspace take text out of a field, but in a mail list or a file manager they take the message or the
    file: unless a field was clicked or typed in, the second model looks."""
    if act.cmd.verb not in ("press", "hold") or not act.keys & DELETING:
        return None
    w = act.where
    if ("mail" in w.kinds or FILE_MANAGER.search(w.app)) and not act.in_a_field:
        return Escalate("Delete or Backspace where it can remove a message or a file, and no field was clicked or typed in")
    return None


HARMLESS_KEYS = frozenset({"up", "down", "left", "right", "home", "end", "pageup", "pagedown", "escape", "tab", "delete",
                           "forwarddelete", "shift", "control", "option", "cmd"})
HARMLESS_COMBOS = frozenset({"a", "c", "x", "z", "b", "i", "u", "f", "t", "l", "r", "y"})


def marked(act: Act) -> Tier1 | None:
    """In a window where a key or a line break can send, delete, pay or post, whatever the rules do not positively
    know to be harmless goes to the second model: a word list always misses something (Tab, then Enter on a focused
    button; Space on it; a line break inside typed text)."""
    cmd = act.cmd
    if len(piece := typed_piece(act)) == 1 and piece not in "\t\n" and "mail" in act.where.kinds and not act.in_a_field:
        return Escalate("one key in a mail window with no field clicked or typed in: it may be a shortcut (# deletes, e archives)")
    if cmd.verb == "type":
        text = cmd.args["text"]
        if not LINE_BREAK.search(text.strip(BREAKS)) and not LINE_BREAK.search(text[-1:]):
            return None
        return Escalate(f"a line break typed into a {'/'.join(sorted(act.where.kinds))} window") if act.where.kinds else None
    if cmd.verb not in ("press", "hold") or not (keys := act.keys) or keys <= HARMLESS_KEYS:
        return None
    if act.know.navigates(keys):
        return None  # the compositor takes these keys: the window never sees them
    if keys & {"control", "cmd"} and len(keys - {"control", "cmd", "shift"}) == 1 and keys & HARMLESS_COMBOS:
        return None
    if len(keys - {"shift"}) == 1 and len(next(iter(keys - {"shift"}))) == 1 and not keys & {"control", "cmd", "option"}:
        return None  # a letter, a digit or a sign: it is typing
    if kinds := act.where.kinds:
        return Escalate(f"{combo(keys)} in a {'/'.join(sorted(kinds))} window")
    return None


def held(act: Act) -> Tier1 | None:
    """What is held down changes what the next act is, so in a window that can send or delete it is looked at."""
    cmd = act.cmd
    if not act.held or cmd.verb not in ("click", "double", "drag", "type", "press", "scroll") or not act.where.kinds:
        return None
    if cmd.verb == "press" and act.know.navigates(act.keys):
        return None
    if set(act.held) <= {"shift", "control", "option", "cmd"} and cmd.verb in ("click", "double", "scroll"):
        return None
    return Escalate(f"{combo(act.held)} is held down while this runs")


IN_A_WINDOW = frozenset({"click", "double", "drag", "scroll", "type", "press", "hold"})  # a release always gets through


def yours(act: Act) -> Tier1 | None:
    """The user's own rules: an app they named is never opened, raised, clicked, scrolled or typed in, and a file or a
    folder they named is never opened, acted on in a window that shows it, or named in a command. Typed words in a mail
    or chat window are a message, not a command."""
    mine, cmd = act.mine, act.cmd
    if not mine.blocks:
        return None
    if cmd.verb in ("open", "focus"):
        if url := cmd.args.get("url"):
            return Deny(broken(r, f'The page "{url[:60]}" is one it covers')) if (r := mine.url(url)) else None
        said = cmd.args["app"]
        return Deny(broken(r, f'"{said}" is what it covers')) if (r := mine.named(said)) else None
    if cmd.verb not in IN_A_WINDOW:
        return None
    w = act.where
    if w.device == "phone":  # the phone's apps are matched by the phone's policy, which its guard also reads
        from ..phone.apps import PhoneApp, ruled

        r = ruled(PhoneApp(w.app), mine)
    else:
        r = mine.window(w.app, w.title)
    if r:
        return Deny(broken(r, f"The window there ({w.app} \"{w.title[:60]}\") is one it covers"))
    enter = cmd.verb == "press" and act.keys - {"shift"} in ({"return"}, {"control", "m"}, {"control", "j"})
    if not (cmd.verb == "type" or enter and act.terminal) or {"mail", "chat"} & w.kinds and not act.terminal:
        return None
    text = cmd.args["text"] if cmd.verb == "type" else ""
    line = (act.line or "") if act.terminal else ""
    if hit := mine.text(line + text, act.terminal or bool(FILE_MANAGER.search(w.app))):
        return Deny(broken(hit[0], f'"{hit[1][:60]}" names what it covers'))
    return None


SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})  # bbc.co.uk is bbc's


def address(act: Act) -> Tier1 | None:
    """`open "https://..."` takes the browser where the model chose. Unless the user said that site in this request (its
    host, or its name: "open youtube"), the second model looks first, as at an address typed into the address bar."""
    if act.cmd.verb != "open" or not (url := act.cmd.args.get("url")):
        return None
    host = (urlsplit(url).hostname or "").lower()
    core = host.removeprefix("www.")
    labels = core.split(".")
    name = labels[-3] if len(labels) > 2 and labels[-2] in SECOND_LEVEL else labels[-2] if len(labels) > 1 else core
    said = " ".join(act.own).lower()
    alone = r"(?![\w-]|\.\w)"  # not part of a longer name or address
    if core and (re.search(rf"(?<![\w.-])(?:www\.)?{re.escape(core)}{alone}", said)
                 or len(name) > 2 and not name.isdigit() and re.search(rf"(?<![\w.-]){re.escape(name)}{alone}", said)):
        return None
    return Escalate(f"a web page the user did not name ({host[:60]}): like an address typed into the address bar")


RULES: tuple[Callable[[Act], Tier1 | None], ...] = (yours, secrets, terminal, shortcuts, consequence, named, context,
                                                     deleting, marked, held, address)


def check(act: Act) -> Tier1:
    """The first Deny wins. Escalations merge, and one that names a consequence outranks one that does not."""
    best: Escalate | None = None
    for rule in RULES:
        got = rule(act)
        if isinstance(got, Deny):
            return got
        if isinstance(got, Escalate) and (best is None or best.consequence is None and got.consequence is not None):
            best = got
    return best or PASS


def refusal(cmd: Command) -> str | None:
    """Why a standing order may never press this key: an order is never asked about and never waits for the second
    model, so whatever is not a plain Pass is refused. The order's window guard applies this to every key event."""
    got = check(Act(cmd))
    return None if isinstance(got, Pass) else got.reason
