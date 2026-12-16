"""Does the name tag slow the act path? A simulation: no real input, no screen capture, no desktop window.

    PYTHONPATH=src python scripts/tag_latency.py [--events 4000]

Real: InputPort.emit (the lease check, the write gate, the tracking of where the pointer is), the tag layer on a
private Broadway display, following that port at its frame rate. Simulated: the backend that posts (a no-op), and the
compositor (the layer-shell only writes down what it is told).

An act thread posts pointer moves every 2 ms and writes down how long each emit took. Three passes: no tag; a tag
that follows the pointer (the busiest it gets: it moves every frame); and a tag with a standing order's count.
The tag reads `port.at` and never calls into emit, so what it can cost is the time the GTK thread holds the GIL
while it draws.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def child(events: int) -> int:
    sys.path.insert(0, str(ROOT / "tests"))
    from do_it.linux.app import ink as _  # noqa: F401  first: layer-shell before GTK

    import permit
    from gi.repository import GLib

    from do_it.act.events import OSEvent
    from do_it.act.port import InputPort
    from do_it.control import Asked, Authority, Grant
    from do_it.linux.app.tag import TagLayer

    class Hand:
        name, mod_hold_ms = "sim", 0

        def ensure_open(self): ...
        def release_all(self): ...
        def post(self, e): self.gate()

    class LayerShell:
        class Layer:
            OVERLAY = "overlay"

        class Edge:
            TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"

        class KeyboardMode:
            NONE = "none"

        def __getattr__(self, name):
            return lambda window, *a: None

    port = InputPort(Hand())
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    lease = authority.post(Grant()).lease
    allowed = permit.allowed(lease, seconds=600)

    class Source:
        counted = None

        def at(self): return port.at
        def stopped(self): return False
        def count(self): return self.counted
        def watched(self): return None

    source = Source()
    layer = TagLayer(LayerShell(), lambda: source)
    frames = [0]
    real_frame = layer._frame
    layer._frame = lambda: (frames.__setitem__(0, frames[0] + 1), real_frame())[1]
    ctx = GLib.MainContext.default()
    results = {}

    def one_pass(name: str, shown: bool, order: bool = False) -> None:
        samples: list[int] = []
        done = threading.Event()
        source.counted = 0 if order else None
        frames[0] = 0

        def act() -> None:
            x = 0.0
            for i in range(events):
                x = (x + 37.0) % 1000
                e = OSEvent("mouse_move", x, 100.0 + (i % 400))
                t0 = time.perf_counter_ns()
                port.emit(allowed, e)
                samples.append(time.perf_counter_ns() - t0)
                time.sleep(0.002)
            done.set()

        port.emit(allowed, OSEvent("mouse_move", 10.0, 10.0))
        if shown:
            layer.show("Clicking by itself" if order else "Typing", "order" if order else "acting")
        else:
            layer.hide()
        threading.Thread(target=act, daemon=True).start()
        while not done.is_set():
            while ctx.iteration(False):
                pass
            if order and source.counted is not None:
                source.counted += 1
            time.sleep(0.001)
        layer.hide()
        us = sorted(s / 1000 for s in samples)
        results[name] = {"events": len(us), "p50_us": round(statistics.median(us), 1),
                         "p95_us": round(us[int(len(us) * 0.95)], 1), "p99_us": round(us[int(len(us) * 0.99)], 1),
                         "max_us": round(us[-1], 1), "tag_frames": frames[0]}

    one_pass("warmup", False)
    one_pass("no tag", False)
    one_pass("tag following", True)
    one_pass("tag with a count", True, order=True)
    one_pass("no tag, again", False)
    del results["warmup"]
    print(json.dumps(results), flush=True)
    return 0


def parent() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=4000)
    args = ap.parse_args()
    if shutil.which("gtk4-broadwayd") is None:
        raise SystemExit("gtk4-broadwayd is not installed")
    work = Path(tempfile.mkdtemp(prefix="tag-latency-"))
    try:
        runtime = work / "run"
        runtime.mkdir(mode=0o700)
        n = next(n for n in range(37, 90) if socket.socket().connect_ex(("127.0.0.1", 8080 + n)) != 0)
        env = {**{k: os.environ[k] for k in ("PATH", "LANG") if k in os.environ}, "PYTHONPATH": str(ROOT / "src"),
               "HOME": str(work), "XDG_RUNTIME_DIR": str(runtime), "XDG_CONFIG_HOME": str(work / "config"),
               "GDK_BACKEND": "broadway", "GSK_RENDERER": "cairo", "BROADWAY_DISPLAY": f":{n}"}
        server = subprocess.Popen(["gtk4-broadwayd", "--address", "127.0.0.1", f":{n}"], env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 5
            while not list(runtime.glob("broadway*.socket")) and time.monotonic() < deadline:
                time.sleep(0.05)
            out = subprocess.run([sys.executable, __file__, "--child", str(args.events)], env=env,
                                 capture_output=True, text=True, timeout=300)
        finally:
            server.terminate()
            server.wait(5)
        if out.returncode:
            sys.stderr.write(out.stderr[-3000:])
            return out.returncode
        results = json.loads(out.stdout.strip().splitlines()[-1])
        print(f"{'pass':<18}{'events':>8}{'p50 us':>9}{'p95 us':>9}{'p99 us':>9}{'max us':>10}{'tag frames':>12}")
        for name, r in results.items():
            print(f"{name:<18}{r['events']:>8}{r['p50_us']:>9}{r['p95_us']:>9}{r['p99_us']:>9}{r['max_us']:>10}"
                  f"{r['tag_frames']:>12}")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--child":
        raise SystemExit(child(int(sys.argv[2])))
    raise SystemExit(parent())
