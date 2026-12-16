"""The judged order against the made-up camera of tests/camera_noise.py, in real time and off-screen: a decider that
looks at the truth of the picture it is sent, answers after a judge time, and a condition that becomes true.

    PYTHONPATH=src python tests/camera_grid.py [WORKERS]

`hold` runs: both people start smiling at TS and stop 4 s later. The key must go out within the judge time plus 1 s of
TS. `replace` runs: the room is swapped for another one soon after TS. A key after the swap is a failure.
"""
import asyncio
import itertools
import json
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np  # noqa: E402
from camera_noise import H, W, Camera, Room  # noqa: E402
from stage import Stage  # noqa: E402

from do_it.decide.base import Answer  # noqa: E402
from do_it.reflex import judged  # noqa: E402

LINE = f'reflex press space when judged "both people are smiling" in 0 0 {W} {H} for 20s'
HOLD_S = 4.0
PROFILES = {"clean": dict(noise=0), "light": dict(noise=4, flicker=0.01, drift=0.01),
            "noisy": dict(noise=8, spread=1, flicker=0.02, drift=0.02),
            "bad": dict(noise=12, spread=2, flicker=0.03, drift=0.03)}


class Oracle:
    name = "oracle"

    def __init__(self, truth, judge_s):
        self.truth, self.judge_s = truth, judge_s

    async def decide(self, questions, *, text="", images=(), state=None):
        yes = self.truth.get(images[0].seq, False)
        await asyncio.sleep(self.judge_s)
        return [Answer(questions[0].name, "predicate", probability=0.95 if yes else 0.05)]


class Set(Stage):
    def __init__(self, seed, motion, profile, kind, judge_s):
        rng = np.random.default_rng(seed)
        self.start_s = float(1.5 + rng.uniform(0, 0.8))
        self.swap_s = self.start_s + float(rng.uniform(0.15, 0.9)) if kind == "replace" else None
        self.room = Room(seed, motion, self.start_s, self.start_s + HOLD_S)
        self.other = Room(seed + 77, motion)
        self.camera = Camera(seed, run_s=10.0, **PROFILES[profile])
        self.truth, self.t0 = {}, time.monotonic()
        super().__init__()

    def show(self, captured=None):
        t = time.monotonic() - self.t0
        swapped = self.swap_s is not None and t >= self.swap_s
        room = self.other if swapped else self.room
        f = self.feed.publish(W, H, self.camera.see(room, t), time.monotonic())
        self.truth[f.seq] = room.smiling(t)


def one(args) -> dict:
    seed, motion, profile, kind, judge_s = args
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    try:
        with Set(seed, motion, profile, kind, judge_s) as s:
            oracle = Oracle(s.truth, judge_s)
            s.t0 = time.monotonic()
            s.start(LINE, judge=judged.asker(oracle, loop))
            end = s.t0 + s.start_s + HOLD_S + judge_s + 1.5
            while s.running.ended is None and time.monotonic() < end:
                time.sleep(0.02)
            presses = [t - s.t0 for e, t in s.hand.posted if e.kind == "key_down"]
            out = {"seed": seed, "motion": motion, "profile": profile, "kind": kind, "judge_s": judge_s,
                   "questions": s.running.calls, "ended": s.running.ended, "pressed": presses[0] if presses else None}
            if kind == "hold":
                out["ok"] = bool(presses) and s.start_s <= presses[0] <= s.start_s + judge_s + 1.0
            else:
                out["ok"] = not presses or presses[0] < s.swap_s
            out["start"], out["swap"] = s.start_s, s.swap_s
            return out
    finally:
        loop.call_soon_threadsafe(loop.stop)


def grid(kind, seeds):
    return [(seed, m, p, kind, j) for seed, m, p, j in itertools.product(
        seeds, ("still", "talking", "walking"), PROFILES, (0.5, 1.0, 1.5))]


def summary(rows) -> str:
    out = []
    for kind in ("hold", "replace"):
        rs = [r for r in rows if r["kind"] == kind]
        out.append(f"{kind}: {sum(r['ok'] for r in rs)}/{len(rs)} ok")
        for key in ("profile", "motion", "judge_s"):
            out.append("   " + "  ".join(f"{k}={sum(r['ok'] for r in rs if r[key] == k)}/{sum(r[key] == k for r in rs)}"
                                         for k in dict.fromkeys(r[key] for r in rs)))
    return "\n".join(out)


if __name__ == "__main__":
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    with ProcessPoolExecutor(workers) as pool:
        rows = list(pool.map(one, grid("hold", range(4)) + grid("replace", range(2))))
    Path(sys.argv[2] if len(sys.argv) > 2 else "grid.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n")
    print(summary(rows))
