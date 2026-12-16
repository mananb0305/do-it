from __future__ import annotations

import asyncio
import enum
import logging
import threading
import time
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Callable, Protocol, Sequence

from ..clock import SessionClock
from ..commands import Command
from ..control import REFUSALS, TALKING, Authority, Grant, Interrupt, Lease, Phase, Refused, Release
from ..types import Frame
from .borrow import PATIENCE_S, Borrow, Loan
from .events import HeldState, OSEvent, plan_events, release_all
from .glide import LONGEST_S, Glide, Point, showing
from .mapping import Mapping

if TYPE_CHECKING:
    from ..safety.safeguard import Allowed

log = logging.getLogger(__name__)

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}
POINTER_KINDS = {"mouse_move", "mouse_down", "mouse_up", "mouse_drag", "scroll"}
SLICE_S = 0.01
HOVER_S = 0.015  # let the target see hover before the press

Guard = Callable[[OSEvent, "tuple[float, float] | None", "list[str]"], "str | None"]


# Command -> OS events (act/events.py plan_events is the laptop's; a phone port plans touches with its own).
Planner = Callable[[Command, "Mapping | None", HeldState, int], "list[OSEvent]"]

# An extra rule for one lease's events, judged on the desk the guard read for the same event (None: no guard).
Scope = Callable[[OSEvent, "tuple[float, float] | None", "list[str]", object], "str | None"]


class Backend(Protocol):
    name: str
    mod_hold_ms: int
    gate: Callable[[], None]

    def ensure_open(self) -> None: ...

    def post(self, e: OSEvent) -> None: ...

    def release_all(self) -> None: ...


class Revoked(Exception):
    pass


class InputRefused(Exception):
    pass


class Writer(enum.Enum):
    RELEASE = "release"


@dataclass
class ExecResult:
    command: Command | None
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None
    post_times: list[float] = field(default_factory=list)
    injected: bool = False
    error: str | None = None
    note: str = ""  # what happened, for the model, when there are no events to say it
    pressed: bool = False  # pressed through the app's accessibility (InputPort.pressed): the pointer never moved


CUT = "the user said something: the rest of this batch was cut, read what they said before going on"


def revoked(lease: Lease) -> str:
    s = lease.owner.state
    if s.cut_epoch == lease.epoch:
        return CUT
    if s.phase is Phase.STOPPED and s.cause:
        return f"stopped with {s.cause.source.value}"
    if s.phase is Phase.PAUSED and s.cause and s.cause.interrupt is Interrupt.TALK_PRESS:
        return TALKING
    if s.phase is Phase.CONFIRMING:
        return REFUSALS[Phase.CONFIRMING]
    if s.phase is Phase.PAUSED:
        return "the user took over"
    return "the hands were taken back"


class InputPort:
    def __init__(self, backend: Backend, guard: Guard | None = None, clock: SessionClock | None = None,
                 live: bool = True, planner: Planner = plan_events):
        self.lock = threading.Lock()
        self.planner = planner
        self.clock = clock or SessionClock()
        self.held = HeldState()
        self.at: tuple[float, float] | None = None
        self.pressed_at: tuple[float, float] | None = None
        self.last_post_mono: float | None = None
        self.focused: Callable[[], object] | None = None  # () -> the window with the keyboard (a Where); None: unknown
        self._writing: Lease | Writer | None = None
        self._writer: int | None = None
        self.island = None  # Do It's IslandBoard, set by the session in the app: its island takes no input from the agent
        # Set by the session where it can read the real pointer (Hyprland): each pointer act borrows the user's pointer
        # and puts it back (act/borrow.py). None: the acts move the pointer and leave it there.
        self.hand: Borrow | None = None
        self.loan: Loan | None = None
        # What Do It's drawn cursor shows, read by the GTK thread: each swapped whole, never changed in place.
        self.glide: Glide | None = None  # where the cursor is going (act/glide.py)
        self.pointed_mono: float | None = None  # the last pointer event posted
        self.press: tuple[float, Point] | None = None  # the last press (time.monotonic(), where), for its ripple
        # The cursor's layer, woken as the cursor sets off (it never waits); None where no cursor is drawn (no app):
        # then a pointer act waits for nothing but the user's hand.
        self.aimed: Callable[[], None] | None = None
        self.use(backend, guard, live)

    def use(self, backend: Backend, guard: Guard | None = None, live: bool = True) -> None:
        self.backend, self.guard, self.live = backend, guard, live
        backend.gate = self.check

    def check(self) -> Lease | Writer:
        """A backend's gate before each write: raises Revoked once the lease being written under has ended. Returns
        it, so a backend that sends later (the phone's adb hands) can check it again then."""
        w = self._writing
        if w is Writer.RELEASE:
            return w
        if w is None:
            raise RuntimeError("an input write outside InputPort")
        if not w.alive:
            raise Revoked(revoked(w))
        self.last_post_mono = time.monotonic()
        return w

    def emit(self, allowed: Allowed, e: OSEvent, scope: Scope | None = None) -> float:
        """Post one event if the lease behind `allowed` is alive and the event is inside what was cleared."""
        if (lease := allowed.lease) is None:
            raise InputRefused("this clearance is not tied to a lease")
        if not lease.alive:
            raise Revoked(revoked(lease))
        self.backend.ensure_open()
        at = (e.x, e.y) if e.x is not None else self.at
        if why := allowed.refusal(e, at) or self._wrong_window(allowed, e) or self._refusal(e, at, scope):
            raise InputRefused(why)
        with self.lock:
            self._writing, self._writer = lease, threading.get_ident()
            try:
                self.check()
                self.backend.post(self._lend(e, at) if e.kind in POINTER_KINDS and self.hand and self.live else e)
            finally:
                self._writing = self._writer = None
            self._track(e, at)
            return self.last_post_mono

    def _lend(self, e: OSEvent, at: Point | None) -> OSEvent:
        """Borrow the user's pointer for `e`, unless Do It has it already. A button with no place of its own (hold or
        release mouse) goes where Do It's cursor is, not where the user's pointer is. Lock held."""
        if self.loan is not None and self.loan.kept and self.hand.taken_back(self.loan):
            self.loan = None  # they moved it off a hover: theirs now, nothing to put back
        if self.loan is None:
            self.loan = self.hand.take()
        return replace(e, x=at[0], y=at[1]) if e.x is None and at is not None else e

    def aim(self, to: Point, fast: bool = False, longest: float | None = None) -> float:
        """Start the drawn cursor toward `to` from where it is drawn now, or from the user's own pointer when it is not
        showing. When it arrives (time.monotonic())."""
        now, g = time.monotonic(), self.glide
        if g is not None and showing(g, self.pointed_mono, now):
            start = g.at(now)
        else:
            start = (self.hand.peek() if self.hand else None) or self.at or to
        self.glide = Glide.to(start, to, now, fast, longest or LONGEST_S)
        if self.aimed is not None:
            self.aimed()
        return self.glide.end

    def wait_s(self, start: float, arrive: float, patience: float = PATIENCE_S) -> float:
        """How much longer a pointer act that began at `start` waits: for its cursor to arrive, and for the user's
        pointer to be still (borrow.py)."""
        if self.hand is None or self.loan is not None and not self.hand.taken_back(self.loan):
            return max(0.0, arrive - time.monotonic())
        return self.hand.wait_s(start, arrive, patience)

    def give_back(self) -> None:
        """Put the user's pointer back where they left it, if Do It has it. Any thread but the one writing."""
        if self.loan is None or self._writer == threading.get_ident():
            return
        with self.lock:
            self._writing = Writer.RELEASE
            try:
                self._give_back()
            finally:
                self._writing = None

    def _give_back(self) -> None:
        """Lock held, writing as RELEASE."""
        loan, self.loan = self.loan, None
        if loan is None or self.hand is None or (home := self.hand.home(loan, self.at)) is None:
            return
        try:
            self.hand.put_back(lambda: self.backend.post(OSEvent("mouse_move", *home)))
        except Exception:
            pass  # a backend that died cannot move the pointer anyway

    def refusal(self, allowed: Allowed, e: OSEvent, scope: Scope | None = None) -> str | None:
        """Why `emit` would refuse `e` now, without emitting it."""
        at = (e.x, e.y) if e.x is not None else self.at
        return allowed.refusal(e, at) or self._wrong_window(allowed, e) or self._refusal(e, at, scope)

    def _wrong_window(self, allowed: Allowed, e: OSEvent) -> str | None:
        """Keys and text go to the window that was judged. A release always gets through, so nothing stays held."""
        if allowed.window is None or e.kind not in ("key_down", "unicode") or self.focused is None:
            return None
        try:
            return allowed.window_refusal(self.focused())
        except Exception as exc:
            return f"cannot tell which window has the keyboard ({exc})"

    def _refusal(self, e: OSEvent, at, scope: Scope | None) -> str | None:
        if self.island is not None and (why := self.island.refusal(e.kind, at)):
            return why  # before the window guard: the model reads the island's reason
        mods = list(self.held.modifiers)
        if self.guard is None:
            return scope(e, at, mods, None) if scope else None
        return self.guard(e, at, mods, scope) if scope else self.guard(e, at, mods)

    def _track(self, e: OSEvent, at) -> None:
        self.at = at
        if e.kind in POINTER_KINDS and at is not None:
            now = self.pointed_mono = time.monotonic()
            g = self.glide
            if g is None or g.b != at:  # an act that did not aim (a drag's steps): a short glide keeps up with it
                self.glide = Glide.to(g.at(now) if g else at, at, now, fast=True)
        if e.kind == "key_down" and e.key not in self.held.keys:
            self.held.keys.append(e.key)
        elif e.kind == "key_up" and e.key in self.held.keys:
            self.held.keys.remove(e.key)
        elif e.kind == "mouse_down":
            self.held.button, self.pressed_at = e.button, at
            self.press = (time.monotonic(), at)
        elif e.kind == "mouse_up":
            self.held.button = self.pressed_at = None

    async def _pause(self, lease: Lease, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            await asyncio.sleep(min(SLICE_S, left))
            if not lease.alive:
                raise Revoked(revoked(lease))

    async def perform(self, allowed: Allowed, events: Sequence[OSEvent], res: ExecResult,
                      keep: bool = False) -> ExecResult:
        """Post `events`. A pointer act first glides the drawn cursor to its target and borrows the user's pointer when
        it arrives; it puts the pointer back at the end unless `keep` (a hover, a held button)."""
        if allowed is None or (lease := allowed.lease) is None:
            res.error = "refused: nothing cleared this act for a lease"
            return res
        prev = None
        try:
            if self.live and (to := self._target(events)) is not None:
                start, arrive = time.monotonic(), self.aim(to)
                arrive = arrive if self.aimed is not None else start
                while (left := self.wait_s(start, arrive)) > 0:
                    await self._pause(lease, min(left, SLICE_S))
            for ev in events:
                if ev.kind == "sleep":
                    await self._pause(lease, ev.ms / 1000.0)
                    continue
                if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                    await self._pause(lease, HOVER_S)
                res.post_times.append(self.clock.from_mono(self.emit(allowed, ev)))
                prev = ev
        except Revoked as exc:
            res.error = str(exc)
        except InputRefused as exc:
            res.error = f"refused: {exc}"
        except BaseException:
            self.release_held()
            raise
        if res.error:
            self.release_held()
        elif self.loan is not None:
            if keep or self.held.button is not None:
                self.loan.kept = True
            else:
                self.give_back()
        return res

    async def pressed(self, allowed: Allowed, cmd: Command, frame: Frame | None,
                      press: Callable[[float, float], object]) -> ExecResult | None:
        """A plain left click pressed by `press(x, y)` (linux/atspi.py press_at) with the user's pointer left alone: Do
        It's cursor glides there and ripples as for a click. None when it was not pressed, and the click goes with the
        pointer as before: `press` was unsure, or a key or button is held, a hover kept the pointer, or the pointer's
        click would be refused (it then says why). A press the app did not answer may have pressed: it is not sent
        again."""
        if not self.live or frame is None or self.loan is not None or self.held.keys or self.held.button:
            return None
        res = ExecResult(cmd)
        try:
            events = self.planner(cmd, Mapping.for_frame(frame), deepcopy(self.held), self.backend.mod_hold_ms)
        except Exception:
            return None
        if any(self.refusal(allowed, e) for e in events):
            return None
        to = (events[0].x, events[0].y)
        lease = allowed.lease
        try:
            arrive = self.aim(to)
            await self._pause(lease, max(0.0, arrive - time.monotonic()) if self.aimed is not None else 0.0)
            if not lease.alive:
                raise Revoked(revoked(lease))
        except Revoked as exc:
            res.error = str(exc)
            return res
        done = await asyncio.to_thread(press, *to)
        if done is None:
            return None
        now = self.pointed_mono = time.monotonic()
        self.at, self.press = to, (now, to)
        log.info('atspi press %s "%s" in %.1f ms%s', done.role, done.name, done.lookup_ms,
                 "" if done.answered else ", no answer in time")
        res.post_times, res.pressed, res.injected = [self.clock.from_mono(now)], True, True
        res.posted_t = self.clock.now()
        return res

    def _target(self, events: Sequence[OSEvent]) -> Point | None:
        """Where the first pointer event of an act lands: its place, or Do It's cursor for a button with none."""
        e = next((e for e in events if e.kind in POINTER_KINDS), None)
        if e is None:
            return None
        return (e.x, e.y) if e.x is not None else self.at

    async def execute(self, allowed: Allowed | None, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in INPUT_VERBS:
            try:
                mapping = Mapping.for_frame(frame) if frame is not None else None
                res.events = self.planner(cmd, mapping, deepcopy(self.held), self.backend.mod_hold_ms)
            except Exception as exc:
                res.error = str(exc)
                return res
            await self.perform(allowed, res.events, res, keep=cmd.verb == "move")
            if res.error and cmd.verb == "type":
                typed = "".join(e.text[: e.typed] for e in res.events if e.kind == "unicode")
                res.error += f"; {len(typed)} of {len(cmd.args['text'])} typed, up to {typed[-20:]!r}"
            res.injected = self.live and res.error is None
        res.posted_t = self.clock.now()
        return res

    def release_held(self, put_back: bool = False) -> list[OSEvent]:
        if self._writer == threading.get_ident():
            return []
        with self.lock:
            self._writing = Writer.RELEASE
            try:
                evs = release_all(self.held)
                for e in evs:
                    if e.kind == "mouse_up" and put_back and self.pressed_at:
                        e.x, e.y = self.pressed_at
                    try:
                        self.backend.post(e)
                    except Exception:
                        pass
                try:
                    self.backend.release_all()
                except Exception:
                    pass
                self._give_back()
            finally:
                self._writing = None
            self.pressed_at = None
            return evs


class Granted:
    def __init__(self, port: InputPort, authority: Authority, lease: Lease | None = None):
        self.port, self.authority, self.lease = port, authority, lease

    @property
    def held(self) -> HeldState:
        return self.port.held

    def release_all(self) -> list[OSEvent]:
        """Let go of everything held. A button goes up where it went down: a drag nobody let go of is not dropped."""
        return self.port.release_held(put_back=True)

    async def execute(self, cmd: Command, frame: Frame | None, allowed: Allowed | None = None,
                      press: Callable[[float, float], object] | None = None) -> ExecResult:
        """`press`: a plain left click is first pressed with it, without the pointer (InputPort.pressed)."""
        if cmd.verb not in INPUT_VERBS:
            return await self.port.execute(None, cmd, frame)
        if allowed is None:
            return ExecResult(cmd, error="refused: the safeguard did not clear this act")
        if self.lease is not None:
            return await self._execute(allowed.under(self.lease), cmd, frame, press)
        lease = self.authority.post(Grant()).lease
        if isinstance(lease, Refused):
            return ExecResult(cmd, error=f"refused: {lease.reason}")
        try:
            return await self._execute(allowed.under(lease), cmd, frame, press)
        finally:
            self.authority.post(Release(lease.epoch))

    async def _execute(self, allowed: Allowed, cmd: Command, frame: Frame | None, press) -> ExecResult:
        if press is not None and (res := await self.port.pressed(allowed, cmd, frame, press)) is not None:
            return res
        return await self.port.execute(allowed, cmd, frame)
