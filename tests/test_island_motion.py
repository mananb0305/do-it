"""How the island moves: placement just below the bar's band, a closed-form spring that stays inside the bound the guard
and the capture trust, frame-rate independence, reduced motion, and a cross-fade that never doubles text. No GTK."""
import math

import pytest

from do_it.island import Shape
from do_it.island.model import MAX_LINES
from do_it.island.motion import (CARD_H, CARD_RADIUS, CARD_W, COLLAPSE, EXPAND, GAP, LINE_H, PILL_H, SHADOW, TALL_H,
                                    Capsule, Morph, Rect, Screen, capsule_for, fades, overshoot, surface_origin,
                                    surface_size)

DESK = Screen("eDP-1", Rect(0, 0, 1920, 1080), 30)  # this desk: a 30 px quickshell bar
BARE = Screen("HDMI-A-1", Rect(1920, 0, 1440, 900), 0)
SHAPES = (Shape.NONE, Shape.DOT, Shape.PILL, Shape.CARD)


def frames(m: Morph, hz: float, seconds: float = 1.5):
    return [m.t0 + i / hz for i in range(int(seconds * hz) + 1)]


def test_the_pill_and_the_dot_sit_just_below_the_bars_band_top_centre_and_the_card_grows_down_from_there():
    pill, dot, card = (capsule_for(s, DESK).rect for s in (Shape.PILL, Shape.DOT, Shape.CARD))
    for r in (pill, dot):
        assert r.y == DESK.band + GAP, "clear of the bar, so the bar and the island both read"
        assert r.x + r.w / 2 == 960
    assert (pill.w, pill.h, dot.w, card.w, card.h) == (460, 44, 56, 560, 120)
    assert card.y == pill.y and card.x + card.w / 2 == 960
    assert capsule_for(Shape.NONE, DESK).alpha == 0 and capsule_for(Shape.PILL, DESK).radius == pill.h / 2
    bare = capsule_for(Shape.PILL, BARE).rect
    assert bare.y == GAP and bare.x + bare.w / 2 == 1920 + 720


def test_the_pill_clears_a_bar_of_any_height_and_keeps_a_small_gap_from_a_bare_edge():
    tall = Screen("eDP-1", Rect(0, 0, 1920, 1080), 40)
    assert all(capsule_for(s, tall).rect.y >= 40 for s in (Shape.DOT, Shape.PILL, Shape.CARD))
    assert capsule_for(Shape.PILL, Screen("eDP-1", Rect(0, 0, 1920, 1080), 0)).rect.y == GAP == 8


def test_the_surface_is_fixed_and_holds_every_settled_shape_with_its_shadow():
    for screen in (DESK, BARE):
        (w, h), (x, y) = surface_size(screen), surface_origin(screen)
        surface = Rect(x, y, w, h)
        for s in SHAPES:
            r = capsule_for(s, screen).rect
            g = r.grown(SHADOW)
            shadow = Rect(g.x, max(g.y, screen.area.y), g.w, g.y + g.h - max(g.y, screen.area.y))  # none above the edge
            assert surface.covers(shadow), (s, r)


def test_an_expanded_capsule_is_as_wide_as_the_card_grows_down_a_line_at_a_time_and_fits_the_fixed_surface():
    pill = capsule_for(Shape.PILL, DESK).rect
    for n in range(1, MAX_LINES + 1):
        tall, card = capsule_for(Shape.PILL, DESK, n), capsule_for(Shape.CARD, DESK, n)
        assert (tall.rect.w, tall.rect.h, tall.radius) == (CARD_W, TALL_H + n * LINE_H, CARD_RADIUS)
        assert (card.rect.w, card.rect.h) == (CARD_W, CARD_H + (n - 1) * LINE_H), "a card's first line is its own"
        for r in (tall.rect, card.rect):
            assert r.y == pill.y and r.x + r.w / 2 == pill.x + pill.w / 2, "from the pill's top, centred"
    assert capsule_for(Shape.PILL, DESK, 1).rect.h > PILL_H and capsule_for(Shape.CARD, DESK, 1).rect.h == CARD_H
    for screen in (DESK, BARE):
        (w, h), (x, y) = surface_size(screen), surface_origin(screen)
        surface = Rect(x, y, w, h)
        tallest = max((capsule_for(s, screen, n).rect for s in SHAPES for n in range(MAX_LINES + 1)), key=lambda r: r.h)
        g = tallest.grown(SHADOW)
        assert surface.covers(Rect(g.x, max(g.y, y), g.w, g.y + g.h - max(g.y, y))), "none above the edge"
        assert y + h <= tallest.y + tallest.h + 2 * SHADOW, "and no taller"


TALL = [capsule_for(Shape.PILL, DESK), capsule_for(Shape.PILL, DESK, 2), capsule_for(Shape.PILL, DESK, MAX_LINES),
        capsule_for(Shape.CARD, DESK), capsule_for(Shape.CARD, DESK, MAX_LINES), capsule_for(Shape.NONE, DESK)]


@pytest.mark.parametrize("a,b", [(a, b) for a in TALL for b in TALL if a != b])
def test_pill_and_expanded_capsules_morph_on_the_springs_inside_their_published_bound(a, b):
    m = Morph.still(a, 0.0).toward(b, 0.0)
    assert m.spec == (EXPAND if b.rect.w * b.rect.h * b.alpha > a.rect.w * a.rect.h * a.alpha else COLLAPSE)
    for i, now in enumerate(frames(m, 144)):
        bound = m.bound(now)
        for later in frames(m, 144)[i:i + 40]:
            c = m.at(later)
            if c.alpha > 0.01:
                assert bound is not None and bound.covers(c.rect.grown(SHADOW)), (a, b, now, later)
    assert m.settled(m.t0 + 3)


@pytest.mark.parametrize("a,b", [(a, b) for a in SHAPES for b in SHAPES if a is not b])
def test_the_capsule_never_leaves_the_bound_published_at_any_earlier_frame(a, b):
    m = Morph.still(capsule_for(a, DESK), 0.0).toward(capsule_for(b, DESK), 0.0)
    for i, now in enumerate(frames(m, 144)):
        bound = m.bound(now)
        for later in frames(m, 144)[i:i + 40]:
            c = m.at(later)
            if c.alpha > 0.01:
                assert bound is not None and bound.covers(c.rect.grown(SHADOW)), (a, b, now, later)


def test_a_retarget_in_mid_flight_keeps_its_velocity_and_still_stays_inside_its_bound():
    m = Morph.still(capsule_for(Shape.PILL, DESK), 0.0).toward(capsule_for(Shape.CARD, DESK), 0.0)
    before = m.at(0.08)
    back = m.toward(capsule_for(Shape.PILL, DESK), 0.08)
    assert back.at(0.08) == before, "no jump at the retarget"
    assert back.velocity[2] > 0, "still growing for a moment: the velocity was kept"
    assert back.spec == COLLAPSE
    bound = back.bound(0.08)
    for now in frames(back, 240):
        assert bound.covers(back.at(now).rect.grown(SHADOW))


def test_expanding_overshoots_a_little_and_collapsing_not_at_all():
    assert 0 < overshoot(EXPAND) < 0.03 and overshoot(COLLAPSE) == 0
    grow = Morph.still(capsule_for(Shape.PILL, DESK), 0).toward(capsule_for(Shape.CARD, DESK), 0)
    assert grow.spec == EXPAND and max(grow.at(t).rect.h for t in frames(grow, 1000)) > CARD_H
    shrink = grow.toward(capsule_for(Shape.PILL, DESK), 5)
    assert shrink.spec == COLLAPSE
    assert min(shrink.at(t).rect.h for t in frames(shrink, 1000)) >= capsule_for(Shape.PILL, DESK).rect.h - 1e-6


def test_it_settles_in_about_half_a_second_and_progress_runs_from_0_to_1():
    m = Morph.still(capsule_for(Shape.NONE, DESK), 0).toward(capsule_for(Shape.PILL, DESK), 0)
    settle = next(t for t in frames(m, 1000, 3) if m.settled(t))
    assert 0.3 < settle < 0.8, settle
    p = [m.progress(t) for t in frames(m, 144)]
    assert p[0] == 0 and p[-1] == 1 and all(0 <= x <= 1 for x in p)
    assert all(b >= a - 1e-9 for a, b in zip(p, p[1:])), "progress never goes back, overshoot reads 1"
    assert Morph.still(capsule_for(Shape.PILL, DESK), 0).settled(0)


def test_60_and_144_hz_draw_the_same_curve():
    m = Morph.still(capsule_for(Shape.PILL, DESK), 0).toward(capsule_for(Shape.CARD, DESK), 0)
    for t in (i / 60 for i in range(60)):  # every 60 Hz frame is also a time a 144 Hz clock may land on
        assert m.at(t) == m.at(t + 0.0)
    a, b = [m.at(t) for t in frames(m, 60)], {round(t, 9): m.at(t) for t in frames(m, 144)}
    shared = [i / 60 for i in range(0, 91, 5)]  # times both clocks hit (multiples of 1/12 s)
    for t in shared:
        assert m.at(t) == b[round(t, 9)] == a[round(t * 60)]


def test_a_dropped_frame_cannot_make_it_drift():
    m = Morph.still(capsule_for(Shape.DOT, DESK), 0).toward(capsule_for(Shape.CARD, DESK), 0)
    smooth = [m.at(t) for t in frames(m, 144)]
    jumpy = {t: m.at(t) for t in frames(m, 144)[::7]}
    assert all(smooth[i * 7] == c for i, c in enumerate(jumpy.values()))


def test_reduced_motion_snaps_to_the_target():
    m = Morph.still(capsule_for(Shape.PILL, DESK), 0).toward(capsule_for(Shape.CARD, DESK), 0, reduced_motion=True)
    assert m.at(0) == capsule_for(Shape.CARD, DESK) and m.settled(0) and m.progress(0) == 1


def test_fades_never_show_both_faces_at_full_strength():
    for i in range(101):
        old, new = fades(i / 100)
        assert old + new <= 1.0 + 1e-9 and 0 <= old <= 1 and 0 <= new <= 1
    assert fades(0) == (1, 0) and fades(1) == (0, 1)
    assert fades(0.4)[0] == 0 and fades(0.5)[1] == 0, "a moment of neither: the shape carries the change"


def test_hidden_has_no_bound_and_a_rect_snaps_outward_to_the_grid():
    gone = Morph.still(capsule_for(Shape.NONE, DESK), 0)
    assert gone.bound(0) is None
    r = Rect(10.3, 2.2, 100.1, 25.9).snapped_out()
    assert (r.x, r.y, r.w, r.h) == (8, 0, 104, 32) and r.covers(Rect(10.3, 2.2, 100.1, 25.9))
    assert math.isclose(Rect(0, 0, 1, 1).union(Rect(5, 5, 1, 1)).w, 6)
