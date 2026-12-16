import asyncio

import pytest
from test_server import QuietUser, linux_only, live_bridge

from do_it import ink


@linux_only
def test_act_draws_on_the_ink_and_posts_nothing(monkeypatch, tmp_path):
    canvas = []

    class Canvas:
        def show(self, scene, views):
            canvas.append(scene)

    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            bridge.local.ink = ink.Ink(Canvas())
            out = await bridge.call("act", lines=["color red", "circle 64 48 10", 'point 10 10 "Aesha"'])
            assert all("error" not in str(r) for r in out), out
            assert [e for e in hand.posted if e.kind != "sleep"] == []
        finally:
            await bridge.close()

    asyncio.run(run())
    ring, tag = (i for i in canvas[-1].items)
    assert ring.mark == ink.Ring((64.5, 48.5), 10) and ring.color == "#ea4335"
    assert tag.mark == ink.Tag((10.5, 10.5), "Aesha")


@linux_only
def test_drawing_takes_no_lease_so_it_works_when_no_request_is_open(monkeypatch, tmp_path):
    from do_it.control import Phase

    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            s = bridge.local
            s.app = True  # as in the app, where only the user's words open a request
            before = s.authority.state
            await bridge.call("act", lines=["color red", "circle 64 48 10"])
            assert s.authority.state == before and before.phase is Phase.IDLE
            with pytest.raises(ValueError, match="no request"):
                await bridge.call("act", lines=["circle 64 48 10", "click 2 3"])
            assert hand.posted == []
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_a_session_without_ink_accepts_drawing_lines_and_posts_nothing(monkeypatch, tmp_path):
    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            await bridge.call("act", lines=['text "hello"'])
            assert [e for e in hand.posted if e.kind != "sleep"] == []
        finally:
            await bridge.close()

    asyncio.run(run())



def test_a_remote_session_refuses_drawing_lines_instead_of_sending_them_as_input():
    from test_server import client

    async def run():
        async with client() as (ws, s):
            out = await asyncio.wait_for(s.call("act", lines=['point 10 10 "Aesha"', "circle 10 10 5"]), 5)
            assert all("error" in str(r) for r in out), out

    asyncio.run(run())
