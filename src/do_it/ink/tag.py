"""The name tag that rides next to the pointer the app drives, saying what it is doing now. No GTK and no display.

The tag only ever reads: where the act layer last put the pointer, whether a stop came, how many times a standing
order has fired. Nothing in the act path calls into it."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

Point = tuple[float, float]
Rect = tuple[float, float, float, float]

DX, DY = 14.0, 22.0  # from the pointer's hot spot to the near corner of the tag, as in the mockup
EDGE = 8.0  # the nearest the tag comes to the edge of a screen
ENTER_S = 0.22  # a tag attaches with one 4 percent overshoot
LEAVE_S = 0.18  # and leaves faster than it came
HOLD_STOPPED_S = 1.6  # the stopped tag stays this long, then goes
STOPPED_TEXT = "Stopped. It is yours."
WAITING_TEXT = "Waiting for you"
HOLD_S = 2.5  # a tag with nothing new to say stays this long after the last thing it said
ENTER_SCALE = 0.92
FOLLOW_TAU_S = 0.07  # the tag closes on its place by about 63 percent in this time

# kind -> (fill, text), the one marigold of the pointer, the tag and the ink
TONES = {
    "acting": ("#ffc23d", "#241a00"),
    "order": ("#ffc23d", "#241a00"),
    "waiting": ("#ffc23d", "#241a00"),
    "stopped": ("#ff6b57", "#2a0802"),
}

_PRESENT = {
    "Double-clicked": "Double-clicking", "Right-clicked": "Right-clicking", "Middle-clicked": "Middle-clicking",
    "Clicked": "Clicking", "Dragged": "Dragging", "Scrolled": "Scrolling", "Moved the pointer": "Moving the pointer",
    "Typed": "Typing", "Pressed": "Pressing", "Held": "Holding", "Released": "Releasing",
}
_VERB = re.compile("(" + "|".join(sorted(map(re.escape, _PRESENT), key=len, reverse=True)) + r")\b")
_BY_ITSELF = re.compile(r"Repeating by itself: (click|press)\b\s*(\S*)", re.IGNORECASE)


def now_doing(step: str) -> tuple[str, str] | None:
    """(label, kind) for the step line the runner reported ("Clicked", "Typed hello", "Repeating by itself: click
    ..."), said as what is happening now; None when it names nothing the tag can say. Of several steps in one
    line, the last."""
    if m := _BY_ITSELF.match(step.strip()):
        what = "Clicking" if m[1].lower() == "click" else f"Pressing {m[2]}".strip()
        return f"{what} by itself", "order"
    found = list(_VERB.finditer(step))
    if not found:
        return None
    last = found[-1]
    rest = step[last.end():].lstrip(", ").split(", ")[0].strip()
    return f"{_PRESENT[last[1]]}{' ' + rest if rest else ''}", "acting"


@dataclass(frozen=True)
class Watch:
    """A standing order is reading the screen: `region` is what it reads, None when that is all of it."""
    region: Rect | None


@dataclass(frozen=True)
class Placement:
    x: float
    y: float
    corner: str  # the sharp corner of the tag, the one nearest the pointer: tl, tr, bl or br


def place(at: Point, size: tuple[float, float], area: Rect, avoid: Rect | None = None) -> Placement:
    """Where the tag's top-left corner goes for a pointer at `at`: below and to the right, flipped to the other side
    of the pointer when it would leave `area`, and held inside it with EDGE to spare. `avoid` (the island, with its
    shadow): a tag that would land on it goes above the pointer instead, and above the island when even that does."""
    w, h = size
    ax, ay, aw, ah = area
    px, py = at
    right = px + DX + w + EDGE <= ax + aw
    below = py + DY + h + EDGE <= ay + ah
    x = px + DX if right else px - 4 - w
    x = max(ax + EDGE, min(x, ax + aw - w - EDGE))

    def at_y(down: bool) -> float:
        return max(ay + EDGE, min(py + DY if down else py - 6 - h, ay + ah - h - EDGE))

    y = at_y(below)
    if avoid is not None and not _apart((x, y, w, h), avoid, 0):
        below = False
        y = at_y(False)
        if not _apart((x, y, w, h), avoid, 0):
            y = max(ay + EDGE, avoid[1] - h - 6)
    return Placement(x, y, ("t" if below else "b") + ("l" if right else "r"))


DOCK_GAP = 12.0  # between a watched region and the tag: more than the tag's own shadow reaches


def _apart(a: Rect, b: Rect, gap: float) -> bool:
    return (a[0] + a[2] + gap <= b[0] or b[0] + b[2] + gap <= a[0]
            or a[1] + a[3] + gap <= b[1] or b[1] + b[3] + gap <= a[1])


def dock(region: Rect, size: tuple[float, float], area: Rect, avoid: Rect | None = None) -> Placement | None:
    """Where the tag goes while a standing order watches `region`: just outside it, whatever the pointer does, because
    the screen is read by the app's own eyes and a tag over the cell that lights up would hide it. Centred above the
    region's top edge, else below its bottom edge, else beside it; always inside `area`. None when no side has room
    (the region fills the screen): then there is no tag, and the pill says what the order is doing. A side that would
    put it on `avoid` (the island) is no room either."""
    w, h = size
    ax, ay, aw, ah = area
    rx, ry, rw, rh = region
    cx, cy = rx + rw / 2 - w / 2, ry + rh / 2 - h / 2
    for x, y, corner in ((cx, ry - DOCK_GAP - h, "bl"), (cx, ry + rh + DOCK_GAP, "tl"),
                         (rx - DOCK_GAP - w, cy, "tr"), (rx + rw + DOCK_GAP, cy, "tl")):
        x = max(ax + EDGE, min(x, ax + aw - w - EDGE))
        y = max(ay + EDGE, min(y, ay + ah - h - EDGE))
        if _apart((x, y, w, h), region, DOCK_GAP - 1) and (avoid is None or _apart((x, y, w, h), avoid, 0)):
            return Placement(x, y, corner)
    return None


def label_text(label: str, count: int | None) -> str:
    return f"{label} · {count}" if count else label


def ease_out_back(t: float) -> float:
    """0 to 1 with a 4 percent overshoot."""
    t = min(1.0, max(0.0, t)) - 1
    return 1 + 2 * t ** 3 + t ** 2


class NameTag:
    """What the tag says and whether it shows. One clock, passed in: `now` is time.monotonic() seconds."""

    def __init__(self) -> None:
        self.label, self.kind = "", "acting"
        self.born: float | None = None  # when it began to appear; None: not shown
        self.leaving: float | None = None  # when it began to go
        self.stopped_at: float | None = None
        self.until: float | None = None  # when it goes by itself; None: it stays until told

    def show(self, label: str, kind: str, now: float, hold_s: float | None = None) -> None:
        """Say `label`. It goes by itself `hold_s` after the last time it was said (None: only when hide()n)."""
        if self.born is None or self.leaving is not None:
            self.born = now
        self.label, self.kind, self.leaving, self.stopped_at = label, kind, None, None
        self.until = None if hold_s is None else now + hold_s

    def keep(self, now: float, hold_s: float = HOLD_S) -> None:
        """Whatever it says is still true: it stays that much longer."""
        if self.until is not None and self.stopped_at is None:
            self.until = max(self.until, now + hold_s)

    def hide(self, now: float) -> None:
        if self.stopped_at is None and self.born is not None and self.leaving is None:  # a stopped tag has its moment
            self.leaving = now

    def stop(self, now: float) -> bool:
        """A stop came: if a tag is up it says so at once, with no fade. True when it did."""
        if self.born is None or (self.leaving is not None and now >= self.leaving + LEAVE_S):
            return False
        if self.kind != "stopped":
            self.label, self.kind, self.stopped_at, self.leaving = STOPPED_TEXT, "stopped", now, None
            self.until = None
        return True

    def _tick(self, now: float) -> None:
        if self.stopped_at is not None and self.leaving is None and now >= self.stopped_at + HOLD_STOPPED_S:
            self.leaving = self.stopped_at + HOLD_STOPPED_S
        elif self.until is not None and self.leaving is None and now >= self.until:
            self.leaving = self.until
        if self.leaving is not None and now >= self.leaving + LEAVE_S:
            self.born = self.leaving = self.stopped_at = None

    def visible(self, now: float) -> bool:
        self._tick(now)
        return self.born is not None

    def opacity(self, now: float) -> float:
        if not self.visible(now):
            return 0.0
        rise = min(1.0, (now - self.born) / (ENTER_S * 0.75))
        if self.leaving is not None:
            return min(rise, max(0.0, 1 - (now - self.leaving) / LEAVE_S))
        return rise

    def scale(self, now: float) -> float:
        if not self.visible(now):
            return ENTER_SCALE
        if self.leaving is not None:
            return 1.0
        return ENTER_SCALE + (1 - ENTER_SCALE) * ease_out_back((now - self.born) / ENTER_S)

    def animating(self, now: float) -> bool:
        """True while it appears, goes, or is about to."""
        if not self.visible(now):
            return False
        return self.leaving is not None or now - self.born < ENTER_S

    def wake_at(self, now: float) -> float | None:
        """When the tag next changes by itself (the stopped tag going), or None."""
        if self.leaving is not None:
            return None
        if self.stopped_at is not None:
            return self.stopped_at + HOLD_STOPPED_S
        return self.until


class Follow:
    """The tag's corner closes on the place it is given, so a jump of the pointer (or the tag flipping to the other
    side of it) is a short glide, and a pointer that glides takes the tag along."""

    def __init__(self, tau_s: float = FOLLOW_TAU_S) -> None:
        self.tau = tau_s
        self.at: Point | None = None
        self.t: float | None = None

    def reset(self) -> None:
        self.at = self.t = None

    def step(self, now: float, to: Point) -> Point:
        if self.at is None or self.t is None:
            self.at = to
        else:
            k = 1 - math.exp(-max(0.0, now - self.t) / self.tau)
            x, y = self.at[0] + (to[0] - self.at[0]) * k, self.at[1] + (to[1] - self.at[1]) * k
            self.at = to if math.dist((x, y), to) < 0.3 else (x, y)
        self.t = now
        return self.at

    def settled(self, to: Point) -> bool:
        return self.at is not None and self.at == to
