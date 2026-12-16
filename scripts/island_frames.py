"""How smoothly the island morphs while a standing order's matching runs: frame intervals of the island's own frame
clock, inside a headless KWin (`kwin_wayland --virtual`, its own Wayland socket, runtime dir, HOME and session bus:
nothing opens on the desktop), first with no load, then with the reflex's real matching (see.sample, see.find,
see.changed_share) on 1920 x 1080 frames at 30 fps in another thread. Broadway is no use here: with no browser
attached its frame clock ticks about once a second.

    PYTHONPATH=src python scripts/island_frames.py [--seconds 12] [--scratch DIR]

Prints median and p99 of the intervals between frames while a morph runs, per condition, against the target:
median <= 17 ms, p99 <= 33 ms. First, a short run with WAYLAND_DEBUG proves the glass on that compositor's real
connection: GTK's ext-background-effect-v1 object, the blur regions it sets as the capsule moves, no protocol error.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET_MEDIAN_MS, TARGET_P99_MS = 17.0, 33.0
FPS = 30


def session(seconds: float, scratch: str | None, debug: bool = False) -> tuple[dict | None, str]:
    """One headless KWin session running the child: (its results, its stderr). `debug`: with WAYLAND_DEBUG=client, so
    stderr holds every request the island's connection sent."""
    work = Path(tempfile.mkdtemp(prefix="f", dir=scratch))  # short: a socket path has 107 bytes
    runtime, out = work / "run", work / "out.json"
    runtime.mkdir(mode=0o700)
    script = work / "session.sh"
    script.write_text(f"#!/bin/sh\n{'WAYLAND_DEBUG=client ' if debug else ''}GDK_BACKEND=wayland GSK_RENDERER=cairo "
                      f"PYTHONPATH={shlex.quote(str(ROOT / 'src'))} "
                      f"exec {shlex.quote(sys.executable)} {shlex.quote(__file__)} --child {seconds} "
                      f"> {shlex.quote(str(out))} 2> {shlex.quote(str(work / 'child.log'))}\n")
    script.chmod(0o755)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "XDG_RUNTIME_DIR": str(runtime),
           "XDG_CONFIG_HOME": str(work / "config")}
    try:
        subprocess.run(["dbus-run-session", "--", "kwin_wayland", "--virtual", "--width", "1920", "--height", "1080",
                        "--socket", "if0", "--no-lockscreen", "--no-global-shortcuts", "--no-kactivities",
                        "--exit-with-session", str(script)], env=env, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=seconds * 4 + 60)
        lines = out.read_text().strip().splitlines() if out.exists() else []
        log = (work / "child.log").read_text(errors="replace") if (work / "child.log").exists() else "no output"
        return (json.loads(lines[-1]) if lines else None), log
    finally:
        shutil.rmtree(work, ignore_errors=True)


def blur_proof(log: str) -> dict:
    """What the island's connection told the compositor about blur, from a WAYLAND_DEBUG=client log: the effect objects
    (GTK makes one per surface), every blur region GTK set as the capsule moved (as bounding boxes), and whether the
    compositor ever sent a protocol error."""
    regions, rects, sizes = 0, [], set()
    for line in log.splitlines():
        if m := re.search(r"wl_region#\d+\.add\((-?\d+), (-?\d+), (\d+), (\d+)\)", line):
            rects.append(tuple(map(int, m.groups())))
        elif "set_input_region" in line or "set_opaque_region" in line:
            rects = []
        elif "set_blur_region" in line:
            regions += 1
            if rects and "(nil)" not in line:
                x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
                sizes.add((max(r[0] + r[2] for r in rects) - x0, max(r[1] + r[3] for r in rects) - y0))
            rects = []
    return {"global": "ext_background_effect_manager_v1" in log and "capabilities(1)" in log,
            "effects": log.count(".get_background_effect("), "set_blur_region": regions,
            "settled sizes": sorted(s for s in sizes if s in ((440, 40), (520, 120), (52, 40))),
            "protocol error": "wl_display#1.error(" in log or "Broken pipe" in log}


def parent() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--scratch", default=None)
    args = ap.parse_args()
    if shutil.which("kwin_wayland") is None:
        raise SystemExit("needs kwin_wayland for a headless compositor with a real frame clock")
    proved, log = session(3.0, args.scratch, debug=True)
    print(f"blur: {json.dumps(blur_proof(log))}{'' if proved else '  (the proof run did not finish)'}")
    results, log = session(args.seconds, args.scratch)
    if results is None:
        sys.stderr.write(log[-3000:])
        return 1
    surface = results.pop("surface")
    print(f"surface: {surface}")
    for name, r in results.items():
        ok = r["median_ms"] <= TARGET_MEDIAN_MS and r["p99_ms"] <= TARGET_P99_MS
        print(f"{name:>10}: {r['intervals']:5d} intervals over {r['morphs']} morphs  median {r['median_ms']:6.2f} ms  "
              f"p99 {r['p99_ms']:6.2f} ms  max {r['max_ms']:6.2f} ms  load {r['load_fps']:5.1f} fps  "
              f"{'meets' if ok else 'MISSES'} the target (median <= {TARGET_MEDIAN_MS:g}, p99 <= {TARGET_P99_MS:g})")
    return 0


# ---------------------------------------------------------------------------- child
class Load:
    """The reflex's own matching on full-HD frames, FPS times a second, on its own thread."""

    def __init__(self) -> None:
        import numpy as np

        from do_it.reflex import see

        rng = np.random.default_rng(7)
        frames = []
        for i in range(4):
            px = rng.integers(0, 2 ** 24, (1080, 1920), dtype=np.uint32) // 64 * 64  # a busy, noisy screen
            px[300:340, 400 + 60 * i:440 + 60 * i] = 0xFF2050E0  # the thing to find, moving
            frames.append(px)
        self.frames, self.see = frames, see
        self.look = see.sample(frames[0], (420, 320), None)
        self.done = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self) -> None:
        before, period, i = None, 1 / FPS, 0
        while not self.stop.is_set():
            start = time.monotonic()
            px = self.frames[i % len(self.frames)]
            if before is not None:
                self.see.changed_share(before, px, None)
            try:
                self.see.find(self.look, px, None)
            except self.see.TooMany:
                pass
            before, i = px, i + 1
            self.done += 1
            self.stop.wait(max(0.0, period - (time.monotonic() - start)))


def child(seconds: float) -> int:
    import statistics

    from do_it.linux.app import ui  # first: it loads gtk4-layer-shell before GTK

    from gi.repository import GLib, Gtk

    from do_it import news
    from do_it.linux.app.desk import island_screen
    from do_it.linux.app.island import Intents, Island

    Gtk.Settings.get_default().set_property("gtk-enable-animations", True)
    quiet = Intents(stop=lambda: None, answer=lambda yes: None, details=lambda: None)
    ls = ui.layer_shell()
    island = Island(ls, quiet, screen=lambda: island_screen(None),
                    surface_factory=None if ls else (lambda screen: Gtk.Window()))
    view = island._view
    ticks: list[list[float]] = []  # one list of tick times per morph
    real_tick = view._tick

    def tick(widget, clock):
        ticks[-1].append(time.monotonic())
        return real_tick(widget, clock)

    view._tick = tick
    real_run = view._run

    def run():
        ticks.append([])
        real_run()

    view._run = run
    # Each step changes the capsule's shape, so each one is a morph: pill -> card -> pill -> dot -> pill ...
    card = news.Card("Send this?", 1, True, False, 0.0, 1e9)
    steps = [[news.Requested("x"), news.Planned(("Clicked Search",))], [news.Asking(card)], [news.Asking(None)],
             [news.Finished("ok"), news.Idle(), news.Voice(True, hands_free=True)]]
    loop = GLib.MainLoop()
    results = {}

    def condition(name, load):
        ticks.clear()
        started, i = time.monotonic(), 0

        def step():
            nonlocal i
            if time.monotonic() - started > seconds:
                done(name, load)
                return GLib.SOURCE_REMOVE
            now = time.monotonic()
            island.fold([(now, n) for n in steps[i % len(steps)]])
            i += 1
            return GLib.SOURCE_CONTINUE

        if load:
            load.thread.start()
        GLib.timeout_add(900, step)

    def done(name, load):
        if load:
            load.stop.set()
            load.thread.join(2)
        gaps = [(b - a) * 1000 for t in ticks for a, b in zip(t, t[1:])]
        gaps.sort()
        results[name] = {"intervals": len(gaps), "morphs": sum(1 for t in ticks if len(t) > 1),
                         "median_ms": statistics.median(gaps) if gaps else float("nan"),
                         "p99_ms": gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))] if gaps else float("nan"),
                         "max_ms": gaps[-1] if gaps else float("nan"),
                         "load_fps": load.done / seconds if load else 0.0}
        if name == "idle":
            GLib.timeout_add(500, lambda: condition("reflex 30", Load()) and False)
        else:
            loop.quit()

    GLib.timeout_add(300, lambda: condition("idle", None) and False)
    loop.run()
    results["surface"] = "layer-shell overlay" if ls else "plain window (no layer-shell)"
    print(json.dumps(results))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        raise SystemExit(child(float(sys.argv[2])))
    raise SystemExit(parent())
