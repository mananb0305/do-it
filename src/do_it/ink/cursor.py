"""Do It's own cursor: a small filled arrow in its marigold, outlined dark, on a soft shadow, with a ripple where it
presses. It is not the user's pointer and does not look like it: the user's stays where they left it (act/borrow.py).
No GTK: tests paint onto an ImageSurface. Where it is comes from the port's Glide (act/glide.py); the layer that shows
it, with the name tag beside it, is linux/app/tag.py."""
from __future__ import annotations

import math

import cairo

from ..act.glide import IDLE_S, Glide, Point, showing
from .render import rgb
from .tag import TONES

# A dart with no tail, hot spot at (0, 0), tipped a little to the left like a pointer, in logical pixels.
ARROW = ((0.0, 0.0), (1.6, 17.5), (6.3, 13.0), (12.8, 12.6))
FILL, EDGE = TONES["acting"]
ENTER_S = 0.12  # it fades in this fast
FADE_S = 0.3  # and out this slowly, IDLE_S after its last act
RIPPLE_S = 0.42
RIPPLE_FROM, RIPPLE_TO = 5.0, 22.0
PRESS_S = 0.14  # the arrow dips to PRESS_SCALE and back
PRESS_SCALE = 0.86
REACH = 26  # from the hot spot to the furthest pixel it may paint (ripple, shadow): its box is 2 * REACH square


def opacity(glide: Glide | None, pointed: float | None, born: float | None, now: float) -> float:
    """1 while it acts and for IDLE_S after; fading in from `born` (when it last appeared), out after that."""
    if glide is None or born is None:
        return 0.0
    last = max(glide.end, pointed if pointed is not None else -math.inf)
    rise = min(1.0, max(0.0, (now - born) / ENTER_S))
    return max(0.0, min(rise, 1.0 - (now - last - IDLE_S) / FADE_S))


def up(glide: Glide | None, pointed: float | None, now: float) -> bool:
    """It is on screen, if only fading in or out."""
    return glide is not None and showing(glide, pointed, now - FADE_S)


def ripple(press: tuple[float, Point] | None, now: float) -> tuple[Point, float, float] | None:
    """(where, radius, alpha) of the ring a press sends out, while it shows."""
    if press is None or not 0 <= now - press[0] < RIPPLE_S:
        return None
    k = (now - press[0]) / RIPPLE_S
    grow = 1 - (1 - k) ** 3
    return press[1], RIPPLE_FROM + (RIPPLE_TO - RIPPLE_FROM) * grow, 0.8 * (1 - k)


def press_scale(press: tuple[float, Point] | None, now: float) -> float:
    if press is None or not 0 <= now - press[0] < PRESS_S:
        return 1.0
    return 1 - (1 - PRESS_SCALE) * math.sin(math.pi * (now - press[0]) / PRESS_S)


def animating(glide: Glide | None, pointed: float | None, born: float | None, press, now: float) -> bool:
    """It changes from frame to frame: gliding, appearing, fading, pressing."""
    if glide is None or born is None:
        return False
    a = opacity(glide, pointed, born, now)
    return glide.moving(now) or 0 < a < 1 or now - born < ENTER_S or ripple(press, now) is not None


def box(at: Point) -> tuple[float, float, float, float]:
    """Everything it may paint around the hot spot `at`: x, y, w, h."""
    return at[0] - REACH, at[1] - REACH, 2.0 * REACH, 2.0 * REACH


def draw(cr, at: Point, alpha: float, scale: float = 1.0, ring: tuple[Point, float, float] | None = None) -> None:
    """The arrow with its hot spot at `at`, and a press's ring, in the context's own coordinates."""
    if alpha <= 0:
        return
    cr.save()
    cr.push_group()
    if ring is not None:
        (rx, ry), r, a = ring
        cr.new_path()
        cr.arc(rx, ry, r, 0, 2 * math.pi)
        cr.set_source_rgba(0, 0, 0, a * 0.3)  # a faint dark edge, so it shows on light and on coloured ground
        cr.set_line_width(4.0)
        cr.stroke_preserve()
        cr.set_source_rgba(*rgb(FILL), a)
        cr.set_line_width(2.2)
        cr.stroke()
    x, y = at
    for dy, grow, a in ((2.5, 3.0, 0.07), (2.0, 1.8, 0.12), (1.5, 0.8, 0.18)):  # a soft shadow below it
        _arrow(cr, x, y + dy, scale, grow)
        cr.set_source_rgba(0, 0, 0, a)
        cr.fill()
    _arrow(cr, x, y, scale)
    cr.set_source_rgb(*rgb(FILL))
    cr.fill_preserve()
    cr.set_source_rgb(*rgb(EDGE))
    cr.set_line_width(1.4)
    cr.set_line_join(cairo.LineJoin.ROUND)
    cr.stroke()
    cr.pop_group_to_source()
    cr.paint_with_alpha(alpha)
    cr.restore()


def _arrow(cr, x: float, y: float, scale: float, grow: float = 0.0) -> None:
    cx = sum(p[0] for p in ARROW) / len(ARROW)
    cy = sum(p[1] for p in ARROW) / len(ARROW)
    cr.new_path()
    for i, (px, py) in enumerate(ARROW):
        if grow:  # pushed out from its middle, for the shadow
            d = math.hypot(px - cx, py - cy) or 1.0
            px, py = px + (px - cx) / d * grow, py + (py - cy) / d * grow
        (cr.move_to if i == 0 else cr.line_to)(x + px * scale, y + py * scale)
    cr.close_path()
