"""The phone telling Do It things: which app is in front, and whether the user's finger is on the glass. Private to
do_it.phone.

ForegroundWatch: one `Adb.foreground()` (a dumpsys, unmeasured, perhaps 150-300 ms) before every phone act, taken
after the previous act ended (`read(fresh_after=...)`), plus a poll every POLL_S while the phone is engaged. `latest`
is a plain read the guard makes per event, with no adb call per event. A `logcat` stream is left for later, once the
dumpsys cost is measured on the S26.

TouchWatch: `getevent -lq NODE` on the touchscreen. Injected input (our server's touches, adb input) does not pass
through /dev/input (to verify on the S26), so a finger down here is the user's. It is reported only while the phone
is engaged (a phone batch is running, or one ran in the last 3 s): touching the phone while Do It works the laptop
must not pause the laptop. A dead stream sets `alive` False; Phone then tells the model the takeover cannot be seen.
"""
from __future__ import annotations

import logging
import shlex
import threading
import time
from typing import Callable

from ._adb import Adb, Child, finger_down, lines, reap
from .apps import Foreground

log = logging.getLogger(__name__)

POLL_S = 1.0
STALE_S = 1.5  # a reading older than this is never used to allow input: read again


class ForegroundWatch:
    """Owns `latest` (swapped whole: readers never see half a reading). One adb read at a time: a caller that needs
    a fresh reading while one is running takes that one's result if it began after its `fresh_after`.

    Fresh is judged by when a read BEGAN, not by `mono` (its end): a poll's dumpsys that began before an act ended can
    show the app from before the act, and an act that opened a banking app must make the next act refuse."""

    def __init__(self, adb: Adb, engaged: Callable[[], bool], poll_s: float = POLL_S) -> None:
        self.adb, self.engaged, self.poll_s = adb, engaged, poll_s
        self.latest: Foreground | None = None
        self._began = 0.0  # when the read that gave `latest` began
        self._reading = False
        self._turn = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def read(self, fresh_after: float | None = None) -> Foreground:
        """A reading begun after `fresh_after` (time.monotonic()); with None, any reading younger than STALE_S. Reads
        adb when `latest` does not qualify. Blocking, any thread. A failed read returns a Foreground with app None
        (fail closed), never raises."""
        with self._turn:
            while True:
                got = self.latest
                if got is not None and (self._began > fresh_after if fresh_after is not None
                                        else time.monotonic() - got.mono < STALE_S):
                    return got
                if not self._reading:
                    self._reading = True
                    break
                self._turn.wait()
        began = time.monotonic()
        try:
            got = self.adb.foreground()
        except Exception as exc:  # adb gone, a timeout, Unavailable: the app in front is unknown
            log.info("phone foreground read failed: %s", exc)
            got = Foreground(None, False, time.monotonic())
        with self._turn:
            self.latest, self._began, self._reading = got, began, False
            self._turn.notify_all()
        return got

    def start(self) -> None:
        """The poll thread: reads every poll_s while engaged(), sleeps otherwise. Idempotent."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll, name="phone-foreground", daemon=True)
        self._thread.start()

    def _poll(self) -> None:
        while not self._stop.wait(self.poll_s):
            if self.engaged():
                self.read(fresh_after=time.monotonic())

    def stop(self) -> None:
        """Idempotent, any thread."""
        self._stop.set()


class TouchWatch:
    """Reads the touchscreen node's lines on one thread and calls `on_touch(mono)` on a finger down while engaged(),
    then ignores the rest of that burst for BURST_S. `on_touch` runs on the watch thread; the session turns it into
    Cause(Interrupt.TAKEOVER, Source.PHONE_TOUCH, mono)."""
    BURST_S = 0.3

    def __init__(self, adb: Adb, on_touch: Callable[[float], None], engaged: Callable[[], bool]) -> None:
        self.adb, self.on_touch, self.engaged = adb, on_touch, engaged
        self.node: str | None = None
        self._child: Child | None = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def alive(self) -> bool:
        """The getevent child is running and its node was found."""
        child, reader = self._child, self._reader
        return (self.node is not None and child is not None and child.poll() is None
                and reader is not None and reader.is_alive())

    def start(self) -> None:
        """Find the node (adb.touch_node), spawn `getevent -lq NODE`, start the reader. No node: stays not alive.
        Idempotent: a live watch is left alone, a dead one is started again."""
        with self._lock:
            if self.alive:
                return
            self._end()
            try:
                self.node = self.adb.touch_node()
                if self.node is None:
                    log.warning("the phone's touchscreen cannot be read: a finger on it is not seen")
                    return
                child = self.adb.spawn_shell(f"getevent -lq {shlex.quote(self.node)}")
            except Exception as exc:
                log.warning("could not watch the phone's touchscreen: %s", exc)
                self.node = None
                return
            self._child = child
            self._reader = threading.Thread(target=self._read, args=(child,), name="phone-touch", daemon=True)
            self._reader.start()

    def _read(self, child: Child) -> None:
        last = float("-inf")
        for line in lines(child):
            if not finger_down(line):
                continue
            now = time.monotonic()
            if now - last < self.BURST_S or not self.engaged():
                continue
            last = now
            log.info("a finger on the phone's touchscreen (%s: %s): the user takes over", self.node,
                     " ".join(line.split()))
            try:
                self.on_touch(now)
            except Exception:
                log.exception("the phone touch callback failed")

    def stop(self) -> None:
        """Kill the child by its handle. Idempotent, any thread."""
        with self._lock:
            self._end()

    def _end(self) -> None:
        child, self._child = self._child, None
        if child is not None:
            reap(child)
