"""The phone's name over its mirror: a small glass pill ("Alex's S26 Ultra") in the band the mirror leaves above it.

Hyprland draws no title bars and the mirror is a borderless scrcpy, so the window's title shows nowhere; the app draws
it. One small layer surface per monitor, as big as the band (the mirror's width by NAME_H), shown on the monitor the
band is on and moved by its margins. It takes no input (its input region is empty) and no keyboard, and says where it
is (IslandBoard.place), so a check of the screen leaves it out; Session.frame_mask paints the band out of laptop frames
with the mirror.

It follows the mirror by polling Phone.mirror_label every POLL_MS on the GTK thread: attribute reads while no mirror
runs, one Hyprland read while one does. So it shows only while the mirror is on screen, follows a move by the user,
and goes on `mirror off`, when the user quits scrcpy, and at unlink.

Its glass is the island's (Glass: light or dark as the island is now, its frosty tint, since nothing blurs behind the
pill), so it changes with the island. Import `.ink` first (it loads gtk4-layer-shell before GTK)."""
from __future__ import annotations

import logging
import math
from typing import Callable, Protocol

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from ...ink import INK_CLASS  # noqa: E402
from ...ink.render import rgb  # noqa: E402
from .ink import _area  # noqa: E402
from .island import LIGHT, Glass  # noqa: E402

log = logging.getLogger(__name__)

POLL_MS = 250  # how often it looks where the mirror is
FONT, FONT_PX = "Rubik, Sans", 13.0
PAD_X, GLYPH_W, GLYPH_GAP = 12.0, 8.0, 7.0  # inside the pill: the edges, the phone glyph and the space after it

Rect = tuple[float, float, float, float]


class NameSource(Protocol):
    def label(self) -> tuple[str, Rect] | None: ...

    def placed(self, rect: Rect | None) -> None: ...


def _layout(cr, name: str, width: float):
    layout = PangoCairo.create_layout(cr)
    font = Pango.FontDescription.from_string(FONT)
    font.set_absolute_size(FONT_PX * Pango.SCALE)
    font.set_weight(Pango.Weight.MEDIUM)
    layout.set_font_description(font)
    layout.set_ellipsize(Pango.EllipsizeMode.END)
    layout.set_width(max(1, int(width * Pango.SCALE)))
    layout.set_text(name, -1)
    return layout


def _rounded(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _words_w(width: float) -> float:
    return width - 2 * PAD_X - GLYPH_W - GLYPH_GAP


def pill_width(name: str, width: float) -> float:
    """The pill's width for `name` in a band `width` wide: as wide as the name, never wider than the band."""
    cr = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
    words = _layout(cr, name, _words_w(width)).get_pixel_extents()[1].width
    return min(width, 2 * PAD_X + GLYPH_W + GLYPH_GAP + words)


def draw(cr, name: str, width: float, height: float, glass: Glass = LIGHT) -> None:
    """The pill in `glass`, centred in a band of `width` x `height` whose top-left corner is the origin."""
    w = pill_width(name, width)
    x = (width - w) / 2
    _rounded(cr, x + 0.5, 0.5, w - 1, height - 1, (height - 1) / 2)
    top, bottom = glass.solo  # the island's tint, denser at the top where the light falls
    fill = cairo.LinearGradient(0, 0, 0, height)
    fill.add_color_stop_rgba(0, *rgb(glass.tint), top)
    fill.add_color_stop_rgba(1, *rgb(glass.tint), bottom)
    cr.set_source(fill)
    cr.fill_preserve()
    cr.set_source_rgba(0, 0, 0, glass.edge)
    cr.set_line_width(1)
    cr.stroke()
    _rounded(cr, x + 1.5, 1.5, w - 3, height - 3, (height - 3) / 2)
    cr.set_source_rgba(1, 1, 1, glass.rim[1])
    cr.stroke()
    ink = rgb(glass.text)
    gx, gh = x + PAD_X, 13.0
    gy = (height - gh) / 2
    _rounded(cr, gx + 0.75, gy + 0.75, GLYPH_W - 1.5, gh - 1.5, 2.0)  # a phone: its outline and its speaker
    cr.set_source_rgba(*ink, 0.85)
    cr.set_line_width(1.5)
    cr.stroke()
    cr.rectangle(gx + GLYPH_W / 2 - 1.25, gy + 2.25, 2.5, 1.0)
    cr.fill()
    layout = _layout(cr, name, _words_w(width))
    th = layout.get_pixel_extents()[1].height
    cr.move_to(gx + GLYPH_W + GLYPH_GAP, (height - th) / 2)
    cr.set_source_rgba(*ink, 1)
    PangoCairo.show_layout(cr, layout)


class NameSurface(Gtk.Window):
    def __init__(self, monitor: Gdk.Monitor, ls) -> None:
        super().__init__(title=INK_CLASS, decorated=False, focusable=False, can_target=False)
        self.ls, self.area = ls, _area(monitor)
        self.add_css_class(INK_CLASS)
        self.canvas = Gtk.DrawingArea(can_target=False)
        self.set_child(self.canvas)
        self.name, self.glass = "", LIGHT
        self.canvas.set_draw_func(lambda _a, cr, w, h: draw(cr, self.name, w, h, self.glass))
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

    def holds(self, band: Rect) -> bool:
        x, y, w, h = self.area
        cx, cy = band[0] + band[2] / 2, band[1] + band[3] / 2
        return x <= cx < x + w and y <= cy < y + h

    def put(self, name: str, band: Rect, glass: Glass) -> None:
        left, top = round(band[0] - self.area[0]), round(band[1] - self.area[1])
        if (left, top) != self.margins:
            self.margins = (left, top)
            self.ls.set_margin(self, self.ls.Edge.LEFT, left)
            self.ls.set_margin(self, self.ls.Edge.TOP, top)
        w, h = round(band[2]), round(band[3])
        if (self.canvas.get_content_width(), self.canvas.get_content_height()) != (w, h):
            self.canvas.set_content_width(w)
            self.canvas.set_content_height(h)
            self.set_default_size(w, h)
        if (name, glass) != (self.name, self.glass):
            self.name, self.glass = name, glass
            self.canvas.queue_draw()
        self.set_visible(True)


class PhoneNameLayer:
    """`ls`: layer_shell(), or None for no name. `source()`: what it reads, or None before the brains exist. `glass()`:
    the glass the island wears."""

    def __init__(self, ls, source: Callable[[], NameSource | None], glass: Callable[[], Glass] = lambda: LIGHT) -> None:
        self.ls, self.source, self.glass = ls, source, glass
        self.surfaces: list[NameSurface] = []
        self._shown: tuple[str, Rect, Glass] | None = None
        self._poll = 0
        if ls is None:
            return
        self.monitors = Gdk.Display.get_default().get_monitors()
        self.monitors.connect("items-changed", lambda *_: self.rebuild())
        self.rebuild()
        self._poll = GLib.timeout_add(POLL_MS, self._polled)

    def rebuild(self) -> None:
        for s in self.surfaces:
            s.destroy()
        self.surfaces = [NameSurface(self.monitors.get_item(i), self.ls) for i in range(self.monitors.get_n_items())]
        self._shown = None
        self._polled()

    def _polled(self) -> bool:
        src = self.source()
        try:
            now = (*found, self.glass()) if src is not None and (found := src.label()) is not None else None
        except Exception as exc:  # Hyprland went away: no mirror to name
            log.debug("the phone's name: %s", exc)
            now = None
        if now != self._shown:
            self._shown = now
            on = next((s for s in self.surfaces if now is not None and s.holds(now[1])), None)
            for s in self.surfaces:
                if s is on:
                    s.put(*now)
                else:
                    s.set_visible(False)
            if src is not None:
                src.placed(now[1] if on is not None else None)
        return GLib.SOURCE_CONTINUE

    def close(self) -> None:
        if self._poll:
            GLib.source_remove(self._poll)
            self._poll = 0
        for s in self.surfaces:
            s.destroy()
        self.surfaces = []


class HostSource:
    """The name's eyes on a running Session."""

    def __init__(self, session) -> None:
        self.session = session

    def label(self) -> tuple[str, Rect] | None:
        phone = self.session.phone
        return phone.mirror_label() if phone is not None else None

    def placed(self, rect: Rect | None) -> None:
        self.session.island.place("phone-name", rect)
