"""Did an act line change the screen? And which lines did not, so the model is told once and not let repeat them.

After a click, key, typed text or scroll, the capture feed is read until a frame differs from the one before the
line (it worked) or until a frame taken RESAMPLE_S after the first one still matches (it changed nothing). Only
lines that leave the pointer where it was are judged: a pointer that moves redraws itself and the name tag, and a
small target under it (a check box) could change unseen. So a dead click is caught the second time it is sent to
the same place, and refused the third."""
from __future__ import annotations

import time
from io import BytesIO
from typing import Callable

import numpy as np
from PIL import Image

from ..act.keys import MODIFIERS
from ..act.mapping import Mapping
from ..capture.feed import Feed, RawFrame
from ..types import Frame

RESAMPLE_S = 0.12  # a second look this long after the first frame taken after the line
GIVE_UP_S = 0.6  # no frames by then (a slow screenshot backend): not judged
RAW_LEVEL = 8  # raw frames of a still screen are equal to the bit, so any visible tint counts
JPEG_LEVEL = 40  # the noise of encoding stays under this (see confirm.STRONG)
MIN_PIXELS = 2
MANY = 4000
CARET_COLS = 2  # a change no wider than this is a blinking caret; typing moves the caret and spans more
GRID = 8  # frame pixels: clicks this close are the same click
SILENT_KEYS = ({"control", "c"}, {"control", "shift", "c"}, {"cmd", "c"}, {"escape"})  # copy, or just in case

UNCHANGED = "Screen unchanged since your last look."
REPEAT = "not run: it changed nothing on screen earlier in this request. Do not repeat it; inspect the screen and try something else"

Box = tuple[int, int, int, int]  # x0, y0, x1, y1 in frame pixels


def no_change(line: str, rest: list[str]) -> str:
    skipped = f" Not run: {'; '.join(rest)}." if rest else ""
    return f"No visible change after {line}. Do not repeat it; inspect the screen and try something else.{skipped}"


def signature(cmd) -> tuple | None:
    """What makes two act lines the same act, or None for a line that is never judged (draws, waits, holds, drags)."""
    a = cmd.args
    match cmd.verb:
        case "click" | "double":
            return cmd.verb, a.get("button", "left"), a.get("count"), round(a["x"] / GRID), round(a["y"] / GRID)
        case "scroll":
            return "scroll", round(a["x"] / GRID), round(a["y"] / GRID), a["dx"], a["dy"]
        case "press":
            return "press", tuple(a["keys"])
        case "type":
            return "type", a["text"]
    return None


def judged(cmd) -> bool:
    """Copying, a modifier alone or escape may rightly show nothing."""
    if signature(cmd) is None:
        return False
    if cmd.verb == "press":
        keys = set(cmd.args["keys"])
        return not (keys <= MODIFIERS or keys in SILENT_KEYS)
    return True


def changed(a: np.ndarray, b: np.ndarray, level: int, ignore: list[Box] = ()) -> bool:
    """Two H x W x 4 (RGBX) pictures differ by more than `level` in some colour, outside `ignore`, in at least
    MIN_PIXELS pixels spanning more than CARET_COLS columns. Over MANY differing pixels it is a change whatever the
    level: a faint change that large is not left out, and it is decided fast."""
    if a.shape != b.shape:
        return True
    differ = a.view(np.uint32)[..., 0] != b.view(np.uint32)[..., 0]  # a pixel at a time: fast
    for x0, y0, x1, y1 in ignore:
        differ[y0:y1, x0:x1] = False
    if np.count_nonzero(differ) > MANY:
        return True
    rows, cols = np.nonzero(differ)
    strong = np.abs(a[rows, cols, :3].astype(np.int16) - b[rows, cols, :3]).max(axis=1) > level
    cols = cols[strong]
    return cols.size >= MIN_PIXELS and int(cols.max() - cols.min()) + 1 > CARET_COLS


def _pixels(f: RawFrame) -> np.ndarray:
    return np.frombuffer(f.pixels, np.uint8).reshape(f.height, f.width, 4)


def differs(a: RawFrame, b: RawFrame, ignore: list[Box] = ()) -> bool:
    if a.pixels == b.pixels:
        return False
    if (a.width, a.height) != (b.width, b.height):
        return True
    return changed(_pixels(a), _pixels(b), RAW_LEVEL, ignore)


def still(feed: Feed, before: RawFrame, since: float, ignore: Callable[[], list[Box] | None],
          alive: Callable[[], bool] = lambda: True) -> bool | None:
    """After a line whose events were all posted by `since` (time.monotonic()): False as soon as a frame differs from
    `before`; True when the first frame taken after `since`, and one taken RESAMPLE_S after that, both match it;
    None when no such frames come by GIVE_UP_S, `alive()` turns false, or `ignore()` cannot say where Do It's own
    surfaces are (None)."""
    seen, first, deadline = before.seq, None, since + GIVE_UP_S
    while alive() and (left := deadline - time.monotonic()) > 0:
        if feed.wait_newer(seen, min(left, 0.05)) is None:
            continue
        for f in feed.recent():
            if f.seq <= seen:
                continue
            seen = f.seq
            if (boxes := ignore()) is None:
                return None
            if differs(before, f, boxes):
                return False
            if f.capture_mono > since:
                first = f.capture_mono if first is None else first
                if f.capture_mono >= first + RESAMPLE_S:
                    return True
    return None


def boxes(rects, frame: Frame, width: int, height: int) -> list[Box]:
    """Screen logical rectangles (x, y, w, h) -> pixel boxes of a `width` x `height` picture of `frame`'s display."""
    m = Mapping.for_frame(frame)
    sx, sy = width / m.width_pt, height / m.height_pt
    out = []
    for x, y, w, h in rects:
        x0, y0 = (x - m.origin_x) * sx, (y - m.origin_y) * sy
        out.append((max(0, int(x0)), max(0, int(y0)), min(width, int(x0 + w * sx) + 1), min(height, int(y0 + h * sy) + 1)))
    return out


def same_look(a: Frame, b: Frame) -> bool:
    """Would `b` show the model nothing that `a` did not? Equal pictures, or ones whose only difference is a caret."""
    if a.jpeg == b.jpeg:
        return True
    if (a.width, a.height, a.display) != (b.width, b.height, b.display):
        return False

    def rgb(f: Frame) -> np.ndarray:
        with Image.open(BytesIO(f.jpeg)) as im:
            return np.asarray(im.convert("RGBX"))

    return not changed(rgb(a), rgb(b), JPEG_LEVEL)
