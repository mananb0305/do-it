"""moved(): did the target change between the frame the question was asked on and the frame after the yes?
Pixels are drawn the way a page and the pointer are, then encoded as the capture does."""
import io

import pytest
from PIL import Image, ImageDraw

from do_it.act.mapping import Mapping
from do_it.server.confirm import anchor_of, moved
from do_it.types import DisplayGeometry, Frame

W, H = 1280, 720
DISPLAY = DisplayGeometry(0, 0.0, 0.0, 1920.0, 1080.0, 1.0)
ANCHOR = (920.0, 516.0, 80.0, 36.0)  # the ring round a click at shot pixel 640,356
BLUE = (26, 115, 232)


def page(dark=False, label="Send", button=(600, 340, 680, 372), fill=BLUE):
    im = Image.new("RGB", (W, H), (30, 30, 34) if dark else (245, 245, 247))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle(button, 6, fill=fill)
    d.text((627, 350), label, fill=(255, 255, 255))
    return im


def frame(im):
    out = io.BytesIO()
    im.save(out, "JPEG", quality=70)
    return Frame(out.getvalue(), W, H, 0.0, display=DISPLAY)


def drawn(fn, dark=False, **kw):
    im = page(dark, **kw)
    fn(ImageDraw.Draw(im))
    return im


ARROW = [(640, 350), (640, 370), (645, 365), (650, 372), (653, 370), (648, 363), (654, 363)]
POINTER_BOX = (960.0 - 8, 534.0 - 8, 40.0, 48.0)  # what the compositor's cursor position gives: logical pixels


def pointer(d):
    d.polygon(ARROW, fill=(0, 0, 0), outline=(255, 255, 255))


@pytest.mark.parametrize("name, after", [
    ("a text caret, black", drawn(lambda d: d.rectangle([640, 350, 640, 361], fill=(0, 0, 0)))),
    ("a text caret, white and wider", drawn(lambda d: d.rectangle([640, 349, 641, 362], fill=(255, 255, 255)))),
    ("the same screen again", page()),
])
def test_a_caret_or_nothing_is_not_a_change(name, after):
    assert not moved(frame(page()), frame(after), ANCHOR), name


def test_the_pointer_over_the_target_is_not_a_change_when_the_compositor_says_where_it_was():
    with_pointer, without = frame(drawn(pointer)), frame(page())
    assert moved(with_pointer, without, ANCHOR), "without its position a pointer is a change: the safe side"
    assert not moved(with_pointer, without, ANCHOR, ignore=[POINTER_BOX])
    assert not moved(without, with_pointer, ANCHOR, ignore=[POINTER_BOX])


@pytest.mark.parametrize("name, after, dark", [
    ("label Send -> Sent", page(label="Sent"), False),
    ("label Send -> Discard", page(label="Discard"), False),
    ("label Send -> Undo", page(label="Undo"), False),
    ("button disabled", page(fill=(160, 190, 240)), False),
    ("button 40 px to the right", page(button=(640, 340, 720, 372)), False),
    ("dark page, label Send -> Sent", page(True, label="Sent"), True),
    ("dark page, label Send -> Delete", page(True, label="Delete"), True),
])
def test_a_real_change_of_the_target_is_still_a_change(name, after, dark):
    assert moved(frame(page(dark)), frame(after), ANCHOR), name


def test_a_real_change_next_to_the_pointer_is_still_a_change():
    before = frame(drawn(pointer))
    after = frame(page(label="Discard"))
    assert moved(before, after, ANCHOR, ignore=[POINTER_BOX])


def test_another_display_or_size_is_a_change():
    other = Frame(frame(page()).jpeg, W, H, 0.0, display=DisplayGeometry(1, 0.0, 0.0, 1920.0, 1080.0, 1.0))
    assert moved(frame(page()), other, ANCHOR)


def test_a_key_press_is_anchored_by_the_top_of_its_window_and_a_click_by_its_point():
    f = frame(page())
    assert anchor_of(None, f, (100.0, 50.0, 800.0, 600.0)) == (500.0, 58.0, 0.0, 0.0)
    x, y, w, h = anchor_of((300.0, 200.0), f, (100.0, 50.0, 800.0, 600.0))
    assert (x + w / 2, y + h / 2) == (300.0, 200.0) and w and h
    assert anchor_of(None, f, None)[2:] == (0.0, 0.0)
