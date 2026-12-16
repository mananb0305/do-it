"""A stop against the whole hands-free path: a fake mic and speech engine and a fake claude, with the real
Host, Session, ClaudeRunner and Hearing. The app's own submit/_heard/halt run on a stub with no window.
Speech that began before a stop is dropped, for Esc twice, the Stop button and the talk key alike. Speech
that begins after it is a normal request, even while the stop settles."""
from __future__ import annotations

import threading
import time
import types

import pytest

from do_it.config import Config
from do_it.control import Cause, Interrupt, Phase, Source
from do_it.linux.app import ui
from do_it.linux.app.voice import Hearing
from test_app_brains import (Events, claude, desktop, escape_twice, linux_only, message, new_frame, result, tool,  # noqa: F401
                             wait_for)
from test_app_hearing import Script
from test_app_voice import StreamMic, silence, tone

SHORT, LONG = 100, 400
LONG_TASK = [message(tool("observe")), {"pause": 30}, result()]
KINDS = ["button", "esc", "talk"]


class App:
    """The bits of DoItApp the voice path uses, real code borrowed."""

    submit = ui.DoItApp.submit
    _heard = ui.DoItApp._heard
    halt = ui.DoItApp.halt
    latch = ui.DoItApp.latch
    hands_free = ui.DoItApp.hands_free
    always_listening = ui.DoItApp.always_listening
    listening = ui.DoItApp.listening
    mic_off = ui.DoItApp.mic_off

    def __init__(self, backends):
        self.settings, self._backends = backends.settings, backends
        self.press = self.ink = self.hypr = self.tag = None
        self.question = ""
        self.panel = types.SimpleNamespace(get_visible=lambda: False)

    def runner(self):
        return self._backends.runner(self.settings.mode)

    def voice(self):
        return self._backends.voice(self.settings.mode)

    def record(self, *a):
        pass

    emit = tell = _voice_changed = step_aside = record

    def listen(self, latched=False):
        voice = self.voice()
        press = self.press = ui.Press(latched=latched, continuous=voice.continuous)
        voice.start(lambda heard: self._heard(press, heard))

    def on_stop(self):
        self.halt(Cause(Interrupt.STOP, Source.STOP_BUTTON), keep_mic=self.hands_free)


class Rig:
    def __init__(self, claude, monkeypatch, answers=(), gate=None):
        monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
        self.claude, self.events, self.mic = claude, Events(), StreamMic()
        self.settings = ui.Settings(mode="claude", live_listen=True)
        self.backends = ui.RealBackends(self.settings, self.events, lambda pcm: None, None, mic_factory=self.mic)
        stt = Script(*answers)
        self.hearing = Hearing((lambda pcm: gate.wait(5) and stt(pcm)) if gate else stt, mic_factory=self.mic,
                               short_ms=SHORT, long_ms=LONG)
        self.backends.voices["claude"] = self.hearing
        self.app = App(self.backends)
        self.runner = self.backends.runner("claude")
        self.host = self.backends.host
        self.app.listen(latched=True)

    @property
    def phase(self):
        return self.host.session.authority.state.phase

    def reqs(self):
        return self.claude.requests()

    def say(self, seconds=0.5):
        self.mic.feed(tone(seconds))

    def quiet(self, seconds=0.3):
        self.mic.feed(silence(seconds))

    def utter(self, seconds=0.5):
        self.mic.feed(tone(seconds) + silence(0.3))

    def stop(self, kind):
        if kind == "esc":
            escape_twice(self.host)
            wait_for(lambda: self.phase is Phase.STOPPED, "the stop never took")
        elif kind == "button":
            self.app.on_stop()
        else:
            self.app.halt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD), keep_mic=True)
        # The mic is fed faster than real time, which dates speech by when it is processed. Real speech
        # that begins after a stop ends after it by at least the time it takes to say it.
        time.sleep(0.15)

    def settle(self, seconds=0.5):
        time.sleep(seconds)  # for what must not happen: nothing to wait on


@pytest.fixture
def rig_for(claude, desktop, monkeypatch):  # noqa: F811
    made = []

    def make(*a, **kw):
        made.append(Rig(claude, monkeypatch, *a, **kw))
        return made[-1]

    yield make
    for r in made:
        r.backends.close()


def begin_task(r, text="first task"):
    r.runner.start(text)
    wait_for(lambda: r.reqs(), "claude never got the request")
    r.host.call("observe")


@linux_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_stop_in_the_middle_of_a_sentence_drops_all_of_it_the_words_after_the_stop_too(kind, rig_for, claude):
    claude.say(LONG_TASK)
    r = rig_for(["Delete the file."])
    begin_task(r)
    r.say(0.5)
    r.stop(kind)
    r.settle()
    new_frame(r.host)
    claude.say([result("ok")])
    r.say(0.2)
    r.quiet(0.5)
    r.settle()
    assert r.reqs() == ["first task"]


@linux_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_stop_while_the_words_are_being_transcribed_drops_them(kind, rig_for, claude):
    claude.say(LONG_TASK)
    gate = threading.Event()
    r = rig_for(["Delete the file."], gate=gate)
    begin_task(r)
    r.utter()
    r.settle(0.1)
    r.stop(kind)
    r.settle(0.3)
    gate.set()
    r.settle()
    assert r.reqs() == ["first task"]


@linux_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_stop_while_half_a_sentence_is_held_drops_it_and_the_next_words_do_not_join_it(kind, rig_for, claude):
    claude.say(LONG_TASK)
    r = rig_for(["Delete the", "mail."])
    begin_task(r)
    r.utter()
    r.settle(0.1)
    r.stop(kind)
    r.settle(LONG / 1000 + 0.3)
    assert r.reqs() == ["first task"]
    new_frame(r.host)
    claude.say([result("ok")])
    r.utter()
    wait_for(lambda: "mail." in r.reqs(), f"the words after the stop never counted: {r.reqs()}")
    assert not any("Delete" in q for q in r.reqs())


@linux_only
@pytest.mark.parametrize("kind", KINDS)
def test_words_said_after_a_stop_that_is_still_settling_run_once_it_has(kind, rig_for, claude, monkeypatch):
    claude.say(LONG_TASK)
    monkeypatch.setenv("FAKE_CLAUDE_IGNORE_INTERRUPT", "1")
    r = rig_for(["Open mail."])
    begin_task(r)
    r.stop(kind)
    wait_for(lambda: r.runner.interrupting or not r.runner.busy, "the stop never began")
    r.utter()
    claude.say([result("ok")])
    wait_for(lambda: "Open mail." in r.reqs(), f"the request after the stop was lost: {r.reqs()}", timeout=8)
    assert r.reqs().count("Open mail.") == 1 and "Delete" not in " ".join(r.reqs())


@linux_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_stop_before_any_task_leaves_the_next_words_a_normal_request(kind, rig_for, claude):
    claude.say([result("Hello.")])
    r = rig_for(["Open mail."])
    r.runner.warm()
    r.stop(kind)
    r.utter()
    wait_for(lambda: r.reqs() == ["Open mail."], f"{r.reqs()}")


@linux_only
def test_speech_that_ended_before_the_mouse_was_taken_does_not_lift_the_pause(rig_for, claude):
    claude.say(LONG_TASK)
    gate = threading.Event()
    r = rig_for(["What time is it."], gate=gate)
    begin_task(r)
    r.utter()
    r.settle(0.1)
    r.host.session.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
    assert r.phase is Phase.PAUSED
    gate.set()
    wait_for(lambda: "What time is it." in " ".join(r.reqs()), "the words never reached claude")
    assert r.phase is Phase.PAUSED


@linux_only
def test_speech_after_the_mouse_was_taken_lifts_the_pause(rig_for, claude):
    claude.say(LONG_TASK)
    r = rig_for(["Go on."])
    begin_task(r)
    r.host.session.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
    r.settle(0.15)  # speech is dated by when the fast-fed mic processed it: it begins after the takeover
    r.utter()
    wait_for(lambda: r.phase in (Phase.LISTENING, Phase.ACTING), f"still {r.phase}")


@linux_only
def test_words_said_after_claude_stopped_itself_lift_the_stop(rig_for, claude):
    claude.say([message(tool("observe")), {"pause": 6}, message({"type": "text", "text": "stopped: password asked"}),
                result("stopped: password asked")])
    r = rig_for(["Ok, carry on."])
    begin_task(r)
    assert r.host.call("stop") == {"stopped": True}
    r.settle(0.15)
    r.utter()
    wait_for(lambda: r.phase is Phase.LISTENING, f"still {r.phase}")


@linux_only
def test_a_request_dropped_by_a_stop_is_not_context_for_the_next_one(rig_for, claude):
    claude.say(LONG_TASK)
    gate = threading.Event()
    r = rig_for(["Delete the file.", "Never mind, open mail."], gate=gate)
    begin_task(r)
    r.utter()
    r.settle(0.1)
    r.stop("esc")
    claude.say([message(tool("observe")), {"pause": 6}, result()])
    gate.set()
    r.settle()
    r.utter()
    wait_for(lambda: "Never mind, open mail." in r.reqs(), f"{r.reqs()}")
    assert not any("Delete the file" in q for q in r.reqs())


@linux_only
@pytest.mark.parametrize("source", [s for s in Source if s is not Source.STOP_CALL])
def test_any_stop_but_claudes_own_drops_what_was_being_said(source, claude, desktop, monkeypatch):
    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    backends = ui.RealBackends(ui.Settings(mode="claude", live_listen=True), Events(), lambda pcm: None, None)
    backends.voices["claude"] = hearing = Hearing(lambda pcm: "", mic_factory=StreamMic())
    try:
        backends.escaped(Cause(Interrupt.STOP, source))
        assert hearing.epoch == 1
        backends.escaped(Cause(Interrupt.STOP, Source.STOP_CALL))
        assert hearing.epoch == 1  # Claude stopping itself is not the user stopping
    finally:
        backends.close()
