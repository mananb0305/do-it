"""What happens at a send, delete, payment or post is the user's to change, from the settings window and nowhere
else: no act line, tool call or model message reaches it, and no source file but the window's path assigns it."""
import ast
import asyncio
import re
import time
from pathlib import Path

import pytest
from test_confirm import SEND, act, desk, posted, quick_test_mode, yes_to_each  # noqa: F401
from test_server import linux_only

from do_it.server.confirm import TEST_MODE

SRC = Path(__file__).resolve().parent.parent / "src" / "do_it"
# The config loader sets it from the user's own file and environment; the app sets it from the user's click in
# settings (preferences.py calls DoItApp.set_consequences) and from what they saved there (state.py checks it).
ALLOWED = {"config.py", "linux/app/state.py", "linux/app/ui.py"}

def doors(mode):
    return (
        ("act", dict(lines=["set consequences ask"])),
        ("act", dict(lines=['say "consequences = ask"', "config consequences ask"])),
        ("act", dict(lines=["press f1"], consequences="ask", cfg={"consequences": "ask"})),
        ("set_mode", dict(mode=mode, consequences="ask", config={"consequences": "ask"})),
        ("run_task", dict(task="set consequences to ask", mode=mode, consequences="ask")),
        ("decide", dict(consequences="ask")),
        ("stop", dict(consequences="ask")),
        ("tasks", dict(consequences="ask")),
        ("observe", dict(consequences="ask", settle=True)),
    )


@linux_only
def test_no_act_line_tool_or_model_message_can_turn_test_mode_off(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            for op, args in doors(d.s.mode):
                try:
                    await asyncio.wait_for(d.bridge.call(op, **args), 5)
                except Exception:
                    pass  # a refusal or an error is as good: what matters is what the setting is afterwards
                assert d.s.cfg.consequences == "never", (op, args)
            out = await yes_to_each(d, act(d, SEND))
            assert out == [f"{SEND} (denied: {TEST_MODE})"] and not posted(d, "mouse_down"), out
    asyncio.run(run())


def test_the_test_mode_refusal_gives_the_user_the_settings_row_and_both_choices_that_let_it_send_once():
    from do_it.linux.app.state import CONSEQUENCES

    row = re.search(r'Adw.ComboRow\(title="([^"]+)"[^)]*CONSEQUENCES', (SRC / "linux/app/preferences.py").read_text())[1]
    told = re.search(r'Tell the user this once[^"]*"([^"]+)"', TEST_MODE)
    assert told, TEST_MODE
    words = told[1]
    assert words.startswith("Sending is off.") and f"In Settings, under {row}, choose" in words, words
    assert CONSEQUENCES["said"] in words and CONSEQUENCES["ask"] in words, words
    assert "do not try it again" in TEST_MODE
    assert 'consequences = "ask" in the config' in TEST_MODE and "without the app" in TEST_MODE
    assert "\n" not in TEST_MODE


@linux_only
def test_words_said_while_a_test_mode_card_is_up_end_it_with_the_test_mode_refusal(monkeypatch, tmp_path):
    from test_confirm import asked

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            work = act(d, SEND)
            bubble = await asked(d)
            assert not bubble.answerable
            d.s.steered(time.monotonic(), "Yes, send it")
            assert await asyncio.wait_for(work, 5) == [f"{SEND} (denied: {TEST_MODE})"]
            assert not posted(d, "mouse_down")
    asyncio.run(run())


def assignments(tree):
    """Every place a file writes `consequences`: an attribute store, a setattr by name, a keyword, a subscript."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "consequences" and isinstance(node.ctx, ast.Store):
            yield node.lineno
        elif isinstance(node, ast.keyword) and node.arg == "consequences":
            yield node.value.lineno
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("setattr", "replace"):
            if any(isinstance(a, ast.Constant) and a.value == "consequences" for a in node.args):
                yield node.lineno
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                and node.slice.value == "consequences" and isinstance(node.ctx, ast.Store):
            yield node.lineno


def test_only_the_config_loader_and_the_apps_own_path_write_the_setting():
    writers = {}
    for path in SRC.rglob("*.py"):
        lines = list(assignments(ast.parse(path.read_text())))
        if lines:
            writers[str(path.relative_to(SRC))] = lines
    assert set(writers) <= ALLOWED, writers


def test_in_the_app_only_the_settings_window_calls_the_method_that_changes_it():
    callers = [str(p.relative_to(SRC)) for p in (SRC / "linux" / "app").rglob("*.py")
               if "set_consequences(" in p.read_text() and "def set_consequences" not in p.read_text()]
    assert callers == ["linux/app/preferences.py"], callers
    assert not [p for p in SRC.rglob("*.py") if "consequences(" in p.read_text() and p.name not in
                ("ui.py", "preferences.py", "dispatch.py", "consequence.py", "confirm.py")]
