import pytest

from do_it.reflex import TUNING, parse


def test_a_click_order_is_an_example_on_a_frame_and_a_time():
    o = parse("reflex click like 512 140 for 60s", 41)
    assert (o.keys, o.at, o.within) == (None, (512, 140), None)
    assert (o.frame_seq, o.seconds, o.times, o.fast) == (41, 60.0, TUNING.max_times, False)
    assert o.line == "reflex click like 512 140 for 60s"


def test_every_option_in_any_order():
    o = parse("Reflex click like 512, 140 fastest 20 times in 0 90 1024 640 on 37 for 45 s", 41)
    assert (o.at, o.within) == ((512, 140), (0, 90, 1024, 640))
    assert (o.frame_seq, o.seconds, o.times, o.fast) == (37, 45.0, 20, True)


def test_a_press_order_rotates_plain_keys_when_a_place_settles():
    o = parse("reflex press up,right,down,left when settles in 300 200 640 640 for 300s", 8)
    assert (o.keys, o.at, o.within) == (("up", "right", "down", "left"), (620, 520), (300, 200, 640, 640))
    o = parse("reflex press space when settles at 30 40 for 5s", 8)
    assert (o.keys, o.at, o.within) == (("space",), (30, 40), None)


@pytest.mark.parametrize("line, why", [
    ("reflex click like 512 140", "for"),
    ("reflex click like 512 140 for 301s", "300"),
    ("reflex click like 512 140 for 0s", "300"),
    ("reflex click like 512 140 0 times for 5s", "times"),
    ("reflex click like 512 140 99999 times for 5s", "times"),
    ("reflex click for 60s", "like X Y"),
    ("reflex click like the blue square for 60s", "like X Y"),
    ("reflex click like #1e6eeb for 60s", "like X Y"),
    ("reflex click like 5 5 color blue for 60s", "color blue"),
    ("reflex click like 5 5 in 0 0 0 10 for 60s", "in X Y W H"),
    ("reflex press up when settles for 60s", "at X Y"),
    ("reflex press up in 0 0 10 10 for 60s", "when settles"),
    ("reflex press ctrl+s when settles in 0 0 10 10 for 60s", "plain keys"),
    ("reflex press shift when settles in 0 0 10 10 for 60s", "plain keys"),
    ("reflex press nokey when settles in 0 0 10 10 for 60s", "plain keys"),
    ("reflex type hello for 60s", "click or press"),
    ("reflex press enter when settles at 30 40 for 5s", "act step by step"),
    ("reflex press up,Return when settles at 30 40 for 5s", "act step by step"),
    ("reflex press delete when settles at 30 40 for 5s", "act step by step"),
    ("reflex press up,backspace when settles at 30 40 for 5s", "act step by step"),
    ("reflex press del when settles at 30 40 for 5s", "act step by step"),
])
def test_anything_else_is_refused_with_a_reason_the_model_can_use(line, why):
    with pytest.raises(ValueError) as e:
        parse(line, 41)
    assert why in str(e.value)


def test_an_order_needs_a_frame_the_model_saw():
    with pytest.raises(ValueError, match="look at the screen first"):
        parse("reflex click like 512 140 for 60s", None)


def test_a_point_or_place_off_the_frame_is_refused():
    parse("reflex click like 512 140 in 0 0 640 400 for 60s", 41).must_fit(640, 400)
    for line in ("reflex click like 640 140 for 60s", "reflex click like -1 140 for 60s",
                 "reflex click like 5 5 in 0 0 641 400 for 60s"):
        with pytest.raises(ValueError, match="off that 640x400 frame"):
            parse(line, 41).must_fit(640, 400)


def test_a_click_order_may_say_what_it_clicks():
    o = parse('reflex click like 512 140 "the red star" fastest for 60s', 41)
    assert (o.label, o.at, o.seconds, o.fast) == ("the red star", (512, 140), 60.0, True)
    assert parse("reflex click like 512 140 for 60s", 41).label == ""


def test_a_label_that_is_not_one_short_quoted_string_is_refused():
    with pytest.raises(ValueError, match="one short quoted string"):
        parse('reflex click like 512 140 "' + "x" * 300 + '" for 60s', 41)


def test_a_press_order_may_wait_for_the_words_instead_of_the_screen():
    o = parse("reflex press up,down,left,right when heard at 300 200 for 60s", 8)
    assert (o.keys, o.at, o.heard, o.seconds) == (("up", "down", "left", "right"), (300, 200), True, 60.0)
    assert not parse("reflex press up when settles at 30 40 for 5s", 8).heard
    assert parse("reflex press up when heard in 0 0 10 10 for 5s", 8).within == (0, 0, 10, 10)


@pytest.mark.parametrize("line, why", [
    ("reflex press up when heard for 60s", "at X Y"),
    ("reflex press up when heard at 30 40", "for"),
    ("reflex press up when heard at 30 40 fastest for 5s", "fastest"),
    ("reflex press up when heard when settles at 30 40 for 5s", "one of"),
    ("reflex press enter when heard at 30 40 for 5s", "act step by step"),
    ("reflex press ctrl+s when heard at 30 40 for 5s", "plain keys"),
    ("reflex click like 5 5 when heard for 5s", "like X Y"),
])
def test_a_heard_order_is_refused_where_a_settles_order_is(line, why):
    with pytest.raises(ValueError) as e:
        parse(line, 41)
    assert why in str(e.value)


def test_a_press_order_with_no_when_or_no_place_says_what_it_needs():
    for line in ("reflex press up for 60s", "reflex press up when heard for 60s", "reflex press up when settles for 60s"):
        with pytest.raises(ValueError, match=r"reflex press needs `when settles`, `when heard` or `when judged`, with `at X Y` or `in X Y W H`"):
            parse(line, 41)


def test_a_press_order_may_wait_for_a_condition_the_user_spoke():
    o = parse('reflex press space when judged "both people are smiling" in 10 20 300 200 for 60s', 8)
    assert (o.keys, o.judged, o.within, o.at, o.seconds) == (("space",), "both people are smiling", (10, 20, 300, 200),
                                                             (160, 120), 60.0)
    assert not (o.heard or o.fast) and parse("reflex press up when settles at 30 40 for 5s", 8).judged == ""


def test_the_words_in_quotes_are_the_condition_and_nothing_else():
    line = 'reflex press space when judged "in 0 0 5 5 for 1s, when heard, fastest" in 10 20 300 200 for 60s'
    o = parse(line, 8)
    assert (o.judged, o.within, o.seconds, o.heard, o.fast) == ("in 0 0 5 5 for 1s, when heard, fastest",
                                                                (10, 20, 300, 200), 60.0, False, False)


@pytest.mark.parametrize("line, why", [
    ("reflex press space when judged in 0 0 9 9 for 5s", "needs the condition in quotes"),
    ('reflex press space when judged "" in 0 0 9 9 for 5s', "needs the condition in quotes"),
    ('reflex press space when judged "smiling" for 5s', "at X Y"),
    ('reflex press space when judged "smiling" in 0 0 9 9', "for"),
    ('reflex press space,up when judged "smiling" in 0 0 9 9 for 5s', "one key"),
    ('reflex press space when judged "smiling" in 0 0 9 9 fastest for 5s', "fastest"),
    ('reflex press space when judged "smiling" in 0 0 9 9 3 times for 5s', "times"),
    ('reflex press space when judged when heard "smiling" in 0 0 9 9 for 5s', "one of"),
    ('reflex press enter when judged "smiling" in 0 0 9 9 for 5s', "act step by step"),
    ('reflex press ctrl+s when judged "smiling" in 0 0 9 9 for 5s', "plain keys"),
    ('reflex click like 5 5 when judged "smiling" for 5s', "like X Y"),
    ('reflex press space when judged "' + "x" * 300 + '" in 0 0 9 9 for 5s', "at most 120 characters"),
    ('reflex press space when judged "' + "x" * 300 + '" in 0 0 9 9 for 5s', "`when judged` takes its condition"),
    ('reflex press space when judged "smiling" in 0 0 9 9 for 301s', "300"),
])
def test_a_judged_order_is_refused_with_a_reason_the_model_can_use(line, why):
    with pytest.raises(ValueError) as e:
        parse(line, 41)
    assert why in str(e.value)
