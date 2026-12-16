"""What the user's words do to a session that is already working: the pause lifts, the order ends, a batch is cut."""
import asyncio
import time

import pytest
from test_reflex_session import LINE, rig, run, until
from test_server import linux_only

from do_it.control import Cause, Grant, Interrupt, Phase, Source

pytestmark = linux_only


def test_speaking_after_taking_the_mouse_lets_the_session_act_again():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            s.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
            assert s.authority.state.phase is Phase.PAUSED
            with pytest.raises(ValueError, match="took over"):
                await s.call("act", lines=["click 70 70"])
            s.steered(time.monotonic())
            await s.call("act", lines=["click 70 70"])
            assert r.hand.clicks
    run(go)


def test_speech_that_ended_before_the_mouse_was_taken_does_not_lift_the_pause_but_speech_after_it_does():
    async def go():
        async with rig(app=True) as (r, s):
            spoke = time.monotonic()
            s.asked(spoke)
            await s.call("observe")
            s.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
            s.steered(spoke)
            assert s.authority.state.phase is Phase.PAUSED
            with pytest.raises(ValueError, match="took over"):
                await s.call("act", lines=["click 70 70"])
            s.steered(time.monotonic())
            await s.call("act", lines=["click 70 70"])
            assert r.hand.clicks
    run(go)


def test_a_batch_granted_as_the_user_speaks_is_not_ended_by_the_words():
    """The decision to post Asked and the post are one step: a Grant between them would have its batch ended."""
    from do_it.control import Authority

    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            granted = []
            real = Authority.state

            def racing(authority):
                snapshot = real.fget(authority)
                if not granted:  # the user's words are being decided on, and a batch is granted just then
                    granted.append(authority.post(Grant()).lease)
                return snapshot

            Authority.state = property(racing)
            try:
                s.steered(time.monotonic())
                if not granted:
                    granted.append(s.authority.post(Grant()).lease)
            finally:
                Authority.state = real
            assert s.authority.state.phase is Phase.ACTING and granted[0].alive
    run(go)


def test_speaking_after_a_stop_lets_the_session_act_again_but_speech_from_before_it_does_not():
    async def go():
        async with rig(app=True) as (r, s):
            started = time.monotonic()
            s.asked(started)
            await s.call("observe")
            await s.call("stop")
            await asyncio.sleep(0.2)  # the stop the transition starts
            s.steered(started)
            with pytest.raises(ValueError, match="stopped"):
                await s.call("act", lines=["click 70 70"])
            s.steered(time.monotonic())
            await s.call("act", lines=["click 70 70"])
            assert r.hand.clicks
    run(go)


def test_speaking_ends_a_batch_that_is_acting_but_words_from_before_it_do_not():
    async def go():
        async with rig(app=True) as (r, s):
            before = time.monotonic()
            s.asked(before)
            lease = s.authority.post(Grant()).lease
            s.steered(before)
            assert s.authority.state.phase is Phase.ACTING and lease.alive
            s.steered(time.monotonic())
            assert s.authority.state.phase is Phase.LISTENING and not lease.alive
    run(go)


def test_speaking_ends_a_standing_order_so_the_observe_waiting_on_it_returns_at_once():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            await s.call("act", lines=[LINE])
            await until(lambda: r.hits > 2, "never clicked")
            waiting = asyncio.create_task(s.call("observe"))
            await asyncio.sleep(0.1)
            assert not waiting.done()
            t0 = time.monotonic()
            s.steered(time.monotonic())
            seen = await asyncio.wait_for(waiting, 2)
            assert time.monotonic() - t0 < 1 and "said something" in seen["reflex"]["ended"]
            clicks = len(r.hand.posted)
            await asyncio.sleep(0.2)
            assert len(r.hand.posted) == clicks and not s.ordering()
    run(go)
