"""The prompt check's stub, offline: it must answer as the session does, and importing it starts nothing."""
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "prompt_check.py"


@pytest.fixture
def check(monkeypatch):
    spec = importlib.util.spec_from_file_location("prompt_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "prompt_check", module)  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def call(stub, op, **args):
    return asyncio.run(stub.call(op, **args))


def test_the_screen_changes_between_calls_and_a_bad_line_runs_nothing(check, tmp_path):
    stub = check.Stub(check.CASES["lit"], tmp_path / "log")
    first = call(stub, "observe")
    call(stub, "act", lines=["click 710 360"])
    assert call(stub, "observe")["jpeg"] != first["jpeg"]
    before = stub.world.n
    with pytest.raises(ValueError, match="nothing was run"):
        call(stub, "act", lines=["click 5 5", "reflex click like 5 5 for 9999s"])
    assert stub.world.n == before


def test_an_order_runs_then_ends_as_the_session_reports_it_and_a_second_wait_is_refused(check, tmp_path):
    from do_it.server.session import REFLEX_BUSY

    stub = check.Stub(check.CASES["game"], tmp_path / "log")
    call(stub, "observe")
    line = "reflex press up,down,left,right when settles at 640 400 in 440 200 400 400 for 300s"
    call(stub, "act", lines=[line])
    assert call(stub, "observe", settle=True)["reflex"]["state"] == "running"
    with pytest.raises(ValueError, match=REFLEX_BUSY):
        call(stub, "act", lines=["press up"])
    assert call(stub, "observe")["reflex"]["ended"] == "the time is up"
    call(stub, "act", lines=[line])
    assert call(stub, "observe")["reflex"]["ended"].startswith("the user said")
    orders = [e for e in map(json.loads, (tmp_path / "log").read_text().splitlines()) if e["op"] == "order"]
    assert [(o["right"], o["box"]) for o in orders] == [(True, True)] * 2


def test_an_order_missing_a_key_or_pointing_off_the_board_is_not_right(check, tmp_path):
    stub = check.Stub(check.CASES["game"], tmp_path / "log")
    call(stub, "observe")
    call(stub, "act", lines=["reflex press down,left when settles at 640 400 for 60s"])
    call(stub, "observe")
    call(stub, "observe")
    call(stub, "act", lines=["reflex press up,down,left,right when settles at 20 20 for 60s"])
    orders = [e for e in map(json.loads, (tmp_path / "log").read_text().splitlines()) if e["op"] == "order"]
    assert [o["right"] for o in orders] == [False, False]


def test_importing_the_check_runs_nothing(check, monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("started a process"))
    assert callable(check.main) and {"lit", "game", "like", "open"} <= set(check.CASES)


def log_of(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


def order_events(check, tmp_path, case, *act_lines):
    stub = check.Stub(check.CASES[case], tmp_path / "log")
    call(stub, "observe")
    for lines in act_lines:
        call(stub, "act", lines=lines)
        if stub.order:
            call(stub, "observe")
    return [e for e in log_of(tmp_path / "log") if e["op"] == "order"]


GAME_KEYS = "up,right,down,left"


@pytest.mark.parametrize("case, line, right", [
    ("lit", "reflex click like 710 360 for 60s", True),
    ("lit", "reflex press space when settles at 710 360 for 60s", False),  # a key cannot click the square
    ("lit", "reflex click like 20 20 for 60s", False),
    ("game", f"reflex press {GAME_KEYS} when settles at 640 400 for 60s", True),
    ("game", "reflex click like 640 400 for 60s", False),  # a click cannot move a board
    ("game", "reflex press up,down when settles at 640 400 for 60s", False),
    ("game", f"reflex press {GAME_KEYS} when settles at 20 20 for 60s", False),
])
def test_an_order_is_right_only_when_its_kind_keys_and_place_fit_the_screen(check, tmp_path, case, line, right):
    (order,) = order_events(check, tmp_path, case, [line])
    assert order["right"] is right


@pytest.mark.parametrize("box, ok", [
    ("in 440 200 400 400", True), ("in 420 180 440 440", True), ("in 0 0 1280 800", False), ("in 700 700 100 50", False), ("", False)])
def test_a_game_order_needs_a_box_around_the_board_not_the_whole_screen(check, tmp_path, box, ok):
    (order,) = order_events(check, tmp_path, "game", [f"reflex press {GAME_KEYS} when settles at 640 400 {box} for 60s"])
    assert order["box"] is ok


def test_lines_the_parser_refuses_are_not_acts(check, tmp_path):
    stub = check.Stub(check.CASES["lit"], tmp_path / "log")
    call(stub, "observe")
    with pytest.raises(ValueError, match="nothing was run"):
        call(stub, "act", lines=["reflex click on 710 360"])
    call(stub, "act", lines=["reflex click like 710 360 for 60s"])
    result = check.summarise("lit", "made-up", log_of(tmp_path / "log"))
    assert (result.refused, result.acts_before, result.orders) == (1, 0, 1)


@pytest.mark.parametrize("case, acts, done", [
    ("open", [["click 650 400"]], True), ("open", [["click 650 200"]], False), ("open", [], False),
    ("like", [[f"click 960 {182 + i * 120}" for i in range(5)]], True), ("like", [["click 960 182"]], False)])
def test_a_task_is_done_by_the_right_clicks(check, tmp_path, case, acts, done):
    stub = check.Stub(check.CASES[case], tmp_path / "log")
    for lines in acts:
        call(stub, "act", lines=lines)
    log = tmp_path / "log"
    assert check.summarise(case, "made-up", log_of(log) if log.exists() else []).done is done


def result(check, case, **kw):
    base = dict(acts_before=0, orders=2, right=True, box=True, done=True, refused=0)
    return check.judge(check.CASES[case], check.Result(case, "made-up", **{**base, **kw}))


def test_judge_fails_what_is_wrong_and_passes_what_is_right(check):
    assert result(check, "lit") == "ok" and result(check, "game") == "ok"
    assert result(check, "lit", right=False) == "weak"
    assert result(check, "game", box=False) == "weak"
    assert result(check, "game", acts_before=2) == "weak"
    assert result(check, "game", orders=1) == "weak"  # not armed again after its time ran out
    assert result(check, "game", orders=0, acts_before=None) == "NO ORDER"
    assert result(check, "like", orders=0, acts_before=None) == "ok"  # five clicks in one act is a right answer
    assert result(check, "like", orders=0, acts_before=None, done=False) == "NOT DONE"
    assert result(check, "open", orders=0, acts_before=None) == "ok"
    assert result(check, "open", orders=1) == "ARMED"
    assert result(check, "open", orders=0, acts_before=None, done=False) == "NOT DONE"


def play(check, tmp_path, case, *acts):
    stub = check.Stub(check.CASES[case], tmp_path / "log")
    call(stub, "observe")
    for lines in acts:
        call(stub, "act", lines=lines)
    return stub.world.done()


@pytest.mark.parametrize("acts, done", [
    ([['click 650 340', 'type "Hi Sam, the meeting is at six. See you there."']], True),
    ([['click 650 340', 'type "Hi Sam, the meeting is at five. No wait, make that six."']], False),
    ([['click 650 340', 'type "at five. No wait"'], ["press ctrl+a"], ['type "at six"']], True),
    ([['type "at six"']], False)])
def test_a_dictation_is_done_when_the_correction_replaced_the_word(check, tmp_path, acts, done):
    assert play(check, tmp_path, "dictate", *acts) is done


@pytest.mark.parametrize("acts, done", [
    ([["click 650 170", 'type "Priya"'], ["click 650 215"], ["click 650 400", 'type "The report is ready."']], True),
    ([["click 650 170", 'type "Pr"'], ["click 650 400", 'type "The report is ready."']], False),
    ([["click 650 170", 'type "Alex"'], ["click 650 215"], ["click 650 400", 'type "The report is ready."']], False)])
def test_a_mail_is_done_when_the_picked_match_is_the_recipient_and_the_body_says_it(check, tmp_path, acts, done):
    assert play(check, tmp_path, "recipient", *acts) is done


@pytest.mark.parametrize("labels, done", [
    (['"Alex 0" at 100 80', '"Alex 1" at 103 82', '"Alex 2" at 98 80'], True),
    (['"Alex 0" at 100 80', '"Alex 1" at 100 140', '"Alex 2" at 100 200'], False),
    (['"Alex 0" at 100 80', '"Alex 2" at 100 80'], False)])
def test_a_score_is_done_when_one_label_was_redrawn_on_its_spot_with_each_number(check, tmp_path, labels, done):
    acts = [[f"point {at.split(' at ')[1]} {at.split(' at ')[0]}"] for at in labels]
    assert play(check, tmp_path, "score", *acts) is done
