from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

from ..capture.color import match, near
from ..capture.feed import RawFrame
from . import TUNING, Box


@dataclass(frozen=True)
class Look:
    table: np.ndarray
    w: int
    h: int
    solidity: float


def pixels(frame: RawFrame) -> np.ndarray:
    return np.frombuffer(frame.pixels, "<u4").reshape(frame.height, frame.width)


def image_pixels(image: Image.Image) -> np.ndarray:
    return np.frombuffer(image.convert("RGBX").tobytes(), "<u4").reshape(image.height, image.width)


def _part(px: np.ndarray, within: Box | None, stride: int) -> tuple[np.ndarray, int, int]:
    if within is None:
        return px[::stride, ::stride], 0, 0
    x, y, w, h = within
    return px[y:y + h:stride, x:x + w:stride], x, y


class TooMany(ValueError):
    def __init__(self) -> None:
        super().__init__("too many things look like that to tell them apart: add `in X Y W H` around the place to watch")


def _blobs(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """A mask with more than `max_runs` runs is texture, not things."""
    h, w = mask.shape
    padded = np.zeros(h * (w + 1) + 2, bool)
    padded[1:-1].reshape(h, w + 1)[:, :w] = mask
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    if len(edges) > 2 * TUNING.max_runs:
        raise TooMany
    if not len(edges):
        return []
    starts, ends = edges[::2], edges[1::2]
    rows = (starts // (w + 1)).tolist()
    left, right = (starts % (w + 1)).tolist(), (starts % (w + 1) + ends - starts).tolist()
    parent = list(range(len(rows)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = i = parent[parent[i]]
        return i

    above = 0
    for i, row in enumerate(rows):
        while rows[above] < row - 1 or rows[above] == row - 1 and right[above] <= left[i]:
            above += 1
        j = above
        while rows[j] == row - 1 and left[j] < right[i]:
            parent[root(j)] = root(i)
            j += 1
    regions: dict[int, tuple[int, int, int, int, int]] = {}
    for i, row in enumerate(rows):
        x0, y0, x1, _, n = regions.get(r := root(i), (left[i], row, right[i], row, 0))
        regions[r] = (min(x0, left[i]), y0, max(x1, right[i]), row, n + right[i] - left[i])
    return [(x0, y0, x1 - x0, y1 - y0 + 1, n) for x0, y0, x1, y1, n in regions.values()]


def sample(px: np.ndarray, at: tuple[int, int], within: Box | None) -> Look:
    x, y = at
    r, stride = TUNING.patch_px, TUNING.stride
    patch = px[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1]
    channels = patch.reshape(-1, 1).view(np.uint8).reshape(-1, patch.itemsize)[:, :-1]
    kinds, which, counts = np.unique(channels // TUNING.change_level, axis=0, return_inverse=True, return_counts=True)
    color = channels[which.ravel() == counts.argmax()].mean(axis=0)
    table = near(color, TUNING.tolerance)
    part, ox, oy = _part(px, within, stride)
    around = [(left, top, w, h, n) for left, top, w, h, n in _blobs(match(table, part))
              if ox + left * stride - r <= x <= ox + (left + w) * stride + r
              and oy + top * stride - r <= y <= oy + (top + h) * stride + r]
    if not around:
        raise ValueError(f"nothing solid at {x},{y} on that frame: point inside the thing itself")
    *_, w, h, n = max(around, key=lambda b: b[-1])
    if n * stride * stride > TUNING.background * px.size:
        raise ValueError(f"{x},{y} is background on that frame: point inside the thing itself")
    if min(w, h) * stride < TUNING.min_side_px:
        raise ValueError(f"the thing at {x},{y} is too small to follow")
    return Look(table, w, h, n / (w * h))


def find(look: Look, px: np.ndarray, within: Box | None) -> list[Box]:
    """Everything that looks like the example, in frame pixels, top first."""
    part, ox, oy = _part(px, within, TUNING.stride)
    lo, hi = TUNING.side
    s = TUNING.stride
    return [(ox + x * s, oy + y * s, w * s, h * s) for x, y, w, h, n in _blobs(match(look.table, part))
            if lo * look.w <= w <= hi * look.w and lo * look.h <= h <= hi * look.h
            and n >= TUNING.solidity * look.solidity * w * h]


def changed_share(a: np.ndarray, b: np.ndarray, within: Box | None) -> float:
    a, b = (_part(frame, within, TUNING.change_stride)[0] for frame in (a, b))
    if a.shape != b.shape:
        return 1.0
    differ = a != b
    a, b = (part[differ].reshape(-1, 1).view(np.uint8)[:, :-1] for part in (a, b))
    far = np.maximum(a, b) - np.minimum(a, b) >= TUNING.change_level
    return float(np.count_nonzero(far.any(axis=1)) / differ.size)


def coarse(px: np.ndarray, within: Box | None = None, blocks: int | None = None) -> np.ndarray:
    """The brightness of the place in `blocks` blocks along its long side: noise averages out in a block."""
    part, _, _ = _part(px, within, 1)
    h, w = part.shape
    side = max(1, max(h, w) // (blocks or TUNING.judge_blocks))
    step = max(1, side // TUNING.judge_samples)
    side -= side % step
    rows, cols = h // side, w // side
    sub = np.ascontiguousarray(part[:rows * side:step, :cols * side:step])
    rgb = sub.view(np.uint8).reshape(*sub.shape, sub.itemsize)
    luma = rgb[..., :len(TUNING.judge_luma)] @ np.array(TUNING.judge_luma, np.float32)
    n = side // step
    return luma.reshape(rows, n, cols, n).mean(axis=1).mean(axis=-1)


def drift(a: np.ndarray, b: np.ndarray, level: float | None = None) -> float:
    """The share of blocks of two coarse pictures that differ by more than `level`, once `b` is as bright as `a`
    overall, by at most `judge_gain` either way (a light that flickers or fades is no change, a different scene is)."""
    if a.shape != b.shape:
        return 1.0
    lit = b > TUNING.judge_dark
    if lit.any():
        b = b * np.clip(np.median(a[lit] / b[lit]), 1 / (1 + TUNING.judge_gain), 1 + TUNING.judge_gain)
    return float(np.count_nonzero(np.abs(a - b) > (level or TUNING.judge_level)) / a.size)
