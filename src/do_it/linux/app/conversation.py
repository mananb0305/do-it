"""What the panel shows, with no GTK: the runner's events folded into turns, and the words for what Do It is doing.

A turn is one request and everything that followed it: what Do It said, the steps it took (grouped, in the order
they happened) and how it ended. A turn is open until it ends in an outcome or a status of Idle. Events that arrive
with no open turn (a Live session talks without being asked, a mic fails) open one of their own.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ...island import Face, Look
from .state import APP_NAME

LOG_PATH = "~/.do-it/app.log"
DEFAULT_NEXT = f"Try again. {LOG_PATH} has the details."
# Lower-case fragment of the error -> what to do next. "" when the error already says it.
NEXT_STEPS = (
    ("needs a gemini api key", ""),
    ("is not installed", ""),
    ("no recorder found", ""),
    ("rate limit", ""),
    ("rejected the api key", f"Check that key where {APP_NAME} starts from, then try again."),
    ("could not load the speech model", "Connect to the internet once so it can download, then try again."),
    ("could not reach", "Check your connection, then try again."),
    ("did not answer", "Check your connection, then try again."),
    ("could not start claude code", "Check that `claude` runs in a terminal, then try again."),
    ("stopped unexpectedly", "Try again. If it keeps happening, check that `claude` runs in a terminal."),
)
NEEDS_KEY = "needs a gemini api key"

MAX_TURNS = 100  # what a day of use keeps on screen; older turns are gone from the panel
WORDS = {"Done": "Done", "Error": "Something went wrong"}


@dataclass(frozen=True)
class You:
    text: str
    fix: bool = False  # said while the request was working: the path forks here


@dataclass(frozen=True)
class Said:
    text: str


@dataclass
class Steps:
    lines: list[str]
    cut: list[str] = field(default_factory=list)  # lines of the last batch that the user's words cut, never run


@dataclass(frozen=True)
class Redirect:
    """Where the user's words came in: after `after` steps of the batch ran, and `cut` of it did not."""
    after: int
    cut: int


@dataclass(frozen=True)
class Outcome:
    kind: str  # done, error, stopped
    text: str
    next_step: str = ""
    opens_settings: bool = False


@dataclass
class Turn:
    blocks: list[You | Said | Steps | Redirect] = field(default_factory=list)
    outcome: Outcome | None = None
    ended: bool = False
    note: str = ""  # something to know about the turn that is not part of it, such as that it could not be read aloud


_CUT = re.compile(r"Ran: (.*?)\. Cut: (.*?)\.?$", re.DOTALL)


def cut_lines(note: str) -> tuple[list[str], list[str]]:
    """The lines that ran and the lines that were cut, from "Ran: a; b. Cut: c; d."; two empty lists for anything
    else. "nothing" is no line."""
    m = _CUT.match(note.strip())
    if not m:
        return [], []
    return tuple([x.strip() for x in part.split(";") if x.strip() and x.strip() != "nothing"] for part in m.groups())


def explain(text: str) -> Outcome:
    """An error with what to do about it."""
    lower = text.lower()
    hint = next((hint for fragment, hint in NEXT_STEPS if fragment in lower), DEFAULT_NEXT)
    return Outcome("error", text, hint, opens_settings=NEEDS_KEY in lower)


def spoken_error(text: str) -> str:
    """An error as it is read aloud: what the panel says and what to do, when Do It knows the error. Else only that
    something went wrong, not a recorder's output or an exit code."""
    outcome = explain(text)
    if outcome.next_step == DEFAULT_NEXT:
        return "Something went wrong. Try again."
    said = re.sub(r" *[(]exit -?[0-9]+[)]", "", text).strip()
    return f"{said}{'' if said[-1:] in '.?!' else '.'} {outcome.next_step}".strip()


class Conversation:
    def __init__(self) -> None:
        self.turns: list[Turn] = []

    @property
    def open(self) -> Turn | None:
        return self.turns[-1] if self.turns and not self.turns[-1].ended else None

    @property
    def stopped(self) -> bool:
        """The last thing that happened was a stop."""
        return bool(self.turns) and self.turns[-1].outcome is not None and self.turns[-1].outcome.kind == "stopped"

    def record(self, kind: str, text: str) -> Turn | None:
        """Fold one event in. The turn it changed, or None when it changes nothing the panel shows."""
        text = text.strip()
        if kind == "status":
            return self._status(text)
        if kind == "you":
            return self._add(You(text, fix=self._working())) if text else None
        if kind == "cut":
            return self._cut(text)
        if kind == "say":
            return self._add(Said(text)) if text and self._wanted() else None
        if kind == "step":
            return self._step(text) if text and self._wanted() else None
        if kind == "note":
            last = self.turns[-1] if self.turns else None
            if last is None or last.note or not text:
                return None
            last.note = text
            return last
        if kind == "turn_end":
            return self._status("idle")
        if kind in ("done", "error"):
            return self._end(Outcome("done", text or "Done") if kind == "done" else explain(text))
        return None

    def _working(self) -> bool:
        """The request is open and has taken a step: whatever the user says now is a correction."""
        return self.open is not None and any(isinstance(b, Steps) for b in self.open.blocks)

    def _cut(self, note: str) -> Turn | None:
        """The user's words cut a batch short. The batch's line becomes the steps that ran, the rest stay beside them,
        struck; a note says where the path forked."""
        turn = self.open
        if turn is None or not turn.blocks or not isinstance(turn.blocks[-1], You) or not turn.blocks[-1].fix:
            return None
        ran, cut = cut_lines(note)
        before = next((b for b in reversed(turn.blocks[:-1]) if isinstance(b, Steps)), None)
        if before is not None and before.lines and (ran or cut):
            before.lines[-1:] = ran
            before.cut = cut
        turn.blocks.append(Redirect(len(ran), len(cut)))
        return turn

    def _wanted(self) -> bool:
        """Words and steps with no turn open are a Live session talking unasked, unless the last thing was a stop or
        an error: then they are stragglers from the task that was cut off, and belong to no request."""
        last = self.turns[-1] if self.turns else None
        return self.open is not None or last is None or last.outcome is None or last.outcome.kind == "done"

    def _turn(self) -> Turn:
        if self.open is None:
            self.turns.append(Turn())
            del self.turns[:-MAX_TURNS]
        return self.turns[-1]

    def _add(self, block: You | Said | Redirect) -> Turn:
        turn = self._turn()
        turn.blocks.append(block)
        return turn

    def _step(self, text: str) -> Turn:
        turn = self._turn()
        if turn.blocks and isinstance(turn.blocks[-1], Steps):
            turn.blocks[-1].lines.append(text)
        else:
            turn.blocks.append(Steps([text]))
        return turn

    def _end(self, outcome: Outcome | None) -> Turn:
        turn = self._turn()
        turn.outcome, turn.ended = outcome, True
        return turn

    def _status(self, text: str) -> Turn | None:
        turn = self.open
        if turn is None:
            return None
        if text == "Stopped":
            return self._end(Outcome("stopped", "Stopped"))
        if text.lower() == "idle":
            turn.ended = True
            return turn
        return None


@dataclass(frozen=True)
class Status:
    word: str
    detail: str
    kind: str  # idle, listening, working, asking, done, error, stopped
    stoppable: bool


def status_of(look: Look, conversation: Conversation, always_listening: bool = False) -> Status:
    """The panel's one line of state, from the island's look. Stop shows exactly when there is something to stop."""
    match look.face:
        case Face.ASKING:
            return Status("Waiting for you", look.detail, "asking", True)
        case Face.THINKING:
            return Status("Thinking", "", "working", True)
        case Face.ACTING | Face.REVIEWING | Face.ORDER:
            return Status("Working", look.title, "working", True)
        case Face.DONE:
            return Status("Done", "", "done", False)
        case Face.ERROR:
            return Status(WORDS["Error"], "", "error", False)
        case Face.STOPPED | Face.PAUSED:
            return Status(look.title, "", "stopped", False)
        case Face.SPEAKING:
            return Status("Speaking", "", "listening", True)
        case Face.LISTENING if look.buttons:
            return Status("Listening", "", "listening", True)
        case Face.LISTENING | Face.DOT:
            return Status("Listening", "Mic on", "listening", False)
    if conversation.stopped:
        return Status("Stopped", "", "stopped", False)
    return Status("Ready", "Mic muted" if always_listening else "", "idle", False)
