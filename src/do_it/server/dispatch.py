"""Per-run bridge from the streaming planner to an acknowledging client."""

import asyncio
import logging
import sys
import time
import uuid
from io import BytesIO

from PIL import Image
from ..act.port import ExecResult, Granted, InputPort
from ..act.events import DryRunBackend
from ..act.mapping import Mapping
from ..brain.loop import Brain
from ..clock import ActionTiming, stamp
from ..commands import MUTATING, POINTER, SHOW_VERBS, Command, Rejected, parse_line
from ..config import DEFAULT_PROTECTED_APPS
from ..reflex import parse, see
from ..control import Grant, Lease, Refused, Release
from ..safety.consequence import Consequence, Control, Where, WindowUnreadable, describe
from ..safety.safeguard import TEST_MODE, Gate, StaleLook
from . import effect
from .aim import Aim
from .confirm import NO_OVERLAY, anchor_of, moved

LOOK_AGAIN_S = 2.5  # how long to wait for a frame taken after the yes, when none can be taken at once
CUT = " (cut: the user said something)"  # after a line the user's words cut before it ran


def target(cmd, frame):
    if cmd.verb not in POINTER:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


def stale(cmd, frame, latest, now):
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


class WireGate(Gate):
    def __init__(self, session, sink=None, actor="claude"):
        self.s = session
        self.sink = sink
        super().__init__(session.safeguard, actor, live=session.mode != "dry-run", held=session.held)

    @property
    def ring(self):
        """The frames this gate judges on: the session's, or the phone's (Phone.rig)."""
        return self.s.ring

    def where(self, point):
        """The window under `point`, or with the keyboard when None: on the phone, the app in front there."""
        return self.s.where(point)

    async def pointer(self):
        """Where the real pointer is drawn into a frame (screen logical pixels), or None."""
        return await asyncio.to_thread(self.s.pointer_box)

    def drawn(self):
        """Do It's own cursor, tag and island, which are not the target changing."""
        return self.s.drawn()

    async def card_anchor(self, anchor, at, frame):
        """What the card's ring goes round: on the laptop, the target's own anchor."""
        return anchor

    def tabbed(self):
        return frozenset(self.s.tabbed)

    def test_mode(self):
        return self.s.cfg.consequences not in ("ask", "said")

    def sends_when_asked(self):
        """Only where a card could have been shown: with no overlay "said" is "ask", which refuses."""
        s = self.s
        return s.cfg.consequences == "said" and s.local and s.ink is not None and bool(s.ink.answers)

    def read_where(self, cmd, frame):
        """On this desktop the windows decide what needs a second look: the one under the target, or with the keyboard."""
        if not self.s.local:
            return Where()
        return self.where(self.point_of(cmd, frame))

    def read_control(self, cmd, frame):
        """What accessibility says the act lands on, on Hyprland: the button at a click, or for a key or typed text
        whether the keyboard is in a password field, found by focus or else at the last click."""
        s = self.s
        if not s.local or s.atspi is None:
            return Control()
        if cmd.verb in ("click", "double"):
            at = self.point_of(cmd, frame)
            return Control(name=s.atspi.button_name(*at)) if at else Control()
        return Control(password=s.atspi.password_field(self.sink.hands.port.at if self.sink else None))

    def held_keys(self):
        """What the port really holds: a key held in one call is still down in the next."""
        if not self.s.local:
            return self.held
        h = self.sink.held
        return {*h.keys, "mouse"} if h.button else set(h.keys)

    def point_of(self, cmd, frame):
        """Where the act lands, in screen logical pixels: where a drag ends, where the pointer is for hold mouse.
        None for keys, and when it is not known."""
        a = cmd.args
        if cmd.verb in ("hold", "release") and a["key"] in ("mouse", "all"):
            return self.sink.hands.port.at
        if frame is None or not ("x" in a or "x2" in a):
            return None
        return Mapping.for_frame(frame).to_global(a.get("x2", a.get("x")), a.get("y2", a.get("y")))

    def entry(self, cmd, frame, where, t1, asked_for=""):
        """A held mouse let go is shown at the place it is let go: what a drag lands on decides what it does."""
        e = super().entry(cmd, frame, where, t1, asked_for)
        if frame is not None and cmd.verb == "release" and cmd.args["key"] in ("mouse", "all") and self.s.local:
            at = self.point_of(cmd, frame)
            e.at = Mapping.for_frame(frame).to_shot(*at) if at else None
        return e

    def test_only(self, verdict):
        """A send, delete, pay or post that is only shown."""
        return verdict.consequence is not None and Consequence(verdict.consequence).real and self.test_mode()

    async def ask(self, cmd, verdict, review):
        s = self.s
        if s.local:
            return await self.ask_here(cmd, verdict, review)
        if self.test_only(verdict):
            return TEST_MODE
        key = uuid.uuid4().hex
        await s.label("Waiting for you")
        approved = await s.request(
            key,
            "confirm.request",
            60,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=cmd.raw + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=60,
        )
        await s.label("Working")
        return "" if approved is True else "the user said no"

    async def ask_here(self, cmd, verdict, review):
        """Ring the target on the overlay, ask, and on yes hand the sink the fresh lease for this one act. Returns why
        not, or "" for yes."""
        s = self.s
        test = self.test_only(verdict)
        if not (s.ink and s.ink.answers):
            return TEST_MODE if test else NO_OVERLAY
        frame = verdict.frame or self.ring.newest()
        at = self.point_of(cmd, frame)
        try:
            where = verdict.where or await asyncio.to_thread(self.where, at)
        except WindowUnreadable:
            where = Where()  # it only names the card
        text = verdict.question or f"Do this?\n{describe(cmd)}{where.named()}"
        anchor = anchor_of(at, frame, s.ink.window())
        card = await self.card_anchor(anchor, at, frame)
        lease = self.sink.hands.lease
        granted = lease is None
        if granted:
            lease = s.authority.post(Grant()).lease
            if isinstance(lease, Refused):
                return lease.reason
        try:
            pointers = [await self.pointer(), *self.drawn()]
        except BaseException:
            if granted:
                s.authority.post(Release(lease.epoch))
            raise
        outcome = await s.asker.ask(s.ink, lease, text, card, accept=not test, review=None if test else review)
        if not isinstance(outcome, Lease):
            return outcome
        try:
            pointers.append(await self.pointer())
            why = await self.looks_the_same(at, where, frame, anchor, [p for p in pointers if p])
        except BaseException:
            s.authority.post(Release(outcome.epoch))
            raise
        if why:
            s.authority.post(Release(outcome.epoch))
            return why
        self.sink.hands.lease = outcome
        return ""

    async def fresh_look(self, cmd, frame):
        """The screen around the target, when it no longer looks as it did in `frame`."""
        s = self.s
        at = self.point_of(cmd, frame) if s.local else None
        if at is None:
            return None
        pointers = [p for p in [await self.pointer(), *self.drawn()] if p]
        after = await self.fresh_frame(s.clock.now())
        if after is None:
            raise StaleLook("could not look at the screen again to check the target had not moved")
        return after if moved(frame, after, anchor_of(at, frame, None), pointers) else None

    async def looks_the_same(self, at, was, before, anchor, pointers):
        """Why not to act after all, or "" when the target is where the question put it."""
        s = self.s
        since = s.clock.now()
        if at is None:
            try:
                here = await asyncio.to_thread(self.where, None)
            except WindowUnreadable as exc:
                return str(exc)
            return "" if not was.address or (here.address, here.title) == (was.address, was.title) else \
                "the window with the keyboard changed since the question (another window, or another tab in it)"
        after = await self.fresh_frame(since)
        if after is None:
            return "could not look at the screen again to check the target had not moved"
        if moved(before, after, anchor, pointers):
            return "the target moved or changed since the question, so nothing was clicked"
        return ""

    async def fresh_frame(self, since):
        """The screen as it is now: the newest frame when it was taken after `since`, else one taken at once, past the
        capture gate, which on a still screen would not keep one until its heartbeat."""
        s = self.s
        if (newest := s.ring.newest()) is not None and newest.t >= since:
            return newest
        if s.capture is not None:
            try:
                return await asyncio.to_thread(s.capture.snap)
            except Exception:
                pass
        return await s.ring.wait_for(lambda f: f.t >= since, LOOK_AGAIN_S)

    async def finalize(self, cmd, a):
        v = await super().finalize(cmd, a)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            tier=v.tier,
            reason=v.reason,
        )
        return v


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = ("The Demo model is scripted and runs in dry-run only. "
               "Switch to Dry-run, or pick a real model for Background or Drive.")

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


def is_reflex(line: str) -> bool:
    return line.lower().split(None, 1)[:1] == ["reflex"]


class WireSink:
    on = ""  # "phone" in the phone's sink (Phone.rig): its lines are parsed with the phone's verbs

    def __init__(self, session, scripted=False, lease=None, actor="claude"):
        self.actor = actor
        self.live = session.input is not None and session.mode == "drive" and not scripted
        port = session.port if self.live else InputPort(DryRunBackend(), clock=session.clock, live=False)
        self.hands = Granted(port, session.authority, lease)
        self.lent = lease is not None  # a batch holds this lease and releases it
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.stamps = {}  # session times for the command running now: gate end, first and last OS event
        self.still = None  # the line that changed nothing on screen: the batch ends after it
        self.aim = Aim()  # a model's click whose target changed since the look is not sent: the batch ends there

    @property
    def held(self):
        return self.hands.held

    def release_all(self):
        return self.hands.release_all()

    async def execute(self, cmd, frame, allowed=None):
        try:
            return await self.run(cmd, frame, allowed)
        finally:
            if not self.lent and (lease := self.hands.lease):
                self.hands.lease = None
                self.s.authority.post(Release(lease.epoch))  # the lease a yes granted for this one act

    async def app_op(self, cmd):
        """`open` and `focus`: no keys or clicks, so no lease is spent; the wait for a window ends if the hands are taken back."""
        s = self.s
        if not (s.local and sys.platform.startswith("linux")):
            return ExecResult(cmd, error=f"{cmd.verb} needs the Do It app on this desktop")
        lease = self.hands.lease
        alive = (lambda: lease.alive) if lease is not None else (lambda: True)
        if "url" in cmd.args:
            out = await s.apps.open_url(cmd.args["url"], live=self.live, alive=alive)
            return ExecResult(cmd, posted_t=s.clock.now(), error=out.error, note=out.note)
        method = s.apps.open if cmd.verb == "open" else s.apps.focus
        out = await method(cmd.args["app"], live=self.live, alive=alive)
        return ExecResult(cmd, posted_t=s.clock.now(), error=out.error, note=out.note)

    async def tabbing(self, cmd):
        """A Tab counts when it is tried, held, or cut off before it is up: the keyboard may have moved onto a button."""
        s, a = self.s, cmd.args
        if cmd.verb == "press" and "tab" in a["keys"] or cmd.verb == "hold" and a["key"] == "tab" \
                or cmd.verb == "type" and "\t" in a["text"]:
            try:
                s.tabbed.add((await asyncio.to_thread(s.where, None)).address)
            except WindowUnreadable:
                s.tabbed.add("*")

    async def clicked(self, cmd, frame):
        """Only a click puts the keyboard on the field under it, in the window it is in."""
        s, a = self.s, cmd.args
        if s.tabbed and cmd.verb in ("click", "double", "drag"):
            try:
                s.tabbed.discard((await asyncio.to_thread(s.where, Mapping.for_frame(frame).to_global(a["x"], a["y"]))).address)
            except WindowUnreadable:
                pass

    async def window(self) -> str:
        """The window with the keyboard, for telling one act from the same act in another window."""
        try:
            return (await asyncio.to_thread(self.s.where, None)).address
        except WindowUnreadable:
            return ""

    async def watch(self, cmd, frame, before, sig):
        """Wait until the screen shows the line did something, or that it did not; remember a line that did not."""
        s = self.s
        s.effect_t, since = s.clock.now(), time.monotonic()
        mine = s.ours(before.capture_mono)

        def ignore():
            now = s.ours(before.capture_mono)
            return None if mine is None or now is None else effect.boxes(mine + now, frame, before.width, before.height)

        lease = self.hands.lease
        alive = (lambda: lease.alive) if lease is not None else (lambda: True)
        if await asyncio.to_thread(effect.still, s.capture.feed, before, since, ignore, alive):
            s.tried.add((sig, await self.window()))
            self.still = cmd.as_written

    def presser(self, cmd):
        """How a model's plain left click is pressed without the pointer (linux/atspi.py press_at), or None: only on
        Hyprland, live, and never in a protected app, Konsole and Orca whatever the settings say."""
        s, a = self.s, cmd.args
        if s.press_at is None or not self.live or cmd.verb != "click" or a.get("button", "left") != "left" \
                or a.get("count", 1) != 1:
            return None
        protected = (*s.cfg.protected_apps, *DEFAULT_PROTECTED_APPS)
        return lambda x, y: s.press_at(x, y, protected=protected)

    async def run(self, cmd, frame, allowed=None):
        s = self.s
        self.stamps = {"gate_end": s.clock.now()}
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb in ("task", "note"):
            await s.publish_tasks()
        if cmd.verb == "reflex":
            try:
                await s.arm(**cmd.args, port=self.hands.port, lease=self.hands.lease, actor=self.actor)
            except Exception as exc:
                return ExecResult(cmd, error=f"refused: {exc}")
            return ExecResult(cmd, posted_t=s.clock.now())
        if cmd.verb in ("open", "focus"):
            return await self.app_op(cmd)
        if cmd.verb in SHOW_VERBS:
            if not s.local:
                return ExecResult(cmd, error="drawing needs the desktop app")
            if s.ink is not None:
                s.ink.apply([cmd], Mapping.for_frame(frame))
            return ExecResult(cmd, posted_t=s.clock.now())
        if s.local:
            if self.live and self.aim.mark is None and stale(cmd, frame, s.ring.newest(), s.clock.now()):
                return ExecResult(cmd, error="stale_target")
            if self.live and await self.aim.check(s, cmd, frame):
                return ExecResult(cmd, error="stale_target")
            sig = effect.signature(cmd) if self.live else None
            if sig is not None and any(t == sig for t, _ in s.tried) and (sig, await self.window()) in s.tried:
                return ExecResult(cmd, error=effect.REPEAT)
            await self.tabbing(cmd)
            # Standing orders never come here, and Checks off leaves this on: it is about what the model sees.
            watched = sig is not None and s.capture is not None and effect.judged(cmd)
            before, at = (s.capture.feed.latest(), self.hands.port.at) if watched else (None, None)
            res = await self.hands.execute(cmd, frame, allowed, self.presser(cmd))
            if not res.error:
                if not res.pressed:  # a press through the app's accessibility does not move the keyboard to a field
                    await self.clicked(cmd, frame)
                if before is not None and (res.pressed or self.hands.port.at == at):
                    await self.watch(cmd, frame, before, sig)
            if res.post_times:
                self.stamps.update(first_event=res.post_times[0], last_event=res.post_times[-1])
            return res
        s.validate_mode(s.mode)
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit(
                "ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200
            )
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if point := target(cmd, frame):
            item["target"] = point
        await s.label("Working")
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not reply or reply.get("ok") is not True:
            return ExecResult(
                cmd, error=(reply or {}).get("error") or "no acknowledgement"
            )
        if cmd.verb in MUTATING:
            s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
        return ExecResult(cmd, posted_t=s.clock.now())


log = logging.getLogger(__name__)
HOLD_S = 1.5  # the longest an act line waits for words the user began to say


class SpeechHold:
    """While the user's words are being made out, act lines wait, so "no, wait..." cuts a batch before its next line
    rather than after it. Hands-free listening begins a hold when speech begins while a batch acts, and ends it when
    the words come to nothing or have been told to the session (steered). A hold ends by itself HOLD_S after it began
    and does not grow while it lasts, and no line waits longer than HOLD_S, so a noisy room slows a batch but cannot
    freeze it. A standing order's own clicks and keys never come here: they are not batch lines. On the session's
    loop only."""

    def __init__(self, max_s: float = HOLD_S, clock=time.monotonic):
        self.max_s, self.clock = max_s, clock
        self.until = 0.0  # held until then, unless ended first
        self.waiting: list[asyncio.Future] = []

    @property
    def on(self) -> bool:
        return self.clock() < self.until

    def begin(self) -> None:
        if not self.on:
            self.until = self.clock() + self.max_s

    def end(self) -> None:
        self.until = 0.0
        for waiter in self.waiting:
            if not waiter.done():
                waiter.set_result(None)
        self.waiting.clear()

    async def wait(self) -> float:
        """Until the hold ends, at most max_s; how long that was."""
        begun = self.clock()
        left = min(self.until - begun, self.max_s)
        if left <= 0:
            return 0.0
        waiter = asyncio.get_running_loop().create_future()
        self.waiting.append(waiter)
        try:
            await asyncio.wait_for(waiter, left)
        except asyncio.TimeoutError:
            pass
        finally:
            if waiter in self.waiting:
                self.waiting.remove(waiter)
        return self.clock() - begun


class SessionBrain(Brain):
    batch_lines: list[str] = []

    async def _dispatch(self, cmd, timing, frame, assessment=None):
        s = self.executor.s
        if waited := await s.speech_hold.wait():
            log.info("%s waited %.0f ms for the words the user began to say", cmd.verb, waited * 1000)
        if (lease := self.executor.hands.lease) is not None and s.authority.state.cut_epoch == lease.epoch:
            self.interrupt("the user said something")  # the words came while this line was being judged
        if self.interrupted.is_set() or self.halted:
            if assessment:
                assessment.cancel()
            return
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        await s.emit("computer.safety.started", cmd_id=s.cmd_id)
        await super()._dispatch(cmd, timing, frame, assessment)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        error = timing.extra.get("error")
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            self.interrupt("command rejected")
            if error == "stale_target":
                if not await self.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.halt("no fresh frame")
            else:
                self.halt("command failed or denied")

    async def report(self, timing):
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=timing.extra["cmd_id"],
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    def standing_order(self, line):
        s = self.executor.s
        if not s.local or s.capture is None:
            raise ValueError("a reflex needs this machine's own screen")
        order = parse(line, s.shown_seq)
        example = self.ring.get(order.frame_seq)
        if example is None:
            raise ValueError(f"frame #{order.frame_seq} is gone: look at the screen again, then point at that frame")
        order.must_fit(example.width, example.height)
        look = None
        if not order.keys:
            with Image.open(BytesIO(example.jpeg)) as im:
                look = see.sample(see.image_pixels(im), order.at, order.within)
        return Command("reflex", {"order": order, "look": look, "example": example}, line)

    def cut(self) -> bool:
        """The user's words ended this batch's lease."""
        lease = self.executor.hands.lease
        return lease is not None and lease.owner.state.cut_epoch == lease.epoch

    def cut_note(self) -> str:
        """Which lines of the batch ran and which were cut, for the model; the first of those may have run in part."""
        ran = [line for line in self.confirmed if not line.endswith(CUT)]  # raw() may have listed the cut ones already
        return f"Ran: {'; '.join(ran) or 'nothing'}. Cut: {'; '.join(self.batch_lines[len(ran):]) or 'nothing'}."

    async def raw(self, lines, received=None):
        """`received`: session time the act came in (DO_IT_TIMING); default now."""
        received = self.clock.now() if received is None else received
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        commands = []
        for i, line in enumerate(lines, 1):
            if not is_reflex(line):
                commands.append(parse_line(line, width=frame.width, height=frame.height, on=self.executor.on))
            elif self.executor.on:
                commands.append(Rejected(line, "a standing order works only on the laptop"))
            elif i < len(lines):
                commands.append(Rejected(line, "a reflex must be the last line"))
            else:
                try:
                    commands.append(await asyncio.to_thread(self.standing_order, line))
                except ValueError as exc:
                    commands.append(Rejected(line, str(exc)))
        commands = await self.executor.s.place(commands, frame, on=self.executor.on)  # click @"Name": found now, then a click like any
        bad = [
            f"{line!r}: {c.reason if isinstance(c, Rejected) else 'not a command'}"
            for c, line in zip(commands, lines)
            if not isinstance(c, Command) or "\n" in line or "\r" in line
        ]
        if bad:
            raise ValueError("invalid command batch, nothing was run: " + "; ".join(bad))
        self.executor.s.placed_near = next(
            ((c.args.get("x2", c.args.get("x")), c.args.get("y2", c.args.get("y")))
             for c in reversed(commands) if c.verb in POINTER and ("x" in c.args or "x2" in c.args)),
            None,
        )
        self.task = "Direct commands"
        self.batch_lines = list(lines)
        self.executor.aim.seen(self.executor.s)

        def mono(t):
            return None if t is None else self.clock.to_mono(t)

        frames = [cmd.args.get("example", frame) for cmd in commands]
        assessments = []
        for assessed in await self.gate.batch(list(zip(commands, frames))):
            done = asyncio.get_running_loop().create_future()
            done.set_result(assessed)
            assessments.append(done)
        stamped = []
        for i, cmd in enumerate(commands, 1):
            t = self.clock.now()
            timing = ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t)
            self.executor.stamps = {}
            await self._dispatch(cmd, timing, frames[i - 1], assessments[i - 1])
            marks = self.executor.stamps
            stamped.append(dict(
                verb=cmd.verb,
                verdict=timing.extra.get("verdict"),
                error=timing.extra.get("error"),
                gate_start_mono=mono(t),
                # A denied command never reaches the sink; its gate ends when it is marked dispatched.
                gate_end_mono=mono(marks.get("gate_end", timing.dispatched_t)),
                first_event_mono=mono(marks.get("first_event")),
                last_event_mono=mono(marks.get("last_event")),
            ))
            if self.executor.still is not None:
                self.confirmed.append(effect.no_change(self.executor.still, [c.as_written for c in commands[i:]]))
                break
            if self.executor.aim.said is not None:
                self.confirmed[-1] = self.executor.aim.told([c.as_written for c in commands[i - 1:]])
                break
            if self.interrupted.is_set() or self.timings[-1].extra["verdict"] == "deny":
                if self.cut():
                    self.confirmed += [c.as_written + CUT for c in commands[len(self.confirmed):]]
                break
        stamp("act", mode=self.executor.s.mode, received_mono=mono(received), frame_seq=frame.seq,
              frame_mono=mono(frame.t), commands=stamped)
        return self.confirmed
