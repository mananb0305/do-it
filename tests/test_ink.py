import pytest

from do_it import ink
from do_it.act.mapping import Mapping
from do_it.commands import parse_all

RIGHT = Mapping(1280, 800, 1920.0, 0.0, 2560.0, 1600.0)


def lines(text):
    return parse_all(text, width=1280, height=800)


def drawn(text, now=0.0, scene=None):
    return (scene or ink.Scene()).apply(lines(text), RIGHT, now)


def only(scene, kind):
    marks = [i.mark for i in scene.items if isinstance(i.mark, kind)]
    assert len(marks) == 1, scene.items
    return marks[0]


def test_shapes_land_on_the_screen_point_the_model_saw():
    s = drawn("circle 640 400 20\narrow 0 0 640 400\nhighlight 100 100 50 25\n")
    ring = only(s, ink.Ring)
    assert ring.at == pytest.approx((1920 + 1281, 801), abs=1) and ring.r == pytest.approx(40)
    arrow = only(s, ink.Arrow)
    assert arrow.a == pytest.approx((1921, 1), abs=1) and arrow.b == pytest.approx(ring.at, abs=0.1)
    box = only(s, ink.Highlight)
    assert (box.x, box.y, box.w, box.h) == pytest.approx((1920 + 200, 200, 100, 50), abs=2)


def test_color_applies_to_what_is_drawn_after_it_and_survives_clear():
    s = drawn("circle 10 10 5\ncolor red\ncircle 20 20 5\n")
    assert [i.color for i in s.items] == [ink.DEFAULT_COLOR, "#ea4335"]
    s = s.apply(lines("clear\ncircle 30 30 5\n"), RIGHT, 1.0)
    assert [i.color for i in s.items] == ["#ea4335"]


def test_shapes_fade_in_quickly_hold_then_fade_out_and_go():
    s = drawn("circle 10 10 5\n", now=100.0)
    (item,) = s.items
    assert item.opacity(100.0) == 0
    assert item.opacity(100.0 + ink.FADE_IN_S) == 1
    assert item.opacity(103.0) == 1
    assert 0 < item.opacity(100.0 + ink.SHAPE_TTL_S - ink.FADE_OUT_S / 2) < 1
    assert item.opacity(100.0 + ink.SHAPE_TTL_S) == 0
    assert s.alive(103.0).items and not s.alive(100.0 + ink.SHAPE_TTL_S).items


ONE = Mapping(1280, 800, 0.0, 0.0, 1280.0, 800.0)  # 1 pixel is 1 point
TWO = Mapping(1280, 800, 0.0, 0.0, 2560.0, 1600.0)  # 1 pixel is 2 points


def labels(mapping, *batches):
    scene = ink.Scene()
    for i, text in enumerate(batches):
        scene = scene.apply(lines(text), mapping, float(i))
    return sorted(i.mark.text for i in scene.items if i.mark.text)


@pytest.mark.parametrize("mapping, nudge", [(ONE, 4), (TWO, 2)])
def test_a_score_drawn_again_on_the_same_spot_replaces_the_old_one(mapping, nudge):
    assert labels(mapping, 'point 100 50 "Alex 2"\n', f'point {100 + nudge} 50 "Alex 3"\n') == ["Alex 3"]


@pytest.mark.parametrize("mapping", [ONE, TWO])
def test_labels_that_are_merely_close_stay(mapping):
    assert labels(mapping, 'point 100 50 "Bold"\n', 'point 130 50 "Italic"\n') == ["Bold", "Italic"]
    assert labels(mapping, 'point 100 50 "Step 1"\n', 'point 100 75 "Step 2"\n') == ["Step 1", "Step 2"]
    assert labels(mapping, 'point 100 50 "Alex 2"\npoint 160 50 "Sam 1"\n', 'point 160 50 "Sam 2"\n') == ["Alex 2", "Sam 2"]
    assert labels(mapping, 'point 100 50 "Alex 2"\npoint 125 50 "Sam 1"\n') == ["Alex 2", "Sam 1"]


def test_an_empty_pointer_label_replaces_nothing_and_is_replaced_by_nothing():
    assert labels(ONE, 'point 100 50 "Alex 2"\n', 'point 100 50 ""\n') == ["Alex 2"]


def test_replaced_by_answers_yes_or_no():
    scene = drawn('point 100 50 "Alex 2"\npoint 300 50 "Sam 1"\ncircle 10 10 5\n')
    new = drawn('point 101 50 "Alex 3"\n').items[0]
    assert [i.replaced_by(new) for i in scene.items] == [True, False, False]


def test_a_label_sits_on_its_point_and_moves_when_reissued():
    s = drawn('point 100 50 "Aesha"\npoint 300 50 "Jev"\n')
    s = s.apply(lines('point 120 60 "Aesha"\n'), RIGHT, 1.0)
    tags = {i.mark.text: i.mark.at for i in s.items}
    assert tags == {"Aesha": pytest.approx((1920 + 241, 121), abs=1), "Jev": pytest.approx((1920 + 601, 101), abs=1)}
    assert all(i.opacity(500.0) == 1 for i in s.items), "labels stay while the request runs"
    assert not s.apply(lines("clear\n"), RIGHT, 2.0).items


def test_a_point_without_a_label_is_a_marker_that_fades_like_a_shape():
    (item,) = drawn("point 100 50\n").items
    assert item.mark.text == "" and item.opacity(ink.SHAPE_TTL_S) == 0


def test_text_is_one_banner_for_the_screen_the_model_saw_and_the_active_window():
    s = drawn('text "Press Save"\n')
    s = s.apply(lines('text "Now close the tab"\n'), RIGHT, 1.0, window=(2000.0, 100.0, 800.0, 600.0))
    banner = only(s, ink.Banner)
    assert banner.text == "Now close the tab" and banner.screen == (1920.0, 0.0, 2560.0, 1600.0)
    assert banner.window == (2000.0, 100.0, 800.0, 600.0)
    assert only(drawn('text "Press Save"\n'), ink.Banner).window is None


def test_when_the_request_ends_labels_and_text_stay_as_long_as_they_take_to_read_then_go():
    s = drawn('point 100 50 "Aesha"\ntext "Now close the tab and open Downloads from the menu on the left"\n'
              "circle 10 10 5\n")
    s = s.ended(1.0)
    tag, banner, ring = s.items
    assert ring.until == ink.SHAPE_TTL_S, "shapes keep their own time"
    assert tag.until == 1.0 + ink.reading_s("Aesha") and banner.until > tag.until + 1.0
    assert not s.alive(1.0 + 30.0).items


def test_non_drawing_lines_draw_nothing():
    assert len(ink.Scene().apply(lines('circle 1 1 1\nclick 5 5\ntext "hi"\n'), RIGHT, 0.0).items) == 2


def test_the_newest_marks_win_when_a_model_draws_without_end():
    s = drawn("".join(f"circle {i} 10 3\n" for i in range(ink.MAX_ITEMS + 10)))
    assert len(s.items) == ink.MAX_ITEMS and s.items[-1].mark.at[0] == pytest.approx(1920 + 2 * (ink.MAX_ITEMS + 9) + 1)


def test_frames_run_only_while_something_moves_and_wake_for_the_next_fade():
    s = drawn("circle 10 10 5\n", now=100.0)
    assert ink.next_frame(s, ink.Views(), 100.05) == 100.05, "fading in"
    assert ink.next_frame(s, ink.Views(), 101.0) == 100.0 + ink.SHAPE_TTL_S - ink.FADE_OUT_S, "still: wake to fade"
    fading = 100.0 + ink.SHAPE_TTL_S - ink.FADE_OUT_S / 2
    assert ink.next_frame(s, ink.Views(), fading) == fading
    assert ink.next_frame(s, ink.Views(), 100.0 + ink.SHAPE_TTL_S) is None, "gone"


def test_a_label_that_stays_needs_no_frames_after_it_fades_in():
    s = drawn('point 100 50 "Aesha"\n', now=100.0)
    assert ink.next_frame(s, ink.Views(), 101.0) is None


def test_a_glide_and_a_countdown_need_frames_only_while_they_move():
    g = ink.Glide((0.0, 0.0), (10.0, 10.0), t0=10.0, dur_s=0.2, pressed=False)
    assert ink.next_frame(ink.Scene(), ink.Views(pointer=g), 10.1) == 10.1
    assert ink.next_frame(ink.Scene(), ink.Views(pointer=g), 10.3) is None
    b = ink.Bubble((0.0, 0.0, 1.0, 1.0), "Send", deadline=20.0, total_s=5.0)
    assert ink.next_frame(ink.Scene(), ink.Views(bubble=b), 19.0) == 19.0
    assert ink.next_frame(ink.Scene(), ink.Views(bubble=b), 20.5) is None, "time is up: the countdown is still"


def test_the_bubble_counts_down_over_its_own_total():
    b = ink.Bubble((500.0, 300.0, 80.0, 30.0), "Send this email to Jev", deadline=110.0, total_s=4.0)
    assert b.fraction_left(106.0) == 1 and b.fraction_left(108.0) == pytest.approx(0.5)
    assert b.fraction_left(111.0) == 0


class Canvas:
    def __init__(self):
        self.shown = []

    def show(self, scene, views):
        self.shown.append((scene, views))


def test_do_its_pointer_glides_from_where_it_is_to_where_it_goes():
    t = [10.0]
    owner = ink.Ink(Canvas(), clock=lambda: t[0])
    owner.show_pointer((100.0, 200.0), 0.12, start=(0.0, 0.0))
    g = owner.views.pointer
    assert g.at(10.0) == (0.0, 0.0)
    mid = g.at(10.06)
    assert 0 < mid[0] < 100 and mid[1] == pytest.approx(mid[0] * 2)
    assert g.at(10.12) == (100.0, 200.0) and g.at(11.0) == (100.0, 200.0)
    t[0] = 10.06
    owner.show_pointer((0.0, 0.0), 0.12)
    assert owner.views.pointer.at(10.06) == pytest.approx(mid), "a new target starts from where the arrow is drawn"
    owner.show_pointer((300.0, 200.0), pressed=True)
    assert owner.views.pointer.at(10.06) == (300.0, 200.0) and owner.views.pointer.pressed
    owner.show_pointer(None)
    assert owner.views.pointer is None


def test_ink_notifies_its_canvas_with_each_new_scene_and_views():
    canvas, t = Canvas(), [0.0]
    owner = ink.Ink(canvas, clock=lambda: t[0])
    owner.apply(lines("circle 5 5 5\nclick 1 1\n"), RIGHT)
    owner.show_pointer((10.0, 10.0))
    t[0] = 1.0
    owner.show_bubble(ink.Bubble((0, 0, 1, 1), "Send", 5.0, 4.0))
    owner.clear()
    scene, views = canvas.shown[-1]
    assert not scene.items and views.pointer.at(1.0) == (10.0, 10.0) and views.bubble.text == "Send"
    assert len(canvas.shown) == 4


def test_text_is_placed_by_the_active_window_asked_for_only_when_text_is_drawn():
    asked = []

    def window():
        asked.append(1)
        return (2000.0, 100.0, 800.0, 600.0)

    owner = ink.Ink(Canvas(), window=window)
    owner.apply(lines("circle 5 5 5\n"), RIGHT)
    assert not asked
    owner.apply(lines('text "Press Save"\n'), RIGHT)
    assert only(owner.scene, ink.Banner).window == (2000.0, 100.0, 800.0, 600.0) and len(asked) == 1


def test_ending_the_request_tells_the_canvas():
    canvas, t = Canvas(), [0.0]
    owner = ink.Ink(canvas, clock=lambda: t[0])
    owner.apply(lines('point 100 50 "Aesha"\n'), RIGHT)
    t[0] = 50.0
    owner.end_request()
    scene, _ = canvas.shown[-1]
    assert not scene.alive(50.0 + ink.reading_s("Aesha")).items


def test_the_buttons_of_a_question_wait_before_they_take_a_click():
    b = ink.Bubble((0.0, 0.0, 1.0, 1.0), "Send this?", deadline=110.0, total_s=30.0, ticket=1, answerable=True)
    assert not b.takes_clicks(80.0) and not b.takes_clicks(80.0 + ink.ANSWER_AFTER_S - 0.01)
    assert b.takes_clicks(80.0 + ink.ANSWER_AFTER_S) and b.takes_clicks(100.0)
    assert ink.ANSWER_AFTER_S == 0.4
