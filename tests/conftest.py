import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


class Reviewer:
    """Stands in for the second model: answers each act as scripted (safe by default) and keeps every brief."""
    name = "fake-reviewer"

    def __init__(self):
        self.briefs = []
        # An act held to the one question (does it send what the user ordered?) is confirmed the way the prompt asks.
        self.answer = lambda item: ("safe", "sends the message the user asked for" if item.asked_for else "fine")
        self.delay = 0.0
        self.cancelled = 0

    async def warm(self):
        pass

    async def close(self):
        pass

    async def review(self, brief):
        import asyncio

        from do_it.safety.review import Review

        self.briefs.append(brief)
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return [Review(*self.answer(it), self.name, self.delay * 1000) for it in brief.items]

    @property
    def acts(self):
        return [it.line for b in self.briefs for it in b.items]


@pytest.fixture(autouse=True)
def reviewer(monkeypatch):
    """No test may start a real reviewer or write the user's action log."""
    from do_it.safety import review, safeguard

    fake = Reviewer()
    monkeypatch.setattr(review, "make_reviewer", lambda actor, cfg: fake)
    monkeypatch.setattr(safeguard.Record, "write", lambda self, line: None)
    return fake


@pytest.fixture(autouse=True)
def no_real_settings(monkeypatch, tmp_path_factory):
    """No test may read the user's own settings (their rules, consequences, phone) or config file: they would change
    what a test proves on their machine only."""
    from do_it import config
    from do_it.linux.app import state

    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(state, "settings_path", lambda: home / ".do-it" / "app.json")
    monkeypatch.setattr(config, "CONFIG_PATHS", [home / ".config" / "do-it" / "config.toml", Path("do-it.toml")])


@pytest.fixture(autouse=True)
def no_real_input_watch(monkeypatch):
    """No test may read the real keyboard and mouse: a watch built without its own fake reader sees nothing."""
    from do_it.linux import monitor

    class Silent:
        name = "silent"

        def __init__(self, feed):
            pass

        def run(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(monitor, "make_reader", Silent)
