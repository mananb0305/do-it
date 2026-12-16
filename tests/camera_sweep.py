"""Chooses the numbers of a judged order's "did the box change" and "is this picture stale" tests: how far apart
two coarse pictures of the made-up camera (tests/camera_noise.py) are when they show the same room with different
noise, the same room with a smile, the same people moving, and another room.

    PYTHONPATH=src python tests/camera_sweep.py
"""
import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np  # noqa: E402
from camera_grid import PROFILES  # noqa: E402
from camera_noise import H, W, Camera, Room  # noqa: E402

from do_it.reflex import see  # noqa: E402


def frame(room, camera, t):
    return np.frombuffer(camera.see(room, t), "<u4").reshape(H, W)


def pairs(seeds=range(4)):
    """(kind, a, b): the pictures of two moments."""
    for seed, profile in itertools.product(seeds, PROFILES):
        cam = lambda s: Camera(seed * 10 + s, run_s=10.0, **PROFILES[profile])  # noqa: E731
        for motion in ("still", "talking", "walking"):
            room = Room(seed, motion, 5.0, 9.0)
            t = 2.0 + seed * 0.37
            yield "noise", profile, motion, frame(room, cam(1), t), frame(room, cam(2), t + 0.0001)
            for gap in (0.5, 1.0, 1.5, 2.0, 2.5):
                yield "moved", profile, motion, frame(room, cam(1), t), frame(room, cam(2), t + gap)
            yield "smile", profile, motion, frame(room, cam(1), 4.9), frame(room, cam(2), 5.0 + 0.0001 * 0)
            yield "replaced", profile, motion, frame(room, cam(1), t), frame(Room(seed + 77, motion), cam(2), t)


def sweep(blocks_options, levels):
    data = list(pairs())
    rows = []
    for blocks, level in itertools.product(blocks_options, levels):
        got = {}
        for kind, profile, motion, a, b in data:
            got.setdefault(kind, []).append(see.drift(see.coarse(a, None, blocks), see.coarse(b, None, blocks), level))
        rows.append((blocks, level, {k: np.array(v) for k, v in got.items()}))
    return rows


if __name__ == "__main__":
    print(f"{'blocks':>6} {'level':>5} | {'noise max':>9} | {'smile min':>9} {'smile p5':>8} | {'moved max':>9} "
          f"{'moved p99':>9} | {'replaced min':>12} {'replaced p5':>11}")
    for blocks, level, g in sweep((16, 32, 64, 128), (6, 8, 12, 16, 24)):
        print(f"{blocks:>6} {level:>5} | {g['noise'].max():>9.4f} | {g['smile'].min():>9.4f} "
              f"{np.percentile(g['smile'], 5):>8.4f} | {g['moved'].max():>9.4f} {np.percentile(g['moved'], 99):>9.4f} | "
              f"{g['replaced'].min():>12.4f} {np.percentile(g['replaced'], 5):>11.4f}")
