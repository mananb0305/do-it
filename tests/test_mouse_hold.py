import asyncio

from do_it.act.events import HeldState, plan_events, release_all
from do_it.act.mapping import Mapping
from do_it.commands import Command, Rejected, parse_line
from do_it.providers.gemini_computer_use import action_to_lines

M = Mapping(1280, 800, 0, 0, 1440, 900)


def test_gemini_mouse_down_up_map_to_hold_release():
    assert action_to_lines("mouse_down", {"x": 500, "y": 500}, width=1280, height=800) == ["move 640 400", "hold mouse left"]
    assert action_to_lines("mouse_up", {"x": 500, "y": 500}, width=1280, height=800) == ["move 640 400", "release mouse"]
    assert action_to_lines("mouse_up", {}, width=1280, height=800) == ["release mouse"]
    for line in ("move 640 400", "hold mouse left", "release mouse"):
        assert isinstance(parse_line(line, width=1280, height=800), Command)


def test_mouse_hold_drag_release_events():
    held = HeldState()
    assert plan_events(parse_line("hold mouse"), M, held)[0].kind == "mouse_down"
    assert held.describe() == "mouse:left"
    assert plan_events(parse_line("hold mouse"), M, held) == []
    assert plan_events(parse_line("move 100 100"), M, held)[0].kind == "mouse_drag"
    up = plan_events(parse_line("release mouse"), M, held)
    assert up[0].kind == "mouse_up" and "cursor" in up[0].describe()
    assert plan_events(parse_line("move 100 100"), M, held)[0].kind == "mouse_move"
    plan_events(parse_line("hold mouse right"), M, held)
    assert [e.kind for e in release_all(held)] == ["mouse_up"]
    assert isinstance(parse_line("hold mouse sideways"), Rejected)


def test_mouse_hold_is_judged_like_a_click():
    from do_it.safety.consequence import Where
    from do_it.safety.rules import Act, Deny, Pass, check

    assert check(Act(parse_line("hold mouse"), Where("firefox", "Wikipedia"))) == Pass()
    assert isinstance(check(Act(parse_line("hold mouse"), Where("firefox", "Inbox - Gmail"))), Deny)


def test_gemini_vendors_registered(monkeypatch):
    from do_it.config import Config
    from do_it.providers import get_provider

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert "gemini" in get_provider("gemini-live:gemini-4-live", Config()).name
    assert "gemini" in get_provider("gemini-computer-use:gemini-3.5-flash-lite", Config()).name
