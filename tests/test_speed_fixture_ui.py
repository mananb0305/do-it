"""The speed test window (scripts/speedtest_ui.py) shows click_grid.py's and dots_grid.py's games; it must not
change what they measure. Nothing here opens a window on the real display: each run gets its own Broadway display."""
import json
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ink_gtk import broadway, needs_gtk  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import click_grid  # noqa: E402
import dots_grid  # noqa: E402

BEFORE = json.loads((ROOT / "tests" / "fixtures" / "speed_fixture_before.json").read_text())

PLAY = textwrap.dedent("""
    import sys
    sys.path.insert(0, {tests!r})
    import fixture_driver
    fixture_driver.main({scripts!r}, {name!r}, sys.argv[1] + "/log.jsonl", 1, 5, 12)
""")


@needs_gtk
@pytest.mark.parametrize("name", ["click_grid", "dots_grid"])
def test_the_window_plays_the_same_run_as_the_fixture_did_before_it_got_tabs(broadway, name):
    """Same seed, same clicks (some wrong, some on a cell's edge): the same lights, rects, hits, misses and rate."""
    r = broadway(PLAY.format(tests=str(ROOT / "tests"), scripts=str(ROOT / "scripts"), name=name))
    assert r["records"] == BEFORE[name]
    head = r["records"][0]
    assert head["area_px"] == head["geometry"]["grid_px"] == ([1200, 750] if name == "click_grid" else [1000, 700])
    assert r["logged_origin"] == r["origin"], "the log says where the board really is in the window"
    ox, oy = r["origin"]
    for rect_window, (x, y, w, h) in zip(r["rect_window"], r["rects"]):
        assert rect_window == [ox + x, oy + y, w, h]


UI = textwrap.dedent("""
    import json, sys, time
    from pathlib import Path
    sys.path.insert(0, {scripts!r})
    import speedtest_ui as ui
    from gi.repository import GLib, Graphene, Gtk

    tmp = Path(sys.argv[1])
    ctx = GLib.MainContext.default()

    def pump(seconds=0.3, until=lambda: False):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not until():
            while ctx.iteration(False):
                pass
            time.sleep(0.005)

    def click(page, x, y):
        c = page.area.observe_controllers()
        next(c.get_item(i) for i in range(c.get_n_items()) if isinstance(c.get_item(i), Gtk.GestureClick)).emit(
            "released", 1, x, y)

    def centre(page):
        x, y, w, h = [r for r in page.run.game.records if r["kind"] == "light"][-1]["rect"]
        return x + w / 2, y + h / 2

    def read(path):
        return [json.loads(line) for line in Path(path).read_text().splitlines()]

    def picked(app, page, x, y):
        _, p = page.area.compute_point(app.win, Graphene.Point().init(x, y))
        return type(app.win.pick(p.x, p.y, Gtk.PickFlags.DEFAULT)).__name__

    out = {{}}
    first = tmp / "first.jsonl"
    app = ui.SpeedTest("grid", 1, 1.5, first, {demo})
    app.present()
    pump(5.0, lambda: first.exists() and len(read(first)) > 1)
    page = app.page
    out["title"] = app.win.get_title()
    out["idle"] = [app.tabs.get_sensitive(), app.state.get_text(), picked(app, page, 600, 375)]
    click(page, *centre(page))
    pump(0.1)
    click(page, *centre(page))
    pump(0.1)
    out["running"] = [app.tabs.get_sensitive(), app.state.get_text(), app.stats["Hits"].value.get_text()]
    app.tabs.set_active_name("dots")
    out["locked"] = [app.page.spec.key, app.tabs.get_active_name()]
    pump(3.0, lambda: page.run.game.finished)
    pump(0.4)
    out["done"] = [app.tabs.get_sensitive(), app.state.get_text(), page.card.get_reveal_child(),
                   picked(app, page, 600, 375), page.result["Hits"].value.get_text()]
    records = read(first)
    out["records"] = [r["kind"] for r in records]
    out["header"] = {{k: records[0][k] for k in ("fixture", "seed", "seconds", "area_px", "demo")}}
    lights = [r for r in records if r["kind"] == "light"]
    hits = [r for r in records if r["kind"] == "click" and r["hit"]]
    out["lit_at_the_hit"] = [l["lit_mono"] == h["click_mono"] for l, h in zip(lights[1:], hits)]
    out["fade"] = None
    if {demo}:
        # a light's fade starts when it is first drawn and is over after FADE_S; the log never sees it
        app.new_run(page)
        pump(5.0, lambda: page.run.game.n >= 0)
        page.run.shown_light = -1
        out["fade"] = [app.fade(page) < 1, (pump(ui.FADE_S + 0.1), app.fade(page))[1] == 1.0]

    again = tmp / "again.jsonl"
    page.run.out.close()
    app.first_log = again
    page.again.emit("clicked")
    pump(5.0, lambda: again.exists() and len(read(again)) > 1)
    out["again"] = [read(again)[0]["fixture"], page.card.get_reveal_child(), app.state.get_text(),
                    picked(app, page, 600, 375)]
    app.tabs.set_active_name("dots")
    bench = Path.home() / ".do-it" / "bench"
    pump(5.0, lambda: any(len(read(p)) > 1 for p in bench.glob("dotsgrid-*.jsonl")))
    logs = sorted(bench.glob("dotsgrid-*.jsonl"))
    dots_head = read(logs[-1])[0]
    out["dots"] = [app.page.spec.key, app.stack.get_visible_child_name(), app.win.get_title(), len(logs),
                   dots_head["fixture"], dots_head["area_px"], dots_head["seed"]]
    print(json.dumps(out))
""")


def ui_run(broadway, demo):
    return broadway(UI.format(scripts=str(ROOT / "scripts"), demo=demo))


@needs_gtk
def test_the_window_has_tabs_stats_and_a_result_card_and_keeps_the_boards_clicks(broadway):
    r = ui_run(broadway, False)
    assert r["title"] == "Click the lit square", "the window keeps its old title; the header bar carries the name"
    assert r["idle"] == [True, "Click the lit square to start", "DrawingArea"]
    assert r["running"] == [False, "Running", "1"], "the switch is locked while a run goes"
    assert r["locked"] == ["grid", "grid"]
    assert r["done"] == [True, "Done", True, "Revealer", "1"], "the card covers the board and takes its clicks"
    assert r["records"][0] == "header" and r["records"][-1] == "summary"
    assert r["header"] == {"fixture": "click_grid", "seed": 1, "seconds": 1.5, "area_px": [1200, 750], "demo": False}
    assert all(r["lit_at_the_hit"]) and len(r["lit_at_the_hit"]) >= 2
    assert r["again"] == ["click_grid", False, "Click the lit square to start", "DrawingArea"]
    assert r["dots"] == ["dots", "dots", "Click the lit dot", 1, "dots_grid", [1000, 700], 1]


@needs_gtk
def test_demo_fades_the_lit_square_in_for_a_few_frames_and_moves_nothing_else(broadway):
    r = ui_run(broadway, True)
    assert r["header"]["demo"] is True
    assert r["fade"] == [True, True]
    assert all(r["lit_at_the_hit"]), "lit_mono is the moment of the hit, fade or not"


def test_the_board_is_a_solid_lit_cell_on_plain_cells_and_the_hit_area_is_the_whole_cell():
    import cairo

    g = click_grid.Grid(seed=1)
    g.begin(0.0)
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, click_grid.WIDTH, click_grid.HEIGHT)
    g.paint(cairo.Context(surface))
    px = surface.get_data()

    def at(x, y):
        i = y * surface.get_stride() + x * 4
        return tuple(round(c / 255, 2) for c in (px[i + 2], px[i + 1], px[i]))

    c, r = g.lit
    near = click_grid.CELL * 0.1
    assert at(int(c * click_grid.CELL + click_grid.CELL / 2), int(r * click_grid.CELL + click_grid.CELL / 2)) == \
        tuple(round(v, 2) for v in click_grid.LIT)
    assert at(int(c * click_grid.CELL + near), int(r * click_grid.CELL + near)) == tuple(round(v, 2) for v in click_grid.LIT)
    assert at(c * click_grid.CELL + 1, r * click_grid.CELL + 1) == tuple(round(v, 2) for v in click_grid.BOARD), \
        "the gap between cells is the plain board"
    other = ((c + 1) % click_grid.COLS, r)
    assert at(int(other[0] * click_grid.CELL + click_grid.CELL / 2), int(r * click_grid.CELL + click_grid.CELL / 2)) == \
        tuple(round(v, 2) for v in click_grid.IDLE)
    # the 4 px gap and the rounded corners are drawing only: a click there is still a click on that cell
    g.click(c * click_grid.CELL + 1, r * click_grid.CELL + 1, 1.0)
    assert g.records[-1]["kind"] == "light" and g.records[-2]["hit"]


def test_the_geometry_of_both_fixtures_is_what_the_runbook_says():
    assert (click_grid.COLS, click_grid.ROWS, click_grid.CELL) == (8, 5, 150)
    assert (click_grid.WIDTH, click_grid.HEIGHT) == (1200, 750)
    assert (dots_grid.WIDTH, dots_grid.HEIGHT, dots_grid.COUNT, dots_grid.RADIUS, dots_grid.GAP_S) == \
        (1000, 700, 28, (18, 42), (0.08, 0.3))
