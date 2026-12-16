"""The click-the-square fixture and its report: pure logic, no display."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from click_grid import COLS, ROWS, CELL, Grid  # noqa: E402
from clickgrid_report import arming, errors, hits, report  # noqa: E402

ALL = [(c, r) for r in range(ROWS) for c in range(COLS)]


def center(cell):
    return cell[0] * CELL + CELL / 2, cell[1] * CELL + CELL / 2


def elsewhere(cell):
    return next(c for c in ALL if c != cell)


def test_the_first_hit_starts_the_timer_and_only_later_lights_are_scored():
    g = Grid(seed=1, seconds=60)
    g.begin(100.0)
    starter = g.lit
    g.click(*center(elsewhere(starter)), 100.5)  # before the start: logged, not scored
    g.click(*center(starter), 101.0)
    assert g.lit != starter
    lights = [r for r in g.records if r["kind"] == "light"]
    clicks = [r for r in g.records if r["kind"] == "click"]
    assert [(l["n"], l["lit_mono"], l["scored"]) for l in lights] == [(0, 100.0, False), (1, 101.0, True)]
    assert lights[1]["cell"] == list(g.lit) and lights[1]["rect"] == [g.lit[0] * CELL, g.lit[1] * CELL, CELL, CELL]
    assert [(c["hit"], c["scored"], c["light"]) for c in clicks] == [(False, False, 0), (True, False, 0)]
    assert g.summary(101.0)["hits"] == 0 and g.summary(101.0)["misses"] == 0


def test_a_miss_keeps_the_light_and_a_hit_moves_it():
    g = Grid(seed=1, seconds=60)
    g.begin(0.0)
    g.click(*center(g.lit), 1.0)
    lit = g.lit
    g.click(*center(elsewhere(lit)), 1.2)
    g.click(1250.0, 10.0, 1.3)  # right of the grid: a miss on no cell
    assert g.lit == lit
    g.click(*center(lit), 2.0)
    assert g.lit != lit
    clicks = [r for r in g.records if r["kind"] == "click"][1:]
    assert [(c["hit"], c["cell"]) for c in clicks] == [(False, list(elsewhere(lit))), (False, None), (True, list(lit))]


def test_the_timer_ends_the_run_and_the_summary_does_the_math():
    g = Grid(seed=3, seconds=10)
    g.begin(0.0)
    g.click(*center(g.lit), 5.0)  # start: the run ends at 15.0
    for t, react in ((6.0, True), (6.2, False), (6.5, True), (8.5, True)):
        cell = g.lit if react else elsewhere(g.lit)
        g.click(*center(cell), t)
    late = g.lit
    g.click(*center(late), 15.0)  # at the end: too late
    s = g.summary(15.0)
    assert g.finished and g.lit is None
    assert s == {
        "kind": "summary", "start_mono": 5.0, "end_mono": 15.0, "seconds": 10, "hits": 3, "misses": 1,
        "clicks_per_min": 18.0,
        "reaction_ms": {"n": 3, "mean": 1166.7, "median": 1000.0, "p90": 2000.0, "min": 500.0, "max": 2000.0},
    }
    assert g.records[-1] == s  # written once, at the end
    g.click(*center(late), 16.0)
    assert g.records[-1] == s


def test_the_seed_fixes_the_order_of_the_lights():
    def order(seed):
        g = Grid(seed=seed, seconds=60)
        g.begin(0.0)
        seen = [g.lit]
        for i in range(30):
            g.click(*center(g.lit), 1.0 + i)
            seen.append(g.lit)
        return seen

    a = order(1)
    assert a == order(1) and a != order(2)
    assert all(x != y for x, y in zip(a, a[1:]))  # never the same cell twice in a row
    assert len(set(a)) > 10


# The report joins the fixture log with DO_IT_TIMING by CLOCK_MONOTONIC time.

def fixture_log():
    return [
        {"kind": "header", "seconds": 60},
        {"kind": "light", "n": 0, "lit_mono": 10.0, "scored": False},
        {"kind": "click", "click_mono": 11.0, "hit": True, "scored": False, "light": 0},
        {"kind": "light", "n": 1, "lit_mono": 11.0, "scored": True},
        {"kind": "click", "click_mono": 12.4, "hit": True, "scored": True, "light": 1},
        {"kind": "light", "n": 2, "lit_mono": 12.4, "scored": True},
        {"kind": "click", "click_mono": 13.0, "hit": False, "scored": True, "light": 2},
        {"kind": "click", "click_mono": 14.0, "hit": True, "scored": True, "light": 2},  # nobody acted: a person
        {"kind": "light", "n": 3, "lit_mono": 14.0, "scored": True},
        {"kind": "summary", "start_mono": 11.0, "end_mono": 71.0, "hits": 2, "misses": 1, "clicks_per_min": 2.0,
         "reaction_ms": {"n": 2, "mean": 1700.0, "median": 1700.0, "p90": 2000.0, "min": 1400.0, "max": 2000.0}},
    ]


def cmd(gate_start, gate_end, first, last, verb="click", verdict="allow", error=None):
    return {"verb": verb, "verdict": verdict, "error": error, "gate_start_mono": gate_start,
            "gate_end_mono": gate_end, "first_event_mono": first, "last_event_mono": last}


def test_the_report_splits_each_mcp_hit_into_spans_that_add_up_to_the_reaction():
    timing = [
        {"kind": "frame", "seq": 5, "mono": 10.9},
        {"kind": "frame", "seq": 6, "mono": 11.1},
        {"kind": "frame", "seq": 7, "mono": 11.35},
        {"kind": "observe", "settle": True, "frame_seq": 7, "frame_mono": 11.35, "returned_mono": 11.6},
        {"kind": "act", "received_mono": 12.0, "frame_seq": 7, "frame_mono": 11.35,
         "commands": [cmd(12.01, 12.11, 12.13, 12.15)]},
        {"kind": "act", "received_mono": 12.9, "frame_seq": 7, "frame_mono": 11.35,
         "commands": [cmd(12.9, 12.95, None, None, verdict="deny")]},
    ]
    rows = hits(fixture_log(), timing)
    assert [r["n"] for r in rows] == [1, 2]
    first, person = rows
    assert first["path"] == "mcp" and not first["stale"]
    assert first["spans"] == {"capture": 100.0, "deliver": 500.0, "model": 400.0, "pre_gate": 10.0, "gate": 100.0,
                              "post": 20.0, "events": 20.0, "app": 250.0}
    assert sum(first["spans"].values()) == pytest.approx(first["reaction_ms"]) == 1400.0
    assert person["path"] is None and person["spans"] is None  # a hit no act explains is never credited
    assert errors(fixture_log(), timing) == {"misses": 1, "refused": 1, "unexplained_hits": 1, "stale_hits": 0,
                                             "lost_clicks": 0}


def test_the_report_reads_live_hits_from_the_frame_sent_and_the_tool_call():
    timing = [
        {"kind": "frame", "seq": 6, "mono": 11.2},
        {"kind": "live_frame", "seq": 6, "mono": 11.2, "sent_mono": 11.5},
        {"kind": "live_tool", "name": "act", "received_mono": 11.9, "done_mono": 12.5, "ok": True},
        {"kind": "act", "received_mono": 12.0, "frame_seq": 6, "frame_mono": 11.2,
         "commands": [cmd(12.0, 12.05, 12.06, 12.08)]},  # a click the fixture never saw
        {"kind": "act", "received_mono": 12.2, "frame_seq": 6, "frame_mono": 11.2,
         "commands": [cmd(12.2, 12.25, 12.26, 12.3)]},
        {"kind": "live_tool", "name": "act", "received_mono": 12.55, "done_mono": 12.7, "ok": False},
    ]
    first = hits(fixture_log(), timing)[0]
    assert first["path"] == "live"
    assert first["spans"] == {"capture": 200.0, "deliver": 300.0, "model": 400.0, "pre_gate": 300.0, "gate": 50.0,
                              "post": 10.0, "events": 40.0, "app": 100.0}
    e = errors(fixture_log(), timing)
    assert e["refused"] == 1 and e["lost_clicks"] == 1


def test_a_hit_on_a_frame_older_than_the_light_is_stale():
    timing = [
        {"kind": "frame", "seq": 5, "mono": 10.9},
        {"kind": "observe", "settle": False, "frame_seq": 5, "frame_mono": 10.9, "returned_mono": 11.05},
        {"kind": "act", "received_mono": 12.0, "frame_seq": 5, "frame_mono": 10.9,
         "commands": [cmd(12.0, 12.1, 12.1, 12.2)]},
    ]
    first = hits(fixture_log(), timing)[0]
    assert first["stale"]
    assert errors(fixture_log(), timing)["stale_hits"] == 1


def reflex_log(armed=True):
    act = {"kind": "act", "received_mono": 10.2, "frame_seq": 5, "frame_mono": 9.9, "mode": "drive",
           "commands": [cmd(10.2, 10.3, None, None, verb="reflex")]}
    click = {"kind": "reflex", "order": "r_1", "n": 2, "verb": "click", "mode": "drive", "frame_mono": 12.1,
             "delivered_mono": 12.11, "start_mono": 12.12, "found_mono": 12.13, "first_event_mono": 12.25,
             "press_mono": 12.27, "last_event_mono": 12.28}
    start = {"kind": "reflex_armed", "order": "r_1", "line": "reflex click like 5 5 for 60s", "asked_mono": 10.1,
             "armed_mono": 10.4}
    first = {**click, "n": 1, "frame_mono": 10.5, "press_mono": 10.9, "last_event_mono": 10.95}
    done = {"kind": "reflex_done", "order": "r_1", "ended": "the time is up", "actions": 2, "let_go": 1,
            "ended_mono": 70.4}
    return [act, *([start] if armed else []), first, click, done]


def test_the_report_gives_a_reflex_hit_its_own_spans_and_no_model_time():
    first, person = hits(fixture_log(), reflex_log())
    assert first["path"] == "reflex" and not first["stale"] and "model" not in first["spans"]
    assert first["spans"] == {"capture": 1100.0, "deliver": 10.0, "wait": 10.0, "see": 10.0, "glide": 120.0,
                              "hover": 20.0, "press": 10.0, "app": 120.0}
    assert sum(first["spans"].values()) == pytest.approx(first["reaction_ms"]) == 1400.0
    assert person["path"] is None


def test_the_report_counts_arming_apart_and_refuses_a_reflex_run_without_it(capsys):
    assert arming(reflex_log()) == [{"line": "reflex click like 5 5 for 60s", "ended": "the time is up", "actions": 2,
                                     "let_go": 1, "armed_ms": 300.0, "first_action_ms": 850.0}]
    with pytest.raises(ValueError, match="arming"):
        arming(reflex_log(armed=False))
    head = {"kind": "header", "fixture": "dots_grid", "geometry": {"dots": 28, "grid_px": [1000, 700]}, "seed": 1,
            "seconds": 60, "area_px": [1000, 700], "gdk": {"scale": 1.0}}
    *middle, summary = fixture_log()[1:]
    report([head, *middle, {**summary, "seconds": 60}], reflex_log())
    out = capsys.readouterr().out
    assert "arming" in out and "first action 850.0 ms" in out and "reflex" in out and "dots_grid" in out
