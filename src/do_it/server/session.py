"""One app, one task store and at most one acting turn at a time."""

import asyncio
import base64
import collections
import json
import logging
import math
import struct
import sys
import time
import uuid
from dataclasses import asdict, replace
from io import BytesIO
from pathlib import Path

from PIL import Image

from ..act.events import DryRunBackend
from ..act.mapping import Mapping
from ..act.port import InputPort
from ..audio.stt import make_stt
from ..brain import BrainConfig
from ..capture.feed import settle
from ..capture.ring import FrameRing
from ..clock import SessionClock, stamp
from ..commands import POINTER, SHOW_VERBS, Command, Rejected, format_command, parse_line, quote
from ..control import Asked, Authority, Cause, Expire, Fx, Grant, Interrupt, Phase, Refused, Release, Source, refusal
from ..decide import Question, get_decider, judge_decider
from ..ink import Ink
from ..island.board import IslandBoard
from ..news import IslandFacts, Planned, PhoneStatus, on_phone, plain
from ..providers import get_provider
from ..reflex import judged
from ..reflex.run import Running
from ..safety import rules
from ..safety.review import family_of
from ..safety.safeguard import Record, Safeguard
from ..safety.scope import pointed_at
from ..safety.user_rules import covered
from ..tasks import TaskStore
from ..types import Frame
from . import effect
from .confirm import Asker, anchor_of
from .dispatch import DryRunOnly, SessionBrain, SpeechHold, WireGate, WireSink, scripted

HEADER = struct.Struct(">BdI")
REMOTE_SETTLE_QUIET_S = 0.3
REMOTE_SETTLE_MAX_S = 2.0
# The first frame can wait on the desktop's screen-share dialog.
FIRST_FRAME_S = 60.0
# Claude Code drops a tool call that is silent for 300 s, and an HTTP client may give up after 60.
REFLEX_REPLY_S = 50.0
REFLEX_BUSY = "busy: the reflex is still running; observe waits for it to end"
LOOK_BUDGET_S = 0.08  # reading the controls listed with a look
PLACE_BUDGET_S = 0.15  # reading them to place a click by name: the whole window, or no click
NUMBERS_S = 9.0  # how long the badges of "show numbers" show, and "click 7" means the seventh
NUMBERED_MAX = 40
CHECKPOINT_ACTS = 80  # in the app, a request that has made this many acts waits for the user's Yes to go on, and again
MODES = {"dry-run", "background", "drive"}
IDEMPOTENCY_MAX = 128
IDEMPOTENCY_TTL_S = 60.0
log = logging.getLogger(__name__)


class StaleStateError(ValueError):
    """Caller passed a state_id whose device, size, or foreground window drifted."""


class InFlightError(ValueError):
    """Caller reused an idempotency_key while that request is still executing."""


def _encode_focus(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii").rstrip("=") if key else ""


def _decode_focus(token: str) -> str:
    if not token:
        return ""
    padded = token + "=" * (-len(token) % 4)
    try:
        return base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True).decode("utf-8")
    except Exception as exc:
        raise StaleStateError("invalid state_id") from exc


def mint_state_id(device: str, seq: int, focus_key: str, width: int, height: int) -> str:
    return f"{device}:{int(seq)}:{int(width)}x{int(height)}:{_encode_focus(focus_key)}"


def parse_state_id(state_id: str) -> tuple[str, int, int, int, str]:
    parts = state_id.split(":", 3) if isinstance(state_id, str) else []
    if len(parts) != 4:
        raise StaleStateError("invalid state_id format")
    device, seq_raw, size_raw, focus_tok = parts
    if device not in {"desktop", "phone"}:
        raise StaleStateError(f"invalid state_id device: {device!r}")
    try:
        seq = int(seq_raw)
        w_raw, h_raw = size_raw.split("x", 1)
        w, h = int(w_raw), int(h_raw)
    except Exception as exc:
        raise StaleStateError("invalid state_id dimensions") from exc
    return device, seq, w, h, _decode_focus(focus_tok)


def pointer_target(lines):
    for line in reversed(lines):
        cmd = parse_line(line)
        if isinstance(cmd, Command) and cmd.verb in POINTER and "control" not in cmd.args:
            a = cmd.args
            return (a["x2"], a["y2"]) if "x2" in a else (a["x"], a["y"])
    return None


def unusable(exc):
    """A phone that cannot be used (do_it.phone.Unavailable) as the model's error: the reason, and the user's fix."""
    return ValueError(f"{exc.reason}. Tell the user to {exc.fix}; do not retry" if exc.fix else exc.reason)


class BothHands:
    """The one Authority's hands when a phone is enabled: a stop, a takeover or the user's words let go of what the
    laptop's port and the phone hold, at once, on the caller's thread (control.Hands)."""

    def __init__(self, port, phone):
        self.port, self.phone = port, phone

    @property
    def last_post_mono(self):
        return self.port.last_post_mono

    def release_held(self, put_back=False):
        self.phone.release()
        return self.port.release_held(put_back)


class Session:
    def __init__(self, cfg, ws=None, drive=False, app=False):
        self.ws = ws
        self.local = ws is None
        # `do-it mcp --live`: this local session clicks and types on this machine.
        self.drive = drive and self.local
        self.app = app
        self.input = None
        self.windows = None  # point -> the window there (linux.hyprland.window_at), once the desk is known
        self.stacked = None  # () -> the windows on screen, bottom to top (linux.hyprland.stack), once the desk is known
        self.cursor = None  # () -> where the real pointer is (linux.hyprland.cursor_at), once the desk is known
        self.press_at = None  # a model's plain click pressed without the pointer (linux.atspi.press_at), on Hyprland
        self.atspi = None  # what the safeguard asks accessibility (linux.atspi password_field, button_name), on Hyprland
        self.controls = None  # the named controls of the window in front (linux.atspi.scan), on Hyprland
        self.numbered = (0.0, ())  # (when, ((name, nth), ...)): the controls "show numbers" badged, for "click 7"
        self.monitor = None
        self.on_kill = None
        self.cfg = cfg
        self.id = "s_" + uuid.uuid4().hex
        self.clock = SessionClock()
        self.port = InputPort(DryRunBackend(), clock=self.clock, live=False)
        self.port.focused = lambda: self.where(None)
        self.phone = None  # the user's phone (do_it.phone.Phone) when cfg.phone_enabled; every phone hook is `if self.phone`
        self.phone_apps = ()  # the phone's app list the user's rules were last understood with
        if cfg.phone_enabled and self.local:
            from ..config import PHONE_PROTECTED_APPS
            from ..phone import Phone

            cfg.protected_apps = list(dict.fromkeys([*cfg.protected_apps, *PHONE_PROTECTED_APPS]))
            self.phone = Phone(cfg, rules=lambda: self.safeguard.rules, on_touch=self.on_phone_touch, clock=self.clock,
                               on_mirror=self.on_mirror)
        self.authority = Authority(BothHands(self.port, self.phone) if self.phone else self.port)
        self.asker = Asker(self.authority, cfg.confirm_timeout_s)
        self.safeguard = Safeguard(cfg, Record(Path(cfg.data_dir) / "actions.log"))
        try:
            self.authority.subscribe(self.on_transition, asyncio.get_running_loop())
        except RuntimeError:
            pass
        self.ring = FrameRing(cfg.ring_size)
        db_path = Path(cfg.data_dir) / "tasks.sqlite" if getattr(cfg, "persist_tasks", False) else ":memory:"
        self.tasks = TaskStore(db_path, session=self.id)
        self.mode = "dry-run"
        self.modes = {"dry-run"}
        self.consent = False
        self.serial = 0
        self.pending = {}
        self.audio = bytearray()
        self.job = None
        self.acts = 0  # the acts of the request in progress
        self.running = None  # the brain of the batch that is acting
        self.speech_hold = SpeechHold()  # its next line waits while the user's words are made out
        self._apps = None
        self.space = None  # Do It's own workspace (linux.hyprland.Space), made with the launcher on Hyprland
        self.capturing = asyncio.Lock()  # one start of the capture, whoever asks first
        self.current = None
        self.reflex: Running | None = None
        self._hands_free = False
        self.spoke = False  # the user said something since this batch was granted
        self.tabbed: set[str] = set()  # windows where Do It pressed Tab since its last click or typed text there
        self.shown_seq = None
        self.stopping = False
        self.stopped = set()
        self.state = {}
        self.held = set()
        self.status = "Listening"
        self.fresh_after = None
        self.acted_t = None  # session time the last `act` finished
        self.effect_t = None  # session time the batch's last line began to be watched for its effect, if it was
        self.tried = set()  # (signature, window) of act lines that changed nothing on screen in this request
        self.looked = None  # the last screen the model got as a picture in this request
        self.acted_near = None
        self.placed_near = None
        self.capture = None
        self.transcription = None
        self.display = 0
        self.live = None
        # Set from session.create when the client limits itself to one app
        # (frames masked and cropped to its windows). The pointer lane needs
        # it: it must never see the whole display.
        self.target_app = None
        self.last_error = None
        self.capabilities = set()
        if self.drive:
            self.mode = "drive"
            self.modes = {"dry-run", "drive"}
            self.consent = True
        self.acted = []  # (t, verb, line) for every acknowledged mutating command
        self._idempotency: collections.OrderedDict[str, tuple[float, object]] = collections.OrderedDict()
        self._inflight_keys: set[str] = set()
        self.ink: Ink | None = None
        self.island = IslandBoard()  # where our own surfaces are; Host swaps in the app's, whose island writes it
        self.tell = None  # the app's news channel (news.Tell), set by Host; None outside the app
        self.planned: tuple[str, ...] = ()  # the batch acting now, in plain words, for island_facts
        self.media_seq = 0
        self.telemetry = None  # also set by the bench for planner runs
        if getattr(cfg, "log_sessions", False):
            from ..telemetry import Telemetry

            self.telemetry = Telemetry(cfg.runs_dir, self.clock, session_id=self.id)

    async def emit(self, kind, **data):
        if self.ws is not None:
            await self.ws.send(
                json.dumps(
                    dict(
                        type=kind,
                        id="evt_" + uuid.uuid4().hex,
                        session=self.id,
                        ts=self.clock.now(),
                        data=data,
                    ),
                    allow_nan=False,
                )
            )

    async def emit_media(self, kind, payload):
        """Binary frame to the client (kind 3 = agent voice, PCM16 24 kHz)."""
        if self.ws is not None and payload:
            self.media_seq += 1
            await self.ws.send(HEADER.pack(kind, self.clock.now(), self.media_seq) + payload)

    async def label(self, value):
        if value in ("Paused", "Listening"):
            self.held.clear()
        if value != self.status:
            self.status = value
            await self.emit("computer.label.updated", label=value)

    async def request(self, key, kind, timeout, **data):
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self.emit(kind, **data)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self.pending.pop(key, None)

    def resolve(self, key, value):
        future = self.pending.get(key)
        if future and not future.done():
            future.set_result(value)

    def validate_mode(self, mode):
        st = self.authority.state
        if st.phase is Phase.STOPPED:
            how = st.cause.source.value if st.cause else "Esc twice"
            raise ValueError(f"stopped with {how}: {refusal(st)}")
        if mode not in MODES or mode not in self.modes:
            raise ValueError("mode unavailable on this client")
        if mode == "drive" and not self.consent:
            raise ValueError("drive requires explicit app consent")

    def scripted_ok(self, mode):
        """May a scripted model (fake:) send input in `mode`? Dry-run always.
        Otherwise only background mode for a client that limits capture and
        input to one declared app (`target_app`, e.g. FixtureApp in tests
        and benches): events then go to that app's pid and nowhere else."""
        return mode == "dry-run" or (mode == "background" and bool(self.target_app) and not self.local)

    async def create(self, data):
        modes = data.get("modes", [])
        displays = data.get("displays", [])
        if not isinstance(modes, list) or not isinstance(displays, list):
            raise ValueError("invalid session capabilities")
        if displays and (type(displays[0]["id"]) is not int or not 0 <= displays[0]["id"] <= 0xFFFFFFFF):
            raise ValueError("invalid display")
        self.modes = MODES.intersection(modes) | {"dry-run"}
        self.consent = data.get("drive_consent") is True
        self.mode = data.get("mode", "dry-run")
        self.validate_mode(self.mode)
        if data.get("displays"):
            self.display = data["displays"][0]["id"]
        self.capabilities = {c for c in data.get("capabilities", []) if isinstance(c, str)}
        target = data.get("target_app")
        if target is not None and not (isinstance(target, str) and len(target) <= 256 and target.isprintable()):
            raise ValueError("invalid target_app")
        self.target_app = target if isinstance(target, str) and target.strip() else None
        await self.emit(
            "session.created",
            session=self.id,
            brain="do-it/0.2",
            provider=self.cfg.provider,
            decider=self.cfg.decider,
        )
        await self.emit("computer.label.updated", label=self.status)

    def media(self, msg):
        kind, ts, seq = HEADER.unpack_from(msg)
        if not math.isfinite(ts) or ts < 0:
            raise ValueError('invalid timestamp')
        payload = msg[HEADER.size :]
        if kind == 2 and self.live is not None:
            if len(payload) % 2:
                raise ValueError("invalid PCM16")
            self.live.feed_audio(payload)
            return
        if kind == 2:
            if len(payload) % 2 or len(self.audio) + len(payload) > 24000 * 2 * 120:
                self.audio.clear()
                raise ValueError("invalid or oversized PCM16")
            self.audio.extend(payload)
            return
        if kind != 1 or (self.ring.newest() and seq <= self.ring.seq):
            raise ValueError("invalid frame kind or sequence")
        try:
            image = Image.open(BytesIO(payload), formats=["JPEG"])
        except Image.DecompressionBombError as exc:
            raise ValueError("frame too large") from exc
        with image as im:
            if im.width * im.height > 16000000:
                raise ValueError("frame too large")
            im.load()
            w, h = im.size
        prev = self.ring.newest()
        self.ring.push(
            Frame(
                payload,
                w,
                h,
                self.clock.now(),
                changed=not prev or prev.jpeg != payload,
                meta={"client_ts": ts, "display": self.display},
            ),
            seq=seq,
        )

    async def listen(self, pcm):
        try:
            text = await make_stt(self.cfg.stt, self.cfg).transcribe(pcm, 24000)
            if text.strip():
                await self.start(text)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:300]  # local only, for logs and benches
            await self.emit(
                "error", code="audio", message="Cannot transcribe or start task"
            )

    async def receive(self, msg):
        if isinstance(msg, bytes):
            self.media(msg)
            return
        event = json.loads(msg)
        d = event["data"]
        if not isinstance(d, dict):
            raise ValueError("invalid event data")
        match event["type"]:
            case "media.frame.meta":
                if type(d["seq"]) is not int or ("display" in d and (
                    type(d["display"]) is not int or not 0 <= d["display"] <= 0xFFFFFFFF
                )):
                    raise ValueError("invalid frame metadata")
                for f in self.ring.latest(self.cfg.ring_size):
                    if f.seq == d["seq"]:
                        f.meta.update(
                            {
                                k: d[k]
                                for k in ("display", "scale", "changed_rect", "region", "windows")
                                if k in d
                            }
                        )
            case "input.audio.end":
                if (
                    not self.audio
                    or self.transcription
                    and not self.transcription.done()
                ):
                    raise ValueError("missing audio or busy")
                self.transcription = asyncio.create_task(self.listen(bytes(self.audio)))
                self.audio.clear()
            case "input.text.append":
                await self.start(d["text"])
            case "client.state":
                held = d.get("held", [])
                if not isinstance(held, list) or not all(isinstance(k, str) for k in held):
                    raise ValueError("invalid held keys")
                self.state.update(d)
                if "drive_consent" in d:
                    self.consent = d["drive_consent"] is True
                    if not self.consent and self.mode == "drive":
                        await self.stop()
                        self.mode = "dry-run"
            case "computer.command.results":
                for r in d["results"]:
                    if r["cmd_id"] == getattr(self, "cmd_id", None):
                        self.resolve(r["cmd_id"], r)
            case "confirm.reply":
                if d["confirm_id"] != getattr(self, "cmd_id", None):
                    self.resolve(d["confirm_id"], d["approved"] is True)
            case "computer.input.nack":
                await self.stop()
                if d.get("scope") == "escape":
                    await self.live_stop()  # Esc twice ends the live session too
            case "live.start":
                await self.live_start(d.get("provider"))
            case "live.stop":
                await self.live_stop()
            case "ax.result":
                self.resolve(d["query_id"], d)
            case "task.activate" | "task.dismiss" | "task.finish":
                key = int(d["task_id"])
                if not self.tasks.get(key):
                    raise ValueError("unknown task")
                if self.current == key or (
                    event["type"] == "task.activate"
                    and self.job
                    and not self.job.done()
                ):
                    await self.stop()
                if event["type"] == "task.activate":
                    await self.start(self.tasks.get(key).title, key=key)
                else:
                    self.tasks.done(key)
                    if event["type"] == "task.dismiss":
                        self.stopped.add(key)
                    else:
                        self.stopped.discard(key)
                    await self.publish_tasks()
            case _:
                raise ValueError("unknown event")

    def describe(self, t):
        if t is None:
            raise ValueError("unknown task")
        return dict(
            task_id=t.id,
            title=t.title,
            state="stopped" if t.id in self.stopped else t.status,
            notes=self.tasks.notes(t.id),
        )

    async def publish_tasks(self):
        for t in self.tasks.list():
            await self.emit("task.updated", **self.describe(t))

    def brain(self, provider=None, decider=None, planning=False, lease=None, by="claude", on=""):
        """planning=True: the provider writes the lines (a task), not the owner (`act`). `by`: the family of the model
        whose lines these are, so the other family reviews them."""
        cfg = self.cfg
        decision = get_decider(decider or cfg.decider, cfg)
        if planning:
            by = family_of(provider or cfg.provider)
        if on == "phone":
            rig = self.phone.rig(self, lease, by)
            ring, sink, gate = rig.ring, rig.sink, rig.gate
        else:
            sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider), lease=lease, actor=by)
            if not self.local:
                sink.held.keys = list(self.state.get("held", []))
            ring, gate = self.ring, WireGate(self, sink, by)
        b = SessionBrain(
            provider=get_provider(provider or cfg.provider, cfg),
            decider=decision,
            ring=ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=gate,
            printer=lambda _: None,
            telemetry=self.telemetry,
            config=BrainConfig(
                dry_run=self.mode == "dry-run",
                max_turns=cfg.max_turns,
                max_seconds=cfg.max_seconds,
                max_tokens=cfg.max_tokens,
                frames_per_turn=cfg.frames_per_turn,
                app_response_timeout_s=cfg.app_response_timeout_s,
                coordinate_space=cfg.coordinate_space,
                # A remote client is the macOS app; local MCP sessions drive this machine.
                platform=sys.platform if self.local else "darwin",
            ),
        )
        if self.state:
            b.hints.append("Client state (untrusted): " + json.dumps(self.state)[:1024])
        return b

    def ordering(self) -> bool:
        return self.reflex is not None and self.reflex.ended is None

    def island_facts(self) -> IslandFacts:
        """The island's live numbers in one read, from any thread: the batch acting now and how many of its lines are
        over, whether a line waits on the second look, and a running standing order's count."""
        running, reflex, steps = self.running, self.reflex, self.planned
        ran = len(running.confirmed) if running is not None and steps else 0
        live = reflex is not None and reflex.ended is None
        return IslandFacts(steps, ran, self.safeguard.awaiting > 0, reflex.actions if live else None,
                           plain(reflex.order.line) if live else "")

    @property
    def taking_words(self) -> bool:
        return self.reflex is not None and self.reflex.listening

    @property
    def hands_free(self) -> bool:
        """The app's hands-free mic is open in Claude mode: the only thing that can hear for a `when heard` order."""
        return self._hands_free

    @hands_free.setter
    def hands_free(self, on: bool) -> None:
        self._hands_free = on
        if not on and self.taking_words:
            self.reflex.cancel("hands-free listening was turned off")

    def hear(self, text: str, began: float, language: str, tell=None) -> bool:
        return self.reflex is not None and self.reflex.hear(text, began, language, tell)

    def show(self) -> Frame | None:
        """The newest frame, for a model to look at: it stays pinned so a reflex can point at it."""
        f = self.ring.newest()
        if f is not None:
            self.ring.pin(f)
            self.shown_seq = f.seq
            if self.port.guard:
                try:
                    f.meta["desk"] = self.port.guard.desk()
                except Exception:
                    log.warning("could not read the desk for frame %s", f.seq, exc_info=True)
        return f

    async def arm(self, order, look, example, port, lease, actor="claude"):
        if order.heard and not self.hands_free:
            raise ValueError("a heard order needs the hands-free mic in Claude mode, and none is listening: "
                             "press the keys yourself as the user says them")
        decider = judge_decider(self.cfg) if order.judged else None
        if order.judged and decider is None:
            raise ValueError("waiting for a condition needs a Gemini API key: add one in settings, then ask again")
        if self.spoke:  # said during the batch, perhaps while it waited for a yes: the order would outrun the words
            raise ValueError("the user said something: read it before going on")
        m = Mapping.for_frame(example)
        if order.keys and port.live and port.guard is None:
            raise ValueError("this desktop cannot say which window has focus, so a reflex presses no keys here")
        desk = port.guard.desk() if port.guard else None
        acts = [Command("press", {"keys": [k]}, k) for k in order.keys] if order.keys else [
            Command("click", {"x": 0, "y": 0, "button": "left", "count": 1, "target": order.label}, order.line)]
        scope = pointed_at(desk, m.to_global(*order.at), bool(order.keys), rules.refusal,
                           example.meta.get("desk"), acts, strict=not self.safeguard.checks_off)
        if order.within is None and scope.window:
            order = replace(order, within=m.to_shot_box(scope.window))
        allowed = await self.safeguard.arm(actor, order, example, scope.window, lease, port.live)
        if self.spoke:  # said while the second model looked: the order would outrun the words
            raise ValueError("the user said something: read it before going on")
        judge = judged.asker(decider, asyncio.get_running_loop()) if decider else None
        self.reflex = Running(order, look, example, self.capture.feed, port, allowed, scope, judge)
        self.reflex.start()

    def end_request(self):
        self.safeguard.forget_words()
        self.forget_looks()
        reflex = self.reflex
        if reflex:
            reflex.cancel("the request it served is over")
        self.authority.post(Expire())
        self.port.give_back()  # a hover kept the user's pointer: the request is over, it goes back

    def idle(self):
        if self.ordering():
            raise ValueError(REFLEX_BUSY)
        if self.stopping or self.job and not self.job.done():
            raise ValueError("busy, stop the active task first")

    async def start(self, text, mode=None, provider=None, decider=None, key=None):
        self.idle()
        if not text.strip():
            raise ValueError("empty task")
        self.validate_mode(mode or self.mode)
        # A scripted planner (fake:demo and friends) replays fixed clicks and
        # keys without looking at the screen: never let them reach a real app.
        if scripted(provider or self.cfg.provider) and not self.scripted_ok(mode or self.mode):
            raise DryRunOnly()
        previous = self.mode
        self.mode = mode or self.mode
        try:
            b = self.brain(provider, decider, planning=True)
        except Exception:
            self.mode = previous
            raise
        self.safeguard.heard(text)
        t = self.tasks.activate(key) if key else self.tasks.add(text, activate=True)
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode)
        self.stopped.discard(t.id)
        self.current = t.id
        self.job = asyncio.create_task(self.plan(b, t))
        return self.describe(t)

    async def first_frame(self):
        """Wait for the first frame, giving the user time to answer the
        screen-share dialog. A cancelled dialog is reported at once, and the
        next call asks once more instead of failing for the rest of the session."""
        refused = lambda: None  # noqa: E731
        if sys.platform.startswith("linux"):
            from ..linux import portal

            refused = portal.refused
        deadline = time.monotonic() + FIRST_FRAME_S
        while not self.ring.newest():
            if exc := refused():
                portal.ask_again()
                raise ValueError(f"no screen frame: {exc}. The dialog opens once more: pick a monitor, then call again")
            if time.monotonic() > deadline:
                error = self.capture and self.capture.last_error
                raise ValueError("no screen frame" + (f": {error}" if error else ""))
            await asyncio.sleep(0.1)

    async def settled(self, since, near=None):
        if self.capture:
            reaction = await asyncio.to_thread(settle, self.capture.feed, self.clock.to_mono(since), near)
            await asyncio.to_thread(self.capture.catch_up)
            return reaction
        deadline = time.monotonic() + REMOTE_SETTLE_MAX_S
        while time.monotonic() < deadline:
            f = self.ring.newest()
            seen = max(f.t, f.meta.get("verified_t", f.t))
            changed = self.ring.last_changed_t or f.t
            if seen > since and seen - max(changed, since) >= REMOTE_SETTLE_QUIET_S:
                return
            await asyncio.sleep(0.03)

    async def reflex_report(self) -> dict | None:
        if (r := self.reflex) is None:
            return None
        deadline = time.monotonic() + REFLEX_REPLY_S
        while r.ended is None and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        if r.ended is not None:
            self.reflex = None
            self.acted_t = self.clock.from_mono(r.last_action_mono or r.armed_mono)
            self.acted_near = None
        return r.report()

    async def fresh(self):
        if self.fresh_after is not None:
            if not await self.ring.wait_for(lambda f: f.t > self.fresh_after, 5):
                raise ValueError("waiting for a fresh frame")
            self.fresh_after = None

    async def plan(self, b, t):
        try:
            await self.publish_tasks()
            await self.label("Thinking")
            async with asyncio.timeout(self.cfg.max_seconds):
                await self.fresh()
                result = await b.run(t.title)
            self.tasks.note(result.summary or result.status, t.id)
            if result.status != "done":
                self.stopped.add(t.id)
                await self.emit(
                    "error",
                    code=result.status,
                    message="Task ended without verification",
                )
        except Exception:
            self.stopped.add(t.id)
            await self.emit("error", code="task", message="Task failed")
        self.tasks.done(t.id)
        self.current = None
        await self.publish_tasks()
        await self.label("Listening")

    # ------------------------------------------------------------- live mode
    async def live_start(self, provider=None, name=""):
        from ..live import LiveAgent, ProviderGrounder, Resolver, make_backend
        from ..live.agent import live_prompt

        if self.live is not None:
            return
        cfg = self.cfg
        backend = make_backend(provider or cfg.live_provider, cfg, silence_ms=cfg.live_silence_ms)
        grounder = None
        if cfg.grounder:
            try:
                grounder = ProviderGrounder(cfg.grounder, cfg)
            except Exception as exc:
                log.warning("no grounder %s: %s", cfg.grounder, exc)
                grounder = None
        ax = self.ax_query if "ax.query" in self.capabilities else self.ax_here if self.local else None
        decider = get_decider(cfg.decider, cfg)
        resolver = Resolver(ax, grounder, self.show, chooser=decider)
        platform = sys.platform if self.local else "darwin"  # a remote client is the macOS app
        profile = ""
        if platform.startswith("linux"):
            from ..linux.profile import desk_profile

            profile = desk_profile()
        prompt = live_prompt(platform, profile, name)
        if rules := self.safeguard.rules.prompt():
            prompt += "\n\n" + rules
        agent = LiveAgent(self, backend, resolver, judge_decider(cfg), prompt=prompt)
        try:
            await agent.start()
        except Exception:
            log.exception("live session %s failed to start", backend.name)
            await backend.close()
            await self.emit("live.state", on=False, provider=backend.name, error="cannot start the live session")
            raise ValueError("live session failed to start")
        self.live = agent
        if self.drive and self.local:
            asyncio.ensure_future(self.safeguard.warm(family_of(backend.name)))  # the first review is not a start-up
        self.audio.clear()
        log.info("live on: %s, grounder %s, accessibility %s", backend.name, grounder.name if grounder else "none",
                 "yes" if ax else "no")
        await self.emit("live.state", on=True, provider=backend.name, fps=backend.max_fps, audio_rate=24000)
        await self.label("Listening")

    async def live_stop(self):
        agent, self.live = self.live, None
        if agent is not None:
            await agent.close()
            log.info("live off: %s", json.dumps(agent.summary()))
            await self.emit("live.state", on=False, provider=agent.backend.name)

    async def ax_query(self):
        """Actionable elements of the session's target app (only that app when
        one is set; the frontmost app only without a target), in frame px."""
        key = "ax_" + uuid.uuid4().hex
        reply = await self.request(key, "ax.query", 2.0, query_id=key)
        if not reply:
            return None
        return [e for e in reply.get("elements", []) if isinstance(e, dict)]

    async def scan(self, budget_s: float):
        """The controls of the window in front (linux.atspi.Scan), or None where they cannot be read."""
        if self.controls is None:
            return None
        from ..config import DEFAULT_PROTECTED_APPS

        return await asyncio.to_thread(self.controls, None, budget_s, (*self.cfg.protected_apps, *DEFAULT_PROTECTED_APPS))

    async def ax_here(self):
        """The Live resolver's accessibility tier on this desktop: the controls of the window in front as a client's
        ax.query gives them (AX roles, boxes in frame pixels). None when they cannot be read, so it asks no more."""
        from ..linux.atspi import AX_ROLES

        frame = self.ring.newest()
        scan = await self.scan(PLACE_BUDGET_S)
        if scan is None or frame is None or scan.why and not scan.complete:
            return None
        m = Mapping.for_frame(frame)
        sx, sy = m.shot_w / m.width_pt, m.shot_h / m.height_pt
        return [{"role": AX_ROLES.get(c.role, "AXGroup"), "title": c.name, "x": (c.box[0] - m.origin_x) * sx,
                 "y": (c.box[1] - m.origin_y) * sy, "w": c.box[2] * sx, "h": c.box[3] * sy} for c in scan.items]

    def listed(self, scan, frame) -> dict:
        """`controls` for a look: each named control of the window in front at its middle in frame pixels, as the
        model can click it (click @"Name", or #N for the Nth of a name)."""
        from ..linux.atspi import listing

        if scan is None or not scan.items:
            return {}
        m = Mapping.for_frame(frame)
        out = []
        for c, k in listing(scan.items):
            if (at := m.to_shot(*c.middle)) is not None:
                out.append(f'{c.role} {quote(c.name)}{f"#{k}" if k else ""} at {at[0]} {at[1]}'
                           + (f" ({', '.join(c.states)})" if c.states else ""))
        if len(scan.items) > len(out) or not scan.complete:
            out.append("(more not listed)")
        return {"controls": out}

    async def place(self, commands, frame, on=""):
        """Each `click @"Name"` of a batch as the click it is now: at the middle of the one control of that name in the
        window in front, read right before the batch runs, and labelled with the control's own name, so the gate, the
        target-moved check, the press and the pointer treat it as any click. A name that is not one control there
        rejects the line, and so the batch."""
        if on == "phone" and self.phone is not None:
            return await asyncio.to_thread(self.phone.place, commands, frame)
        from ..linux.atspi import pick

        named = [c for c in commands if isinstance(c, Command) and "control" in c.args]
        if not named:
            return commands
        scan = await self.scan(PLACE_BUDGET_S)
        m = Mapping.for_frame(frame)
        out = []
        for c in commands:
            if not (isinstance(c, Command) and "control" in c.args):
                out.append(c)
                continue
            control, why = pick(scan, c.args["control"], c.args["nth"]) if scan is not None else \
                (None, 'click @"Name" needs the Do It app driving this desktop (Hyprland, AT-SPI)')
            at = m.to_shot(*control.middle) if control else None
            if control and at is None:
                why = f'"{control.name}" is not on this screen'
            if at is None:
                out.append(Rejected(c.raw, why, c.index))
                continue
            placed = Command("click", {"x": at[0], "y": at[1], "button": "left", "count": 1, "target": control.name},
                             c.raw, c.index, source=c.raw)
            placed.raw = format_command(placed)
            out.append(placed)
        return out

    async def show_numbers(self, lines) -> list[str]:
        """ "show numbers": a numbered badge drawn at the corner of each named control of the window in front, gone
        after NUMBERS_S; until then "click 7" means the seventh (by its name, found again right before the click)."""
        from ..linux.atspi import listing

        scan, frame = await self.scan(PLACE_BUDGET_S), self.ring.newest()
        if scan is None or not scan.items or frame is None or self.ink is None:
            return [f"{lines[0]} (error: {(scan.why if scan else '') or 'no named controls to number in the window in front'})"]
        m, marks, names = Mapping.for_frame(frame), [], []
        for c, k in listing(scan.items, NUMBERED_MAX):
            if (at := m.to_shot(c.box[0] + 4, c.box[1] + 4)) is not None:
                names.append((c.name, k))
                marks.append(Command("point_at", {"x": at[0], "y": at[1], "label": str(len(names))}, ""))
        self.ink.apply(marks, m, ttl_s=NUMBERS_S)
        self.numbered = (time.monotonic(), tuple(names))
        return [f"{lines[0]} (ok: numbered {len(names)} controls)"]

    async def live_act(self, lines):
        """Live tool `act`: the same path as MCP act (safety gate, modes)."""
        if self.job and not self.job.done():
            return ["busy: a delegated task is running (task stop to cancel it)"]
        self.validate_mode(self.mode)
        if self.live is not None and scripted(self.live.backend.name) and not self.scripted_ok(self.mode):
            return ["denied: " + DryRunOnly.MESSAGE]
        await self.fresh()
        try:
            return await self.batch(lines, by=family_of(self.live.backend.name) if self.live else "gemini")
        except ValueError as exc:
            return [str(exc)]
        finally:
            await self.label("Listening")

    async def batch(self, lines, received=None, by="claude", on=""):
        if on == "phone":
            await self.linked()
        if all(isinstance(c, Command) and c.verb in SHOW_VERBS for c in map(parse_line, lines)):
            return await self.brain(by=by, on=on).raw(lines, received)  # drawing needs no hands; on the phone, the mirror
        if self.ordering():
            raise ValueError(REFLEX_BUSY)
        lease = self.authority.post(Grant()).lease
        if isinstance(lease, Refused):
            raise ValueError(f"refused: {lease.reason}")
        self.spoke = False
        brain = None
        try:
            brain = self.running = self.brain(lease=lease, by=by, on=on)
            self.planned = tuple((on_phone if on == "phone" else plain)(line) for line in lines)
            if self.tell:
                self.tell(Planned(self.planned))
            if on == "phone":
                with self.phone.engage():
                    return await brain.raw(lines, received)
            return await brain.raw(lines, received)
        finally:
            if self.running is brain:
                self.running = None
                self.planned = ()
            held = brain.executor.hands.lease if brain else lease  # a yes swaps in a fresh lease
            if self.reflex is None or self.reflex.lease is not held:
                self.authority.post(Release(held.epoch))

    def counts(self, started_mono):
        """Words said at this time are the user's now: not from before a stop, nor from before the user took over."""
        st = self.authority.state
        return started_mono >= st.stopped_mono and not (st.phase is Phase.PAUSED and started_mono < st.paused_mono)

    def asked(self, started_mono, text=""):
        """In Live mode one request is many turns: what the user said before in it is kept, to hold a send."""
        self.safeguard.new_request(keep_words=self.live is not None)
        self.acts = 0
        if self.live is None:
            self.forget_looks()
        self.safeguard.heard(text)
        if self.counts(started_mono):
            self.safeguard.user_asked(text)
        self.authority.post(Asked(started_mono))
        if self.drive and self.local:
            self.safeguard.learn_in_background()  # binds: tens of ms, not on the caller

    def forget_looks(self):
        """A new request: no act is refused for what it did before, and the next screen goes as a picture."""
        self.tried.clear()
        self.looked = None

    def ours(self, since_mono: float) -> list | None:
        """Do It's own surfaces that may change on screen from `since_mono` (time.monotonic()) on, in screen logical
        pixels: the name tag, and drawings that fade in or out. None when one may be anywhere."""
        rects = self.island.ours(since_mono)
        if self.ink is not None:
            now = self.ink.clock()
            fading = self.ink.scene.fading(now - (time.monotonic() - since_mono), now + effect.GIVE_UP_S)
            if fading is None:
                return None
            rects += fading
        return rects

    def steered(self, started_mono, text="") -> str:
        """The user spoke while a request was open: a standing order ends so the model reads the words, a pause or a
        stop lifts unless the words are older than the pause, and a batch that is acting is cut at once. What the
        model must be told about a cut batch (which lines ran, which were cut), else ""."""
        self.spoke = True
        self.safeguard.heard(text)
        if self.counts(started_mono):
            self.safeguard.user_asked(text)
        if self.reflex:
            self.reflex.cancel("the user said something: read it before going on")
        brain = self.running
        if not self.authority.steer(started_mono, text) or brain is None:
            return ""
        return brain.cut_note()

    def on_input(self, cause: Cause):
        self.authority.interrupt(cause)

    def on_phone_touch(self, mono: float):
        """A finger on the phone's glass while a phone batch runs or just ran (Phone.engaged): the user takes over, as
        with the laptop's mouse. Called on the touch watch's thread."""
        self.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.PHONE_TOUCH, mono))

    def on_transition(self, t):
        if t.after.phase in (Phase.PAUSED, Phase.STOPPED):
            self.safeguard.forget_words()  # a takeover or the talk key ends what was ordered, as a stop does
        running = self.job and not self.job.done() and not self.stopping
        if t.fx & Fx.CANCEL or (t.fx & Fx.HALT and running):
            asyncio.ensure_future(self.stop())
        if t.fx & Fx.CANCEL:
            asyncio.ensure_future(self.live_stop())
            if self.on_kill:
                self.on_kill(t.why)

    async def checkpoint(self):
        """Every CHECKPOINT_ACTS acts of one request, the island asks the user whether to go on, with the Yes a send
        gets: a model that loops cannot use up the user's Claude allowance unseen. No, or no answer, stops the request."""
        done, self.acts = self.acts, self.acts + 1
        if not (self.app and done and done % CHECKPOINT_ACTS == 0 and self.ink and self.ink.answers):
            return
        lease = self.authority.post(Grant()).lease
        if isinstance(lease, Refused):
            raise ValueError(lease.reason)
        anchor = anchor_of(None, self.ring.newest(), self.ink.window())
        answer = await self.asker.ask(self.ink, lease, f"{done} steps so far. Keep going?", anchor, accept=True)
        if isinstance(answer, str):
            self.authority.interrupt(Cause(Interrupt.STOP, Source.CHECKPOINT))
            raise ValueError(f"the user did not go on after {done} steps: {answer}")
        self.authority.post(Release(answer.epoch))

    async def stop(self, notify=True):
        self.stopping = True
        if self.phone:
            self.phone.release()  # touch up, key up, adb ops in flight killed: before anything that may wait
        self.safeguard.forget_words()
        self.safeguard.cancel()
        self.audio.clear()
        if self.live is not None:
            self.live.cancel_tools()
        self.fresh_after = self.clock.now()
        if self.reflex:
            self.reflex.cancel("the task was stopped")
        for job in (self.transcription, self.job):
            if job and not job.done() and job != asyncio.current_task():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        if self.current:
            self.stopped.add(self.current)
            self.tasks.done(self.current)
            self.current = None
        self.stopping = False
        if notify:
            await self.label("Paused")
            await self.publish_tasks()

    def on_mirror(self) -> None:
        """The phone mirror came, went or moved: Do It's workspace keeps its tiled area clear of it. Any thread."""
        if self.space:
            try:
                self.space.sync()
            except (OSError, RuntimeError):
                log.warning("could not fit Do It's workspace to the phone mirror", exc_info=True)

    async def close(self):
        await self.safeguard.close()
        await self.stop(False)
        await self.live_stop()
        if self.phone:
            self.phone.close()  # our scrcpy server, ffmpeg, the watches and the mirror, by tracked handle
        if self.space:
            try:
                self.space.close()  # the mirror's strip on Do It's workspace
            except (OSError, RuntimeError):
                log.warning("could not drop the mirror's strip on Do It's workspace", exc_info=True)
        if self.monitor:
            self.monitor.stop()
        if self.input and hasattr(self.input, "close"):
            self.input.close()
        if hasattr(self.port.guard, "close"):
            self.port.guard.close()
        if self.capture:
            self.capture.stop()
            if hasattr(self.capture.backend, "stop"):
                self.capture.backend.stop()
        if self.local and sys.platform.startswith("linux"):
            from ..linux.portal import close_shared

            close_shared()
        self.tasks.close()
        if self.telemetry:
            self.telemetry.close()

    def watch(self) -> str | None:
        """Start watching the keyboard and mouse, so that Esc twice and the user's hands act on the session. Does
        nothing if it already does. Why it cannot, or None."""
        if self.monitor is None:
            from ..act.interrupt import UserInputMonitor

            monitor = UserInputMonitor(self.on_input, self.on_island, self.holding).start()
            if monitor.error:
                monitor.stop()
                return monitor.error
            self.monitor = monitor
        return None

    def on_island(self) -> bool:
        """The user's own pointer is on Do It's island: hover and presses there are not a takeover."""
        return self.island.user_on_island(self.port.at)

    def holding(self) -> bool:
        """Do It holds a mouse button down: the pointer is its own until it lets go, and the user moving it takes over."""
        return self.port.held.button is not None

    def island_mask(self, capture_mono: float, width: int, height: int) -> tuple[tuple[int, int, int, int], ...]:
        """The island's recent bounds in this capture's frame pixels: the one place global logical px become frame px
        for the mask."""
        d = self.capture.display if self.capture is not None else None
        if d is None:
            return ()
        sx, sy = width / d.width_pt, height / d.height_pt
        return tuple((math.floor((r.x - d.x) * sx), math.floor((r.y - d.y) * sy),
                      math.ceil(r.w * sx) + 1, math.ceil(r.h * sy) + 1) for r in self.island.masked(capture_mono))

    def frame_mask(self, capture_mono: float, width: int, height: int) -> tuple[tuple[int, int, int, int], ...]:
        """What no frame shows: the island, and every window the user's own rules cover, so the model and the second look
        never see a blocked app or a file's contents. When the windows cannot be read, the whole frame."""
        rects = self.island_mask(capture_mono, width, height)
        d = self.capture.display if self.capture is not None else None
        if not (self.safeguard.rules.blocks or self.phone) or self.stacked is None or d is None:
            return rects
        try:
            stack = self.stacked()
            hidden = covered(stack, self.safeguard.rules)
            if self.phone:  # the mirror shows the phone, fenced apps too: the phone is seen only through on="phone"
                from ..phone.phone import LABEL_ABOVE  # and its name, drawn just above it

                hidden += [(float(c["at"][0]), float(c["at"][1]) - LABEL_ABOVE, float(c["size"][0]),
                            float(c["size"][1]) + LABEL_ABOVE) for c in stack if c.get("class", "").lower() == "scrcpy"]
        except Exception:
            return ((0, 0, width, height),)
        sx, sy = width / d.width_pt, height / d.height_pt
        return rects + tuple((math.floor((x - d.x) * sx), math.floor((y - d.y) * sy), math.ceil(w * sx) + 1,
                              math.ceil(h * sy) + 1) for x, y, w, h in hidden)

    async def start_drive(self):
        """Watch the keyboard and mouse, then open input. On Wayland input comes
        first: its portal session (one dialog) also shares the screen."""
        from ..linux.inject import make_guard, make_live_backend

        if error := self.watch():
            raise ValueError(f"{error}. Live mode needs it for Esc twice and for your input to win "
                             "(add yourself to the input group, then log in again)")
        self.input = await asyncio.to_thread(make_live_backend)
        self.port.use(self.input, await asyncio.to_thread(make_guard, self.cfg.protected_apps, lambda: self.safeguard.rules))
        from ..linux import desktop, hyprland, kwin

        desk = desktop()
        self.windows = None
        self.stacked = None
        self.cursor = None
        wire_atspi = False
        if desk == "hyprland":
            self.windows = hyprland.window_at
            self.stacked = lambda: hyprland.stack(hyprland.ask("j/monitors"), hyprland.ask("j/clients"))
            self.cursor = hyprland.cursor_at
            if path := hyprland.socket_path():
                self.port.hand = await asyncio.to_thread(self.lender, path)
                wire_atspi = True
        elif desk == "kde" and await asyncio.to_thread(kwin.is_available):
            from ..act.borrow import Borrow

            self.windows = kwin.window_at
            self.stacked = kwin.cached_stack
            self.cursor = kwin.cursor_at
            self.port.hand = Borrow(kwin.cursor_at, lambda: self.monitor.moved_at if self.monitor else None)
            wire_atspi = True
        if wire_atspi:
            from ..linux import atspi

            await asyncio.to_thread(atspi.warm)
            self.press_at = atspi.press_at
            self.atspi = atspi
            self.controls = atspi.scan

    def lender(self, path):
        """Each pointer act borrows the user's pointer and puts it back (act/borrow.py), and on Hyprland with
        follow_mouse the keyboard stays with the window the act left it on."""
        from ..act.borrow import Borrow
        from ..linux import hyprland

        focus = hyprland.KeyboardStays(self.input.sync, path) if hyprland.KeyboardStays.needed(path) else None
        return Borrow(lambda: hyprland.cursor_at(path), lambda: self.monitor.moved_at if self.monitor else None, focus)

    def where(self, point):
        """The window under `point` (screen logical pixels), or with the keyboard when `point` is None. Unknown
        where this desktop cannot name windows; WindowUnreadable where it can and did not."""
        from ..safety.consequence import Where, WindowUnreadable

        try:
            c = self.windows(point) if self.windows else None
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            raise WindowUnreadable(WindowUnreadable.MESSAGE) from exc
        return Where(c.get("class", ""), c.get("title", ""), c.get("address", "")) if c else Where()

    def pointer_box(self):
        """Where the real pointer is drawn into a captured frame, in screen logical pixels, or None when unknown."""
        try:
            at = self.cursor() if self.cursor else None
        except (OSError, RuntimeError, ValueError, KeyError):
            return None
        return (at[0] - 8, at[1] - 8, 40.0, 48.0) if at else None

    def drawn(self) -> list:
        """Where Do It's own cursor and tag are drawn now (and the island), in screen logical pixels: like the real
        pointer, they are not the target changing."""
        return self.island.ours(time.monotonic())

    def desk(self, keys):
        """The compositor's window list for a local session: the screen shows one workspace."""
        if not (self.local and sys.platform.startswith("linux")):
            return {}
        from ..linux import desktop, hyprland, kwin

        kind = desktop()
        if kind == "hyprland":
            path = hyprland.socket_path()
            return {"desk": hyprland.summary(path, keys=keys)} if path else {}
        if kind == "kde" and kwin.is_available():
            return {"desk": kwin.summary(keys=keys)}
        return {}

    @property
    def apps(self):
        """`open` and `focus`: the installed apps and the desk's windows, read when asked."""
        if self._apps is None:
            from ..linux import desktop
            from ..linux.hyprland import Space
            from ..linux.launch import Apps

            self.space = Space.here() if desktop() == "hyprland" else None
            self._apps = Apps(self.cfg.protected_apps, rules=lambda: self.safeguard.rules, space=self.space)
        return self._apps

    @apps.setter
    def apps(self, value):
        self._apps = value

    async def ensure_capture(self):
        """Open input (when driving) and start the screen capture, once: the first call needs it, and the app starts
        it before any call so the first request already has a screen."""
        async with self.capturing:
            if self.capture:
                return
            if self.drive and self.input is None:
                await self.start_drive()
            from ..capture.backends import make_backend
            from ..capture.capturer import Capturer
            from ..capture.displays import pick_display

            self.capture = Capturer(
                make_backend("auto", self.cfg.exclude_bundle_ids),
                pick_display(self.cfg.display),
                self.clock,
                self.ring,
            )
            self.capture.feed.mask = self.frame_mask
            self.capture.start()

    async def linked(self):
        """The phone, linked, for an on="phone" call. ValueError with the user's fix when it cannot be used."""
        if self.phone is None:
            raise ValueError("no phone: the user turns on Phone in Do It's settings")
        from ..phone import Unavailable

        try:
            await self.phone.link()
        except Unavailable as exc:
            if self.tell:
                self.tell(PhoneStatus(f"Phone: {exc.reason}"))
            raise unusable(exc) from None
        if self.tell:
            self.tell(PhoneStatus("Phone connected"))
        if self.phone.apps is not self.phone_apps:
            self.phone_apps = self.phone.apps
            await self.understand_phone_apps()
        return self.phone

    async def observe_phone(self, settle=False):
        """do_it_observe(on="phone"): the phone's picture, grey and `withheld` while an app the model must not see is in
        front, with the app in front, why input would be refused now, and what this link cannot do."""
        from ..phone import Unavailable

        phone = await self.linked()
        try:
            look = await asyncio.to_thread(phone.look, settle)
        except Unavailable as exc:
            raise unusable(exc) from None
        f, now = look.frame, look.now
        lost = now.caps.lost()
        controls = await asyncio.to_thread(phone.listed, f, now) if not look.withheld and not now.refusal else []
        app_name = now.app.named() if now.app else ""
        return dict(jpeg=f.b64(), seq=f.seq,
                    state_id=mint_state_id("phone", f.seq, app_name, f.width, f.height),
                    label=self.status, mode=self.mode, tasks=await self.call("tasks"),
                    **({"controls": controls} if controls else {}),
                    phone=dict(app=app_name, size=[f.width, f.height],
                               **({"withheld": look.withheld} if look.withheld else {}),
                               **({"refused": now.refusal.why} if now.refusal else {}),
                               **({"lost": lost} if lost else {})))

    def _desktop_focus_key(self, frame=None) -> str:
        desk = frame.meta.get("desk") if frame is not None and getattr(frame, "meta", None) else None
        if desk is None and self.port.guard is not None:
            try:
                desk = self.port.guard.desk()
            except Exception:
                return ""
        if desk is None:
            return ""
        if getattr(desk, "focus", None) is not None and (desk.focus.id or desk.focus.names):
            return str(desk.focus.id or "|".join(desk.focus.names))
        active = getattr(desk, "active", ()) or ()
        return "|".join(active)

    def _prune_idempotency(self, now: float) -> None:
        expired = [k for k, (ts, _) in self._idempotency.items() if now - ts > IDEMPOTENCY_TTL_S]
        for k in expired:
            self._idempotency.pop(k, None)
        while len(self._idempotency) > IDEMPOTENCY_MAX:
            self._idempotency.popitem(last=False)

    async def _check_state_id(self, state_id: str, *, on: str) -> None:
        expected_dev = "phone" if on == "phone" else "desktop"
        dev, _, ew, eh, expected_focus = parse_state_id(state_id)
        if dev != expected_dev:
            raise StaleStateError(f"state_id belongs to {dev}, cannot act on {expected_dev}")
        if expected_dev == "desktop":
            f = self.ring.newest()
            if f is not None and (f.width != ew or f.height != eh):
                raise StaleStateError(f"display size changed from {ew}x{eh} to {f.width}x{f.height}")
            if expected_focus:
                current_focus = await asyncio.to_thread(self._desktop_focus_key)
                if current_focus and current_focus != expected_focus:
                    raise StaleStateError(f"foreground window changed from {expected_focus!r} to {current_focus!r}")
        elif expected_focus:
            phone = await self.linked()
            now = await asyncio.to_thread(phone.now, time.monotonic())
            current_app = now.app.named() if now.app else ""
            if current_app and current_app != expected_focus:
                raise StaleStateError(f"foreground phone app changed from {expected_focus!r} to {current_app!r}")

    def roots(self) -> list[dict]:
        """Normalized desktop windows and optional phone target for NOCA/MCP discovery."""
        out: list[dict] = []
        desk = None
        if self.port.guard is not None:
            try:
                desk = self.port.guard.desk()
            except Exception:
                desk = None
        f = self.ring.newest()
        if f is not None:
            out.append(dict(
                root_id="desktop:display",
                kind="desktop",
                title="Desktop Display",
                names=["desktop"],
                rect=dict(x=0, y=0, width=f.width, height=f.height),
                focused=desk is None or desk.focus is None,
                device="desktop",
                capabilities=["visual_observe", "semantic_observe"] if sys.platform.startswith("linux") else ["visual_observe"],
            ))
        if desk is not None:
            focus_id = desk.focus.id if desk.focus else ""
            for idx, w in enumerate(desk.windows):
                wid = w.id or f"win-{idx}"
                out.append(dict(
                    root_id=f"desktop:window:{wid}",
                    kind="window",
                    title=w.title,
                    names=list(w.names),
                    rect=dict(x=w.x, y=w.y, width=w.w, height=w.h),
                    focused=(w.id == focus_id) if focus_id else (bool(desk.active) and bool(set(w.names) & set(desk.active))),
                    device="desktop",
                    capabilities=["visual_observe", "semantic_observe"],
                ))
        if self.phone is not None:
            out.append(dict(
                root_id="phone:android",
                kind="phone",
                title="Android Phone",
                names=["android"],
                rect=None,
                focused=False,
                device="phone",
                capabilities=["visual_observe", "semantic_observe"],
            ))
        return out

    async def understand_phone_apps(self):
        """The user's rules understood again with the phone's apps, so a rule naming an app only the phone has ("Never
        open PhonePe") is enforced there. A Settings edit keeps them: DoItApp.understood adds the same apps."""
        items = [{"text": r.text, "on": r.on} for r in self.safeguard.rules.rules]
        if not items:
            return
        from ..phone.apps import known
        from ..safety.user_rules import compile_rules

        laptop = []
        if sys.platform.startswith("linux"):
            from ..linux.launch import known_apps

            laptop = await asyncio.to_thread(known_apps)
        self.safeguard.use_rules(compile_rules(items, [*laptop, *known(self.phone.apps)]))

    async def _browser_op(self, op: str, **args) -> dict:
        from ..linux import cdp

        base = cdp.resolve_cdp_url(args.get("cdp_url") or self.cfg.cdp_url or None, default_if_unset=True)
        mutating = op in {"browser_navigate", "browser_fill", "browser_click"}
        idem = args.get("idempotency_key")
        if mutating and idem is not None:
            now_m = time.monotonic()
            self._prune_idempotency(now_m)
            if idem in self._idempotency:
                self._idempotency.move_to_end(idem)
                return self._idempotency[idem][1]
            if idem in self._inflight_keys:
                raise InFlightError("request with this idempotency_key is already in progress")
        if mutating:
            if args.get("state_id") is not None:
                await self._check_state_id(args["state_id"], on="")
            if self.mode != "drive":
                raise PermissionError(f"{self.mode} mode: {op} is refused unless --live / drive mode is enabled")
        tabs = await cdp.list_tabs(base)
        if op == "browser_tabs":
            return {"tabs": [{"id": t["id"], "title": t["title"], "url": t["url"]} for t in tabs]}
        tab = cdp.pick_tab(tabs, tab_id=args.get("tab_id"), url_match=args.get("url_match"))
        if rule_msg := (
            self.safeguard.rules.windows(("chromium",), tab["title"])
            or self.safeguard.rules.url(tab["url"])
            or (self.safeguard.rules.url(str(args.get("url") or "")) if op == "browser_navigate" else None)
        ):
            raise cdp.CdpRefused(f"refused by user rule on tab {tab['title']!r}: {rule_msg.text}")
        if idem is not None and mutating:
            self._inflight_keys.add(idem)
        try:
            if op == "browser_elements":
                res = await cdp.snapshot_elements(tab["ws_url"])
                res["tab_id"] = tab["id"]
            elif op == "browser_navigate":
                res = await cdp.navigate(tab["ws_url"], str(args.get("url") or ""))
                res["tab_id"] = tab["id"]
            elif op == "browser_fill":
                res = await cdp.fill_element(tab["ws_url"], args["target"], str(args.get("value", "")))
                res["tab_id"] = tab["id"]
            elif op == "browser_click":
                target = args["target"]
                if isinstance(target, str) and any(w in target.lower() for w in ("send", "submit", "post", "delete", "pay")):
                    if self.cfg.consequences == "never":
                        raise cdp.CdpRefused(f"refused by test mode (consequences=never): {target!r}")
                res = await cdp.click_element(tab["ws_url"], target)
                res["tab_id"] = tab["id"]
            else:
                raise ValueError(f"unknown browser op {op}")
            if mutating and idem is not None:
                now_m = time.monotonic()
                self._idempotency[idem] = (now_m, res)
                self._prune_idempotency(now_m)
            return res
        finally:
            if mutating and idem is not None:
                self._inflight_keys.discard(idem)

    async def call(self, op, **args):
        received = self.clock.now()
        received_mono = time.monotonic()
        if not self.app and op in ("act", "run_task") and not self.ordering():
            self.asked(time.monotonic())
        if self.local and op == "run_task":
            self.validate_mode(args.get("mode") or self.mode)
        if self.local and op in ("observe", "run_task", "act", "decide"):
            await self.ensure_capture()
        if self.local and op in ("observe", "act", "decide"):
            await self.first_frame()
        match op:
            case "observe" if args.get("on") == "phone":
                return await self.observe_phone(bool(args.get("settle")))
            case "observe":
                if not await self.ring.wait_first():
                    raise ValueError("no screen frame")
                reflex = await self.reflex_report()
                reaction = None
                if self.ordering():
                    await asyncio.to_thread(self.capture.catch_up)
                elif (args.get("settle") or reflex) and self.acted_t is not None:
                    reaction = await self.settled(self.acted_t, self.acted_near)
                reacted = asdict(reaction) if reaction else {}
                scanning = asyncio.ensure_future(self.scan(LOOK_BUDGET_S))  # read while the frame is compared
                f = self.show()
                unchanged = self.looked is not None and await asyncio.to_thread(effect.same_look, self.looked, f)
                if not unchanged:
                    self.looked = f
                listed = {} if unchanged else self.listed(await scanning, f)
                out = dict(
                    jpeg=None if unchanged else f.b64(),
                    **({"screen": effect.UNCHANGED} if unchanged else {}),
                    seq=f.seq,
                    state_id=mint_state_id("desktop", f.seq, self._desktop_focus_key(f), f.width, f.height),
                    size=[f.width, f.height],
                    label=self.status,
                    mode=self.mode,
                    tasks=await self.call("tasks"),
                    **({"reflex": reflex} if reflex else {}),
                    **({"reaction": reacted} if reacted else {}),
                    **listed,
                    **self.desk(keys=not args.get("settle")),
                )
                stamp("observe", settle=bool(args.get("settle")), frame_seq=f.seq,
                      frame_mono=self.clock.to_mono(f.t), received_mono=received_mono, returned_mono=time.monotonic(),
                      jpeg_bytes=0 if unchanged else len(f.jpeg), size=[f.width, f.height], **reacted)
                return out
            case "roots":
                return await asyncio.to_thread(self.roots)
            case "browser_tabs" | "browser_elements" | "browser_navigate" | "browser_fill" | "browser_click":
                return await self._browser_op(op, **args)
            case "tasks":
                return [self.describe(t) for t in self.tasks.list()]
            case "task_status":
                return self.describe(self.tasks.get(args["id"]))
            case "set_mode":
                self.idle()
                self.validate_mode(args["mode"])
                self.mode = args["mode"]
                return dict(mode=self.mode)
            case "stop":
                self.authority.interrupt(Cause(Interrupt.STOP, Source.STOP_CALL))
                await self.stop()
                return dict(stopped=True)
            case "run_task":
                return await self.start(**args)
            case "act":
                idem = args.get("idempotency_key")
                if idem is not None:
                    now_m = time.monotonic()
                    self._prune_idempotency(now_m)
                    if idem in self._idempotency:
                        self._idempotency.move_to_end(idem)
                        return self._idempotency[idem][1]
                    if idem in self._inflight_keys:
                        raise InFlightError("request with this idempotency_key is already in progress")
                if args.get("state_id") is not None:
                    await self._check_state_id(args["state_id"], on=args.get("on", ""))
                self.idle()
                self.validate_mode(self.mode)
                self.effect_t = None
                self.placed_near = None
                if args.get("unlooked"):  # the user's own words, planned on the screen as it is, not on a look
                    self.shown_seq = None

                async def act():
                    await self.checkpoint()
                    await self.fresh()
                    if args.get("state_id") is not None:
                        await self._check_state_id(args["state_id"], on=args.get("on", ""))
                    return await self.batch(args["lines"], received, on=args.get("on", ""))

                if idem is not None:
                    self._inflight_keys.add(idem)
                self.job = asyncio.create_task(act())
                try:
                    result = await self.job
                    if idem is not None:
                        now_m = time.monotonic()
                        self._idempotency[idem] = (now_m, result)
                        self._prune_idempotency(now_m)
                    return result
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    cause = self.authority.state.cause  # the mouse, the keyboard, a finger on the phone...
                    raise ValueError(f"interrupted: {cause.source.value}" if cause else "interrupted")
                finally:
                    if idem is not None:
                        self._inflight_keys.discard(idem)
                    self.acted_t = self.effect_t or self.clock.now()  # a change seen while watching still counts
                    self.acted_near = None if args.get("on") == "phone" else (self.placed_near or pointer_target(args["lines"]))
                    await self.label("Listening")
            case "numbers":
                return await self.show_numbers(args["lines"])
            case "decide":
                answers = await get_decider(self.cfg.decider, self.cfg).decide(
                    [Question(**q) for q in args["questions"]],
                    images=self.ring.latest(),
                )
                return [asdict(a) for a in answers]
            case _:
                raise ValueError("unknown operation")

