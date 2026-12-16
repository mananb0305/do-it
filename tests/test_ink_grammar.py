from do_it.commands import (
    MUTATING, NORM1000, SHOW_VERBS, Command, LineParser, Rejected, parse_all, parse_line,
)


def cmd(line, **kw):
    p = parse_line(line, **kw)
    assert isinstance(p, Command), p
    return p


def test_shapes_parse_as_upstream_wrote_them():
    assert cmd("circle 100 200 30").args == {"x": 100, "y": 200, "r": 30}
    assert cmd("arrow 10 20 300 400").args == {"x1": 10, "y1": 20, "x2": 300, "y2": 400}
    assert cmd("highlight 5 6 70 80").args == {"x": 5, "y": 6, "w": 70, "h": 80}
    assert cmd("clear").verb == "clear"
    assert not isinstance(parse_line("ink circle 1 2 3"), Command), "the model is never told of an ink prefix"
    assert cmd("`arrow(1, 2, 3, 4)`").args == {"x1": 1, "y1": 2, "x2": 3, "y2": 4}


def test_point_with_coordinates_is_a_label_and_without_them_is_refused():
    assert cmd('point 640 120 "Aesha"').verb == "point_at"
    assert cmd('point 640 120 "Aesha"').args == {"x": 640, "y": 120, "label": "Aesha"}
    assert cmd("point 640 120").args == {"x": 640, "y": 120, "label": ""}
    assert isinstance(parse_line('point "Click the Apply button"'), Rejected)
    assert parse_line("Point the cursor at the Apply button") is None


def test_text_and_color():
    assert cmd('text "Press Save, then close the tab"').args == {"text": "Press Save, then close the tab"}
    assert cmd('text: "Press Save"').args == {"text": "Press Save"}
    assert cmd("color red").args == {"color": "#ea4335"}
    assert cmd("colour Green").args == {"color": "#34a853"}
    assert cmd("color #12ab9F").args == {"color": "#12ab9f"}


def test_bad_drawing_lines_say_why():
    for line, why in [
        ("circle 1 2", "circle needs X Y R"),
        ("circle 1 2 0", "positive R"),
        ("arrow 1 2 1 2", "two different points"),
        ("highlight 1 2 0 5", "positive W H"),
        ('point 1 2 Aesha', "quoted label"),
        ("text hello", "quoted"),
        ('text ""', "text needs"),
        ("color plaid", "unknown color"),
    ]:
        p = parse_line(line)
        assert isinstance(p, Rejected) and why in p.reason, (line, p)
    assert isinstance(parse_line("circle 900 10 5", width=800, height=600), Rejected)
    assert isinstance(parse_line('text "' + "x" * 301 + '"'), Rejected)


def test_prose_that_starts_with_a_drawing_word_is_not_a_command():
    for line in ("Circle the total at the bottom", "Highlight what matters", "Text me later", "Color is nice"):
        assert parse_line(line) is None, line


def test_drawing_never_counts_as_acting():
    for line in ("circle 1 2 3", "arrow 1 2 3 4", "highlight 1 2 3 4", 'point 1 2 "x"', 'text "x"', "color red",
                 "clear"):
        c = cmd(line)
        assert c.verb in SHOW_VERBS and c.verb not in MUTATING, line


def test_grid_lines_are_converted_to_frame_pixels():
    p = LineParser(width=2000, height=1000, space=NORM1000)
    circle, arrow, high, point = p.feed('circle 500 500 100\narrow 0 0 500 500\nhighlight 250 250 500 500\n'
                                        'point 500 100 "Jev"\n')
    assert circle.args == {"x": 1000, "y": 500, "r": 150}
    assert arrow.args == {"x1": 0, "y1": 0, "x2": 1000, "y2": 500}
    assert high.args == {"x": 500, "y": 250, "w": 1000, "h": 500}
    assert point.args == {"x": 1000, "y": 100, "label": "Jev"} and point.raw == 'point 1000 100 "Jev"'


def test_a_batch_of_drawing_lines_parses_whole():
    out = parse_all('color yellow\ncircle 10 10 5\ntext "Here"\nclear\n')
    assert [c.verb for c in out] == ["color", "circle", "text", "clear"]
