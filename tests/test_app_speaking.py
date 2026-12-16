"""Spoken answers in the app: when Do It speaks, what ends the speech, and the setting that turns it on."""
from __future__ import annotations

import time
from types import SimpleNamespace

from do_it.linux.app import speech
from do_it.control import Cause, Interrupt, Source
from do_it.island import Button, Face
from test_app_ui import Clock, ClaudeLike, Island, Panel, card, event, needs_gtk, pump, press, ui, wait_for


SECOND = b"ab" * 24000  # a second of audio



def voice_of(stream):
    return SimpleNamespace(stream=stream, close=lambda: None)


class Backends:
    """The brains and the voice, quiet. It records what is told to speak and every time speech is cut off."""

    def __init__(self, runner, voice, speaking=False):
        self.said, self.cut, self.interrupts, self.talking = [], [], [], speaking
        self.runner_, self.voice_ = runner, voice
        self.speaker = SimpleNamespace(stop=self.stop, close=lambda: None, stops=0)

    def stop(self):
        self.cut.append(1)
        self.speaker.stops += 1

    def runner(self, mode):
        return self.runner_

    def voice(self, mode):
        return self.voice_

    def say(self, text, since=None):
        if since is None or since == self.speaker.stops:  # as Speaker.begin decides
            self.said.append(text)

    def speaking(self):
        return self.talking

    def interrupt(self, cause):
        self.interrupts.append(cause)

    def close(self):
        pass


class Mute:
    continuous = False

    def __init__(self):
        self.started = 0

    def start(self, on_heard):
        self.started += 1

    def stop(self):
        pass

    def discard(self):
        pass

    def close(self):
        pass


def app_with(tmp_path, speak=True, mode="claude", always=False):
    runner, built = ClaudeLike(), []

    def backends(settings, on_event, on_audio, ink):
        built.append(Backends(runner, Mute()))
        return built[-1]

    app = ui.DoItApp(backends=backends, make_tray=None, path=tmp_path / "app.json", clock=Clock())
    app.island, app.panel = Island(), Panel()
    app.settings.mode, app.settings.speak_answers, app.settings.live_listen = mode, speak, always
    app.backends()
    return app, built[0], runner


# ------------------------------------------------------------- what the island says
@needs_gtk
def test_while_the_voice_reads_the_answer_the_island_keeps_it_with_a_stop_and_goes_back_by_itself(tmp_path):
    app, backends, _ = app_with(tmp_path, always=True)
    backends.talking = True
    event(app, "done", "Opened Downloads.")
    event(app, "speaking")  # the speaker began
    shown = app.island.look
    assert (shown.face, shown.detail, Button.STOP in shown.buttons) == (Face.DONE, "Opened Downloads.", True)
    backends.talking = False
    assert pump(lambda: not app.island.look.speaking, 2)
    assert app.island.look.face is Face.DONE and Button.STOP not in app.island.look.buttons
    n = len(app.island.shown)
    pump(timeout=0.4)
    assert len(app.island.shown) == n, "nothing keeps looking once the voice is over"


@needs_gtk
def test_the_voice_of_live_mode_begins_and_the_island_says_so(tmp_path):
    app, backends, _ = app_with(tmp_path, mode="live")
    backends.talking = True
    event(app, "speaking")
    assert app.island.look.speaking and app.island.look.face is Face.SPEAKING
    app._backends.talking = False
    assert pump(lambda: not app.island.look.speaking, 2)


# ------------------------------------------------------------------- the setting
@needs_gtk
def test_speaking_is_off_unless_saved_on(tmp_path):
    path = tmp_path / "app.json"
    assert ui.Settings.load(path).speak_answers is False
    ui.Settings(speak_answers=True).save(path)
    assert ui.Settings.load(path).speak_answers is True
    path.write_text('{"speak_answers": "yes"}')
    assert ui.Settings.load(path).speak_answers is False


@needs_gtk
def test_the_switch_applies_at_once_without_touching_the_task_or_the_brains(tmp_path):
    app, backends, runner = app_with(tmp_path, speak=False)
    runner.busy = True
    app.set_speak(True)
    event(app, "done", "Opened Downloads.")
    assert backends.said == ["Opened Downloads."]
    assert app.backends() is backends and runner.busy and runner.stopped == 0
    assert ui.Settings.load(app.path).speak_answers is True
    app.set_speak(False)
    assert backends.cut == [1], "turning it off cuts off what is being said"
    event(app, "done", "Again.")
    assert backends.said == ["Opened Downloads."]
    assert ui.Settings.load(app.path).speak_answers is False


# ----------------------------------------------------------------- what is said
@needs_gtk
def test_only_the_final_answer_an_error_and_a_waiting_question_are_said(tmp_path):
    app, backends, _ = app_with(tmp_path)
    for kind, text in (("status", "Thinking"), ("say", "I will start in Downloads."), ("step", "Opened Files"),
                       ("status", "Acting"), ("turn_end", ""), ("note", "Could not read this answer aloud: x")):
        event(app, kind, text)
    assert backends.said == []
    event(app, "done", "The biggest is trip.mkv. It is in Videos. More text.")
    event(app, "error", "Claude Code is not installed. Install it and log in, then try again.")
    app.questioned(card())
    app.questioned(card())
    app.questioned(None)
    assert backends.said == ["The biggest is trip.mkv. It is in Videos. More text.",
                             "Claude Code is not installed. Install it and log in, then try again.", "Send this?"]


@needs_gtk
def test_the_question_stops_being_read_when_the_card_closes_but_nothing_else_is_cut(tmp_path):
    app, backends, _ = app_with(tmp_path)
    question = card()
    app.questioned(question)
    assert backends.said == ["Send this?"] and backends.cut == []
    app.questioned(None)
    assert backends.cut == [1], "answered or closed: the question is not read on"
    app.questioned(None)
    assert backends.cut == [1]
    event(app, "done", "Sent.")
    assert backends.cut == [1] and backends.said[-1] == "Sent."
    off, backends, _ = app_with(tmp_path, speak=False)
    off.questioned(question)
    off.questioned(None)
    assert backends.cut == [], "with speech off there is nothing of ours to cut"


@needs_gtk
def test_nothing_is_said_when_off_in_live_mode_or_when_a_question_cannot_be_answered(tmp_path):
    app, backends, _ = app_with(tmp_path, speak=False)
    event(app, "done", "Opened.")
    app.questioned(card("Send this?"))
    assert backends.said == []
    live, backends, _ = app_with(tmp_path, mode="live")
    event(live, "done", "Opened.")
    assert backends.said == []
    app, backends, _ = app_with(tmp_path)
    app.questioned(card("Send this?", answerable=False))
    assert backends.said == []


@needs_gtk
def test_a_notice_about_speech_reaches_the_panel_and_leaves_the_island_alone(tmp_path):
    app, _, _ = app_with(tmp_path)
    event(app, "done", "Opened.")
    before = app.island.look
    event(app, "note", "Could not read this answer aloud: Deepgram did not answer within 10 s")
    assert app.island.look == before
    assert app.panel.events[-1] == ("note", "Could not read this answer aloud: Deepgram did not answer within 10 s")


# ----------------------------------------------------- nothing is said after a stop
@needs_gtk
def test_an_answer_emitted_before_a_stop_is_not_said_when_the_loop_delivers_it_after(tmp_path):
    for stop in (lambda app: press(app, "stop"), lambda app: app.submit("open the downloads folder"),
                 lambda app: press(app, "talk-start")):
        app, backends, runner = app_with(tmp_path)
        app.emit("done", "The file is in Videos. It is big.")
        stop(app)
        pump()
        assert backends.said == []
        app.emit("done", "The file is in Videos.")
        pump()
        assert backends.said == ["The file is in Videos."], "an answer made after the stop is said"


@needs_gtk
def test_an_error_emitted_before_a_stop_is_not_said_either_and_nor_after_esc_twice(tmp_path):
    app, backends, runner = app_with(tmp_path, always=True)
    runner.busy = True
    app.emit("error", "Claude Code is not installed. Install it and log in, then try again.")
    press(app, "talk-start")
    pump()
    assert backends.said == [] and backends.cut == [1]


@needs_gtk
def test_a_question_made_before_a_stop_is_not_said_after_it(tmp_path):
    app, backends, _ = app_with(tmp_path)
    since = app.stops()
    press(app, "stop")
    app.questioned(card("Send this?\nClick Send"), since)
    assert backends.said == []
    app.questioned(None)
    app.questioned(card("Send this?\nClick Send"), app.stops())
    assert backends.said == ["Send this?"]


@needs_gtk
def test_gemini_live_is_not_cut_off_by_typed_text_but_is_by_the_stop_button(tmp_path):
    app, backends, _ = app_with(tmp_path, speak=False, mode="live")
    app.submit("type this to gemini")
    pump()
    assert backends.cut == []
    press(app, "stop")
    assert backends.cut == [1]


# ---------------------------------------------------------- what ends the speech
@needs_gtk
def test_stop_a_new_request_and_the_talk_key_cut_speech_off(tmp_path):
    app, backends, runner = app_with(tmp_path)
    press(app, "stop")
    assert backends.cut == [1]
    app.submit("open the downloads folder")
    assert backends.cut == [1, 1]
    press(app, "talk-start")
    assert len(backends.cut) == 3, "pressing to talk"


@needs_gtk
def test_the_talk_key_with_the_mic_always_open_hushes_speech_and_does_not_mute_the_mic(tmp_path):
    app, backends, runner = app_with(tmp_path, always=True)
    app.listen(latched=True)
    backends.talking = True
    press(app, "talk-start")
    assert backends.cut == [1] and app.listening, "the key stopped the speech and nothing else"
    backends.talking = False
    press(app, "talk-start")
    assert not app.listening, "with nothing said, it mutes as before"


# ---------------------------------------------------------------- the real thing
def real_backends(monkeypatch, speaks=True):
    from test_app_ui import players

    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    for var in ("DEEPGRAM_API_KEY", "SARVAM_API_KEY"):
        monkeypatch.delenv(var, raising=False)  # no real service is ever reached from a test
    made, popen = players()
    calls, notices = [], []

    def make_voice(cfg, language):
        def engine(text):
            calls.append((language, text))
            yield SECOND

        return voice_of(engine) if speaks else None

    monkeypatch.setattr("do_it.linux.app.speech.make_voice", make_voice)
    settings = ui.Settings(mode="claude", speech_language="hi-IN", speak_answers=True)
    backends = ui.RealBackends(settings, lambda *e: notices.append(e), lambda pcm: None, popen=popen)
    return backends, made, calls, notices


@needs_gtk
def test_the_real_backends_speak_through_the_speaker_in_the_apps_language(monkeypatch):
    backends, made, calls, _ = real_backends(monkeypatch)
    try:
        backends.say("Opened. Done. Enough.")
        assert wait_for(lambda: made and made[0].data == SECOND)
        assert calls == [("hi-IN", "Opened. Done. The rest is in the window.")]
        assert backends.speaking()
        assert backends.speaker.audible(), "the mic is silenced for it, as for Live mode's voice"
    finally:
        backends.close()


@needs_gtk
def test_without_a_key_nothing_is_said_and_nothing_is_built(monkeypatch):
    backends, made, calls, notices = real_backends(monkeypatch, speaks=False)
    try:
        backends.say("Opened.")
        assert not backends.speaking() and made == [] and calls == [] and notices == []
    finally:
        backends.close()


@needs_gtk
def test_esc_twice_cuts_speech_but_claudes_own_stop_does_not(monkeypatch):
    backends, made, _, _ = real_backends(monkeypatch)
    try:
        backends.say("Opened.")
        assert wait_for(lambda: made and made[0].data)
        backends.escaped(Cause(Interrupt.STOP, Source.STOP_CALL))
        assert not made[0].killed.is_set()
        backends.escaped(Cause(Interrupt.STOP, Source.STOP_BUTTON))
        assert made[0].killed.is_set() and not backends.speaking()
    finally:
        backends.close()


@needs_gtk
def test_a_failure_to_speak_is_one_notice_event(monkeypatch):
    backends, _, _, notices = real_backends(monkeypatch)

    def broken(cfg, language):
        def engine(text):
            raise speech.SpeechError("Deepgram did not answer within 10 s")
            yield

        return voice_of(engine)

    monkeypatch.setattr("do_it.linux.app.speech.make_voice", broken)
    try:
        backends.say("Opened.")
        assert wait_for(lambda: notices)
        assert notices == [("note", "Could not read this answer aloud: Deepgram did not answer within 10 s")]
    finally:
        backends.close()


@needs_gtk
def test_the_user_starting_to_speak_in_a_gap_in_the_speech_cuts_it_but_never_while_it_is_audible(monkeypatch):
    import threading

    from test_app_voice import StreamMic, tone

    backends, made, _, _ = real_backends(monkeypatch)
    gap = threading.Event()

    def stalls(cfg, language):
        def engine(text):
            yield SECOND
            gap.wait(5)
            yield b"cd" * 100

        return voice_of(engine)

    monkeypatch.setattr("do_it.linux.app.speech.make_voice", stalls)
    backends.settings.live_listen = True
    mic = StreamMic()
    backends.mic_factory = mic
    try:
        backends.voice("claude").start(lambda heard: None)
        backends.say("Opened.")
        assert wait_for(lambda: made and made[0].data)
        mic.feed(tone(0.3))
        assert not made[0].killed.is_set(), "the mic heard silence: it cannot tell the user from Do It's own voice"
        backends.speaker.play_ends_at = float("-inf")  # the chunk has played out, the next has not come
        mic.feed(tone(0.3))
        assert wait_for(lambda: made[0].killed.is_set())
        gap.set()
        assert wait_for(lambda: not backends.talker._turn)
        assert made[0].data == SECOND, "and the rest of the answer was dropped"
    finally:
        gap.set()
        backends.close()


@needs_gtk
def test_an_answer_after_claudes_own_stop_is_still_said_but_one_after_esc_twice_is_not(monkeypatch):
    backends, made, calls, _ = real_backends(monkeypatch)
    try:
        since = backends.speaker.stops
        backends.escaped(Cause(Interrupt.STOP, Source.STOP_CALL))
        backends.say("Stopped, because the page changed. Tell me what to do.", since)
        assert wait_for(lambda: made and made[0].data)
        backends.escaped(Cause(Interrupt.STOP, Source.STOP_BUTTON))
        calls.clear()
        backends.say("Too late.", since)
        time.sleep(0.05)
        assert calls == []
    finally:
        backends.close()


@needs_gtk
def test_the_user_starting_to_speak_while_nothing_is_said_does_nothing(monkeypatch):
    backends, made, _, _ = real_backends(monkeypatch)
    try:
        backends.hush()
        assert backends.speaker.stops == 0
        backends.say("Opened.")
        assert wait_for(lambda: backends.speaking())
        backends.hush()
        assert backends.speaker.stops == 1
    finally:
        backends.close()


@needs_gtk
def test_an_error_is_read_as_the_panel_says_it_never_as_a_raw_tail(tmp_path):
    app, backends, _ = app_with(tmp_path)
    event(app, "error", "Claude Code stopped unexpectedly (exit 1).")
    event(app, "error", "Traceback (most recent call last): pw-record died")
    assert backends.said == [
        "Claude Code stopped unexpectedly. Try again. If it keeps happening, check that `claude` runs in a terminal.",
        "Something went wrong. Try again."]


@needs_gtk
def test_closing_the_backends_closes_the_voice(monkeypatch):
    backends, made, _, _ = real_backends(monkeypatch)
    closed = []
    monkeypatch.setattr("do_it.linux.app.speech.make_voice",
                        lambda cfg, language: SimpleNamespace(stream=lambda text: iter([]), close=lambda: closed.append(1)))
    backends.say("Opened.")
    backends.close()
    assert closed == [1]


def waiting_for_words(backends, on=True):
    backends.host = SimpleNamespace(session=SimpleNamespace(taking_words=on), close=lambda: None)


@needs_gtk
def test_a_spoken_move_is_not_talked_over_muted_by_or_read_aloud(monkeypatch, tmp_path):
    backends, made, calls, _ = real_backends(monkeypatch)
    try:
        backends.say("Armed. Say left or right.")
        assert wait_for(lambda: backends.speaking() and made and made[0].data)
        assert backends.muted() is True, "ordinarily the mic hears silence while Do It speaks"
        waiting_for_words(backends)
        assert backends.muted() is False and made[0].killed.is_set(), "an order waiting for words cuts the voice"
        calls.clear()
        backends.say("Done.")
        time.sleep(0.05)
        assert calls == [], "and no speech starts while it waits"
        waiting_for_words(backends, on=False)
        backends.say("Done.")
        assert wait_for(lambda: calls)
    finally:
        backends.close()

    app, spoken_to, _ = app_with(tmp_path)
    app.tell(ui.news.Requested("play with the arrow keys"))
    event(app, "heard", "Heard right")
    assert spoken_to.said == [] and app.island.look.detail == "Heard right"
