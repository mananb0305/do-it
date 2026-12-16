"""Real user input interrupts the agent: a key or a click of the user's (not motion or scroll), Esc x2 kills.

The monitor reads evdev (or XRecord on X11), see linux/monitor.py. It never
modifies or blocks events; our own injected events come in tagged and are ignored.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from ..control import Cause, Interrupt, Source

ESC_WINDOW_S = 1.0


POINTER_KINDS = ("mouse_move", "mouse_drag", "scroll")  # the user's hand on the mouse without a press


def counts_as_takeover(kind: str, on_island: bool, holding: bool = False) -> bool:
    """Real input that takes the desk back. Keys always count (Esc twice and Super+Z are causes of their own). A press
    of a mouse button counts unless the user's pointer is on Do It's island, where the only things to do are Stop, Yes
    and No, which act for themselves (STOP is universal; CONFIRMING is immune to takeover). Moving the mouse and
    scrolling do not count: Do It borrows the pointer only for the instant of each act and puts it back where the user
    left it (act/borrow.py), so the user's pointer stays theirs while Do It works. Except while Do It holds a button
    down (a drag across acts, `holding`): then the pointer is Do It's, and the user moving it would drag."""
    if kind in ("key_down", "unicode"):
        return True
    if kind in POINTER_KINDS:
        return holding
    return not on_island


class UserInputMonitor:
    def __init__(self, on_cause: Callable[[Cause], None], on_island: Callable[[], bool] = lambda: False,
                 holding: Callable[[], bool] = lambda: False):
        self.on_cause = on_cause
        self.on_island = on_island  # the user's own pointer is on the island now: one board read, no lock, no GTK
        self.holding = holding  # Do It holds a mouse button down now: one attribute read
        self._last_esc: float | None = None
        self._supers = 0
        self.last_user_input: float | None = None  # time.monotonic
        self.last_key_press: float | None = None  # the user's own: a key Do It injected never sets it
        self.moved_at: float | None = None  # the user's own last motion or scroll: a borrow waits for it to settle
        self.user_events = 0
        self.error: str | None = None
        self._reader = None  # Linux reader (evdev / XRecord)
        self.backend = ""
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def handle(self, kind: str, key: str | None, tagged: bool, now: float | None = None) -> None:
        if tagged:
            return
        now = time.monotonic() if now is None else now
        if kind == "key_up":
            self._supers = max(0, self._supers - (key == "super"))
            return
        self.last_user_input = now
        if kind == "key_down":
            self.last_key_press = now
        elif kind in POINTER_KINDS:
            self.moved_at = now
        self.user_events += 1
        cause = Cause(Interrupt.TAKEOVER, Source.KEYBOARD if kind == "key_down" else Source.MOUSE, now)
        if kind == "key_down" and key == "escape":
            if self._last_esc is not None and 0 <= now - self._last_esc <= ESC_WINDOW_S:
                self._last_esc, cause = None, Cause(Interrupt.STOP, Source.ESC_TWICE, now)
            else:
                self._last_esc = now
        elif kind == "key_down" and key == "super":
            self._supers += 1
        elif kind == "key_down" and key == "z" and self._supers:
            cause = Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD, now)
        elif cause.interrupt is Interrupt.TAKEOVER and not counts_as_takeover(
                kind, kind == "mouse_down" and self.on_island(), self.holding()):
            return
        self.on_cause(cause)

    def pressed_within(self, seconds: float) -> bool:
        return self.last_key_press is not None and time.monotonic() - self.last_key_press <= seconds

    def idle_for(self) -> float:
        if self.last_user_input is None:
            return float("inf")
        return time.monotonic() - self.last_user_input

    def _run_linux(self) -> None:
        from ..linux.monitor import make_reader

        def feed(kind: str, key: str | None, tagged: bool, t: float) -> None:
            try:
                self.handle(kind, key, tagged, t)
            except Exception:
                pass

        try:
            self._reader = make_reader(feed)
        except Exception as exc:
            self.error = f"cannot watch the keyboard and mouse ({exc})"
            self._ready.set()
            return
        self.backend = self._reader.name
        self._ready.set()
        try:
            self._reader.run()
        except Exception as exc:
            self.error = f"stopped watching the keyboard and mouse ({exc})"
            self.on_cause(Cause(Interrupt.STOP, Source.WATCHER_DIED, time.monotonic()))

    def start(self) -> "UserInputMonitor":
        self._thread = threading.Thread(target=self._run_linux, name="do-it-input-tap", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self

    def stop(self) -> None:
        if self._reader is not None:
            self._reader.stop()
            self._reader = None
