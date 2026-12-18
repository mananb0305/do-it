"""The island on screen: a fixed-size gtk4-layer-shell surface at the bottom centre, a drawn capsule of see-through
glass that springs between shapes inside it, and a per-frame input region (and blur region) that is exactly the capsule.

The only GTK file of the island. It holds the model (folds News), renders `look(model, now)`, and is the only writer
of the IslandBoard. It talks to the rest of the app only through a Look in, Intents out and the BoardPen, so it can
move to a process of its own along that line.

Surface (decided, not configurable):
- Layer OVERLAY, anchored BOTTOM only (the compositor centres it), exclusive zone -1 (it reaches down to the screen's
  bottom edge, over a dock; the capsule itself sits motion.GAP above the dock, or motion.EDGE_GAP above the edge, and
  only the capsule takes the pointer), KeyboardMode.NONE, namespace OVERLAY_CLASS ("do-it-overlay").
- Size fixed at motion.surface_size(screen) for the surface's whole life. The screen (with its dock) is read again on
  a monitor change and whenever the island comes up from hidden; a different one re-makes the surface.
- Mapped on the first look that shows something; unmapped UNMAP_S after the capsule settles hidden. While unmapped the
  board says nothing is there.
- Input region = the drawn capsule (snapped), set in the frame it is drawn; empty when hidden.
- Glass: the compositor blurs what is behind exactly the capsule. GTK (4.24+) speaks ext-background-effect-v1 itself:
  it gives every surface an effect object and sets its blur region from the widgets whose CSS has `backdrop-filter`,
  rounded by their border-radius. So the canvas holds one such widget, allocated to the drawn capsule each frame and
  snapshotted outside any opacity (under one, GTK sends no region). A second effect object made by us would be a
  protocol error that ends GTK's connection; the region is GTK's to send. Over the blur, liquid glass: a clear tint,
  a little clearer at the bottom than the top, so the blurred screen shows through, a specular line along the top
  edge, a rim brightest at the top, light gathered inside it, a hairline outside and a soft shadow carrying the shape.
  It wears LIGHT glass (a white tint, dark words) or DARK glass (a near-black tint, light words), and a denser tint of
  either on a split screen (Glass.dense), picked from the screen just around the capsule in the newest captured frame
  (island.glass: a band read at most every READ_MS, only a new frame, with a gap between the two thresholds, and not
  for HOLD_S after a change) and cross-faded over glass.SHADE_S, at once with animations off; with no frame, the
  desktop's own dark or light, read each time the island comes up. Nothing is read while it is hidden. Its words hold
  4.5:1 in each glass over the dimmest (or brightest) screen it is worn over. Where GTK cannot ask for blur (older
  GTK, not Wayland) the tint is frosty (Glass.solo) so the words still read over a sharp screen.
- A Done, an error or a question whose words do not fit their one line (measured with the face's own Pango layout)
  grows into the expanded capsule (motion.capsule_for(shape, screen, lines)), up from the pill's bottom edge, where
  they wrap to model.MAX_LINES. The pointer on the island holds an ending (Hover); a click on an expanded Done or
  error dismisses it (Dismiss).
- No layer-shell: no view at all. The model still folds; the tray and the panel still show `look()`.

Frame work: a tick callback runs ONLY while a Morph is unsettled or a fade runs (closed form, a few float ops, a
queue_draw); none while still. The capsule is drawn with GSK nodes. The thinking dots and the "Checking" shimmer are
CSS animations; the mic bars redraw only when Voice news moves the level.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Sequence

import cairo
import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk, Pango, PangoCairo  # noqa: E402

from ...capture.feed import RawFrame  # noqa: E402
from ...ink.cursor import ARROW, EDGE as ARROW_EDGE, FILL as ARROW_FILL  # noqa: E402
from ...island import (Button, Dismiss, Face, Footprint, Hover, IslandBoard, IslandModel, Look, Shape, Tick,  # noqa: E402
                       look, next_wake, reduce)
from ...island.board import BoardPen  # noqa: E402
from ...island.glass import Shade, Wear, after, read  # noqa: E402
from ...island.model import HIDDEN, MAX_LINES, WRAPS, lines  # noqa: E402
from ...island.motion import (CARD_RADIUS, CARD_W, LINE_H, PILL_H, Capsule, Morph, Rect, Screen,  # noqa: E402
                              capsule_for, fades, surface_origin, surface_size)
from ...island.words import tail_spans  # noqa: E402
from .state import CHECKS_OFF, OVERLAY_CLASS  # noqa: E402
from .widgets import named  # noqa: E402

log = logging.getLogger(__name__)

UNMAP_S = 2.0
FADE_SAME_SHAPE_S = 0.12
COUNTDOWN_MS = 100
READ_MS = 300  # how often the island looks for a new frame of the screen around it, while it is up
HOLD_S = 1.5  # a glass just put on stays at least this long, so a video cutting from dark to bright does not blink it


@dataclass(frozen=True)
class Glass:
    """One glass the island wears: its tint, how clear it is, the light on its edges, and its words' colours."""
    tint: str
    stopped: str  # the tint while it says "Stopped", for a moment
    blurred: tuple[float, float]  # the tint's opacity at the top and bottom edge (light falls from above), blur behind
    dense: tuple[float, float]  # the same on a split screen, so the words read over both its halves
    solo: tuple[float, float]  # the same with no blur behind: frosty, so the words read over a sharp screen
    sheen: float  # white over the top of the glass, where light would catch it
    glow: float  # white gathering inside the rim all round, as light does in the thick edge of a lens
    specular: tuple[float, float]  # white lines inside the top and the bottom edge
    rim: tuple[float, float, float, float]  # the white rim: top, right, bottom, left
    edge: float  # the dark hairline just outside the rim
    shadow: tuple[float, float]  # the soft wide shadow and the tight contact one
    text: str  # the words
    accent: str  # the named things in the words being said, and Do It's own voice


LIGHT = Glass("#f8f8fa", "#ffe4e0", (0.42, 0.36), (0.66, 0.62), (0.97, 0.91), 0.30, 0.35, (0.95, 0.35),
              (0.80, 0.40, 0.25, 0.40), 0.08, (0.14, 0.10), "#111111", "#0a2472")
DARK = Glass("#0c0c10", "#5a120c", (0.30, 0.24), (0.72, 0.68), (0.96, 0.90), 0.10, 0.13, (0.60, 0.22),
             (0.42, 0.22, 0.16, 0.22), 0.35, (0.34, 0.20), "#ffffff", "#b8d0ff")
RED = "#e5383b"
MARIGOLD = "#ffc23d"
GREEN = "#1f9d55"
TEXT_BLUR = 2.5  # px of blur on a face at the very start and end of its cross-fade, so two never read as two
WRAP_W = CARD_W - 22 - 17  # the expanded capsule's words: its width less the padding left and right (.card, .tall)

# `all: unset` on every node first, so the user's gtk.css has nothing to paint on or resize; this provider sits above
# the user's, so it wins on every property it names. Each rule of the light glass has its twin under `.dark`, one class
# more specific, in the same order.
CSS = """
window.do-it-island, window.do-it-island * { all: unset; }
window.do-it-island .ff-glass { backdrop-filter: blur(20px); border-radius: 24px; }
window.do-it-island .ff-glass.wide { border-radius: 32px; }
window.do-it-island .ff-face { padding: 0 7px 0 17px; }
window.do-it-island .ff-face.card { padding: 17px 17px 16px 22px; }
window.do-it-island .ff-face.tall { padding: 17px 17px 17px 22px; }
window.do-it-island .ff-title { color: $TEXT; font-family: Rubik, sans-serif; font-size: 18px; font-weight: 500; }
window.do-it-island .ff-detail { color: #2c2c2e; font-family: Rubik, sans-serif; font-size: 18px; }
window.do-it-island .ff-words { color: $TEXT; font-family: Rubik, sans-serif; font-size: 18px; }
window.do-it-island .ff-quiet { color: #2c2c2e; font-weight: 400; }
window.do-it-island .card .ff-detail, window.do-it-island .tall .ff-detail { color: #1d1d1f; line-height: $LINE_Hpx; }
window.do-it-island .card .ff-title { color: #2c2c2e; font-size: 16px; }
window.do-it-island .card .ff-detail { color: $TEXT; font-size: 19px; font-weight: 500; }
window.do-it-island .ff-num { color: #2c2c2e; font-family: Rubik, sans-serif; font-size: 17px;
                              font-feature-settings: "tnum"; }
window.do-it-island .stopped .ff-title { color: #4a0a05; }
window.do-it-island .stopped .ff-detail { color: #4a0a05; }
window.do-it-island .ff-checking { color: #3d2800; font-family: Rubik, sans-serif; font-size: 17px; font-weight: 500;
                                   animation: ff-shimmer 1.4s ease-in-out infinite; }
window.do-it-island .ff-ink { color: #1d1d1f; }
window.do-it-island .ff-accent { color: $ACCENT; }
window.do-it-island label, window.do-it-island .ff-ink, window.do-it-island .ff-accent, window.do-it-island .ff-dot {
    transition: color 300ms ease-in-out, background-color 300ms ease-in-out; }
window.do-it-island .ff-dot { min-width: 7px; min-height: 7px; border-radius: 4px; background-color: #1d1d1f;
                              animation: ff-hop 0.9s ease-in-out infinite; }
window.do-it-island .ff-dot.d2 { animation-delay: 0.12s; }
window.do-it-island .ff-dot.d3 { animation-delay: 0.24s; }
@keyframes ff-hop { 0% { opacity: 0.25; } 30% { opacity: 1; } 60% { opacity: 0.25; } 100% { opacity: 0.25; } }
@keyframes ff-shimmer { 0% { opacity: 0.6; } 50% { opacity: 1; } 100% { opacity: 0.6; } }
window.do-it-island .ff-checks { color: #5c4300; font-family: Rubik, sans-serif; font-size: 15.5px; font-weight: 500;
                                 padding: 1px 10px; border-radius: 11px;
                                 background-image: repeating-linear-gradient(135deg, #ffe7a1 0px, #ffe7a1 6px,
                                                                            #ffd96e 6px, #ffd96e 12px); }
window.do-it-island .ff-stop { min-width: 34px; min-height: 34px; border-radius: 999px;
                               background-color: rgba(0, 0, 0, 0.06);
                               transition: background-color 120ms ease-out, transform 120ms ease-out; }
window.do-it-island .ff-stop:hover { background-color: rgba(0, 0, 0, 0.11); }
window.do-it-island .ff-square { min-width: 12px; min-height: 12px; border-radius: 3.5px; background-color: #ff3b30; }
window.do-it-island .stopped .ff-stop { background-color: rgba(142, 27, 19, 0.10); }
window.do-it-island .ff-btn { min-height: 40px; padding: 0 22px; border-radius: 20px;
                              background-color: rgba(0, 0, 0, 0.06); color: $TEXT;
                              font-family: Rubik, sans-serif; font-size: 18px; font-weight: 500;
                              transition: background-color 120ms ease-out, color 300ms ease-in-out,
                                          transform 120ms ease-out; }
window.do-it-island .ff-btn.small { min-height: 30px; padding: 0 13px; border-radius: 15px; font-size: 16px; }
window.do-it-island .ff-btn:hover { background-color: rgba(0, 0, 0, 0.10); }
window.do-it-island .ff-btn.yes { background-color: #ffc23d; color: #241a00; }
window.do-it-island .ff-btn.yes:hover { background-color: #ffcb57; }
window.do-it-island .ff-btn:disabled { opacity: 0.45; }
window.do-it-island .ff-btn:active, window.do-it-island .ff-stop:active { transform: scale(0.96); }
window.do-it-island.dark .ff-title { color: $DARK_TEXT; }
window.do-it-island.dark .ff-detail { color: #f2f2f7; }
window.do-it-island.dark .ff-words { color: $DARK_TEXT; }
window.do-it-island.dark .ff-quiet { color: #f2f2f7; }
window.do-it-island.dark .card .ff-detail, window.do-it-island.dark .tall .ff-detail { color: #f2f2f7; }
window.do-it-island.dark .card .ff-title { color: #f2f2f7; }
window.do-it-island.dark .card .ff-detail { color: $DARK_TEXT; }
window.do-it-island.dark .ff-num { color: #f2f2f7; }
window.do-it-island.dark .stopped .ff-title { color: #ffe3df; }
window.do-it-island.dark .stopped .ff-detail { color: #ffe3df; }
window.do-it-island.dark .ff-checking { color: #ffe08a; }
window.do-it-island.dark .ff-ink { color: #f2f2f7; }
window.do-it-island.dark .ff-accent { color: $DARK_ACCENT; }
window.do-it-island.dark .ff-dot { background-color: #f2f2f7; }
window.do-it-island.dark .ff-stop { background-color: rgba(255, 255, 255, 0.12); }
window.do-it-island.dark .ff-stop:hover { background-color: rgba(255, 255, 255, 0.18); }
window.do-it-island.dark .stopped .ff-stop { background-color: rgba(255, 140, 130, 0.16); }
window.do-it-island.dark .ff-btn { background-color: rgba(255, 255, 255, 0.12); color: $DARK_TEXT; }
window.do-it-island.dark .ff-btn:hover { background-color: rgba(255, 255, 255, 0.18); }
window.do-it-island.dark .ff-btn.yes { background-color: #ffc23d; color: #241a00; }
window.do-it-island.dark .ff-btn.yes:hover { background-color: #ffcb57; }
""".replace("$LINE_H", f"{LINE_H:g}")  # pinned, so motion's heights for n lines are exact whatever the font
for _token, _value in (("$DARK_TEXT", DARK.text), ("$DARK_ACCENT", DARK.accent), ("$TEXT", LIGHT.text),
                       ("$ACCENT", LIGHT.accent)):
    CSS = CSS.replace(_token, _value)


# The newest captured frame of the screen and the monitor it shows (global logical px), or None when there is none.
Backdrop = Callable[[], "tuple[RawFrame, Rect] | None"]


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
    """The island's own layer surface: OVERLAY, bottom centre from the screen's edge (the capsule sits above the dock),
    never the keyboard."""
    window = Gtk.Window(title=OVERLAY_CLASS, decorated=False, resizable=False, focusable=False, can_focus=False)
    ls.init_for_window(window)
    ls.set_namespace(window, OVERLAY_CLASS)
    ls.set_layer(window, ls.Layer.OVERLAY)
    ls.set_anchor(window, ls.Edge.BOTTOM, True)
    ls.set_exclusive_zone(window, -1)
    ls.set_keyboard_mode(window, ls.KeyboardMode.NONE)
    monitors = Gdk.Display.get_default().get_monitors()
    for i in range(monitors.get_n_items()):
        if monitors.get_item(i).get_connector() == screen.name:
            ls.set_monitor(window, monitors.get_item(i))
    return window


def compositor_blur(display) -> bool:
    """GTK can ask the compositor to blur behind the glass: GTK 4.24 or later (CSS backdrop-filter, sent as
    ext-background-effect-v1), on Wayland. Whether the compositor then does is its own: Hyprland and KWin do."""
    return display is not None and display.__gtype__.name == "GdkWaylandDisplay" and Gtk.check_version(4, 24, 0) is None


def desktop_dark() -> bool:
    """The desktop asks apps to be dark: the glass when there is no frame of the screen to read."""
    return Adw.StyleManager.get_default().get_dark()


def markup(shown: Look, apps: frozenset[str], accent: str = LIGHT.accent) -> str:
    """The words being said (the tail Listening shows) as Pango markup, the named things in `accent`, judged on all
    that was said (words.tail_spans)."""
    return "".join(f'<span foreground="{accent}">{GLib.markup_escape_text(piece)}</span>' if named
                   else GLib.markup_escape_text(piece) for piece, named in tail_spans(shown.detail, shown.heard, apps))


# --------------------------------------------------------------------- faces
class _Bars(Gtk.DrawingArea):
    """Five rounded bars at the left of the pill: the mic's level, highest in the middle and easing down after the
    voice drops (a quick rise, a slower fall, never a jitter); five low dots when the mic is open and quiet; Do It's
    own voice as five still ones in the accent. Redrawn only when the level moves (Voice news, at most ~20 a second)
    and when the glass changes (their colour is the CSS's)."""

    SHAPE = (0.5, 0.78, 1.0, 0.78, 0.5)
    WOBBLE = (0.92, 1.0, 0.86, 1.0, 0.9, 0.97, 0.88)  # a little life between the bars, stepped once per new level
    RISE, FALL = 0.65, 0.22  # how much of the way to a new level one update goes, up and down

    def __init__(self, level: float | None, accent: bool = False) -> None:
        super().__init__(content_width=26, content_height=22, valign=Gtk.Align.CENTER)
        self.add_css_class("ff-accent" if accent else "ff-ink")
        self.level, self.step = 0.0, 0
        self.still = level is None
        self.set_level(level)
        self.set_draw_func(self._draw)

    def set_level(self, level: float | None) -> None:
        if level is not None:
            target = max(0.0, min(1.0, level))
            self.level += (target - self.level) * (self.RISE if target > self.level else self.FALL)
            self.step += 1
        self.queue_draw()

    def heights(self) -> list[float]:
        """Each bar's share of its full height, 0..1."""
        if self.still:
            return [0.35 + 0.45 * s for s in self.SHAPE]
        n = len(self.WOBBLE)
        return [min(1.0, s * self.level * self.WOBBLE[(i + self.step) % n]) for i, s in enumerate(self.SHAPE)]

    def _draw(self, _area, cr, w, h) -> None:
        bar, gap = 3.1, 2.3
        x0 = (w - (5 * bar + 4 * gap)) / 2
        c = self.get_color()
        cr.set_source_rgba(c.red, c.green, c.blue, 1)
        cr.set_line_width(bar)
        cr.set_line_cap(cairo.LineCap.ROUND)
        for i, v in enumerate(self.heights()):
            x, half = x0 + bar / 2 + i * (bar + gap), max(0.0, v * (h / 2 - bar / 2 - 0.5))
            cr.move_to(x, h / 2 - half)
            cr.line_to(x, h / 2 + half + 0.001)  # a zero-length stroke with a round cap: a dot
        cr.stroke()


class _Badge(Gtk.DrawingArea):
    """The one glyph at the left of a face: Do It's own pointer arrow, a check, a square, two bars, ! or ?."""

    def __init__(self, face: Face) -> None:
        super().__init__(content_width=26, content_height=26, valign=Gtk.Align.CENTER)
        self.face = face
        self.add_css_class("ff-ink")
        self.set_draw_func(self._draw)

    def _draw(self, _area, cr, w, h) -> None:
        cr.scale(w / 18, h / 18)  # drawn on the 18 px grid the glyphs were designed on
        cx, cy = 9, 9
        match self.face:
            case Face.DONE:
                cr.set_source_rgba(*_rgb(GREEN), 1)
                cr.set_line_width(2.2)
                cr.set_line_cap(cairo.LineCap.ROUND)
                cr.set_line_join(cairo.LineJoin.ROUND)
                cr.move_to(cx - 5, cy + 0.5)
                cr.line_to(cx - 1.5, cy + 4)
                cr.line_to(cx + 5.5, cy - 4)
                cr.stroke()
            case Face.STOPPED:
                cr.set_source_rgba(*_rgb("#d92d20"), 1)
                _round_rect(cr, cx - 4.5, cy - 4.5, 9, 9, 2)
                cr.fill()
            case Face.PAUSED:
                c = self.get_color()
                cr.set_source_rgba(c.red, c.green, c.blue, 1)
                _round_rect(cr, cx - 4.5, cy - 5, 3.4, 10, 1.2)
                _round_rect(cr, cx + 1.1, cy - 5, 3.4, 10, 1.2)
                cr.fill()
            case Face.ERROR | Face.ASKING:
                cr.arc(cx, cy, 8, 0, math.tau)
                cr.set_source_rgba(*_rgb(RED if self.face is Face.ERROR else MARIGOLD), 1)
                cr.fill()
                cr.set_source_rgba(*((1, 1, 1) if self.face is Face.ERROR else _rgb("#241a00")), 1)
                layout = self.create_pango_layout("!" if self.face is Face.ERROR else "?")
                layout.set_font_description(Pango.FontDescription.from_string("Rubik Bold 10.5"))
                tw, th = layout.get_pixel_size()
                cr.move_to(cx - tw / 2, cy - th / 2)
                PangoCairo.show_layout(cr, layout)
            case _:  # acting, reviewing, order: Do It's own cursor, the one gliding on the screen
                cr.translate(cx - 6.4, cy - 8.75)
                for i, (x, y) in enumerate(ARROW):
                    (cr.move_to if i == 0 else cr.line_to)(x, y)
                cr.close_path()
                cr.set_source_rgba(*_rgb(ARROW_FILL), 1)
                cr.fill_preserve()
                cr.set_source_rgba(*_rgb(ARROW_EDGE), 1)
                cr.set_line_width(1.3)
                cr.set_line_join(cairo.LineJoin.ROUND)
                cr.stroke()


def _round_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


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
    calls `dismiss`. Listening with words shows only the words, the named things in `accent` (`apps`: this desk's app
    names); with none yet, a quiet "Listening"."""

    def __init__(self, shown: Look, intents: Intents, clock: Callable[[], float], lines: int = 0,
                 dismiss: Callable[[], None] = lambda: None, apps: frozenset[str] = frozenset(),
                 accent: str = LIGHT.accent) -> None:
        card, tall = shown.shape is Shape.CARD, shown.shape is Shape.PILL and lines > 0
        super().__init__(orientation=Gtk.Orientation.VERTICAL if card or tall else Gtk.Orientation.HORIZONTAL,
                         spacing=10 if card or tall else 12)
        self.look, self.clock, self.intents, self.apps, self.accent = shown, clock, intents, apps, accent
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
            dots = Gtk.Box(spacing=5, valign=Gtk.Align.CENTER)
            for i in (1, 2, 3):
                dot = Gtk.Box()
                dot.add_css_class("ff-dot")
                dot.add_css_class(f"d{i}")
                dots.append(dot)
            return dots
        if shown.face in (Face.LISTENING, Face.DOT, Face.SPEAKING):
            speaking = shown.face is Face.SPEAKING
            self.bars = _Bars(None if speaking else shown.level or 0.0, accent=speaking)
            return self.bars
        return _Badge(shown.face)

    def _pill(self, shown: Look, tall: bool) -> None:
        """One row; `tall`: that row (its height pinned, motion.TALL_H counts on it) with the words wrapped under it."""
        row = Gtk.Box(spacing=12, height_request=30) if tall else self
        row.append(self._mark(shown))
        if shown.face is Face.DOT:
            self.set_halign(Gtk.Align.CENTER)
            self.remove_css_class("ff-face")
            return
        if shown.face is Face.LISTENING and shown.detail:
            self.detail = _label("", "ff-words", expand=True)
            self.detail.set_markup(markup(shown, self.apps, self.accent))
            self.detail.set_ellipsize(Pango.EllipsizeMode.START)  # the words just said stay in sight
            row.append(self.detail)
        else:
            title = _label(shown.title, "ff-title", expand=tall or shown.face is Face.LISTENING)
            if shown.face is Face.LISTENING:
                title.add_css_class("ff-quiet")
            row.append(title)
        if not tall and shown.face is not Face.LISTENING:
            self.detail = _label(shown.detail, "ff-detail", expand=True)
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
            row.append(Gtk.Box(width_request=6))
        if tall:
            self.append(row)
            self.detail = _label(shown.detail, "ff-detail", wrap=True)
            self.append(self.detail)

    def _card(self, shown: Look, wrap: bool) -> None:
        head = Gtk.Box(spacing=12)
        head.append(_Badge(shown.face))
        head.append(_label(shown.title, "ff-title", expand=True))
        if shown.checks_off:
            head.append(_label(CHECKS_OFF, "ff-checks"))
        self.append(head)
        self.detail = _label(shown.detail, "ff-detail", wrap=wrap)
        self.append(self.detail)
        row = Gtk.Box(spacing=10, valign=Gtk.Align.END, vexpand=True)
        self.countdown = Gtk.DrawingArea(content_height=4, hexpand=True, valign=Gtk.Align.CENTER)
        self.countdown.add_css_class("ff-ink")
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
        if shown.face is Face.LISTENING and self.detail is not None and shown.detail:
            keep["detail"] = keep["heard"] = ""  # more words in the words' own label; the first words come with a cross-fade
        was = replace(self.look, **keep)
        return replace(shown, **keep) == was and (shown.count is None) == (self.look.count is None) \
            and (shown.progress is None) == (self.look.progress is None)

    def update(self, shown: Look) -> None:
        """No fade: a counter that fades on every click flickers."""
        self.look = shown
        if self.num is not None:
            self.num.set_label(self._number(shown))
        if self.detail is not None and shown.face is Face.LISTENING:
            self.detail.set_markup(markup(shown, self.apps, self.accent))
        if self.bars is not None and shown.face is not Face.SPEAKING:
            self.bars.set_level(shown.level)

    def reshade(self, accent: str) -> None:
        """The glass changed: the named things in the words being said take its accent (the rest follow the CSS)."""
        self.accent = accent
        if self.detail is not None and self.look.face is Face.LISTENING and self.look.detail:
            self.detail.set_markup(markup(self.look, self.apps, accent))

    def _wake(self) -> bool:
        for b in self.answers:
            b.set_sensitive(True)
        self._timers.remove(self._waking)
        return GLib.SOURCE_REMOVE

    def _tick_countdown(self) -> bool:
        if self.countdown is not None:
            self.countdown.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _draw_countdown(self, area, cr, w, h) -> None:
        if not self.look.countdown:
            return
        shown, deadline = self.look.countdown
        left = max(0.0, min(1.0, (deadline - self.clock()) / max(0.001, deadline - shown)))
        c = area.get_color()
        cr.set_source_rgba(c.red, c.green, c.blue, 0.10)
        _round_rect(cr, 0, 0, w, h, h / 2)
        cr.fill()
        if w * left >= h:
            cr.set_source_rgba(*_rgb(MARIGOLD), 1)
            _round_rect(cr, 0, 0, w * left, h, h / 2)
            cr.fill()

    def stop_timers(self) -> None:
        for t in self._timers:
            GLib.source_remove(t)
        self._timers.clear()


# --------------------------------------------------------------------- canvas
class _Canvas(Gtk.Widget):
    """The whole surface: draws the capsule with GSK nodes and the faces inside its rounded clip. The glass, from the
    bottom up: a soft wide shadow and a tight contact one (outside the capsule only), the tint falling from top to
    bottom, a faint sheen on the top half where light would catch it, the faces, a bright specular line inside the top
    edge and a fainter one inside the bottom, a white rim brightest at the top, and a dark hairline just outside it (so
    white glass still has an edge on a white page). Each is the light glass's or the dark's, or between the two while
    one fades into the other."""

    def __init__(self, view: "_View") -> None:
        super().__init__()
        self.view = view
        self.glass = Gtk.Box(can_target=False)  # draws nothing: its CSS makes GTK ask the compositor for blur
        self.glass.add_css_class("ff-glass")
        self.glass.set_parent(self)
        self.glass.set_child_visible(False)

    def do_measure(self, orientation, for_size):
        w, h = self.view.size
        n = w if orientation == Gtk.Orientation.HORIZONTAL else h
        return n, n, -1, -1

    def do_size_allocate(self, width, height, baseline) -> None:
        if (r := self.view.blurred) is not None:
            self.glass.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.glass.allocate(r[2], r[3], -1, Gsk.Transform().translate(Graphene.Point().init(r[0], r[1])))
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
        local = v.local(c.rect)
        rect = _rect(local)
        rr = Gsk.RoundedRect()
        rr.init_from_rect(rect, c.radius)
        if self.glass.get_child_visible():
            self.snapshot_child(self.glass, s)  # outside the opacity, or GTK asks for no blur
        d, dense = v.shade.at(v.clock())

        def lerp(light: float, dark: float) -> float:
            return light + (dark - light) * d

        s.push_opacity(c.alpha)
        s.append_outset_shadow(rr, _rgba("#000000", lerp(LIGHT.shadow[0], DARK.shadow[0])), 0, 8, 0, 20)
        s.append_outset_shadow(rr, _rgba("#000000", lerp(LIGHT.shadow[1], DARK.shadow[1])), 0, 1, 0, 3)
        s.push_rounded_clip(rr)
        top, bottom = v.fill(d, dense)
        s.append_linear_gradient(rect, Graphene.Point().init(0, local.y), Graphene.Point().init(0, local.y + local.h),
                                 [_stop(0.0, top), _stop(1.0, bottom)])
        sheen = min(local.h / 2, 28.0)
        s.append_linear_gradient(_rect(Rect(local.x, local.y, local.w, sheen)),
                                 Graphene.Point().init(0, local.y), Graphene.Point().init(0, local.y + sheen),
                                 [_stop(0.0, _rgba("#ffffff", lerp(LIGHT.sheen, DARK.sheen))),
                                  _stop(1.0, _rgba("#ffffff", 0.0))])
        animated = v._animated()
        for face, alpha in v.alphas():
            if alpha > 0.005:
                blur = TEXT_BLUR * (1 - alpha) if animated and alpha < 0.999 else 0.0
                s.push_opacity(alpha)
                if blur > 0.05:
                    s.push_blur(blur)
                self.snapshot_child(face, s)
                if blur > 0.05:
                    s.pop()
                s.pop()
        s.append_inset_shadow(rr, _rgba("#ffffff", lerp(LIGHT.glow, DARK.glow)), 0, 0, 0, 10)
        line, through = (_rgba("#ffffff", lerp(*pair)) for pair in zip(LIGHT.specular, DARK.specular))
        s.append_inset_shadow(rr, line, 0, 1.5, 0, 1)  # the specular line along the top
        s.append_inset_shadow(rr, through, 0, -1, 0, 1)  # light coming through the bottom edge
        s.pop()
        s.append_border(rr, [1.0] * 4, [_rgba("#ffffff", lerp(*pair)) for pair in zip(LIGHT.rim, DARK.rim)])
        out = Gsk.RoundedRect()
        out.init_from_rect(_rect(local.grown(1)), c.radius + 1)
        s.append_border(out, [1.0] * 4, [_rgba("#000000", lerp(LIGHT.edge, DARK.edge))] * 4)
        s.pop()


def _stop(offset: float, colour: Gdk.RGBA) -> Gsk.ColorStop:
    stop = Gsk.ColorStop()
    stop.offset, stop.color = offset, colour
    return stop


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
        self.apps: frozenset[str] = frozenset()  # this desk's app names, for the words being said (read off-thread)
        self.blur = compositor_blur(Gdk.Display.get_default())
        self.blurred: tuple[int, int, int, int] | None = None  # the glass widget's rect, surface-local
        self.backdrop: Backdrop = lambda: None
        self.shade = Shade(Wear(desktop_dark()))
        self.turned = -math.inf  # when the screen last turned the glass
        self.seen: int | None = None  # the frame read last
        self.reads = 0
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

    def fill(self, dark: float, dense: float) -> tuple[Gdk.RGBA, Gdk.RGBA]:
        """The tint at the top and the bottom edge, `dark` of the way from the light glass to the dark one and `dense`
        of the way from the clear one to the dense one: soft red while it says Stopped, blended as the faces cross;
        frosty when the compositor does not blur what is behind it."""
        t = self._fades(self.clock())[1] if self.old is not None else 1.0

        def tint(glass: Glass, edge: int) -> Gdk.RGBA:
            clear, thick = glass.blurred[edge], glass.dense[edge]
            alpha = clear + (thick - clear) * dense if self.blur else glass.solo[edge]
            was, now = (_rgba(glass.stopped if f is not None and f.look.face is Face.STOPPED else glass.tint, alpha)
                        for f in (self.old, self.new))
            return _mix(was, now, t)

        return tuple(_mix(tint(LIGHT, edge), tint(DARK, edge), dark) for edge in (0, 1))

    def _fades(self, now: float) -> tuple[float, float]:
        t0, morphing = self.fade
        if not self._animated():
            return 0.0, 1.0
        p = self.morph.progress(now) if morphing else (now - t0) / FADE_SAME_SHAPE_S
        return fades(p)

    def _animated(self) -> bool:
        return bool(Gtk.Settings.get_default().get_property("gtk-enable-animations"))

    # ---- which glass
    def wear(self, glass: Wear, now: float | None) -> None:
        """Into `glass`: cross-faded from `now`, or at once (None)."""
        self.shade = self.shade.toward(glass, now)
        if self.window is None:
            return
        (self.window.add_css_class if glass.dark else self.window.remove_css_class)("dark")
        for face in self.faces():
            face.reshade(self.glass.accent)
        self._run()

    @property
    def glass(self) -> Glass:
        return DARK if self.shade.wear.dark else LIGHT

    def read(self) -> None:
        """The glass for the screen around the capsule, if there is a frame of it not read yet. With no frame, or none
        of it in sight, the glass stays as it is."""
        if (found := self.backdrop()) is None or found[0].seq == self.seen:
            return
        frame, area = found
        self.seen = frame.seq
        around = read(frame.pixels, frame.width, frame.height, area, self.target.rect)
        if around is not None and (glass := after(self.shade.wear, around)) != self.shade.wear:
            self.turned = self.clock()
            self.wear(glass, self.turned if self._animated() else None)

    def _read(self) -> bool:
        if self.clock() - self.turned >= HOLD_S:
            self.read()
        return GLib.SOURCE_CONTINUE

    def _dress(self) -> None:
        """Coming up from hidden: straight into the right glass, and a look at the screen every READ_MS from here on."""
        self.seen = None
        self.wear(Wear(desktop_dark()), None)
        self.read()
        self.shade = Shade(self.shade.wear)  # nothing was on the screen to fade from
        if not self.reads:
            self.reads = GLib.timeout_add(READ_MS, self._read)

    def _undress(self) -> None:
        if self.reads:
            GLib.source_remove(self.reads)
            self.reads = 0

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
        up = shown.face is not Face.HIDDEN and (self.window is None or not self.window.get_visible())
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
        if up:
            self._dress()
        self._run()

    def _face(self, shown: Look) -> tuple[_Face, Capsule]:
        """The face for `shown` and its capsule: compact, unless its words do not fit the compact face's one line (its
        own Pango layout says, so any script and any URL measure true); then expanded, sized to the lines they take."""
        face = self._place(_Face(shown, self.intents, self.clock, apps=self.apps, accent=self.glass.accent),
                           capsule_for(shown.shape, self.screen))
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
            self._undress()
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
        self._blur(self.drawn)
        self._publish(now)
        if self.canvas is not None:
            self.canvas.queue_draw()
        fading = self._fades(now) != (0.0, 1.0)
        moving = not self.morph.settled(now) or fading or not self.shade.settled(now)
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

    def _blur(self, c: Capsule | None) -> None:
        """The glass widget onto the drawn capsule (GTK sends its rounded rect as the blur region with the frame):
        none while the capsule is barely there, so the frost arrives with the tint rather than ahead of it."""
        if self.canvas is None:
            return
        r = None
        if c is not None and c.alpha >= 0.35:
            local = self.local(c.rect)
            r = (round(local.x), round(local.y), round(local.w), round(local.h))
        glass = self.canvas.glass
        wide = c is not None and c.radius > (CARD_RADIUS + PILL_H / 2) / 2
        if wide != glass.has_css_class("wide"):
            (glass.add_css_class if wide else glass.remove_css_class)("wide")
        if r != self.blurred:
            self.blurred = r
            glass.set_child_visible(r is not None)
            self.canvas.queue_allocate()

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
        self.blurred = None
        self._undress()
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
                 surface_factory: Callable[[Screen], Gtk.Window] | None = None,
                 backdrop: Backdrop = lambda: None) -> None:
        """`surface_factory`: tests and stills on Broadway (no layer-shell) pass a plain Gtk.Window maker. `backdrop`:
        the newest frame of the screen, which picks the glass."""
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
            self._view.backdrop = backdrop
        if make and where:
            css = Gtk.CssProvider()
            css.load_from_string(CSS)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
            self._monitors = Gdk.Display.get_default().get_monitors()
            self._monitors.connect("items-changed", lambda *_: self.moved())
            threading.Thread(target=self._read_apps, name="island-apps", daemon=True).start()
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
    def glass(self) -> Glass:
        """The glass it wears, for Do It's other surfaces to match."""
        return self._view.glass if self._view else LIGHT

    @property
    def window(self) -> Gtk.Window | None:
        return self._view.window if self._view else None

    def _read_apps(self) -> None:
        """This desk's app names, for the words being said: the .desktop files take a moment, so off the GTK thread.
        One attribute store, atomic under the GIL; faces made after it use them."""
        from ..launch import read_entries

        try:
            names = frozenset(e.name for e in read_entries())
        except OSError:
            log.warning("could not read the installed apps; the words being said show no app names", exc_info=True)
            return
        if self._view is not None:
            self._view.apps = names

    def fold(self, batch: Sequence[tuple[float, object]]) -> Look:
        """Fold every item in order, then render ONCE: look(model, now) -> the view and on_look, and re-arm the one
        wake timer at next_wake(model, now). Many items per main-loop turn cost one render. Coming up from hidden, the
        screen is read again first (a dock may have come or gone, or another monitor has the focus)."""
        for at, n in batch:
            self._model = reduce(self._model, n, at)
        now = self.clock()
        shown = look(self._model, now)
        if self._look.face is Face.HIDDEN and shown.face is not Face.HIDDEN:
            self.moved()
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
        """Monitors changed (hotplug, scale, the bar's band, a dock): re-make the surface at the new fixed size."""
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
