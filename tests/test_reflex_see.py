import io
import time

import pytest
from PIL import Image, ImageDraw

from do_it.capture.feed import RawFrame
from do_it.reflex.see import TooMany, changed_share, find, image_pixels, pixels, sample

W, H = 640, 400
BLUE, NEAR_BLUE, GREY = (30, 110, 235), (60, 130, 240), (230, 230, 230)


def board(*shapes, bg=(255, 255, 255), size=(W, H)):
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    for kind, box, *rest in shapes:
        x, y, w, h = box
        getattr(d, kind)((x, y, x + w - 1, y + h - 1), **rest[0])
    return img


def raw(img, seq=1):
    rgbx = img.convert("RGBX")
    now = time.monotonic()
    return RawFrame(seq, now, now, img.width, img.height, rgbx.tobytes())


def jpeg(img):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return Image.open(io.BytesIO(buf.getvalue()))


def box(x, y, w, h, color=BLUE):
    return "rectangle", (x, y, w, h), {"fill": color}


def close(a, b, by=3):
    return all(abs(i - j) <= by for i, j in zip(a, b))


def look_at(img, at, within=None):
    return sample(image_pixels(jpeg(img)), at, within)


def seen(img, look, within=None):
    return find(look, pixels(raw(img)), within)


def test_it_finds_every_thing_like_the_example_and_nothing_else():
    example = board(box(100, 100, 80, 80), box(300, 100, 80, 80, GREY))
    look = look_at(example, (140, 140))
    later = board(box(300, 100, 80, 80), box(100, 100, 80, 80, GREY), box(420, 250, 80, 80), box(20, 20, 80, 80, (200, 60, 40)))
    hits = seen(later, look)
    assert len(hits) == 2 and close(hits[0], (300, 100, 80, 80)) and close(hits[1], (420, 250, 80, 80))


def test_the_example_comes_from_a_jpeg_and_the_frames_are_raw():
    img = board(("ellipse", (200, 150, 40, 40), {"fill": (250, 184, 26)}), bg=(33, 36, 43))
    assert len(seen(img, look_at(img, (220, 170)))) == 1


def test_a_button_is_sampled_by_its_face_not_by_the_letter_under_the_point():
    img = board(box(200, 150, 120, 40))
    ImageDraw.Draw(img).text((250, 162), "Go on", fill="white")
    hits = seen(img, look_at(img, (262, 170)))
    assert len(hits) == 1 and close(hits[0], (200, 150, 120, 40))


def test_size_and_solidity_rule_out_marks_dust_and_outlines():
    example = board(box(100, 100, 80, 80))
    look = look_at(example, (140, 140))
    later = board(box(10, 10, 12, 12), box(0, 300, 620, 60), ("rectangle", (300, 60, 90, 90), {"outline": BLUE, "width": 4}),
                  ("ellipse", (450, 60, 90, 90), {"outline": BLUE, "width": 4}))
    assert seen(later, look) == []


def test_things_of_other_sizes_still_match():
    example = board(("ellipse", (100, 100, 40, 40), {"fill": BLUE}))
    look = look_at(example, (120, 120))
    later = board(("ellipse", (30, 30, 24, 24), {"fill": BLUE}), ("ellipse", (300, 100, 90, 90), {"fill": BLUE}))
    assert len(seen(later, look)) == 2


def test_within_confines_the_search_and_keeps_frame_coordinates():
    img = board(box(100, 100, 80, 80), box(400, 200, 80, 80))
    hits = seen(img, look_at(img, (140, 140)), (350, 150, 200, 200))
    assert len(hits) == 1 and close(hits[0], (400, 200, 80, 80))


def test_pointing_at_the_background_is_refused():
    img = board(box(100, 100, 80, 80))
    with pytest.raises(ValueError, match="background"):
        look_at(img, (500, 300))


def test_pointing_at_a_hairline_is_refused():
    img = board(box(0, 93, W, 4, (200, 60, 40)), box(0, 97, W, 5), box(0, 102, W, 4, (40, 160, 60)))
    with pytest.raises(ValueError, match="too small"):
        sample(image_pixels(img), (300, 99), None)


def checkered():
    img = board()
    px = img.load()
    for y in range(0, H):
        for x in range(0, W):
            if (x // 2 + y // 2) % 2:
                px[x, y] = BLUE
    return img


def test_a_screen_full_of_the_look_costs_little_and_says_there_are_too_many():
    look = look_at(board(box(100, 100, 80, 80)), (140, 140))
    t0 = time.perf_counter()
    with pytest.raises(TooMany, match=r"too many.*`in X Y W H`"):
        seen(checkered(), look)
    assert time.perf_counter() - t0 < 0.1


def test_pointing_into_a_crowd_says_there_are_too_many_not_that_nothing_is_solid():
    with pytest.raises(ValueError, match=r"too many.*`in X Y W H`"):
        look_at(checkered(), (100, 100))


def test_changed_is_the_share_of_the_place_that_changed():
    a, b = pixels(raw(board())), pixels(raw(board(box(0, 0, W // 2, H))))
    assert changed_share(a, a, None) == 0
    assert changed_share(a, b, None) == pytest.approx(0.5, abs=0.02)
    assert changed_share(a, b, (W // 2 + 8, 0, W // 2 - 8, H)) == 0
