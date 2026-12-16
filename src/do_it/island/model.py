"""What the island means: an immutable model folded from News, and the one function that says how it looks.

Pure: no GTK, no threads, no clock reads (time comes in as arguments).

The model stores FACTS (is a request open, what plan runs, is a card up). It never stores what is shown: the face,
titles and buttons are derived by `look(model, now)` every time, so there is nothing to keep in sync.

Invariants:
- `work is None` <=> no request is open. Only `Requested` opens one; request news with no open request is ignored.
- `0 <= plan.ran <= len(plan.steps)`; for the same steps `ran` only moves forward.
- An ending's `until` is fixed when it is made; `look` hides it after that, `Tick` drops it.
- A card outranks everything; a stop outranks everything but a card, for STOP_HOLD_S, and the model's last word after
  it (do_it_stop, then Claude explains) waits behind it instead of cutting it short.
- Every working face shares the PILL shape, so a task morphs at most at its start, at a question and at its end. Only
  an ending and a question grow taller, when their words do not fit one line (`lines`); a running step never does.
- While the pointer is on the island an ending's countdown stands still (`Ending.held`), and starts again on leave.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field, replace
from typing import Callable, assert_never

from ..ink.tag import now_doing
from ..news import (Asking, Card, ChecksOff, Cut, Failed, Finished, Halted, Idle, IslandFacts, News, Note, PhoneStatus,
                    Planned, Requested, Said, Speaking, Thinking, Voice, You)

LINGER_S = 4.0  # done and error stay at least this long,
READ_WORD_S = 0.15  # and this much longer for every word past the first READ_FREE_WORDS (about 400 words a minute),
READ_FREE_WORDS = 8
LINGER_MAX_S = 12.0  # but never longer than this; the pointer on the island holds them as long as it stays
MAX_LINES = 5  # the most lines an expanded island gives its words; the last one ends in an ellipsis
STOP_HOLD_S = 1.6  # "Stopped" stays this long whatever follows, except a card or a new request
PAUSE_HOLD_S = 8.0  # "Paused" stays until the model's last word, or this long
WAKE_S = 0.4  # Yes/No ignore clicks this long after the card shows (ink.ANSWER_AFTER_S)
QUIET_HINT = "Esc twice or Stop to quiet it"
STOPPED_LINE = "Nothing is held down"
PAUSED_LINE = "You have the desk. Speak to go on"


# --------------------------------------------------------------------- facts
@dataclass(frozen=True)
class Plan:
    steps: tuple[str, ...]  # Planned.steps; "" = a line not shown
    ran: int = 0  # how many lines are over


@dataclass(frozen=True)
class Work:
    """An open request."""
    since: float
    plan: Plan | None = None  # None: thinking
    reviewing: bool = False
    order: int | None = None  # a standing order's count while one runs
    ordered: str = ""  # its line in plain words
    said: str = ""
    asked: str = ""  # the request's words (the last steer's): Thinking shows them until the model says something
    live: bool = False  # a Live session with the floor still the user's: nothing thought or said yet


class Outcome(enum.Enum):
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"
    PAUSED = "paused"


HOLD = {Outcome.DONE: LINGER_S, Outcome.FAILED: LINGER_S, Outcome.STOPPED: STOP_HOLD_S, Outcome.PAUSED: PAUSE_HOLD_S}


@dataclass(frozen=True)
class Ending:
    kind: Outcome
    text: str
    until: float  # at + hold(kind, text), fixed when made; moved on only when the pointer leaves the island
    held: float | None = None  # the pointer is on the island: the time that was left, standing still


@dataclass(frozen=True)
class IslandModel:
    voice: Voice = field(default_factory=lambda: Voice(False))
    work: Work | None = None
    card: Card | None = None
    halt: Ending | None = None  # STOPPED or PAUSED
    ending: Ending | None = None  # DONE or FAILED
    speaking: bool = False
    checks_off: bool = False
    phone: str = ""  # PhoneStatus.text
    hovered: bool = False  # the pointer is on the island


@dataclass(frozen=True)
class Tick:
    """Island-internal, not News: the timer armed at `next_wake` fired. Drops expired endings."""


@dataclass(frozen=True)
class Hover:
    """Island-internal: the pointer came onto the island (True) or left it. An ending waits while it is on."""
    on: bool


@dataclass(frozen=True)
class Dismiss:
    """Island-internal: the user clicked an expanded Done or error away."""


# --------------------------------------------------------------------- looks
class Face(enum.Enum):
    HIDDEN = "hidden"
    DOT = "dot"  # the hands-free mic is open and nothing else is going on
    LISTENING = "listening"  # the user is speaking: level + partial transcript
    THINKING = "thinking"
    REVIEWING = "reviewing"
    ACTING = "acting"
    ORDER = "order"
    SPEAKING = "speaking"
    ASKING = "asking"
    DONE = "done"
    STOPPED = "stopped"
    PAUSED = "paused"
    ERROR = "error"


class Shape(enum.Enum):
    NONE = "none"
    DOT = "dot"
    PILL = "pill"
    CARD = "card"


# One table, checked total at import: a new Face fails the import until it has a shape.
SHAPE_OF: dict[Face, Shape] = {
    Face.HIDDEN: Shape.NONE, Face.DOT: Shape.DOT,
    Face.LISTENING: Shape.PILL, Face.THINKING: Shape.PILL, Face.REVIEWING: Shape.PILL, Face.ACTING: Shape.PILL,
    Face.ORDER: Shape.PILL, Face.SPEAKING: Shape.PILL, Face.DONE: Shape.PILL, Face.STOPPED: Shape.PILL,
    Face.PAUSED: Shape.PILL, Face.ERROR: Shape.PILL,
    Face.ASKING: Shape.CARD,
}
if set(SHAPE_OF) != set(Face):
    raise TypeError(f"faces without a shape: {set(Face) - set(SHAPE_OF)}")
WRAPS = frozenset({Face.DONE, Face.ERROR, Face.ASKING})  # the faces whose words may take more than one line


class Button(enum.Flag):
    NONE = 0
    STOP = enum.auto()
    YES = enum.auto()
    NO = enum.auto()
    DETAILS = enum.auto()


@dataclass(frozen=True)
class Look:
    """Everything the view, the tray and the panel need, and nothing about pixels."""
    face: Face
    title: str  # tray status and the island's first words ("Clicking Send", "Stopped", "Waiting for you")
    detail: str = ""  # whitespace collapsed; the island shows up to MAX_LINES of it, the panel the whole text
    progress: tuple[int, int] | None = None  # (n, m) while acting, counting shown lines only
    count: int | None = None  # a standing order's actions
    level: float | None = None  # the mic's level while it is open, on every face
    speaking: bool = False  # Do It's voice plays (bars; Stop quiets it)
    buttons: Button = Button.NONE
    live_from: float | None = None  # Yes/No take clicks from this time (card.shown + WAKE_S)
    countdown: tuple[float, float] | None = None  # (shown, deadline) for the card's bar
    reviewing: bool = False  # the second look is on: the "Checking" mark
    checks_off: bool = False  # the striped "Checks off" mark, on every face while on
    phone: str = ""  # the phone's status line, on every face; the panel shows it
    heard: str = ""  # LISTENING: all the user has said so far (detail is its tail), so what is named reads right

    @property
    def shape(self) -> Shape:
        return SHAPE_OF[self.face]


HIDDEN = Look(Face.HIDDEN, "Idle")


# -------------------------------------------------------------------- fold
def hold(kind: Outcome, text: str) -> float:
    """How long an ending stays: a Done or an error longer the more there is to read, up to LINGER_MAX_S."""
    if kind not in (Outcome.DONE, Outcome.FAILED):
        return HOLD[kind]
    return HOLD[kind] + min(LINGER_MAX_S - LINGER_S, READ_WORD_S * max(0, len(text.split()) - READ_FREE_WORDS))


def _hovered(e: Ending | None, on: bool, at: float) -> Ending | None:
    """`e` with its countdown stopped (the pointer came) or started again from where it stood (it left)."""
    if e is None or e.kind not in (Outcome.DONE, Outcome.FAILED):
        return e
    if on:
        return replace(e, held=e.until - at) if e.held is None and e.until > at else e
    return replace(e, until=at + e.held, held=None) if e.held is not None else e


def _ended(m: IslandModel, kind: Outcome, text: str, at: float) -> IslandModel:
    e = _hovered(Ending(kind, text, at + hold(kind, text)), m.hovered, at)
    if kind in (Outcome.STOPPED, Outcome.PAUSED):
        return replace(m, work=None, halt=e, ending=None)
    halt = m.halt if m.halt and m.halt.kind is Outcome.STOPPED and m.halt.until > at else None  # Paused ends here
    return replace(m, work=None, halt=halt, ending=e)


def _facts(w: Work, f: IslandFacts) -> Work:
    plan = w.plan
    if f.steps:
        ran = min(f.ran, len(f.steps))
        plan = Plan(f.steps, max(ran, plan.ran) if plan is not None and plan.steps == f.steps else ran)
    return replace(w, plan=plan, reviewing=f.reviewing, order=f.order, ordered=f.ordered)


def reduce(m: IslandModel, n: News | IslandFacts | Tick | Hover | Dismiss, at: float) -> IslandModel:
    """The model after one item, posted at `at` (monotonic, stamped by the channel). Total: stale items return `m`
    itself. Pure."""
    w = m.work
    match n:
        case Requested(text, steering=True) if w is not None:
            return replace(m, work=replace(w, said="", asked=text))  # the words steer: keep the plan they cut
        case Requested(text, steering):
            return replace(m, work=Work(since=at, asked=text, live=steering and not text), halt=None, ending=None,
                           voice=replace(m.voice, partial=""))
        case Thinking() | Planned() | Said() | IslandFacts() if w is None:
            return m  # closed: stale
        case Thinking():
            return replace(m, work=replace(w, plan=None, reviewing=False, order=None, live=False))
        case Planned(steps):
            return replace(m, work=replace(w, plan=Plan(steps), reviewing=False, order=None, live=False))
        case IslandFacts():
            return replace(m, work=_facts(w, n))
        case Said(text):
            return replace(m, work=replace(w, said=text, live=False))
        case Finished(reply):
            return _ended(m, Outcome.DONE, reply, at)  # also with no open request: after do_it_stop Claude explains
        case Failed(reason):
            return _ended(m, Outcome.FAILED, reason, at)
        case Halted(stopped, by):
            return _ended(m, Outcome.STOPPED if stopped else Outcome.PAUSED, by, at)
        case Idle():
            return replace(m, work=None)  # an ending stays: Idle after a stop must not cut the hold
        case Voice():
            return replace(m, voice=n)
        case Speaking(on):
            return replace(m, speaking=on)
        case Asking(card):
            return replace(m, card=card)
        case ChecksOff(on):
            return replace(m, checks_off=on)
        case PhoneStatus(text):
            return replace(m, phone=text)
        case Tick():
            return replace(m, halt=m.halt if m.halt and m.halt.until > at else None,
                           ending=m.ending if m.ending and _up(m.ending, at) else None)
        case Hover(on):
            return replace(m, hovered=on, ending=_hovered(m.ending, on, at))
        case Dismiss():
            return replace(m, ending=None)
        case Cut() | Note() | You():
            return m  # panel only
        case _:
            assert_never(n)


def _up(e: Ending, now: float) -> bool:
    return e.held is not None or e.until > now


def one_line(text: str) -> str:
    return " ".join(text.split())


Measure = Callable[[str, float], int]  # how many lines `text` takes wrapped at `width` px, in its face's detail font


def lines(shown: Look, room: float, wide: float, measure: Measure) -> int:
    """How the island fits `shown.detail`: 0 when it is whole on the compact face's one line, `room` px; else the
    lines it takes in the expanded capsule, `wide` px, at most MAX_LINES (the view ellipsizes the last). Only an ending
    and a question expand: a running step changes faster than more of it could be read."""
    if shown.face not in WRAPS or measure(shown.detail, room) <= 1:
        return 0
    return min(MAX_LINES, measure(shown.detail, wide))


HEARD_CHARS = 48  # the most of what the user is saying the Listening line holds; the view cuts it from the front too


def tail(text: str, n: int = HEARD_CHARS) -> str:
    """The end of `text` on one line, at most `n` characters, from the start of a word: the words just said."""
    text = one_line(text)
    if len(text) <= n:
        return text
    cut = text[len(text) - n + 1:]
    _, space, rest = cut.partition(" ")
    return "…" + (rest if space and rest else cut)


def _step(plan: Plan) -> tuple[str, tuple[int, int] | None]:
    """The title for the line that runs now, in the tag's own present tense, and (n, m) over the shown lines."""
    shown = [i for i, s in enumerate(plan.steps) if s]
    if not shown:
        return "Working", None
    now = next((i for i in shown if i >= plan.ran), shown[-1])
    doing = now_doing(plan.steps[now])
    return (doing[0] if doing else plan.steps[now]), (shown.index(now) + 1, len(shown))


def look(m: IslandModel, now: float) -> Look:
    """What the island shows at `now`. The precedence, first match wins:

        card                                  -> ASKING   (Yes/No if answerable, No only while checking; + Stop)
        a stop or a pause, not expired        -> STOPPED / PAUSED
        voice.partial                         -> LISTENING (the user is talking: they come first; the tail of it)
        work.order is not None                -> ORDER    ("Clicking by itself", count)
        work.reviewing                        -> REVIEWING (current step; the view says "Checking")
        work.plan                             -> ACTING   (current step in present tense, n/m)
        work.live                             -> LISTENING (+ Stop: a Live session waiting on the user)
        work                                  -> THINKING (work.said, else the request's words, else nothing)
        ending DONE / FAILED, not expired     -> DONE / ERROR (ERROR has Details; held while hovered)
        speaking                              -> SPEAKING (QUIET_HINT)
        voice.open and voice.hands_free       -> DOT
        voice.open                            -> LISTENING (push-to-talk: level, no words yet)
        else                                  -> HIDDEN

    `speaking` is also a modifier on every face but a stop (bars + Stop). Stop shows exactly when something is
    stoppable: a card, open work, or speaking; never for a mic merely open."""
    w, v = m.work, m.voice
    level = v.level if v.open else None
    stop = Button.STOP if m.speaking else Button.NONE
    base = dict(level=level, speaking=m.speaking, checks_off=m.checks_off, phone=m.phone)
    if m.card is not None:
        c = m.card
        answers = (Button.NO | (Button.NONE if c.checking else Button.YES)) if c.answerable else Button.NONE
        return Look(Face.ASKING, "Waiting for you", one_line(c.text), buttons=answers | Button.STOP,
                    live_from=c.shown + WAKE_S, countdown=(c.shown, c.deadline), reviewing=c.checking, **base)
    if m.halt is not None and m.halt.until > now:
        if m.halt.kind is Outcome.STOPPED:
            return Look(Face.STOPPED, "Stopped", STOPPED_LINE, level=level, checks_off=m.checks_off, phone=m.phone)
        return Look(Face.PAUSED, "Paused", PAUSED_LINE, level=level, checks_off=m.checks_off, phone=m.phone)
    if v.partial:
        return Look(Face.LISTENING, "Listening", tail(v.partial), heard=v.partial,
                    buttons=stop | (Button.STOP if w else Button.NONE), **base)
    if w is not None:
        stop = Button.STOP
        if w.order is not None:
            doing = now_doing(w.ordered or (w.plan.steps[-1] if w.plan and w.plan.steps else ""))
            return Look(Face.ORDER, doing[0] if doing and doing[1] == "order" else "Working by itself",
                        one_line(w.said), count=w.order, buttons=stop, **base)
        if w.plan is not None:
            title, progress = _step(w.plan)
            face = Face.REVIEWING if w.reviewing else Face.ACTING
            return Look(face, title, "", progress=progress, buttons=stop,
                        reviewing=w.reviewing, **base)
        if w.live:
            return Look(Face.LISTENING, "Listening", buttons=stop, **base)
        return Look(Face.THINKING, "Thinking", one_line(w.said or w.asked), buttons=stop, **base)
    if m.ending is not None and _up(m.ending, now):
        if m.ending.kind is Outcome.DONE:
            return Look(Face.DONE, "Done", one_line(m.ending.text), buttons=stop, **base)
        return Look(Face.ERROR, "Something went wrong", one_line(m.ending.text), buttons=stop | Button.DETAILS, **base)
    if m.speaking:
        return Look(Face.SPEAKING, "Speaking", QUIET_HINT, buttons=Button.STOP, **base)
    if v.open:
        return Look(Face.DOT if v.hands_free else Face.LISTENING, "Listening", **base)
    return replace(HIDDEN, checks_off=m.checks_off, phone=m.phone)


def next_wake(m: IslandModel, now: float) -> float | None:
    """The next time `look` changes with no news: a stop, a pause or an ending expiring (not while the pointer holds
    it), or the card's buttons waking. None when nothing is due."""
    ending = m.ending and m.ending.held is None and m.ending.until
    times = [t for t in (m.halt and m.halt.until, ending, m.card and m.card.shown + WAKE_S) if t and t > now]
    return min(times, default=None)
