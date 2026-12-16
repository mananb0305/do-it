"""Do It's own cursor and the name tag beside it, on screen.

One small layer surface per monitor, shown on the monitor the cursor is on and moved by its margins: as big as the
arrow and the tag, never a monitor's worth. It takes no input (its input region is empty) and no keyboard, and says
where it is (IslandBoard.place) so a check of the screen leaves it out.

Why one surface for both, not a second one for the cursor: the tag rides beside the arrow, so they move together in
one commit (two surfaces would be two margin changes the compositor can show a frame apart), there is one rect to
report and one frame clock to tick. When a standing order docks the tag outside the region it watches, the surface
spans both; that only happens while the order runs.

Everything here runs on the GTK thread and only reads what the act layer keeps anyway: the drawn cursor's glide, its
last press, its last pointer position, whether a stop came, how many times a standing order has fired. The act path
never waits for it: when the cursor sets off, the port's `aimed()` queues a wake (GLib.idle_add, thread safe); the
glide is time-based, so the cursor is drawn where it should be on each frame of the monitor's clock however late the
wake. What it costs the act path is that one call; the rest is a few attribute reads thirty times a second, and a
frame a surface while anything moves.

Import `.ink` first (it loads gtk4-layer-shell before GTK)."""
from __future__ import annotations

import logging
import time
from typing import Callable, Protocol

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from ...act.glide import Glide  # noqa: E402
from ...control import Phase  # noqa: E402
from ...ink import INK_CLASS, cursor, render, tag  # noqa: E402
from .ink import _area  # noqa: E402

log = logging.getLogger(__name__)

POLL_MS = 33  # how often a shown cursor or tag looks for news, while nothing moves


class TagSource(Protocol):
    """What the layer reads, each a plain attribute read of something the act layer keeps anyway; and where it says
    the surface is, so a check of the screen leaves it out."""

    def at(self) -> tag.Point | None: ...

    def glide(self) -> Glide | None: ...

    def pointed(self) -> float | None: ...

    def press(self) -> tuple[float, tag.Point] | None: ...

    def stopped(self) -> bool: ...

    def count(self) -> int | None: ...

    def watched(self) -> tag.Watch | None: ...

    def placed(self, rect: tag.Rect | None) -> None: ...

    def avoid(self) -> tag.Rect | None: ...


class TagSurface(Gtk.Window):
    def __init__(self, monitor: Gdk.Monitor, ls) -> None:
        super().__init__(title=INK_CLASS, decorated=False, focusable=False, can_target=False)
        self.ls = ls
        self.area = _area(monitor)
        self.add_css_class(INK_CLASS)
        self.canvas = Gtk.DrawingArea(can_target=False)
        self.set_child(self.canvas)
        self.draw: Callable[[object], None] = lambda cr: None
        self.canvas.set_draw_func(lambda _a, cr, _w, _h: self.draw(cr))
        ls.init_for_window(self)
        ls.set_namespace(self, INK_CLASS)
        ls.set_layer(self, ls.Layer.OVERLAY)
        ls.set_monitor(self, monitor)
        for edge in (ls.Edge.TOP, ls.Edge.LEFT):
            ls.set_anchor(self, edge, True)
        ls.set_exclusive_zone(self, -1)
        ls.set_keyboard_mode(self, ls.KeyboardMode.NONE)
        self.margins = (0, 0)
        self.connect("realize", lambda window: window.no_input())

    def no_input(self) -> None:
        if surface := self.get_surface():
            surface.set_input_region(cairo.Region([]))

    def place(self, x: float, y: float, w: int, h: int) -> None:
        """Top-left corner `x`, `y` in screen logical pixels, and the size, in whole pixels."""
        left, top = round(x - self.area[0]), round(y - self.area[1])
        if (left, top) != self.margins:
            self.margins = (left, top)
            self.ls.set_margin(self, self.ls.Edge.LEFT, left)
            self.ls.set_margin(self, self.ls.Edge.TOP, top)
        if (self.canvas.get_content_width(), self.canvas.get_content_height()) != (w, h):
            self.canvas.set_content_width(w)
            self.canvas.set_content_height(h)
            self.set_default_size(w, h)

    def holds(self, at: tag.Point) -> bool:
        x, y, w, h = self.area
        return x <= at[0] < x + w and y <= at[1] < y + h


class TagLayer:
    """`ls`: layer_shell(), or None for no cursor and no tag. `source()`: what it reads, or None while there is nothing
    to read yet (the brains are built on first use). `clock`: time.monotonic."""

    def __init__(self, ls, source: Callable[[], TagSource | None], clock: Callable[[], float] = time.monotonic) -> None:
        self.ls, self.source, self.clock = ls, source, clock
        self.name, self.follow = tag.NameTag(), tag.Follow()
        self.surfaces: list[TagSurface] = []
        self.on: TagSurface | None = None
        self._poll = self._tick = self._wake = 0
        self._last: tuple | None = None
        self._docked = False
        self._glide: Glide | None = None  # the last glide seen, and when the cursor last appeared
        self.born: float | None = None
        if ls is None:
            log.info("no layer-shell: no cursor and no name tag")
            return
        display = Gdk.Display.get_default()
        self.monitors = display.get_monitors()
        self.monitors.connect("items-changed", lambda *_: self.rebuild())
        self.rebuild()

    @property
    def animated(self) -> bool:
        return bool(Gtk.Settings.get_default().get_property("gtk-enable-animations"))

    def rebuild(self) -> None:
        for s in self.surfaces:
            s.destroy()
        self.surfaces, self.on, self._last = [], None, None
        for i in range(self.monitors.get_n_items()):
            self.surfaces.append(TagSurface(self.monitors.get_item(i), self.ls))
        self.follow.reset()
        self._look()

    # ---- what the app tells it. Main thread, but for aimed().
    def show(self, label: str, kind: str = "acting") -> None:
        """What it is doing now. It goes by itself when nothing new comes."""
        self.name.show(label, kind, self.clock(), tag.HOLD_S)
        self._look()

    def waiting(self) -> None:
        """A question is up: the tag stays until it is answered."""
        self.name.show(tag.WAITING_TEXT, "waiting", self.clock())
        self._look()

    def hide(self) -> None:
        self.name.hide(self.clock())
        self._look()

    def stop(self) -> None:
        """Any stop. A tag that is up says so in this very call."""
        if self.name.stop(self.clock()):
            self._look()

    def aimed(self) -> None:
        """The cursor set off. Any thread: the port calls it as it publishes a glide."""
        GLib.idle_add(self._aimed)

    def _aimed(self) -> bool:
        if not self._tick:
            self._look()
        return GLib.SOURCE_REMOVE

    # ---- following
    def _cursor(self, src: TagSource | None, now: float) -> tuple[tag.Point | None, float]:
        """Where the drawn cursor is now and how opaque, or (None, 0) when it is not on screen."""
        g = src.glide() if src is not None else None
        if g is None:
            return None, 0.0
        pointed = src.pointed()
        if g is not self._glide:
            if self._glide is None or cursor.opacity(self._glide, pointed, self.born, g.t0) <= 0:
                self.born = g.t0  # it was gone: it appears as this glide sets off
            self._glide = g
        if not cursor.up(g, pointed, now):
            return None, 0.0
        if not self.animated:
            return g.b, 1.0
        return g.at(now), cursor.opacity(g, pointed, self.born, now)

    def _shown(self, now: float) -> bool:
        return self.name.visible(now) or self._cursor(self.source(), now)[0] is not None

    def _look(self) -> None:
        """Start or stop the watching, and draw once."""
        now = self.clock()
        if not self.surfaces or not self._shown(now):
            for s in self.surfaces:
                s.set_visible(False)
            self._last = None
            self._gone()
            self.follow.reset()
            for src in (self._poll, self._wake):
                if src:
                    GLib.source_remove(src)
            if self._tick and self.on:
                self.on.canvas.remove_tick_callback(self._tick)
            self._poll = self._tick = self._wake = 0
            self.on = None
            return
        if not self._poll:
            self._poll = GLib.timeout_add(POLL_MS, self._polled)
        if (wake := self.name.wake_at(now)) is not None and not self._wake:
            self._wake = GLib.timeout_add(max(1, round((wake - now) * 1000)), self._woken)
        self._frame()

    def _woken(self) -> bool:
        self._wake = 0
        self._look()
        return GLib.SOURCE_REMOVE

    def _polled(self) -> bool:
        if not self._shown(self.clock()):
            self._poll = 0
            self._look()
            return GLib.SOURCE_REMOVE
        if (src := self.source()) is not None:
            if src.stopped():
                self.name.stop(self.clock())
            elif self.name.kind == "order" and src.count() is not None:
                self.name.keep(self.clock())  # the order is still running
        self._frame()
        return GLib.SOURCE_CONTINUE

    def _ticked(self, _widget, _clock) -> bool:
        self._frame()
        if self._busy():
            return GLib.SOURCE_CONTINUE
        self._tick = 0
        if not self._shown(self.clock()):
            self._look()  # it faded out on this frame
        return GLib.SOURCE_REMOVE

    def _busy(self) -> bool:
        now, src = self.clock(), self.source()
        if src is not None and cursor.animating(src.glide(), src.pointed(), self.born, src.press(), now):
            return True
        return self.name.animating(now) or (self.follow.at is not None and self._target is not None
                                            and not self.follow.settled(self._target))

    _target: tag.Point | None = None

    def _gone(self) -> None:
        if (src := self.source()) is not None:
            src.placed(None)

    def _text(self) -> tuple[str, int | None]:
        src = self.source()
        count = src.count() if src is not None and self.name.kind == "order" else None
        return self.name.label, count

    def _hidden(self) -> None:
        for s in self.surfaces:
            s.set_visible(False)
        self.on, self._last = None, None
        self._gone()

    def _frame(self) -> None:
        """Bring the surface to where the cursor and the tag are now: one place, one size, one picture."""
        now = self.clock()
        src = self.source()
        if src is None or not self.surfaces:
            return self._hidden()
        pos, alpha = self._cursor(src, now)
        at = pos or src.at()
        if at is None:
            return self._hidden()
        surface = next((s for s in self.surfaces if s.holds(at)), self.on or self.surfaces[0])
        if surface is not self.on:
            if self._tick:
                self.on.canvas.remove_tick_callback(self._tick) if self.on else None
                self._tick = 0
            for s in self.surfaces:
                s.set_visible(s is surface)
            self.on = surface
            self.follow.reset()
        watch = src.watched()
        rects, painted = [], []
        if self.name.visible(now) and (placed := self._tag(src, at, watch, surface, now)):
            rect, paint = placed
            rects.append(rect)
            painted.append(paint)
        if pos is not None:
            press = src.press()
            ring = cursor.ripple(press, now) if watch is None and self.animated else None  # never over what an order reads
            scale = cursor.press_scale(press, now) if self.animated else 1.0
            rects.append(cursor.box(pos))
            painted.append(("cursor", round(pos[0], 1), round(pos[1], 1), round(alpha, 3), round(scale, 3),
                            ring and (ring[0], round(ring[1], 1), round(ring[2], 3))))
        if not rects:
            surface.set_visible(False)
            self._last = None
            src.placed(None)
            return
        box = _union(rects, surface.area)
        if not surface.get_visible():
            surface.set_visible(True)
        state = (box, *painted)
        if state != self._last:
            self._last = state
            surface.place(*box)
            src.placed(box)
            surface.draw = lambda cr: _paint(cr, box, painted)
            surface.canvas.queue_draw()
        if self._busy() and not self._tick:
            self._tick = surface.canvas.add_tick_callback(self._ticked)

    def _tag(self, src: TagSource, at: tag.Point, watch: tag.Watch | None, surface: TagSurface, now: float):
        """(rect, what to paint) for the tag, or None when it has no place (a docked tag with no room)."""
        label, count = self._text()
        w, h = render.tag_size(label, count)
        if watch is not None:  # a standing order is reading the screen: the tag sits outside what it reads
            placement = tag.dock(watch.region, (w, h), surface.area, src.avoid()) if watch.region else None
            if placement is None:
                return None
        else:
            placement = tag.place(at, (w, h), surface.area, src.avoid())
        if (watch is not None) != self._docked:
            self._docked = watch is not None
            self.follow.reset()  # no glide across the region on the way to the dock or back
        self._target = (placement.x, placement.y)
        animated = self.animated
        if animated and watch is None:  # docked: it jumps, because a glide would cross the region it keeps clear of
            x, y = self.follow.step(now, self._target)
        else:
            self.follow.at, self.follow.t = self._target, now
            x, y = self._target
        alpha, scale = (self.name.opacity(now), self.name.scale(now)) if animated else (1.0, 1.0)
        pad = render.TAG_SHADOW
        x, y = round(x), round(y)
        rect = (x - pad, y - pad, int(w) + 2 * pad, int(h) + 2 * pad)
        return rect, ("tag", x, y, label, self.name.kind, placement.corner, count, round(scale, 3), round(alpha, 3))


def _union(rects: list[tuple[float, float, float, float]], area: tuple[float, float, float, float]):
    """The whole-pixel box around `rects`, moved (not cut) to lie on the monitor `area` where it can."""
    x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
    x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
    w, h = min(int(x1 - x0 + 0.999), int(area[2])), min(int(y1 - y0 + 0.999), int(area[3]))
    x = max(area[0], min(int(x0 // 1), area[0] + area[2] - w))
    y = max(area[1], min(int(y0 // 1), area[1] + area[3] - h))
    return int(x), int(y), w, h


def _paint(cr, box, painted) -> None:
    """The tag, then the cursor over it, in screen logical pixels, onto a surface whose top-left corner is box's."""
    cr.translate(-box[0], -box[1])
    for item in painted:
        if item[0] == "tag":
            _, x, y, label, kind, corner, count, scale, alpha = item
            render.draw_tag(cr, label, kind, corner, (x, y), count, scale, alpha)
        else:
            _, x, y, alpha, scale, ring = item
            cursor.draw(cr, (x, y), alpha, scale, ring)


class HostSource:
    """The layer's eyes on a running Session: plain reads."""

    def __init__(self, session) -> None:
        self.session = session

    def at(self) -> tag.Point | None:
        return self.session.port.at

    def glide(self) -> Glide | None:
        return self.session.port.glide

    def pointed(self) -> float | None:
        return self.session.port.pointed_mono

    def press(self) -> tuple[float, tag.Point] | None:
        return self.session.port.press

    def stopped(self) -> bool:
        return self.session.authority.state.phase is Phase.STOPPED

    def count(self) -> int | None:
        order = self.session.reflex
        return order.actions if order is not None and order.ended is None else None

    def watched(self) -> tag.Watch | None:
        """While a standing order runs: the box it looks at, in screen pixels (None for the box when it has none, which
        means the whole screen). Nothing of ours may sit in it."""
        order = self.session.reflex
        if order is None or order.ended is not None:
            return None
        box, m = order.order.within, order.mapping
        if box is None:
            return tag.Watch(None)
        x, y, w, h = box
        sx, sy = m.width_pt / m.shot_w, m.height_pt / m.shot_h
        return tag.Watch((m.origin_x + x * sx, m.origin_y + y * sy, w * sx, h * sy))

    def placed(self, rect: tag.Rect | None) -> None:
        """Where the cursor and the tag are on screen now (with shadow and ripple room), None when hidden: the
        session's checks of whether an act changed the screen leave it out."""
        self.session.island.place("tag", rect)

    def avoid(self) -> tag.Rect | None:
        """Where the island may be until it settles, with its shadow: the tag never lands under it."""
        bound = self.session.island.now.bound
        return None if bound is None else (bound.x, bound.y, bound.w, bound.h)
