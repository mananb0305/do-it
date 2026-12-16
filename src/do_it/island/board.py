"""Where Do It's own surfaces physically are, for everyone who must stay out of their way: the one owner of that.

- The island's VIEW (linux/app/island.py) is the island's only writer: only it knows the spring's value now, whether
  the surface is mapped and where GTK says the pointer is. It publishes through a `BoardPen`, which only
  `IslandBoard.open()` makes. Every other surface of ours (the pointer tag) says where it is with `place(name, rect)`.
- Readers ask the board QUESTIONS, never for rects to do their own maths on:
    InputPort (act/port.py)             refusal(kind, at)          the agent never clicks, drags or scrolls the island
    Feed (capture/feed.py)              masked(capture_mono)       the model's frames and the reflex never see it
    UserInputMonitor (act/interrupt.py) user_on_island(agent_at)   hover and presses on the island are not a takeover
    Session.ours (effect detection)     ours(since_mono)           a change only in our own pixels is no change

Threads: publish() runs on the GTK thread; readers run on the host loop, the capture thread, the evdev thread. The
history is swapped in as ONE immutable tuple (an atomic attribute store under the GIL), so a reader never sees half an
update and never takes a lock.
"""
from __future__ import annotations

from dataclasses import dataclass

from .motion import Point, Rect

LAG_S = 0.12  # a frame grabbed at t may show the island as it was up to this long before (GTK frame + compositor +
#               PipeWire buffer age); the mask covers every bound live in [t - LAG_S, t]
KEEP_S = 0.5  # history kept; > LAG_S with room for a late capture thread
POINTER_KINDS = frozenset({"mouse_down", "mouse_drag", "scroll"})  # what can land on the island; moves and ups cannot
REFUSAL = ("that point is under Do It's own status island (the grey box at the bottom of your screenshots); it takes "
           "no input from you")


@dataclass(frozen=True)
class Footprint:
    t: float  # monotonic, when the view committed the frame this describes
    drawn: Rect | None  # the capsule on screen now = the input region; None: nothing drawn (hidden or unmapped)
    bound: Rect | None  # everywhere the capsule can be until it settles, padded for shadow: what is refused and masked
    hovered: bool  # GTK: the real pointer is inside the capsule's input region


NOTHING = Footprint(0.0, None, None, False)


class IslandBoard:
    def __init__(self) -> None:
        self._history: tuple[Footprint, ...] = (NOTHING,)
        self._placed: dict[str, tuple[float, float, float, float]] = {}  # swapped whole, like the history

    @classmethod
    def open(cls) -> tuple["IslandBoard", "BoardPen"]:
        """A board and its only pen. The board starts at NOTHING, which is also what readers see when there is no
        island at all (no layer-shell): every question then answers "not in the way"."""
        board = cls()
        return board, BoardPen(board)

    @property
    def now(self) -> Footprint:
        return self._history[-1]

    def refusal(self, kind: str, at: Point | None) -> str | None:
        """Why the agent may not post this pointer event, or None: presses, drags and scrolls inside the current bound.
        A backstop: the model never sees what is under the island, a small pill at the bottom centre while it works."""
        bound = self.now.bound
        if kind in POINTER_KINDS and at is not None and bound is not None and bound.contains(at):
            return REFUSAL
        return None

    def user_on_island(self, agent_at: Point | None) -> bool:
        """The user's own hand has the pointer on the island: GTK says hovered, AND the agent did not park it there.
        Without the second half, the agent's pointer crossing the island would hide a real takeover."""
        fp = self.now
        return fp.hovered and fp.bound is not None and not (agent_at is not None and fp.bound.contains(agent_at))

    def masked(self, capture_mono: float) -> tuple[Rect, ...]:
        """The rects to paint over in a frame grabbed at `capture_mono`: every bound live in
        [capture_mono - LAG_S, capture_mono]. Usually one rect, and the same one for as long as the island keeps its
        shape (a whole task), so ChangeGate and settle() see no change from the island."""
        history = self._history
        live = [fp for i, fp in enumerate(history)
                if fp.t <= capture_mono and (i + 1 == len(history) or history[i + 1].t > capture_mono - LAG_S)]
        if not live:  # a frame older than the whole history: the oldest bound is the best guess
            live = [history[0]]
        out: list[Rect] = []
        for fp in live:
            if fp.bound is not None and fp.bound not in out:
                out.append(fp.bound)
        return tuple(out)


    def place(self, name: str, rect: tuple[float, float, float, float] | None) -> None:
        """Another of our surfaces is at `rect` now (screen logical px, x y w h, with its shadow), or hidden: None."""
        placed = {k: v for k, v in self._placed.items() if k != name}
        self._placed = placed | ({name: rect} if rect else {})

    def ours(self, since_mono: float) -> list[tuple[float, float, float, float]]:
        """Every place our surfaces may be drawn from `since_mono` on, as (x, y, w, h): the island's bounds live then
        and since, and where the others are now."""
        rects = [*self.masked(since_mono), *(fp.bound for fp in self._history if fp.t > since_mono and fp.bound)]
        out = list(dict.fromkeys((r.x, r.y, r.w, r.h) for r in rects))
        return out + [r for r in self._placed.values() if r not in out]


class BoardPen:
    """The write end. Held by the view alone."""

    def __init__(self, board: IslandBoard) -> None:
        self._board = board

    def publish(self, fp: Footprint) -> None:
        """Called by the view after it set the input region for a frame, when bound, drawn or hovered changed. Keeps
        what a capture up to KEEP_S old may still need: every entry newer than that and the one live at its start."""
        history, cut = self._board._history, fp.t - KEEP_S
        ends = [h.t for h in history[1:]] + [fp.t]  # each entry is live until the next one
        self._board._history = (*(h for h, end in zip(history, ends) if end > cut), fp)
