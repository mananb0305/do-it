"""Do It borrows the user's real pointer for the instant of each pointer act and puts it back where they left it.

Wayland has one seat pointer, so Do It cannot click without moving it. The user watches Do It's own drawn cursor
glide to the target instead (act/glide.py), and when it arrives the port (act/port.py):
  1. waits for the user's pointer to have been still STILL_S, because their motion between Do It's move and its
     press would push the press off target; it waits `patience` at most, then goes ahead anyway;
  2. remembers where the pointer is (`where`: on Hyprland its cursorpos, about 0.04 ms over its socket);
  3. moves it to the target and acts, then
  4. puts it back where the user left it, plus whatever they moved it meanwhile, and gives the keyboard back to the
     window the act left it on where the desktop moves the keyboard with the pointer (`focus`, Hyprland's
     follow_mouse).
Steps 2 to 4 add well under a millisecond. A loan is KEPT across acts while Do It holds a mouse button (a drag in
steps) and after a hover (`move`), which need the pointer to stay; the next act's end, a stop, a takeover or the end of
the request puts it back. The user moving their pointer away from a hover takes it back for good: nothing is put back.

Our own moves never reach the user-input monitor (evdev reads kernel devices only, XRecord skips our injections), so
neither the borrow nor the warp back is ever taken for the user's hand.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .glide import Point

log = logging.getLogger(__name__)

STILL_S = 0.08  # the user's pointer has been still this long: it is safe to borrow
PATIENCE_S = 0.6  # the longest an act waits for that


class Focus(Protocol):
    """Where the pointer takes the keyboard with it: before() names the window with the keyboard once the compositor
    has handled what was posted so far; after(was) gives it back to `was` if the warp home took it."""

    def before(self) -> str: ...

    def after(self, was: str) -> None: ...


@dataclass
class Loan:
    home: Point  # where the user left their pointer
    taken: float  # time.monotonic()
    kept: bool = False  # it outlives its act: a held button or a hover


class Borrow:
    """`where()`: the real pointer, in screen logical pixels. `moved_at()`: when the user last moved or scrolled
    (time.monotonic(), None: never). Neither is called on the GTK thread."""

    def __init__(self, where: Callable[[], Point], moved_at: Callable[[], float | None], focus: Focus | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.where, self.moved_at, self.focus, self.clock = where, moved_at, focus, clock

    def wait_s(self, start: float, arrive: float, patience: float = PATIENCE_S) -> float:
        """How much longer an act that began at `start` waits: until its cursor arrives at `arrive`, and until the
        user's pointer has been still STILL_S, but for that never past `start` + `patience`."""
        now, moved = self.clock(), self.moved_at()
        settle = 0.0 if moved is None else moved + STILL_S - now
        return max(0.0, arrive - now, min(settle, start + patience - now))

    def peek(self) -> Point | None:
        try:
            return self.where()
        except Exception:
            return None

    def take(self) -> Loan | None:
        """None when the pointer cannot be read: the act goes ahead and leaves it where it ends, as before borrowing."""
        home = self.peek()
        if home is None:
            log.info("cannot read where the pointer is: this act keeps it")
            return None
        return Loan(home, self.clock())

    def taken_back(self, loan: Loan) -> bool:
        """The user moved their pointer since it was lent."""
        moved = self.moved_at()
        return moved is not None and moved > loan.taken

    def home(self, loan: Loan, parked: Point | None) -> Point | None:
        """Where the user's pointer goes back to: where they left it, plus however far they moved it while it was lent
        (from `parked`, where Do It left it); None when they took a kept loan back."""
        if not self.taken_back(loan):
            return loan.home
        if loan.kept:
            return None
        now = self.peek()
        if now is None or parked is None:
            return loan.home
        return loan.home[0] + now[0] - parked[0], loan.home[1] + now[1] - parked[1]

    def put_back(self, warp: Callable[[], None]) -> None:
        """Post the warp home; the keyboard stays with the window the act left it on. The warp goes out whatever the
        desktop says about the keyboard."""
        was = ""
        if self.focus is not None:
            try:
                was = self.focus.before()
            except Exception as exc:
                log.info("cannot tell which window has the keyboard: %s", exc)
        warp()
        if was:
            try:
                self.focus.after(was)
            except Exception as exc:
                log.info("cannot give the keyboard back to %s: %s", was, exc)
