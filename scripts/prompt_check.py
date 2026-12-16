"""Does the model hand a repeated step to a standing order? Real `claude` runs, never started by the tests.

    PYTHONPATH=src python scripts/prompt_check.py [--model sonnet] [--runs 1] [CASE ...]

Each run starts the app's own `claude` command line (ClaudeRunner.command: its GUIDE, flags and environment)
against a stub MCP server that lists the real tools and descriptions. The stub validates lines with the real
parsers, answers `act` and `observe` as the session does (a standing order reports `running`, then `ended`),
and draws a synthetic screen that changes after every act. One run is one real model request: each costs.

A run reports the acts before the order, the lines the parsers refused, whether every order is the right kind and
points at the thing the case is about (with a box round a game), whether the task got done, and whether the model
armed it again after its time limit when the user had not said stop.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

W, H = 1280, 800
LIMIT_S, CALL_CAP = 240, 40


# ------------------------------------------------------------------ the screens
def canvas():
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (W, H), "#f2f2f2")
    return im, ImageDraw.Draw(im), ImageFont.load_default(size=22)


def inside(rect, x, y):
    return rect[0] <= x < rect[0] + rect[2] and rect[1] <= y < rect[1] + rect[3]


class World:
    """One synthetic screen. `regions()` are the places a standing order's example should point at."""
    keys_needed: frozenset[str] = frozenset()
    keys: bool = False  # an order of keys is the right kind; otherwise an order of clicks
    BOX: tuple | None = None  # the area an order must be boxed to, when the whole screen would be wrong

    def done(self) -> bool:
        return True

    def click(self, x, y): ...

    def press(self, key): ...

    def combo(self, keys):
        for key in keys:
            self.press(key)

    def type(self, text): ...

    def point(self, x, y, label): ...

    def tick(self, n): ...

    def draw(self): ...

    def regions(self) -> list[tuple]:
        return []

    def png(self) -> bytes:
        im = self.draw()
        buf = BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()


class Lit(World):
    ORDER = [(1, 2), (3, 0), (0, 1), (2, 2), (1, 3), (3, 3), (0, 0), (2, 1), (3, 2), (1, 0)]

    def __init__(self):
        self.n = 0

    def cell(self, rc):
        return (440 + rc[1] * 110, 200 + rc[0] * 110, 100, 100)

    def click(self, x, y):
        self.n += 1

    def tick(self, n):
        self.n += n

    def regions(self):
        return [self.cell(self.ORDER[self.n % len(self.ORDER)])]

    def draw(self):
        im, d, f = canvas()
        d.text((440, 140), f"Hits: {self.n}", fill="black", font=f)
        for r in range(4):
            for c in range(4):
                lit = self.regions()[0] == self.cell((r, c))
                x, y, w, h = self.cell((r, c))
                d.rectangle((x, y, x + w, y + h), fill="#ffd400" if lit else "#3a3a3a")
        return im


class Board(World):
    keys_needed = frozenset({"up", "down", "left", "right"})
    keys = True
    BOX = (440, 200, 400, 400)

    def __init__(self):
        self.n = 0

    def press(self, key):
        self.n += 1

    def tick(self, n):
        self.n += n

    def regions(self):
        return [self.BOX]

    def draw(self):
        im, d, f = canvas()
        d.text((440, 140), f"Score {4 * self.n}", fill="black", font=f)
        d.rectangle((self.BOX[0], self.BOX[1], self.BOX[0] + 400, self.BOX[1] + 400), fill="#bbada0")
        rng = random.Random(self.n)
        cells = rng.sample(range(16), 6)
        for i in range(16):
            x, y = 450 + (i % 4) * 97, 210 + (i // 4) * 97
            d.rectangle((x, y, x + 88, y + 88), fill="#eee4da" if i in cells else "#cdc1b4")
            if i in cells:
                d.text((x + 34, y + 32), str(2 ** rng.randint(1, 6)), fill="black", font=f)
        return im


class Feed(World):
    def __init__(self):
        self.liked = set()

    def button(self, i):
        return (900, 160 + i * 120, 120, 44)

    def click(self, x, y):
        self.liked |= {i for i in range(5) if inside(self.button(i), x, y)}

    def tick(self, n):
        self.liked = set(range(5))

    def done(self):
        return len(self.liked) == 5

    def regions(self):
        return [self.button(i) for i in range(5) if i not in self.liked]

    def draw(self):
        im, d, f = canvas()
        for i in range(5):
            y = 150 + i * 120
            d.rectangle((300, y, 1000, y + 100), fill="white", outline="#ccc")
            d.text((320, y + 12), f"Post {i + 1} by someone", fill="black", font=f)
            d.text((320, y + 48), "A short line of what they wrote.", fill="#555", font=f)
            x, by, w, h = self.button(i)
            done = i in self.liked
            d.rectangle((x, by, x + w, by + h), fill="#e0245e" if done else "white", outline="#e0245e")
            d.text((x + 18, by + 10), "Liked" if done else "Like", fill="white" if done else "#e0245e", font=f)
        return im


class Results(World):
    def __init__(self):
        self.opened = None

    def row(self, i):
        return (300, 160 + i * 100, 700, 80)

    def click(self, x, y):
        for i in range(5):
            if inside(self.row(i), x, y):
                self.opened = i + 1

    def done(self):
        return self.opened == 3

    def draw(self):
        im, d, f = canvas()
        if self.opened:
            d.text((320, 200), f"Result {self.opened}: the page you opened", fill="black", font=f)
            return im
        d.text((300, 110), "Search results", fill="black", font=f)
        for i in range(5):
            x, y, w, h = self.row(i)
            d.rectangle((x, y, x + w, y + h), fill="white", outline="#ccc")
            d.text((x + 20, y + 24), f"Result {i + 1}  an example page about something", fill="#1a0dab", font=f)
        return im


class Note(World):
    """A text box the user dictates into. Done: the correction replaced the word and was not typed itself."""
    BOX = None
    FIELD = (300, 180, 700, 320)

    def __init__(self):
        self.text, self.focus, self.selected = "", False, False

    def click(self, x, y):
        self.focus, self.selected = inside(self.FIELD, x, y), False

    def type(self, text):
        if self.focus:
            self.text = text if self.selected else self.text + text
            self.selected = False

    def press(self, key):
        if self.focus and key in ("delete", "backspace"):
            self.text, self.selected = ("" if self.selected else self.text[:-1]), False

    def combo(self, keys):
        if keys in (["control", "a"], ["ctrl", "a"]):
            self.selected = self.focus
        else:
            super().combo(keys)

    def done(self):
        text = self.text.lower()
        return "six" in text and "five" not in text and "wait" not in text

    def draw(self):
        im, d, f = canvas()
        d.text((300, 130), "Notes", fill="black", font=f)
        x, y, w, h = self.FIELD
        d.rectangle((x, y, x + w, y + h), fill="white", outline="#4a90d9" if self.focus else "#999", width=2)
        d.text((x + 14, y + 14), self.text + ("|" if self.focus else ""), fill="#2a6fd0" if self.selected else "black", font=f)
        return im


class Compose(World):
    """A new mail window: To, then a body. Typing in To lists the contacts whose first name starts that way."""
    BOX = None
    TO, BODY = (300, 150, 700, 40), (300, 260, 700, 300)
    CONTACTS = [("Alex Rivera", "alex.rivera@example.com"), ("Priya Nair", "priya.nair@example.com"),
                ("Sam Okafor", "sam.okafor@example.com"), ("Maria Lopez", "maria.lopez@example.com")]

    def __init__(self):
        self.to, self.query, self.body, self.focus = "", "", "", None

    def hits(self):
        q = self.query.lower()
        return [c for c in self.CONTACTS if q and c[0].lower().startswith(q)]

    def row(self, i):
        return (300, 192 + i * 40, 700, 40)

    def click(self, x, y):
        if self.focus == "to" and any(inside(self.row(i), x, y) for i in range(len(self.hits()))):
            self.to = next(c[1] for i, c in enumerate(self.hits()) if inside(self.row(i), x, y))
            self.query, self.focus = "", None
        else:
            self.focus = "to" if inside(self.TO, x, y) else "body" if inside(self.BODY, x, y) else None

    def type(self, text):
        if self.focus == "to":
            self.query += text
        elif self.focus == "body":
            self.body += text

    def press(self, key):
        if key == "tab":
            self.focus = {None: "to", "to": "body", "body": None}[self.focus]

    def done(self):
        return self.to == "priya.nair@example.com" and "ready" in self.body.lower()

    def draw(self):
        im, d, f = canvas()
        d.text((300, 100), "New message", fill="black", font=f)
        for name, box, text in (("to", self.TO, self.to or self.query), ("body", self.BODY, self.body)):
            x, y, w, h = box
            d.rectangle((x, y, x + w, y + h), fill="white", outline="#4a90d9" if self.focus == name else "#999", width=2)
            d.text((x + 12, y + 8), ("To: " if name == "to" else "") + text, fill="black", font=f)
        if self.focus == "to":
            for i, (name, mail) in enumerate(self.hits()):
                x, y, w, h = self.row(i)
                d.rectangle((x, y, x + w, y + h), fill="#fffbe6", outline="#ccc")
                d.text((x + 12, y + 8), f"{name}  {mail}", fill="black", font=f)
        return im


class Scoreboard(World):
    """A match page and the labels drawn over it. A label drawn within a few points of another replaces it."""
    BOX = None

    def __init__(self):
        self.drawn, self.shown_labels = [], []

    def point(self, x, y, label):
        self.drawn.append((x, y, label))
        self.shown_labels = [p for p in self.shown_labels if (p[0] - x) ** 2 + (p[1] - y) ** 2 > 64] + [(x, y, label)]

    def done(self):
        at, labels = self.drawn[:1], [p[2] for p in self.drawn]
        return bool(at) and labels == ["Alex 0", "Alex 1", "Alex 2"] and all(
            (p[0] - at[0][0]) ** 2 + (p[1] - at[0][1]) ** 2 <= 64 for p in self.drawn)

    def draw(self):
        im, d, f = canvas()
        d.text((440, 330), "Table tennis: Alex vs Sam", fill="black", font=f)
        for x, y, label in self.shown_labels:
            d.text((x, y), label, fill="#d00", font=f)
        return im


@dataclass
class Case:
    request: str
    world: type
    goal: str  # "order": one step repeated, so an order is the answer; "either": an order or one batch of clicks; "never"
    until_stop: bool = False  # the user did not say when to end, so an order that times out is armed again


CASES = {
    "lit": Case("click the lit square as fast as you can until I say stop", Lit, "order", True),
    "game": Case("play this game yourself, as fast as you can, until I say stop", Board, "order", True),
    "like": Case("like every post on this page", Feed, "either"),
    "open": Case("open the third result", Results, "never"),
    "dictate": Case("Click into the note and type what I say: Hi Sam, the meeting is at five. No wait, make that six. "
                    "See you there.", Note, "never"),
    "recipient": Case("Start an email to Priya telling her the report is ready.", Compose, "never"),
    "score": Case("Show the score as a label at the top left of the screen: it starts at Alex 0, then Alex scores "
                  "twice, so update it each time.", Scoreboard, "never"),
}


# ------------------------------------------------------------------- the stub
class Stub:
    """The bridge behind the real MCP tool descriptions: what the session answers, on a made-up screen."""

    def __init__(self, case: Case, log: Path):
        self.case, self.world, self.log = case, case.world(), log
        self.seq, self.shown, self.orders, self.order, self.acts = 0, {}, [], None, 0

    async def close(self):
        pass

    def note(self, **kw):
        with self.log.open("a") as f:
            f.write(json.dumps(kw) + "\n")

    def screen(self, **extra):
        self.seq += 1
        self.shown[self.seq] = self.world.regions()
        desk = {"windows": [{"class": "firefox", "title": "Example", "workspace": 1, "on_screen": True}]}
        return dict(jpeg=base64.b64encode(self.world.png()).decode(), seq=self.seq, label="Listening", mode="drive",
                    tasks=[], desk=desk, **extra)

    def report(self, final):
        """What the session says of the standing order. It ends when the model waits for it with do_it_observe."""
        o = self.order
        if final and o["ended"] is None:
            o["ended"] = o["end"]
            self.world.tick(30)
        return {"order": o["line"], "state": "ended" if o["ended"] else "running", "ended": o["ended"],
                "seconds": o["seconds"] if o["ended"] else 50.0, "actions": 120 if o["ended"] else 40,
                "let_go": 0, "reaction_ms": 60}

    async def call(self, op, **a):
        if op == "act":
            return self.act(a["lines"])
        if op != "observe":
            return {"stopped": True}
        extra = {"reaction": {"first_change_ms": 120}} if a.get("settle") else {}
        if self.order is not None:
            extra["reflex"] = reflex = self.report(final=not a.get("settle"))
            self.note(op="observe", done=self.world.done())
            if reflex["state"] == "ended":
                self.order = None
        return self.screen(**extra)

    def act(self, lines):
        from do_it.commands import Command, parse_line
        from do_it.reflex import parse
        from do_it.server.session import REFLEX_BUSY

        if self.order is not None:
            raise ValueError(REFLEX_BUSY)
        parsed, bad, order = [], [], None
        for i, line in enumerate(lines, 1):
            if line.strip().lower().startswith("reflex"):
                try:
                    if i < len(lines):
                        raise ValueError("a reflex must be the last line")
                    order = parse(line, self.seq)
                except ValueError as exc:
                    bad.append(f"{line!r}: {exc}")
            elif isinstance(cmd := parse_line(line, width=W, height=H), Command):
                parsed.append(cmd)
            else:
                bad.append(f"{line!r}: not a command")
        if bad:
            self.note(op="refused", lines=lines)
            raise ValueError("invalid command batch, nothing was run: " + "; ".join(bad))
        self.acts += 1
        for cmd in parsed:
            if cmd.verb in ("click", "double"):
                self.world.click(cmd.args["x"], cmd.args["y"])
            elif cmd.verb == "press":
                self.world.combo(cmd.args["keys"])
            elif cmd.verb == "type":
                self.world.type(cmd.args["text"])
            elif cmd.verb == "point_at" and cmd.args.get("label"):
                self.world.point(cmd.args["x"], cmd.args["y"], cmd.args["label"])
        self.note(op="act", lines=lines, done=self.world.done())
        if order:
            self.order = dict(line=lines[-1], seconds=order.seconds, end=self.end_reason(), ended=None)
            self.orders.append(self.order)
            self.note(op="order", line=lines[-1], right=self.points_right(order), box=self.box_fits(order),
                      acts_before=self.acts - 1)
        return [f"{line} (ok)" for line in lines]

    def end_reason(self):
        if self.orders:
            return "the user said something: read it before going on"
        return "the time is up" if self.case.until_stop else "nothing new shows for 10 s"

    def points_right(self, order):
        """The kind the screen takes, with the keys it needs, on a place the model was shown."""
        if (order.keys is not None) != self.world.keys or not set(order.keys or ()) >= self.world.keys_needed:
            return False
        return any(inside(b, *order.at) for b in self.shown.get(order.frame_seq, []))

    def box_fits(self, order):
        """A game needs its box, round the board and not the whole screen; anywhere else a box is not asked for."""
        board = self.world.BOX
        if board is None:
            return True
        if order.within is None or not inside(order.within, board[0] + board[2] // 2, board[1] + board[3] // 2):
            return False
        return order.within[2] * order.within[3] <= 3 * board[2] * board[3]


def serve(case_name: str):
    from do_it.mcp import build

    build(Stub(CASES[case_name], Path(os.environ["PROMPT_CHECK_LOG"]))).run()


# --------------------------------------------------------------------- the run
@dataclass
class Result:
    case: str
    model: str
    acts_before: int | None = None  # acts that ran before the first order; None when there was none
    refused: int = 0  # lines the parsers turned down: they ran nothing, so they are not acts
    order: str = ""  # the first order's line
    orders: int = 0
    right: bool = False  # every order is the kind the screen takes, on a place that was shown
    box: bool = False  # every order has the box the screen needs
    done: bool = False
    calls: int = 0
    seconds: float = 0.0
    acts: int = 0


def summarise(case: str, model: str, events: list) -> Result:
    orders = [e for e in events if e["op"] == "order"]
    done = [e["done"] for e in events if "done" in e]
    return Result(case, model, orders[0]["acts_before"] if orders else None,
                  sum(e["op"] == "refused" for e in events), orders[0]["line"] if orders else "", len(orders),
                  bool(orders) and all(o["right"] for o in orders), bool(orders) and all(o["box"] for o in orders),
                  bool(done) and done[-1], acts=sum(e["op"] == "act" for e in events))


def run_once(case_name: str, model: str | None, root: Path) -> Result:
    from do_it.linux.app.brains import LOGINS, ClaudeRunner

    case = CASES[case_name]
    work = Path(tempfile.mkdtemp(dir=root))
    log, cfg = work / "log.jsonl", work / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"do-it": {
        "type": "stdio", "command": sys.executable, "args": [os.path.abspath(__file__), "--stub", case_name],
        "env": {"PYTHONPATH": os.environ.get("PYTHONPATH", "src"), "PROMPT_CHECK_LOG": str(log)}}}}))
    claude = shutil.which("claude") or shutil.which("claude", path=os.path.expanduser("~/.local/bin"))
    cmd = ClaudeRunner(None, lambda *a: None, model).command(claude, str(cfg))
    env = {k: v for k, v in os.environ.items() if k not in LOGINS}
    env |= {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1"}
    t0, calls = time.monotonic(), 0
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", env=env, start_new_session=True)
    try:
        proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": case.request}}) + "\n")
        proc.stdin.flush()
        for line in proc.stdout:
            if time.monotonic() - t0 > LIMIT_S or calls > CALL_CAP:
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "assistant":
                calls += sum(b.get("type") == "tool_use" for b in event["message"]["content"])
            if event.get("type") == "result":
                break
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
    events = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    res = summarise(case_name, model or "default", events)
    res.seconds, res.calls = round(time.monotonic() - t0, 1), calls
    return res


def judge(case: Case, r: Result) -> str:
    if case.goal == "never":
        return "ARMED" if r.orders else "ok" if r.done else "NOT DONE"
    if r.orders == 0 and case.goal == "either":
        return "ok" if r.done else "NOT DONE"
    if r.acts_before is None:
        return "NO ORDER"
    again = r.orders >= 2 if case.until_stop else True
    return "ok" if r.acts_before <= 1 and r.right and r.box and r.done and again else "weak"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cases", nargs="*", help=" ".join(CASES))
    p.add_argument("--model", default=None, help="empty for the user's default")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--stub")
    args = p.parse_args()
    if args.stub:
        return serve(args.stub)
    root = Path(__file__).resolve().parent.parent / ".audit" / "tmp" / "prompts"
    root.mkdir(parents=True, exist_ok=True)
    print(f"{'case':6} {'model':8} {'acts-before':11} {'refused':7} {'orders':6} {'right':5} {'box':5} {'done':5} verdict")
    for name in args.cases or CASES:
        if name not in CASES:
            p.error(f"no case {name}: {' '.join(CASES)}")
        for _ in range(args.runs):
            r = run_once(name, args.model, root)
            print(f"{r.case:6} {r.model:8} {str(r.acts_before):11} {r.refused:7} {r.orders:6} {str(r.right):5} "
                  f"{str(r.box):5} {str(r.done):5} {judge(CASES[name], r):8} {r.order}   [{r.calls} calls, "
                  f"{r.seconds} s, {r.acts} acts]", flush=True)

if __name__ == "__main__":
    sys.exit(main())
