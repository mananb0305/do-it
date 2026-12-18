"""Phone: the one owner of all phone state. Public (through do_it.phone).

The session holds `Session.phone: Phone | None` (None unless cfg.phone_enabled) and reaches the phone only through
this class. Every session hook is `if self.phone`, so with no phone the laptop path runs exactly as before.

Ownership, one owner each:
    Phone               the adb transport, the link (our scrcpy server), the eyes, the hands' InputPort, the two
                        watches, the mirror, the app list. Nothing else holds a socket, a child or a pixel of the phone.
    Session.authority   the ONE lease authority: Stop, a takeover and the Yes card revoke laptop and phone alike.
    the phone's ring    its frames, never mixed into the laptop's Session.ring.

Channel, chosen once in `link()` and never per call: StreamEyes + PhoneBackend over ScrcpyLink, or, when the link
fails (protocol drift, One UI quirks), SnapEyes + AdbHands, with Caps telling the model what is lost.

Threads: `link`, `op` are coroutines on the session's loop. `now`, `look` block (an adb read may run): the loop calls
them with asyncio.to_thread. `engaged`, `release`, `close` are safe from any thread and never wait on I/O.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from ..act.port import INPUT_VERBS, InputPort
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..commands import Command, Rejected, format_command, quote
from ..config import Config
from ..control import Lease
from ..safety.consequence import Where
from ..safety.rules import NEVER_SECRET, secret_in
from ..safety.user_rules import UserRules, refusal as broken
from ..types import Frame
from . import _transfer
from ._adb import UI_LOOK_TIMEOUT_S, WIFI_MAX_SIZE, Adb, AdbError, Cancelled, DeviceState, Rejoin, Unavailable, choose
from ._eyes import Eyes, SnapEyes, StreamEyes, grey, phone_display
from ._hands import AdbHands, PhoneBackend, plan_adb, plan_phone
from ._link import Link, LinkFailed, ScrcpyLink
from ._mirror import NAME_GAP, NAME_H, TITLE, Mirror, Rect, name_band
from ._ui import PhoneControl, listing as ui_listing, parse_ui, password_focused as ui_password_focused, pick as ui_pick
from ._watch import STALE_S, ForegroundWatch, TouchWatch
from ._wire import Size
from .apps import LOCKED, UNKNOWN_APP, Fence, Foreground, PhoneApp, Refusal, labelled, refusal, resolve

if TYPE_CHECKING:
    from ..safety.safeguard import Gate
    from ..server.dispatch import WireSink
    from ..server.session import Session

log = logging.getLogger(__name__)

ENGAGED_S = 3.0  # after a phone batch ends, a finger on the glass still counts as a takeover for this long
OPS = frozenset({"open", "transfer", "home", "back", "recents", "mirror"})  # verbs run by `op`, never as touches
DEVICE = "phone"  # Where.device for anything on the phone
OPEN_WAIT_S = 3.0  # `open` waits this long for the app to come to the front
OPEN_POLL_S = 0.2
LABEL_ABOVE = NAME_H + NAME_GAP  # points above a mirror window that its name takes: Session.frame_mask covers them too
# Lines that put something on the phone's screen: refused while a finger on it cannot be seen (TouchWatch dead).
HANDS = (INPUT_VERBS - {"wait"}) | (OPS - {"transfer", "mirror"})
NO_FINGER = "can't see your finger on the phone, so I won't touch it"
NO_TOUCHSCREEN = f"{NO_FINGER}: its touchscreen cannot be read over adb (drawing and transfer still work)"
WATCH_ENDED = f"{NO_FINGER}: the watch on its touchscreen ended, and the next phone call starts it again"
STOPPED = "stopped before it reached the phone"
UNLINKED = Unavailable("the phone is not linked yet")
NO_PICTURE = Unavailable("the phone sends no picture", "unplug the phone and plug it in again")
PRESSED = {"home": "the phone's home screen is in front", "back": "pressed Back on the phone",
           "recents": "the phone's recent apps are shown"}
MIRRORED = {None: "the phone mirror is shown", "left": "the phone mirror is at the left of the screen",
            "center": "the phone mirror is in the middle of the screen",
            "right": "the phone mirror is at the right of the screen"}
# What a link without one of its Caps cannot do, as the model reads it.
NO_FINGER_LOST = ("see the user's finger on the phone, so taps, typing, keys, swipes, open, home, back and recents are "
                  "refused (drawing and transfer still work)")
NO_HOLD_LOST = "hold a finger down (hold mouse is refused; tap, drag and scroll work)"
NO_UNICODE_LOST = "type anything but plain ASCII (no Hindi, no emoji)"
NO_VIDEO_LOST = "stream the screen (each look is a screencap of about a second)"


@dataclass(frozen=True)
class Caps:
    """What this link can do, told to the model in `observe` so it does not try what will fail."""
    video: bool  # a live stream: looks are memory reads; False: a screencap per look, about 0.7 s
    gestures: bool  # real touch down/move/up with timing: long press, slow trim drags
    unicode: bool  # any text (a paste): Hindi, emoji; False: plain ASCII only
    touches: bool  # a finger on the glass is seen and is a takeover

    def lost(self) -> str:
        """One sentence naming what is missing, for the model; "" when nothing is."""
        missing = [why for ok, why in ((self.touches, NO_FINGER_LOST), (self.gestures, NO_HOLD_LOST),
                                       (self.unicode, NO_UNICODE_LOST), (self.video, NO_VIDEO_LOST)) if not ok]
        return f"This phone link cannot {'; nor '.join(missing)}." if missing else ""


@dataclass(frozen=True)
class PhoneNow:
    """The phone at one instant: the one value every reader uses (the session's `where`, the guard, the frame mask,
    the island, observe). Swapped whole, never mutated."""
    serial: str
    model: str  # SM-S948B
    size: Size | None  # the phone frame's size (what the model taps in); None before the first picture
    foreground: Foreground
    refusal: Refusal | None  # apps.refusal for what is in front now; None: input may reach the phone
    caps: Caps

    @property
    def app(self) -> PhoneApp | None:
        return self.foreground.app

    def where(self) -> Where:
        """The phone as a window for the safeguard: the foreground package is its app, so tier 1's kinds
        (apps.PHONE_KINDS), the user's rules, same_window (an app switch between judging and acting re-judges) and the
        card's text ("in Instagram on the phone") all see the phone app, not "scrcpy"."""
        app = self.foreground.app
        if app is None:
            return Where(title="the phone", address=f"{DEVICE}:{self.serial}", device=DEVICE)
        return Where(app.package, f"{app.named()} on the phone", f"{DEVICE}:{self.serial}/{app.package}", DEVICE)


@dataclass(frozen=True)
class Look:
    """One observe of the phone. `frame` is grey, with meta["withheld"], while a hiding fence is up."""
    frame: Frame
    now: PhoneNow

    @property
    def withheld(self) -> str:
        return self.frame.meta.get("withheld", "")


@dataclass(frozen=True)
class Done:
    """What a phone op tells the model, as linux/launch.py's Outcome does: `note` on success, `error` if not."""
    note: str = ""
    error: str | None = None


@dataclass(frozen=True)
class Rig:
    """What one phone batch runs on: SessionBrain(ring=rig.ring, executor=rig.sink, gate=rig.gate). Built per batch;
    the sink posts through the phone's InputPort under the batch's lease and runs OPS through Phone.op."""
    ring: FrameRing
    sink: "WireSink"
    gate: "Gate"


class Phone:
    def __init__(self, cfg: Config, *, rules: Callable[[], UserRules], on_touch: Callable[[float], None],
                 clock: SessionClock, adb: Adb | None = None, link: Callable[[Adb, int], Link] | None = None,
                 mirror: Callable[[str, int, str, float | None], Mirror] | None = None,
                 on_mirror: Callable[[], None] = lambda: None) -> None:
        """`rules`: the user's rules now (swapped whole by Settings). `on_touch(mono)`: a finger on the glass while
        engaged, called on the touch watch's thread. `adb`, `link` (adb, max_size -> an open Link, raising
        _link.LinkFailed) and `mirror` (serial, max_size, title, corner -> Mirror) default to the real ones; tests pass
        fakes.FakeAdb, a FakeLink factory and a Mirror over a fake desk. `on_mirror()`: the mirror came, went or moved
        (on any thread). Builds nothing and starts nothing."""
        self.cfg, self.rules, self.on_touch, self.clock = cfg, rules, on_touch, clock
        self.on_mirror = on_mirror
        self._mirror_at: Rect | None = None  # where on_mirror was last told the mirror is, None for not on screen
        self.apps: tuple[PhoneApp, ...] = ()  # the phone's launchable apps, read once per link
        self.port: InputPort | None = None  # InputPort(backend, guard, planner=plan_phone), built by link()
        self._adb = adb or Adb()
        self._rejoin = Rejoin()  # the phone linked last, asked back when it drops off Wi-Fi
        self._open = link or ScrcpyLink.open
        self._mirror_of = mirror or desk_mirror
        self._serial = self._model = ""
        self._eyes: Eyes | None = None  # chosen with the channel: StreamEyes, or SnapEyes when the link failed
        self._mirror: Mirror | None = None
        self._link: Link | None = None
        self._foreground: ForegroundWatch | None = None
        self._touch: TouchWatch | None = None
        self._device: Size | None = None  # the degraded hands' screen, in device pixels
        self._acting = 0  # phone batches, acts and ops running now
        self._acted: float | None = None  # time.monotonic() the last act or op ended
        self._idle: float | None = None  # time.monotonic() the last batch, act or op ended
        self._began: float | None = None  # time.monotonic() the phone batch running now (or the last one) came in
        self._shown: int | None = None  # the seq of the frame `look` last returned
        self._ui: tuple[float, int, tuple[PhoneControl, ...]] = (0.0, -1, ())  # (mono, frame_seq, controls)
        self._ui_backoff = 0.0  # time.monotonic() until which slow ui_dump is skipped in observe
        self._count = threading.Lock()
        self._linking = asyncio.Lock()

    async def link(self) -> PhoneNow:
        """Make the phone usable. Idempotent and cheap when it already is (one liveness check); linked again from step 1
        when a part that ran has ended (`_ended`). In order:
        1. adb present and exactly one READY phone (_adb.choose: one phone on USB and Wi-Fi is one, over USB; with none,
           the phone linked last is asked back over Wi-Fi first, _adb.Rejoin), else _adb.Unavailable (NO_ADB, NO_PHONE,
           NO_WIFI, UNAUTHORIZED, OFFLINE, OFFLINE_WIFI, SEVERAL) with the fix the user reads. Never answers a prompt
           on the phone.
        2. the app list (Adb.list_apps), once.
        3. the channel: link(adb, cfg.phone_max_size, at most WIFI_MAX_SIZE over Wi-Fi) -> StreamEyes + PhoneBackend;
           on LinkFailed, SnapEyes + AdbHands.
        4. the port: InputPort(backend, guard=self's per-event guard, clock, planner=_hands.plan_phone, or plan_adb).
        5. ForegroundWatch and TouchWatch started; the mirror shown (a mirror that cannot show is not an error).
        Raises _adb.Unavailable; the session turns it into the model's error with reason and fix."""
        async with self._linking:
            if self._eyes is None or self._ended():
                await asyncio.to_thread(self._connect)
        return await asyncio.to_thread(self.now)

    def _connect(self) -> None:
        self._drop()
        try:
            devices = self._adb.devices()
            if not any(d.state is DeviceState.READY for d in devices) and \
                    self._rejoin.attempt(self._adb, time.monotonic()):
                devices = self._adb.devices()
            device = choose(devices, self._adb.serialno, self._rejoin.wifi)
            serialno = self._adb.serialno(device.serial)
        except AdbError as exc:
            raise Unavailable(f"adb failed: {exc}", "unplug the phone and plug it in again") from exc
        self._adb.attach(device.serial)
        self._rejoin.linked(device, serialno)
        self._serial, self._model = device.serial, device.model
        try:
            self.apps = self._adb.list_apps()
        except AdbError as exc:
            log.warning("could not read the phone's apps: %s", exc)
        size = min(self.cfg.phone_max_size, WIFI_MAX_SIZE) if device.wifi else self.cfg.phone_max_size
        ring = self.cfg.ring_size
        foreground = ForegroundWatch(self._adb, self.engaged)
        foreground.read()  # the first pictures are masked by what is in front
        try:
            link = self._open(self._adb, size)
        except LinkFailed as exc:
            if isinstance(exc.__cause__, Cancelled):
                raise Unavailable("linking the phone was stopped") from exc
            log.warning("the phone's full link did not start, so adb alone drives it: %s", exc)
            try:
                self._device = self._adb.screen_size()
            except AdbError as err:
                raise Unavailable(f"the phone did not say its screen size: {err}",
                                  "unplug the phone and plug it in again") from err
            link, eyes, hands, planner = None, SnapEyes(self._adb, ring, self.clock, self._withheld, size), \
                AdbHands(self._adb, self._to_device), plan_adb
        else:
            eyes, hands, planner = (StreamEyes(link, ring, self.clock, self._withheld, adb=self._adb, max_size=size),
                                    PhoneBackend(link), plan_phone)
        self._foreground, self._link, self._eyes = foreground, link, eyes
        self._touch = TouchWatch(self._adb, self.on_touch, self.engaged)
        self.port = InputPort(hands, self._guard, self.clock, planner=planner)
        eyes.start()
        foreground.start()
        self._touch.start()
        if self._mirror is not None and self._mirror.serial != self._serial:  # the phone came back by another way
            self._mirror.close()
            self._mirror = None
        if self._mirror is None:
            self._mirror = self._mirror_of(self._serial, size, self._name(), self._corner())
        if self._mirror is not None and isinstance(shown := self._mirror.show(self._screen()), str):
            log.info("the phone mirror is not shown: %s", shown)
        self._mirror_moved()

    def _name(self) -> str:
        """The phone's own name ("Ravi's S26 Ultra"), the mirror's title; TITLE when it has none or adb fails."""
        try:
            return self._adb.name() or TITLE
        except AdbError as exc:
            log.info("could not read the phone's name: %s", exc)
            return TITLE

    def _corner(self) -> float | None:
        """The phone's screen corner radius as a share of its shorter side, the mirror's corner; None when it declares
        none or adb fails."""
        try:
            return self._adb.corner()
        except AdbError as exc:
            log.info("could not read the phone's corners: %s", exc)
            return None

    def _ended(self) -> bool:
        """A part of the channel that ran has ended: the link, or the finger watch (adb restarted, the phone plugged in
        again), in either channel. A touchscreen that could never be read is not linked again: that would not read it."""
        link, touch = self._link, self._touch
        return link is not None and not link.alive or touch is not None and touch.node is not None and not touch.alive

    def _drop(self) -> None:
        """The channel of a link that died, before a new one: its port let go, its watches and eyes stopped."""
        port, eyes, link = self.port, self._eyes, self._link
        parts = (eyes, self._foreground, self._touch)
        self.port = self._eyes = self._link = self._foreground = self._touch = None
        if port is not None:
            port.release_held()
        for part in parts:
            if part is not None:
                part.stop()
        if link is not None:
            link.close()

    def _refusal(self, foreground: Foreground) -> Refusal | None:
        app = labelled(foreground.app, self.apps) if foreground.app else None
        return refusal(app, self.rules(), foreground.locked)

    def _withheld(self) -> str:
        """The eyes' mask, per picture: why the app in front may not be seen, from the latest reading (no adb call)."""
        watch = self._foreground
        r = self._refusal(watch.latest) if watch is not None and watch.latest is not None else None
        return r.why if r is not None and r.hides else ""

    def _guard(self, e, at, mods) -> str | None:
        """The port's guard, per event, with no adb call: a finger on the glass must be seen, and the latest reading of
        what is in front must be young and allowed. A release never comes here (InputPort.release_held)."""
        touch, watch = self._touch, self._foreground
        if touch is None or watch is None:
            return UNLINKED.reason
        if why := self._untouchable():
            return why
        got = watch.latest
        if got is None or time.monotonic() - got.mono > STALE_S:
            return UNKNOWN_APP
        r = self._refusal(got)
        return r.why if r is not None else None

    def _to_device(self, x: float, y: float) -> tuple[int, int]:
        """The degraded hands: a phone frame pixel -> a device pixel, the screen turned as the newest picture is."""
        frame, device = self._eyes.newest(), self._device
        if (frame.width > frame.height) != (device.width > device.height):
            device = Size(device.height, device.width)
        return int(x * device.width / frame.width), int(y * device.height / frame.height)

    def _screen(self) -> Size | None:
        """The phone frame's size: the newest picture's, else the link's first picture's, else (adb alone) the
        device's, which has the same shape."""
        frame = self._eyes.newest() if self._eyes is not None else None
        if frame is not None:
            return Size(frame.width, frame.height)
        return self._link.size if self._link is not None else self._device

    def _caps(self) -> Caps:
        full = isinstance(self.port.backend, PhoneBackend)
        return Caps(video=self._eyes.video, gestures=full, unicode=full, touches=self._touch.alive)

    def now(self, fresh_after: float | None = None) -> PhoneNow:
        """The phone now. `fresh_after` (time.monotonic()): a foreground read taken after it (the sink passes the end of
        the previous phone act, so an act that opened a banking app makes the next act refuse). Blocking, any thread.
        Unlinked: raises _adb.Unavailable."""
        eyes, watch = self._eyes, self._foreground
        if eyes is None or watch is None:
            raise UNLINKED
        got = watch.read(fresh_after)
        if got.app is not None:
            got = replace(got, app=labelled(got.app, self.apps))
        newest = eyes.newest()
        size = Size(newest.width, newest.height) if newest is not None else None
        return PhoneNow(self._serial, self._model, size, got, refusal(got.app, self.rules(), got.locked), self._caps())

    def look(self, settle: bool = False) -> Look:
        """The newest phone frame (a snap when the newest is older than cfg.heartbeat_s) and the PhoneNow it was judged
        under. `settle`: first wait for the screen to go quiet after the last phone act ended (Eyes.settle; do_it_act
        returns the settled phone). Blocking. Unlinked: raises _adb.Unavailable."""
        eyes = self._eyes
        if eyes is None:
            raise UNLINKED
        try:
            if settle and self._acted is not None:
                eyes.settle(self._acted)
            # Read before and after the picture: an app in front at either read is masked, whatever the eyes knew, and
            # a screencap that took a second is covered from its start.
            before = self.now(time.monotonic())
            frame = eyes.newest()
            if frame is None or self.clock.now() - frame.t > self.cfg.heartbeat_s:
                frame = eyes.snap()
            now = self.now(self.clock.to_mono(frame.t))
            if frame.meta.get("withheld") and not hidden(before) and not hidden(now):  # an app the eyes hid has left
                frame = eyes.snap()
                before, now = now, self.now(self.clock.to_mono(frame.t))
            why = hidden(before) or hidden(now)
            if why and why != frame.meta.get("withheld", ""):
                frame = eyes.ring.push(self._grey(frame, why))
        except TimeoutError as exc:
            raise NO_PICTURE from exc
        eyes.ring.pin(frame)
        self._shown = frame.seq
        return Look(frame, now)

    def ui_controls(self, frame: Frame, now: PhoneNow | None = None, *, fresh: bool = False,
                    timeout: float | None = None) -> tuple[PhoneControl, ...]:
        """Interactive Android UI controls in `frame` pixels; empty when withheld, locked, or dump unavailable."""
        if now is None:
            now = self.now(self._since())
        if hidden(now) or now.foreground.locked:
            return ()
        mono, seq, cached = self._ui
        now_m = time.monotonic()
        if not fresh and seq == frame.seq and now_m - mono < 2.0:
            return cached
        if not fresh and now_m < self._ui_backoff:
            return ()
        raw = self._adb.ui_dump() if timeout is None else self._adb.ui_dump(timeout=timeout)
        if raw is None:
            self._ui_backoff = time.monotonic() + 10.0  # do not stall observe turns if uiautomator hangs on this app
            return ()
        items = parse_ui(raw, Size(frame.width, frame.height), self._device) if raw else ()
        self._ui = (time.monotonic(), frame.seq, items)
        return items

    def listed(self, frame: Frame, now: PhoneNow) -> list[str]:
        """Readable `controls` lines for `observe_phone`, matching the laptop's format. Uses a tight budget and skips
        re-dumping when `frame` is unchanged so observe stays fast."""
        items = self.ui_controls(frame, now, fresh=frame.changed, timeout=UI_LOOK_TIMEOUT_S)
        if not items:
            return []
        out = []
        for c, k in ui_listing(items):
            mx, my = c.middle
            out.append(f'{c.role} {quote(c.name)}{f"#{k}" if k else ""} at {mx} {my}'
                       + (f" ({', '.join(c.states)})" if c.states else ""))
        if len(items) > len(out):
            out.append("(more not listed)")
        return out

    def place(self, commands: list, frame: Frame) -> list:
        """Resolve `click @"Name"` / `click @"Name"#N` on the phone against fresh UI controls."""
        named = [c for c in commands if isinstance(c, Command) and "control" in c.args]
        if not named:
            return commands
        now = self.now(self._since())
        if hidden(now) or now.foreground.locked:
            why = hidden(now) or LOCKED
            return [Rejected(c.raw, why, c.index) if isinstance(c, Command) and "control" in c.args else c
                    for c in commands]
        items = self.ui_controls(frame, now, fresh=True)
        out = []
        for c in commands:
            if not (isinstance(c, Command) and "control" in c.args):
                out.append(c)
                continue
            control, why = ui_pick(items, c.args["control"], c.args["nth"])
            if control is None:
                out.append(Rejected(c.raw, why, c.index))
                continue
            mx, my = control.middle
            placed = Command("click", {"x": mx, "y": my, "button": "left", "count": 1, "target": control.name},
                             c.raw, c.index, source=c.raw)
            placed.raw = format_command(placed)
            out.append(placed)
        return out

    def password_focused(self) -> bool:
        """True when the cached phone UI tree shows focus in a password field (never runs adb on the guard path)."""
        mono, _, cached = self._ui
        return time.monotonic() - mono < 5.0 and ui_password_focused(cached)

    def _grey(self, frame: Frame, why: str) -> Frame:
        size = Size(frame.width, frame.height)
        return Frame(grey(size), size.width, size.height, self.clock.now(), display=phone_display(size),
                     meta={"withheld": why})

    def rig(self, session: "Session", lease: Lease | None, by: str) -> Rig:
        """The ring, sink and gate for one phone batch, under `lease` (None: each act takes its own), lines by `by`."""
        from ._rig import PhoneGate, PhoneSink  # they subclass server.dispatch's: do_it.phone stays cheap to import

        if self._eyes is None:
            raise UNLINKED
        sink = PhoneSink(session, self, lease, by)
        return Rig(self._eyes.ring, sink, PhoneGate(session, self, sink, by))

    @contextmanager
    def engage(self):
        """One phone batch runs: from its start, its lines waiting on the gate or a second look included, until
        ENGAGED_S after it ends, a finger on the glass is a takeover. Its acts and ops read the app in front after it
        came in."""
        self._began = time.monotonic()
        with self._engaged():
            yield

    @contextmanager
    def _act(self):
        """One phone act or op runs: the phone is engaged, and its end is where the next act's reading starts."""
        with self._engaged(act=True):
            yield

    @contextmanager
    def _engaged(self, act: bool = False):
        with self._count:
            self._acting += 1
        try:
            yield
        finally:
            with self._count:
                self._acting -= 1
                self._idle = time.monotonic()
                if act:
                    self._acted = self._idle

    async def sent(self) -> str:
        """Once what the hands were given is on the phone (the degraded hands run adb on their own thread): why not all
        of it reached it, or ""."""
        hands = self.port.backend if self.port is not None else None
        return await asyncio.to_thread(hands.wait) if isinstance(hands, AdbHands) else ""

    def _shown_frame(self) -> Frame | None:
        """The frame `look` last returned, while the ring still has it: the one the model planned its lines on."""
        eyes, seq = self._eyes, self._shown
        return eyes.ring.get(seq) if eyes is not None and seq is not None else None

    def _untouchable(self) -> str:
        """Why nothing may be put on the phone's screen now ("" when it may): its finger watch is dead."""
        touch = self._touch
        if touch is None:
            return UNLINKED.reason
        return "" if touch.alive else NO_TOUCHSCREEN if touch.node is None else WATCH_ENDED

    def mirror_label(self) -> tuple[str, Rect] | None:
        """The phone's name and where it is drawn (global logical points, just above the mirror) while the mirror is
        on screen; None when it is not. One Hyprland read while Do It's scrcpy runs, none otherwise. Any thread."""
        mirror = self._mirror
        win = mirror.window() if mirror is not None else None
        self._tell_mirror(win.rect if win is not None and win.visible else None)  # a quit or a drag is seen here
        return (mirror.title, name_band(win.rect)) if win is not None and win.visible else None

    def _mirror_moved(self) -> None:
        mirror = self._mirror
        win = mirror.window() if mirror is not None else None
        self._tell_mirror(win.rect if win is not None and win.visible else None)

    def _tell_mirror(self, at: Rect | None) -> None:
        """on_mirror, when the mirror is not where it was last told to be."""
        if at != self._mirror_at:
            self._mirror_at = at
            self.on_mirror()

    def _mirrored(self, size: Size):
        """Phone frame pixels -> the global points of the mirror (a Mapping), showing the mirror first when it is not
        on screen; why not, as a string. Blocking."""
        if self._mirror is None:
            return "there is no phone mirror"
        if (m := self._mirror.mapping(size)) is not None:
            return m
        shown = self._mirror.show(size)
        self._mirror_moved()
        if isinstance(shown, str):
            return shown
        return self._mirror.mapping(size) or "the phone mirror is not on screen"

    async def op(self, cmd: Command, alive: Callable[[], bool]) -> Done:
        """An OPS verb, after the gate cleared it and under the batch's lease (`alive` goes False on a stop or a
        takeover, and the op stops early):
          open "App"     apps.resolve over self.apps: several hits are listed and none opens; the target is refused by
                         apps.refusal before any adb call; Adb.launcher + Adb.start; waits (3 s) for it in front.
          transfer "p"   the user's file rules, then _transfer.plan / run; the note says where it went and how big.
          transfer clipboard      the laptop's copied picture saved in ~/Pictures/Do It, then sent as transfer "p".
          home | back | recents   Adb.key; refused while the phone is locked or the app in front is unknown.
          mirror on | off         Do It's own mirror shown, or its scrcpy child ended (never the user's scrcpy).
          mirror left | center | right   the mirror shown and moved to that side of the screen (on_mirror is told).
        `open`, `home`, `back` and `recents` read the app in front after the last act and refuse on a locked phone or
        an unknown app; `alive` is read before every adb call that changes the phone. Marks the op's end, so the next
        act reads the app in front after it."""
        try:
            return await asyncio.to_thread(self._op, cmd, alive)
        except (AdbError, Unavailable) as exc:
            return Done(error=str(exc))

    def _op(self, cmd: Command, alive: Callable[[], bool]) -> Done:
        with self._act():
            if not alive():
                return Done(error=STOPPED)
            if cmd.verb == "transfer" and cmd.args.get("clipboard"):
                saved = _transfer.from_clipboard(Path.home())
                return Done(error=saved) if isinstance(saved, str) else self._transfer(str(saved), alive)
            if cmd.verb == "transfer":
                return self._transfer(cmd.args["path"], alive)
            if cmd.verb == "open":
                return self._open_app(cmd.args["app"], alive)
            if cmd.verb == "mirror":
                return self._mirror_line(cmd.args["on"], cmd.args.get("at"))
            if why := self._front(alive):
                return Done(error=why)
            self._adb.key(cmd.verb)
            return Done(note=PRESSED[cmd.verb])

    def _mirror_line(self, on: bool, at: str | None = None) -> Done:
        mirror = self._mirror
        if mirror is None:
            return Done(error="there is no phone mirror")
        if not on:
            mirror.close()
            self._tell_mirror(None)
            return Done(note="the phone mirror is closed")
        shown = mirror.show(self._screen()) if at is None else mirror.move(self._screen(), at)
        self._mirror_moved()
        return Done(error=shown) if isinstance(shown, str) else Done(note=MIRRORED[at])

    def _since(self) -> float | None:
        """Where a reading for the next phone act must begin: after the last act, and not before this batch came in."""
        acted, began = self._acted, self._began
        return began if acted is None else acted if began is None else max(acted, began)

    def _front(self, alive: Callable[[], bool]) -> str:
        """Why an op may not put anything on the phone now, read after the last act and the batch's start; "" when it
        may."""
        now = self.now(self._since())
        if not alive():
            return STOPPED
        if now.foreground.locked:
            return LOCKED
        return UNKNOWN_APP if now.app is None else ""

    def _open_app(self, said: str, alive: Callable[[], bool]) -> Done:
        hits = resolve(said, self.apps)
        if not hits:
            return Done(error=f'no app called "{said}" on the phone')
        if len(hits) > 1:
            return Done(error=f'several apps on the phone match "{said}": {", ".join(a.named() for a in hits[:8])}. '
                              "None was opened: open one by its full name")
        app = hits[0]
        if why := self._front(alive):
            return Done(error=why)
        if (r := refusal(app, self.rules())) is not None:
            return Done(error=r.why)
        component = self._adb.launcher(app.package)
        if not alive():
            return Done(error=STOPPED)
        self._adb.start(component)
        end = time.monotonic() + OPEN_WAIT_S
        while alive() and time.monotonic() < end:
            got = self._foreground.read(time.monotonic())
            if got.app is not None and got.app.package == app.package:
                return Done(note=f"{app.named()} is open on the phone")
            time.sleep(OPEN_POLL_S)
        if not alive():
            return Done(error=f"stopped before {app.named()} came to the front")
        return Done(note=f"{app.named()} was started on the phone but is not in front yet: look again")

    def _transfer(self, said: str, alive: Callable[[], bool]) -> Done:
        home = Path.home()
        first = _transfer.plan(said, home, {})
        if isinstance(first, str):
            return Done(error=first)
        if why := self._file_refusal(said, first.local, home):
            return Done(error=why)
        p = _transfer.plan(said, home, _transfer.sizes(self._adb, _transfer.candidates(first.local.name)))
        if isinstance(p, str):
            return Done(error=p)
        sent = _transfer.run(self._adb, p, alive)
        there = sent.remote.removeprefix("/sdcard/")
        return Done(note=f"{there} on the phone ({sent.size / 1e6:.1f} MB), in its gallery"
                         + ("" if sent.pushed else "; it was there already"))

    def _file_refusal(self, said: str, local: Path, home: Path) -> str:
        """Why this laptop file must not go to the phone: a file or folder the user's rules name, a secret in its path,
        or a hidden folder (where settings and keys live). "" when it may."""
        rules = self.rules()
        for text in (said, str(local)):
            if hit := rules.text(text):
                return broken(hit[0], f'"{hit[1][:60]}" is what it covers')
        if what := next(filter(None, map(secret_in, Path(said).parts)), None):  # a whole path reads as one long key
            return f"that path holds {what}: {NEVER_SECRET}"
        if any(part.startswith(".") for part in local.relative_to(home.resolve()).parts):
            return "Do It sends nothing from a hidden folder to the phone: settings and keys live there"
        return ""

    def engaged(self) -> bool:
        """A phone batch is running, or one ended less than ENGAGED_S ago: only then is a finger a takeover."""
        idle = self._idle
        return self._acting > 0 or idle is not None and time.monotonic() - idle < ENGAGED_S

    def release(self) -> None:
        """Stop and takeover: touch UP and key UP (the port's release_held), adb ops in flight killed (Adb.cancel).
        Sync, idempotent, any thread, never waits on the phone. Session.stop calls it first."""
        self._adb.cancel()  # first: an adb input in flight holds the port's lock until it ends
        port = self.port
        if port is not None:
            port.release_held()

    def close(self) -> None:
        """App exit: release, stop the watches and the eyes, close the link (our server, ffmpeg, the forward), close
        the mirror, Adb.close. Every process by its tracked handle. Idempotent, any thread."""
        self.release()
        self._drop()
        mirror, self._mirror = self._mirror, None
        if mirror is not None:
            mirror.close()
            self._tell_mirror(None)
        self._adb.close()


def hidden(now: PhoneNow) -> str:
    """Why a picture taken with `now` in front may not be seen: a hiding fence, or an app that cannot be told."""
    r = now.refusal
    return r.why if r is not None and (r.hides or r.fence is Fence.UNKNOWN) else ""


def desk_mirror(serial: str, max_size: int, title: str, corner: float | None) -> Mirror | None:
    """The mirror on this desktop: scrcpy as a tracked child, its window found and placed via Hyprland or KWin."""
    from ..linux import desktop

    kind = desktop()
    if kind not in ("hyprland", "kde"):
        return None

    def spawn(argv: list[str]) -> subprocess.Popen:
        env = {**os.environ, "SDL_RENDER_VSYNC": "0"}
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=env)

    if kind == "kde":
        from ..linux import kwin

        return Mirror(serial, max_size, spawn=spawn, clients=kwin.clients, monitors=kwin.monitors,
                      place_window=kwin.place_window, title=title, corner=corner)

    from ..linux import hyprland

    def dispatch(command: str) -> str:
        path = hyprland.socket_path()
        if path is None:
            raise RuntimeError("Hyprland is not running")
        if (reply := hyprland.order(f"/dispatch {command}", path)) != "ok":
            raise RuntimeError(f"hyprland refused {command!r}: {reply}")
        return reply

    return Mirror(serial, max_size, spawn=spawn, clients=lambda: hyprland.ask("j/clients"), dispatch=dispatch,
                  monitors=lambda: hyprland.ask("j/monitors"), title=title, corner=corner)
