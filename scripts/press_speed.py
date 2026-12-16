"""SIMULATED: a 2048 stand-in, no window, no input.

How fast `reflex press up,right,down,left when settles` plays a 2048 stand-in, and whether `fastest` (press
again at the first change instead of when the place has settled) loses any press.

    PYTHONPATH=src python scripts/press_speed.py [seconds] [games]

The stand-in is drawn into tests/stage.py's feed: nothing is on the real screen and no input is sent. Its
animation is the original game's CSS: tiles slide for 100 ms, the new tile grows for 200 ms, and "+N" pops in the
score box for 600 ms on a merge. `open` takes a key at any moment, as the original does. `locked` drops a key that
arrives while tiles slide, the worst a game could do. A press is lost when the game never saw the key Do It
posted, or dropped it. A press that moved nothing is not lost: the board had no move that way."""
import random
import statistics
import sys
import threading
import time
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(root / "tests"), str(root / "src")]
from PIL import Image, ImageDraw  # noqa: E402
from stage import H, W, Stage  # noqa: E402

DIRS = {"left": (0, -1), "right": (0, 1), "up": (-1, 0), "down": (1, 0)}
SHADE = {0: 225, 2: 238, 4: 228, 8: 190, 16: 170, 32: 150, 64: 120, 128: 100, 256: 80, 512: 60, 1024: 40, 2048: 20}
CELL = 60  # the board is a fifth of the frame, as a game window is of a screen
BOARD = (200, 30, 4 * CELL, 4 * CELL)
SLIDE_S, GROW_S, POP_S = 0.1, 0.3, 0.6
ROTATION = "up,right,down,left"


def slide(line):
    tiles = [v for v in line if v]
    out, i, gained = [], 0, 0
    while i < len(tiles):
        if i + 1 < len(tiles) and tiles[i] == tiles[i + 1]:
            out.append(tiles[i] * 2)
            gained += tiles[i] * 2
            i += 2
        else:
            out.append(tiles[i])
            i += 1
    return out + [0] * (4 - len(out)), gained


def move(board, key):
    dr, dc = DIRS[key]
    nb, gained = [row[:] for row in board], 0
    for k in range(4):
        cells = [(k, c) for c in range(4)] if dr == 0 else [(r, k) for r in range(4)]
        if dc > 0 or dr > 0:
            cells.reverse()
        new, g = slide([nb[r][c] for r, c in cells])
        for (r, c), v in zip(cells, new):
            nb[r][c] = v
        gained += g
    return nb, gained


class Game(Stage):
    def __init__(self, seed, locked=False):
        self.rng, self.locked = random.Random(seed), locked
        self.board = [[0] * 4 for _ in range(4)]
        self.spawn()
        self.spawn()
        self.prev, self.t0, self.gain = self.board, -9.0, 0
        self.saw = self.dropped = self.moves = 0
        self.lock = threading.Lock()
        super().__init__()
        self.hand.on_key = self.key

    def spawn(self):
        empty = [(r, c) for r in range(4) for c in range(4) if not self.board[r][c]]
        if empty:
            r, c = self.rng.choice(empty)
            self.board[r][c] = 2 if self.rng.random() < 0.9 else 4

    def key(self, name):
        if name not in DIRS:
            return
        with self.lock:
            self.saw += 1
            if self.locked and time.monotonic() - self.t0 < SLIDE_S:
                self.dropped += 1
                return
            nb, gained = move(self.board, name)
            if nb == self.board:
                return
            self.prev, self.board = self.board, nb
            self.spawn()
            self.moves += 1
            self.t0, self.gain = time.monotonic(), gained

    def image(self):
        img = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(img)
        with self.lock:
            age, board, prev, gain = time.monotonic() - self.t0, self.board, self.prev, self.gain
        for r in range(4):
            for c in range(4):
                x, y, v = BOARD[0] + c * CELL + 3, BOARD[1] + r * CELL + 3, board[r][c]
                shade = SHADE.get(v, 10)
                if age < SLIDE_S:
                    shade = round(SHADE.get(prev[r][c], 10) * (1 - age / SLIDE_S) + shade * age / SLIDE_S)
                grow = 1.0 if age >= GROW_S else (age - SLIDE_S) / (GROW_S - SLIDE_S) if age >= SLIDE_S else 1.0
                inset = round(26 * (1 - max(grow, 0.0))) if v in (2, 4) and SLIDE_S <= age < GROW_S else 0
                d.rectangle((x + inset, y + inset, x + CELL - 4 - inset, y + CELL - 4 - inset), fill=(shade, shade, shade))
        if gain and age < POP_S:
            d.rectangle((520, 20 + round(age * 60), 600, 40 + round(age * 60)), fill=(60, 60, 60))
        return img


def play(pace, seed, seconds, locked):
    g = Game(seed, locked)
    try:
        g.start(f"reflex press {ROTATION} when settles in {' '.join(map(str, BOARD))} {pace} for {seconds}s")
        t = time.monotonic()
        g.running.wait(seconds + 2)
        dt = time.monotonic() - t
        sent = g.hand.count("key_down")
        return dict(dt=dt, sent=sent, moves=g.moves, lost=sent - g.saw + g.dropped, ended=g.running.ended,
                    tile=max(map(max, g.board)))
    finally:
        g.close()


def main(seconds=10, games=3):
    games = int(games)
    print("SIMULATED: a 2048 stand-in, no window, no input")
    for locked in (False, True):
        for pace in ("", "fastest"):
            runs = [play(pace, seed, seconds, locked) for seed in range(1, games + 1)]
            presses = statistics.mean(r["sent"] / r["dt"] for r in runs)
            moves = statistics.mean(r["moves"] / r["dt"] for r in runs)
            print(f"{'locked' if locked else 'open  '} {pace or 'settles':8} presses/s {presses:5.1f}  moves/s {moves:5.1f}  "
                  f"lost {sum(r['lost'] for r in runs):3} of {sum(r['sent'] for r in runs):4}  "
                  f"ended: {sorted({r['ended'] for r in runs})}")


if __name__ == "__main__":
    main(*map(float, sys.argv[1:]) if len(sys.argv) > 1 else ())
