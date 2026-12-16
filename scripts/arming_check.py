"""Where do the seconds go between a request and a standing order running? Real `claude`, a made-up screen.

    PYTHONPATH=src python scripts/arming_check.py run   --log OUT.jsonl [--runs 3] [--model sonnet]
    PYTHONPATH=src python scripts/arming_check.py report OUT.jsonl

`run` starts the app's own Host and ClaudeRunner (real command line, GUIDE, warm process, and the second look at a
standing order by the real Safeguard and its Claude reviewer), but the session behind the MCP tools is a stand-in: its
screen is a 1280x800 JPEG drawn with PIL (a 4x4 grid with one lit square), `observe` and `act` are answered like the
session answers them, and a `reflex` line is parsed and armed by the real `Safeguard.arm`. Nothing touches the desktop,
the keyboard or the camera. Each request is one real model request, and so is each review: `--runs 3` costs about eight
requests in all (a first request, three measured ones counted with it, and a review for each).

DO_IT_TIMING is set to --log. The stamps are the app's own (claude, claude_request, observe, act, review,
reflex_armed). `report` splits request -> running into stages and gives medians per stage.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path

os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)  # the desk profile in the prompt would ask the real compositor
sys.path.insert(0, str(Path(__file__).resolve().parent))

NO_REVIEW = False  # --no-review: arm without the second look, to try a setting of the model's with fewer requests
REQUEST = 'click the blue lit square as fast as you can until I say stop'
W, H = 1280, 800
DESK = {"on_screen": "workspace 1", "windows": ['gtk application "Click the lit square" on 1 (focused, newest, on screen)',
                                                'firefox "Mozilla Firefox" on 1 (on screen)'],
        "keys": [f"super+{n}: Switch to workspace {n}" for n in range(1, 6)]}


def window():
    from do_it.linux.guard import Window

    return Window(("gtk application",), 240, 131, 800, 500, "0x1", "Click the lit square")


def screen_jpeg(n: int) -> bytes:
    """A 4x4 grid with one lit square, like scripts/click_grid.py, as the capturer encodes it (JPEG, quality 70)."""
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (W, H), "#f2f2f2")
    d, font = ImageDraw.Draw(im), ImageFont.load_default(size=22)
    d.text((440, 140), f"Hits: {n}", fill="black", font=font)
    lit = (n % 4, (n * 3) % 4)
    for r in range(4):
        for c in range(4):
            x, y = 440 + c * 110, 200 + r * 110
            d.rectangle((x, y, x + 100, y + 100), fill="#2d6cdf" if (r, c) == lit else "#3a3a3a")
    out = BytesIO()
    im.save(out, "JPEG", quality=70)
    return out.getvalue()


class Stage:
    """What Host needs of a Session, and what the MCP tools call."""

    def __init__(self, cfg, armed: threading.Event):
        from do_it.safety.safeguard import Record, Safeguard

        self.cfg, self.armed = cfg, armed
        self.mode, self.ws = "drive", None
        self.safeguard = Safeguard(cfg, Record(Path(cfg.data_dir) / "actions.log"))
        self.frames, self.seq, self.shown_seq = {}, 0, None
        self.capture = True  # the app has been used before: the capture runs, so a screen can go with the request
        self.ring = type("Ring", (), {"newest": lambda _: self.frames.get(self.seq) or self.shot()})()
        self.asked_mono = self.armed_mono = None
        self.hits = 0

    def asked(self, started_mono, text=""):
        self.safeguard.new_request()
        self.safeguard.heard(text)
        self.asked_mono, self.armed_mono = started_mono, None
        self.armed.clear()

    def steered(self, started_mono, text=""):
        pass

    def end_request(self):
        pass

    async def close(self):
        await self.safeguard.close()

    def shot(self):
        from do_it.types import Frame

        self.seq += 1
        self.shown_seq = self.seq
        self.frames[self.seq] = Frame(screen_jpeg(self.hits), W, H, 0.0, self.seq)
        return self.frames[self.seq]

    async def call(self, op, **args):
        from do_it.clock import stamp

        received = time.monotonic()
        if op == "observe":
            f = self.shot()
            out = dict(jpeg=f.b64(), seq=f.seq, label="Listening", mode="drive", tasks=[], desk=DESK)
            if self.armed_mono is not None:
                out["reflex"] = {"order": "running", "state": "running", "ended": None, "seconds": 1.0, "actions": 1}
            stamp("observe", settle=bool(args.get("settle")), frame_seq=f.seq, frame_mono=received,
                  received_mono=received, returned_mono=time.monotonic(), jpeg_bytes=len(f.jpeg), size=[W, H])
            return out
        if op == "act":
            return await self.act(args["lines"], received)
        if op == "tasks":
            return []
        return {"stopped": True}

    async def act(self, lines, received):
        from do_it.clock import stamp
        from do_it.commands import Command, parse_line
        from do_it.control import Lease
        from do_it.reflex import parse

        for i, line in enumerate(lines, 1):
            if line.strip().lower().startswith("reflex"):
                if i < len(lines):
                    raise ValueError("invalid command batch, nothing was run: a reflex must be the last line")
                order = parse(line, self.shown_seq)
                example = self.frames.get(order.frame_seq)
                if example is None:
                    raise ValueError(f"frame #{order.frame_seq} is gone: look at the screen again, then point at that frame")
                order.must_fit(example.width, example.height)
                stamp("act", mode="drive", received_mono=received, frame_seq=example.seq, commands=[{"verb": "reflex"}])
                try:
                    if not NO_REVIEW:
                        await self.safeguard.arm("claude", order, example, window(), Lease(0, None), True)
                except ValueError as exc:
                    print("  refused:", exc, flush=True)
                    raise
                self.armed_mono = time.monotonic()
                stamp("reflex_armed", order="r_bench", line=order.line, frame_seq=order.frame_seq,
                      armed_mono=self.armed_mono, asked_mono=self.asked_mono)
                self.armed.set()
            elif not isinstance(parse_line(line, width=W, height=H), Command):
                raise ValueError(f"invalid command batch, nothing was run: {line!r}: not a command")
        if not any(line.strip().lower().startswith("reflex") for line in lines):
            stamp("act", mode="drive", received_mono=received, frame_seq=self.seq, commands=[])
        return [f"{line} (ok)" for line in lines]


def host_class():
    import uvicorn

    from do_it.linux.app.brains import Host
    from do_it.mcp import Bridge, build

    class BenchHost(Host):
        async def main(self):
            self.loop = asyncio.get_running_loop()
            self.session = Stage(self.cfg, self.armed)
            mcp = build(Bridge(drive=True, session=self.session), "127.0.0.1", self.port, http=True)
            server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(self.token), log_level="warning"))
            task = asyncio.create_task(server.serve(sockets=[self.sock]))
            while not server.started and not task.done():
                await asyncio.sleep(0.01)
            self.ready.set()
            await self.closing.wait()
            server.should_exit = True
            await asyncio.gather(task, return_exceptions=True)
            await self.session.close()

    return BenchHost


def run(args):
    os.environ["DO_IT_TIMING"] = str(Path(args.log).resolve())
    from do_it.config import Config
    from do_it.linux.app.brains import ClaudeRunner

    global NO_REVIEW
    NO_REVIEW = args.no_review
    cfg = Config(data_dir=tempfile.mkdtemp(prefix="arming-check-"))
    cfg.api_key = lambda vendor: None  # no Gemini key: the second look is a separate Claude session, as in the app
    Host = host_class()
    Host.armed = threading.Event()
    if args.no_review:
        Host.warm_reviewer = lambda self: None
    if args.effort:
        command = ClaudeRunner.command
        ClaudeRunner.command = lambda self, claude, path: command(self, claude, path) + ["--effort", args.effort]
    host = Host(cfg)
    events = []
    runner = ClaudeRunner(host, lambda kind, text: events.append((kind, text)), args.model or None)
    runner.warm()
    time.sleep(args.warm_s)  # the app starts its claude long before the first request
    try:
        for i in range(args.runs):
            events.clear()
            now = time.monotonic()
            print(f"run {i + 1}: {REQUEST!r}", flush=True)
            runner.start(REQUEST, now)
            ok = Host.armed.wait(args.limit_s)
            runner.stop()
            end = time.monotonic() + 20
            while runner.busy and time.monotonic() < end:
                time.sleep(0.05)
            print(f"  armed: {ok}  armed after {1000 * (host.session.armed_mono - now):.0f} ms" if ok else "  never armed", flush=True)
            time.sleep(args.gap_s)
    finally:
        runner.close()
        host.close()


# ------------------------------------------------------------------ the report
def load(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def split(records):
    """One list of records per request, from its claude_request to its reflex_armed."""
    runs, cur = [], None
    for r in records:
        if r["kind"] == "claude_request" and not r["steering"]:
            cur = [r]
            runs.append(cur)
        elif cur is not None and r["kind"] in ("claude", "observe", "act", "review", "reflex_armed"):
            cur.append(r)
            if r["kind"] == "reflex_armed":
                cur = None
    return [r for r in runs if r[-1]["kind"] == "reflex_armed"]


def stages(run):
    """ms per stage for one request, and what the pieces were."""
    req = run[0]
    t0 = req["started_mono"]
    ms = lambda a, b: None if a is None or b is None else round((b - a) * 1000)  # noqa: E731
    tools = [(r["mono"], r["tools"]) for r in run if r["kind"] == "claude" and r["ev"] == "assistant" and r["tools"]]
    observes = [r for r in run if r["kind"] == "observe"]
    results = [r["mono"] for r in run if r["kind"] == "claude" and r["ev"] == "user"]
    acts = [r for r in run if r["kind"] == "act"]
    review = next((r for r in run if r["kind"] == "review"), None)
    armed = run[-1]
    first_event = next((r["mono"] for r in run if r["kind"] == "claude"), None)
    out = {
        "request_to_sent": ms(t0, req["mono"]),
        "sent_to_first_event": ms(req["mono"], first_event),
        "first_screen_in_request": req.get("screen_ms") if req.get("screen") else None,
    }
    act_i = next((i for i, (_, t) in enumerate(tools) if "act" in t), None)
    if act_i is not None:
        before = tools[act_i - 1][0] if act_i else req["mono"]
        out["model_turn_to_observe_call"] = ms(req["mono"], tools[0][0]) if act_i else None
        out["observe_tool"] = ms(observes[0]["received_mono"], observes[0]["returned_mono"]) if observes and act_i else None
        out["model_turn_to_act"] = ms(results[act_i - 1] if act_i else req["mono"], tools[act_i][0])
        out["act_call_arrives"] = ms(tools[act_i][0], acts[0]["received_mono"]) if acts else None
    out["review"] = ms(review["start_mono"], review["end_mono"]) if review else None
    out["act_arrives_to_review"] = ms(acts[0]["received_mono"], review["start_mono"]) if acts and review else None
    out["review_to_running"] = ms(review["end_mono"], armed["armed_mono"]) if review else None
    out["total"] = ms(t0, armed["armed_mono"])
    out["turns"] = sum(1 for r in run if r["kind"] == "claude" and r["ev"] == "assistant" and r["tools"])
    out["image_bytes"] = [r["jpeg_bytes"] for r in observes]
    return out


def report(args):
    records = load(args.path)
    runs = split(records)
    rows = [stages(r) for r in runs]
    names = [k for k in rows[0] if k not in ("image_bytes", "turns")]
    print(f"{len(rows)} requests; reviews: {sum(r['kind'] == 'review' for r in records)}; "
          f"tool turns before arming: {[r['turns'] for r in rows]}; observe image bytes: {rows[0]['image_bytes']}")
    print(f"{'stage':28}" + "".join(f"{'run ' + str(i + 1):>9}" for i in range(len(rows))) + f"{'median':>9}")
    for k in names:
        vals = [r.get(k) for r in rows]
        have = [v for v in vals if v is not None]
        print(f"{k:28}" + "".join(f"{'-' if v is None else v:>9}" for v in vals)
              + f"{'-' if not have else round(statistics.median(have)):>9}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--log", required=True)
    r.add_argument("--runs", type=int, default=3)
    r.add_argument("--model")
    r.add_argument("--effort", help="claude --effort LEVEL, to see what it does to the model's turns")
    r.add_argument("--no-review", action="store_true")
    r.add_argument("--warm-s", type=float, default=8.0)
    r.add_argument("--gap-s", type=float, default=2.0)
    r.add_argument("--limit-s", type=float, default=60.0)
    p = sub.add_parser("report")
    p.add_argument("path")
    a = ap.parse_args()
    run(a) if a.cmd == "run" else report(a)
