from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from PIL import Image, ImageChops

from .gate import THUMB, thumbnail

QUIET_S = 0.12
NOTHING_S = 0.25
MAX_S = 2.0
CHANGE_LEVEL = 8
NEAR_R = 12
KEEP = 4
MASK_GREY = bytes((128, 128, 128, 255))  # RGBX: what the model and the reflex see where Do It's own island is

# (capture_mono, width, height) -> the rects of the frame to paint over, frame pixels (x, y, w, h)
Mask = Callable[[float, int, int], "tuple[tuple[int, int, int, int], ...]"]


@dataclass(frozen=True)
class RawFrame:
    seq: int
    capture_mono: float
    delivered_mono: float
    width: int
    height: int
    pixels: bytes | bytearray

    def image(self) -> Image.Image:
        img = Image.frombuffer("RGBX", (self.width, self.height), self.pixels, "raw", "RGBX", 0, 1)
        img.info["feed_seq"] = self.seq
        return img


def paint(pixels: bytes | bytearray, width: int, height: int, rects) -> bytes | bytearray:
    """`pixels` (RGBX rows) with every rect filled MASK_GREY; the same object when there is nothing to paint."""
    clipped = [(max(0, x), max(0, y), min(width, x + w), min(height, y + h)) for x, y, w, h in rects]
    clipped = [(x0, y0, x1, y1) for x0, y0, x1, y1 in clipped if x1 > x0 and y1 > y0]
    if not clipped:
        return pixels
    out = pixels if isinstance(pixels, bytearray) else bytearray(pixels)
    for x0, y0, x1, y1 in clipped:
        row = MASK_GREY * (x1 - x0)
        for y in range(y0, y1):
            start = (y * width + x0) * 4
            out[start:start + len(row)] = row
    return out


class Feed:
    def __init__(self, mask: Mask | None = None):
        self._frames: deque[RawFrame] = deque(maxlen=KEEP)
        self._new = threading.Condition()
        self.seq = 0
        self.mask = mask  # the session sets it: Do It's island is painted out of every frame here, the one choke point

    def publish(self, width: int, height: int, pixels: bytes | bytearray, capture_mono: float) -> RawFrame:
        """Every raw pixel passes here (PipeWire at up to 30 fps, the Capturer for the other backends), so the reflex,
        settle() and the model's JPEGs all see the same masked frame."""
        if self.mask is not None:
            pixels = paint(pixels, width, height, self.mask(capture_mono, width, height))
        with self._new:
            self.seq += 1
            f = RawFrame(self.seq, capture_mono, time.monotonic(), width, height, pixels)
            self._frames.append(f)
            self._new.notify_all()
        return f

    def latest(self) -> RawFrame | None:
        with self._new:
            return self._frames[-1] if self._frames else None

    def recent(self) -> list[RawFrame]:
        with self._new:
            return list(self._frames)

    def wait_newer(self, seq: int, timeout: float) -> RawFrame | None:
        with self._new:
            if self._new.wait_for(lambda: self.seq > seq, timeout):
                return self._frames[-1]
            return None


@dataclass(frozen=True)
class Reaction:
    first_change_ms: float | None
    settled_ms: float


def settle(feed: Feed, since: float, near: tuple[float, float] | None = None) -> Reaction:
    frames = feed.recent()
    before = [i for i, f in enumerate(frames) if f.capture_mono <= since]
    pending = frames[before[-1] if before else 0:]
    seen = thumb = first = last = last_near = None
    after = False
    while True:
        for f in pending:
            th = thumbnail(f.image())
            if f.capture_mono > since:
                after = True
                diff = ImageChops.difference(thumb, th) if thumb is not None else None
                if diff is not None and diff.getextrema()[1] >= CHANGE_LEVEL:
                    if first is None:
                        first = f.capture_mono
                    last = f.capture_mono
                    if near is not None:
                        x, y = near[0] * THUMB[0] / f.width, near[1] * THUMB[1] / f.height
                        box = (round(x) - NEAR_R, round(y) - NEAR_R, round(x) + NEAR_R, round(y) + NEAR_R)
                        if diff.crop(box).getextrema()[1] >= CHANGE_LEVEL:
                            last_near = f.capture_mono
            seen, thumb = f, th
        now = time.monotonic()
        quiet_from = last if last_near is None else last_near
        if quiet_from is not None:
            due = quiet_from + QUIET_S
        else:
            due = since + (NOTHING_S if after else MAX_S)
        due = min(due, since + MAX_S)
        if now >= due:
            return Reaction(None if first is None else round((first - since) * 1000, 1),
                            round((now - since) * 1000, 1))
        f = feed.wait_newer(seen.seq if seen else 0, due - now)
        pending = [f] if f else []
