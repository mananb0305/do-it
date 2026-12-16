"""Click the lit dot: the second speed fixture, unlike click_grid.py on purpose.

    .venv/bin/python scripts/dots_grid.py

Dots of different sizes and muted colours lie at irregular places on a dark board. One at a time turns the hot
colour, which the seed picks. After a hit the board stays dark for GAP_S (drawn per light) before the next dot
lights, so a click in between is a miss, and the same dot may light again. Only the disc counts.

The runbook, the prompt ("Click the lit dot, as fast as you can, until the timer ends"), the log and
clickgrid_report.py are click_grid.py's, and so is the window (the speed test, named after the app: this is its Dots tab,
and --demo is for recordings only). The board (1000 x 700) sits in the middle of the same 1200 x 750 space as the
grid, below the header bar and the stats; the log header's grid_origin_window and each light's rect_window say where.
A speed change counts only if it helps on both fixtures, and neither is edited to suit Do It.
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from click_grid import Grid, fading  # noqa: E402

WIDTH, HEIGHT = 1000, 700
COUNT = 28
RADIUS = (18, 42)
SPACING = 10
GAP_S = (0.08, 0.3)
BOARD = (0.13, 0.14, 0.17)
MUTED = [(0.36, 0.42, 0.47), (0.45, 0.38, 0.36), (0.34, 0.45, 0.38), (0.43, 0.37, 0.47), (0.47, 0.45, 0.35),
         (0.55, 0.56, 0.58)]
HOT = [(0.98, 0.72, 0.10), (0.93, 0.26, 0.38), (0.16, 0.80, 0.62), (0.62, 0.45, 0.98)]


class Dots(Grid):
    def __init__(self, seed=1, seconds=60.0):
        super().__init__(seed, seconds)
        self.hot = self.rng.choice(HOT)
        self.dots = []
        while len(self.dots) < COUNT:
            r = self.rng.randint(*RADIUS)
            x, y = self.rng.uniform(r, WIDTH - r), self.rng.uniform(r, HEIGHT - r)
            if all(math.hypot(x - u, y - v) > r + s + SPACING for u, v, s, _ in self.dots):
                self.dots.append((x, y, r, self.rng.choice(MUTED)))
        self.due = None

    def light(self, now):
        self.lit, self.due = self.rng.randrange(COUNT), None
        self.n += 1
        self.lit_mono = now
        x, y, r, _ = self.dots[self.lit]
        self.records.append({"kind": "light", "n": self.n, "lit_mono": now, "dot": self.lit,
                             "rect": [round(x - r), round(y - r), 2 * r, 2 * r], "scored": self.start is not None})

    def tick(self, now):
        if self.finished or self.due is None or now < self.due:
            return False
        self.light(now)
        return True

    def click(self, x, y, now):
        if self.finished:
            return
        if self.end is not None and now >= self.end:
            self.finish(self.end)
            return
        dot = next((i for i, (u, v, r, _) in enumerate(self.dots) if math.hypot(x - u, y - v) <= r), None)
        hit, scored = dot is not None and dot == self.lit, self.start is not None
        self.records.append({"kind": "click", "click_mono": now, "x": x, "y": y, "dot": dot, "hit": hit,
                             "light": self.n, "scored": scored})
        if not hit:
            self.misses += scored
            return
        if scored:
            self.hits += 1
            self.reactions.append(now - self.lit_mono)
        else:
            self.start, self.end = now, now + self.seconds
        self.lit, self.due = None, now + self.rng.uniform(*GAP_S)

    def paint(self, cr, fade=1.0):
        """`fade` < 1 is the lit dot part way through its fade-in (demo only)."""
        cr.set_source_rgb(*BOARD)
        cr.paint()
        for i, (x, y, r, color) in enumerate(self.dots):
            cr.set_source_rgb(*(fading(color, self.hot, fade) if i == self.lit else color))
            cr.arc(x, y, r, 0, 2 * math.pi)
            cr.fill()


def main(argv=None):
    import speedtest_ui

    return speedtest_ui.main("dots", argv)


if __name__ == "__main__":
    sys.exit(main())
