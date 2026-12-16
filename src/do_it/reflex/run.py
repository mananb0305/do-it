from __future__ import annotations

import queue
import threading
import time
import uuid
from statistics import median
from typing import TYPE_CHECKING

import numpy as np

from ..act.events import HeldState, OSEvent, plan_events
from ..act.mapping import Mapping
from ..act.port import HOVER_S, SLICE_S, InputPort, InputRefused, Revoked, Scope, revoked
from ..capture.feed import Feed, RawFrame
from ..clock import ms, stamp
from ..commands import Command
from ..control import Release
from ..types import Frame
from . import TUNING, Box, Order, heard, judged, see

if TYPE_CHECKING:
    from ..safety.safeguard import Allowed


class Ended(Exception):
    pass


def _overlap(a: Box, b: Box) -> bool:
    (ax, ay, aw, ah), (bx, by, bw, bh) = a, b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


class Running:
    """Holds the lease it was started with and gives it back when it ends. An interrupt revokes the lease, and
    InputPort refuses every event from then on."""

    def __init__(self, order: Order, look: see.Look | None, example: Frame, feed: Feed, port: InputPort,
                 allowed: Allowed, scope: Scope | None = None, judge: judged.Ask | None = None):
        self.order, self.look, self.feed, self.port, self.scope = order, look, feed, port, scope
        self.allowed, self.lease = allowed, allowed.lease
        self.judge = judge
        self.calls = 0
        self._asking: list[judged.Sent] = []
        self.id = "r_" + uuid.uuid4().hex[:TUNING.id_chars]
        self.size = (example.width, example.height)
        self.mapping = Mapping.for_frame(example)
        self.ended: str | None = None
        self.crowded = False
        self.actions = 0
        self.let_go = 0
        self.reactions: list[float] = []
        self.last_action_mono: float | None = None
        self.armed_mono = float("inf")  # until start(): no words are old enough to be for this order
        self.words = heard.vocabulary(order.keys) if order.heard else {}
        self.said: queue.SimpleQueue = queue.SimpleQueue()
        self.pressed: list[str] = []
        self._lock = threading.Lock()  # what hear() decides and what the order's thread does next never interleave
        self._owed = 0  # keys taken and not yet pressed
        self._end: str | None = None  # "over" (time, count, refusal), "cancelled" (by us), "stopped" (from outside)
        self._cancelled: str | None = None
        self._over = threading.Event()

    def start(self) -> "Running":
        self.armed_mono = time.monotonic()
        self.deadline = self.armed_mono + self.order.seconds
        stamp("reflex_armed", order=self.id, line=self.order.line, frame_seq=self.order.frame_seq,
              armed_mono=self.armed_mono, asked_mono=self.lease.owner.state.asked_mono)
        threading.Thread(target=self._run, name="do-it-reflex", daemon=True).start()
        return self

    def wait(self, timeout: float) -> bool:
        return self._over.wait(timeout)

    def cancel(self, why: str) -> None:
        if self.lease.alive:
            self._cancelled = why
            self.lease.owner.post(Release(self.lease.epoch))
            self.port.release_held()
            self.said.put(None)

    @property
    def listening(self) -> bool:
        return self.order.heard and self.lease.alive

    def hear(self, text: str, began: float, language: str = "en", tell=None) -> bool:
        """One finished piece of the user's speech, begun at `began`, in `language` (a speech language setting).
        True: the words are dealt with, pressed or ignored or dropped, and nobody else may act on them. False: they
        are for the model; a word that ends the order has ended it. `tell(text)` is told what was done, from the
        order's thread for a key and from this one for a word it did not catch."""
        verdict = heard.understand(text, self.words, language)
        with self._lock:
            if not self.order.heard:
                return False
            if not self._open():
                return self._dropped(began)
            if began < self.armed_mono:
                return False
            if verdict.kind == "end":
                self._end = "cancelled"
            elif verdict.kind == "press":
                if len(verdict.keys) > self.order.times - self.actions - self._owed:
                    return False
                self._owed += len(verdict.keys)
                self.said.put((verdict.keys, time.monotonic(), tell))
        if verdict.kind == "end":
            self.cancel("the user said something: read it before going on")
            return False
        if tell:
            for word in verdict.misses:
                tell(f"Didn't catch '{word}'")
        return True

    def _open(self) -> bool:
        return (self._end is None and self.lease.alive and time.monotonic() < self.deadline
                and self.actions + self._owed < self.order.times)

    def _dropped(self, began: float) -> bool:
        """The order is not taking words. They are the model's, except words from before a stop that came from
        outside: a stop drops what was said before it."""
        if self.lease.alive or self._end in ("over", "cancelled") or self._cancelled:
            return False
        s = self.lease.owner.state
        return began < max(s.stopped_mono, s.paused_mono)

    def report(self) -> dict:
        ran = (self.ended_mono if self.ended else time.monotonic()) - self.armed_mono
        return {"order": self.order.line, "state": "ended" if self.ended else "running", "ended": self.ended,
                "seconds": round(ran, 1), "actions": self.actions, "let_go": self.let_go,
                "reaction_ms": ms(0, median(self.reactions)) if self.reactions else None,
                **({"last_pressed": self.pressed[-TUNING.reported_keys:]} if self.order.heard else {}),
                **({"questions": self.calls} if self.order.judged else {})}

    def _run(self) -> None:
        why, end = "error: it stopped without a reason", "over"
        try:
            if self.order.heard:
                self._press_when_heard()
            elif self.order.judged:
                self._press_when_judged()
            elif self.order.keys:
                self._press_when_settled()
            else:
                self._click_each_new_one()
        except Ended as exc:
            why = str(exc)
        except Revoked:
            why = self._cancelled or revoked(self.lease)
            end = "cancelled" if self._cancelled else "stopped"
        except InputRefused as exc:
            why = f"refused: {exc}"
        except Exception as exc:
            why = f"error: {type(exc).__name__}: {exc}"
        finally:
            self.port.give_back()
            for sent in self._asking:
                sent.future.cancel()
            with self._lock:
                self._end = self._end or end
            self.ended_mono = time.monotonic()
            try:
                self.lease.owner.post(Release(self.lease.epoch))
                stamp("reflex_done", order=self.id, ended=why, ended_mono=self.ended_mono, actions=self.actions,
                      let_go=self.let_go)
            finally:
                self.ended = why
                self._over.set()

    def _check(self) -> None:
        if not self.lease.alive:
            raise Revoked(revoked(self.lease))
        if time.monotonic() >= self.deadline:
            raise Ended("the time is up")

    def _pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self._check()
            time.sleep(min(SLICE_S, left))
        self._check()

    def _next(self, seq: int) -> tuple[RawFrame, np.ndarray] | None:
        self._check()
        f = self.feed.wait_newer(seq, SLICE_S)
        if f is None:
            return None
        if (f.width, f.height) != self.size:
            raise Ended("the screen changed size")
        return f, see.pixels(f)

    def _find(self, px: np.ndarray) -> list[Box]:
        try:
            self.crowded = False
            return see.find(self.look, px, self.order.within)
        except see.TooMany:
            self.crowded = True
            return []

    def _click_each_new_one(self) -> None:
        seq, before = 0, None
        clicked: list[tuple[Box, float]] = []
        clicks_remove = False
        last_post, idle_since = self.armed_mono, self.armed_mono
        while True:
            got = self._next(seq)
            if got is None:
                self._idle(idle_since, "nothing new like the example")
                continue
            (f, px), start = got, time.monotonic()
            seq = f.seq
            if before is not None and see.changed_share(before, px, None) > TUNING.scene_change:
                raise Ended("most of the screen changed at once")
            before = px
            if f.capture_mono <= last_post:
                continue
            here = self._find(px)
            still = [(h, t) for box, t in clicked if (h := next((h for h in here if _overlap(h, box)), None))]
            clicks_remove |= len(still) < len(clicked)
            clicked = still
            waiting = [box for box, t in clicked if not (clicks_remove and f.capture_mono - t > TUNING.retry_s)]
            target = next((h for h in here if not any(_overlap(h, box) for box in waiting)), None)
            if target is None:
                self._idle(idle_since, "nothing new like the example")
                continue
            found = time.monotonic()
            if self._click(f, target, start, found):
                last_post = idle_since = self.last_action_mono
                clicked = [(box, t) for box, t in clicked if not _overlap(box, target)] + [(target, last_post)]

    def _idle(self, since: float, what: str) -> None:
        if time.monotonic() - since > TUNING.idle_s:
            raise Ended(str(see.TooMany()) if self.crowded else f"{what} for {TUNING.idle_s:g} s")

    def _click(self, f: RawFrame, target: Box, start: float, found: float) -> bool:
        x, y, w, h = target
        cmd = Command("click", {"x": x + w // 2, "y": y + h // 2}, self.order.line)
        move, *press = plan_events(cmd, self.mapping, HeldState())
        self._arrive(move)
        try:
            first = self._emit(move)
            self._pause(HOVER_S)
            latest = self.feed.latest()
            if latest.seq != f.seq and not any(_overlap(target, h) for h in self._find(see.pixels(latest))):
                self.let_go += 1
                return False
            posts = self._press(press)
        finally:
            self.port.give_back()  # each click borrows the user's pointer and puts it back (act/borrow.py)
        self._acted(f, start, found, first, posts)
        return True

    def _arrive(self, to: OSEvent) -> None:
        """Glide Do It's drawn cursor to the target and wait for it, and for the user's pointer to be still. The
        fastest pace does not wait for its cursor: a short hop, at most a frame behind the press."""
        begun = time.monotonic()
        arrive = self.port.aim((to.x, to.y), self.order.fast, TUNING.glide_s)
        while (left := self.port.wait_s(begun, begun if self.order.fast else arrive, TUNING.patience_s)) > 0:
            self._pause(min(left, SLICE_S))

    def _press(self, events: list[OSEvent]) -> list[float]:
        try:
            return [self._emit(e) for e in events]
        except BaseException:
            self.port.release_held()
            raise

    def _emit(self, e: OSEvent) -> float:
        return self.port.emit(self.allowed, e, self.scope)

    def _acted(self, f: RawFrame, start: float, found: float, first: float, posts: list[float]) -> None:
        self.actions += 1
        self.last_action_mono = posts[-1]
        self.reactions.append(posts[0] - f.capture_mono)
        stamp("reflex", order=self.id, n=self.actions, mode="drive" if self.port.live else "dry-run",
              verb="press" if self.order.keys else "click", frame_seq=f.seq,
              frame_mono=f.capture_mono, delivered_mono=f.delivered_mono, start_mono=start, found_mono=found,
              first_event_mono=first, press_mono=posts[0], last_event_mono=posts[-1])
        if self.actions >= self.order.times:
            raise Ended(f"it acted {self.actions} times")

    def _press_when_heard(self) -> None:
        while True:
            try:
                got = self.said.get(timeout=TUNING.heard_poll_s)
            except queue.Empty:
                got = None
            if got is None:
                self._check()
                continue
            keys, arrived, tell = got
            for key in keys:
                self._check()
                posts = self._press(plan_events(Command("press", {"keys": [key]}, self.order.line), None, HeldState()))
                with self._lock:
                    self.actions += 1
                    self._owed -= 1
                self.last_action_mono = posts[-1]
                self.pressed.append(key)
                stamp("reflex", order=self.id, n=self.actions, mode="drive" if self.port.live else "dry-run",
                      verb="press", heard=key, arrived_mono=arrived, press_mono=posts[0], last_event_mono=posts[-1])
                if tell:
                    tell(f"Heard {key}")
                if self.actions >= self.order.times:
                    raise Ended(f"it acted {self.actions} times")

    def _press_when_settled(self) -> None:
        keys, within = self.order.keys, self.order.within
        seq, frame, before = 0, None, None
        moved_at = pressed_at = self.armed_mono
        turn = dead = 0
        moved = True
        settle_s = 0.0 if self.order.fast else TUNING.settle_s
        while True:
            got = self._next(seq)
            if got is not None:
                frame, px = got
                seq = frame.seq
                if before is not None:
                    if see.changed_share(before, px, None) > TUNING.scene_change:
                        raise Ended("most of the screen changed at once")
                    if see.changed_share(before, px, within) > TUNING.moved and (
                            not self.order.fast or frame.capture_mono >= pressed_at):
                        moved, moved_at = True, max(frame.capture_mono, pressed_at)
                before = px
            if frame is None:
                continue
            now = time.monotonic()
            self._idle(pressed_at, "the place never settled")
            if now < (moved_at + settle_s if moved else pressed_at + TUNING.unmoved_s):
                continue
            dead = 0 if moved else dead + 1
            if dead >= len(keys):
                raise Ended("no key changes anything there any more")
            cmd = Command("press", {"keys": [keys[turn % len(keys)]]}, self.order.line)
            self._check()
            posts = self._press(plan_events(cmd, None, HeldState()))
            turn, moved, pressed_at = turn + 1, False, posts[-1]
            self._acted(frame, now, now, posts[0], posts)

    def _press_when_judged(self) -> None:
        key, within, line = self.order.keys[0], self.order.within, self.order.line
        question, seq, newest, looked, fresh = judged.question(self.order.judged), 0, None, None, False
        asked_at = looked_at = watched_at = failures = 0
        while True:
            if (got := self._next(seq)) is not None:
                newest, seq, fresh = got, got[0].seq, True
            now = time.monotonic()
            if now >= watched_at + TUNING.judge_watch_s:
                watched_at = now
                self._refused(key)
            for sent in [q for q in self._asking if q.future.done() or now > q.began + 2 * TUNING.judge_timeout_s]:
                self._asking.remove(sent)
                p, why = judged.read(sent.future)
                sent.future.cancel()
                if p is None:
                    failures, looked, fresh = failures + 1, None, True
                    if failures >= TUNING.judge_failures:
                        raise Ended(f"the picture could not be judged, {failures} questions in a row: {why}")
                    continue
                failures = 0
                if p >= TUNING.judge_yes and see.drift(sent.coarse, see.coarse(see.pixels(newest[0]), within)) \
                        <= TUNING.judge_stale:
                    self._press_judged(key, line, sent)
            if (fresh and now >= looked_at + TUNING.judge_look_s and now >= asked_at + 1 / TUNING.judge_hz
                    and len(self._asking) < TUNING.judge_inflight):
                looked_at, fresh = now, False
                coarse = see.coarse(see.pixels(newest[0]), within)
                if looked is None or see.drift(looked, coarse) > TUNING.judge_changed:
                    shown = judged.picture(newest[0], within)
                    asked_at, looked = time.monotonic(), coarse  # when it goes out: making the picture takes time
                    self._asking.append(judged.Sent(self.judge(question, shown), newest[0], coarse, asked_at))
                    self.calls += 1

    def _press_judged(self, key: str, line: str, sent: judged.Sent) -> None:
        yes = time.monotonic()
        self._check()
        posts = self._press(plan_events(Command("press", {"keys": [key]}, line), None, HeldState()))
        self.actions += 1
        self.last_action_mono = posts[-1]
        self.reactions.append(posts[0] - sent.frame.capture_mono)
        stamp("reflex", order=self.id, n=self.actions, mode="drive" if self.port.live else "dry-run", verb="press",
              judged=True, questions=self.calls, frame_seq=sent.frame.seq, asked_mono=sent.began, yes_mono=yes,
              press_mono=posts[0], last_event_mono=posts[-1])
        raise Ended(f"the condition held: it pressed {key}")

    def _refused(self, key: str) -> None:
        """Ask nothing about a window that no longer takes the key."""
        if why := self.port.refusal(self.allowed, OSEvent("key_down", key=key), self.scope):
            raise InputRefused(why)
