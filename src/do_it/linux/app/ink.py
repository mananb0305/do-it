"""Hyprland skips a layer surface whose input region is empty when it looks for what a click hits, and
never gives the keyboard to one with no keyboard interactivity (scripts/hypr_source_probe.py checks both in
Hyprland's source).

gtk4-layer-shell works only when it is loaded before libwayland-client: import this module before anything
imports Gtk.

Only the Yes and No buttons of a question take clicks: while one is up the surface's input region is those two
rectangles, and it is empty again the moment the question goes.

Without layer-shell there is no ink. An ordinary window would take focus and clicks from when Hyprland maps
it until it could be marked no_focus: Hyprland lists a window, and so lets its properties be set, only once
it is mapped (`clients` skips unmapped windows, src/ipc/s1/Commands.cpp).

The ink covers whole monitors, so its windows are mapped only while something is drawn. They are hidden, not
destroyed, so the next drawing finds the same size and the same GdkSurface with its empty input region.
"""
from __future__ import annotations

import contextlib
import ctypes
import logging
import math
import time
from typing import Callable

from ..gpu import use_display_gpu

use_display_gpu()
with contextlib.suppress(OSError):
    ctypes.CDLL("libgtk4-layer-shell.so.0")

import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_foreign("cairo")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from ... import ink  # noqa: E402
from ...ink import INK_CLASS, Scene, Views, render  # noqa: E402

log = logging.getLogger(__name__)


def layer_shell():
    """The Gtk4LayerShell module when layer surfaces work in this process, else None."""
    try:
        gi.require_version("GdkWayland", "4.0")
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import GdkWayland, Gtk4LayerShell
    except (ValueError, ImportError):
        return None
    if not isinstance(Gdk.Display.get_default(), GdkWayland.WaylandDisplay):
        return None
    return Gtk4LayerShell if Gtk4LayerShell.is_supported() else None


def make_layer(window: Gtk.Window, monitor: Gdk.Monitor, ls) -> None:
    """Exclusive zone -1: drawn over bars instead of laid out beside them."""
    ls.init_for_window(window)
    ls.set_namespace(window, INK_CLASS)
    ls.set_layer(window, ls.Layer.OVERLAY)
    ls.set_monitor(window, monitor)
    for edge in (ls.Edge.TOP, ls.Edge.BOTTOM, ls.Edge.LEFT, ls.Edge.RIGHT):
        ls.set_anchor(window, edge, True)
    ls.set_exclusive_zone(window, -1)
    ls.set_keyboard_mode(window, ls.KeyboardMode.NONE)


def _area(monitor: Gdk.Monitor) -> tuple[float, float, float, float]:
    g = monitor.get_geometry()
    return float(g.x), float(g.y), float(g.width), float(g.height)


class InkSurface(Gtk.Window):
    def __init__(self, layer: "InkLayer", monitor: Gdk.Monitor, ls) -> None:
        super().__init__(title=INK_CLASS, decorated=False, focusable=False, can_target=False)
        self.layer, self.area = layer, _area(monitor)
        self.add_css_class(INK_CLASS)
        self.canvas = Gtk.DrawingArea(can_target=False)
        self.canvas.set_draw_func(self._draw)
        self.set_child(self.canvas)
        make_layer(self, monitor, ls)
        self.buttons: dict[bool, render.Rect] = {}
        self.connect("realize", lambda window: window.apply_buttons())
        self.connect("unmap", lambda _window: self._stop())
        click = Gtk.GestureClick(button=1)
        click.connect("released", lambda _gesture, _n, x, y: self.layer.clicked(self.buttons, x, y))
        self.canvas.add_controller(click)
        self._tick = 0

    def take_clicks(self, buttons: dict[bool, render.Rect]) -> None:
        """`buttons`: answer -> rectangle in this surface's own pixels. Empty: nothing takes a click."""
        self.buttons = buttons
        self.set_can_target(bool(buttons))
        self.canvas.set_can_target(bool(buttons))
        self.apply_buttons()

    def apply_buttons(self) -> None:
        if surface := self.get_surface():
            surface.set_input_region(cairo.Region([cairo.RectangleInt(*(round(v) for v in box))
                                                   for box in self.buttons.values()]))

    @property
    def ticking(self) -> bool:
        return bool(self._tick)

    def animate(self) -> None:
        if not self._tick:
            self._tick = self.canvas.add_tick_callback(self._frame)

    def _stop(self) -> None:
        if self._tick:
            self.canvas.remove_tick_callback(self._tick)
            self._tick = 0

    def _frame(self, _widget, _clock) -> bool:
        self.canvas.queue_draw()
        now = self.layer.clock()
        if ink.next_frame(self.layer.scene, self.layer.views, now) == now:
            return GLib.SOURCE_CONTINUE
        self._tick = 0
        self.layer.refresh()
        return GLib.SOURCE_REMOVE

    def _draw(self, _area, cr, _w, _h) -> None:
        render.draw(cr, self.layer.scene, self.layer.views, self.layer.clock(), self.area)


class InkLayer:
    """The app's ink.Canvas."""

    def __init__(self, ls, clock: Callable[[], float] = time.monotonic) -> None:
        """`ls`: layer_shell(). `clock`: the one ink.Ink uses."""
        self.ls, self.clock = ls, clock
        self.on_answer: Callable[[int, bool], None] = lambda ticket, yes: None
        self.on_question: Callable[[object], None] = lambda bubble: None  # the card now up, or None
        self.stops: Callable[[], int | None] = lambda: None  # how many times speech was stopped, when a card is made
        self.shown_since: int | None = None  # that, for the card on_question is told of
        self.scene, self.views = Scene(), Views()
        self.surfaces: list[InkSurface] = []
        self.wake_at: float | None = None
        self._wake = 0
        css = Gtk.CssProvider()
        css.load_from_string(f"window.{INK_CLASS}, window.{INK_CLASS} * {{ all: unset; }}")
        display = Gdk.Display.get_default()
        above_the_users_gtk_css = Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
        Gtk.StyleContext.add_provider_for_display(display, css, above_the_users_gtk_css)
        self.monitors = display.get_monitors()
        self.monitors.connect("items-changed", lambda *_: self.rebuild())
        self.rebuild()

    @property
    def mode(self) -> str:
        return "layer-shell" if self.ls else "off"

    @property
    def answers(self) -> bool:
        return bool(self.surfaces)

    def rebuild(self) -> None:
        for s in self.surfaces:
            s.destroy()
        self.surfaces = []
        if self.ls is None:
            log.warning("gtk4-layer-shell is not available, so the ink is off")
            return
        for i in range(self.monitors.get_n_items()):
            self.surfaces.append(InkSurface(self, self.monitors.get_item(i), self.ls))
            self.surfaces[-1].take_clicks(self._buttons(self.surfaces[-1].area))
        self.refresh()

    @property
    def ticking(self) -> bool:
        return any(s.ticking for s in self.surfaces)

    def refresh(self) -> None:
        if self._wake:
            GLib.source_remove(self._wake)
        self._wake, self.wake_at = 0, None
        now = self.clock()
        drawn = ink.anything_drawn(self.scene, self.views, now)
        for s in self.surfaces:
            s.set_visible(drawn)
        at = ink.next_frame(self.scene, self.views, now)
        if at is None:
            return
        if at <= now:
            for s in self.surfaces:
                s.animate()
            return
        self.wake_at = at
        self._wake = GLib.timeout_add(math.ceil((at - now) * 1000), self._woken)

    def _woken(self) -> bool:
        self._wake = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def show(self, scene: Scene, views: Views) -> None:
        """Any thread."""
        GLib.idle_add(self._show, scene, views, self.stops(), priority=GLib.PRIORITY_DEFAULT)

    def clicked(self, buttons: dict[bool, render.Rect], x: float, y: float) -> None:
        bubble = self.views.bubble
        if bubble is None or not bubble.takes_clicks(self.clock()):
            return
        for answer, (bx, by, bw, bh) in buttons.items():
            if bx <= x < bx + bw and by <= y < by + bh:
                self.on_answer(bubble.ticket, answer)

    def _buttons(self, area) -> dict[bool, render.Rect]:
        bubble = self.views.bubble
        if not (bubble and bubble.answerable and render.holds(area, bubble.anchor)):
            return {}
        lay = render.bubble_layout(bubble, area)
        return {answer: (box[0] - area[0], box[1] - area[1], box[2], box[3])
                for answer, box in ((True, lay.yes), (False, lay.no))}

    def _show(self, scene: Scene, views: Views, stops: int | None = None) -> bool:
        self.scene, self.views, self.shown_since = scene, views, stops
        self.on_question(views.bubble)
        for s in self.surfaces:
            s.take_clicks(self._buttons(s.area))
            s.canvas.queue_draw()
        self.refresh()
        return GLib.SOURCE_REMOVE
