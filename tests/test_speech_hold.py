"""A batch that is acting holds its next line while the user's words are made out: timelines on the stage rig, and the
app's wiring with fakes. No mic, no speech service, no real desktop."""
import asyncio
import time
import types

import pytest
from test_reflex_session import LINE, rig, run, until
from test_server import linux_only

from do_it.linux.app.brains import Host
from do_it.linux.app.state import Settings
from do_it.server.dispatch import HOLD_S, SpeechHold

LINES = ["click 70 70", "click 310 70", "press a"]


def speaks_at_first_click(r, s):
    """The user begins to speak as the batch's first line lands (VAD onset, as the app's Host.hold begins it)."""
    real = r.hand.on_click

    def clicked(x, y):
        real(x, y)
        if len(r.hand.clicks) == 1:
            s.speech_hold.begin()

    r.hand.on_click = clicked


@linux_only
def test_a_correction_said_while_a_batch_acts_cuts_it_at_the_line_it_held():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            speaks_at_first_click(r, s)
            acting = asyncio.create_task(s.call("act", lines=LINES))
            await until(lambda: s.speech_hold.waiting, "the second line never waited")
            await asyncio.sleep(0.1)
            assert len(r.hand.clicks) == 1 and not acting.done()
            note = s.steered(time.monotonic(), "no, the other one")  # what Host.steer does, then it ends the hold
            s.speech_hold.end()
            out = await asyncio.wait_for(acting, 2)
            assert len(r.hand.clicks) == 1
            assert out[0] == "click 70 70 (ok)" and all("(cut: the user said something)" in o for o in out[1:])
            assert note == "Ran: click 70 70 (ok). Cut: click 310 70; press a."
    run(go)


@linux_only
def test_words_that_come_to_nothing_let_the_batch_go_on_from_the_line_that_waited():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            speaks_at_first_click(r, s)
            acting = asyncio.create_task(s.call("act", lines=LINES))
            await until(lambda: s.speech_hold.waiting, "the second line never waited")
            await asyncio.sleep(0.2)
            assert len(r.hand.clicks) == 1
            t0 = time.monotonic()
            s.speech_hold.end()  # a cough: junk, so the hearing says it came to nothing
            out = await asyncio.wait_for(acting, 2)
            assert out == [f"{line} (ok)" for line in LINES] and len(r.hand.clicks) == 2
            assert time.monotonic() - t0 < 0.2
    run(go)


@linux_only
def test_a_noisy_room_slows_a_batch_by_at_most_the_bound_a_line_and_never_freezes_it():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            s.speech_hold.max_s = 0.3
            real = r.hand.on_click

            def noise(x, y):  # an onset at every line, and nothing ever ends the hold
                real(x, y)
                s.speech_hold.begin()

            r.hand.on_click = noise
            t0 = time.monotonic()
            out = await asyncio.wait_for(s.call("act", lines=LINES), 3)
            took = time.monotonic() - t0
            assert out[:3] == [f"{line} (ok)" for line in LINES]  # every line ran (the key may show no change)
            assert 0.25 < took < 2 * 0.3 + 0.4  # two lines after an onset, each waits at most the bound
    run(go)


@linux_only
def test_a_standing_orders_clicks_are_never_held():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            await s.call("act", lines=[LINE])
            await until(lambda: r.hits > 2, "never clicked")
            s.speech_hold.max_s = 10
            s.speech_hold.begin()
            hits = r.hits
            await until(lambda: r.hits > hits + 2, "the order's clicks waited on the hold", timeout=2)
            assert s.speech_hold.on
    run(go)


def test_the_bound_is_a_second_and_a_half():
    assert HOLD_S == 1.5


def test_a_hold_does_not_grow_while_it_lasts_and_ends_by_itself():
    now = [0.0]
    hold = SpeechHold(1.5, clock=lambda: now[0])
    assert not hold.on
    hold.begin()
    now[0] = 1.0
    hold.begin()  # more speech, or noise: the hold still ends 1.5 s after it began
    assert hold.on and hold.until == 1.5
    now[0] = 1.5
    assert not hold.on
    hold.begin()
    assert hold.until == 3.0


def test_a_line_waits_only_while_held_and_end_frees_every_line_that_waits():
    async def go():
        hold = SpeechHold(5)
        assert await hold.wait() == 0.0
        hold.begin()
        waits = [asyncio.create_task(hold.wait()) for _ in range(2)]
        await asyncio.sleep(0.05)
        assert not any(w.done() for w in waits)
        hold.end()
        assert all(0.04 < t < 0.5 for t in await asyncio.gather(*waits))
        assert hold.waiting == []
    asyncio.run(go())


# ------------------------------------------------------------------------------------------------- the app's wiring

def host_on(running):
    """Host's own hold, unhold and steer on a stand-in: a loop that runs what it is given at once."""
    order = []
    hold = SpeechHold()
    end = hold.end
    hold.end = lambda: (order.append("end"), end())
    session = types.SimpleNamespace(running=running, speech_hold=hold,
                                    steered=lambda started, text: order.append("steered") or "a note")
    host = types.SimpleNamespace(closed=False, session=session,
                                 loop=types.SimpleNamespace(call_soon_threadsafe=lambda fn: fn()))
    for name in ("hold", "unhold", "on_loop", "steer"):
        setattr(host, name, getattr(Host, name).__get__(host))
    return host, hold, order


def test_speech_holds_only_a_batch_that_is_acting():
    host, hold, _ = host_on(running=None)
    host.hold()
    assert not hold.on
    host, hold, _ = host_on(running=object())
    host.hold()
    assert hold.on
    host.unhold()
    assert not hold.on


def test_the_hold_ends_after_the_words_are_told_to_the_session_so_the_held_line_sees_the_cut():
    host, hold, order = host_on(running=object())
    host.hold()
    assert host.steer(1.0, "no, the other one") == "a note"
    assert order == ["steered", "end"] and not hold.on


def test_a_closed_host_holds_nothing():
    host, hold, _ = host_on(running=object())
    host.closed = True
    host.hold()
    assert not hold.on


def test_the_hands_free_mic_begins_the_hold_and_ends_it_when_the_words_come_to_nothing(monkeypatch):
    from do_it.linux.app import ui
    from do_it.linux.app.voice import Hearing

    for key in ("DEEPGRAM_API_KEY", "SARVAM_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    backends = ui.RealBackends(Settings(live_listen=True), lambda kind, text: None, lambda pcm: None, None)
    calls = []
    backends.host = types.SimpleNamespace(hold=lambda: calls.append("hold"), unhold=lambda: calls.append("unhold"))
    hearing = backends.voice("claude")
    assert isinstance(hearing, Hearing)
    hearing.on_speech()
    hearing.on_quiet()
    assert calls == ["hold", "unhold"]
    assert hearing.gate("Open Firefox.") == "Open Firefox."


@pytest.mark.parametrize("named, busy, text, kept", [
    (False, False, "Open Firefox.", "Open Firefox."),
    (False, False, "She said click the blue button.", None),
    (False, True, "She said click the blue button.", "She said click the blue button."),  # dictation, mid-task
    (True, False, "Open Firefox.", None),
    (True, True, "no, the other one", None),
    (True, True, "No, stop.", "No, stop."),  # stopping by voice never needs the name
    (True, False, "wait", "wait"),
    (True, False, "Do it, open Firefox.", "open Firefox."),
    (True, True, "Do it, no, the other one", "no, the other one"),
])
def test_what_always_listening_acts_on_follows_the_setting_and_whether_a_task_runs(named, busy, text, kept):
    from do_it.linux.app import ui

    backends = ui.RealBackends(Settings(live_listen=True, wake_word=named), lambda kind, text: None,
                               lambda pcm: None, None)
    backends.runners["claude"] = types.SimpleNamespace(busy=busy)
    assert backends.heed(text) == kept


@pytest.mark.parametrize("ago, kept", [(None, None), (5, "I don't understand."), (25, "I don't understand."),
                                       (120, None)])
def test_words_shortly_after_do_it_answered_are_heard_however_they_read(ago, kept):
    from do_it.linux.app import ui

    backends = ui.RealBackends(Settings(live_listen=True), lambda kind, text: None, lambda pcm: None, None)
    backends.runners["claude"] = types.SimpleNamespace(busy=False, last=None if ago is None else time.time() - ago)
    assert backends.heed("I don't understand.") == kept


def test_words_heard_only_as_following_an_answer_do_not_open_the_way_for_the_next_so_a_tv_never_loops():
    """Background speech kept once after an answer gets its own answer: the words after that must read as a request,
    until one does."""
    from do_it.linux.app import ui

    backends = ui.RealBackends(Settings(live_listen=True), lambda kind, text: None, lambda pcm: None, None)
    runner = backends.runners["claude"] = types.SimpleNamespace(busy=False, last=time.time())
    assert backends.heed("The podcast is back this week.") == "The podcast is back this week."
    runner.last = time.time()  # Do It answered it
    assert backends.heed("Stay tuned for more.") is None
    assert backends.heed("Open Firefox.") == "Open Firefox."
    runner.last = time.time()
    assert backends.heed("I don't understand.") == "I don't understand."
