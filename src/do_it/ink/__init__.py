"""No GTK and no display here. Marks are in screen logical pixels, so every monitor's surface draws the same
scene."""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Protocol

from ..act.mapping import Mapping
from ..commands import COLORS, SHOW_VERBS, Command

INK_CLASS = "do-it-ink"
DEFAULT_COLOR = COLORS["blue"]
SHAPE_TTL_S = 6.0
FADE_IN_S = 0.18
FADE_OUT_S = 0.8
MAX_ITEMS = 64
UNTIL_REQUEST_ENDS = math.inf
SAME_SPOT_PT = 8  # a label redrawn this close to an old one, in screen points, is its update (a score), not a second label
ANSWER_AFTER_S = 0.4  # the buttons of a new question ignore clicks this long: a late second click is not an answer

Point = tuple[float, float]
Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class Ring:
    at: Point
    r: float


@dataclass(frozen=True)
class Arrow:
    a: Point
    b: Point


@dataclass(frozen=True)
class Highlight:
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class Tag:
    at: Point
    text: str


@dataclass(frozen=True)
class Banner:
    text: str
    screen: Rect
    window: Rect | None


Mark = Ring | Arrow | Highlight | Tag | Banner


def reading_s(text: str) -> float:
    """4 s plus about 200 words a minute, at most 30 s."""
    return min(30.0, 4.0 + 0.3 * len(text.split()))


@dataclass(frozen=True)
class Item:
    mark: Mark
    color: str
    born: float
    until: float

    def rise(self, now: float) -> float:
        t = min(1.0, max(0.0, (now - self.born) / FADE_IN_S))
        return 1 - (1 - t) ** 3

    def opacity(self, now: float) -> float:
        return min(self.rise(now), max(0.0, min(1.0, (self.until - now) / FADE_OUT_S)))

    @property
    def slot(self) -> tuple | None:
        if isinstance(self.mark, Banner):
            return ("banner",)
        if isinstance(self.mark, Tag) and self.mark.text:
            return ("tag", self.mark.text)
        return None

    def replaced_by(self, new: "Item") -> bool:
        if new.slot is None:
            return False
        if self.slot == new.slot:
            return True
        return (isinstance(self.mark, Tag) and bool(self.mark.text) and isinstance(new.mark, Tag)
                and math.dist(self.mark.at, new.mark.at) <= SAME_SPOT_PT)


def _mark(cmd: Command, m: Mapping, now: float, window: Rect | None) -> tuple[Mark, float] | None:
    a = cmd.args
    sx, sy = m.width_pt / m.shot_w, m.height_pt / m.shot_h
    match cmd.verb:
        case "circle":
            return Ring(m.to_global(a["x"], a["y"]), a["r"] * (sx + sy) / 2), now + SHAPE_TTL_S
        case "arrow":
            return Arrow(m.to_global(a["x1"], a["y1"]), m.to_global(a["x2"], a["y2"])), now + SHAPE_TTL_S
        case "highlight":
            box = Highlight(m.origin_x + a["x"] * sx, m.origin_y + a["y"] * sy, a["w"] * sx, a["h"] * sy)
            return box, now + SHAPE_TTL_S
        case "point_at":
            return Tag(m.to_global(a["x"], a["y"]), a["label"]), (UNTIL_REQUEST_ENDS if a["label"]
                                                                   else now + SHAPE_TTL_S)
        case "text":
            screen = (m.origin_x, m.origin_y, m.width_pt, m.height_pt)
            return Banner(a["text"], screen, window), UNTIL_REQUEST_ENDS
    return None


@dataclass(frozen=True)
class Scene:
    items: tuple[Item, ...] = ()
    color: str = DEFAULT_COLOR

    def apply(self, cmds: Iterable, mapping: Mapping, now: float, window: Rect | None = None,
              ttl_s: float | None = None) -> "Scene":
        """`window`: the active window in screen logical pixels, where text goes. `ttl_s`: shapes fade this soon."""
        items, color = list(self.alive(now).items), self.color
        for cmd in cmds:
            if not isinstance(cmd, Command) or cmd.verb not in SHOW_VERBS:
                continue
            if cmd.verb == "clear":
                items = []
            elif cmd.verb == "color":
                color = cmd.args["color"]
            elif made := _mark(cmd, mapping, now, window):
                item = Item(made[0], color, now, made[1] if ttl_s is None else min(made[1], now + ttl_s))
                items = [i for i in items if not i.replaced_by(item)] + [item]
        return Scene(tuple(items[-MAX_ITEMS:]), color)

    def alive(self, now: float) -> "Scene":
        kept = tuple(i for i in self.items if i.until > now)
        return self if len(kept) == len(self.items) else replace(self, items=kept)

    def fading(self, t0: float, t1: float) -> list[Rect] | None:
        """Where drawings fade in or out between t0 and t1, in screen logical pixels with room for stroke, halo and
        label; None when one is a banner, which may sit anywhere."""
        out = []
        for i in self.items:
            if not (i.born < t1 and t0 < i.born + FADE_IN_S or i.until - FADE_OUT_S < t1 and t0 < i.until):
                continue
            match i.mark:
                case Ring(at=(x, y), r=r):
                    out.append((x - r - 6, y - r - 6, 2 * r + 12, 2 * r + 12))
                case Arrow(a=(ax, ay), b=(bx, by)):
                    out.append((min(ax, bx) - 18, min(ay, by) - 18, abs(ax - bx) + 36, abs(ay - by) + 36))
                case Highlight(x=x, y=y, w=w, h=h):
                    out.append((x - 6, y - 6, w + 12, h + 12))
                case Tag(at=(x, y), text=text):
                    w = 28 + 10 * len(text)  # the label is centred on the point, or pushed in from an edge
                    out.append((x - w, y - 60, 2 * w, 120))
                case _:
                    return None
        return out

    def ended(self, now: float) -> "Scene":
        return replace(self, items=tuple(
            replace(i, until=now + reading_s(i.mark.text)) if i.until == UNTIL_REQUEST_ENDS else i
            for i in self.alive(now).items))


TONES = {"listening": "#4285ff", "working": "#34a853", "waiting": "#fbbc04", "done": "#34a853", "error": "#ea4335",
         "speaking": "#9aa0a6", "stopped": "#ea4335"}


@dataclass(frozen=True)
class Bubble:
    anchor: Rect
    text: str
    deadline: float
    total_s: float
    ticket: int = 0
    answerable: bool = False  # Yes and No buttons; False in test mode, where the question can only end as no

    def fraction_left(self, now: float) -> float:
        return max(0.0, min(1.0, (self.deadline - now) / self.total_s))

    def takes_clicks(self, now: float) -> bool:
        return now >= self.deadline - self.total_s + ANSWER_AFTER_S


def _ease_in_out(t: float) -> float:
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


@dataclass(frozen=True)
class Glide:
    a: Point
    b: Point
    t0: float
    dur_s: float
    pressed: bool

    def at(self, now: float) -> Point:
        if self.dur_s <= 0 or now >= self.t0 + self.dur_s:
            return self.b
        k = _ease_in_out(max(0.0, (now - self.t0) / self.dur_s))
        return (self.a[0] + (self.b[0] - self.a[0]) * k, self.a[1] + (self.b[1] - self.a[1]) * k)

    def moving(self, now: float) -> bool:
        return now < self.t0 + self.dur_s


@dataclass(frozen=True)
class Views:
    bubble: Bubble | None = None
    pointer: Glide | None = None


def anything_drawn(scene: Scene, views: Views, now: float) -> bool:
    return bool(scene.alive(now).items or views.bubble or views.pointer)


def next_frame(scene: Scene, views: Views, now: float) -> float | None:
    """`now` while something moves, else when the next fade-out starts, or None when nothing will change
    until a new scene."""
    items = scene.alive(now).items
    if ((views.pointer and views.pointer.moving(now))
            or (views.bubble and views.bubble.fraction_left(now) > 0)
            or any(now - i.born < FADE_IN_S or i.until - FADE_OUT_S <= now for i in items)):
        return now
    return min((i.until - FADE_OUT_S for i in items if i.until != UNTIL_REQUEST_ENDS), default=None)


class Canvas(Protocol):
    """Called from any thread; hops to its own. `answers`: it can show the buttons of a question and take
    their clicks; a canvas without the attribute cannot."""
    def show(self, scene: Scene, views: Views) -> None: ...


class Ink:
    """Any thread."""

    def __init__(self, canvas: Canvas, clock: Callable[[], float] = time.monotonic,
                 window: Callable[[], Rect | None] = lambda: None) -> None:
        """`window`: the active window in screen logical pixels, or None when unknown."""
        self.canvas, self.clock, self.window = canvas, clock, window
        self.scene, self.views = Scene(), Views()
        self._lock = threading.Lock()

    @property
    def answers(self) -> bool:
        return bool(getattr(self.canvas, "answers", False))

    def apply(self, cmds: list, mapping: Mapping, ttl_s: float | None = None) -> None:
        """Draw the show lines among `cmds`, written in frame pixels; `mapping` is that frame's."""
        window = self.window() if any(isinstance(c, Command) and c.verb == "text" for c in cmds) else None
        with self._lock:
            self.scene = self.scene.apply(cmds, mapping, self.clock(), window, ttl_s)
            self._show()

    def clear(self) -> None:
        with self._lock:
            self.scene = replace(self.scene, items=())
            self._show()

    def end_request(self) -> None:
        with self._lock:
            self.scene = self.scene.ended(self.clock())
            self._show()

    def show_bubble(self, bubble: Bubble | None) -> None:
        with self._lock:
            self.views = replace(self.views, bubble=bubble)
            self._show()

    def show_pointer(self, to: Point | None, glide_s: float = 0.0, pressed: bool = False,
                     start: Point | None = None) -> None:
        """Glide Do It's arrow to `to` from where it is drawn now (from `start` when it is not shown yet);
        `to=None` hides it."""
        with self._lock:
            before, now = self.views.pointer, self.clock()
            pointer = None if to is None else Glide(before.at(now) if before else (start or to), to, now,
                                                     glide_s, pressed)
            self.views = replace(self.views, pointer=pointer)
            self._show()

    def _show(self) -> None:
        self.canvas.show(self.scene, self.views)
