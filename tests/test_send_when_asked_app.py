""""Do it when I ask" against the whole app path: a fake claude and mic, the real Host, Session, ClaudeRunner and Hearing.
A request typed and the same words spoken both reach the safeguard as the user's own words; a steer does too."""
from __future__ import annotations

import time

import pytest
from test_app_brains import claude, desktop, wait_for  # noqa: F401
from test_confirm_voice import SEND, clicks, overlay, same_frame  # noqa: F401
from test_server import linux_only
from test_stop_timelines import LONG_TASK, begin_task, rig_for  # noqa: F401

from do_it.config import Config

pytestmark = linux_only


def said_mode(monkeypatch):
    monkeypatch.setattr("test_stop_timelines.Config", lambda **kw: Config(**kw, consequences="said", confirm_timeout_s=30.0))


def act_and_see_the_card(r, overlay):
    """The act the model would make; True when a question came up (and is answered no)."""
    work = r.host.post("act", lines=[SEND])
    asked = False
    end = time.monotonic() + 8
    while not work.done() and time.monotonic() < end:
        if overlay.bubble is not None and overlay.bubble.answerable:
            asked = True
            r.backends.answer(False, overlay.bubble.ticket)
        same_frame(r.host)  # the screen keeps being captured: the look after the review needs a new frame
        time.sleep(0.03)
    return work.result(1), asked


def test_a_request_typed_with_send_in_it_sends_with_no_card(rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    said_mode(monkeypatch)
    r = rig_for([])
    r.runner.start("Reply to Priya and send the message")
    wait_for(lambda: r.reqs(), "claude never got the request")
    r.host.call("observe")
    out, asked = act_and_see_the_card(r, overlay)
    assert out == [f"{SEND} (ok)"] and not asked and len(clicks(desktop)) == 1, out


def test_the_same_words_spoken_send_the_same_way(rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    said_mode(monkeypatch)
    r = rig_for(["Reply to Priya and send the message"])
    r.utter()
    wait_for(lambda: r.reqs(), "claude never heard the request")
    r.host.call("observe")
    out, asked = act_and_see_the_card(r, overlay)
    assert out == [f"{SEND} (ok)"] and not asked and len(clicks(desktop)) == 1, out


def test_a_spoken_request_with_no_send_in_it_asks(rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    said_mode(monkeypatch)
    r = rig_for(["Reply to Priya about lunch"])
    r.utter()
    wait_for(lambda: r.reqs(), "claude never heard the request")
    r.host.call("observe")
    out, asked = act_and_see_the_card(r, overlay)
    assert asked and "denied" in out[0] and not clicks(desktop), out


def test_a_steer_that_says_send_it_sends_and_one_that_says_dont_does_not(rig_for, claude, desktop, overlay, monkeypatch):
    claude.say(LONG_TASK)
    said_mode(monkeypatch)
    r = rig_for(["Yes, send it."])
    begin_task(r, "Reply to Priya about lunch")
    r.utter()
    wait_for(lambda: any("send it" in q for q in r.reqs()), "the steer never reached claude")
    out, asked = act_and_see_the_card(r, overlay)
    assert out == [f"{SEND} (ok)"] and not asked, out
    r.runner.start("No wait, don't send it.")
    wait_for(lambda: any("don't send" in q for q in r.reqs()), "the second steer never reached claude")
    out, asked = act_and_see_the_card(r, overlay)
    assert asked and "denied" in out[0] and len(clicks(desktop)) == 1, out
