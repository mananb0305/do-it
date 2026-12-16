"""What the agent loop, the voice and the safety layer tell the app: a small set of typed items on ONE channel.

No GTK, no asyncio. Producers call a `Tell` from any thread; it stamps the time and returns at once.

- News is display information only. Nothing here is ever an input to a decision: a `Voice.partial` is never a
  request, and an answer to a card goes to `Authority` (Host.answer), never through this channel. So a lost or late
  item can make the island wrong for a moment, never make the agent act.
- Snapshot items (`Voice`, `Asking`, `Speaking`, `ChecksOff`) carry the whole of their fact: posting one twice leaves
  the same model (latest wins).
- Request items (`Thinking` .. `Said`) only update a request that `Requested` opened; after `Finished`, `Failed`,
  `Halted` or `Idle` closed it they are ignored. That one rule is why a stop cannot be overwritten by the runner's
  late "Thinking"/"Idle".
- The three live numbers (a review in progress, the line of the batch that runs, a standing order's count) are not
  news: the island reads them from `Session.island_facts()` while a request is open (`IslandFacts`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Union

from .commands import split_label
from .control import Cause, Interrupt, Phase, Transition


# ----------------------------------------------------------------- a request
@dataclass(frozen=True)
class Requested:
    """The user's words became a request (DoItApp.submit), or steered the open one. Opens a request."""
    text: str
    steering: bool = False


@dataclass(frozen=True)
class Thinking:
    """The model is working out what to do next: the request went in, or a tool result came back."""


@dataclass(frozen=True)
class Planned:
    """A batch of act lines was granted (Session.batch), in plain words, one entry per line, in order; "" for a line
    not worth showing (wait, say, draw). Index i here is line i of `IslandFacts.ran`."""
    steps: tuple[str, ...]


@dataclass(frozen=True)
class Said:
    """The model's words while it works (Claude's interim prose, Live's transcript), or what a `when heard` order did."""
    text: str


@dataclass(frozen=True)
class Finished:
    """The model's last word on the request. Closes it. Lingers."""
    reply: str


@dataclass(frozen=True)
class Failed:
    """The request failed or was refused, in plain words. Closes it. Lingers, with Details."""
    reason: str


@dataclass(frozen=True)
class Halted:
    """Authority moved to STOPPED (Stop, Esc twice, the talk key while busy, do_it_stop) or to PAUSED by a takeover.
    Closes the request. Made by `halted()` only, so every stop path says it once."""
    stopped: bool  # False: paused, the user took the mouse or keyboard
    by: str  # Source.value: "Esc twice", "the Stop button", "the mouse" ...


@dataclass(frozen=True)
class Idle:
    """The runner has nothing more to do without a reply (after an interrupt, an empty clip). Closes the request."""


# -------------------------------------------------------------------- voice
@dataclass(frozen=True)
class Voice:
    """The mic, whole (snapshot). `open`: recording, or its words are being made out. `level` 0..1, posted when it
    moves by more than LEVEL_STEP. `partial` is what the user is saying, for display only."""
    open: bool
    hands_free: bool = False
    level: float = 0.0
    partial: str = ""


LEVEL_STEP = 0.02


@dataclass(frozen=True)
class Speaking:
    """Do It's voice is playing (snapshot)."""
    on: bool


# ------------------------------------------------------------ the question
@dataclass(frozen=True)
class Card:
    """The question the ink shows next to its target. The island mirrors it; answers go to the same ticket."""
    text: str  # first line only
    ticket: int
    answerable: bool  # False in test mode: no buttons, it can only end as no
    checking: bool  # tier 2 still looking: no Yes until it vouches
    shown: float  # monotonic; Yes/No take clicks from shown + WAKE_S
    deadline: float  # monotonic; the countdown bar


@dataclass(frozen=True)
class Asking:
    """The card on screen now (snapshot): None when it went away (answered, declined, timed out)."""
    card: Card | None


# ------------------------------------------------------------ settings, panel
@dataclass(frozen=True)
class ChecksOff:
    on: bool


@dataclass(frozen=True)
class PhoneStatus:
    """The phone's one status line (snapshot): "Phone connected", "Phone: no phone is connected"; "" for none."""
    text: str


@dataclass(frozen=True)
class Cut:
    """Panel only: the user's words cut a batch short. `note` is the plain "Ran: ... Cut: ..." line."""
    note: str


@dataclass(frozen=True)
class Note:
    """Panel only: something to know about the answer (it could not be read aloud...)."""
    text: str


@dataclass(frozen=True)
class You:
    """Panel only: what the user said, as Live mode transcribed it."""
    text: str


News = Union[Requested, Thinking, Planned, Said, Finished, Failed, Halted, Idle, Voice, Speaking, Asking, ChecksOff,
             PhoneStatus, Cut, Note, You]
Tell = Callable[[News], None]


@dataclass(frozen=True)
class IslandFacts:
    """The session's live numbers in one read (Session.island_facts): pulled by the app's drain tick while a request is
    open, never pushed, so the safety layer, the loop and the reflex import nothing of the island."""
    steps: tuple[str, ...] = ()  # the batch acting now, as Planned says it; () when none acts
    ran: int = 0  # how many of its lines are over
    reviewing: bool = False  # a line waits on the second model's review
    order: int | None = None  # a standing order's actions while one runs
    ordered: str = ""  # that order's line in plain words ("Repeating by itself: click like ...")


# ------------------------------------------------------------------ adapters
PHRASES = {
    "click": "Clicked", "double": "Double-clicked", "drag": "Dragged", "scroll": "Scrolled",
    "move": "Moved the pointer", "type": "Typed", "press": "Pressed", "hold": "Held", "release": "Released",
}


def plain(line: str) -> str:
    """One act line in plain past-tense words ("Clicked Send", "Typed hello", "Repeating by itself: click like ..."),
    or "" for a line not worth showing (wait, say, draw)."""
    verb, _, rest = line.strip().partition(" ")
    verb = verb.lower()
    if verb == "reflex":
        return f"Repeating by itself: {rest}"
    phrase = PHRASES.get(verb)
    if phrase is None:
        return ""
    if verb in ("type", "press", "hold", "release"):
        return f"{phrase} {rest[:60]}{'…' if len(rest) > 60 else ''}".strip()
    label = ""
    if verb in ("click", "double", "drag") and (got := split_label(rest)):
        label, rest = got
    if verb == "click" and (button := next((t for t in rest.split() if t in ("right", "middle")), None)):
        phrase = button.capitalize() + "-clicked"
    return f"{phrase} {label}" if label else phrase


PHONE_KEYS = {"home": "Pressed Home", "back": "Pressed Back", "recents": "Pressed Recents"}


def on_phone(line: str) -> str:
    """`plain` for a line run on the phone: "Clicked Share on the phone", "Pressed Back on the phone"; "" as `plain`."""
    said = PHONE_KEYS.get(line.strip().lower()) or plain(line)
    return f"{said} on the phone" if said else ""


def halted(t: Transition) -> Halted | None:
    """The island's view of an Authority transition: entering STOPPED, or PAUSED by a takeover or the talk key, from a
    phase where something was going on. The one place a stop becomes news; Host subscribes it to Authority, so Esc
    twice, Stop, Super+Z, do_it_stop and the mouse all show the same way, from the same edge."""
    before, after = t.before.phase, t.after.phase
    if after is before or before in (Phase.IDLE, Phase.STOPPED) or not isinstance(t.why, Cause):
        return None
    if after is Phase.STOPPED:
        return Halted(True, t.why.source.value)
    if after is Phase.PAUSED and t.why.interrupt is Interrupt.TAKEOVER:
        return Halted(False, t.why.source.value)
    if after is Phase.PAUSED and t.why.interrupt is Interrupt.TALK_PRESS:
        return Halted(True, t.why.source.value)  # the talk key while busy is a hard stop in DoItApp.halt
    return None


def from_runner(kind: str, text: str) -> News | None:
    """A runner's event line (linux/app/__init__.EventKind) as news for the island; None for lines only the panel, the
    tag or the app itself read. Runners keep their (kind, text) lines; this is the one place they are parsed."""
    match kind:
        case "status":
            word = text.strip().lower()
            if word == "thinking":
                return Thinking()
            if word == "idle":
                return Idle()
            if word == "listening":
                return Requested("", steering=True)  # Live mode: the session is up and the user has the floor
            return None  # "Acting": the session says Planned itself
        case "say" | "heard":
            return Said(text)
        case "done":
            return Finished(text)
        case "error":
            return Failed(text)
        case "turn_end":
            return Idle()
        case "speaking":
            return Speaking(True)
        case "note":
            return Note(text)
        case "cut":
            return Cut(text)
        case "you":
            return You(text)
    return None  # step (Planned comes from the session), stopped (Halted comes from Authority), ended
