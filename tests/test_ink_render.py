import pytest

from do_it import ink
from do_it.act.mapping import Mapping
from do_it.commands import parse_all

try:
    import cairo

    from do_it.ink import render
except (ImportError, ValueError):
    render = None
pytestmark = pytest.mark.skipif(render is None, reason="pycairo and PangoCairo are not installed")

LEFT = (0.0, 0.0, 400.0, 300.0)
RIGHT = (400.0, 0.0, 400.0, 300.0)
WHOLE = Mapping(800, 300, 0.0, 0.0, 800.0, 300.0)


def paint(scene, views=ink.Views(), now=1.0, area=LEFT):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, int(area[2]), int(area[3]))
    render.draw(cairo.Context(surface), scene, views, now, area)
    surface.flush()
    return surface


def px(surface, x, y):
    """(r, g, b, a) at a pixel, un-premultiplied, 0-255."""
    i = y * surface.get_stride() + x * 4
    b, g, r, a = surface.get_data()[i:i + 4]
    return (0, 0, 0, 0) if a == 0 else (round(r * 255 / a), round(g * 255 / a), round(b * 255 / a), a)


def near(c, hex_color, tol=40):
    want = tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return all(abs(a - b) <= tol for a, b in zip(c[:3], want))


def scene(text, now=0.0):
    return ink.Scene().apply(parse_all(text, width=800, height=300), WHOLE, now)


def opaque(surface, box):
    x0, y0, x1, y1 = box
    return sum(px(surface, x, y)[3] > 0 for x in range(x0, x1) for y in range(y0, y1))


def test_nothing_drawn_is_fully_transparent():
    s = paint(ink.Scene())
    assert opaque(s, (0, 0, 400, 300)) == 0


def test_a_ring_is_drawn_round_its_point_in_its_colour_and_leaves_the_middle_clear():
    s = paint(scene("color red\ncircle 200 150 40\n"))
    edge = px(s, 240, 150)
    assert edge[3] > 200 and near(edge, "#ea4335")
    assert px(s, 200, 150)[3] == 0


def test_each_monitor_draws_only_what_is_on_it():
    sc = scene("circle 600 150 40\n")
    assert opaque(paint(sc, area=LEFT), (0, 0, 400, 300)) == 0
    right = paint(sc, area=RIGHT)
    assert px(right, 240, 150)[3] > 200 and near(px(right, 240, 150), ink.DEFAULT_COLOR)


def test_a_fading_ring_is_drawn_fainter():
    sc = scene("circle 200 150 40\n")
    full = px(paint(sc, now=1.0), 240, 150)[3]
    half = px(paint(sc, now=ink.SHAPE_TTL_S - ink.FADE_OUT_S / 2), 240, 150)[3]
    assert 0.3 * full < half < 0.7 * full
    assert opaque(paint(sc, now=ink.SHAPE_TTL_S), (0, 0, 400, 300)) == 0


def test_a_label_sits_above_its_point_and_flips_below_at_the_top_edge():
    above = paint(scene('point 200 150 "Aesha"\n'))
    assert opaque(above, (150, 105, 250, 140)) > 200 and opaque(above, (150, 162, 250, 200)) == 0
    below = paint(scene('point 200 10 "Aesha"\n'))
    assert opaque(below, (150, 22, 250, 50)) > 200


def text(window, area=(0.0, 0.0, 800.0, 300.0)):
    sc = ink.Scene().apply(parse_all('text "Press Save"\n', width=800, height=300), WHOLE, 0.0, window=window)
    return paint(sc, area=area)


def test_text_without_an_active_window_is_large_at_the_top_centre():
    s = paint(scene('text "Press Save, then close the tab"\n'), area=(0.0, 0.0, 800.0, 300.0))
    top = int(render.BAR_CLEARANCE)
    assert opaque(s, (300, top, 500, top + 50)) > 1000 and opaque(s, (0, top + 100, 800, 300)) == 0
    assert opaque(s, (0, 0, 800, top)) == 0, "the bar stays clear"


def test_text_sits_beside_the_active_window():
    right_of = text((20.0, 120.0, 300.0, 170.0))
    assert opaque(right_of, (330, 120, 500, 160)) > 1000, "to the right of the window, level with its top"
    assert opaque(right_of, (0, 0, 330, 300)) == 0, "the window stays clear"
    left_of = text((480.0, 120.0, 300.0, 170.0))
    assert opaque(left_of, (300, 120, 470, 160)) > 1000 and opaque(left_of, (480, 0, 800, 300)) == 0


def test_text_over_a_window_with_no_room_beside_it_sits_at_its_top_centre():
    s = text((0.0, 100.0, 800.0, 200.0))
    assert opaque(s, (300, 110, 500, 160)) > 1000 and opaque(s, (0, 0, 800, 100)) == 0


def test_text_stays_on_the_screen_the_model_saw():
    sc = ink.Scene().apply(parse_all('text "Press Save"\n', width=400, height=300),
                           Mapping(400, 300, 400.0, 0.0, 400.0, 300.0), 0.0)
    assert opaque(paint(sc, area=LEFT), (0, 0, 400, 300)) == 0
    assert opaque(paint(sc, area=RIGHT), (0, 0, 400, 300)) > 1000


def test_do_its_arrow_is_drawn_where_the_glide_has_reached():
    g = ink.Glide((50.0, 50.0), (300.0, 200.0), t0=0.0, dur_s=0.1, pressed=False)
    moving = paint(ink.Scene(), ink.Views(pointer=g), now=0.0)
    arrived = paint(ink.Scene(), ink.Views(pointer=g), now=0.2)
    assert opaque(moving, (50, 50, 62, 66)) > 20 and opaque(moving, (300, 200, 312, 216)) == 0
    assert opaque(arrived, (300, 200, 312, 216)) > 20 and opaque(arrived, (50, 50, 62, 66)) == 0


def test_the_confirm_bubble_rings_its_target_and_shows_what_will_happen():
    b = ink.Bubble((150.0, 140.0, 80.0, 24.0), "Send this email to Jev", deadline=5.0, total_s=10.0)
    s = paint(ink.Scene(), ink.Views(bubble=b), now=1.0)
    assert px(s, 146, 152)[3] > 150, "ring just outside the target's left edge"
    assert px(s, 190, 152)[3] == 0, "the target itself stays visible"
    assert opaque(s, (100, 170, 300, 260)) > 500, "the card below the target"


def question(**kw):
    return ink.Bubble((150.0, 140.0, 80.0, 24.0), "Send this?\nClick \"Send\" in Gmail", deadline=5.0, total_s=10.0,
                      ticket=3, answerable=True, **kw)


def inside(inner, outer):
    return (inner[0] >= outer[0] and inner[1] >= outer[1] and inner[0] + inner[2] <= outer[0] + outer[2]
            and inner[1] + inner[3] <= outer[1] + outer[3])


def test_the_question_has_a_yes_and_a_no_button_on_its_card_clear_of_its_target():
    lay = render.bubble_layout(question(), LEFT)
    assert lay.yes and lay.no and inside(lay.yes, lay.card) and inside(lay.no, lay.card) and inside(lay.card, LEFT)
    assert lay.yes[0] > lay.no[0] + lay.no[2]
    for button in (lay.yes, lay.no):
        assert button[2] >= 56 and button[3] >= 28, "big enough to hit"
        assert not (button[0] < 230 and button[0] + button[2] > 150 and button[1] < 164 and button[1] + button[3] > 140)
    s = paint(ink.Scene(), ink.Views(bubble=question()))
    yes = (int(lay.yes[0] + lay.yes[2] / 2), int(lay.yes[1] + lay.yes[3] - 4))
    assert px(s, *yes)[3] > 200, "the Yes button is painted"
    assert px(s, 190, 152)[3] == 0, "the target stays visible"


def test_a_key_press_question_hangs_at_a_point_with_no_ring_round_the_window():
    b = ink.Bubble((200.0, 108.0, 0.0, 0.0), "Send this?\nPress Ctrl+Enter", 5.0, 10.0, ticket=3, answerable=True)
    lay = render.bubble_layout(b, LEFT)
    assert lay.ring is None and lay.card[1] >= 108
    s = paint(ink.Scene(), ink.Views(bubble=b))
    assert opaque(s, (0, 0, 400, 100)) == 0, "nothing drawn out in the window"


def test_the_card_has_a_thin_light_border_and_a_lighter_smaller_detail_under_the_question():
    lay = render.bubble_layout(question(), LEFT)
    s = paint(ink.Scene(), ink.Views(bubble=question()))
    cx, top = int(lay.card[0] + lay.card[2] / 2), int(lay.card[1])
    edge, inner = px(s, cx, top), px(s, cx, top + 3)
    assert edge[0] > inner[0] + 20, "the one pixel border is lighter than the card"
    title, detail = render._card_text(cairo.Context(cairo.ImageSurface(cairo.FORMAT_A8, 1, 1)), question().text)
    assert detail.get_pixel_size()[1] < title.get_pixel_size()[1]
    assert "Send this?" not in question().text.partition("\n")[2]


def test_a_question_that_cannot_be_accepted_has_no_buttons():
    b = ink.Bubble((150.0, 140.0, 80.0, 24.0), "Send this?\nTest mode", 5.0, 10.0, ticket=3, answerable=False)
    lay = render.bubble_layout(b, LEFT)
    assert lay.yes is None and lay.no is None


def test_the_question_is_drawn_only_on_the_monitor_that_holds_its_target():
    assert opaque(paint(ink.Scene(), ink.Views(bubble=question()), area=LEFT), (0, 0, 400, 300)) > 1000
    assert opaque(paint(ink.Scene(), ink.Views(bubble=question()), area=RIGHT), (0, 0, 400, 300)) == 0


def test_the_agents_banner_sits_just_below_the_bar_and_never_down_on_the_islands_pill():
    from do_it.island import Shape
    from do_it.island.motion import Rect, Screen, capsule_for

    screen = (0.0, 0.0, 1920.0, 1080.0)
    dock = Screen("eDP-1", Rect(*screen), render.BAR_BAND, 0, 1080.0 - render.USUAL_DOCK_H)
    pill = capsule_for(Shape.PILL, dock).rect
    top = render.BAR_BAND
    assert top < render._banner_at(ink.Banner("Now close the tab", screen, None), 400, 60)[1] <= top + 16, \
        "back near the bar: the island is at the bottom now"
    assert render._banner_at(ink.Banner("x", screen, (0.0, 0.0, 1920.0, 1080.0)), 400, 60)[1] >= top, "maximized"
    assert render._banner_at(ink.Banner("x", screen, (100.0, 0.0, 800.0, 600.0)), 400, 60) == (916.0, render.BAR_CLEARANCE)
    assert render._banner_at(ink.Banner("x", screen, (100.0, 300.0, 800.0, 600.0)), 400, 60)[1] == 300, \
        "lower down it still sits level with its window"
    for window in ((100.0, 1000.0, 800.0, 80.0), (700.0, 990.0, 500.0, 90.0), (0.0, 1050.0, 1920.0, 30.0)):
        for h in (60, 140):
            x, y = render._banner_at(ink.Banner("x", screen, window), 400, h)
            assert y + h + 12 <= pill.y, ("a window at the bottom: the banner stays above the island", window, h)
    for height in (720.0, 1440.0):
        tall = (0.0, 0.0, 2560.0, height)
        island = capsule_for(Shape.PILL, Screen("DP-1", Rect(*tall), 30, 0, height - render.USUAL_DOCK_H)).rect
        assert render._banner_at(ink.Banner("x", tall, (0.0, height - 40, 900.0, 40.0)), 400, 60)[1] + 60 < island.y