"""Click the lit square: a fixed test window that times a computer-use agent.

Runbook (the lead runs it at the desktop; nobody touches the mouse or keyboard
during a run, because Do It waits for 1 s of user idle before every act).
Run each path 5 times with the same seed, alternating Claude and Live runs.

  1. Start the fixture from the repo root and keep it fully visible (it should
     float; the log header's area_px must read [1200, 750]):

       .venv/bin/python scripts/click_grid.py

     It prints its log path. The run starts at the first hit on the lit square,
     so setup time never counts. 60 s later it shows the result card and stops
     scoring. The window is the speed test, named after the app: a header bar with a Grid | Dots
     switch (dots_grid.py is the Dots tab; a switch or "Run again" starts that
     fixture fresh with a new log, and the switch is locked while a run is going), live
     stats, and the board. The dots tab behaves as scripts/dots_grid.py says.
     Add --demo for a recording (see below); a measured run leaves it off.

  2a. Claude mode, `do-it mcp --live`, in a new terminal in the repo root:

       mkdir -p -m 700 ~/.do-it/bench
       export DO_IT_TIMING="$HOME/.do-it/bench/timing-$(date -u +%Y%m%dT%H%M%SZ).jsonl"
       claude --strict-mcp-config \\
         --mcp-config '{"mcpServers":{"do-it":{"command":"'"$PWD"'/.venv/bin/do-it","args":["mcp","--live"],"env":{"DO_IT_TIMING":"'"$DO_IT_TIMING"'"}}}}' \\
         --allowedTools mcp__do-it__do_it_observe,mcp__do-it__do_it_act

     Pre-allowing the two tools matters: a permission prompt per click would be
     timed as model time. Note the model (/model). Then type the prompt below.

  2b. Live mode, `do-it app` (quit a running app first: a second `do-it app`
     hands over to the running one, which never sees DO_IT_TIMING):

       .venv/bin/do-it app --quit
       mkdir -p -m 700 ~/.do-it/bench
       export DO_IT_TIMING="$HOME/.do-it/bench/timing-$(date -u +%Y%m%dT%H%M%SZ).jsonl"
       .venv/bin/do-it app

     Open the panel, pick Live, and type the prompt below.

  3. The prompt, typed exactly:

       Click the lit square, as fast as you can, until the timer ends

  4. When the fixture shows "Done", stop the agent, close the fixture, then:

       .venv/bin/python scripts/clickgrid_report.py "$(ls -t ~/.do-it/bench/clickgrid-*.jsonl | head -1)" "$DO_IT_TIMING"

Geometry (fixed; never change it between runs): 8 x 5 square cells of 150
logical px, a 1200 x 750 grid at the top left of the drawing area. A cell is
about 100 px wide in Do It's 1280-px frames of a 1920-px screen, so aiming is
not what the test measures. The lit cell is the hit area, its margin (the rounded
square is drawn 4 px in from the cell) included; any other click is a miss. The
drawing area sits below the header bar and the stats; the log says where
(grid_origin_window, rect_window). The stats change only on a click, so the
screen holds still between clicks (a ticking clock, or a fade, would keep
Do It's "wait until the screen settles" busy and add time no agent controls).

--demo is for a recording and is never a measured run: it adds a countdown that
ticks once a second and a 70 ms fade-in on the lit square. The log header says
"demo": true. Neither moves when a square counts as lit (lit_mono) or its hit area.

Log (JSONL, times are time.monotonic() seconds, CLOCK_MONOTONIC):
  header   geometry, seed, seconds, demo, GDK surface size and scale, monitor,
           grid origin in the window and, on Hyprland, on screen
  light    n, lit_mono, cell, rect (grid px), rect_window, rect_screen, scored
  click    click_mono (button release), x, y (grid px), cell, hit, light, scored
  window   Hyprland's window position when the run starts
  summary  start/end, hits, misses, clicks_per_min, reaction_ms stats
"""
import math
import os
import random
import statistics
import sys

COLS, ROWS, CELL = 8, 5, 150
WIDTH, HEIGHT = COLS * CELL, ROWS * CELL
CELLS = [(c, r) for r in range(ROWS) for c in range(COLS)]
BOARD = (0.13, 0.14, 0.17)
IDLE = (0.19, 0.205, 0.25)
LIT = (0.21, 0.52, 0.96)
INSET, CORNER = 4, 16
FADE_FROM = 0.4  # while a lit square fades in, it starts this far from the idle colour towards LIT


def fading(idle, lit, fade):
    """The colour of a lit shape `fade` (0 to 1) of the way through its fade-in."""
    return lit if fade >= 1 else tuple(x + (y - x) * (FADE_FROM + (1 - FADE_FROM) * fade) for x, y in zip(idle, lit))


def rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    for cx, cy, a in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
        cr.arc(cx, cy, r, math.radians(a), math.radians(a + 90))
    cr.close_path()


def stats_ms(seconds):
    """Mean, median, nearest-rank p90 and range, in ms."""
    if not seconds:
        return {"n": 0, "mean": None, "median": None, "p90": None, "min": None, "max": None}
    s = sorted(seconds)
    ms = lambda v: round(v * 1000, 1)  # noqa: E731
    return {"n": len(s), "mean": ms(statistics.fmean(s)), "median": ms(statistics.median(s)),
            "p90": ms(s[math.ceil(0.9 * len(s)) - 1]), "min": ms(s[0]), "max": ms(s[-1])}


class Grid:
    """The test without a display. `records` is the log, header excluded."""

    def __init__(self, seed=1, seconds=60.0):
        self.rng = random.Random(seed)
        self.seconds = seconds
        self.records = []
        self.lit = None
        self.n = -1
        self.lit_mono = None
        self.start = self.end = None
        self.finished = False
        self.hits = self.misses = 0
        self.reactions = []

    def light(self, now):
        self.lit = self.rng.choice([c for c in CELLS if c != self.lit])
        self.n += 1
        self.lit_mono = now
        c, r = self.lit
        self.records.append({"kind": "light", "n": self.n, "lit_mono": now, "cell": [c, r],
                             "rect": [c * CELL, r * CELL, CELL, CELL], "scored": self.start is not None})

    def paint(self, cr, fade=1.0):
        """Rounded squares on a plain board. `fade` < 1 is the lit square part way through its fade-in (demo only)."""
        cr.set_source_rgb(*BOARD)
        cr.paint()
        for c, r in CELLS:
            lit = (c, r) == self.lit
            cr.set_source_rgb(*(fading(IDLE, LIT, fade) if lit else IDLE))
            rounded(cr, c * CELL + INSET, r * CELL + INSET, CELL - 2 * INSET, CELL - 2 * INSET, CORNER)
            cr.fill()

    def begin(self, now):
        """Light the starter square: its hit starts the timer and is not scored."""
        self.light(now)

    def click(self, x, y, now):
        if self.finished:
            return
        if self.end is not None and now >= self.end:
            self.finish(self.end)
            return
        cell = (int(x // CELL), int(y // CELL)) if 0 <= x < WIDTH and 0 <= y < HEIGHT else None
        hit = cell == self.lit
        scored = self.start is not None
        self.records.append({"kind": "click", "click_mono": now, "x": x, "y": y, "cell": list(cell) if cell else None,
                             "hit": hit, "light": self.n, "scored": scored})
        if not hit:
            self.misses += scored
            return
        if scored:
            self.hits += 1
            self.reactions.append(now - self.lit_mono)
        else:
            self.start, self.end = now, now + self.seconds
        self.light(now)

    def finish(self, now):
        if not self.finished:
            self.finished = True
            self.lit = None
            self.records.append(self.summary(now))

    def summary(self, now):
        elapsed = min(now, self.end) - self.start if self.start is not None else 0.0
        return {"kind": "summary", "start_mono": self.start, "end_mono": self.end, "seconds": round(elapsed, 3),
                "hits": self.hits, "misses": self.misses,
                "clicks_per_min": round(self.hits * 60 / elapsed, 1) if elapsed else 0.0,
                "reaction_ms": stats_ms(self.reactions)}


def hyprland_window():
    """This window's position and size from Hyprland (logical px); Wayland clients cannot learn it from GDK."""
    try:
        from do_it.linux.hyprland import ask

        mine = [c for c in ask("j/clients") if c.get("pid") == os.getpid()]
    except (ImportError, OSError, RuntimeError, ValueError):
        return None
    return {"at": mine[0]["at"], "size": mine[0]["size"]} if mine else None


def main(argv=None):
    import speedtest_ui

    return speedtest_ui.main("grid", argv)


if __name__ == "__main__":
    sys.exit(main())
