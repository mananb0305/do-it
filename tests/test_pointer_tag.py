"""The name tag by the pointer: what it says, where it goes, when it shows. No GTK here."""
import pytest

from do_it.ink import tag

SCREEN = (0.0, 0.0, 1920.0, 1080.0)
SIZE = (120.0, 26.0)


@pytest.mark.parametrize("step,expected", [
    ("Clicked", ("Clicking", "acting")),
    ("Typed hello world", ("Typing hello world", "acting")),
    ("Pressed Enter", ("Pressing Enter", "acting")),
    ("Right-clicked", ("Right-clicking", "acting")),
    ("Double-clicked", ("Double-clicking", "acting")),
    ("Scrolled", ("Scrolling", "acting")),
    ("Moved the pointer", ("Moving the pointer", "acting")),
    ("Clicked, Typed hi, Pressed Enter", ("Pressing Enter", "acting")),
    ("Repeating by itself: click like 10 20 for 30s", ("Clicking by itself", "order")),
    ("Repeating by itself: press Space when heard at 1 1 for 9s", ("Pressing Space by itself", "order")),
    ("Opened Files", None),
    ("", None),
])
def test_a_step_is_said_as_what_is_happening_now(step, expected):
    assert tag.now_doing(step) == expected


def test_a_standing_order_carries_its_count():
    assert tag.label_text("Clicking by itself", 342) == "Clicking by itself · 342"
    assert tag.label_text("Clicking by itself", 0) == "Clicking by itself"
    assert tag.label_text("Clicking", None) == "Clicking"


def test_the_tag_sits_below_and_right_of_the_pointer_with_its_sharp_corner_toward_it():
    p = tag.place((500, 400), SIZE, SCREEN)
    assert (p.x, p.y, p.corner) == (500 + tag.DX, 400 + tag.DY, "tl")


@pytest.mark.parametrize("at,corner", [
    ((1900, 400), "tr"),  # no room on the right: to the left of the pointer
    ((500, 1070), "bl"),  # no room below: above it
    ((1910, 1075), "br"),  # in the corner: above and to the left
    ((5, 5), "tl"),
])
def test_the_tag_flips_to_the_side_of_the_pointer_that_has_room(at, corner):
    p = tag.place(at, SIZE, SCREEN)
    assert p.corner == corner
    assert p.x >= tag.EDGE and p.y >= tag.EDGE
    assert p.x + SIZE[0] <= 1920 - tag.EDGE and p.y + SIZE[1] <= 1080 - tag.EDGE


def test_the_tag_never_leaves_the_screen_wherever_the_pointer_goes():
    for x in range(-50, 1971, 37):
        for y in range(-50, 1131, 41):
            p = tag.place((x, y), SIZE, SCREEN)
            assert tag.EDGE <= p.x <= 1920 - SIZE[0] - tag.EDGE and tag.EDGE <= p.y <= 1080 - SIZE[1] - tag.EDGE


def test_on_a_second_monitor_the_tag_stays_on_the_monitor_the_pointer_is_on():
    right = (1920.0, 0.0, 1920.0, 1080.0)
    p = tag.place((3830, 500), SIZE, right)
    assert p.x + SIZE[0] <= 3840 - tag.EDGE and p.x >= 1920 + tag.EDGE and p.corner == "tr"


def test_a_tag_wider_than_the_screen_still_starts_on_it():
    assert tag.place((10, 10), (5000, 26), SCREEN).x == tag.EDGE


def _island():
    from do_it.island import Shape
    from do_it.island.motion import SHADOW, Rect, Screen, capsule_for

    r = capsule_for(Shape.PILL, Screen("eDP-1", Rect(*SCREEN), 30, 0, 1022.0)).rect.grown(SHADOW)
    return (r.x, r.y, r.w, r.h)


def _over(p, size, r) -> bool:
    return p.x < r[0] + r[2] and r[0] < p.x + size[0] and p.y < r[1] + r[3] and r[1] < p.y + size[1]


def test_the_tag_never_lands_under_the_island_at_the_bottom():
    island = _island()
    x0, y0, w, h = island
    assert _over(tag.place((900, y0 - 30), SIZE, SCREEN), SIZE, island), "without being told, it would"
    for x in range(int(x0) - 150, int(x0 + w) + 50, 23):
        for y in range(int(y0) - 120, 1080, 9):
            p = tag.place((x, y), SIZE, SCREEN, island)
            assert not _over(p, SIZE, island), (x, y, p)
            assert tag.EDGE <= p.y <= 1080 - SIZE[1] - tag.EDGE
    p = tag.place((900, y0 - 30), SIZE, SCREEN, island)
    assert p.corner[0] == "b" and p.y + SIZE[1] <= y0, "above the pointer, which is above the island"
    assert tag.place((300, 500), SIZE, SCREEN, island) == tag.place((300, 500), SIZE, SCREEN), "elsewhere: as before"


def test_a_docked_tag_takes_no_side_that_is_under_the_island():
    island = _island()
    region = (860.0, 700.0, 200.0, 240.0)  # just above the island: "below the region" would land on it
    spot = tag.dock(region, SIZE, SCREEN, island)
    assert spot is not None and not _over(spot, SIZE, island)


def test_the_tag_appears_with_a_small_overshoot_and_leaves_faster_than_it_came():
    t = tag.NameTag()
    assert not t.visible(0.0) and t.opacity(0.0) == 0
    t.show("Clicking", "acting", 10.0)
    assert t.visible(10.0) and t.opacity(10.0) == 0 and t.scale(10.0) == pytest.approx(tag.ENTER_SCALE)
    assert 0 < t.opacity(10.05) < 1 and t.animating(10.05)
    assert t.opacity(10.3) == 1 and not t.animating(10.3)
    peak = max(t.scale(10 + i / 1000) for i in range(0, 300))
    assert 0.02 < (peak - 1) / (1 - tag.ENTER_SCALE) < 0.06, "one 4 percent bounce of the way it travels"
    assert t.scale(10.5) == pytest.approx(1.0)
    t.hide(11.0)
    assert 0 < t.opacity(11.09) < 1 and t.animating(11.09)
    assert not t.visible(11.0 + tag.LEAVE_S) and tag.LEAVE_S < tag.ENTER_S


def test_a_stop_turns_a_shown_tag_into_the_stopped_one_in_the_same_instant_and_holds_it_a_moment():
    t = tag.NameTag()
    t.show("Clicking Send", "acting", 10.0)
    assert t.stop(10.4)
    assert (t.kind, t.label, t.opacity(10.4)) == ("stopped", tag.STOPPED_TEXT, 1.0)
    assert t.visible(10.4 + tag.HOLD_STOPPED_S - 0.01)
    assert t.wake_at(10.5) == 10.4 + tag.HOLD_STOPPED_S
    assert not t.visible(10.4 + tag.HOLD_STOPPED_S + tag.LEAVE_S)


def test_a_stop_with_no_tag_up_shows_nothing():
    t = tag.NameTag()
    assert not t.stop(5.0) and not t.visible(5.0)


def test_a_tag_that_was_leaving_comes_back_stopped_if_the_stop_beat_its_fade():
    t = tag.NameTag()
    t.show("Typing", "acting", 1.0)
    t.hide(2.0)
    assert t.stop(2.1) and t.kind == "stopped" and t.opacity(2.1) == 1.0


def test_a_new_step_while_one_is_leaving_takes_the_tag_back_without_a_new_entrance_if_it_is_still_up():
    t = tag.NameTag()
    t.show("Clicking", "acting", 1.0)
    t.hide(2.0)
    t.show("Typing", "acting", 2.05)
    assert t.label == "Typing" and t.leaving is None and t.visible(2.05)


def test_changing_the_words_of_a_shown_tag_does_not_replay_the_entrance():
    t = tag.NameTag()
    t.show("Clicking", "acting", 1.0)
    t.show("Typing", "acting", 3.0)
    assert t.opacity(3.0) == 1 and t.scale(3.0) == pytest.approx(1.0)


def test_a_tag_with_nothing_new_to_say_goes_by_itself_and_a_new_word_holds_it_longer():
    t = tag.NameTag()
    t.show("Clicking", "acting", 10.0, hold_s=tag.HOLD_S)
    assert t.wake_at(10.0) == 10.0 + tag.HOLD_S
    t.show("Typing", "acting", 11.0, hold_s=tag.HOLD_S)
    assert t.visible(10.0 + tag.HOLD_S + 0.5), "the first hold would have ended by now"
    assert not t.visible(11.0 + tag.HOLD_S + tag.LEAVE_S + 0.01)


def test_a_tag_that_is_still_true_is_kept_and_one_that_waits_for_the_user_stays_until_told():
    t = tag.NameTag()
    t.show("Clicking by itself", "order", 0.0, hold_s=tag.HOLD_S)
    t.keep(2.0)
    assert t.until == 2.0 + tag.HOLD_S
    w = tag.NameTag()
    w.show(tag.WAITING_TEXT, "waiting", 0.0)
    assert w.visible(1000.0) and w.wake_at(0.0) is None
    w.hide(1000.0)
    assert not w.visible(1000.0 + tag.LEAVE_S)


def test_a_stopped_tag_is_not_hidden_by_the_idle_that_follows_the_stop():
    t = tag.NameTag()
    t.show("Clicking", "acting", 0.0, hold_s=tag.HOLD_S)
    t.stop(1.0)
    t.hide(1.01)
    assert t.visible(1.0 + tag.HOLD_STOPPED_S - 0.05) and t.kind == "stopped"


def test_the_tag_glides_to_its_place_instead_of_jumping():
    f = tag.Follow()
    assert f.step(0.0, (100.0, 100.0)) == (100.0, 100.0), "the first place is taken at once"
    x1 = f.step(0.016, (300.0, 100.0))[0]
    x2 = f.step(0.032, (300.0, 100.0))[0]
    assert 100 < x1 < x2 < 300
    for i in range(3, 60):
        at = f.step(0.016 * i, (300.0, 100.0))
    assert at == (300.0, 100.0) and f.settled((300.0, 100.0))


def test_a_slow_frame_does_not_overshoot():
    f = tag.Follow()
    f.step(0.0, (0.0, 0.0))
    assert f.step(5.0, (100.0, 0.0))[0] <= 100.0


# ------------------------------------------------------------------ drawn
try:
    import cairo

    from do_it.ink import render
except (ImportError, ValueError):
    render = None


def _paint(corner="tl", **kw):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 260, 80)
    cr = cairo.Context(surface)
    render.draw_tag(cr, kw.pop("label", "Clicking Send"), kw.pop("kind", "acting"), corner, (20, 20), **kw)
    surface.flush()
    return surface


def _px(surface, x, y):
    i = y * surface.get_stride() + x * 4
    b, g, r, a = surface.get_data()[i:i + 4]
    return (r, g, b, a)


@pytest.mark.skipif(render is None, reason="pycairo and PangoCairo are not installed")
def test_the_tag_is_marigold_while_it_acts_and_red_once_stopped():
    w, h = render.tag_size("Clicking Send")
    assert 80 < w < 200 and 20 < h < 34
    acting = _paint()
    assert _px(acting, 24, 36)[3] == 255 and _px(acting, 24, 36)[:3] == (255, 194, 61)
    red = _paint(kind="stopped", label=tag.STOPPED_TEXT)
    assert _px(red, 24, 36)[:3] == (255, 107, 87)


@pytest.mark.skipif(render is None, reason="pycairo and PangoCairo are not installed")
def test_the_corner_toward_the_pointer_is_the_sharp_one():
    w, h = render.tag_size("Clicking Send")
    spot = {"tl": (21, 21), "tr": (20 + int(w) - 2, 21), "bl": (21, 20 + int(h) - 2),
            "br": (20 + int(w) - 2, 20 + int(h) - 2)}  # one pixel in from each corner
    for corner in spot:
        s = _paint(corner)
        assert _px(s, *spot[corner])[3] > 200, f"{corner}: the sharp corner is filled"
        for other in (c for c in spot if c != corner):
            assert _px(s, *spot[other])[3] < 100, f"{corner}: the {other} corner is round"


@pytest.mark.skipif(render is None, reason="pycairo and PangoCairo are not installed")
def test_the_tag_fades_with_its_alpha_and_a_count_makes_it_wider():
    assert _px(_paint(alpha=0.5), 24, 36)[3] == pytest.approx(128, abs=2)
    assert render.tag_size("Clicking by itself", 342)[0] > render.tag_size("Clicking by itself")[0]


@pytest.mark.skipif(render is None, reason="pycairo and PangoCairo are not installed")
def test_a_label_with_markup_characters_is_drawn_as_it_is():
    assert render.tag_size("Typing <b>&")[0] > 40


def _apart(a, b):
    return a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]


AREA = (0.0, 0.0, 1920.0, 1080.0)
TAG = (340.0, 60.0)


@pytest.mark.parametrize("region", [
    (900, 500, 300, 300), (0, 0, 300, 300), (1620, 780, 300, 300), (0, 0, 1920, 100), (800, 0, 150, 1080),
    (0, 400, 1920, 60), (10, 10, 150, 150), (1500, 900, 400, 170)])
def test_the_docked_tag_is_outside_the_region_on_the_screen_and_apart_from_it(region):
    spot = tag.dock(region, TAG, AREA)
    assert spot is not None
    rect = (spot.x, spot.y, *TAG)
    assert _apart(rect, region)
    assert AREA[0] <= rect[0] and rect[0] + rect[2] <= AREA[2] and AREA[1] <= rect[1] and rect[1] + rect[3] <= AREA[3]


def test_the_docked_tag_prefers_above_then_below_then_beside():
    above = tag.dock((900, 500, 300, 300), TAG, AREA)
    assert above.y + TAG[1] < 500 and above.x == 900 + 150 - 170, "centred over the region's top edge"
    assert tag.dock((900, 0, 300, 300), TAG, AREA).y > 300, "no room above: below"
    side = tag.dock((800, 0, 150, 1080), TAG, AREA)
    assert side.x + TAG[0] < 800 or side.x > 950, "no room above or below: beside"


def test_with_no_side_free_there_is_no_tag():
    assert tag.dock((0, 0, 1920, 1080), TAG, AREA) is None
    assert tag.dock((0, 0, 1900, 1080), TAG, AREA) is None, "a sliver of 20 px is not room for a 340 px tag"


# ------------------------------------------------------------------ Do It's own cursor
def test_do_its_cursor_fades_in_as_it_sets_off_stays_while_it_acts_and_fades_after_a_moment_idle():
    from do_it.act.glide import IDLE_S, Glide
    from do_it.ink import cursor

    g = Glide.to((0.0, 0.0), (400.0, 0.0), 10.0)
    assert cursor.opacity(g, None, 10.0, 10.0) == 0 and cursor.up(g, None, 10.0), "on screen from its first frame"
    assert cursor.opacity(g, None, 10.0, 10.0 + cursor.ENTER_S + 1e-6) == 1
    assert cursor.opacity(g, g.end + 1.0, 10.0, g.end + 1.0 + IDLE_S - 0.01) == 1, "a pointer act keeps it up"
    half = cursor.opacity(g, None, 10.0, g.end + IDLE_S + cursor.FADE_S / 2)
    assert 0.4 < half < 0.6 and cursor.up(g, None, g.end + IDLE_S + cursor.FADE_S - 0.01)
    assert not cursor.up(g, None, g.end + IDLE_S + cursor.FADE_S) and cursor.opacity(None, None, None, 0.0) == 0


def test_a_press_sends_out_a_ring_that_grows_fades_and_stays_inside_the_cursors_box():
    from do_it.ink import cursor

    press = (5.0, (100.0, 100.0))
    rings = [cursor.ripple(press, 5.0 + cursor.RIPPLE_S * k / 10) for k in range(10)]
    radii, alphas = [r[1] for r in rings], [r[2] for r in rings]
    assert radii == sorted(radii) and alphas == sorted(alphas, reverse=True)
    assert cursor.ripple(press, 5.0 + cursor.RIPPLE_S + 1e-6) is None and cursor.ripple(None, 0.0) is None
    x, y, w, h = cursor.box((100.0, 100.0))
    assert x <= 100 - cursor.RIPPLE_TO - 2 and x + w >= 100 + cursor.RIPPLE_TO + 2 and w == h
    assert cursor.press_scale(press, 5.0 + cursor.PRESS_S / 2) == pytest.approx(cursor.PRESS_SCALE)
    assert cursor.press_scale(press, 5.0 + cursor.PRESS_S + 1e-6) == 1.0


def test_do_its_cursor_is_a_marigold_dart_drawn_at_its_hot_spot():
    import cairo

    from do_it.ink import cursor, render

    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 60, 60)
    cr = cairo.Context(surf)
    cursor.draw(cr, (20.0, 20.0), 1.0)
    surf.flush()
    data, stride = surf.get_data(), surf.get_stride()

    def px(x, y):
        b, g, r, a = data[y * stride + 4 * x: y * stride + 4 * x + 4]
        return r, g, b, a

    fill = tuple(round(c * 255) for c in render.rgb(cursor.FILL))
    assert max(abs(a - b) for a, b in zip(px(24, 29)[:3], fill)) <= 2, "filled with the tag's marigold"
    assert px(10, 10)[3] == 0 and px(50, 50)[3] == 0, "nothing far from the hot spot"
