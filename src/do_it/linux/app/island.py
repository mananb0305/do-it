"""The island on screen: a fixed-size gtk4-layer-shell surface at the top centre, a drawn capsule that springs between
shapes inside it, and a per-frame input region that is exactly the capsule.

The only GTK file of the island. It holds the model (folds News), renders `look(model, now)`, and is the only writer
of the IslandBoard. It talks to the rest of the app only through a Look in, Intents out and the BoardPen, so it can
move to a process of its own along that line.

Surface (decided, not configurable):
- Layer OVERLAY, anchored TOP only (the compositor centres it), exclusive zone -1 (it starts at the screen's top edge,
  over the bar's band; the capsule itself sits motion.GAP below the band and only the capsule takes the pointer),
  KeyboardMode.NONE, namespace OVERLAY_CLASS ("do-it-overlay", which the user's layer rules match).
- Size fixed at motion.surface_size(screen) for the surface's whole life.
- Mapped on the first look that shows something; unmapped UNMAP_S after the capsule settles hidden. While unmapped the
  board says nothing is there.
- Input region = the drawn capsule (snapped), set in the frame it is drawn; empty when hidden.
- A Done, an error or a question whose words do not fit their one line (measured with the face's own Pango layout)
  grows into the expanded capsule (motion.capsule_for(shape, screen, lines)), where they wrap to model.MAX_LINES.
  The pointer on the island holds an ending (Hover); a click on an expanded Done or error dismisses it (Dismiss).
- No layer-shell: no view at all. The model still folds; the tray and the panel still show `look()`.

Frame work: a tick callback runs ONLY while a Morph is unsettled or a fade runs (closed form, a few float ops, a
queue_draw); none while still. The capsule is drawn with GSK nodes. The thinking dots and the "Checking" shimmer are
CSS animations; the mic bars redraw only when Voice news moves the level.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, replace
from typing import Callable, Sequence

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk, Pango, PangoCairo  # noqa: E402

from ...island import (Button, Dismiss, Face, Footprint, Hover, IslandBoard, IslandModel, Look, Shape, Tick,  # noqa: E402
                       look, next_wake, reduce)
from ...island.board import BoardPen  # noqa: E402
from ...island.model import HIDDEN, MAX_LINES, WRAPS, lines  # noqa: E402
from ...island.motion import (CARD_W, LINE_H, Capsule, Morph, Rect, Screen, capsule_for, fades,  # noqa: E402
                              surface_origin, surface_size)
from .state import CHECKS_OFF, OVERLAY_CLASS  # noqa: E402
from .widgets import named  # noqa: E402

log = logging.getLogger(__name__)

UNMAP_S = 2.0
FADE_SAME_SHAPE_S = 0.14
COUNTDOWN_MS = 100
BODY = "#0b0b0c"
RED = "#e5383b"
MARIGOLD = "#ffc23d"
GREEN = "#30d158"
WRAP_W = CARD_W - 21 - 16  # the expanded capsule's words: its width less the padding left and right (.card, .tall)

# `all: unset` on every node first, so the user's gtk.css has nothing to paint on or resize; this provider sits above
# the user's, so it wins on every property it names.
CSS = """
window.do-it-island, window.do-it-island * { all: unset; }
window.do-it-island .ff-face { padding: 0 5px 0 12px; }
window.do-it-island .ff-face.card { padding: 16px 16px 13px 21px; }
window.do-it-island .ff-face.tall { padding: 16px 16px 16px 21px; }
window.do-it-island .ff-title { color: #ffffff; font-family: Rubik, sans-serif; font-size: 17px; font-weight: 500; }
window.do-it-island .ff-detail { color: rgba(255, 255, 255, 0.62); font-family: Rubik, sans-serif; font-size: 16px; }
window.do-it-island .card .ff-title { font-size: 18px; }
window.do-it-island .card .ff-detail { color: rgba(255, 255, 255, 0.86); font-size: 17.5px; line-height: $LINE_Hpx; }
window.do-it-island .tall .ff-detail { color: rgba(255, 255, 255, 0.86); line-height: $LINE_Hpx; }
window.do-it-island .ff-num { color: rgba(255, 255, 255, 0.62); font-family: monospace; font-size: 15px;
                                 font-feature-settings: "tnum"; }
window.do-it-island .stopped .ff-title, window.do-it-island .stopped .ff-detail { color: #ffffff; }
window.do-it-island .stopped .ff-detail { color: rgba(255, 255, 255, 0.84); }
window.do-it-island .ff-checking { color: #ffd978; font-family: Rubik, sans-serif; font-size: 15.5px;
                                      animation: ff-shimmer 1.4s ease-in-out infinite; }
window.do-it-island .ff-dot { min-width: 7px; min-height: 7px; border-radius: 4px; background-color: #ffffff;
                                 animation: ff-hop 0.9s ease-in-out infinite; }
window.do-it-island .ff-dot.d2 { animation-delay: 0.12s; }
window.do-it-island .ff-dot.d3 { animation-delay: 0.24s; }
@keyframes ff-hop { 0% { opacity: 0.3; } 30% { opacity: 1; } 60% { opacity: 0.3; } 100% { opacity: 0.3; } }
@keyframes ff-shimmer { 0% { opacity: 0.55; } 50% { opacity: 1; } 100% { opacity: 0.55; } }
window.do-it-island .ff-checks { color: #ffd978; font-family: Rubik, sans-serif; font-size: 14px; font-weight: 500;
                                    padding: 1px 9px; border-radius: 10px;
                                    background-image: repeating-linear-gradient(135deg, #4d3d12 0px, #4d3d12 6.5px,
                                                                               #3f3210 6.5px, #3f3210 13px); }
window.do-it-island .ff-stop { min-width: 26px; min-height: 26px; border-radius: 999px; background-color: #2c2c2e; }
window.do-it-island .ff-stop:hover { background-color: #3a3a3c; }
window.do-it-island .ff-square { min-width: 10px; min-height: 10px; border-radius: 3px; background-color: #ff453a; }
window.do-it-island .stopped .ff-stop { background-color: rgba(0, 0, 0, 0.25); }
window.do-it-island .ff-btn { min-height: 39px; padding: 0 21px; border-radius: 20px; background-color: #2c2c2e;
                                 color: #ffffff; font-family: Rubik, sans-serif; font-size: 17px; font-weight: 500; }
window.do-it-island .ff-btn.small { min-height: 26px; padding: 0 12px; border-radius: 13px; font-size: 15px; }
window.do-it-island .ff-btn:hover { background-color: #3a3a3c; }
window.do-it-island .ff-btn.yes { background-color: #ffc23d; color: #241a00; }
window.do-it-island .ff-btn.yes:hover { background-color: #ffcd5c; }
window.do-it-island .ff-btn:disabled { opacity: 0.45; }
window.do-it-island .ff-btn:active, window.do-it-island .ff-stop:active { opacity: 0.8; }
""".replace("$LINE_H", f"{LINE_H:g}")  # pinned, so motion's heights for n lines are exact whatever the font


@dataclass(frozen=True)
class Intents:
    """What the island's buttons do. Commands out, never News in: an answer goes to Authority through the app."""
    stop: Callable[[], None]  # app.activate_action("stop") -> DoItApp.halt: interrupt first, as every Stop
    answer: Callable[[bool], None]  # DoItApp.answer_card: the card on the screen, after its own 0.4 s
    details: Callable[[], None]  # app.panel.present()


def _rgba(hex_: str, alpha: float = 1.0) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.red, c.green, c.blue = _rgb(hex_)
    c.alpha = alpha
    return c


def _mix(a: Gdk.RGBA, b: Gdk.RGBA, t: float) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.red, c.green, c.blue, c.alpha = (x + (y - x) * t for x, y in ((a.red, b.red), (a.green, b.green),
                                                                      (a.blue, b.blue), (a.alpha, b.alpha)))
    return c


def _rect(r: Rect) -> Graphene.Rect:
    return Graphene.Rect().init(r.x, r.y, r.w, r.h)


def layer_surface(ls, screen: Screen) -> Gtk.Window:
    """The island's own layer surface: OVERLAY, top centre from the screen's edge (the capsule sits below the bar),
    never the keyboard."""
    window = Gtk.Window(title=OVERLAY_CLASS, decorated=False, resizable=False, focusable=False, can_focus=False)
    ls.init_for_window(window)
    ls.set_namespace(window, OVERLAY_CLASS)
    ls.set_layer(window, ls.Layer.OVERLAY)
    ls.set_anchor(window, ls.Edge.TOP, True)
    ls.set_exclusive_zone(window, -1)
    ls.set_keyboard_mode(window, ls.KeyboardMode.NONE)
    monitors = Gdk.Display.get_default().get_monitors()
    for i in range(monitors.get_n_items()):
        if monitors.get_item(i).get_connector() == screen.name:
            ls.set_monitor(window, monitors.get_item(i))
    return window


# --------------------------------------------------------------------- faces
class _Bars(Gtk.DrawingArea):
    """The mic's level as five bars that lean with the voice, or Do It's own voice as five still ones. Redrawn only
    when the level moves (Voice news, at most ~20 a second)."""

    HEIGHTS = (0.45, 0.8, 1.0, 0.65, 0.35)

    def __init__(self, level: float | None, colour: str = MARIGOLD) -> None:
        super().__init__(content_width=26, content_height=21, valign=Gtk.Align.CENTER)
        self.colour, self.levels = _rgba(colour), [0.15] * 5
        self.set_level(level)
        self.set_draw_func(self._draw)

    def set_level(self, level: float | None) -> None:
        if level is None:
            self.levels = list(self.HEIGHTS)
        else:
            self.levels = self.levels[1:] + [max(0.12, min(1.0, level))]
        self.queue_draw()

    def _draw(self, _area, cr, w, h) -> None:
        cr.scale(w / 20, h / 16)  # drawn on the 20 x 16 grid the bars were designed on
        w, h = 20, 16
        cr.set_source_rgba(self.colour.red, self.colour.green, self.colour.blue, 1)
        cr.set_line_width(2.6)
        cr.set_line_cap(cairo.LineCap.ROUND)
        for i, v in enumerate(self.levels):
            x, half = 2 + i * 4, max(1.3, v * (h / 2 - 1.5))
            cr.move_to(x, h / 2 - half)
            cr.line_to(x, h / 2 + half)
        cr.stroke()


class _Badge(Gtk.DrawingArea):
    """The one glyph at the left of a face: arrow, check, square, ! or ?."""

    def __init__(self, face: Face) -> None:
        super().__init__(content_width=23, content_height=23, valign=Gtk.Align.CENTER)
        self.face = face
        self.set_draw_func(self._draw)

    def _draw(self, _area, cr, w, h) -> None:
        cr.scale(w / 18, h / 18)  # drawn on the 18 px grid the glyphs were designed on
        cx, cy = 9, 9
        match self.face:
            case Face.DONE:
                cr.set_source_rgba(*_rgb(GREEN), 1)
                cr.set_line_width(2.2)
                cr.set_line_cap(cairo.LineCap.ROUND)
                cr.move_to(cx - 5, cy + 0.5)
                cr.line_to(cx - 1.5, cy + 4)
                cr.line_to(cx + 5.5, cy - 4)
                cr.stroke()
            case Face.STOPPED:
                cr.set_source_rgba(1, 1, 1, 1)
                cr.rectangle(cx - 4.5, cy - 4.5, 9, 9)
                cr.fill()
            case Face.PAUSED:
                cr.set_source_rgba(1, 1, 1, 1)
                cr.rectangle(cx - 4.5, cy - 4.5, 3.5, 9)
                cr.rectangle(cx + 1, cy - 4.5, 3.5, 9)
                cr.fill()
            case Face.ERROR | Face.ASKING:
                cr.arc(cx, cy, 8.5, 0, math.tau)
                cr.set_source_rgba(*_rgb(RED if self.face is Face.ERROR else MARIGOLD), 1)
                cr.fill()
                cr.set_source_rgba(*((1, 1, 1) if self.face is Face.ERROR else _rgb("#241a00")), 1)
                layout = self.create_pango_layout("!" if self.face is Face.ERROR else "?")
                layout.set_font_description(Pango.FontDescription.from_string("Rubik Bold 11"))
                tw, th = layout.get_pixel_size()
                cr.move_to(cx - tw / 2, cy - th / 2)
                PangoCairo.show_layout(cr, layout)
            case _:  # acting, reviewing, order: the pointer's arrow, marigold
                cr.set_source_rgba(*_rgb(MARIGOLD), 1)
                for i, (x, y) in enumerate(((0, 0), (0, 12), (3.2, 9.2), (5.6, 14), (7.6, 13), (5.3, 8.4), (9.5, 8.4))):
                    (cr.move_to if i == 0 else cr.line_to)(cx - 4 + x, cy - 7 + y)
                cr.close_path()
                cr.fill()


def _rgb(hex_: str) -> tuple[float, float, float]:
    return tuple(int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _label(text: str, css: str, expand: bool = False, wrap: bool = False) -> Gtk.Label:
    """One ellipsized line; `wrap`: up to MAX_LINES wrapped at words (or anywhere in a long URL), the last ellipsized."""
    label = Gtk.Label(label=text, xalign=0, ellipsize=Pango.EllipsizeMode.END, single_line_mode=not wrap,
                      valign=Gtk.Align.CENTER, hexpand=expand)
    if wrap:
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_lines(MAX_LINES)
    if expand or wrap:
        label.set_max_width_chars(1)  # takes what is left and never asks for more: long text never widens anything
    label.add_css_class(css)
    return label


def _button(label: str, name: str, *css: str) -> Gtk.Button:
    b = Gtk.Button(label=label, valign=Gtk.Align.CENTER, focusable=False, focus_on_click=False, can_focus=False)
    for c in ("ff-btn", *css):
        b.add_css_class(c)
    named(b, name)
    return b


class _Face(Gtk.Box):
    """One look's content, laid out at its capsule's settled size: badge, title and one ellipsized line (never widens
    anything), n/m or a count in tabular figures, buttons. Buttons never take focus; Yes/No wake at look.live_from.
    `lines` > 0: the expanded layout, the words wrapped under the title (a pill's turns `tall`); a click on a tall face
    calls `dismiss`."""

    def __init__(self, shown: Look, intents: Intents, clock: Callable[[], float], lines: int = 0,
                 dismiss: Callable[[], None] = lambda: None) -> None:
        card, tall = shown.shape is Shape.CARD, shown.shape is Shape.PILL and lines > 0
        super().__init__(orientation=Gtk.Orientation.VERTICAL if card or tall else Gtk.Orientation.HORIZONTAL,
                         spacing=8 if card else 6 if tall else 10)
        self.look, self.clock, self.intents = shown, clock, intents
        self.add_css_class("ff-face")
        self.detail: Gtk.Label | None = None
        self.bars: _Bars | None = None
        self.num: Gtk.Label | None = None
        self.answers: list[Gtk.Button] = []
        self.stop_button: Gtk.Button | None = None
        self.countdown: Gtk.DrawingArea | None = None
        self._timers: list[int] = []
        if shown.face is Face.STOPPED:
            self.add_css_class("stopped")
        if card:
            self.add_css_class("card")
            self._card(shown, lines > 0)
        else:
            self._pill(shown, tall)
        if tall:
            self.add_css_class("tall")
            click = Gtk.GestureClick()  # the buttons claim their own presses, so only the rest of the face dismisses
            click.connect("released", lambda *_: dismiss())
            self.add_controller(click)
        self.connect("unrealize", lambda _w: self.stop_timers())

    # ---- layouts
    def _mark(self, shown: Look) -> Gtk.Widget:
        if shown.face is Face.THINKING:
            dots = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            for i in (1, 2, 3):
                dot = Gtk.Box()
                dot.add_css_class("ff-dot")
                dot.add_css_class(f"d{i}")
                dots.append(dot)
            return dots
        if shown.face in (Face.LISTENING, Face.DOT) or shown.face is Face.SPEAKING:
            self.bars = _Bars(shown.level if shown.face is not Face.SPEAKING else None,
                              MARIGOLD if shown.face is not Face.SPEAKING else "#ffffff")
            return self.bars
        return _Badge(shown.face)

    def _pill(self, shown: Look, tall: bool) -> None:
        """One row; `tall`: that row (its height pinned, motion.TALL_H counts on it) with the words wrapped under it."""
        row = Gtk.Box(spacing=10, height_request=26) if tall else self
        row.append(self._mark(shown))
        if shown.face is Face.DOT:
            self.set_halign(Gtk.Align.CENTER)
            self.remove_css_class("ff-face")
            return
        row.append(_label(shown.title, "ff-title", expand=tall))
        if not tall:
            self.detail = _label(shown.detail, "ff-detail", expand=True)
            if shown.face is Face.LISTENING:
                self.detail.set_ellipsize(Pango.EllipsizeMode.START)  # the words just said stay in sight
            row.append(self.detail)
        if shown.reviewing:
            row.append(_label("Checking", "ff-checking"))
        if shown.progress is not None or shown.count is not None:
            self.num = _label(self._number(shown), "ff-num")
            row.append(self.num)
        if shown.checks_off:
            row.append(_label(CHECKS_OFF, "ff-checks"))
        if Button.DETAILS in shown.buttons:
            details = _button("Details", "Open the panel for the whole message", "small")
            details.connect("clicked", lambda _b: self.intents.details())
            row.append(details)
        if Button.STOP in shown.buttons:
            row.append(self._stop())
        elif not tall:
            row.append(Gtk.Box(width_request=5))
        if tall:
            self.append(row)
            self.detail = _label(shown.detail, "ff-detail", wrap=True)
            self.append(self.detail)

    def _card(self, shown: Look, wrap: bool) -> None:
        head = Gtk.Box(spacing=10)
        head.append(_Badge(shown.face))
        head.append(_label(shown.title, "ff-title", expand=True))
        if shown.checks_off:
            head.append(_label(CHECKS_OFF, "ff-checks"))
        self.append(head)
        self.detail = _label(shown.detail, "ff-detail", wrap=wrap)
        self.append(self.detail)
        row = Gtk.Box(spacing=8, valign=Gtk.Align.END, vexpand=True)
        self.countdown = Gtk.DrawingArea(content_height=4, hexpand=True, valign=Gtk.Align.CENTER)
        self.countdown.set_draw_func(self._draw_countdown)
        row.append(self.countdown)
        for yes in (False, True):
            if Button.YES in shown.buttons and yes or Button.NO in shown.buttons and not yes:
                b = _button("Yes" if yes else "No", "Answer yes" if yes else "Answer no", *(("yes",) if yes else ()))
                b.connect("clicked", lambda _b, yes=yes: self.intents.answer(yes))
                self.answers.append(b)
                row.append(b)
        if Button.STOP in shown.buttons:
            row.append(self._stop())
        self.append(row)
        if shown.live_from is not None and (wait := shown.live_from - self.clock()) > 0:
            for b in self.answers:
                b.set_sensitive(False)  # a click meant for what was under the pointer a moment ago is not an answer
            self._waking = GLib.timeout_add(math.ceil(wait * 1000), self._wake)
            self._timers.append(self._waking)
        if shown.countdown:
            self._timers.append(GLib.timeout_add(COUNTDOWN_MS, self._tick_countdown))

    def _stop(self) -> Gtk.Button:
        stop = Gtk.Button(valign=Gtk.Align.CENTER, focusable=False, focus_on_click=False, can_focus=False)
        square = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        square.add_css_class("ff-square")
        stop.set_child(square)
        stop.add_css_class("ff-stop")
        named(stop, "Stop", "Stop. Esc twice also stops.")
        stop.connect("clicked", lambda _b: self.intents.stop())
        self.stop_button = stop
        return stop

    # ---- live parts
    @staticmethod
    def _number(shown: Look) -> str:
        if shown.count is not None:
            return f"· {shown.count}"
        n, m = shown.progress
        return f"{n}/{m}"

    def same_but_numbers(self, shown: Look) -> bool:
        """`shown` differs from this face only in what updates in place: the level, the count, n/m, and the words
        the user is saying."""
        keep = dict(level=None, count=None, progress=None)
        if shown.face is Face.LISTENING and self.detail is not None:
            keep["detail"] = ""
        was = replace(self.look, **keep)
        return replace(shown, **keep) == was and (shown.count is None) == (self.look.count is None) \
            and (shown.progress is None) == (self.look.progress is None)

    def update(self, shown: Look) -> None:
        """No fade: a counter that fades on every click flickers."""
        self.look = shown
        if self.num is not None:
            self.num.set_label(self._number(shown))
        if self.detail is not None and shown.face is Face.LISTENING:
            self.detail.set_label(shown.detail)
        if self.bars is not None and shown.face is not Face.SPEAKING:
            self.bars.set_level(shown.level)

    def _wake(self) -> bool:
        for b in self.answers:
            b.set_sensitive(True)
        self._timers.remove(self._waking)
        return GLib.SOURCE_REMOVE

    def _tick_countdown(self) -> bool:
        if self.countdown is not None:
            self.countdown.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _draw_countdown(self, _area, cr, w, h) -> None:
        if not self.look.countdown:
            return
        shown, deadline = self.look.countdown
        left = max(0.0, min(1.0, (deadline - self.clock()) / max(0.001, deadline - shown)))
        cr.set_source_rgba(1, 1, 1, 0.14)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.set_source_rgba(*_rgb(MARIGOLD), 1)
        cr.rectangle(0, 0, w * left, h)
        cr.fill()

    def stop_timers(self) -> None:
        for t in self._timers:
            GLib.source_remove(t)
        self._timers.clear()


# --------------------------------------------------------------------- canvas
class _Canvas(Gtk.Widget):
    """The whole surface: draws the capsule with GSK nodes and the faces inside its rounded clip."""

    def __init__(self, view: "_View") -> None:
        super().__init__()
        self.view = view

    def do_measure(self, orientation, for_size):
        w, h = self.view.size
        n = w if orientation == Gtk.Orientation.HORIZONTAL else h
        return n, n, -1, -1

    def do_size_allocate(self, width, height, baseline) -> None:
        for face in self.view.faces():
            r = face.rect
            face.measure(Gtk.Orientation.HORIZONTAL, -1)
            face.measure(Gtk.Orientation.VERTICAL, round(r.w))
            face.allocate(round(r.w), round(r.h), -1, Gsk.Transform().translate(Graphene.Point().init(r.x, r.y)))

    def do_snapshot(self, s) -> None:
        v = self.view
        c = v.drawn
        if c is None or c.alpha < 0.005:
            return
        rect = _rect(v.local(c.rect))
        rr = Gsk.RoundedRect()
        rr.init_from_rect(rect, c.radius)
        s.push_opacity(c.alpha)
        s.append_outset_shadow(rr, _rgba("#000000", 0.45), 0, 2, 0, 9)
        s.push_rounded_clip(rr)
        s.append_color(v.fill(), rect)
        for face, alpha in v.alphas():
            if alpha > 0.005:
                s.push_opacity(alpha)
                self.snapshot_child(face, s)
                s.pop()
        s.pop()
        s.pop()


# --------------------------------------------------------------------- view
class _View:
    """Surface + canvas + the two faces (going and coming). Private: nothing outside this file draws the island or
    writes the board."""

    def __init__(self, make_surface: Callable[[Screen], Gtk.Window], pen: BoardPen, screen: Screen,
                 clock: Callable[[], float], intents: Intents) -> None:
        self.make_surface, self.pen, self.clock, self.intents = make_surface, pen, clock, intents
        self.window: Gtk.Window | None = None
        self.canvas: _Canvas | None = None
        self.look = HIDDEN
        self.old: _Face | None = None
        self.new: _Face | None = None
        self.fade: tuple[float, bool] = (0.0, True)  # (t0, by the morph's progress) of the cross-fade running now
        self.hovered = False
        self.tick = 0
        self.unmap = 0
        self.region: Rect | None = None
        self.published: Footprint | None = None
        self.tell: Callable[[object], None] = lambda item: None  # the Island folds what the view saw (Hover, Dismiss)
        self.place(screen)

    # ---- geometry (local = surface coordinates)
    def place(self, screen: Screen) -> None:
        self.screen = screen
        self.size = surface_size(screen)
        self.origin = surface_origin(screen)
        self.target = capsule_for(self.look.shape, screen)
        self.morph = Morph.still(self.target, self.clock())
        self.drawn: Capsule | None = None

    def local(self, r: Rect) -> Rect:
        return Rect(r.x - self.origin[0], r.y - self.origin[1], r.w, r.h)

    def faces(self) -> list[_Face]:
        return [f for f in (self.old, self.new) if f is not None]

    def alphas(self) -> list[tuple[_Face, float]]:
        out, inn = self._fades(self.clock())
        return [(f, a) for f, a in ((self.old, out), (self.new, inn)) if f is not None]

    def fill(self) -> Gdk.RGBA:
        """The body's colour: red while it says Stopped, black otherwise; blended as the faces cross."""
        def colour(face: _Face | None) -> Gdk.RGBA:
            return _rgba(RED if face is not None and face.look.face is Face.STOPPED else BODY)

        return _mix(colour(self.old), colour(self.new), self._fades(self.clock())[1] if self.old is not None else 1.0)

    def _fades(self, now: float) -> tuple[float, float]:
        t0, morphing = self.fade
        if not self._animated():
            return 0.0, 1.0
        p = self.morph.progress(now) if morphing else (now - t0) / FADE_SAME_SHAPE_S
        return fades(p)

    def _animated(self) -> bool:
        return bool(Gtk.Settings.get_default().get_property("gtk-enable-animations"))

    # ---- what it shows
    def show(self, shown: Look, now: float) -> None:
        """A new look. Capsule changed (shape, or words that need the expanded one) -> morph toward it; the new face is
        laid out at the TARGET size at once (its text never reflows: the capsule's clip reveals it) and cross-faded by
        the morph's progress. Same capsule, new words -> swap faces with a FADE_SAME_SHAPE_S fade. Same words ->
        update numbers and level in place."""
        before, self.look = self.look, shown
        if self.new is not None and before.shape is shown.shape and self.new.same_but_numbers(shown):
            self.new.update(shown)
            return
        if shown.face is not Face.HIDDEN:
            self._map()
        if self.window is None:
            return
        self._drop(self.old)
        self.old, self.new = self.new, None
        if self.old is not None:
            self.old.set_can_target(False)
        target = capsule_for(shown.shape, self.screen)
        if shown.face is not Face.HIDDEN:
            self.new, target = self._face(shown)
        if target != self.target:
            self.target = target
            self.morph = self.morph.toward(target, now, not self._animated())
            self.fade = (now, True)
        else:
            self.fade = (now, False)
        self.canvas.queue_allocate()
        self._run()

    def _face(self, shown: Look) -> tuple[_Face, Capsule]:
        """The face for `shown` and its capsule: compact, unless its words do not fit the compact face's one line (its
        own Pango layout says, so any script and any URL measure true); then expanded, sized to the lines they take."""
        face = self._place(_Face(shown, self.intents, self.clock), capsule_for(shown.shape, self.screen))
        if shown.face not in WRAPS or face.detail is None:
            return face, capsule_for(shown.shape, self.screen)
        w, h = round(face.rect.w), round(face.rect.h)
        face.measure(Gtk.Orientation.HORIZONTAL, -1)
        face.measure(Gtk.Orientation.VERTICAL, w)
        face.allocate(w, h, -1, None)  # now the label has the width the compact face really gives it
        label = face.detail

        def measure(text: str, width: float) -> int:
            layout = label.create_pango_layout(text)  # the label's own font, from the CSS
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            layout.set_width(round(max(1.0, width) * Pango.SCALE))
            return layout.get_line_count()

        n = lines(shown, label.get_width(), WRAP_W, measure)
        if not n:
            return face, capsule_for(shown.shape, self.screen)
        self._drop(face)
        target = capsule_for(shown.shape, self.screen, n)
        return self._place(_Face(shown, self.intents, self.clock, n, lambda: self.tell(Dismiss())), target), target

    def _place(self, face: _Face, capsule: Capsule) -> _Face:
        face.rect = self.local(capsule.rect)
        face.set_parent(self.canvas)
        return face

    def _drop(self, face: _Face | None) -> None:
        if face is not None:
            face.stop_timers()
            face.unparent()

    # ---- the surface
    def _map(self) -> None:
        if self.unmap:
            GLib.source_remove(self.unmap)
            self.unmap = 0
        if self.window is None:
            self.window = self.make_surface(self.screen)
            self.window.set_focusable(False)
            self.window.set_can_focus(False)
            self.window.add_css_class("do-it-island")
            self.window.set_default_size(*self.size)
            self.window.set_size_request(*self.size)
            self.canvas = _Canvas(self)
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda *_: self._hover(True))
            hover.connect("leave", lambda *_: self._hover(False))
            self.canvas.add_controller(hover)
            self.window.set_child(self.canvas)
            self.window.connect("realize", lambda _w: self._input(None))
        if not self.window.get_visible():
            self.window.set_visible(True)  # not present(): that asks the compositor for focus

    def _unmapped(self) -> bool:
        self.unmap = 0
        if self.look.face is Face.HIDDEN and self.window is not None:
            self.window.set_visible(False)
            self.drawn = None
            if self.hovered:
                self._hover(False)  # no surface, no pointer on it: an ending to come must not wait for a leave
            self._publish(self.clock(), force=True)
        return GLib.SOURCE_REMOVE

    def _hover(self, inside: bool) -> None:
        self.hovered = inside
        self._publish(self.clock())
        self.tell(Hover(inside))

    # ---- frames
    def _run(self) -> None:
        if not self.tick and self.canvas is not None:
            self.tick = self.canvas.add_tick_callback(self._tick)
        self._frame(self.clock())

    def _tick(self, _widget, _frame_clock) -> bool:
        if self._frame(self.clock()):
            return GLib.SOURCE_CONTINUE
        self.tick = 0
        return GLib.SOURCE_REMOVE

    def _frame(self, now: float) -> bool:
        """One frame: the capsule now, its input region and the board. True while anything still moves."""
        c = self.morph.at(now)
        self.drawn = c if c.alpha > 0.005 else None
        self._input(self.drawn)
        self._publish(now)
        if self.canvas is not None:
            self.canvas.queue_draw()
        fading = self._fades(now) != (0.0, 1.0)
        moving = not self.morph.settled(now) or fading
        if not moving:
            if self.old is not None:
                self._drop(self.old)
                self.old = None
            if self.look.face is Face.HIDDEN and not self.unmap:
                self.unmap = GLib.timeout_add(round(UNMAP_S * 1000), self._unmapped)
        return moving

    def _input(self, c: Capsule | None) -> None:
        """Only the capsule takes the pointer: the rest of the surface is shadow, and what is under it is not ours."""
        region = self.local(c.rect).snapped_out() if c is not None else None
        if self.window is None or (region == self.region and c is not None):
            return
        surface = self.window.get_surface()
        if surface is None:
            return
        self.region = region
        rects = [] if region is None else [cairo.RectangleInt(round(region.x), round(region.y), round(region.w),
                                                              round(region.h))]
        surface.set_input_region(cairo.Region(rects))

    def _publish(self, now: float, force: bool = False) -> None:
        mapped = self.window is not None and self.window.get_visible()
        drawn = self.drawn.rect.snapped_out() if self.drawn is not None and mapped else None
        bound = self.morph.bound(now) if mapped else None
        fp = Footprint(now, drawn, bound, self.hovered and drawn is not None)
        was = self.published
        if force or was is None or (was.drawn, was.bound, was.hovered) != (fp.drawn, fp.bound, fp.hovered):
            self.published = fp
            self.pen.publish(fp)

    def close(self) -> None:
        for f in self.faces():
            self._drop(f)
        self.old = self.new = None
        if self.window is not None:
            self.window.destroy()
            self.window = None


# --------------------------------------------------------------------- island
class Island:
    """The one island object DoItApp holds.

        island = Island(layer_shell(), Intents(...), screen=lambda: ...)
        island.on_look = lambda look: (panel.show(look), tray.set_status(look.title))
        session.island = island.board                      # via Host, like session.ink
        island.fold([(at, news), ...])                     # GTK thread, from DoItApp._drain
    """

    def __init__(self, layer_shell, intents: Intents, screen: Callable[[], Screen | None],
                 clock: Callable[[], float] = time.monotonic,
                 surface_factory: Callable[[Screen], Gtk.Window] | None = None) -> None:
        """`surface_factory`: tests and stills on Broadway (no layer-shell) pass a plain Gtk.Window maker."""
        self.on_look: Callable[[Look], None] = lambda shown: None
        self.clock, self._screen = clock, screen
        self._board, pen = IslandBoard.open()
        self._model = IslandModel()
        self._look = HIDDEN
        self._wake = 0
        make = surface_factory or ((lambda s: layer_surface(layer_shell, s)) if layer_shell else None)
        where = screen() if make else None
        self._view = _View(make, pen, where, clock, intents) if make and where else None
        if self._view is not None:
            self._view.tell = lambda item: self.fold([(self.clock(), item)])
        if make and where:
            css = Gtk.CssProvider()
            css.load_from_string(CSS)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        elif layer_shell is None and surface_factory is None:
            log.warning("gtk4-layer-shell is not available, so the island is off; the tray and the panel still show "
                        "what Do It is doing")

    @property
    def board(self) -> IslandBoard:
        return self._board

    @property
    def model(self) -> IslandModel:
        return self._model

    @property
    def look(self) -> Look:
        return self._look

    @property
    def window(self) -> Gtk.Window | None:
        return self._view.window if self._view else None

    def fold(self, batch: Sequence[tuple[float, object]]) -> Look:
        """Fold every item in order, then render ONCE: look(model, now) -> the view and on_look, and re-arm the one
        wake timer at next_wake(model, now). Many items per main-loop turn cost one render."""
        for at, n in batch:
            self._model = reduce(self._model, n, at)
        now = self.clock()
        shown = look(self._model, now)
        if shown != self._look:
            self._look = shown
            if self._view is not None:
                self._view.show(shown, now)
            self.on_look(shown)
        self._arm(next_wake(self._model, now), now)
        return shown

    def _arm(self, at: float | None, now: float) -> None:
        if self._wake:
            GLib.source_remove(self._wake)
            self._wake = 0
        if at is not None:
            self._wake = GLib.timeout_add(max(1, math.ceil((at - now) * 1000)), self._woke)

    def _woke(self) -> bool:
        self._wake = 0
        self.fold([(self.clock(), Tick())])
        return GLib.SOURCE_REMOVE

    def moved(self) -> None:
        """Monitors changed (hotplug, scale, the bar's band): re-make the surface at the new fixed size."""
        if self._view is None or (where := self._screen()) is None or where == self._view.screen:
            return
        view = self._view
        view.close()
        view.place(where)
        view.look = HIDDEN
        view.show(self._look, self.clock())

    def close(self) -> None:
        if self._wake:
            GLib.source_remove(self._wake)
            self._wake = 0
        if self._view is not None:
            self._view.close()
