"""No test reads the settings of whoever runs the suite: their own rules and config would change what it proves."""
import asyncio
from pathlib import Path

from do_it.linux.app.state import Settings
from test_server import QuietUser, linux_only, live_bridge


@linux_only
def test_a_live_session_holds_to_none_of_the_rules_saved_in_the_home_it_runs_in(monkeypatch, tmp_path):
    home = tmp_path / "home"
    Settings(rules=[{"text": "Never open Firefox", "on": True}]).save(home / ".do-it" / "app.json")
    monkeypatch.setenv("HOME", str(home))

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            assert bridge.local.safeguard.rules.rules == ()
        finally:
            await bridge.close()
    asyncio.run(run())


def test_no_config_file_is_read_from_the_home_of_whoever_runs_the_suite():
    from do_it import config

    assert not [p for p in config.CONFIG_PATHS if Path.home() in p.parents]
