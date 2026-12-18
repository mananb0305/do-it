"""`open` and `focus` through a session: the act result says what happened, an error ends the batch, a dry run starts
nothing, a cut ends the wait for the window, and neither verb touches the keyboard or the mouse."""
import asyncio
import time

from test_reflex_session import rig, run
from test_server import linux_only
from test_workspace import ORCA, Hypr, mirror

from do_it.linux.hyprland import Space
from do_it.linux.launch import Outcome

pytestmark = linux_only


class FakeApps:
    def __init__(self, open_=None, focus=None):
        self.calls = []
        self.open_, self.focus_ = open_ or Outcome(None, "started KWrite (org.kde.kwrite)"), focus or Outcome(None, "raised")

    async def open(self, name, live=True, alive=lambda: True):
        self.calls.append(("open", name, live, alive()))
        return self.open_

    async def focus(self, name, live=True, alive=lambda: True):
        self.calls.append(("focus", name, live, alive()))
        return self.focus_


def test_the_act_result_says_what_was_opened_and_the_hands_never_move():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            s.apps = FakeApps()
            out = await s.call("act", lines=['open "kwrite"', 'focus "kwrite"'])
            assert out == ['open "kwrite" (ok: started KWrite (org.kde.kwrite))', 'focus "kwrite" (ok: raised)']
            assert s.apps.calls[0][:2] == ("open", "kwrite") and r.hand.posted == []
    run(go)


def test_an_open_that_finds_several_apps_ends_the_batch_and_says_why():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            s.apps = FakeApps(open_=Outcome("several apps match: A, B; nothing was started", ""))
            out = await s.call("act", lines=['open "browser"', "press enter"])
            assert out[0] == 'open "browser" (error: several apps match: A, B; nothing was started)'
            assert len(out) == 1 and r.hand.posted == []  # the batch stopped: Enter was never pressed
    run(go)


def test_in_a_dry_run_nothing_is_started():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            s.apps = FakeApps()
            s.mode = "dry-run"
            await s.call("act", lines=['open "kwrite"'])
            assert s.apps.calls == [("open", "kwrite", False, True)]
    run(go)


def test_the_user_speaking_while_the_window_is_awaited_ends_the_wait():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            seen = []

            class Slow(FakeApps):
                async def open(self, name, live=True, alive=lambda: True):
                    while alive():
                        await asyncio.sleep(0.01)
                    seen.append(time.monotonic())
                    return Outcome(None, "stopped waiting")

            s.apps = Slow()
            work = asyncio.create_task(s.call("act", lines=['open "kwrite"', 'press enter']))
            await asyncio.sleep(0.1)
            said = time.monotonic()
            s.steered(said, "no, chromium")
            out = await asyncio.wait_for(work, 1)
            assert seen[0] - said < 0.1 and r.hand.posted == []
            assert out[1].startswith("press enter (cut")
    run(go)


def test_the_user_speaking_while_a_pages_window_is_awaited_ends_the_wait():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            seen = []

            class Slow(FakeApps):
                async def open_url(self, url, live=True, alive=lambda: True):
                    t0 = time.monotonic()
                    while alive() and time.monotonic() - t0 < 1:
                        await asyncio.sleep(0.01)
                    seen.append(time.monotonic())
                    return Outcome(None, "stopped waiting")

            s.apps = Slow()
            work = asyncio.create_task(s.call("act", lines=['open "https://example.com/"', 'press enter']))
            await asyncio.sleep(0.1)
            said = time.monotonic()
            s.steered(said, "no, the other one")
            out = await asyncio.wait_for(work, 2)
            assert seen[0] - said < 0.1 and r.hand.posted == []
            assert out[1].startswith("press enter (cut")
    run(go)


def test_the_mirror_strip_on_do_its_workspace_goes_when_the_session_ends():
    hypr = Hypr([ORCA, mirror()])

    async def go():
        async with rig(app=True) as (r, s):
            s.space = Space(hypr.ask, hypr.order)
            s.space.show()
            assert hypr.strip is not None
    run(go)
    assert hypr.strip is None
