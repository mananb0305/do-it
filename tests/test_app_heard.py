"""Hands-free listening with a running `when heard` order: the words go to it one finished piece at a time, and
what it takes never reaches the model. Fakes only: no microphone, no speech service."""
from __future__ import annotations

import queue
import threading
import time

import pytest
from test_app_hearing import FakeDeepgram, FakeStream, Script, deepgram, live, nothing_more  # noqa: F401
from test_app_voice import StreamMic, silence, tone, wait_for

from do_it.linux.app import Failed
from do_it.linux.app.voice import Hearing

SHORT, LONG = 400, 900  # the app's own: a lone word with no full stop waits LONG for company when nobody takes it


class Ear:
    """The order: takes every piece for which `takes(text)` says so, and notes it."""

    def __init__(self, takes=lambda text: True, listening=True):
        self.takes, self.listening, self.heard, self.mics = takes, listening, [], []

    def mic(self, open):
        self.mics.append(open)

    def hear(self, text, began):
        self.heard.append((text, began, time.monotonic()))
        return self.takes(text)

    @property
    def texts(self):
        return [t for t, _, _ in self.heard]


def hearing_with(ear, server=None, stream=None, stt=None, **kw):
    mic = StreamMic()
    stream = stream or (live(server) if server else None)
    hearing = Hearing(stt or (lambda pcm: pytest.fail("a clip was posted")), mic_factory=mic, stream=stream,
                      short_ms=kw.pop("short_ms", SHORT), long_ms=kw.pop("long_ms", LONG), ear=ear, **kw)
    heard = queue.Queue()
    hearing.start(heard.put)
    return hearing, mic, heard


def test_each_word_reaches_the_order_as_it_is_finalized_and_none_of_it_goes_on_to_the_model(deepgram):
    server, ear = deepgram("Up", "Left, left.", "Down"), Ear()
    hearing, mic, heard = hearing_with(ear, server)
    mic.feed(silence(0.2) + tone(0.3) + silence(0.2) + tone(0.4) + silence(0.2) + tone(0.3) + silence(0.5))
    assert wait_for(lambda: len(ear.heard) == 3), ear.texts
    assert ear.texts == ["Up", "Left, left.", "Down"]
    nothing_more(heard, LONG / 1000 + 0.2)  # not at the close of the utterance, and not after the held-clause wait
    hearing.close()


def test_a_lone_word_with_no_full_stop_is_there_without_the_wait_to_be_joined_by_the_next(deepgram):
    server, ear = deepgram("Up", delay=0.05), Ear()
    hearing, mic, heard = hearing_with(ear, server, long_ms=6000)  # a held clause would wait this long
    mic.feed(tone(0.3) + silence(0.2))
    assert wait_for(lambda: ear.heard, timeout=3), "the word waited to be joined"
    hearing.close()


def test_what_the_order_does_not_take_reaches_the_model_without_what_it_took(deepgram):
    server, ear = deepgram("Up", "Stop.", "Left"), Ear(takes=lambda text: "stop" not in text.lower())
    hearing, mic, heard = hearing_with(ear, server)
    mic.feed(tone(0.3) + silence(0.2) + tone(0.3) + silence(0.2) + tone(0.3) + silence(0.6))
    said = heard.get(timeout=3)
    assert said.text == "Stop." and ear.texts == ["Up", "Stop.", "Left"]
    nothing_more(heard, LONG / 1000 + 0.2)
    hearing.close()


def test_a_final_that_deepgram_sends_by_itself_is_taken_too_so_it_is_not_pressed_by_the_model_later(deepgram):
    server, ear = deepgram("", early=[FakeDeepgram.results("Up", finalized=False)]), Ear()
    hearing, mic, heard = hearing_with(ear, server)
    mic.feed(tone(0.3) + silence(0.6))
    assert wait_for(lambda: ear.heard) and ear.texts == ["Up"]
    nothing_more(heard, LONG / 1000 + 0.2)
    hearing.close()


def test_words_begun_before_a_stop_that_the_order_does_not_take_never_reach_the_model(deepgram):
    server, ear = deepgram("Up", delay=0.3), Ear(takes=lambda text: False)
    hearing, mic, heard = hearing_with(ear, server)
    mic.feed(tone(0.3) + silence(0.2))
    assert wait_for(lambda: server.controls == ["Finalize"])
    hearing.discard()
    time.sleep(0.5)
    nothing_more(heard, 0.2)
    hearing.close()


def test_the_order_is_told_when_the_words_began_so_it_can_leave_older_ones_alone(deepgram):
    server, ear = deepgram("Up"), Ear()
    hearing, mic, heard = hearing_with(ear, server)
    before = time.monotonic()
    mic.feed(tone(0.3) + silence(0.3))
    after = time.monotonic()
    assert wait_for(lambda: ear.heard)
    assert before <= ear.heard[0][1] <= after
    hearing.close()


def test_the_words_are_finalized_sooner_only_while_an_order_is_listening():
    for listening, finalized in ((False, 0), (True, 1)):
        stream = FakeStream("Up.")
        hearing, mic, heard = hearing_with(Ear(listening=listening), stream=stream)
        mic.feed(tone(0.3) + silence(0.1))
        assert (stream.finalized >= 1) == bool(finalized), listening
        hearing.close()


class Dying:
    """A stream that finalizes a word, lets the order take it, and then loses the connection. `finals` are what
    had come in and was not taken; `lost` is audio sent and not yet finalized."""

    def __init__(self, finals=(), lost=False):
        self.finals, self.lost, self.closed = list(finals), lost, 0

    def begin(self):
        outer = self

        class Utterance:
            asked = False
            pending = 0

            def __init__(self):
                self.finals, self.unfinalized = list(outer.finals), outer.lost

            def send(self, pcm):
                pass

            def finalize(self):
                if not self.asked:
                    self.asked = True
                    self.ear("Up")

            def finish(self):
                raise ConnectionError("Deepgram connection failed")

        return Utterance()

    def close(self):
        self.closed += 1


def test_a_stream_that_fails_after_the_order_took_a_word_does_not_hand_the_model_that_word_again():
    stt, ear = Script("Up."), Ear()
    hearing, mic, heard = hearing_with(ear, stream=Dying(), stt=stt)
    mic.feed(tone(0.3) + silence(0.5))
    assert wait_for(lambda: ear.heard)
    nothing_more(heard, LONG / 1000 + 0.2)
    assert stt.clips == [] and ear.texts == ["Up"]
    hearing.close()


def test_what_had_come_in_and_was_not_taken_still_reaches_the_model_and_lost_audio_is_said():
    stt, ear = Script("Up. Stop."), Ear()
    hearing, mic, heard = hearing_with(ear, stream=Dying(finals=["Stop."], lost=True), stt=stt)
    mic.feed(tone(0.3) + silence(0.5))
    got = [heard.get(timeout=3), heard.get(timeout=3)]
    assert sorted(type(g).__name__ for g in got) == ["Failed", "Said"]
    said, failed = sorted(got, key=lambda g: isinstance(g, Failed))
    assert said.text == "Stop." and failed.fatal is False and "last words" in failed.reason
    nothing_more(heard, LONG / 1000 + 0.2)
    assert stt.clips == []
    hearing.close()


def test_a_failed_stream_with_no_audio_lost_says_nothing_of_it():
    hearing, mic, heard = hearing_with(Ear(), stream=Dying(finals=["Stop."]), stt=Script("Up."))
    mic.feed(tone(0.3) + silence(0.5))
    assert heard.get(timeout=3).text == "Stop."
    nothing_more(heard, LONG / 1000 + 0.2)
    hearing.close()


def test_a_stream_that_closes_while_the_order_is_still_busy_with_a_word_cannot_get_it_pressed_by_the_clip():
    entered, release, stt = threading.Event(), threading.Event(), Script("Up.")

    class Slow(Ear):
        def hear(self, text, began):
            entered.set()
            release.wait(3)
            return super().hear(text, began)

    class Stream:
        def begin(self):
            class Utterance:
                def send(self, pcm):
                    pass

                asked = False

                def finalize(self):
                    if not self.asked:
                        self.asked = True
                        threading.Thread(target=self.ear, args=("Up",), daemon=True).start()

                def finish(self):
                    entered.wait(3)
                    raise ConnectionError("closed")

            return Utterance()

        def close(self):
            pass

    ear = Slow()
    hearing, mic, heard = hearing_with(ear, stream=Stream(), stt=stt)
    mic.feed(tone(0.3) + silence(0.5))
    assert entered.wait(3)
    time.sleep(0.3)
    release.set()
    time.sleep(0.3)
    assert stt.clips == [] and ear.texts == ["Up"], "the clip was transcribed and its words offered again"
    hearing.close()


def test_a_final_that_arrives_while_the_order_is_busy_is_in_the_text_when_the_utterance_finishes(deepgram):
    entered, release = threading.Event(), threading.Event()
    server = deepgram("", early=[FakeDeepgram.results("Stop.", finalized=False)])
    engine = live(server)
    utterance = engine.begin()

    def busy(text):
        entered.set()
        release.wait(3)
        return False

    utterance.ear, utterance.unfinalized = busy, False  # nothing left to finalize: only the endpoint final is on its way
    utterance.send(silence(0.1))
    assert entered.wait(3)
    done = []
    threading.Thread(target=lambda: done.append(utterance.finish()), daemon=True).start()
    time.sleep(0.2)
    release.set()
    assert wait_for(lambda: done) and done == ["Stop."]
    engine.close()


def test_the_hands_free_mic_tells_the_ear_when_it_opens_and_when_it_closes():
    ear = Ear()
    hearing, mic, heard = hearing_with(ear)
    assert ear.mics == [True]
    hearing.stop()
    assert heard.get(timeout=3)
    assert wait_for(lambda: ear.mics == [True, False])
    hearing.close()
    ear = Ear()
    hearing, mic, heard = hearing_with(ear)
    mic.die()
    assert heard.get(timeout=3) and wait_for(lambda: ear.mics == [True, False])


def test_a_stream_that_fails_before_the_order_took_anything_falls_back_to_the_clip_and_the_order_hears_that():
    stt, ear = Script("Up."), Ear()
    hearing, mic, heard = hearing_with(ear, stream=FakeStream(fail=True), stt=stt)
    mic.feed(tone(0.3) + silence(0.5))
    assert wait_for(lambda: ear.heard) and ear.texts == ["Up."]
    nothing_more(heard, LONG / 1000 + 0.2)
    hearing.close()


def test_without_a_stream_the_order_hears_each_finished_clip():
    stt, ear = Script("Left, left, down.", "Stop."), Ear(takes=lambda text: "stop" not in text.lower())
    hearing, mic, heard = hearing_with(ear, stt=stt)
    mic.feed(tone(0.4) + silence(0.5) + tone(0.4) + silence(0.5))
    assert heard.get(timeout=3).text == "Stop."
    assert ear.texts == ["Left, left, down.", "Stop."]
    nothing_more(heard, 0.2)
    hearing.close()


def test_with_no_order_listening_everything_goes_to_the_model_as_before():
    hearing, mic, heard = hearing_with(Ear(takes=lambda text: False, listening=False), stt=Script("Open it."))
    mic.feed(tone(0.4) + silence(0.5))
    assert heard.get(timeout=3).text == "Open it."
    hearing.close()


def test_an_order_that_breaks_does_not_take_the_connection_down_and_the_words_go_to_the_model(deepgram):
    class Broken(Ear):
        def hear(self, text, began):
            raise RuntimeError("no")

    server = deepgram("Open it.", "Again.")
    hearing, mic, heard = hearing_with(Broken(), server)
    mic.feed(tone(0.3) + silence(0.6))
    assert heard.get(timeout=3).text == "Open it."
    mic.feed(tone(0.3) + silence(0.6))
    assert heard.get(timeout=3).text == "Again." and server.connections == 1
    hearing.close()


class SessionEar:
    """What RealBackends is to the Hearing: the running session's order, told how its words are for."""

    def __init__(self, session):
        self.session = session

    @property
    def listening(self):
        return self.session.taking_words

    def hear(self, text, began):
        return self.session.hear(text, began, "en")

    def mic(self, open):
        self.session.hands_free = open


def test_spoken_words_press_their_keys_once_each_in_order_and_a_stop_reaches_the_model(deepgram):
    import asyncio

    from test_reflex_session import keys, rig, run, until

    async def go():
        async with rig() as (r, s):
            s.hands_free = True
            await s.call("observe")
            await s.call("act", lines=["reflex press up,down,left,right when heard at 70 70 for 30s"])
            server = deepgram("Up", "Left, write.", "Dawn", "Stop.", "Left")
            hearing, mic, heard = hearing_with(SessionEar(s), server)
            mic.feed(tone(0.3) + silence(0.2) + tone(0.5) + silence(0.2) + tone(0.3) + silence(0.6))
            await until(lambda: keys(r) == ["up", "left", "right", "down"], f"keys {keys(r)}")
            assert s.taking_words and heard.empty()
            mic.feed(tone(0.3) + silence(0.6))
            said = await asyncio.to_thread(heard.get, True, 3)
            assert said.text == "Stop." and not s.taking_words
            mic.feed(tone(0.3) + silence(0.6))  # after the stop the order is over: words are the model's again
            assert (await asyncio.to_thread(heard.get, True, 3)).text == "Left"
            assert keys(r) == ["up", "left", "right", "down"]
            hearing.close()
    run(go)


def backends(monkeypatch, **settings):
    from do_it.linux.app.ui import RealBackends, Settings

    monkeypatch.setattr("do_it.linux.app.voice.make_transcriber", lambda *a, **k: lambda pcm: "")
    events = []
    return RealBackends(Settings(**settings), lambda kind, text: events.append((kind, text)), lambda pcm: None, None), events


def test_the_pill_is_told_what_the_order_says_and_the_hands_free_mic_hears_through_the_app(monkeypatch):
    import types

    b, events = backends(monkeypatch, live_listen=True, speech_language="hi-IN")
    assert not b.listening and not b.hear("up", time.monotonic())
    seen = []

    class Session:
        taking_words = True
        hands_free = False

        def hear(self, text, began, language, tell):
            seen.append(language)
            tell("Heard right")
            return True

    session = Session()
    b.host = types.SimpleNamespace(session=session)
    assert b.listening and b.hear("write", time.monotonic()) and events == [("heard", "Heard right")]
    assert seen == ["hi-IN"]
    voice = b.voice("claude")
    assert voice.ear is b
    b.mic(True)
    assert session.hands_free is True
    b.mic(False)
    assert session.hands_free is False


def test_what_an_order_says_goes_to_the_island_and_never_fills_the_conversation():
    from do_it import news
    from do_it.linux.app.conversation import Conversation

    assert news.from_runner("heard", "Didn't catch 'lep'") == news.Said("Didn't catch 'lep'")
    chat = Conversation()
    chat.record("you", "play with the arrow keys")
    for text in ["Heard up", "Heard left", "Didn't catch 'lep'"] * 50:
        assert chat.record("heard", text) is None
    assert [type(b).__name__ for b in chat.turns[0].blocks] == ["You"]


def test_only_the_hands_free_voice_has_an_ear(monkeypatch):
    from do_it.linux.app.voice import Hearing

    b, _ = backends(monkeypatch, live_listen=True)
    assert isinstance(b.voice("claude"), Hearing)
    for settings, mode in (({"live_listen": False}, "claude"), ({"mode": "live", "live_listen": True}, "live")):
        b, _ = backends(monkeypatch, **settings)
        assert not isinstance(b.voice(mode), Hearing)
