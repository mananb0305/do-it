"""No GTK: tests paint onto an ImageSurface."""
from __future__ import annotations

import math
from dataclasses import dataclass

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

from . import TONES, Arrow, Banner, Bubble, Glide, Highlight, Ring, Scene, Tag, Views  # noqa: E402
from . import tag as name_tag  # noqa: E402
from ..island import Shape  # noqa: E402
from ..island.motion import Rect as IslandRect, Screen as IslandScreen, capsule_for  # noqa: E402

CARD = (0.09, 0.09, 0.11, 0.94)
BORDER = (1.0, 1.0, 1.0, 0.3)  # thin and light, so the card shows on a dark window
HALO = (0.0, 0.0, 0.0, 0.3)
BAR_BAND = 30  # a usual top bar's reserved band: the banner is placed without asking the compositor for the real one
USUAL_DOCK_H = 58  # a usual dock at the bottom that reserves no room (this desk's), for the same reason
BAR_CLEARANCE = BAR_BAND + 12  # just below the bar: the island lives at the bottom now


def _island_clearance() -> float:
    """How far up from the screen's bottom edge the island's pill reaches over a usual dock, and a little more: the
    banner stays above it. Derived from the island's own geometry, on a screen of any height."""
    h = 1080.0
    pill = capsule_for(Shape.PILL, IslandScreen("", IslandRect(0, 0, 1920, h), BAR_BAND, 0, h - USUAL_DOCK_H)).rect
    return h - pill.y + 12


ISLAND_CLEARANCE = _island_clearance()
EDGE = 24
GAP = 16
BUTTON_W, BUTTON_H, BUTTON_GAP = 72, 32, 8
YES_TEXT = (0.08, 0.08, 0.1)
ARROW = ((0, 0), (0, 17), (4.5, 13), (7.5, 20), (10, 19), (7, 12.5), (12.5, 12.5))


def rgb(hex_color: str) -> tuple[float, float, float]:
    return tuple(int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def light(hex_color: str) -> bool:
    r, g, b = rgb(hex_color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.6


def draw(cr, scene: Scene, views: Views, now: float, area: tuple[float, float, float, float]) -> None:
    """`area`: this monitor in screen logical pixels; `cr` draws it from its top-left corner."""
    cr.save()
    cr.translate(-area[0], -area[1])
    for item in scene.alive(now).items:
        alpha = item.opacity(now)
        if alpha <= 0:
            continue
        cr.push_group()
        _mark(cr, item.mark, item.color, item.rise(now), area)
        cr.pop_group_to_source()
        cr.paint_with_alpha(alpha)
    if views.bubble and holds(area, views.bubble.anchor):
        _bubble(cr, views.bubble, now, area)
    if views.pointer:
        _pointer(cr, views.pointer, now, scene.color)
    cr.restore()


def _stroke(cr, color: str, width: float) -> None:
    cr.set_source_rgba(*HALO)
    cr.set_line_width(width + 3)
    cr.stroke_preserve()
    cr.set_source_rgb(*rgb(color))
    cr.set_line_width(width)
    cr.stroke()


def _rounded(cr, x, y, w, h, r) -> None:
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _layout(cr, text: str, px: float, weight=Pango.Weight.SEMIBOLD, width: float | None = None):
    layout = PangoCairo.create_layout(cr)
    font = Pango.FontDescription.from_string("Sans")
    font.set_absolute_size(px * Pango.SCALE)
    font.set_weight(weight)
    layout.set_font_description(font)
    if width:
        layout.set_width(int(width * Pango.SCALE))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    layout.set_text(text, -1)
    return layout


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(v, hi))


def _mark(cr, mark, color: str, rise: float, area) -> None:
    x0, y0, aw, ah = area
    match mark:
        case Ring(at=(x, y), r=r):
            cr.new_path()
            cr.arc(x, y, r * (0.9 + 0.1 * rise), 0, 2 * math.pi)
            _stroke(cr, color, 3.5)
        case Arrow(a=(ax, ay), b=(bx, by)):
            angle, head = math.atan2(by - ay, bx - ax), 16
            cr.set_line_cap(cairo.LineCap.ROUND)
            cr.new_path()
            cr.move_to(ax, ay)
            cr.line_to(bx - math.cos(angle) * head * 0.6, by - math.sin(angle) * head * 0.6)
            _stroke(cr, color, 3.5)
            cr.move_to(bx, by)
            for side in (-1, 1):
                cr.line_to(bx - math.cos(angle + side * math.pi / 7) * head,
                           by - math.sin(angle + side * math.pi / 7) * head)
            cr.close_path()
            cr.set_source_rgb(*rgb(color))
            cr.fill()
        case Highlight(x=x, y=y, w=w, h=h):
            _rounded(cr, x - 3, y - 3, w + 6, h + 6, 6)
            cr.set_source_rgba(*rgb(color), 0.14)
            cr.fill_preserve()
            cr.set_source_rgb(*rgb(color))
            cr.set_line_width(2.5)
            cr.stroke()
        case Tag(at=(x, y), text=text):
            cr.new_path()
            cr.arc(x, y, 5, 0, 2 * math.pi)
            cr.set_source_rgb(*rgb(color))
            cr.fill_preserve()
            cr.set_source_rgb(1, 1, 1)
            cr.set_line_width(2)
            cr.stroke()
            if text:
                layout = _layout(cr, text, 15)
                tw, th = layout.get_pixel_size()
                w, h = tw + 20, th + 10
                top = y - 12 - h if y - 12 - h >= y0 + 4 else y + 12
                left = _clamp(x - w / 2, x0 + 4, x0 + aw - w - 4)
                _rounded(cr, left, top, w, h, h / 2)
                cr.set_source_rgb(*rgb(color))
                cr.fill()
                cr.set_source_rgb(*((0.08, 0.08, 0.1) if light(color) else (1, 1, 1)))
                cr.move_to(left + 10, top + 5)
                PangoCairo.show_layout(cr, layout)
        case Banner(text=text):
            sw = mark.screen[2]
            layout = _layout(cr, text, 22, width=min(420 if mark.window else 720, sw - 2 * EDGE) - 44)
            tw, th = layout.get_pixel_size()
            w, h = tw + 44, th + 28
            left, top = _banner_at(mark, w, h)
            _rounded(cr, left, top, w, h, 14)
            cr.set_source_rgba(*CARD)
            cr.fill()
            _rounded(cr, left + 10, top + 12, 4, h - 24, 2)
            cr.set_source_rgb(*rgb(color))
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(left + 26, top + 14)
            PangoCairo.show_layout(cr, layout)


def _banner_at(b: Banner, w: float, h: float) -> tuple[float, float]:
    """Below the top bar, beside the active window or over its top, and never down where the island's pill is."""
    sx, sy, sw, sh = b.screen
    centred = _clamp(sx + sw / 2 - w / 2, sx + EDGE, sx + sw - w - EDGE)
    if b.window is None:
        return centred, sy + BAR_CLEARANCE
    lowest = sy + sh - ISLAND_CLEARANCE - h
    wx, wy, ww, _ = b.window
    top = _clamp(wy, sy + BAR_CLEARANCE, lowest)
    if wx + ww + GAP + w <= sx + sw - EDGE:
        return wx + ww + GAP, top
    if wx - GAP - w >= sx + EDGE:
        return wx - GAP - w, top
    return _clamp(wx + ww / 2 - w / 2, sx + EDGE, sx + sw - w - EDGE), _clamp(wy + GAP, sy + BAR_CLEARANCE, lowest)


Rect = tuple[float, float, float, float]


def holds(area: Rect, anchor: Rect) -> bool:
    """The question lives on the monitor that holds the middle of its target."""
    cx, cy = anchor[0] + anchor[2] / 2, anchor[1] + anchor[3] / 2
    return area[0] <= cx < area[0] + area[2] and area[1] <= cy < area[1] + area[3]


@dataclass(frozen=True)
class BubbleLayout:
    """Screen logical pixels. `yes` and `no` are the only parts of the overlay that take clicks. `ring`: None when
    the question is about keys, which have no place to ring."""
    ring: Rect | None
    card: Rect
    yes: Rect | None
    no: Rect | None


TITLE_PX, DETAIL_PX, CARD_TEXT_W = 16, 13, 250
COUNTDOWN_W = 30  # room for the countdown ring at the end of the question's line
PAD = 14


def _card_text(cr, text: str):
    """The question in semibold, then what will happen, lighter and smaller."""
    title, _, detail = text.partition("\n")
    return (_layout(cr, title, TITLE_PX, width=CARD_TEXT_W - COUNTDOWN_W),
            _layout(cr, detail, DETAIL_PX, Pango.Weight.NORMAL, CARD_TEXT_W) if detail else None)


def bubble_layout(b: Bubble, area: Rect) -> BubbleLayout:
    x0, y0, aw, ah = area
    ax, ay, w, h = b.anchor
    cr = cairo.Context(cairo.ImageSurface(cairo.FORMAT_A8, 1, 1))
    title, detail = _card_text(cr, b.text)
    (tw, th), (dw, dh) = title.get_pixel_size(), detail.get_pixel_size() if detail else (0, 0)
    row = BUTTON_H + 10 if b.answerable else 0
    cw = max(tw + COUNTDOWN_W, dw, 2 * BUTTON_W + BUTTON_GAP if b.answerable else 0) + 2 * PAD
    ch = 12 + th + (4 + dh if detail else 0) + 12 + row
    left = _clamp(ax + w / 2 - cw / 2, x0 + 8, x0 + aw - cw - 8)
    top = max(y0 + 8, ay + h + 10 if ay + h + 10 + ch <= y0 + ah - 8 else ay - 10 - ch)
    yes = no = None
    if b.answerable:
        y = top + ch - 12 - BUTTON_H
        yes = (left + cw - PAD - BUTTON_W, y, BUTTON_W, BUTTON_H)
        no = (yes[0] - BUTTON_GAP - BUTTON_W, y, BUTTON_W, BUTTON_H)
    ring = (ax - 4, ay - 4, w + 8, h + 8) if w and h else None
    return BubbleLayout(ring, (left, top, cw, ch), yes, no)


def _button(cr, box: Rect, text: str, filled: bool, color: str) -> None:
    x, y, w, h = box
    _rounded(cr, x, y, w, h, 8)
    if filled:
        cr.set_source_rgb(*rgb(color))
    else:
        cr.set_source_rgba(1, 1, 1, 0.14)
    cr.fill()
    label = _layout(cr, text, 15)
    tw, th = label.get_pixel_size()
    cr.set_source_rgb(*(YES_TEXT if filled else (1, 1, 1)))
    cr.move_to(x + (w - tw) / 2, y + (h - th) / 2)
    PangoCairo.show_layout(cr, label)


def _bubble(cr, b: Bubble, now: float, area) -> None:
    lay = bubble_layout(b, area)
    amber = TONES["waiting"]
    if lay.ring:
        _rounded(cr, *lay.ring, 8)
        _stroke(cr, amber, 3)
    title, detail = _card_text(cr, b.text)
    th = title.get_pixel_size()[1]
    left, top, cw, ch = lay.card
    _rounded(cr, left, top, cw, ch, 12)
    cr.set_source_rgba(*CARD)
    cr.fill_preserve()
    cr.set_source_rgba(*BORDER)
    cr.set_line_width(1)
    cr.stroke()
    cr.set_source_rgb(1, 1, 1)
    cr.move_to(left + PAD, top + 12)
    PangoCairo.show_layout(cr, title)
    if detail:
        cr.set_source_rgba(1, 1, 1, 0.72)
        cr.move_to(left + PAD, top + 12 + th + 4)
        PangoCairo.show_layout(cr, detail)
    cx, cy, r = left + cw - PAD - 9, top + 12 + th / title.get_line_count() / 2 + 1, 9
    cr.new_path()
    cr.arc(cx, cy, r, 0, 2 * math.pi)
    cr.set_source_rgba(1, 1, 1, 0.2)
    cr.set_line_width(3)
    cr.stroke()
    cr.new_path()
    cr.arc(cx, cy, r, -math.pi / 2, -math.pi / 2 + 2 * math.pi * b.fraction_left(now))
    cr.set_source_rgb(*rgb(amber))
    cr.stroke()
    if lay.no and lay.yes:
        _button(cr, lay.no, "No", False, amber)
        _button(cr, lay.yes, "Yes", True, amber)


def _pointer(cr, g: Glide, now: float, color: str) -> None:
    x, y = g.at(now)
    k = 1.2 if g.pressed else 1.4
    cr.new_path()
    for i, (px, py) in enumerate(ARROW):
        (cr.move_to if i == 0 else cr.line_to)(x + px * k, y + py * k)
    cr.close_path()
    cr.set_source_rgb(*rgb(color))
    cr.fill_preserve()
    cr.set_source_rgb(1, 1, 1)
    cr.set_line_width(1.5)
    cr.set_line_join(cairo.LineJoin.ROUND)
    cr.stroke()


# ------------------------------------------------------------------ the name tag by the pointer
TAG_PAD_X, TAG_PAD_TOP, TAG_PAD_BOTTOM = 11, 4, 5
TAG_RADIUS, TAG_SHARP = 12, 3
TAG_SHADOW = 8  # room around the tag for its shadow
TAG_FONT, TAG_MONO = "Rubik, Sans", "JetBrains Mono, JetBrainsMono Nerd Font Mono, monospace"


def _tag_layout(cr, label: str, count: int | None):
    layout = PangoCairo.create_layout(cr)
    font = Pango.FontDescription.from_string(TAG_FONT)
    font.set_absolute_size(12.5 * Pango.SCALE)
    font.set_weight(Pango.Weight.MEDIUM)
    layout.set_font_description(font)
    text = _escape(label)
    if count:
        text += f' <span font_family="{TAG_MONO}" size="11500" weight="normal" alpha="75%">· {count}</span>'
    layout.set_markup(text, -1)
    return layout


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def tag_size(label: str, count: int | None = None) -> tuple[float, float]:
    """The tag's own size, without its shadow room."""
    cr = cairo.Context(cairo.ImageSurface(cairo.FORMAT_A8, 1, 1))
    tw, th = _tag_layout(cr, label, count).get_pixel_size()
    return float(tw + 2 * TAG_PAD_X), float(th + TAG_PAD_TOP + TAG_PAD_BOTTOM)


def _round_corners(cr, x, y, w, h, radii) -> None:
    """radii: top-left, top-right, bottom-right, bottom-left."""
    tl, tr, br, bl = radii
    cr.new_sub_path()
    cr.arc(x + w - tr, y + tr, tr, -math.pi / 2, 0)
    cr.arc(x + w - br, y + h - br, br, 0, math.pi / 2)
    cr.arc(x + bl, y + h - bl, bl, math.pi / 2, math.pi)
    cr.arc(x + tl, y + tl, tl, math.pi, 3 * math.pi / 2)
    cr.close_path()


def draw_tag(cr, label: str, kind: str, corner: str, at: tuple[float, float], count: int | None = None,
             scale: float = 1.0, alpha: float = 1.0) -> None:
    """The tag with its top-left corner at `at` (its own size, inside TAG_SHADOW of room). The sharp corner points at
    the pointer, and the tag grows from it."""
    fill, ink_color = name_tag.TONES[kind]
    w, h = tag_size(label, count)
    x, y = at
    radii = [TAG_RADIUS] * 4
    radii[("tl", "tr", "br", "bl").index(corner)] = TAG_SHARP
    ox = x if corner[1] == "l" else x + w
    oy = y if corner[0] == "t" else y + h
    cr.save()
    cr.translate(ox, oy)
    cr.scale(scale, scale)
    cr.translate(-ox, -oy)
    cr.push_group()
    for grow, a in ((4, 0.05), (2.5, 0.08), (1.2, 0.12)):  # a soft shadow: a few wider, fainter copies
        _round_corners(cr, x - grow, y + 2 - grow, w + 2 * grow, h + 2 * grow, [r + grow for r in radii])
        cr.set_source_rgba(0, 0, 0, a)
        cr.fill()
    _round_corners(cr, x, y, w, h, radii)
    cr.set_source_rgb(*rgb(fill))
    cr.fill()
    cr.set_source_rgb(*rgb(ink_color))
    cr.move_to(x + TAG_PAD_X, y + TAG_PAD_TOP)
    PangoCairo.show_layout(cr, _tag_layout(cr, label, count))
    cr.pop_group_to_source()
    cr.paint_with_alpha(alpha)
    cr.restore()
