"""SIMULATED speed of a standing order on both fixtures. No window, no real screen, no real input, no model.

    env -u WAYLAND_DISPLAY -u DISPLAY .venv/bin/python scripts/reflex_bench.py --runs 5 --out runs/reflex

Real: the fixtures' logic and timers, the capture pipeline from its source on (videorate at 30 fps, scaling, the
Feed), the 4 fps JPEG ring beside it, Session, the gate, the guard, the lease, InputPort and the reflex.
Simulated: the compositor (a 1920x1080 screen at 144 Hz that sends a frame on damage, pointer included, and
repeats the last one after 100 ms, like pipewiresrc's keepalive), the app (a click shows two refreshes later),
Hyprland's answer to the guard (a sleep as long as measured), and the model, which points at the first target.

Sides are run in turn. Each run writes the fixture log and the timing log that clickgrid_report.py reads.
"""
import argparse
import asyncio
import contextlib
import io
import json
import os
import random
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import cairo
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "src"), str(HERE)]

import click_grid  # noqa: E402
import clickgrid_report  # noqa: E402
import dots_grid  # noqa: E402

from do_it.capture.capturer import Capturer  # noqa: E402
from do_it.capture.feed import Feed  # noqa: E402
from do_it.config import DEFAULT_PROTECTED_APPS, Config  # noqa: E402
from do_it.linux.capture import KEEPALIVE_MS, GstStream  # noqa: E402
from do_it.linux.guard import Desk, Guard, Window  # noqa: E402
from do_it.server.session import Session  # noqa: E402
from do_it.types import DisplayGeometry  # noqa: E402

SCREEN_W, SCREEN_H = 1920, 1080
FRAME_W, FRAME_H = 1280, 720
REFRESH_S = 1 / 144
SHOWN_AFTER = 2
DELIVERY_S = 0.0006
ORIGIN = (330, 150)
DISPLAY = DisplayGeometry(1, 0, 0, SCREEN_W, SCREEN_H, 1)
CURSOR = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]


class GridApp:
    name, w, h = "click_grid", click_grid.WIDTH, click_grid.HEIGHT

    def __init__(self, seed, seconds):
        self.game = click_grid.Grid(seed, seconds)

    def tick(self, now):
        return False

    def paint(self, cr):
        self.game.paint(cr)

    def target(self):
        return tuple((i + 0.5) * click_grid.CELL for i in self.game.lit)

    geometry = {"cols": click_grid.COLS, "rows": click_grid.ROWS, "cell_px": click_grid.CELL,
                "grid_px": [click_grid.WIDTH, click_grid.HEIGHT]}


class DotsApp:
    name, w, h = "dots_grid", dots_grid.WIDTH, dots_grid.HEIGHT

    def __init__(self, seed, seconds):
        self.game = dots_grid.Dots(seed, seconds)

    def tick(self, now):
        return self.game.tick(now)

    def paint(self, cr):
        self.game.paint(cr)

    def target(self):
        return self.game.dots[self.game.lit][:2]

    geometry = {"dots": dots_grid.COUNT, "radius_px": dots_grid.RADIUS, "grid_px": [dots_grid.WIDTH, dots_grid.HEIGHT]}


class Screen:
    def __init__(self, app, stream, pointer=True, keepalive_ms=KEEPALIVE_MS):
        self.app, self.pointer, self.keepalive_s = app, pointer, keepalive_ms / 1000
        self.src = stream.pipeline.get_by_name("screen")
        self.Gst = stream._Gst
        self.lock = threading.Lock()
        self.surface = cairo.ImageSurface(cairo.FORMAT_RGB24, SCREEN_W, SCREEN_H)
        self.cr = cairo.Context(self.surface)
        wall = cairo.LinearGradient(0, 0, SCREEN_W, SCREEN_H)
        wall.add_color_stop_rgb(0, 0.10, 0.16, 0.28)
        wall.add_color_stop_rgb(1, 0.46, 0.30, 0.42)
        self.cr.set_source(wall)
        self.cr.paint()
        self.at = (SCREEN_W / 2, SCREEN_H - 40)
        self.due = [0]
        self.moved = True
        self.cpu_s = self.pushed = 0
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        with self.lock:
            self.app.game.begin(time.monotonic())
        self.t0 = time.monotonic()
        self.thread.start()

    def stop(self):
        self._stop.set()
        self.thread.join()

    def _refresh(self, now):
        return int((now - self.t0) / REFRESH_S)

    def damage(self, now):
        self.due.append(self._refresh(now) + SHOWN_AFTER)

    def click(self, x, y):
        with self.lock:
            now = time.monotonic() + DELIVERY_S
            self.app.game.click(x - ORIGIN[0], y - ORIGIN[1], now)
            self.damage(now)

    def _draw(self):
        self.cr.save()
        self.cr.translate(*ORIGIN)
        self.cr.rectangle(0, 0, self.app.w, self.app.h)
        self.cr.clip()
        self.app.paint(self.cr)
        self.cr.restore()

    def _frame(self):
        frame = cairo.ImageSurface(cairo.FORMAT_RGB24, SCREEN_W, SCREEN_H)
        cr = cairo.Context(frame)
        cr.set_source_surface(self.surface)
        cr.paint()
        if self.pointer:
            cr.translate(*self.at)
            cr.move_to(*CURSOR[0])
            for p in CURSOR[1:]:
                cr.line_to(*p)
            cr.close_path()
            cr.set_source_rgb(0, 0, 0)
            cr.fill_preserve()
            cr.set_source_rgb(1, 1, 1)
            cr.set_line_width(1.5)
            cr.stroke()
        frame.flush()
        return bytes(frame.get_data())

    def _run(self):
        last, sent = None, 0.0
        n = 0
        while not self._stop.is_set():
            n = max(n + 1, self._refresh(time.monotonic()))
            if (left := self.t0 + n * REFRESH_S - time.monotonic()) > 0:
                time.sleep(left)
            now = time.monotonic()
            with self.lock:
                game = self.app.game
                if game.end is not None and now >= game.end and not game.finished:
                    game.finish(game.end)
                    self.damage(now)
                if self.app.tick(now):
                    self.damage(now)
                redraw = any(d <= n for d in self.due)
                if redraw:
                    self.due = [d for d in self.due if d > n]
                    self._draw()
                moved, self.moved = self.moved and self.pointer, False
            if redraw or moved:
                last = self._frame()
            elif now - sent < self.keepalive_s:
                continue
            self.src.emit("push-buffer", self.Gst.Buffer.new_wrapped(last))
            sent = now
            self.pushed += 1
        self.cpu_s = time.thread_time()


class Hand:
    name = "simulated"
    mod_hold_ms = 0

    def __init__(self, screen):
        self.screen = screen
        self.posted = 0

    def ensure_open(self):
        pass

    def release_all(self):
        pass

    def post(self, e):
        self.gate()
        self.posted += 1
        if e.x is not None:
            self.screen.at, self.screen.moved = (e.x, e.y), True
        if e.kind == "mouse_up":
            self.screen.click(*self.screen.at)


class Grabber:
    name = "simulated"

    def __init__(self, feed):
        self.feed = feed

    def grab(self, display, max_edge):
        return self.feed.latest().image()


def desk(app, answer_ms):
    win = Window((app.name,), ORIGIN[0], ORIGIN[1], app.w, app.h, "0x1", app.name)
    now = Desk(win.names, (win,), focus=win)

    def read():
        time.sleep(answer_ms / 1000)
        return now

    return read


class AlwaysSafe:
    """The bench measures the reflex, not a model: arming is reviewed once, and here the review is instant."""
    name, family = "bench", "bench"

    async def review(self, brief):
        from do_it.safety.review import Review

        return [Review("safe", "bench", self.name) for _ in brief.items]

    async def warm(self):
        pass

    async def close(self):
        pass


def percentile(values, q):
    return sorted(values)[min(len(values) - 1, int(q * len(values)))] if values else None


async def play(app, pace, seconds, a, log, timing):
    os.environ["DO_IT_TIMING"] = str(timing)
    feed = Feed()
    stream = GstStream(
        f"appsrc name=screen is-live=true format=time do-timestamp=true max-buffers=2 leaky-type=downstream "
        f"caps=video/x-raw,format=BGRx,width={SCREEN_W},height={SCREEN_H},framerate={a.rate}", FRAME_W, FRAME_H, feed)
    screen = Screen(app, stream, pointer=not a.no_pointer, keepalive_ms=a.keepalive_ms)
    session = Session(Config(provider="fake", decider="local"), drive=True)
    session.safeguard.reviewers["claude"] = AlwaysSafe()
    hand = session.input = Hand(screen)
    session.port.use(hand, Guard(DEFAULT_PROTECTED_APPS, desk=desk(app, a.guard_ms)))
    cpu0, t0 = time.process_time(), time.monotonic()
    try:
        screen.start()
        assert feed.wait_newer(0, 5), "no frame"
        session.capture = Capturer(Grabber(feed), DISPLAY, session.clock, session.ring).start()
        await asyncio.sleep(0.5)
        await session.call("observe")
        x, y = (round((o + v) * FRAME_W / SCREEN_W) for o, v in zip(ORIGIN, app.target()))
        line = f"reflex click like {x} {y} {pace + ' ' if pace else ''}for {seconds + 10:g}s"
        (answer,) = await session.call("act", lines=[line])
        assert session.ordering(), answer
        while session.ordering() and not app.game.finished:
            await asyncio.sleep(0.05)
        report = session.reflex.report()
        cpu = (time.process_time() - cpu0) / (time.monotonic() - t0)
    finally:
        await session.close()
        screen.stop()
        stream.stop()
    with open(log, "w") as out:
        head = {"kind": "header", "fixture": app.name, "simulated": True, "geometry": app.geometry, "seed": a.seed,
                "seconds": seconds, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "area_px": [app.w, app.h], "gdk": {"scale": 1.0}}
        for rec in [head, *app.game.records]:
            out.write(json.dumps(rec) + "\n")
    fixture, stamps = clickgrid_report.load(log), clickgrid_report.load(timing)
    rows = clickgrid_report.hits(fixture, stamps)
    summary = fixture[-1]
    assert summary["kind"] == "summary", f"the run did not finish: {report}"
    spans = {name: statistics.median(r["spans"][name] for r in rows if r["spans"])
             for name, _ in clickgrid_report.REFLEX_SPANS}
    errors = clickgrid_report.errors(fixture, stamps)
    (arm,) = clickgrid_report.arming(stamps)
    return {"clicks_per_min": summary["clicks_per_min"], "median_ms": summary["reaction_ms"]["median"],
            "p90_ms": summary["reaction_ms"]["p90"], "max_ms": summary["reaction_ms"]["max"],
            "hits": summary["hits"], **errors, "let_go": report["let_go"],
            "armed_ms": arm["armed_ms"], "first_ms": arm["first_action_ms"], **spans,
            "cpu_pct": 100 * cpu, "screen_cpu_pct": 100 * screen.cpu_s / (time.monotonic() - t0),
            "fps": feed.seq / (time.monotonic() - t0)}


APPS = {"click_grid": GridApp, "dots_grid": DotsApp}
PACES = {"default": "", "fastest": "fastest"}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--seconds", type=float, default=60.0)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", type=Path, default=Path("runs/reflex"))
    p.add_argument("--fixtures", nargs="+", choices=APPS, default=list(APPS))
    p.add_argument("--paces", nargs="+", choices=PACES, default=list(PACES))
    p.add_argument("--guard-ms", type=float, default=3.1, help="one Hyprland desk reading (measured here: median 3.1)")
    p.add_argument("--rate", default="144/1", help="frame rate in the source caps; 0/1 (variable) is never capped")
    p.add_argument("--keepalive-ms", type=float, default=KEEPALIVE_MS)
    p.add_argument("--no-pointer", action="store_true", help="what if the screencast left the pointer out")
    a = p.parse_args(argv)
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        sys.exit("run it with WAYLAND_DISPLAY and DISPLAY unset: it must not be able to reach the real screen")
    a.out.mkdir(parents=True, exist_ok=True)
    print(f"SIMULATED, not a live result. {os.cpu_count()} cores, load {os.getloadavg()}", flush=True)
    results = {(f, pace): [] for f in a.fixtures for pace in a.paces}
    for run in range(1, a.runs + 1):
        for (f, pace), rows in results.items():
            base = a.out / f"{f}-{pace}-{run}"
            log, timing = base.with_suffix(".jsonl"), base.with_suffix(".timing.jsonl")
            timing.unlink(missing_ok=True)
            r = asyncio.run(play(APPS[f](a.seed, a.seconds), PACES[pace], a.seconds, a, log, timing))
            rows.append(r)
            print(f"run {run} {f} {pace}: " + " ".join(f"{k}={v:.1f}" if isinstance(v, float) else f"{k}={v}"
                                                       for k, v in r.items()), flush=True)
    print(f"\nSIMULATED median (range) of {a.runs} runs of {a.seconds:g} s, seed {a.seed}, sides in turn")
    for (f, pace), rows in results.items():
        print(f"  {f} {pace}")
        for k in rows[0]:
            v = [r[k] for r in rows if r[k] is not None]
            if v:
                print(f"    {k:16} {statistics.median(v):8.1f} ({min(v):.1f} to {max(v):.1f})")
    (a.out / "results.json").write_text(json.dumps({f"{f} {pace}": rows for (f, pace), rows in results.items()}, indent=1))


if __name__ == "__main__":
    main()
