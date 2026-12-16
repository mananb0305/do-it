from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from do_it.capture.capturer import Capturer  # noqa: E402
from do_it.capture.feed import Feed, settle  # noqa: E402
from do_it.clock import SessionClock  # noqa: E402
from do_it.linux.capture import MAX_FPS, GstStream, _gst  # noqa: E402
from do_it.types import DisplayGeometry  # noqa: E402

SRC_W, SRC_H = 1920, 1080
W, H = 1280, 720
DESCRIPTION = """Measure the in-process screen feed on a GStreamer test source, never the real screen.

Sides, interleaved run by run so background load hits each alike:
  source     the test source into fakesink: the cost of making frames, not of reading them
  feed       GstStream into a Feed, <= 30 fps, 1280 px, as PipeWireBackend runs it
  feed+ring  the same plus the Capturer's 4 fps change-gated JPEG ring and settle diffing every frame
  pipe       the old way at 30 fps: gst-launch-1.0 piping raw frames to a reader thread

fps counts frames that reached Python. Latency is buffer PTS (pipeline clock,
CLOCK_MONOTONIC) to the appsink callback. CPU is % of one core over the window,
child process included for `pipe`.
"""


def source(fps: int) -> str:
    # A moving pattern in BGRx like Hyprland's stream; `ball` costs a whole core to draw at 144 fps.
    return (f"videotestsrc is-live=true pattern=smpte horizontal-speed=8 "
            f"! video/x-raw,format=BGRx,width={SRC_W},height={SRC_H},framerate={fps}/1")


def cpu_s(pid: int | None = None) -> float:
    if pid is None:
        t = os.times()
        return t.user + t.system
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


class Backend:
    name = "bench"

    def __init__(self, feed: Feed):
        self.feed = feed

    def grab(self, display, max_edge):
        return self.feed.latest().image()


def run_source(fps: int, seconds: float) -> dict:
    Gst = _gst()
    p = Gst.parse_launch(f"{source(fps)} ! fakesink sync=false")
    c0, t0 = cpu_s(), time.monotonic()
    p.set_state(Gst.State.PLAYING)
    time.sleep(seconds)
    cpu = cpu_s() - c0
    p.set_state(Gst.State.NULL)
    return {"cpu": 100 * cpu / (time.monotonic() - t0)}


def run_feed(fps: int, seconds: float, ring: bool) -> dict:
    feed = Feed()
    stream = GstStream(source(fps), W, H, feed)
    cap = settler = None
    lat, errors, settles, done = [], 0, [], threading.Event()

    def settling():
        while not done.is_set():
            settles.append(settle(feed, time.monotonic()).settled_ms)

    try:
        first = feed.wait_newer(0, 5.0)
        assert first is not None, "no frame"
        seq = first.seq
        if ring:
            cap = Capturer(Backend(feed), DisplayGeometry(1, 0, 0, W, H, 1), SessionClock(), max_edge=W).start()
            settler = threading.Thread(target=settling, daemon=True)
            settler.start()
        c0, t0 = cpu_s(), time.monotonic()
        while time.monotonic() < t0 + seconds:
            f = feed.wait_newer(seq, 1.0)
            if f is None:
                errors += 1
                continue
            if f.width != W or len(f.pixels) != W * H * 4:
                errors += 1
            lat.append((f.delivered_mono - f.capture_mono) * 1000)
            seq = f.seq
        elapsed = time.monotonic() - t0
        cpu = cpu_s() - c0
        frames = feed.latest().seq - first.seq
        kept = cap.stats["kept"] if cap else 0
        if stream.error():
            errors += 1
    finally:
        done.set()
        if cap:
            cap.stop()
        if settler:
            settler.join()
        stream.stop()
    lat.sort()
    return {
        "fps": frames / elapsed,
        "lat50": statistics.median(lat) if lat else None,
        "lat95": lat[int(0.95 * len(lat))] if lat else None,
        "latmax": lat[-1] if lat else None,
        "cpu": 100 * cpu / elapsed,
        "kept": kept,
        "settle": statistics.median(settles) if settles else None,
        "errors": errors,
        "seen": len(lat),
    }


def run_pipe(fps: int, seconds: float) -> dict:
    pipeline = (f"{source(fps)} ! videorate drop-only=true max-rate={MAX_FPS} ! videoconvert ! videoscale "
                f"! video/x-raw,format=BGRx,width={W},height={H},pixel-aspect-ratio=1/1 ! fdsink fd=1 sync=false")
    proc = subprocess.Popen(["gst-launch-1.0", "-q", *pipeline.split()], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    count = [0]
    size = W * H * 4

    def read():
        out = proc.stdout
        while True:
            buf = out.read(size)
            if len(buf) < size:
                return
            count[0] += 1

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        while count[0] == 0:
            time.sleep(0.01)
        n0, c0, k0, t0 = count[0], cpu_s(), cpu_s(proc.pid), time.monotonic()
        time.sleep(seconds)
        elapsed = time.monotonic() - t0
        n, cpu, child = count[0] - n0, cpu_s() - c0, cpu_s(proc.pid) - k0
    finally:
        proc.terminate()
        proc.wait()
    return {"fps": n / elapsed, "cpu": 100 * (cpu + child) / elapsed, "child": 100 * child / elapsed}


def main() -> None:
    ap = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--fps", type=int, default=144, help="test source rate (the panel refreshes at 144 Hz)")
    a = ap.parse_args()
    sides = {
        "source": lambda: run_source(a.fps, a.seconds),
        "feed": lambda: run_feed(a.fps, a.seconds, ring=False),
        "feed+ring": lambda: run_feed(a.fps, a.seconds, ring=True),
        "pipe": lambda: run_pipe(a.fps, a.seconds),
    }
    results: dict[str, list[dict]] = {k: [] for k in sides}
    for i in range(a.runs):
        for name, run in sides.items():
            r = run()
            results[name].append(r)
            print(f"run {i + 1} {name:9s} " + " ".join(f"{k}={v:.1f}" if isinstance(v, float) else f"{k}={v}"
                                                      for k, v in r.items()), flush=True)
    print(f"\nmedian (range) of {a.runs} runs, {a.seconds:g} s each, source {SRC_W}x{SRC_H} at {a.fps} fps -> {W}x{H}")
    for name, rs in results.items():
        cols = []
        for k in rs[0]:
            vals = [r[k] for r in rs if r[k] is not None]
            if vals:
                cols.append(f"{k} {statistics.median(vals):.1f} ({min(vals):.1f}-{max(vals):.1f})")
        print(f"  {name:9s} " + ", ".join(cols))


if __name__ == "__main__":
    main()
