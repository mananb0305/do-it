"""Which glass the island wears: light (a white tint, dark words) over a bright screen, dark (a near-black tint, light
words) over a dark one, so the words read while the blurred screen still shows through. On a split screen (a dark window
beside a bright one) neither reads all along the line, so the glass it picks is then a denser one.

The screen is read where the compositor's blur gathers from: a band just around the capsule, in the frames Do It already
captures (the capsule itself is masked out of them, and its shadow is not what is behind it). A level is a mean luma,
0..255, as the blur would average it: of the whole band, and of each PART of it. The two thresholds are apart, so a
screen in the middle keeps the glass it has and it never flickers between the two. No GTK."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import NamedTuple

from ..capture.feed import MASK_GREY
from .motion import Rect

DARK_BELOW = 88  # light glass turns dark when the band is darker than this
LIGHT_FROM = 116  # dark glass turns light when the band is at least this bright
GAP, RING = 12.0, 48.0  # the band: from GAP px outside the capsule (clear of its own shadow) out to RING px
STEP = 8.0  # logical px between samples
PART = 8  # samples along each side of a part: 64 px, about what the blur mixes into one tone
SHADE_S = 0.3  # the cross-fade from one glass to the other


class Around(NamedTuple):
    """The screen around the capsule: the level of the whole band, and of its darkest and its brightest part."""
    level: float
    darkest: float
    brightest: float


class Wear(NamedTuple):
    """The glass: dark or light, and dense when a part of the screen behind it is the other kind."""
    dark: bool
    dense: bool = False


def _dark_after(dark: bool, level: float) -> bool:
    return level < LIGHT_FROM if dark else level < DARK_BELOW


def after(wear: Wear, around: Around) -> Wear:
    """The glass after a reading, from the one it wears now."""
    dark = _dark_after(wear.dark, around.level)
    against = around.brightest if dark else around.darkest  # the part its words read worst over
    was = dark != wear.dense if dark == wear.dark else dark  # that part was dark, by the last reading
    return Wear(dark, _dark_after(was, against) != dark)


def read(pixels: bytes, width: int, height: int, area: Rect, capsule: Rect) -> Around | None:
    """A frame (RGBX rows, `width` x `height` px, showing `area` in global logical px) in the band around `capsule`,
    skipping what the frame masks (MASK_GREY: the island, windows the user's rules hide). None when no sample of the
    band is in the frame."""
    sx, sy = width / area.w, height / area.h
    near, band = capsule.grown(GAP), capsule.grown(RING)
    grey = tuple(MASK_GREY[:3])
    parts: dict[tuple[int, int], list[float]] = {}
    for j in range(math.ceil(band.h / STEP)):
        y = band.y + (j + 0.5) * STEP
        fy = math.floor((y - area.y) * sy)
        if not 0 <= fy < height:
            continue
        for i in range(math.ceil(band.w / STEP)):
            x = band.x + (i + 0.5) * STEP
            if near.contains((x, y)):
                continue
            fx = math.floor((x - area.x) * sx)
            if not 0 <= fx < width:
                continue
            at = (fy * width + fx) * 4
            r, g, b = pixels[at:at + 3]
            if (r, g, b) != grey:
                parts.setdefault((i // PART, j // PART), []).append(0.2126 * r + 0.7152 * g + 0.0722 * b)
    if not parts:
        return None
    levels = [sum(p) / len(p) for p in parts.values()]
    return Around(sum(map(sum, parts.values())) / sum(map(len, parts.values())), min(levels), max(levels))


@dataclass(frozen=True)
class Shade:
    """The glass the island wears and the cross-fade into it: from `start` (how dark, how dense: 0..1) at `since`."""
    wear: Wear
    since: float = -math.inf
    start: tuple[float, float] = (0.0, 0.0)

    def toward(self, wear: Wear, now: float | None) -> Shade:
        """Into `wear` from wherever the fade is at `now`; `now` None: at once (no animations)."""
        if wear == self.wear:
            return self
        return Shade(wear) if now is None else Shade(wear, now, self.at(now))

    def at(self, now: float) -> tuple[float, float]:
        """How dark and how dense the glass is at `now`, each 0..1, eased."""
        p = min(1.0, max(0.0, (now - self.since) / SHADE_S))
        e = p * p * (3 - 2 * p)
        return tuple(a + (b - a) * e for a, b in zip(self.start, self.wear))

    def settled(self, now: float) -> bool:
        return now - self.since >= SHADE_S
