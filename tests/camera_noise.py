"""A made-up camera for the judged order: a room with two people, and the noise a real sensor adds. It is not the
booth's drawn picture, so nothing tuned on it is tuned on the thing it will be tested with."""
from __future__ import annotations

import numpy as np

W, H = 640, 400
MOTION = {  # sway (share of the width), its rate in Hz, and whether the mouths work
    "still": (0.002, 0.2, False),
    "talking": (0.01, 0.5, True),
    "walking": (0.03, 0.3, True),
}
SKIN = [(236, 196, 160), (198, 146, 108), (141, 96, 70)]
YY, XX = np.mgrid[0:H, 0:W].astype(np.float32)


def blur(a: np.ndarray, r: int) -> np.ndarray:
    """Box blur by `r` pixels both ways, on the first two axes."""
    for axis in (0, 1):
        c = np.cumsum(np.pad(a, [(r + 1, r) if i == axis else (0, 0) for i in range(a.ndim)], mode="edge"), axis=axis,
                      dtype=np.float64)
        n = a.shape[axis]
        a = ((np.take(c, range(2 * r + 1, 2 * r + 1 + n), axis) - np.take(c, range(n), axis)) / (2 * r + 1))
    return a.astype(np.float32)


class Room:
    """What the camera looks at, at time t: no noise yet."""

    def __init__(self, seed: int, motion: str = "talking", smile_from=None, smile_to=None):
        rng = np.random.default_rng(seed)
        self.motion, self.smile = MOTION[motion], (smile_from, smile_to)
        corners = rng.uniform(50, 210, (2, 2, 3))
        top, bottom = (corners[0, 0] + (corners[0, 1] - corners[0, 0]) * (XX[:1] / W)[..., None],
                       corners[1, 0] + (corners[1, 1] - corners[1, 0]) * (XX[:1] / W)[..., None])
        self.back = top + (bottom - top) * (YY / H)[..., None]
        for _ in range(int(rng.integers(3, 7))):
            x, y, w, h = rng.uniform(0, 0.8) * W, rng.uniform(0, 0.8) * H, rng.uniform(0.1, 0.3) * W, rng.uniform(0.1, 0.4) * H
            box = (XX >= x) & (XX < x + w) & (YY >= y) & (YY < y + h)
            self.back[box] += rng.uniform(-60, 60)
        self.back += blur(rng.normal(0, 25, (H, W, 1)).astype(np.float32), 2)
        self.faces = [(rng.uniform(lo, lo + 0.2) * W, rng.uniform(0.42, 0.55) * H, SKIN[int(rng.integers(3))],
                       rng.uniform(0, 6.28)) for lo in (0.2, 0.6)]

    def smiling(self, t: float) -> bool:
        a, b = self.smile
        return a is not None and a <= t < (b if b is not None else 1e9)

    def draw(self, t: float) -> np.ndarray:
        sway, hz, talks = self.motion
        out = self.back.copy()
        ry = 0.22 * H
        rx = 0.8 * ry
        for cx, cy, skin, phase in self.faces:
            x = cx + np.sin(2 * np.pi * hz * t + phase) * sway * W
            y = cy + np.sin(2 * np.pi * hz * 1.3 * t + phase) * sway * H
            dx, dy = (XX - x) / rx, (YY - y) / ry
            face = dx * dx + dy * dy < 1
            out[face] = skin
            out[face & (dy < -0.55)] = (45, 35, 30)
            for ex in (-0.38, 0.38):
                out[(dx - ex) ** 2 + ((dy + 0.2) * 1.6) ** 2 < 0.012] = (30, 25, 25)
            mouth = np.abs(dx) < (0.6 if self.smiling(t) else 0.4)
            if self.smiling(t):
                curve = 0.65 - 0.3 * dx * dx
                out[face & mouth & (np.abs(dy - curve) < 0.05)] = (110, 40, 45)
                out[face & mouth & (np.abs(dy - curve + 0.06) < 0.025)] = (240, 240, 235)
            else:
                open_ = talks and np.sin(2 * np.pi * 4 * t + phase) > 0
                out[face & mouth & (np.abs(dy - 0.5) < (0.09 if open_ else 0.025))] = (120, 50, 55)
        return out


class Camera:
    """A room seen through a noisy sensor: noise on every pixel and channel, noise that spreads over a few
    neighbours, a light that flickers from frame to frame and a gain that drifts over the run."""

    def __init__(self, seed: int, noise: float = 4.0, spread: float = 0.0, flicker: float = 0.0, drift: float = 0.0,
                 run_s: float = 10.0):
        self.rng = np.random.default_rng(seed + 1000)
        self.noise, self.spread, self.flicker, self.drift, self.run_s = noise, spread, flicker, drift, run_s

    def see(self, room: Room, t: float) -> np.ndarray:
        """RGBX bytes of W x H."""
        gain = (1 + self.drift * t / self.run_s) * (1 + self.rng.normal(0, self.flicker))
        a = room.draw(t) * gain
        if self.noise:
            a = a + self.rng.normal(0, self.noise, a.shape).astype(np.float32)
        if self.spread:
            a = a + blur(self.rng.normal(0, 1, a.shape).astype(np.float32), 2) * self.spread * 5
        out = np.zeros((H, W, 4), np.uint8)
        out[..., :3] = np.clip(a, 0, 255)
        return out.tobytes()
