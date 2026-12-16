"""The path Do It's drawn cursor takes to the next pointer act, and how long it takes. No GTK and no display.

The port publishes a Glide before a pointer act and waits for it to end: the click the user sees lands when the
cursor arrives. The cursor's layer (linux/app/tag.py) draws `glide.at(now)` on every frame of the monitor's clock.

- The time grows with the distance as in Fitts' law: about 120 ms for a short hop, 350 ms across a screen.
- Minimum-jerk easing: it starts and stops softly and never passes its target, so there is nothing to settle back.
- A slight arc, as a wrist makes: a sideways bow of ARC of the distance (ARC_MAX px at most), none at either end.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[float, float]

BASE_S, BIT_S, TARGET_PX = 0.07, 0.04, 24.0  # T = BASE_S + BIT_S * log2(1 + distance / TARGET_PX)
LONGEST_S = 0.35
FAST_S = 0.03  # a standing order's hop: a frame or two
ARC, ARC_MAX = 0.08, 36.0
STILL_PX = 1.0  # closer than this it does not move at all
IDLE_S = 1.5  # the cursor shows until this long after its last glide or pointer act, then fades


def travel_s(distance: float, fast: bool = False, longest: float = LONGEST_S) -> float:
    if distance < STILL_PX:
        return 0.0
    t = min(longest, BASE_S + BIT_S * math.log2(1 + distance / TARGET_PX))
    return min(t, FAST_S) if fast else t


def ease(u: float) -> float:
    """Minimum jerk: 0 to 1, never decreasing, with no speed and no acceleration at either end."""
    u = min(1.0, max(0.0, u))
    return u * u * u * (10 - 15 * u + 6 * u * u)


@dataclass(frozen=True)
class Glide:
    a: Point
    b: Point
    t0: float  # time.monotonic()
    dur_s: float

    @classmethod
    def to(cls, a: Point, b: Point, now: float, fast: bool = False, longest: float = LONGEST_S) -> "Glide":
        return cls(a, b, now, travel_s(math.dist(a, b), fast, longest))

    @property
    def end(self) -> float:
        return self.t0 + self.dur_s

    def moving(self, now: float) -> bool:
        return now < self.end

    def at(self, now: float) -> Point:
        if self.dur_s <= 0 or now >= self.end:
            return self.b
        s = ease((now - self.t0) / self.dur_s)
        (ax, ay), (bx, by) = self.a, self.b
        dx, dy = bx - ax, by - ay
        d = math.hypot(dx, dy)
        # Sideways to the left of the way it goes when it goes right, so a sideways hop bows upwards either way.
        bow = min(ARC * d, ARC_MAX) * math.sin(math.pi * s) * (1 if dx >= 0 else -1) / d
        return ax + dx * s + dy * bow, ay + dy * s - dx * bow


def showing(glide: Glide | None, pointed: float | None, now: float) -> bool:
    """The cursor is up: a glide or a pointer act less than IDLE_S ago."""
    last = max(glide.end if glide else -math.inf, pointed if pointed is not None else -math.inf)
    return now < last + IDLE_S
