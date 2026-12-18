"""Which glass the island wears: light over a bright screen, dark over a dark one, read from the screen just around the
capsule in the frames Do It already captures, with a gap between the two thresholds so it never flickers, and a short
cross-fade when it changes. On a split screen it is a denser glass. No GTK."""
import pytest

from do_it.capture.feed import MASK_GREY
from do_it.island.glass import DARK_BELOW, GAP, LIGHT_FROM, RING, SHADE_S, Around, Shade, Wear, after, read
from do_it.island.motion import Rect

AREA = Rect(0, 0, 400, 300)  # the captured monitor, logical px
CAPSULE = Rect(100, 200, 200, 48)


def frame(paint, scale: int = 1) -> bytes:
    """An RGBX frame of AREA at `scale` frame px per logical px; `paint(x, y)` -> (r, g, b) at logical x, y."""
    w, h = int(AREA.w) * scale, int(AREA.h) * scale
    out = bytearray()
    for y in range(h):
        for x in range(w):
            out += bytes((*paint(x / scale, y / scale), 255))
    return bytes(out)


def inside(r: Rect, x: float, y: float) -> bool:
    return r.x <= x < r.x + r.w and r.y <= y < r.y + r.h


LIGHT, DARK = Wear(False), Wear(True)


def even(level: float) -> Around:
    return Around(level, level, level)


def level(*args) -> float | None:
    found = read(*args)
    return None if found is None else found.level


def test_the_gap_between_the_thresholds_holds_each_glass_through_the_middle():
    assert DARK_BELOW < LIGHT_FROM
    assert after(LIGHT, even(DARK_BELOW)) == LIGHT, "light glass stays light right at its threshold"
    assert after(LIGHT, even(DARK_BELOW - 1)) == DARK, "and turns dark just under it"
    assert after(DARK, even(LIGHT_FROM - 1)) == DARK, "dark glass stays dark just under the light threshold"
    assert after(DARK, even(LIGHT_FROM)) == LIGHT, "and turns light at it"
    middle = even((DARK_BELOW + LIGHT_FROM) / 2)
    assert after(LIGHT, middle) == LIGHT and after(DARK, middle) == DARK, "the middle keeps what it has"
    assert after(DARK, even(0)) == DARK and after(LIGHT, even(255)) == LIGHT


def test_a_split_screen_makes_the_glass_dense_and_the_same_gap_holds_it():
    bright = Around(60, 20, LIGHT_FROM)  # mostly dark, one part bright
    assert after(DARK, bright) == Wear(True, True), "light words would be lost over the bright part"
    assert after(DARK, bright._replace(brightest=LIGHT_FROM - 1)) == DARK
    assert after(Wear(True, True), bright._replace(brightest=DARK_BELOW)) == Wear(True, True), "held through the middle"
    assert after(Wear(True, True), bright._replace(brightest=DARK_BELOW - 1)) == DARK, "clear again once it is gone"
    dim = Around(200, DARK_BELOW - 1, 250)  # mostly bright, one part dark
    assert after(LIGHT, dim) == Wear(False, True)
    assert after(Wear(False, True), dim._replace(darkest=LIGHT_FROM - 1)) == Wear(False, True)
    assert after(Wear(False, True), dim._replace(darkest=LIGHT_FROM)) == LIGHT
    assert after(LIGHT, bright) == Wear(True, True) and after(DARK, dim) == Wear(False, True), "both at once"


def test_the_reading_finds_the_darkest_and_the_brightest_part_and_a_few_bright_letters_are_not_one():
    split = read(frame(lambda x, y: (20, 20, 20) if x < 200 else (240, 240, 240)), 400, 300, AREA, CAPSULE)
    assert split.darkest == pytest.approx(20, abs=1) and split.brightest == pytest.approx(240, abs=1)
    assert 100 < split.level < 160
    words = read(frame(lambda x, y: (240, 240, 240) if x % 32 < 8 and y % 16 < 8 else (20, 20, 20)), 400, 300, AREA, CAPSULE)
    assert words.brightest < DARK_BELOW, "white words on a dark terminal blur to a dark tone"


def test_the_level_is_the_mean_luma_of_the_band_around_the_capsule():
    grey = frame(lambda x, y: (200, 200, 200))
    assert level(grey, 400, 300, AREA, CAPSULE) == pytest.approx(200, abs=0.5)
    weighted = frame(lambda x, y: (0, 255, 0))
    assert level(weighted, 400, 300, AREA, CAPSULE) == pytest.approx(0.7152 * 255, abs=0.5), "green weighs most"


def test_the_level_ignores_the_capsule_itself_its_shadow_and_the_masked_pixels_and_whatever_is_far_away():
    near = CAPSULE.grown(GAP)
    band = CAPSULE.grown(RING)

    def paint(x, y):
        if inside(near, x, y):
            return (255, 255, 255)  # the island and its own shadow: never what is behind it
        if inside(band, x, y):
            return MASK_GREY[:3] if x < CAPSULE.x else (20, 20, 20)  # a hidden window left of it, a dark page right
        return (255, 255, 255)  # far away: not what the glass blurs

    assert level(frame(paint), 400, 300, AREA, CAPSULE) == pytest.approx(20, abs=0.5)


def test_the_level_maps_logical_px_to_the_frames_own_px():
    band = CAPSULE.grown(RING)
    dark_band = frame(lambda x, y: (10, 10, 10) if inside(band, x, y) else (250, 250, 250), scale=2)
    assert level(dark_band, 800, 600, AREA, CAPSULE) == pytest.approx(10, abs=0.5)
    elsewhere = Rect(400, 0, 400, 300)  # the frame shows another monitor
    assert level(dark_band, 800, 600, elsewhere, CAPSULE) is None, "no sample in the frame: no reading"
    masked = frame(lambda x, y: MASK_GREY[:3])
    assert level(masked, 400, 300, AREA, CAPSULE) is None, "all of it hidden: no reading"


def test_a_change_of_glass_cross_fades_and_a_change_back_starts_from_where_it_is():
    light = Shade(LIGHT)
    assert light.at(0.0) == (0.0, 0.0) and light.settled(0.0)
    dark = light.toward(DARK, 10.0)
    assert dark.at(10.0) == (0.0, 0.0) and not dark.settled(10.0)
    assert 0.0 < dark.at(10.0 + SHADE_S / 2)[0] < 1.0
    assert dark.at(10.0 + SHADE_S) == (1.0, 0.0) and dark.settled(10.0 + SHADE_S)
    assert dark.toward(DARK, 10.1) is dark, "the same glass again changes nothing"
    assert dark.toward(Wear(True, True), 20.0).at(20.0 + SHADE_S) == (1.0, 1.0)
    mid = dark.at(10.0 + SHADE_S / 2)
    back = dark.toward(LIGHT, 10.0 + SHADE_S / 2)
    assert back.at(10.0 + SHADE_S / 2) == pytest.approx(mid), "no jump"
    assert back.at(10.0 + SHADE_S * 2) == (0.0, 0.0)
    assert Shade(LIGHT).toward(DARK, None).at(0.0) == (1.0, 0.0), "no animations: at once"
