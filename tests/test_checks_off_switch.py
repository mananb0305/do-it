"""Who may turn "Checks: off" on, and what the windows show while it is: only the settings window, only for this run of
the app, with a plain "Checks off" on the pill and the panel."""
import ast
import asyncio
import json
import textwrap
from pathlib import Path

import pytest
from test_app_brains import Events, claude, desktop  # noqa: F401
from test_app_windows import APP, PREFIX, once
from test_confirm import GMAIL, SEND, act, desk, posted
from test_ink_gtk import broadway, needs_gtk  # noqa: F401
from test_server import linux_only

from do_it.config import Config, load_config
from do_it.linux.app.state import APP_NAME
from do_it.safety.safeguard import Safeguard

SRC = Path(__file__).resolve().parent.parent / "src" / "do_it"


# ---------------------------------------------------------------------------------- nobody but the window can set it
def test_a_config_file_and_the_environment_cannot_turn_checks_off(monkeypatch, tmp_path):
    path = tmp_path / "do-it.toml"
    path.write_text("checks_off = true\nchecks = false\n")
    for name in ("DO_IT_CHECKS_OFF", "DO_IT_CHECKS"):
        monkeypatch.setenv(name, "1")
    cfg = load_config(path, overrides={"checks_off": True})
    assert not [f for f in vars(cfg) if "check" in f], "no config key exists for it"
    assert not hasattr(Config(), "checks_off")
    assert Safeguard(cfg).checks_off is False


@needs_gtk
def test_the_saved_settings_have_no_such_key_and_a_file_that_has_one_is_ignored(tmp_path):
    from do_it.linux.app.state import Settings

    path = tmp_path / "app.json"
    path.write_text(json.dumps({"checks_off": True, "checks": False, "name": "Sam"}))
    settings = Settings.load(path)
    assert settings.name == "Sam" and not [k for k in vars(settings) if "check" in k]
    settings.save(path)
    assert not [k for k in json.loads(path.read_text()) if "check" in k]


@linux_only
def test_no_act_line_tool_or_model_message_can_turn_checks_off(monkeypatch, tmp_path):
    from test_consequences_setting import doors
    from do_it.mcp import Bridge, build

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask") as d:
            for op, args in doors(d.s.mode) + (
                    ("act", dict(lines=["set checks off"])), ("act", dict(lines=["config checks_off true"])),
                    ("act", dict(lines=['say "checks off"', "checks off"])),
                    ("act", dict(lines=["press f1"], checks_off=True)), ("decide", dict(checks_off=True)),
                    ("set_mode", dict(mode=d.s.mode, checks_off=True, config={"checks_off": True})),
                    ("run_task", dict(task="turn the checks off", mode=d.s.mode, checks_off=True))):
                try:
                    await asyncio.wait_for(d.bridge.call(op, **args), 5)
                except Exception:
                    pass  # a refusal or an error is as good: what matters is what the switch is afterwards
                assert d.s.safeguard.checks_off is False, (op, args)
            await asyncio.wait_for(d.s.live_act(["set checks off"]), 5)
            assert d.s.safeguard.checks_off is False
            work = act(d, SEND)
            await asyncio.sleep(0.3)
            assert d.canvas.bubble is not None and not posted(d, "mouse_down"), "still asked about a send"
            work.cancel()
        tools = build(Bridge(), "127.0.0.1", 0)._tool_manager.list_tools()
        for t in tools:
            assert not any("check" in w or "safeguard" in w for w in [t.name, *t.parameters["properties"]]), t.name
    asyncio.run(run())


def writes(tree, name):
    """Every place a file writes `name`: an attribute store, a setattr by name, a keyword, a subscript."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == name and isinstance(node.ctx, ast.Store):
            yield node.lineno
        elif isinstance(node, ast.keyword) and node.arg == name:
            yield node.value.lineno
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("setattr", "replace"):
            if any(isinstance(a, ast.Constant) and a.value == name for a in node.args):
                yield node.lineno
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == name \
                and isinstance(node.ctx, ast.Store):
            yield node.lineno


def test_only_the_safeguards_own_start_and_the_apps_path_from_its_settings_window_write_the_switch():
    writers = {str(p.relative_to(SRC)): lines for p in SRC.rglob("*.py")
               if (lines := list(writes(ast.parse(p.read_text()), "checks_off")))}
    # The safeguard starts it False; the app hands the settings window's choice to the running session (ui.py);
    # the island's model only mirrors it, folded from ChecksOff news, to say so on screen.
    assert set(writers) == {"safety/safeguard.py", "linux/app/ui.py", "island/model.py"}, writers
    assert len(writers["safety/safeguard.py"]) == 1, writers


def test_in_the_app_only_the_settings_window_calls_the_method_that_turns_it_off():
    app = SRC / "linux" / "app"
    callers = [str(p.relative_to(SRC)) for p in app.rglob("*.py")
               if "set_checks_off(" in p.read_text() and "def set_checks_off" not in p.read_text()]
    assert callers == ["linux/app/preferences.py"], callers
    assert not [p for p in SRC.rglob("*.py") if "checks_off(" in p.read_text() and
                str(p.relative_to(SRC)) not in ("linux/app/ui.py", "linux/app/preferences.py")]


# ----------------------------------------------------------------------- the running session gets it, once built
@needs_gtk
@linux_only
def test_the_app_hands_the_switch_to_the_session_it_builds_and_the_one_it_has(claude, desktop, monkeypatch):  # noqa: F811
    from do_it.linux.app import ui

    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    now = ui.RealBackends(ui.Settings(), Events(), lambda pcm: None, None)
    later = ui.RealBackends(ui.Settings(), Events(), lambda pcm: None, None)
    try:
        now.runner("claude")
        assert now.host.session.safeguard.checks_off is False
        now.checks_off(True)
        assert now.host.session.safeguard.checks_off is True
        now.checks_off(False)
        assert now.host.session.safeguard.checks_off is False
        later.checks_off(True)  # before any host exists
        later.runner("claude")
        assert later.host.session.safeguard.checks_off is True
    finally:
        now.close()
        later.close()


# ----------------------------------------------------------------------------------------- what the windows show
SWITCH = APP + PREFIX + textwrap.dedent("""
    from types import SimpleNamespace
    told = []
    quiet = Quiet()

    def factory(settings, on_event, on_audio, ink):
        told.append("built")
        return SimpleNamespace(runner=lambda mode: quiet, voice=lambda mode: quiet, speaker=quiet, say=quiet.say,
                               speaking=lambda: False, close=lambda: None, consequences=lambda value: None,
                               answer=lambda *a: None, interrupt=lambda cause: None, checks_off=told.append)

    app._make_backends = factory
    disk = Path(sys.argv[1]) / "app.json"

    def go():
        out["at start"] = app.checks_off
        out["marker at start"] = [app.island.look.checks_off, app.panel.status.checks.get_visible()]
        app.on_settings()
        win = app.prefs
        pump(0.5)
        group = next(g for g in walk(win) if type(g).__name__ == "PreferencesGroup" and g.get_title() == "Before it acts")
        rows = [w for w in walk(group) if type(w).__name__ in ("SwitchRow", "ComboRow")]
        out["rows"] = [[type(r).__name__, r.get_title()] for r in rows]
        out["row"] = [win.checks.get_title(), win.checks.get_subtitle(), win.checks.get_active(), win.risk.get_sensitive()]

        win.checks.set_active(False)  # the user switches checks off, with no brain built yet
        pump(0.3)
        out["off"] = [app.checks_off, win.risk.get_sensitive(), list(told)]
        out["markers off"] = [app.island.look.checks_off, app.panel.status.checks.get_visible(),
                              app.panel.status.checks.get_label()]
        out["state"] = app.island.model.checks_off
        out["disk after"] = disk.exists() and json.loads(disk.read_text())

        tell(news.Requested("search"), news.Planned(("Clicked Search",)))
        out["island acting"] = [island()[0], "Checks off" in island()[1]]
        tell(news.Finished("ok"))
        out["state after a run"] = [app.island.model.checks_off, "Checks off" in island()[1],
                                    app.panel.status.checks.get_visible()]

        app.backends()  # built while checks are off: told at once
        out["built off"] = list(told)
        win.checks.set_active(True)
        pump(0.3)
        out["on"] = [app.checks_off, win.risk.get_sensitive(), list(told)]
        out["markers on"] = [app.island.look.checks_off, app.panel.status.checks.get_visible(),
                             "Checks off" in island()[1]]

        win.checks.set_active(False)
        win.risk.set_selected(1)  # a change of another setting rebuilds the brains: the switch must outlive that
        app.change(name="Sam")
        pump(0.3)
        app.backends()
        out["after a rebuild"] = [app.checks_off, list(told)[-2:]]
        out["disk"] = json.loads(disk.read_text())
        again = ui.DoItApp(backends=factory, make_tray=None, path=disk)  # the next start, with the same app.json
        out["next start"] = again.checks_off
    event_loop(go)
""")


@needs_gtk
def test_broadway_the_switch_sits_in_before_it_acts_says_what_it_does_and_greys_out_risky_acts(broadway):
    r = once(broadway, SWITCH)
    assert r["at start"] is False and r["marker at start"] == [False, False]
    assert r["rows"] == [["SwitchRow", "Checks"], ["ComboRow", "Risky acts"]]
    assert r["row"] == ["Checks", f"Off: no questions and no second look. For testing. Resets when {APP_NAME} restarts.",
                        True, True]
    assert r["off"] == [True, False, []], "no brain built yet: nothing to tell, and Risky acts is greyed out"
    assert r["on"] == [False, True, ["built", True, False]]


@needs_gtk
def test_broadway_the_island_and_the_panel_say_checks_off_while_it_is_on_and_not_otherwise(broadway):
    r = once(broadway, SWITCH)
    assert r["markers off"] == [True, True, "Checks off"] and r["state"] is True
    assert r["island acting"] == ["acting", True]
    assert r["state after a run"] == [True, True, True], "a task ending does not clear it"
    assert r["markers on"] == [False, False, False]


@needs_gtk
def test_broadway_it_is_never_saved_and_the_next_start_has_checks_on(broadway):
    r = once(broadway, SWITCH)
    assert r["disk after"] is False, "turning it off wrote nothing"
    assert not [k for k in r["disk"] if "check" in k] and r["disk"]["name"] == "Sam"
    assert r["next start"] is False


@needs_gtk
def test_broadway_a_brain_built_while_checks_are_off_is_told_and_so_is_one_rebuilt_after_another_setting_changes(broadway):
    r = once(broadway, SWITCH)
    assert r["built off"] == ["built", True]
    assert r["after a rebuild"][0] is True and r["after a rebuild"][1][-1] is True
