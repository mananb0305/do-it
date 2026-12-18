"""One phone batch's sink, gate and aim: the laptop's (server/dispatch.py, server/aim.py) with the phone's eyes, hands
and fence in place of the desktop's. Private to do_it.phone; Phone.rig builds them per batch.

The gate keeps WireGate's whole path (tier 1, the second look, the card, the look again after a yes) and changes
only where it reads: the window is the app in front on the phone, the screen is the phone's ring, there is no laptop
pointer in a phone picture, and the card's ring is drawn round the target on the mirror (or, with no mirror on
screen, the card asks unanchored). The sink runs touches through the phone's InputPort, OPS through Phone.op, and
draws on the mirror.
"""
from __future__ import annotations

import asyncio
import time

from ..act.events import DryRunBackend
from ..act.mapping import Mapping
from ..act.port import INPUT_VERBS, ExecResult, Granted, InputPort
from ..commands import SHOW_VERBS
from ..safety.consequence import Control
from ..safety.rules import Deny, check
from ..safety.safeguard import StaleLook
from ..server.aim import ACTS, CLICKS, Aim
from ..server.confirm import anchor_of, moved
from ..server.dispatch import WireGate, WireSink
from ._adb import AdbError, Unavailable
from ._hands import plan_phone, swiped
from ._link import LinkFailed
from ._wire import Size
from .phone import HANDS, OPS

TOUCH_VERBS = INPUT_VERBS - {"wait"}  # what the fence refuses: anything that reaches the phone's screen as input


class PhoneAim(Aim):
    """Aim on the phone's ring: a tap planned on the look `Phone.look` last returned is not sent when its target
    changed in the phone's newest frame before the batch's first act. Busy tiles (a playing preview) are left out."""

    def __init__(self, phone) -> None:
        super().__init__()
        self.phone = phone

    def seen(self, s) -> None:
        self.planned = self.phone._shown_frame()

    async def check(self, cmd, frame) -> bool:
        frame = self.planned or frame
        if cmd.verb not in ACTS:
            return False
        eyes = self.phone._eyes
        now = self.mark or eyes.newest()
        if cmd.verb in CLICKS and now is not None and now is not frame:
            at = Mapping.for_frame(frame).to_global(cmd.args["x"], cmd.args["y"])
            if await asyncio.to_thread(moved, frame, now, anchor_of(at, frame, None), eyes.busy()):
                self.said = f"The target at {cmd.args['x']:g},{cmd.args['y']:g} changed before the tap; look again."
                return True
        self.mark = self.mark or now  # this is the batch's first act: what changes after it is its own doing
        return False


class PhoneSink(WireSink):
    on = "phone"

    def __init__(self, session, phone, lease, actor) -> None:
        super().__init__(session, lease=lease, actor=actor)
        self.phone = phone
        self.live = session.mode == "drive"
        port = phone.port if self.live else InputPort(DryRunBackend(), clock=session.clock, live=False,
                                                      planner=plan_phone)
        self.hands = Granted(port, session.authority, lease)
        self.aim = PhoneAim(phone)

    async def run(self, cmd, frame, allowed=None):
        s, phone = self.s, self.phone
        self.stamps = {"gate_end": s.clock.now()}
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb in ("task", "note"):
            await s.publish_tasks()
        if cmd.verb in SHOW_VERBS:
            return await self.draw(cmd, frame)
        if self.live and cmd.verb in HANDS and (why := phone._untouchable() or await self.fenced(cmd)):
            return ExecResult(cmd, error=f"refused: {why}")
        if cmd.verb in OPS:
            if not self.live:
                return ExecResult(cmd, posted_t=s.clock.now(), note="not run: dry-run")
            lease = self.hands.lease
            done = await phone.op(cmd, (lambda: lease.alive) if lease is not None else (lambda: True))
            return ExecResult(cmd, posted_t=s.clock.now(), error=done.error, note=done.note)
        if not self.live or cmd.verb not in INPUT_VERBS:
            return await self.hands.execute(cmd, frame, allowed)
        if await self.aim.check(cmd, frame):
            return ExecResult(cmd, error="stale_target")
        with phone._act():
            try:
                res = await self.hands.execute(cmd, frame, allowed)
            except (AdbError, LinkFailed, Unavailable) as exc:  # the phone went away: perform let go of what it held
                res = ExecResult(cmd, error=str(exc))
            if why := await phone.sent():
                res.error, res.injected = res.error or why, False
        if res.post_times:
            self.stamps.update(first_event=res.post_times[0], last_event=res.post_times[-1])
        return res

    async def fenced(self, cmd) -> str:
        """Why a touch may not reach the phone now, read after the previous act ended (an act that opened a banking
        app makes this one refuse). OPS judge their own target in Phone.op."""
        if cmd.verb in OPS:
            return ""
        try:
            now = await asyncio.to_thread(self.phone.now, self.phone._since())
        except Unavailable as exc:
            return exc.reason
        return now.refusal.why if now.refusal is not None else ""

    async def draw(self, cmd, frame):
        """Ink on the mirror, where the user watches the phone."""
        s = self.s
        if s.ink is None:
            return ExecResult(cmd, error="drawing needs the desktop app")
        mapping = await asyncio.to_thread(self.phone._mirrored, Size(frame.width, frame.height))
        if isinstance(mapping, str):
            return ExecResult(cmd, error=mapping)
        s.ink.apply([cmd], mapping)
        return ExecResult(cmd, posted_t=s.clock.now())


class PhoneGate(WireGate):
    def __init__(self, session, phone, sink, actor) -> None:
        super().__init__(session, sink, actor)
        self.phone = phone
        self.started = time.monotonic()  # when the batch came in

    @property
    def ring(self):
        return self.phone._eyes.ring

    def since(self) -> float:
        """Where a reading of the app in front must begin: after the last phone act, and not before this batch."""
        acted = self.phone._acted
        return self.started if acted is None else max(acted, self.started)

    def where(self, point):
        return self.phone.now(self.since()).where()

    def allow(self, cmd, frame, v, where=None):
        """A scroll on the phone is a finger's swipe (_hands.swiped), so it is cleared as that drag, not as a wheel."""
        return super().allow(swiped(cmd) if cmd.verb == "scroll" else cmd, frame, v, where)

    def read_control(self, cmd, frame):
        if cmd.verb in ("click", "double"):
            return Control(name=cmd.args.get("target", ""))
        return Control(password=self.phone.password_focused())

    async def pointer(self):
        return None  # the laptop's pointer is never drawn into a phone picture

    def drawn(self):
        return []

    async def card_anchor(self, anchor, at, frame):
        """The card's ring round the target on the mirror; with no mirror on screen, or for a key, unanchored (as the
        checkpoint's card is)."""
        s = self.s
        m = await asyncio.to_thread(self.phone._mirrored, Size(frame.width, frame.height)) if at is not None else None
        if m is None or isinstance(m, str):
            return anchor_of(None, s.ring.newest(), s.ink.window())
        (x0, y0), (x1, y1) = m.to_global(anchor[0], anchor[1]), m.to_global(anchor[0] + anchor[2], anchor[1] + anchor[3])
        return (x0, y0, x1 - x0, y1 - y0)

    async def fresh_frame(self, since):
        if (newest := self.ring.newest()) is not None and newest.t >= since:
            return newest
        try:
            return await asyncio.to_thread(self.phone._eyes.snap)
        except TimeoutError:
            return None

    async def fenced(self, since: float) -> str:
        """Why the app in front on the phone refuses touches, from a reading begun after `since`; "" when it does not."""
        try:
            now = await asyncio.to_thread(self.phone.now, since)
        except Unavailable as exc:
            return exc.reason
        return now.refusal.why if now.refusal is not None else ""

    async def tier1(self, cmd, frame, held, rules=check):
        """The fence first, read after the last phone act: a touch in an app the model may not see (or a locked phone,
        or an app that cannot be told) is refused before anything is judged, so no picture of it reaches a second
        look."""
        if self.live and cmd.verb in TOUCH_VERBS and (why := await self.fenced(self.since())):
            return Deny(why), None
        return await super().tier1(cmd, frame, held, rules)

    async def fresh_look(self, cmd, frame):
        """The second look looks again only at an app the model may see, read before and after the new picture."""
        if why := await self.fenced(self.since()):
            raise StaleLook(why)
        fresh = await super().fresh_look(cmd, frame)
        if fresh is not None and (why := await self.fenced(self.s.clock.to_mono(fresh.t))):
            raise StaleLook(why)
        return fresh
