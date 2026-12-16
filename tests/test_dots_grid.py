import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from click_grid import CELL  # noqa: E402
from dots_grid import GAP_S, HEIGHT, HOT, WIDTH, Dots  # noqa: E402


def light_next(d, t):
    d.tick(t + GAP_S[1])
    return t + GAP_S[1]


def hit(d, t):
    x, y, _ = d.dots[d.lit][:3]
    d.click(x, y, t)


def test_the_dots_differ_from_the_grid_in_place_size_and_colour():
    d = Dots(seed=1)
    assert len({r for _, _, r, _ in d.dots}) > 8 and len({c for *_, c in d.dots}) >= 5
    assert len({round(x) % CELL for x, *_ in d.dots}) > 10
    for i, (x, y, r, _) in enumerate(d.dots):
        assert r <= x <= WIDTH - r and r <= y <= HEIGHT - r
        assert all(math.hypot(x - u, y - v) > r + s for u, v, s, _ in d.dots[i + 1:]), "dots overlap"
    assert {Dots(seed=s).hot for s in range(20)} == set(HOT)


def test_a_hit_leaves_the_board_dark_for_a_while_and_a_click_then_is_a_miss():
    d = Dots(seed=1, seconds=60)
    d.begin(0.0)
    hit(d, 1.0)
    assert d.lit is None and d.start == 1.0
    d.tick(1.0 + GAP_S[0] / 2)
    assert d.lit is None
    x, y, *_ = d.dots[0]
    d.click(x, y, 1.01)
    assert d.misses == 1 and d.hits == 0
    t = light_next(d, 1.0)
    assert d.lit is not None
    hit(d, t + 0.25)
    assert d.hits == 1 and d.summary(t + 0.25)["reaction_ms"]["median"] == 250.0


def test_only_the_disc_counts_not_its_corners():
    d = Dots(seed=1, seconds=60)
    d.begin(0.0)
    hit(d, 1.0)
    t = light_next(d, 1.0)
    x, y, r, _ = d.dots[d.lit]
    d.click(x + 0.9 * r, y + 0.9 * r, t)
    assert (d.hits, d.misses) == (0, 1)


def test_the_seed_fixes_the_run_and_the_timer_ends_it():
    def play(seed):
        d, t, order = Dots(seed=seed, seconds=5), 0.0, []
        d.begin(t)
        while not d.finished:
            if d.lit is None:
                t = light_next(d, t)
            else:
                order.append(d.lit)
                t += 0.1
                hit(d, t)
        return order, d.records[-1]

    order, summary = play(1)
    assert play(1)[0] == order != play(2)[0]
    assert summary["kind"] == "summary" and summary["hits"] == len(order) - 2 and summary["misses"] == 0
