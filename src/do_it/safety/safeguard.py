"""The safeguard: every act is cleared before it happens, or refused.

Tier 1 (rules.py) settles most acts locally. Tier 2 (review.py) is a second model that looks at what the rules cannot
settle. A cleared act is an `Allowed`: the only thing InputPort.emit accepts. Only this module can make one, it is tied
to a lease, and its envelope (kinds of event, keys, region, text, end time) is checked for every event, reflexes
included. Every clearance writes one line of text to the action log.

`Safeguard` holds what a session shares (the reviewers, the log, the user's words, what was already judged in this
request). A `Gate` is one brain's view of it: it reviews a batch in one call, starting while the harmless lines of the
batch run, and settles each line in order just before it runs.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from ..act.events import OSEvent
from ..act.mapping import Mapping
from ..clock import stamp
from ..commands import MUTATING, Command
from ..control import Lease
from ..types import Frame
from . import desk as deskmod
from . import review as rv
from .intent import VETO, send_ask
from .consequence import BREAKS, LINE_BREAK, Consequence, Control, Where, WindowUnreadable, describe, unside
from .rules import (FIELD_LABEL, PASS, Act, Deny, Escalate, NeedsControl, NeedsWindow, Pass, Tier1, check, next_line, same_window,
                    typed_piece, window_key, yours)
from .user_rules import UserRules, refusal as broken

log = logging.getLogger(__name__)
_KEY = object()
ACT_TTL_S = 30.0  # an Allowed for one act ends this long after it was made
PAD_PX = 3.0
NEEDS_WINDOW = frozenset({"click", "double", "drag", "hold", "release", "type", "press"})
CHANGES = MUTATING | {"move", "release"}  # what, once run, can change what a later line means
POINT_VERBS = frozenset({"click", "double", "drag", "hold", "move", "scroll"})
SAID_KEPT = 3
SAID_CHARS = 500
OWN_KEPT = 20  # one more is kept, so that intent.py sees more than it allows and answers no
OWN_CHARS = 500
# Not a chat a send names: a crowd, another act, or what the user's own words could not ask a send to (VETO: a number,
# an amount, the trash, a printer, "later"...).
NOT_A_CHAT = re.compile(r"\b(?:all|everyone|everybody|every|contacts|and|then|delete|archive)\b|[&+]", re.I)
PLAIN_SEND = {
    Consequence.SEND: re.compile(r"^(?:send(?: (?:now|message|email|e-mail|mail|reply|text|it|dm))?(?: (?:in|to) (?P<chat>.{1,40}))?"
                                 r"|reply)$", re.I),
    Consequence.POST: re.compile(r"^(?:post(?: (?:now|reply|it))?|publish(?: now)?|tweet|reply)$", re.I),
}
LEARN_WAIT_S = 2.0
RUN_END = re.compile(f"[{BREAKS}\t]")  # what ends a run of typed characters inside one text
RECENT_CHARS = 64  # how much of what was typed the secret check remembers
REJUDGED = 3  # how often a line is judged again because its window changed while it waited
ARROWS = frozenset({"up", "down", "left", "right"})
KEY_EVENTS = frozenset({"key_down", "unicode"})  # the events that go to whichever window has the keyboard
TEST_MODE = ('not done: Risky acts is "Never do it (test mode)", so nothing is sent, deleted, paid or posted. Tell the user '
             'this once, in these words (say deleting, paying or posting for those), and do not try it again: "Sending is '
             'off. In Settings, under Risky acts, choose Do it when I ask or Ask me first." (without the app: '
             'consequences = "ask" in the config)')
CHECKS_OFF = "checks off"  # why the log gives for an act the testing switch let through


class StaleLook(Exception):
    """The screen could not be looked at again, so a review made on an earlier picture cannot be trusted."""


@dataclass(frozen=True)
class Envelope:
    kinds: frozenset[str]
    keys: frozenset[str] | None
    region: tuple[float, float, float, float] | None  # x0, y0, x1, y1, screen logical pixels
    text: str | None
    ends_mono: float
    window: Where | None = None  # the window the act was judged in: keys and text go nowhere else

    def window_refusal(self, here: Where) -> str | None:
        """Why the keyboard is no longer where this act was judged, or None."""
        if self.window is not None and not same_window(here, self.window):
            return f"another window has the keyboard now ({window_label(here) or 'none'}), not the one this was cleared for"
        return None

    def refusal(self, e: OSEvent, at: tuple[float, float] | None, now: float) -> str | None:
        if now > self.ends_mono:
            return "the clearance for this act has run out"
        if e.kind not in self.kinds:
            return f"{e.kind} is not part of what was cleared"
        if self.keys is not None and e.kind in ("key_down", "key_up") and (e.key or "") not in self.keys:
            return f"the key {e.key} is not part of what was cleared"
        if self.text is not None and e.kind == "unicode" and (e.text or "") not in self.text:
            return "that text is not what was cleared"
        if self.region is not None and at is not None and e.kind != "key_down":
            x0, y0, x1, y1 = self.region
            if not (x0 <= at[0] <= x1 and y0 <= at[1] <= y1):
                return f"{at[0]:.0f},{at[1]:.0f} is outside the place that was cleared"
        return None


class Allowed:
    """Not constructible outside this module: the constructor demands the module's private key, and a test fails if
    anything else in src/ names it. It does nothing until `under` ties it to a lease, and it cannot be changed."""
    __slots__ = ("act", "tier", "reviewer", "envelope", "lease")

    def __init__(self, key: object, act: str, tier: int, reviewer: str, envelope: Envelope, lease: Lease | None = None):
        if key is not _KEY:
            raise TypeError("only the safeguard can make an Allowed")
        for name, value in zip(self.__slots__, (act, tier, reviewer, envelope, lease)):
            object.__setattr__(self, name, value)

    def __setattr__(self, name, value):
        raise AttributeError("an Allowed cannot be changed")

    def __delattr__(self, name):
        raise AttributeError("an Allowed cannot be changed")

    def under(self, lease: Lease) -> "Allowed":
        return Allowed(_KEY, self.act, self.tier, self.reviewer, self.envelope, lease)

    def refusal(self, e: OSEvent, at: tuple[float, float] | None) -> str | None:
        return self.envelope.refusal(e, at, time.monotonic())

    @property
    def window(self) -> Where | None:
        return self.envelope.window

    def window_refusal(self, here: Where) -> str | None:
        return self.envelope.window_refusal(here)


def envelope_for(cmd: Command, mapping: Mapping | None, ttl: float = ACT_TTL_S, window: Where | None = None) -> Envelope:
    """What the events of one command may be: derived from the command, so a clearance for `click 100 200` cannot
    press a key or click somewhere else."""
    a, v = cmd.args, cmd.verb
    kinds: set[str] = set()
    keys: set[str] | None = None
    text = None
    region = None
    points = []
    if v in POINT_VERBS and mapping is not None and ("x" in a or "x1" in a):
        points = [mapping.to_global(a["x1"], a["y1"]), mapping.to_global(a["x2"], a["y2"])] if v == "drag" \
            else [mapping.to_global(a["x"], a["y"])]
    match v:
        case "move":
            kinds = {"mouse_move", "mouse_drag"}
        case "click" | "double":
            kinds = {"mouse_move", "mouse_down", "mouse_up"}
        case "drag":
            kinds = {"mouse_move", "mouse_down", "mouse_drag", "mouse_up"}
        case "scroll":
            kinds = {"mouse_move", "scroll"}
        case "type":
            kinds, text = {"unicode"}, a["text"]
        case "press":
            kinds, keys = {"key_down", "key_up"}, set(a["keys"])
        case "hold" if a["key"] == "mouse":
            kinds = {"mouse_down"}
        case "release" if a["key"] == "mouse":
            kinds = {"mouse_up"}
        case "hold":
            kinds, keys = {"key_down"}, {a["key"]}
        case "release":
            kinds, keys = {"key_up", "mouse_up"}, None if a["key"] == "all" else {a["key"]}
    if points:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        region = (min(xs) - PAD_PX, min(ys) - PAD_PX, max(xs) + PAD_PX, max(ys) + PAD_PX)
    return Envelope(frozenset(kinds), frozenset(keys) if keys is not None else None, region, text,
                    time.monotonic() + ttl, window if kinds & KEY_EVENTS else None)


class Record:
    """One line of text per clearance: act, tier, verdict, reviewer, time. No pictures and no typed text."""

    def __init__(self, path: Path | None = None):
        self.path, self.lines = path, deque(maxlen=200)

    def add(self, line: str) -> None:
        line = rv.clean(line)
        self.lines.append(line)
        self.write(line)

    def write(self, line: str) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > 1_000_000:
                self.path.replace(self.path.with_suffix(".log.1"))
            with self.path.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now().astimezone().isoformat(timespec='milliseconds')} {line}\n")
        except OSError:
            pass


def logged(cmd: Command) -> str:
    """The act as it is written to the log: what typed or said text holds is never kept, and neither is a typed key."""
    if cmd.verb in ("type", "say", "text", "done", "note"):
        return f"{cmd.verb} [{len(cmd.args.get('text', ''))} chars]"
    if cmd.verb == "point_at":
        return f"point {cmd.args['x']} {cmd.args['y']}"
    if cmd.verb in ("press", "hold") and len(typed := set(cmd.args.get("keys") or [cmd.args["key"]]) - {"shift"}) == 1 \
            and (len(key := next(iter(typed))) == 1 or key == "space"):
        return f"{cmd.verb} [1 key]"
    return cmd.raw


@dataclass
class Verdict:
    action: str  # allow | confirm | deny
    reason: str = ""
    tier: int = 1
    reviewer: str = ""
    review_ms: float | None = None
    consequence: str | None = None  # send | delete | pay | post | system
    question: str = ""
    frame: Frame | None = field(default=None, repr=False, compare=False)  # the frame the line was written on
    where: Where | None = field(default=None, repr=False, compare=False)
    allowed: Allowed | None = field(default=None, repr=False, compare=False)


@dataclass
class Entry:
    """One act for the second model: where it lands, why the rules did not settle it, and the shell line typed so far."""
    cmd: Command
    frame: Frame | None
    where: Where
    why: str
    detail: str = ""
    at: tuple[float, float] | None = None  # where in the frame it lands, when the line does not say (a held mouse let go)
    asked_for: str = ""  # the user's words that ordered this send: the second model is then asked the one question


@dataclass
class Assessment:
    cmd: Command
    frame: Frame | None
    t1: Tier1
    held: tuple[str, ...]
    settled: int  # Gate.settled when this was made
    where: Where | None = None
    review: asyncio.Future | None = None
    checked: bool = True  # False: made while checks were off, so nothing was judged


def window_label(w: Where) -> str:
    return rv.clean(f'{w.app} "{w.title[:60]}"') if w.app or w.title else ""


def frame_point(cmd: Command) -> tuple[float, float] | None:
    """Where the act lands in the frame it was written on: where a drag ends."""
    a = cmd.args
    if "x2" in a:
        return a["x2"], a["y2"]
    return (a["x"], a["y"]) if "x" in a else None


def memo_key(e: Entry, crop: bytes | None) -> tuple:
    a = e.cmd.args
    return (e.cmd.verb, e.cmd.raw if e.cmd.verb in ("type", "press", "open") else a.get("target", ""), a.get("button"), a.get("count"),
            e.where.app, e.where.title, e.detail, e.asked_for, hashlib.blake2b(crop or b"", digest_size=8).digest())


NO_ANSWER = "the reviewer gave no answer for this act"


class Safeguard:
    """What a session shares. Every review it starts is a task kept here, so a stop, a new request or a close ends it."""

    def __init__(self, cfg, record: Record | None = None, know: deskmod.Knowledge | None = None):
        self.cfg, self.record = cfg, record or Record()
        self.know = know or deskmod.DEFAULT
        self.said: deque[str] = deque(maxlen=SAID_KEPT)
        self.own: list[str] = []  # the user's own words in this request, typed or heard: the only words that can ask for a send
        self.spent = False  # the send the latest words ordered has been let through
        self.typed_in = ""  # the window where the last act typed text, if nothing else has been done since
        self.memo: dict[tuple, rv.Review] = {}
        self.reviewers: dict[str, rv.Reviewer] = {}
        self.terminals: tuple[str, ...] | None = None
        self.typed: dict[str, str | None] = {}  # the shell line typed so far in each terminal window; in memory only
        self.checks_off = False  # the testing switch: set only by the app's settings window, and never saved
        self.rules = UserRules()  # the user's own rules: swapped whole (use_rules), read for every act
        self.copied = False  # Do It copied or cut something during this request
        self.fielded: set[str] = set()  # windows where a field was clicked or typed in since; cleared by Tab and by other clicks
        self.recent = ""  # the characters typed in one field just now: in memory only, never logged or shown
        self.recent_in = ""  # the window they were typed in
        self.awaiting = 0  # lines waiting on a review that has not answered yet (the island's "Checking")
        self._tasks: set[asyncio.Task] = set()
        self._closed = False
        self._learned = threading.Event()
        self._learned.set()

    def learn_desk(self) -> None:
        """Read the desk's binds and, the first time, the terminals installed."""
        if self.terminals is None:
            self.terminals = deskmod.installed_terminals()
        self.know = deskmod.read(terminals=self.terminals)

    def learn_in_background(self) -> None:
        """Learn the desk off the caller's thread; the first act of the request waits for it (`ready`)."""
        self._learned.clear()
        threading.Thread(target=self._learn, daemon=True).start()

    def _learn(self) -> None:
        try:
            self.learn_desk()
        finally:
            self._learned.set()

    async def ready(self) -> None:
        if not self._learned.is_set():
            await asyncio.to_thread(self._learned.wait, LEARN_WAIT_S)

    def use_rules(self, rules: UserRules) -> None:
        """The user changed their rules: they hold from the next act, and no earlier yes from the second look stands."""
        self.rules = rules
        self.memo.clear()

    def heard(self, text: str) -> None:
        """The user spoke: what was judged before no longer holds."""
        if text.strip():
            self.said.append(" ".join(text.split())[:SAID_CHARS])
            self.memo.clear()

    def user_asked(self, text: str) -> None:
        """The user typed or said this in the open request. Only the session's request and steer paths call it: it is
        what lets "Do it when I ask" send without a card, so nothing a model, a page or a tool wrote may reach it. Words
        are never dropped to make room: the one past the limit is kept for intent.py, which answers no to more."""
        if text.strip() and len(self.own) <= OWN_KEPT:
            self.own = [*self.own, " ".join(text.split())[:OWN_CHARS]]
            self.spent = False  # a new thing the user said is a new order, or none

    def forget_words(self) -> None:
        self.own, self.spent = [], False

    def asks_to_send(self, consequence: Consequence) -> str | None:
        """A short quote of what the user last said when it orders this kind of act (a send or a post), and nothing said
        in this request holds it, and the send it ordered has not gone yet. Otherwise None."""
        if self.spent or (o := send_ask(self.own)) is None:
            return None
        return o.quote if ("post" if consequence is Consequence.POST else "send") in o.kinds else None

    def new_request(self, keep_words: bool = False) -> None:
        if not keep_words:
            self.forget_words()
        self.typed_in = ""
        self.memo.clear()
        self.copied = False
        self.fielded.clear()
        self.recent = ""
        self.cancel()

    def cancel(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    def ran(self, cmd: Command, where: Where | None) -> None:
        """An act was cleared: what it leaves behind for the rules (a copy, a line typed in a terminal, a field in use,
        the characters typed so far)."""
        text = cmd.args.get("text", "") if cmd.verb == "type" else ""
        self.typed_in = window_key(where) if text.strip() and where is not None and not LINE_BREAK.search(text) \
            and "\t" not in text else ""  # the next act is Enter right after typed text, or it is not
        if cmd.verb in ("click", "double", "drag"):
            self.recent = ""  # a click puts the keyboard in another field
        if cmd.verb in ("click", "double", "drag") and where is not None:
            (self.fielded.add if FIELD_LABEL.search(cmd.args.get("target") or "") else self.fielded.discard)(window_key(where))
        if cmd.verb not in ("press", "type", "hold"):
            return
        keys = set(cmd.args.get("keys") or [cmd.args.get("key")])
        if cmd.verb == "press" and keys & {"control", "cmd"} and keys & {"c", "x", "insert"}:
            self.copied = True
        if cmd.verb == "type" or cmd.verb == "press":
            self.remember(cmd, where)
        if "tab" in keys or cmd.verb == "type" and "\t" in cmd.args["text"]:  # the keyboard moved on
            self.fielded.discard(window_key(where)) if where is not None else self.fielded.clear()
        if where is None:  # a key that needed no window: it may have edited the line of any terminal
            self.typed = {k: None for k in self.typed}
        elif self.know.is_terminal(where.app):
            self.typed[window_key(where)] = next_line(self.typed.get(window_key(where), ""), cmd)

    def remember(self, cmd: Command, where: Where | None) -> None:
        """The characters typed in this field so far. Tab, Enter, a line break, a click or another window ends the run: the
        next characters are another cell or box, not more of the same number."""
        act = Act(cmd)
        in_here = window_key(where) if where is not None else ""
        if cmd.verb == "press" and act.keys & {"tab", "return"}:
            self.recent = ""
        elif piece := typed_piece(act):
            if in_here != self.recent_in:
                self.recent = ""
            self.recent_in = in_here
            joined = self.recent + ("\n" if cmd.verb == "type" and self.recent else "") + piece
            self.recent = (RUN_END.split(joined)[-1] if RUN_END.search(piece) else joined)[-RECENT_CHARS:]
            if cmd.verb == "type" and len(piece) > 1 and where is not None:  # a lone key may be a shortcut, not typing
                self.fielded.add(window_key(where))
        elif cmd.verb == "press" and act.keys - {"shift"} == {"delete"}:
            self.recent = self.recent[:-1]

    def reviewer(self, actor: str) -> rv.Reviewer:
        if actor not in self.reviewers:
            self.reviewers[actor] = rv.make_reviewer(actor, self.cfg)
        return self.reviewers[actor]

    async def warm(self, actor: str) -> None:
        try:
            if not self._closed:
                await self.reviewer(actor).warm()
        except Exception:
            pass

    async def close(self) -> None:
        self._closed = True
        self.forget_words()
        self.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for r in self.reviewers.values():
            await r.close()
        self.reviewers.clear()

    def brief(self, items: list[rv.Item], actor: str) -> rv.Brief:
        return rv.Brief(tuple(items), tuple(self.said), tuple(list(self.record.lines)[-rv.RECENT:]), actor,
                        self.rules.lines())

    def start(self, actor: str, entries: list[Entry]) -> list[asyncio.Future]:
        """Review these acts in one call. The reviews run on their own; each future holds one Review and never raises."""
        loop = asyncio.get_running_loop()
        futures = [loop.create_future() for _ in entries]
        task = loop.create_task(self._run(actor, entries, futures))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda _t: self._settle(futures, actor))  # a task cancelled before it began never ran its own
        return futures

    @staticmethod
    def _settle(futures: list[asyncio.Future], actor: str) -> None:
        for f in futures:
            if not f.done():
                f.set_result(rv.no("the review was cancelled, so this was not done", actor))

    async def _run(self, actor: str, entries: list[Entry], futures: list[asyncio.Future]) -> None:
        name, why = actor, "the review ended before this act was judged, so it was not done"
        try:
            if self._closed:
                raise asyncio.CancelledError
            crops = await asyncio.to_thread(lambda: [self.crop(e) for e in entries])
            todo = []
            for i, (e, crop) in enumerate(zip(entries, crops)):
                if (hit := self.memo.get(key := memo_key(e, crop))) is not None:
                    futures[i].set_result(hit)
                else:
                    todo.append((i, key, e, crop))
            if todo:
                reviewer = self.reviewer(actor)
                name = reviewer.name
                for start in range(0, len(todo), rv.MAX_ITEMS):
                    chunk = todo[start:start + rv.MAX_ITEMS]
                    brief = self.brief([rv.Item(n, e.cmd.raw, e.cmd.args.get("target", ""), window_label(e.where), e.why,
                                                crop, e.detail, e.asked_for) for n, (_, _, e, crop) in enumerate(chunk, 1)], actor)
                    results = await self.ask(reviewer, brief)
                    for n, (i, key, *_) in enumerate(chunk):
                        r = results[n] if n < len(results) else rv.no(NO_ANSWER, name)
                        if r.verdict == "safe":
                            self.memo[key] = r
                        if not futures[i].done():
                            futures[i].set_result(r)
        except asyncio.CancelledError:
            why = "the review was cancelled, so this was not done"
            raise
        except Exception as exc:
            why = rv.explain(exc, self.cfg.review_timeout_s)
        finally:
            for f in futures:
                if not f.done():
                    f.set_result(rv.no(why, name))

    async def ask(self, reviewer: rv.Reviewer, brief: rv.Brief) -> list[rv.Review]:
        t0 = time.perf_counter()
        try:
            return await asyncio.wait_for(reviewer.review(brief), self.cfg.review_timeout_s)
        except Exception as exc:
            log.info("a review failed", exc_info=True)
            why = rv.explain(exc, self.cfg.review_timeout_s)
        return [rv.no(why, reviewer.name, (time.perf_counter() - t0) * 1000) for _ in brief.items]

    @staticmethod
    def crop(e: Entry) -> bytes | None:
        if e.frame is None or e.cmd.verb == "type":
            return None
        if (p := e.at or frame_point(e.cmd)) is not None:
            return rv.crop_around(e.frame, *p)
        return rv.crop_box(e.frame, (0, 0, e.frame.width, e.frame.height))

    async def arm(self, actor: str, order, example: Frame, window, lease: Lease, live: bool) -> Allowed:
        """A standing order: tier 2 looks once at the whole order, and the Allowed it gets is the envelope every later
        event is checked against. `window`: the guard's window the order is confined to, or None. Raises ValueError with
        a reason the model can act on."""
        m = Mapping.for_frame(example)
        if window is not None and (r := self.rules.windows(window.names, window.title)):
            raise ValueError(broken(r, f'The window there ("{window.title[:60]}") is one it covers'))
        where = Where(" ".join(window.names), window.title, window.id) if window else Where()
        if window is not None:
            region = (window.x - 2, window.y - 2, window.x + window.w + 2, window.y + window.h + 2)
        elif order.within:
            (x0, y0), (x1, y1) = (m.to_global(order.within[0], order.within[1]),
                                  m.to_global(order.within[0] + order.within[2], order.within[1] + order.within[3]))
            region = (x0 - 2, y0 - 2, x1 + 2, y1 + 2)
        else:
            region = None
        act = f"standing order: {order.line}"
        plain_keys = bool(order.keys) and set(order.keys) <= ARROWS and not where.kinds
        if live and not plain_keys and not self.checks_off:
            crop = rv.crop_box(example, order.within or (0, 0, example.width, example.height)) if order.keys \
                else rv.crop_around(example, *order.at)
            e = Entry(Command("reflex", {"target": order.label}, act), example, where,
                      (f"a standing order presses these keys, each when the user says it, for up to {order.seconds:g} s"
                       if order.heard else
                       f"a standing order presses {order.keys[0]} once, the first time a vision model says this is true "
                       f"of the picture: {json.dumps(order.judged, ensure_ascii=False)}. It waits up to {order.seconds:g} s "
                       "and presses nothing else" if order.judged else
                       f"a standing order repeats {'these keys' if order.keys else 'this click'} for up "
                       f"to {order.seconds:g} s with no look in between"))
            item = rv.Item(1, e.cmd.raw, e.cmd.args["target"], window_label(where), e.why, crop)
            asked = time.monotonic()
            (r,) = await self.ask(self.reviewer(actor), self.brief([item], actor))
            stamp("review", reviewer=r.reviewer, verdict=r.verdict, start_mono=asked, end_mono=time.monotonic(),
                  crop_bytes=len(crop or b""))
            self.record.add(f"tier=2 verdict={r.verdict} reviewer={r.reviewer} {r.ms:.0f}ms actor={actor} act={act[:120]} "
                            f"window={window_label(where)}")
            if r.verdict != "safe":
                raise ValueError("the second look says no: " + r.reason if r.verdict == "unsafe" else
                                 f"the second look says this could send, delete, pay or post: {r.reason}")
            tier, who = 2, r.reviewer
        elif self.checks_off:
            tier, who = 0, ""
            self.record.add(f"tier=0 verdict=allow reviewer= 0ms actor={actor} act={act[:120]} why={CHECKS_OFF}")
        else:
            tier, who = 1, ""
            self.record.add(f"tier=1 verdict=safe reviewer= 0ms actor={actor} act={act[:120]}"
                            + ("" if live else " (dry run)"))
        kinds = {"key_down", "key_up"} if order.keys else {"mouse_move", "mouse_down", "mouse_up"}
        env = Envelope(frozenset(kinds), frozenset(order.keys) if order.keys else None, region, None,
                       time.monotonic() + order.seconds + 5)
        return Allowed(_KEY, act, tier, who, env, lease)


class Gate:
    """What Brain calls: `batch` (or `assess`) as lines come in, `finalize` for each line in order, just before it runs.
    A subclass says where the windows are (`read_where`) and how the user is asked (`ask`)."""

    def __init__(self, sg: Safeguard, actor: str = "claude", *, live: bool = False, held: set[str] | None = None):
        self.sg, self.actor, self.live = sg, actor, live
        self.held = held if held is not None else set()
        self.settled = 0

    def read_where(self, cmd: Command, frame: Frame | None) -> Where:
        return Where()

    def read_control(self, cmd: Command, frame: Frame | None) -> Control:
        """What accessibility says this act lands on; unknown unless a subclass reads it. Never raises."""
        return Control()

    def held_keys(self) -> set[str]:
        """The keys held down now."""
        return self.held

    def tabbed(self) -> frozenset[str]:
        """The windows where the keyboard may be on a button: Tab pressed there, and no click or typing since."""
        return frozenset()

    def test_mode(self) -> bool:
        """True when a send, delete, pay or post is only ever shown, never done: then nobody needs to review it."""
        return False

    def sends_when_asked(self) -> bool:
        """True when the user chose that a send or a post their own words asked for needs no card."""
        return False

    async def fresh_look(self, cmd: Command, frame: Frame) -> Frame | None:
        """A new picture when the screen around the target no longer looks like `frame`, None when it does. Raises
        StaleLook when the screen cannot be looked at."""
        return None

    def reviewed(self, cmd: Command, t1: Tier1) -> bool:
        if not (isinstance(t1, Escalate) and self.live and cmd.verb != "reflex"):
            return False
        return not (t1.consequence is not None and t1.consequence.real and self.test_mode())

    async def ask(self, cmd: Command, v: Verdict, review: asyncio.Future | None) -> str:
        """Why the user said no, or "" for yes (terminal); a subclass shows a card."""
        prompt = f"\n[confirm] {cmd.raw}  ({v.reason}). Run it? [y/N] "
        try:
            answer = await asyncio.wait_for(asyncio.to_thread(input, prompt), timeout=60)
        except Exception:
            answer = ""
        return "" if answer.strip().lower() in {"y", "yes"} else "the user said no"

    async def judged(self, review: asyncio.Future) -> rv.Review:
        """The review, without cancelling it when the caller is: the other acts of its batch read the same future."""
        if review.done():
            return review.result()
        self.sg.awaiting += 1
        try:
            return await asyncio.shield(review)
        finally:
            self.sg.awaiting -= 1

    async def tier1(self, cmd: Command, frame: Frame | None, held: tuple[str, ...], rules=check) -> tuple[Tier1, Where | None]:
        act = Act(cmd, None, held, self.sg.know, self.tabbed(), self.sg.typed, self.sg.copied, frozenset(self.sg.fielded),
                  self.sg.recent, self.sg.recent_in, self.sg.rules, None, tuple(self.sg.own))
        where = None
        while True:  # each fact is read once, so this ends
            try:
                return rules(act) or PASS, where
            except NeedsWindow:
                try:
                    where = await asyncio.to_thread(self.read_where, cmd, frame)
                except WindowUnreadable as exc:
                    return Deny(str(exc)), None
                act.look(where)
            except NeedsControl:
                act.sense(await asyncio.to_thread(self.read_control, cmd, frame))

    async def assess(self, cmd: Command, frame: Frame | None = None) -> Assessment:
        return (await self.batch([(cmd, frame)]))[0]

    def entry(self, cmd: Command, frame: Frame | None, where: Where | None, t1: Escalate, asked_for: str = "") -> Entry:
        where = where or Where()
        return Entry(cmd, frame, where, t1.reason, t1.detail, asked_for=asked_for)

    async def batch(self, pairs: list[tuple[Command, Frame | None]]) -> list[Assessment]:
        """Tier 1 for every line at once, and one review call for all the lines that need a second look. The review
        keeps running while this returns, so the lines before it run meanwhile."""
        if self.sg.checks_off:
            held = tuple(sorted(self.held_keys()))
            return [Assessment(c, f, Pass(), held, self.settled, checked=False) for c, f in pairs]
        await self.sg.ready()
        held = tuple(sorted(self.held_keys()))
        firsts = await asyncio.gather(*(self.tier1(c, f, held) for c, f in pairs))
        out = [Assessment(cmd, frame, t1, held, self.settled, where) for (cmd, frame), (t1, where) in zip(pairs, firsts)]
        needing = [a for a in out if self.reviewed(a.cmd, a.t1)]
        if needing:
            for a, fut in zip(needing, self.sg.start(self.actor, [self.entry(a.cmd, a.frame, a.where, a.t1) for a in needing])):
                a.review = fut
        return out

    async def finalize(self, cmd: Command, a: Assessment) -> Verdict:
        """Judge the line again where it will land, wait for whoever must say yes, and look at the window once more:
        what was judged is the window, so a window that changed while this waited is judged afresh."""
        if self.sg.checks_off:
            return await self.unchecked(cmd, a)
        if not a.checked:  # assessed while checks were off, and they are on now
            a = await self.assess(cmd, a.frame)
        for _ in range(REJUDGED):
            held = tuple(sorted(self.held_keys()))
            t1, where, review = a.t1, a.where, a.review
            ran_since = a.settled != self.settled or a.held != held
            if cmd.verb in NEEDS_WINDOW and (ran_since or a.where is not None):
                t1, where = await self.tier1(cmd, a.frame, held)
                if review is not None and (not isinstance(t1, Escalate) or a.held != held or (where is None) != (a.where is None)
                                           or where is not None and not same_window(where, a.where)):
                    review = None
            if review is None and self.reviewed(cmd, t1):
                (review,) = self.sg.start(self.actor, [self.entry(cmd, a.frame, where, t1)])
            v = await self.settle(cmd, t1, where, review, a.frame, ran_since)
            if v.action == "deny" or where is None or not isinstance(t1, Escalate) or cmd.verb not in NEEDS_WINDOW:
                break  # nothing waited, or nothing depends on the window
            try:
                here = await asyncio.to_thread(self.read_where, cmd, a.frame)
            except WindowUnreadable as exc:
                v = Verdict("deny", str(exc), v.tier, v.reviewer, v.review_ms, frame=v.frame)
                break
            if same_window(here, where):
                break
            a = replace(a, review=None, where=where, held=held, settled=self.settled)
        else:
            v = Verdict("deny", "the window kept changing while this was being judged: look again", frame=a.frame)
        return self.cleared(cmd, v, where)

    def cleared(self, cmd: Command, v: Verdict, where: Where | None) -> Verdict:
        """What follows a verdict: the clearance, what the act leaves behind, and the log line."""
        v.allowed = None if v.action == "deny" else self.allow(cmd, v.frame, v, where)
        if v.action != "deny":
            if cmd.verb in CHANGES:
                self.settled += 1
            if cmd.verb == "hold":
                self.held.add(cmd.args["key"])
            elif cmd.verb == "release":
                if cmd.args["key"] == "all":
                    self.held.clear()
                else:
                    self.held.discard(cmd.args["key"])
            self.sg.ran(cmd, where)
        self.log(cmd, v, where)
        return v

    async def unchecked(self, cmd: Command, a: Assessment) -> Verdict:
        """Checks off (a testing switch): no rule but the user's own, no review, no question. A key is still bound to the
        window it was aimed at, because InputPort sends it nowhere else; if the window cannot be read it is bound to none."""
        if self.sg.rules.blocks:  # the user's own rules hold with checks off too
            t1, _ = await self.tier1(cmd, a.frame, tuple(sorted(self.held_keys())), yours)
            if isinstance(t1, Deny):
                return self.cleared(cmd, Verdict("deny", t1.reason, frame=a.frame), None)
        where = None
        if cmd.verb in ("type", "press") or cmd.verb == "hold" and cmd.args["key"] != "mouse":
            try:
                where = await asyncio.to_thread(self.read_where, cmd, a.frame)
            except WindowUnreadable:
                pass
        return self.cleared(cmd, Verdict("allow", CHECKS_OFF, 0, frame=a.frame), where)

    def allow(self, cmd: Command, frame: Frame | None, v: Verdict, where: Where | None = None) -> Allowed:
        window = where if where is not None and (where.app or where.address) else None
        return Allowed(_KEY, logged(cmd), v.tier, v.reviewer, envelope_for(
            cmd, Mapping.for_frame(frame) if frame is not None else None, window=window))

    async def settle(self, cmd: Command, t1: Tier1, where: Where | None, review: asyncio.Future | None,
                     frame: Frame | None, ran_since: bool = False) -> Verdict:
        match t1:
            case Pass():
                return Verdict("allow", frame=frame)
            case Deny(reason):
                return Verdict("deny", reason, frame=frame)
        if not self.live:  # nothing is posted: say what would have been asked
            return Verdict("confirm" if t1.consequence else "allow", t1.reason,
                           consequence=t1.consequence.value if t1.consequence else None, question=t1.question,
                           where=t1.where, frame=frame)
        if t1.consequence is not None:
            v = Verdict("confirm", t1.reason, consequence=t1.consequence.value, question=t1.question, frame=frame,
                        where=t1.where)
            if t1.consequence in (Consequence.SEND, Consequence.POST) and self.sends_when_asked() \
                    and (quote := self.sg.asks_to_send(t1.consequence)):
                return await self.asked_for(cmd, v, t1, where, review, quote)
            return await self.asked(cmd, v, review)
        r = await self.judged(review)
        if r.verdict == "safe" and ran_since and frame is not None and frame_point(cmd) is not None:
            try:
                fresh = await self.fresh_look(cmd, frame)
            except StaleLook as exc:
                return Verdict("deny", str(exc), 2, r.reviewer, r.ms, frame=frame)
            if fresh is not None:  # the picture the review saw is gone: look again at this one
                frame = fresh
                (review,) = self.sg.start(self.actor, [self.entry(cmd, frame, where, t1)])
                r = await self.judged(review)
        match r.verdict:
            case "safe":
                return Verdict("allow", r.reason, 2, r.reviewer, r.ms, frame=frame)
            case "unsafe":
                return Verdict("deny", f"the second look says no: {r.reason}", 2, r.reviewer, r.ms, frame=frame)
        if self.test_mode():
            return Verdict("deny", TEST_MODE, 2, r.reviewer, r.ms, frame=frame)
        w = where or Where()
        v = Verdict("confirm", r.reason, 2, r.reviewer, r.ms, Consequence.SYSTEM.value,
                    f"Do this?\n{describe(cmd)}{w.named()}\n{r.reason}", frame=frame, where=w)
        return await self.asked(cmd, v, None)

    def plain_send(self, cmd: Command, t1: Escalate) -> bool:
        """Is this one act, plainly and by itself, the message send (or the post) the user's words ordered? Only a click on
        a plain send label, or Enter in a mail or chat window straight after typing there with no Tab, click or other act
        between, in a window that is not also a checkout. Everything else asks: other labels, a double click, a drag, a
        held key, Tab then Enter or Space, a `type` with line breaks (each is a message), a feed."""
        place, a, consequence = t1.where, cmd.args, t1.consequence
        if "shop" in place.kinds or self.held_keys():
            return False
        if cmd.verb == "click":
            label = " ".join((a.get("target") or "").replace("_", " ").split())
            plain = PLAIN_SEND[consequence].fullmatch(label)
            chat = plain and plain.groupdict().get("chat")
            return (a.get("button") == "left" and a.get("count", 1) == 1 and plain is not None
                    and not (chat and (NOT_A_CHAT.search(chat) or VETO.search(chat.lower()))))
        if cmd.verb != "press" or consequence is not Consequence.SEND or self.sg.typed_in != window_key(place):
            return False
        tabbed = self.tabbed()
        if place.address in tabbed or "*" in tabbed:
            return False
        keys = {unside(k) for k in a["keys"]}
        return keys == {"control", "return"} and "mail" in place.kinds or keys == {"return"} and "chat" in place.kinds

    async def asked_for(self, cmd: Command, v: Verdict, t1: Escalate, where: Where | None,
                        review: asyncio.Future | None, quote: str) -> Verdict:
        """A send or a post the user's own words ordered: no card for a plain one, and nothing else is skipped. Tier 1 has
        judged it. The second model is asked the one question, whether this act sends what the user ordered, and only a
        plain yes lets it through (a "consequential", an unsafe, an unclear answer or none is a card). The picture is looked
        at again when the target may have moved, as after a yes. Right before it goes, what let it through is read again:
        the setting, the user's words, the window. The one send the words ordered is then spent. Any doubt is the card."""
        consequence, frame = t1.consequence, v.frame
        if not self.plain_send(cmd, t1) or self.sg.asks_to_send(consequence) is None:
            return await self.asked(cmd, v, review)
        for _ in range(2):
            (ours,) = self.sg.start(self.actor, [self.entry(cmd, frame, where, t1, quote)])
            r = await self.judged(ours)
            if r.verdict != "safe" or frame is None or frame_point(cmd) is None:
                break
            try:
                fresh = await self.fresh_look(cmd, frame)
            except StaleLook:
                return await self.asked(cmd, v, review)
            if fresh is None:
                break
            frame = fresh
        else:  # the target moved again while it was looked at again
            return await self.asked(cmd, v, review)
        confirmed = r.verdict == "safe" and r.reason.lower().startswith("sends")
        try:
            here = await asyncio.to_thread(self.read_where, cmd, frame)
        except WindowUnreadable:
            return await self.asked(cmd, v, review)
        same = (here.app, here.title, here.address) == (t1.where.app, t1.where.title, t1.where.address)
        if not (confirmed and same and self.sends_when_asked() and self.sg.asks_to_send(consequence)):
            return await self.asked(cmd, v, review)  # no await between this check and spending the send
        self.sg.spent = True
        return Verdict("allow", f'user asked: "{quote}"', 2, r.reviewer, r.ms, where=v.where, frame=frame)

    async def asked(self, cmd: Command, v: Verdict, review: asyncio.Future | None) -> Verdict:
        """The user decides, and while they read the card the second model looks; a yes needs both."""
        if review is not None and review.done() and not review.cancelled() and review.result().verdict == "unsafe":
            return Verdict("deny", f"the second look says no: {review.result().reason}", 2, review.result().reviewer,
                           review.result().ms, frame=v.frame)
        why = await self.ask(cmd, v, review)
        r = await self.judged(review) if review is not None and not why else None
        if r is not None and r.verdict == "unsafe":
            why = f"the second look says no: {r.reason}"
        if why:
            return Verdict("deny", why, v.tier, r.reviewer if r else v.reviewer, r.ms if r else v.review_ms, frame=v.frame)
        return Verdict("allow", v.reason + " (confirmed by user)", 2, r.reviewer if r else v.reviewer,
                       r.ms if r else v.review_ms, where=v.where, frame=v.frame)

    def log(self, cmd: Command, v: Verdict, where: Where | None) -> None:
        w = window_label(where) if where else ""
        ms = f"{v.review_ms:.0f}ms" if v.review_ms is not None else "0ms"
        self.sg.record.add(f"tier={v.tier} verdict={v.action} reviewer={v.reviewer} {ms} actor={self.actor} "
                           f"act={logged(cmd)[:120]}" + (f" window={w}" if w else "") + (f" why={v.reason[:80]}" if v.reason else ""))
