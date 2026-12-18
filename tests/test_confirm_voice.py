"""A question on the overlay against hands-free talking: what the user's words, Stop and the talk key do to it.
The real Host, Session, ClaudeRunner and Hearing, a fake claude, a fake mic, a canvas and a recording hand."""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import pytest
from test_app_brains import Keys, Overlay, claude, desktop, new_frame, wait_for  # noqa: F401
from test_confirm import GMAIL, Canvas
from test_reflex_session import LINE, rig, run, until
from test_server import linux_only
from test_stop_timelines import KINDS, LONG_TASK, begin_task, rig_for  # noqa: F401

from do_it import ink
from do_it.config import Config
from do_it.control import SPOKE, Asked, Authority, Cause, ConfirmTicket, Grant, Hold, Interrupt, No, Phase, Source, Yes
from do_it.server.session import Session

pytestmark = linux_only
SEND = 'click 2 3 "Send"'


@pytest.fixture
def overlay(monkeypatch):
    """Questions are asked on a canvas, in Claude mode's app, about a window that looks like mail."""
    from do_it.linux.app import ui

    shown = Overlay()
    real = ui.RealBackends
    monkeypatch.setattr(ui, "RealBackends", lambda s, e, a, i, **kw: real(s, e, a, ink.Ink(shown), **kw))
    monkeypatch.setattr(Session, "where", lambda self, point: GMAIL)
    return shown


def with_timeout(monkeypatch, seconds=30.0):
    monkeypatch.setattr("test_stop_timelines.Config", lambda **kw: Config(
        **kw, consequences="ask", confirm_timeout_s=seconds))


def ask(r, overlay):
    work = r.host.post("act", lines=[SEND])
    wait_for(lambda: overlay.bubble is not None and overlay.bubble.answerable and r.phase is Phase.CONFIRMING, "no question")
    return work, overlay.bubble


def same_frame(host):
    async def look():
        s = host.session
        s.ring.push(replace(s.ring.newest(), t=s.clock.now()))

    host.run(look)


def finish(r, work):
    while not work.done():
        same_frame(r.host)
        time.sleep(0.03)
    return work.result()


def clicks(desktop):
    return [e for e in desktop[1].posted if e.kind == "mouse_down"]


def test_words_said_while_a_question_is_up_answer_it_as_no_and_reach_claude(
        rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for(["Actually, make it the other one."])
    begin_task(r)
    work, bubble = ask(r, overlay)
    r.utter()
    assert work.result(5) == [f"{SEND} (denied: {SPOKE})"]
    wait_for(lambda: any("the other one" in q for q in r.reqs()), f"the words never reached claude: {r.reqs()}")
    assert overlay.bubble is None and not clicks(desktop)
    wait_for(lambda: r.phase is Phase.LISTENING, f"still {r.phase}")
    assert r.host.session.authority.state.ticket is None
    r.backends.answer(True, bubble.ticket)  # a click on the card that is gone
    time.sleep(0.2)
    assert not clicks(desktop)


def test_a_request_typed_while_a_question_is_up_answers_it_as_no_too(rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for([])
    begin_task(r)
    work, bubble = ask(r, overlay)
    r.runner.start("Cancel that and open Downloads.")
    assert work.result(5) == [f"{SEND} (denied: {SPOKE})"]
    wait_for(lambda: any("open Downloads" in q for q in r.reqs()), f"the words never reached claude: {r.reqs()}")
    assert overlay.bubble is None and not clicks(desktop)


def test_a_mouse_nudge_leaves_the_question_up_and_the_click_on_yes_still_works(
        rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for([])
    begin_task(r)
    work, bubble = ask(r, overlay)
    ticket = r.host.session.authority.state.ticket
    r.host.session.on_input(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
    time.sleep(0.2)
    assert r.phase is Phase.CONFIRMING and r.host.session.authority.state.ticket == ticket
    assert overlay.bubble is bubble and not work.done()
    r.backends.answer(True, bubble.ticket)
    assert finish(r, work) == [f"{SEND} (ok)"] and len(clicks(desktop)) == 1


def test_steer_answers_a_waiting_question_as_no_and_a_yes_after_it_gets_nothing():
    class Hands:
        last_post_mono = None

        def release_held(self, put_back):
            pass

    async def go():
        a = Authority(Hands())
        seen = []
        a.subscribe(seen.append, asyncio.get_running_loop())
        a.post(Asked(time.monotonic()))
        held = a.post(Grant()).lease
        a.post(Hold(held.epoch, ConfirmTicket()))
        ticket = a.state.ticket
        a.steer(time.monotonic())
        await asyncio.sleep(0)
        assert a.state.phase is Phase.LISTENING and a.state.ticket is None
        declined = next(t for t in seen if t.before.phase is Phase.CONFIRMING)
        assert declined.why == No(ticket.id, SPOKE) and declined.after.phase is Phase.LISTENING
        yes = a.post(Yes(ticket.id))
        assert yes.lease is None and a.state.phase is Phase.LISTENING

    asyncio.run(go())


def test_words_said_while_a_question_is_up_end_it_as_no_even_if_a_yes_follows_and_leave_no_lease():
    async def go():
        async with rig(app=True) as (r, s):
            s.cfg.consequences = "ask"
            canvas = Canvas()
            s.ink = ink.Ink(canvas)
            Session.where, real = (lambda self, point: GMAIL), Session.where
            try:
                s.asked(time.monotonic())
                await s.call("observe")
                work = asyncio.create_task(s.call("act", lines=['click 70 70 "Send"', LINE]))
                await until(lambda: canvas.bubble is not None and canvas.bubble.answerable, "no question")
                ticket = canvas.bubble.ticket
                s.steered(time.monotonic())
                s.authority.post(Yes(ticket))
                out = await asyncio.wait_for(work, 5)
                assert f"denied: {SPOKE}" in out[0] and not r.hand.clicks, out
                assert not s.ordering() and s.authority.state.phase is Phase.LISTENING
                assert s.authority.post(Grant()).lease.alive, "no lease was left behind"
            finally:
                Session.where = real
    run(go)


def test_words_said_while_a_question_is_up_leave_no_lease_when_the_answer_is_no():
    async def go():
        async with rig(app=True) as (r, s):
            s.cfg.consequences = "ask"
            canvas = Canvas()
            s.ink = ink.Ink(canvas)
            Session.where, real = (lambda self, point: GMAIL), Session.where
            try:
                s.asked(time.monotonic())
                await s.call("observe")
                work = asyncio.create_task(s.call("act", lines=['click 70 70 "Send"', LINE]))
                await until(lambda: canvas.bubble is not None and canvas.bubble.answerable, "no question")
                s.steered(time.monotonic())
                s.authority.post(No(canvas.bubble.ticket))
                out = await asyncio.wait_for(work, 5)
                assert "denied" in out[0] and not s.ordering() and not r.hand.clicks
                assert s.authority.state.phase is Phase.LISTENING and s.authority.post(Grant()).lease.alive
            finally:
                Session.where = real
    run(go)


@pytest.mark.parametrize("kind", KINDS)
def test_stop_button_esc_and_the_talk_key_end_the_question_as_no_and_clear_it(
        kind, rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for([])
    begin_task(r)
    work, bubble = ask(r, overlay)
    r.stop(kind)
    try:
        ended = " ".join(work.result(5))
    except ValueError as stopped:  # a stop also cancels the batch that asked
        ended = str(stopped)
    assert "denied" in ended or "interrupted" in ended, ended
    assert overlay.bubble is None and not clicks(desktop)
    assert r.phase in (Phase.PAUSED, Phase.STOPPED)
    assert r.host.session.authority.state.ticket is None


def test_after_a_no_what_the_user_says_next_is_heard_and_the_session_acts_again(
        rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for(["Try the other button."])
    begin_task(r)
    work, bubble = ask(r, overlay)
    r.backends.answer(False, bubble.ticket)
    assert work.result(5) == [f"{SEND} (denied: the user said no)"]
    r.utter()
    wait_for(lambda: any("other button" in q for q in r.reqs()), f"{r.reqs()}")
    wait_for(lambda: r.phase is Phase.LISTENING, f"still {r.phase}")
    same_frame(r.host)
    assert r.host.call("act", lines=["click 2 3 \"Archive\""]) == ["click 2 3 \"Archive\" (ok)"]


def test_after_the_question_times_out_what_the_user_says_next_is_heard_and_the_session_acts_again(
        rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch, 0.4)
    r = rig_for(["Try the other button."])
    begin_task(r)
    work, _ = ask(r, overlay)
    out = work.result(5)
    assert "no answer" in out[0] and overlay.bubble is None
    r.utter()
    wait_for(lambda: any("other button" in q for q in r.reqs()), f"{r.reqs()}")
    wait_for(lambda: r.phase is Phase.LISTENING, f"still {r.phase}")
    same_frame(r.host)
    assert r.host.call("act", lines=["click 2 3 \"Archive\""]) == ["click 2 3 \"Archive\" (ok)"]


def test_saying_yes_answers_the_card_yes_and_the_act_runs(rig_for, claude, desktop, overlay, monkeypatch):
    """The user's choice: a plain spoken yes is a yes, though a yes from a video or someone nearby could send."""
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for(["Yes, send it."])
    begin_task(r)
    work, bubble = ask(r, overlay)
    r.utter()
    assert finish(r, work) == [f"{SEND} (ok)"] and len(clicks(desktop)) == 1


def test_a_yes_with_more_after_it_is_words_not_a_yes_and_ends_the_card_as_no(
        rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    with_timeout(monkeypatch)
    r = rig_for(["Yes, but change the text first."])
    begin_task(r)
    work, bubble = ask(r, overlay)
    r.utter()
    assert work.result(5) == [f"{SEND} (denied: {SPOKE})"]
    wait_for(lambda: any("change the text" in q for q in r.reqs()), f"{r.reqs()}")
    assert not clicks(desktop) and overlay.bubble is None


def held_card(accept=True):
    class Hands:
        last_post_mono = None

        def release_held(self, put_back):
            pass

    a = Authority(Hands())
    a.post(Asked(time.monotonic()))
    held = a.post(Grant()).lease
    a.post(Hold(held.epoch, ConfirmTicket(accept)))
    return a


@pytest.mark.parametrize("words", ["Yes.", "yeah", "Yep!", "Haan.", "ha", "Yes, send it.", "yes yes", "Yeah, go ahead."])
def test_a_plain_spoken_yes_said_after_the_card_came_up_answers_it_yes(words):
    a = held_card()
    assert a.steer(time.monotonic(), words) is False, "a yes cuts nothing"
    assert a.state.phase is Phase.ACTING and a.state.ticket is None


@pytest.mark.parametrize("words", ["No.", "Yes, but change the text first.", "yes and then delete the other one", "Okay.",
                                   "send it to Bob instead", "", "What does it say?"])
def test_anything_but_a_plain_yes_answers_it_no_for_the_model_to_read(words):
    a = held_card()
    ticket = a.state.ticket
    a.steer(time.monotonic(), words)
    assert a.state.phase is Phase.LISTENING and a.state.ticket is None
    assert a.post(Yes(ticket.id)).lease is None


def test_a_yes_said_before_the_card_came_up_or_to_a_test_mode_card_is_not_its_answer():
    said = time.monotonic()
    a = held_card()
    a.steer(said, "Yes.")
    assert a.state.phase is Phase.LISTENING
    a = held_card(accept=False)
    a.steer(time.monotonic(), "Yes.")
    assert a.state.phase is Phase.LISTENING
