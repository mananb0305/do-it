"""Where the capsule goes and how it gets there: geometry, placement, the spring, the cross-fade. Pure.

Every number the view draws comes from here, so tests pin the motion without a display, and the footprint the guard
and the capture trust is computed by the same code that moves the capsule.

The spring is CLOSED FORM (a damped harmonic oscillator solved analytically per channel), not integrated per frame:
`Morph.at(now)` is a pure function of where it started, its velocity then, and the target. So 60 or 144 Hz give the
same curve, a dropped frame cannot make it drift, and a retarget in mid-flight keeps the velocity.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .model import MAX_LINES, Shape

Point = tuple[float, float]


@dataclass(frozen=True)
class Rect:
    """Screen logical pixels, global (the coordinates act/mapping.py's to_global gives)."""
    x: float
    y: float
    w: float
    h: float

    def contains(self, p: Point) -> bool:
        return self.x <= p[0] < self.x + self.w and self.y <= p[1] < self.y + self.h

    def covers(self, o: "Rect") -> bool:
        return self.x <= o.x and self.y <= o.y and o.x + o.w <= self.x + self.w and o.y + o.h <= self.y + self.h

    def union(self, o: "Rect") -> "Rect":
        x, y = min(self.x, o.x), min(self.y, o.y)
        return Rect(x, y, max(self.x + self.w, o.x + o.w) - x, max(self.y + self.h, o.y + o.h) - y)

    def grown(self, by: float) -> "Rect":
        return Rect(self.x - by, self.y - by, self.w + 2 * by, self.h + 2 * by)

    def snapped_out(self, step: float = 4.0) -> "Rect":
        """Grown outward to a `step` grid, so sub-pixel spring values do not churn the input region or the mask."""
        x, y = math.floor(self.x / step) * step, math.floor(self.y / step) * step
        return Rect(x, y, math.ceil((self.x + self.w) / step) * step - x, math.ceil((self.y + self.h) / step) * step - y)


@dataclass(frozen=True)
class Screen:
    """The monitor the island lives on (the one the capture watches), with what takes room at its edges."""
    name: str  # connector, e.g. eDP-1
    area: Rect  # the monitor, logical px
    band: float  # the top reserved zone (Hyprland `reserved` top; 0 when there is no bar)
    bottom: float = 0.0  # the bottom reserved zone (Hyprland `reserved` bottom)
    dock: float | None = None  # global y of the top of the highest bottom-anchored layer over the centre column (a
    #                            dock that reserves no room), None when there is none


@dataclass(frozen=True)
class Capsule:
    """One drawn frame of the island: its rect, corner radius and body opacity."""
    rect: Rect
    radius: float
    alpha: float


SHADOW = 28.0  # room the soft shadow takes around the capsule inside the fixed surface
GAP = 12.0  # between the top of a dock layer and the pill
EDGE_GAP = 20.0  # between the screen's bottom edge (or its bottom reserved zone) and the pill, with no dock
PILL_H = 48.0
DOT_W, PILL_W, CARD_W, CARD_H = 62.0, 528.0, 624.0, 144.0
CARD_RADIUS = 32.0
LINE_H = 25.0  # one line of an expanded capsule's words (the view's CSS pins line-height to it)
TALL_H = 74.0  # an expanded pill without its lines: padding above and below, the head row and the gap under it


def base(screen: Screen) -> float:
    """The capsule's bottom edge, global: GAP above a dock that sits over the centre column, else EDGE_GAP above the
    screen's bottom edge or its reserved zone, whichever is higher. Every shape keeps this edge: taller ones grow up."""
    floor = screen.area.y + screen.area.h - screen.bottom - EDGE_GAP
    return floor if screen.dock is None else min(floor, screen.dock - GAP)


def capsule_for(shape: Shape, screen: Screen, lines: int = 0) -> Capsule:
    """The settled capsule for `shape` on `screen`, bottom-centre on `base`. The PILL and the DOT sit over the bottom
    of the content while the agent works (masked from its frames, refused to its clicks); the CARD grows up from there
    (nothing acts while a card is up). NONE: the DOT shrunk to its centre at alpha 0.

    `lines` (model.lines): 0 is the compact capsule; n > 0 the expanded one with n lines of words, as wide as the CARD
    and growing up from the same bottom: a PILL turns into a card-like capsule with its words under its title, a CARD
    grows a line at a time past its own one."""
    h, cx, bottom = PILL_H, screen.area.x + screen.area.w / 2, base(screen)
    match shape:
        case Shape.PILL if lines:
            tall = TALL_H + lines * LINE_H
            return Capsule(Rect(cx - CARD_W / 2, bottom - tall, CARD_W, tall), CARD_RADIUS, 1.0)
        case Shape.PILL:
            return Capsule(Rect(cx - PILL_W / 2, bottom - h, PILL_W, h), h / 2, 1.0)
        case Shape.CARD:
            tall = CARD_H + max(0, lines - 1) * LINE_H
            return Capsule(Rect(cx - CARD_W / 2, bottom - tall, CARD_W, tall), CARD_RADIUS, 1.0)
        case Shape.DOT:
            return Capsule(Rect(cx - DOT_W / 2, bottom - h, DOT_W, h), h / 2, 1.0)
    w, hh = DOT_W * 0.4, h * 0.4
    return Capsule(Rect(cx - w / 2, bottom - h + (h - hh) / 2, w, hh), hh / 2, 0.0)


def surface_size(screen: Screen) -> tuple[int, int]:
    """The FIXED layer-surface size: the largest capsule (the tallest expanded one, MAX_LINES of words) plus SHADOW
    around it, down to the screen's bottom edge. The surface is never resized while it lives; only the drawn capsule,
    the input region and the blur region change per frame."""
    tallest = max(capsule_for(s, screen, MAX_LINES).rect.h for s in Shape)
    return math.ceil(CARD_W + 2 * SHADOW), math.ceil(screen.area.y + screen.area.h - base(screen) + tallest + SHADOW)


def surface_origin(screen: Screen) -> Point:
    """Where the surface's top-left corner is, global: anchored to the bottom edge, centred."""
    w, h = surface_size(screen)
    return screen.area.x + round((screen.area.w - w) / 2), screen.area.y + screen.area.h - h


# ------------------------------------------------------------------ spring
@dataclass(frozen=True)
class SpringSpec:
    response: float  # seconds for one undamped period: perceived speed
    damping: float  # damping ratio: < 1 overshoots a little, 1 is critical


EXPAND = SpringSpec(0.42, 1.0)  # growing (pill -> card, none -> pill): critically damped, a calm grow with no overshoot
COLLAPSE = SpringSpec(0.34, 1.0)  # shrinking: no overshoot either, and a little quicker: it gets out of the way
SETTLE_EPS = 0.5  # px; for alpha a hundredth of this


def overshoot(spec: SpringSpec) -> float:
    """The largest overshoot as a fraction of the distance travelled from rest: exp(-z*pi/sqrt(1-z^2)) for z < 1."""
    z = spec.damping
    return 0.0 if z >= 1 else math.exp(-z * math.pi / math.sqrt(1 - z * z))


def _spring(x0: float, v0: float, target: float, spec: SpringSpec, t: float) -> tuple[float, float]:
    """(x, dx/dt) at `t` seconds for one channel that started at x0 with velocity v0."""
    w, z, e = 2 * math.pi / spec.response, min(spec.damping, 1.0), x0 - target
    if z < 1:
        wd = w * math.sqrt(1 - z * z)
        c2 = (v0 + z * w * e) / wd
        k, cos, sin = math.exp(-z * w * t), math.cos(wd * t), math.sin(wd * t)
        x = k * (e * cos + c2 * sin)
        v = k * ((c2 * wd - z * w * e) * cos - (e * wd + z * w * c2) * sin)
        return target + x, v
    b = v0 + w * e
    k = math.exp(-w * t)
    return target + (e + b * t) * k, (b - w * (e + b * t)) * k


def _reach(x: float, v: float, target: float, spec: SpringSpec) -> float:
    """The most the channel can still be away from `target`, from a state (x, v): the oscillator's envelope."""
    w, z, e = 2 * math.pi / spec.response, min(spec.damping, 1.0), x - target
    if z < 1:
        wd = w * math.sqrt(1 - z * z)
        return math.hypot(e, (v + z * w * e) / wd)
    a, b = abs(e), abs(v + w * e)  # |(e + (v + w e) t) e^-wt| <= (a + b t) e^-wt, whose peak is below
    return (b / w) * math.exp(-(b - w * a) / b) if b > w * a else a


CHANNELS = 5  # bottom, w, h, radius, alpha; x stays centred on the anchor and the bottom edge holds still


def _channels(c: Capsule) -> tuple[float, ...]:
    return c.rect.y + c.rect.h, c.rect.w, c.rect.h, c.radius, c.alpha


@dataclass(frozen=True)
class Morph:
    """A capsule in flight toward a target, as independent closed-form channels (bottom, w, h, radius, alpha) around a
    fixed horizontal centre: a taller capsule grows up from its bottom edge. Immutable: retargeting returns a new Morph."""
    start: Capsule
    velocity: tuple[float, ...]  # d/dt of the channels at t0
    target: Capsule
    spec: SpringSpec
    t0: float

    @staticmethod
    def still(at: Capsule, now: float) -> "Morph":
        return Morph(at, (0.0,) * CHANNELS, at, COLLAPSE, now)

    def _state(self, now: float) -> list[tuple[float, float]]:
        t = max(0.0, now - self.t0)
        return [_spring(a, v, b, self.spec, t)
                for a, v, b in zip(_channels(self.start), self.velocity, _channels(self.target))]

    def toward(self, target: Capsule, now: float, reduced_motion: bool = False) -> "Morph":
        """Head for `target` from wherever the capsule is at `now`, keeping its velocity. EXPAND when the target is
        larger in area, else COLLAPSE. Reduced motion (gtk-enable-animations off): start AT the target, settled."""
        if reduced_motion:
            return Morph.still(target, now)
        here = self.at(now)
        grows = target.rect.w * target.rect.h * target.alpha > here.rect.w * here.rect.h * here.alpha
        return Morph(here, tuple(v for _, v in self._state(now)), target, EXPAND if grows else COLLAPSE, now)

    def at(self, now: float) -> Capsule:
        """x(t) per channel: critically damped  x = T + (c1 + c2 t) e^(-w t); under-damped
        x = T + e^(-z w t) (c1 cos(wd t) + c2 sin(wd t)), w = 2 pi / response, wd = w sqrt(1 - z^2)."""
        b, w, h, r, a = (x for x, _ in self._state(now))
        w, h = max(0.0, w), max(0.0, h)
        cx = self.target.rect.x + self.target.rect.w / 2
        return Capsule(Rect(cx - w / 2, b - h, w, h), max(0.0, min(r, w / 2, h / 2)), max(0.0, min(1.0, a)))

    def settled(self, now: float) -> bool:
        eps = (SETTLE_EPS,) * 4 + (SETTLE_EPS / 100,)
        return all(_reach(x, v, b, self.spec) < e
                   for (x, v), b, e in zip(self._state(now), _channels(self.target), eps))

    def progress(self, now: float) -> float:
        """0 at t0, 1 when settled: the share of the start->target distance covered on the channel that travels
        furthest, clamped (overshoot reads 1)."""
        if self.settled(now):
            return 1.0
        start, target = _channels(self.start), _channels(self.target)
        span = [abs(b - a) for a, b in zip(start, target)]
        span[4] *= 100  # alpha 0..1 against pixels
        i = max(range(CHANNELS), key=lambda k: span[k])
        if span[i] == 0:
            return 1.0
        x = self._state(now)[i][0]
        if abs(x - target[i]) * (100 if i == 4 else 1) < SETTLE_EPS:
            return 1.0  # arrived: the spring's sub-pixel undershoot after its overshoot never reads as going back
        return max(0.0, min(1.0, 1 - (x - target[i]) / (start[i] - target[i])))

    def bound(self, now: float) -> Rect | None:
        """Everywhere the capsule can be from `now` until it settles, padded for its shadow and snapped out: the
        oscillator's envelope per channel around the target, so it holds across retargets too. None when the capsule
        is and stays invisible. This, not the drawn rect, is what the guard refuses and the capture masks."""
        (b, vb), (w, vw), (h, vh), _, (a, va) = self._state(now)
        tb, tw, th, _, ta = _channels(self.target)
        if max(a, ta) < 0.01 and _reach(a, va, ta, self.spec) < 0.01:
            return None
        rb, rw, rh = (_reach(x, v, t, self.spec) for x, v, t in ((b, vb, tb), (w, vw, tw), (h, vh, th)))
        width = max(w, tw + rw)
        top_ = min(b - h, tb - rb - th - rh)
        bottom = max(b, tb + rb)
        cx = self.target.rect.x + self.target.rect.w / 2
        return Rect(cx - width / 2, top_, width, bottom - top_).grown(SHADOW).snapped_out()


# ------------------------------------------------------------- cross-fade
OUT_END = 0.3  # the old content is gone by 30 % of the morph
IN_START, IN_END = 0.55, 0.9  # the new content fades in once the shape is mostly there


def _smooth(a: float, b: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - a) / (b - a)))
    return t * t * (3 - 2 * t)


def fades(progress: float) -> tuple[float, float]:
    """(old content alpha, new content alpha) for a morph at `progress`: smoothstep out by OUT_END, smoothstep in from
    IN_START, so text never doubles up. Same-shape changes use progress = elapsed / FADE_SAME_SHAPE_S."""
    return 1.0 - _smooth(0.0, OUT_END, progress), _smooth(IN_START, IN_END, progress)
