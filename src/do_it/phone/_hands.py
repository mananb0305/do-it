"""What touches the phone: the planner that turns commands into events, and the two Backends that post them.
Private to do_it.phone.

Every phone event goes through core InputPort, built as InputPort(backend, guard, planner=plan_phone) and run under
the session's one Authority and lease. So each event is lease-checked (`gate` before every wire write), held state is
tracked, and `release_held` on a stop or a takeover lets go of the glass (touch UP) as it releases a button on the
laptop. The user's mouse is never borrowed for a phone act.

Coordinates: phone frames carry _eyes.phone_display(size), so Mapping.to_global gives phone pixels + 0.5. The
backends post int(x), int(y) of the event, in the frame's pixels.

One channel is chosen at link time (Phone.link) and never per call: PhoneBackend over our scrcpy control socket, or,
when the link failed, AdbHands over `adb shell input` (no unicode, no held gestures; Caps tells the model).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable

from ..act.events import HeldState, OSEvent, plan_events
from ..act.keys import MODIFIERS
from ..act.mapping import Mapping
from ..act.port import InputRefused, revoked
from ..commands import Command
from ..control import Lease
from ._adb import Adb, Cancelled, Unavailable
from ._link import Link
from ._wire import ANDROID_KEYS, ANDROID_META, DOWN, KEY_DOWN, KEY_UP, MOVE, UP, Key, Paste, Size, Touch

DRAG_MS = 300  # a drag with no `ms`: long enough that a slider or a trim handle follows the finger
DRAG_STEP_MS = 16  # one MOVE per frame of a 60 Hz panel
MIN_SWIPE_PX = 40  # `scroll X Y DX DY`: the finger travels DX, DY against the content, and at least this far: never a tap
SWIPE_MS = 250
TAP_GAP_MS = 80  # between the taps of a double or triple tap
LONG_PRESS_MS = 600
POINTER_VERBS = {"move", "click", "double", "drag", "scroll"}
CONTROLS = frozenset({"control", "rightcontrol"})
# Ctrl+A on the phone, pressed with the Ctrl the model holds: to the end of the text, then select back to its start.
# Some apps ignore the Ctrl+A shortcut, but every text field moves and selects with these keys, as it takes Backspace.
SELECT_ALL = (("end",), ("shift", "home"))
NO_UNICODE = ("this phone link types plain letters only (the full link to the phone is down): Hindi, emoji and other "
              "non-ASCII text cannot be typed now")
NO_HOLD = ("this phone link cannot hold a finger down (the full link to the phone is down): tap, drag and scroll "
           "still work")
DROPPED = "stopped before it reached the phone"

Point = tuple[float, float]


def plan_phone(cmd: Command, mapping: Mapping | None, held: HeldState, mod_hold_ms: int = 0) -> list[OSEvent]:
    """act.events.plan_events for the phone (act/port.py Planner). Pure; mutates `held` for hold/release as
    plan_events does.
      click X Y          mouse_down, mouse_up                  (a tap; no mouse_move: a phone has no hover)
      double X Y         two taps 80 ms apart
      hold/release mouse mouse_down / mouse_up                 (hold, wait, release = a long press)
      drag X1 Y1 X2 Y2   mouse_down, mouse_drag every DRAG_STEP_MS over `ms` (default DRAG_MS), mouse_up
      scroll X Y DX DY   a swipe from X Y against the content's direction, as a drag of 250 ms (`swiped`)
      type "t"           unicode events (PhoneBackend pastes each whole; AdbHands types plain text)
      press KEY[+KEY]    key_down/key_up by act/keys names (the backend maps them with _wire.ANDROID_KEYS)
      wait MS            sleep
      move X Y           mouse_move (no touch: it is where `hold mouse` presses), or mouse_drag while a finger is
                         held down, so hold, move, move, release is a slow drag
    A right or middle button is refused (ValueError): a finger has one kind of tap. So is a key the phone does not
    have (f1, capslock): the model reads why before anything is sent.
    A drag's first MOVE follows its DOWN at once: a finger that rested first would be a press, and a stop in that
    rest would leave the degraded hands nothing to tell a tap from a cut drag by."""
    a, v = cmd.args, cmd.verb
    if v in POINTER_VERBS and mapping is None:
        raise ValueError("pointer command without a frame mapping")
    if a.get("button", "left") != "left":
        raise ValueError("the phone takes a finger's tap only: it has no right or middle button")
    if v in {"click", "double"}:
        at = mapping.to_global(a["x"], a["y"])
        evs: list[OSEvent] = []
        for n in range(2 if v == "double" else a.get("count", 1)):
            if n:
                evs.append(OSEvent("sleep", ms=TAP_GAP_MS))
            evs += [OSEvent("mouse_down", *at), OSEvent("mouse_up", *at)]
        return evs
    if v == "drag":
        return _swipe(mapping.to_global(a["x1"], a["y1"]), mapping.to_global(a["x2"], a["y2"]), a.get("ms", DRAG_MS))
    if v == "scroll":
        s = swiped(cmd).args
        return _swipe(mapping.to_global(s["x1"], s["y1"]), mapping.to_global(s["x2"], s["y2"]), SWIPE_MS)
    if v == "move":
        at = mapping.to_global(a["x"], a["y"])
        return [OSEvent("mouse_drag" if held.button else "mouse_move", *at)]
    if v == "type":
        return [OSEvent("unicode", text=a["text"])]
    keys = a["keys"] if v == "press" else [a["key"]] if v in {"hold", "release"} else []
    if missing := [k for k in keys if k not in ANDROID_KEYS and k not in ("mouse", "all")]:
        raise ValueError(f"the phone has no {missing[0]} key")
    return plan_events(cmd, mapping, held, mod_hold_ms)


def plan_adb(cmd: Command, mapping: Mapping | None, held: HeldState, mod_hold_ms: int = 0) -> list[OSEvent]:
    """plan_phone for AdbHands, which sends a whole touch as one `input swipe` that lasts as planned on the phone: the
    sleeps inside a touch are left out and their sum rides on its mouse_up (`ms`), so its time is spent once."""
    out, inside, ms = [], False, 0
    for e in plan_phone(cmd, mapping, held, mod_hold_ms):
        if e.kind == "mouse_down":
            inside, ms = True, 0
        elif inside and e.kind == "sleep":
            ms += e.ms
            continue
        elif inside and e.kind == "mouse_up":
            inside, e = False, replace(e, ms=ms)
        out.append(e)
    return out


def swiped(cmd: Command) -> Command:
    """`scroll X Y DX DY` as the drag a finger makes on the phone: from X Y, DX and DY against the content (scrolling
    down moves the finger up), at least MIN_SWIPE_PX on each axis that scrolls. The planner sends it, and the gate
    clears it, as this drag. Mapping.to_global holds its end to the picture's edge."""
    a = cmd.args
    return replace(cmd, verb="drag", args={"x1": a["x"], "y1": a["y"], "x2": a["x"] - _length(a["dx"]),
                                           "y2": a["y"] - _length(a["dy"])})


def _length(d: float) -> float:
    return 0 if not d else d if abs(d) >= MIN_SWIPE_PX else MIN_SWIPE_PX if d > 0 else -MIN_SWIPE_PX


def _swipe(a: Point, b: Point, ms: int) -> list[OSEvent]:
    """A finger down at `a`, moved to `b` one step per DRAG_STEP_MS over about `ms`, and up at `b`."""
    steps = max(1, ms // DRAG_STEP_MS)
    evs = [OSEvent("mouse_down", *a)]
    for i in range(1, steps + 1):
        if i > 1:
            evs.append(OSEvent("sleep", ms=DRAG_STEP_MS))
        f = i / steps
        evs.append(OSEvent("mouse_drag", *(b if i == steps else (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))))
    evs.append(OSEvent("mouse_up", *b))
    return evs


def _pixel(e: OSEvent) -> tuple[int, int] | None:
    return None if e.x is None or e.y is None else (int(e.x), int(e.y))


class PhoneBackend:
    """act.port.Backend over the Link's control socket.
      mouse_down / mouse_drag / mouse_up -> _wire.Touch DOWN / MOVE / UP with the Link's current size. A mouse_down
                       with no point (`hold mouse`) presses where the last move left the finger. A mouse_up always
                       lifts where the finger is, even when it names a point: a stop's release names where the
                       finger went down, and a finger that jumped back there before lifting would fling.
      key_down / key_up -> _wire.Key with ANDROID_KEYS and the meta state of the modifiers held; Ctrl+A is SELECT_ALL.
      unicode        -> one _wire.Paste, whatever the text's language: it lands in the field at once; `typed` is
                       set when the message is written.
      sleep, mouse_move -> nothing.
    `gate` (set by InputPort.use) runs before every write, so a revoked lease stops the next message, not the next
    act. Tracks whether a finger is down and which keys are held, for release_all."""
    name = "phone"
    mod_hold_ms = 0

    def __init__(self, link: Link) -> None:
        self.link = link
        self.gate: Callable[[], None] = lambda: None
        self._lock = threading.Lock()
        self._finger: tuple[int, int] | None = None  # where a finger is down on the glass
        self._rest: tuple[int, int] | None = None  # where the finger last was or was moved to, up
        self._keys: dict[str, int] = {}  # held key -> Android key code, in press order
        self._sequence = 0

    def ensure_open(self) -> None:
        """Raises _adb.Unavailable("the phone link is down", ...) when the link is not alive."""
        if not self.link.alive:
            raise Unavailable("the phone link is down", "try again: Do It links the phone again first")

    def post(self, e: OSEvent) -> None:
        with self._lock:
            k = e.kind
            if k == "mouse_move":
                self._rest = _pixel(e) or self._rest
            elif k == "mouse_down":
                at = _pixel(e) or self._rest
                if at is None:
                    raise InputRefused("nowhere to put the finger: move X Y first")
                self._write(Touch(DOWN, *at, self._size()))
                self._finger = at
            elif k == "mouse_drag":
                at = _pixel(e)
                if self._finger is None or at is None:
                    self._rest = at or self._rest
                    return
                self._write(Touch(MOVE, *at, self._size()))
                self._finger = at
            elif k == "mouse_up":
                if self._finger is not None:
                    self._write(Touch(UP, *self._finger, self._size(), pressure=0.0))
                    self._rest, self._finger = self._finger, None
            elif k == "key_down" and e.key == "a" and self._keys and set(self._keys) <= CONTROLS:
                for chord in SELECT_ALL:
                    for key in chord:
                        self._down(key)
                    for key in reversed(chord):
                        self._up(key)
            elif k == "key_down":
                self._down(e.key)
            elif k == "key_up":
                self._up(e.key)
            elif k == "unicode":
                self._type(e)

    def _down(self, key: str) -> None:
        held = {**self._keys, key: ANDROID_KEYS[key]}
        self._write(Key(KEY_DOWN, held[key], meta=_meta(held)))
        self._keys = held

    def _up(self, key: str) -> None:
        if key in self._keys:
            left = {k: c for k, c in self._keys.items() if k != key}
            self._write(Key(KEY_UP, self._keys[key], meta=_meta(left)))
            self._keys = left

    def _type(self, e: OSEvent) -> None:
        """One paste per text: keys typed one by one go through the phone's keyboard and reach the field over seconds,
        after the act has ended, so a look in between sees half of it."""
        text = e.text or ""
        self._sequence += 1
        self._write(Paste(text, self._sequence))
        e.typed = len(text)

    def _size(self) -> Size:
        size = self.link.size
        if size is None:
            raise Unavailable("the phone has shown no picture yet", "look at the phone first")
        return size

    def _write(self, m) -> None:
        self.gate()
        self.link.send(m)

    def release_all(self) -> None:
        """Touch UP if a finger is down, Key UP for each held key. Idempotent, any thread; a dead link is ignored.
        No gate: a release always gets through, so nothing stays held on the phone."""
        with self._lock:
            finger, self._finger = self._finger, None
            keys, self._keys = list(self._keys.items()), {}
            size = self.link.size
            sends = [Touch(UP, *finger, size, pressure=0.0)] if finger is not None and size is not None else []
            sends += [Key(KEY_UP, code, meta=0) for _, code in reversed(keys)]
            for m in sends:
                try:
                    self.link.send(m)
                except Exception:
                    pass  # a dead link holds nothing down


def _meta(held: dict[str, int]) -> int:
    meta = 0
    for key in held:
        meta |= ANDROID_META.get(key, 0)
    return meta


@dataclass
class _Touch:
    start: Point
    last: Point
    mono: float

    @property
    def moved(self) -> bool:
        return self.last != self.start


class AdbHands:
    """The degraded Backend over `adb shell input`, planned by plan_adb. A touch is buffered from mouse_down to mouse_up
    and sent whole: one `input tap`, or one `input swipe` as long as planned (a drag, or a long press when it did not
    move). ASCII text by `input text`; other text is refused with an error the model reads ("this phone link types
    plain letters only"). Keys by `input keyevent`, and with modifiers held by `input keycombination` (Ctrl+A as
    SELECT_ALL). `to_device` maps a frame pixel to a device pixel (the screencap was scaled to the frame).

    Each adb command runs on one worker thread, in order, so the session's loop never waits on adb: `post` passes the
    port's gate (the lease it returns is kept with the command), queues the command and returns. The worker sends
    nothing once a command failed or the lease a command was queued under has ended. `release_all` drops what is queued
    and waits for nothing (Phone.release has killed the command in flight); `wait` blocks until what was queued has run
    or was dropped, and says why not all of it reached the phone.

    No held gestures: a mouse_down with no point (`hold mouse`) is refused. That keeps every planned lift at a known
    point, which is how a stop is told from a lift. InputPort posts a release's mouse_up before release_all, with no
    point or at the down point; a planned lift is at the last point the finger was moved to. A lift that is neither
    drops the buffered touch, and nothing reaches the phone."""
    name = "phone-adb"
    mod_hold_ms = 0

    def __init__(self, adb: Adb, to_device: Callable[[float, float], tuple[int, int]]) -> None:
        self.adb, self.to_device = adb, to_device
        self.gate: Callable[[], object] = lambda: None
        self._lock = threading.Lock()
        self._touch: _Touch | None = None
        self._mods: list[str] = []
        self._jobs: deque[tuple[object, Callable[[], object]]] = deque()  # (the lease it was queued under, the command)
        self._turn = threading.Condition()
        self._working = False  # the worker thread is running
        self._dropped = 0  # bumped by release_all: a `wait` from before it returns at once
        self._error = ""  # why something queued did not reach the phone, until `wait` reads it

    def ensure_open(self) -> None:
        """Nothing to open: adb has no standing link, so a phone that went away is the next write's error."""

    def post(self, e: OSEvent) -> None:
        with self._lock:
            k, at = e.kind, (None if e.x is None or e.y is None else (e.x, e.y))
            if k == "mouse_down":
                if at is None:
                    raise InputRefused(NO_HOLD)
                self._touch = _Touch(at, at, time.monotonic())
            elif k == "mouse_drag" and self._touch is not None and at is not None:
                self._touch.last = at
            elif k == "mouse_up":
                touch, self._touch = self._touch, None
                if touch is not None and at == touch.last:
                    self._send(touch, e.ms or round((time.monotonic() - touch.mono) * 1000))
            elif k == "key_down":
                if e.key in MODIFIERS:
                    self._mods.append(e.key)
                    return
                chords = SELECT_ALL if e.key == "a" and self._mods and set(self._mods) <= CONTROLS else ((e.key,),)
                for chord in chords:
                    codes = " ".join(str(ANDROID_KEYS[key]) for key in (*self._mods, *chord))
                    script = f"input {'keycombination' if self._mods else 'keyevent'} {codes}"
                    self._queue(lambda script=script: self.adb.sh(script))
            elif k == "key_up" and e.key in self._mods:
                self._mods.remove(e.key)
            elif k == "unicode":
                text = e.text or ""
                if not text.isascii():
                    raise InputRefused(NO_UNICODE)
                self._queue(lambda: self.adb.text(text))
                e.typed = len(text)

    def _send(self, touch: _Touch, ms: int) -> None:
        x1, y1 = self.to_device(*touch.start)
        if not touch.moved and ms < LONG_PRESS_MS:
            self._queue(lambda: self.adb.tap(x1, y1))
        else:
            x2, y2 = self.to_device(*touch.last)
            self._queue(lambda: self.adb.swipe(x1, y1, x2, y2, max(ms, 1)))

    def _queue(self, command: Callable[[], object]) -> None:
        lease = self.gate()
        with self._turn:
            self._jobs.append((lease, command))
            if not self._working:
                self._working = True
                threading.Thread(target=self._work, name="phone-adb-hands", daemon=True).start()

    def _work(self) -> None:
        while True:
            with self._turn:
                if not self._jobs:
                    self._working = False
                    self._turn.notify_all()
                    return
                lease, command = self._jobs.popleft()
                if isinstance(lease, Lease) and not lease.alive:
                    self._fail(revoked(lease))
                    continue
            try:
                command()
            except Cancelled:
                with self._turn:
                    self._fail(DROPPED)
            except Exception as exc:
                with self._turn:
                    self._fail(f"the phone did not take it: {exc}")

    def _fail(self, why: str) -> None:
        """Nothing queued after a command that failed or lost its lease is sent. `_turn` held."""
        self._jobs.clear()
        self._error = self._error or why

    def wait(self) -> str:
        """Block until what was queued has run, or a release dropped it: why not all of it reached the phone, or ""."""
        with self._turn:
            dropped = self._dropped
            self._turn.wait_for(lambda: not self._working or self._dropped != dropped)
            why, self._error = self._error, ""
            return why

    def release_all(self) -> None:
        """Drops a buffered touch that never went up and every queued command (nothing of them reached the phone yet).
        Idempotent, any thread; waits for nothing."""
        with self._lock:
            self._touch = None
            self._mods.clear()
        with self._turn:
            if self._jobs:
                self._fail(DROPPED)
            self._dropped += 1
            self._turn.notify_all()
