"""Hands-free listening, with fakes only: no microphone is opened and no speech service is called."""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time

import pytest
from websockets.sync.server import serve

from do_it.linux.app import AUDIO_RATE, Failed, Said
from do_it.audio.vad import rms_dbfs
from do_it.linux.app.voice import (CHUNK_BYTES, PARTIAL_EVERY_S, SENTENCE_END, DeepgramLive, Hearing, LocalSTT,
                                      _Partial, _voiced_s)
from test_app_voice import StreamMic, silence, tone, wait_for
from test_vad_background import fan, hum, mix, say

SHORT, LONG = 100, 400  # ms: small, so the held-clause waits in these tests are short


class Script:
    """A transcriber that answers from a list and remembers the clips it was given."""

    def __init__(self, *answers):
        self.answers, self.clips = list(answers), []

    def __call__(self, pcm):
        self.clips.append(pcm)
        answer = self.answers.pop(0) if self.answers else ""
        if isinstance(answer, Exception):
            raise answer
        return answer


def listen(*answers, mic=None, **kw):
    mic = mic or StreamMic()
    stt = Script(*answers)
    kw.setdefault("short_ms", SHORT)
    kw.setdefault("long_ms", LONG)
    hearing = Hearing(stt, mic_factory=mic, **kw)
    heard = queue.Queue()
    hearing.start(heard.put)
    return hearing, mic, stt, heard


def nothing_more(heard, wait=0.15):
    time.sleep(wait)
    assert heard.empty(), f"unexpected: {heard.get()}"


def test_an_utterance_ends_after_a_short_silence_and_becomes_one_request_with_its_first_words_intact():
    hearing, mic, stt, heard = listen("Open the browser.")
    speech = tone(0.6)
    mic.feed(silence(1.0) + speech + silence(0.3))
    said = heard.get(timeout=3)
    assert said.text == "Open the browser." and isinstance(said.at, float)
    (clip,) = stt.clips
    assert speech in clip  # nothing of the words is cut, the pre-roll keeps the very first of them
    assert len(clip) < len(speech) + len(silence(1.0))  # but the long silence before is not sent
    nothing_more(heard)


def test_each_utterance_is_its_own_request_in_the_order_spoken():
    hearing, mic, stt, heard = listen("Open the browser.", "Search for weather.")
    mic.feed(tone(0.5) + silence(0.3) + tone(0.5) + silence(0.3))
    assert [heard.get(timeout=3).text for _ in range(2)] == ["Open the browser.", "Search for weather."]


def test_silence_and_a_blip_of_noise_are_never_transcribed():
    hearing, mic, stt, heard = listen("Thank you.")
    mic.feed(silence(2.0) + tone(0.1) + silence(1.0))
    nothing_more(heard, 0.3)
    assert stt.clips == []  # a 100 ms click is not speech worth a service call


def test_a_transcript_with_no_words_in_it_is_discarded():
    hearing, mic, stt, heard = listen("", "  ", ".", "Open it.")
    mic.feed((tone(0.5) + silence(0.3)) * 4)
    assert heard.get(timeout=3).text == "Open it."
    nothing_more(heard)


def test_a_clause_that_stops_without_an_ending_waits_for_the_rest_of_the_sentence_and_joins_it():
    """Half a sentence must not start the task on its own: 'delete the file' ... 'no, not that one'."""
    hearing, mic, stt, heard = listen("Write to Jev and", "no, the other Jev.")
    t0 = time.monotonic()
    mic.feed(tone(0.5) + silence(0.3))
    time.sleep(0.15)
    assert heard.empty()  # held, not sent
    mic.feed(tone(0.5) + silence(0.3))
    said = heard.get(timeout=3)
    assert said.text == "Write to Jev and no, the other Jev."
    nothing_more(heard)


def test_a_held_clause_is_sent_alone_once_the_longer_silence_has_passed():
    hearing, mic, stt, heard = listen("Open the browser")
    mic.feed(tone(0.5) + silence(0.3))
    t0 = time.monotonic()
    assert heard.get(timeout=3).text == "Open the browser"
    assert time.monotonic() - t0 >= (LONG - SHORT) / 1000 - 0.05
    nothing_more(heard)


def test_a_finished_sentence_is_sent_at_once_without_the_longer_wait():
    hearing, mic, stt, heard = listen("Open the browser.")
    mic.feed(tone(0.5) + silence(0.3))
    t0 = time.monotonic()
    heard.get(timeout=3)
    assert time.monotonic() - t0 < (LONG - SHORT) / 1000 / 2


def test_sentence_endings_cover_the_scripts_the_speech_engines_punctuate_with():
    assert all(c in SENTENCE_END for c in ".?!।…")


def test_speech_that_resumes_soon_after_an_utterance_is_logged_so_the_silence_can_be_tuned_from_real_use(caplog):
    now = [100.0]
    hearing, mic, stt, heard = listen("One.", "Two.", clock=lambda: now[0])
    with caplog.at_level("INFO", logger="do_it.linux.app.voice"):
        mic.feed(tone(0.5) + silence(0.3))
        now[0] += 0.8
        mic.feed(tone(0.5) + silence(0.3))
        heard.get(timeout=3)
        heard.get(timeout=3)
    assert "speech resumed 800 ms after the last utterance closed" in caplog.text


def test_an_utterance_is_stamped_with_the_last_voiced_audio_not_the_silence_that_closed_it():
    now = [100.0]
    hearing, mic, stt, heard = listen("Open it.", clock=lambda: now[0])
    mic.feed(tone(0.5))
    now[0] = 100.4  # the silence that closes it
    mic.feed(silence(0.3))
    assert heard.get(timeout=3).at == 100.0


def test_the_mic_stays_open_between_utterances_and_stop_ends_it_with_one_empty_outcome():
    hearing, mic, stt, heard = listen("One.", "Two.")
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "One."
    hearing.stop()
    assert heard.get(timeout=3) == Said("")
    assert mic.stopped == 1
    mic.feed(tone(0.5) + silence(0.3))
    nothing_more(heard)


def test_what_was_still_being_worked_out_when_the_user_pressed_stop_is_dropped():
    gate = threading.Event()

    def slow(pcm):
        gate.wait(2)
        return "Delete everything."

    mic = StreamMic()
    hearing = Hearing(slow, mic_factory=mic, short_ms=SHORT, long_ms=LONG)
    heard = queue.Queue()
    hearing.start(heard.put)
    mic.feed(tone(0.5) + silence(0.3))
    time.sleep(0.1)
    hearing.discard()
    gate.set()
    nothing_more(heard, 0.3)
    mic.feed(tone(0.5) + silence(0.3))  # but what is said after it still counts
    assert heard.get(timeout=3).text == "Delete everything."


def test_speech_that_began_before_a_stop_is_dropped_whole_and_what_begins_after_it_counts():
    hearing, mic, stt, heard = listen("Delete everything.", "Open it.")
    mic.feed(tone(0.4))  # mid-sentence
    hearing.discard()
    mic.feed(tone(0.3) + silence(0.3))  # the rest of that sentence ends after the stop
    nothing_more(heard, 0.3)
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "Open it."


@pytest.mark.parametrize("bed", [hum(45, -40), hum(45, -13), fan(45, -30)])
def test_steady_background_is_never_a_chain_of_long_requests(bed):
    hearing, mic, stt, heard = listen(short_ms=400, long_ms=900)
    mic.feed(bed)
    nothing_more(heard, 0.5)
    assert len(stt.clips) <= 1 and all(len(c) / 2 / AUDIO_RATE < 4 for c in stt.clips)


def test_single_words_over_steady_background_are_each_their_own_request():
    words = iter(["Left.", "Up.", "Right.", "Down."])
    loud = lambda pcm: max(rms_dbfs(pcm[i : i + CHUNK_BYTES]) for i in range(0, len(pcm), CHUNK_BYTES)) > -25
    hearing = Hearing(lambda pcm: next(words) if loud(pcm) else "", mic_factory=(mic := StreamMic()), short_ms=400, long_ms=900)
    heard = queue.Queue()
    hearing.start(heard.put)
    mic.feed(hum(4, -40))  # the background is there before the first word
    track, _ = say(5, 0.3, (0.6, 1.0, 0.6, 0.8), -22)
    mic.feed(mix(hum(5, -40), track))
    mic.feed(hum(1, -40))
    assert [heard.get(timeout=3).text for _ in range(4)] == ["Left.", "Up.", "Right.", "Down."]


def test_do_its_own_sound_is_never_heard_as_a_request():
    muted = [True]
    hearing, mic, stt, heard = listen("Hello there.", muted=lambda: muted[0])
    mic.feed(tone(1.0) + silence(0.5))
    nothing_more(heard, 0.3)
    assert stt.clips == []
    muted[0] = False
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "Hello there."


def test_loud_sound_that_goes_on_past_the_end_of_the_mute_is_heard_from_there():
    muted = [True]
    hearing, mic, stt, heard = listen("Open it.", muted=lambda: muted[0])
    mic.feed(tone(0.5))
    muted[0] = False
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "Open it."
    (clip,) = stt.clips
    assert tone(0.5) in clip, "the words after the mute arrive whole"
    nothing_more(heard)


def test_a_failed_transcription_is_reported_without_closing_the_mic():
    hearing, mic, stt, heard = listen(RuntimeError("Deepgram did not answer within 10 s"), "Open it.")
    mic.feed(tone(0.5) + silence(0.3))
    failed = heard.get(timeout=3)
    assert failed == Failed("Deepgram did not answer within 10 s", fatal=False)
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "Open it."
    assert mic.stopped == 0


def test_a_recorder_that_dies_ends_the_listening_with_why():
    hearing, mic, stt, heard = listen()
    mic.feed(tone(0.2))
    mic.die()
    assert heard.get(timeout=3) == Failed("the microphone recorder exited with code 1")
    nothing_more(heard)


def test_a_mic_that_cannot_start_says_why():
    from test_app_voice import FakeMic

    hearing, mic, stt, heard = listen(mic=FakeMic(fail="no recorder found"))
    assert heard.get(timeout=3) == Failed("no recorder found")


def test_close_delivers_nothing_more():
    hearing, mic, stt, heard = listen("Open it.")
    mic.feed(tone(0.5) + silence(0.3))
    hearing.close()
    time.sleep(0.2)
    while not heard.empty():
        assert heard.get().text == "Open it."  # it may already have been delivered; nothing after it
    mic.feed(tone(0.5) + silence(0.3))
    nothing_more(heard)


# ----------------------------------------------------------- a streaming engine


class FakeStream:
    """Stands in for DeepgramLive: records what it is sent, answers at finish()."""

    def __init__(self, *answers, fail=False):
        self.answers, self.fail = list(answers), fail
        self.sent, self.closed, self.finalized = [], 0, 0

    def begin(self):
        outer = self

        class Utterance:
            def send(self, pcm, speech=None):
                outer.sent.append(pcm)

            def finalize(self):
                outer.finalized += 1

            def finish(self):
                if outer.fail:
                    raise TimeoutError("no final result")
                return outer.answers.pop(0)

        return Utterance()

    def close(self):
        self.closed += 1


def test_words_are_streamed_while_the_user_speaks_so_the_text_is_ready_when_they_stop():
    stream = FakeStream("Open the browser.")
    hearing, mic, stt, heard = listen(stream=stream)
    speech = tone(0.5)
    mic.feed(silence(0.5) + speech)
    assert speech in b"".join(stream.sent)
    assert heard.empty()  # not finished yet: nothing is sent to the brain
    mic.feed(silence(0.3))
    assert heard.get(timeout=3).text == "Open the browser."
    assert stt.clips == []


def test_streamed_audio_is_the_whole_utterance_exactly_once():
    stream = FakeStream("Open the browser.")
    hearing, mic, stt, heard = listen(stream=stream)
    mic.feed(silence(0.5) + tone(0.6) + silence(0.3))
    heard.get(timeout=3)
    streamed = b"".join(stream.sent)
    assert tone(0.6) in streamed and len(streamed) <= len(silence(0.5)) + len(tone(0.6)) + len(silence(0.3))
    assert streamed.count(tone(0.2)) <= 3  # nothing sent twice


def test_a_stream_that_fails_falls_back_to_transcribing_the_clip():
    stream = FakeStream(fail=True)
    hearing, mic, stt, heard = listen("Open the browser.", stream=stream)
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "Open the browser."
    assert len(stt.clips) == 1 and tone(0.5) in stt.clips[0]


def test_the_stream_is_asked_to_finalize_early_in_the_silence_and_nothing_is_sent_on_before_the_close():
    stream = FakeStream("Open the browser.")
    hearing, mic, stt, heard = listen(stream=stream, short_ms=200, long_ms=600)
    mic.feed(tone(0.5) + silence(0.1))
    assert stream.finalized >= 1 and heard.empty()  # asked early, but nothing acts before the utterance closes
    mic.feed(silence(0.1))
    assert heard.get(timeout=3).text == "Open the browser."


def test_the_stream_is_closed_when_the_mic_is():
    stream = FakeStream()
    hearing, mic, stt, heard = listen(stream=stream)
    hearing.stop()
    heard.get(timeout=3)
    assert stream.closed == 1


# ------------------------------------------------------------------- Deepgram


class FakeDeepgram:
    """A Deepgram /v1/listen WebSocket: answers a Finalize with the next scripted transcript. As Deepgram documents,
    each result covers the audio from the end of the last final to now (`start`, `duration`, in seconds of the audio
    sent), and a Finalize is not answered when no significant audio waits to be finalized: here, `significant_s` or
    less (none, by default)."""

    def __init__(self, *replies, delay=0.0, finalize=True, early=(), significant_s=0.0):
        self.replies, self.delay, self.finalize, self.early = list(replies), delay, finalize, list(early)
        self.significant_s = significant_s
        self.audio, self.controls, self.headers, self.paths, self.connections = [], [], [], [], 0
        self.received = self.final_to = 0.0  # seconds of audio on this connection, and how much of it is final
        self.server = serve(self.handle, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.socket.getsockname()[1]}/v1/listen"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def results(text, final=True, finalized=False):
        return json.dumps({"type": "Results", "is_final": final, "speech_final": final, "from_finalize": finalized,
                           "channel": {"alternatives": [{"transcript": text}]}})

    def timed(self, raw):
        """The result as Deepgram sends it: over the audio not yet final. A final makes that audio final."""
        event = json.loads(raw)
        event["start"], event["duration"] = self.final_to, round(self.received - self.final_to, 6)
        if event["is_final"]:
            self.final_to = self.received
        return json.dumps(event)

    def handle(self, ws):
        self.connections += 1
        self.received = self.final_to = 0.0
        self.headers.append(ws.request.headers.get("Authorization"))
        self.paths.append(ws.request.path)
        for message in ws:
            if isinstance(message, bytes):
                self.audio.append(message)
                self.received += len(message) / 2 / AUDIO_RATE
                if self.early:
                    ws.send(self.timed(self.early.pop(0)))
                continue
            control = json.loads(message)
            self.controls.append(control["type"])
            if control["type"] == "Finalize" and self.finalize and self.received - self.final_to > self.significant_s:
                time.sleep(self.delay)
                ws.send(self.timed(self.results(self.replies.pop(0), finalized=True)))

    def stop(self):
        self.server.shutdown()


@pytest.fixture
def deepgram():
    servers = []

    def make(*replies, **kw):
        servers.append(FakeDeepgram(*replies, **kw))
        return servers[-1]

    yield make
    for server in servers:
        server.stop()


def live(server, **kw):
    return DeepgramLive("KEY", language=kw.pop("language", "en"), url=server.url, **kw)


def test_deepgram_stream_opens_with_raw_24k_mono_pcm_the_key_and_interim_results_for_the_island(deepgram):
    server = deepgram("Open it.")
    engine = live(server, language="hi")
    utterance = engine.begin()
    utterance.send(tone(0.2))
    utterance.finish()
    wait_for(lambda: server.paths)
    path = server.paths[0]
    for part in ("encoding=linear16", f"sample_rate={AUDIO_RATE}", "channels=1", "model=nova-3", "language=hi", "smart_format=true"):
        assert part in path, path
    assert "interim_results=true" in path  # shown on the island as the user speaks, never acted on
    assert server.headers == ["Token KEY"]
    engine.close()


def test_deepgram_stream_sends_the_audio_and_a_finalize_then_returns_the_final_text(deepgram):
    server = deepgram("Open the browser.")
    engine = live(server)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    utterance.send(tone(0.1))
    assert utterance.finish() == "Open the browser."
    assert b"".join(server.audio) == tone(0.2) + tone(0.1)
    assert server.controls == ["Finalize"]
    engine.close()


def test_deepgram_stream_joins_the_segments_it_finalized_while_the_user_was_still_talking(deepgram):
    server = deepgram("the other one.", early=[FakeDeepgram.results("Write to Jev,")])
    engine = live(server)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    time.sleep(0.2)
    utterance.send(tone(0.2))
    assert utterance.finish() == "Write to Jev, the other one."
    engine.close()


def test_a_finalize_asked_early_is_the_only_one_when_nothing_was_said_after_it(deepgram):
    server = deepgram("Open the browser.", delay=0.3)
    engine = live(server)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    utterance.finalize()
    utterance.send(silence(0.2))
    assert utterance.finish() == "Open the browser."  # it waited for the answer on its way
    assert server.controls == ["Finalize"]
    engine.close()


def test_words_said_after_an_early_finalize_are_finalized_too_and_both_answers_join(deepgram):
    server = deepgram("Write to Jev,", "the other one.")
    engine = live(server)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    utterance.finalize()
    utterance.send(tone(0.2))
    assert utterance.finish() == "Write to Jev, the other one."
    assert server.controls == ["Finalize", "Finalize"]
    engine.close()


def test_the_answer_to_an_early_finalize_is_not_taken_for_the_next_utterances(deepgram):
    server = deepgram("First.", "Second.", delay=0.2)
    engine = live(server)
    first = engine.begin()
    first.send(tone(0.2))
    first.finalize()
    second = engine.begin()  # begun before the first's answer, and before its finish()
    second.send(tone(0.2))
    second.finalize()
    assert first.finish() == "First."
    assert second.finish() == "Second."
    engine.close()


def test_hearing_finalizes_early_in_the_silence_so_the_answer_is_back_by_the_close(deepgram):
    server = deepgram("Open it.", delay=0.0)
    mic = StreamMic()
    hearing = Hearing(lambda pcm: pytest.fail("a clip was posted"), mic_factory=mic, stream=live(server),
                      short_ms=200, long_ms=600)
    heard = queue.Queue()
    hearing.start(heard.put)
    mic.feed(tone(0.5) + silence(0.1))
    assert wait_for(lambda: server.controls == ["Finalize"]) and heard.empty()
    mic.feed(silence(0.1))
    assert heard.get(timeout=3).text == "Open it." and server.controls == ["Finalize"]
    hearing.close()


def test_deepgram_stream_ignores_interim_results(deepgram):
    server = deepgram("Open it.", early=[FakeDeepgram.results("Ope", final=False)])
    engine = live(server)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    assert utterance.finish() == "Open it."
    engine.close()


def test_deepgram_stream_serves_every_utterance_on_one_connection_and_keeps_it_alive_between(deepgram):
    server = deepgram("One.", "Two.")
    engine = live(server, keepalive_s=0.1)
    first = engine.begin()
    first.send(tone(0.2))
    assert first.finish() == "One."
    time.sleep(0.35)
    second = engine.begin()
    second.send(tone(0.2))
    assert second.finish() == "Two."
    assert server.connections == 1
    assert server.controls.count("KeepAlive") >= 2
    engine.close()


def test_audio_sent_before_the_connection_is_up_is_not_lost(deepgram):
    server = deepgram("Open it.")
    engine = live(server)
    utterance = engine.begin()  # the connection is still being made here
    utterance.send(tone(0.2))
    assert utterance.finish() == "Open it."
    assert b"".join(server.audio) == tone(0.2)
    engine.close()


def test_a_second_utterance_begun_while_the_first_waits_for_its_final_keeps_its_own_words(deepgram):
    server = deepgram("First.", "Second.", delay=0.2)
    engine = live(server)
    first = engine.begin()
    first.send(tone(0.2))
    done = queue.Queue()
    threading.Thread(target=lambda: done.put(first.finish()), daemon=True).start()
    time.sleep(0.05)
    second = engine.begin()
    second.send(tone(0.2))
    assert done.get(timeout=3) == "First."
    assert second.finish() == "Second."
    engine.close()


def test_a_final_that_never_comes_times_out_and_the_next_utterance_gets_a_fresh_connection(deepgram):
    server = deepgram("Never.", "Later.", finalize=False)
    engine = live(server, finalize_wait_s=0.2)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    with pytest.raises(TimeoutError):
        utterance.finish()
    server.finalize = True
    again = engine.begin()
    again.send(tone(0.2))
    assert again.finish() == "Never."
    assert server.connections == 2
    engine.close()


def test_words_deepgram_made_final_by_itself_are_not_waited_on_when_its_finalize_gets_no_answer(deepgram):
    server = deepgram(early=[FakeDeepgram.results("Open it.")])  # its endpointing finalized all the audio
    engine = live(server, finalize_wait_s=0.5)
    utterance = engine.begin()
    utterance.send(tone(0.3))
    assert utterance.finish() == "Open it."
    assert server.controls == ["Finalize"]  # asked, and left unanswered: nothing was left to finalize
    engine.close()


def test_a_noisy_mic_after_the_words_does_not_hold_up_the_streamed_words(deepgram):
    """The room's noise after the words is above the level that counts as voiced, but the VAD hears it as the
    background it is. If the only audio that waits on a Finalize is that noise, Deepgram need not answer it."""
    server = deepgram("Open it.", significant_s=0.3)
    mic = StreamMic()
    stt = Script("the clip's words")
    hearing = Hearing(stt, mic_factory=mic, stream=live(server, finalize_wait_s=0.5), short_ms=400, long_ms=900)
    heard = queue.Queue()
    hearing.start(heard.put)
    mic.feed(fan(2, -50))  # the VAD learns the room
    mic.feed(mix(fan(0.5, -44, seed=2), tone(0.5)) + fan(0.8, -44, seed=3))
    assert heard.get(timeout=3).text == "Open it."
    assert stt.clips == []
    hearing.close()


def test_a_connection_that_cannot_be_made_fails_the_utterance_so_it_can_be_transcribed_as_a_clip():
    engine = DeepgramLive("KEY", url="ws://127.0.0.1:1/v1/listen", finalize_wait_s=1.0)
    utterance = engine.begin()
    utterance.send(tone(0.2))
    with pytest.raises((ConnectionError, TimeoutError, OSError)):
        utterance.finish()
    engine.close()


def test_audio_sent_on_a_connection_the_server_just_dropped_fails_the_utterance_not_the_mic_thread():
    """websockets raises ConnectionClosed, which is not an OSError, in the gap before the reader thread notices."""
    from websockets.exceptions import ConnectionClosedError

    class Dropped:
        gone = threading.Event()

        def send(self, frame):
            raise ConnectionClosedError(None, None)

        def __iter__(self):
            self.gone.wait()
            return iter(())

        def close(self):
            self.gone.set()

    engine = DeepgramLive("KEY")
    engine.connect = lambda *a, **k: Dropped()
    utterance = engine.begin()
    assert wait_for(lambda: engine._link.ws is not None), "never connected"
    utterance.send(tone(0.2))
    with pytest.raises(ConnectionError):
        utterance.finish()
    engine.close()


def test_the_keepalive_ends_quietly_when_the_library_says_the_connection_is_closed(monkeypatch):
    from websockets.exceptions import ConnectionClosedOK

    class Closing:
        gone = threading.Event()
        sent = 0

        def send(self, frame):
            Closing.sent += 1
            raise ConnectionClosedOK(None, None)

        def __iter__(self):
            self.gone.wait()
            return iter(())

        def close(self):
            self.gone.set()

    crashes = []
    monkeypatch.setattr(threading, "excepthook", crashes.append)
    engine = DeepgramLive("KEY", keepalive_s=0.05)
    engine.connect = lambda *a, **k: Closing()
    engine.begin()
    assert wait_for(lambda: Closing.sent), "no keepalive was ever sent"
    time.sleep(0.2)
    engine.close()
    assert Closing.sent == 1 and not crashes  # it stopped after the first, and said nothing


def test_hearing_with_deepgram_streams_and_the_words_are_ready_at_the_end_of_speech(deepgram):
    server = deepgram("Open the browser.")
    mic = StreamMic()
    hearing = Hearing(lambda pcm: pytest.fail("a clip was posted"), mic_factory=mic, stream=live(server),
                      short_ms=SHORT, long_ms=LONG)
    heard = queue.Queue()
    hearing.start(heard.put)
    mic.feed(silence(0.5) + tone(0.6) + silence(0.3))
    assert heard.get(timeout=3).text == "Open the browser."
    assert tone(0.6) in b"".join(server.audio)
    hearing.close()


# ------------------------------------------------------------ choosing the engine


@pytest.fixture
def keys(monkeypatch):
    def set_keys(*vendors):
        for vendor in ("sarvam", "deepgram"):
            name = f"{vendor.upper()}_API_KEY"
            if vendor in vendors:
                monkeypatch.setenv(name, f"{vendor}-test-key")
            else:
                monkeypatch.delenv(name, raising=False)

    return set_keys


@pytest.mark.parametrize("language, vendors, streams, clip_engine", [
    ("en", ("deepgram",), True, "DeepgramSTT"),
    ("en", ("sarvam", "deepgram"), True, "DeepgramSTT"),
    ("hi-IN", ("sarvam", "deepgram"), True, "SarvamSTT"),  # Deepgram streams it; Sarvam is the clip fallback
    ("or-IN", ("deepgram",), False, "LocalSTT"),  # Deepgram has no Odia
    ("en", ("sarvam",), False, "LocalSTT"),
    ("en", (), False, "LocalSTT"),
])
def test_hearing_streams_to_deepgram_whenever_its_key_is_set_and_it_takes_the_language(keys, language, vendors, streams, clip_engine):
    from do_it.config import Config
    from do_it.linux.app.voice import make_hearing

    keys(*vendors)
    hearing = make_hearing("base.en", cfg=Config(), language=language)
    assert isinstance(hearing.stream, DeepgramLive) == streams
    assert type(hearing.transcribe.__self__).__name__ == clip_engine
    if streams:
        assert hearing.stream.language == {"en": "en", "hi-IN": "hi"}[language]


def test_hearing_is_muted_by_whatever_is_given_it(keys):
    from do_it.config import Config
    from do_it.linux.app.voice import make_hearing

    keys()
    audible = lambda: True  # noqa: E731
    assert make_hearing("base.en", cfg=Config(), muted=audible).muted is audible


# A network that stalls: a server in its own process, which a test freezes with SIGSTOP.
STALLABLE = (
    "import sys\n"
    "from websockets.sync.server import serve\n"
    "def handle(ws):\n"
    "    for _ in ws: pass\n"
    "with serve(handle, '127.0.0.1', 0) as s:\n"
    "    print(s.socket.getsockname()[1], flush=True)\n"
    "    s.serve_forever()\n"
)


@pytest.fixture
def stallable():
    server = subprocess.Popen([sys.executable, "-c", STALLABLE], stdout=subprocess.PIPE, text=True)
    port = int(server.stdout.readline())

    class Stallable:
        url = f"ws://127.0.0.1:{port}/"

        def freeze(self):
            server.send_signal(signal.SIGSTOP)

    yield Stallable()
    server.send_signal(signal.SIGCONT)
    server.kill()
    server.wait()


def within(seconds, fn):
    done = threading.Event()
    threading.Thread(target=lambda: (fn(), done.set()), daemon=True).start()
    return done.wait(seconds)


def test_closing_the_stream_does_not_wait_on_a_network_that_has_stalled(stallable):
    engine = DeepgramLive("KEY", url=stallable.url, keepalive_s=60)
    utterance = engine.begin()
    utterance.send(tone(0.1))
    time.sleep(0.3)
    stallable.freeze()
    threading.Thread(target=lambda: [utterance.send(bytes(48000)) for _ in range(500)], daemon=True).start()
    time.sleep(1.5)  # until a send is stuck on the full socket
    assert within(2, engine.close), "close waited on a send that cannot finish"
    assert within(2, engine.begin), "a new utterance waited on it too"


def test_a_final_that_does_not_come_in_time_fails_the_utterance_in_that_time_not_after_a_closing_handshake(stallable):
    engine = DeepgramLive("KEY", url=stallable.url, finalize_wait_s=0.5)
    utterance = engine.begin()
    utterance.send(tone(0.1))
    time.sleep(0.3)
    stallable.freeze()
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        utterance.finish()
    assert time.monotonic() - t0 < 2.0


def test_unreachable_deepgram_backs_off_so_later_utterances_go_straight_to_clip_fallback():
    attempts = 0

    def fail_connect(*_a, **_k):
        nonlocal attempts
        attempts += 1
        raise TimeoutError("handshake timed out")

    engine = DeepgramLive("KEY", cooldown_s=0.15)
    engine.connect = fail_connect
    first = engine.begin()
    assert wait_for(lambda: attempts == 1) and wait_for(lambda: first.error is not None)
    with pytest.raises(ConnectionError):
        first.finish()
    assert engine.begin() is None  # during cooldown: Hearing skips Deepgram and uses early/clip STT
    assert attempts == 1
    time.sleep(0.2)
    second = engine.begin()
    assert second is not None and wait_for(lambda: attempts == 2)
    engine.close()


# ------------------------------------------------- what the island is shown while the user speaks


class Shown:
    """Stands in for the island: every text on_partial passed on, with when, and the requests in the same list."""

    def __init__(self):
        self.events = []

    def __call__(self, text):
        self.events.append((time.monotonic(), "partial", text))

    def said(self, heard):
        self.events.append((time.monotonic(), "said", heard.text))

    @property
    def texts(self):
        return [text for _, kind, text in self.events if kind == "partial"]

    @property
    def last(self):
        return self.texts[-1] if self.texts else None


def test_partial_text_goes_out_at_most_fifteen_times_a_second_the_latest_wins_and_the_last_is_never_dropped():
    shown = Shown()
    partial = _Partial(shown)
    for i in range(50):  # 250 a second for 0.2 s
        partial(f"word {i}")
        time.sleep(0.004)
    assert wait_for(lambda: shown.last == "word 49")
    times = [t for t, _, _ in shown.events]
    assert all(b - a >= PARTIAL_EVERY_S - 0.01 for a, b in zip(times, times[1:]))
    assert len(times) <= 0.25 / PARTIAL_EVERY_S + 2


def test_now_shows_at_once_and_a_partial_still_waiting_never_overwrites_it():
    shown = Shown()
    partial = _Partial(shown)
    partial("open")
    partial("open fire")  # waits for its turn
    partial.now("Open Firefox.")
    partial.now("Open Firefox.")  # the same again is not shown twice
    time.sleep(3 * PARTIAL_EVERY_S)
    assert shown.texts == ["open", "Open Firefox."]


def hearing_shown(server=None, stt=None, **kw):
    mic, shown = StreamMic(), Shown()
    kw.setdefault("short_ms", 400)
    kw.setdefault("long_ms", 900)
    hearing = Hearing(stt or (lambda pcm: pytest.fail("a clip was posted")), mic_factory=mic,
                      stream=live(server) if server else None, on_partial=shown, **kw)
    heard = queue.Queue()
    hearing.start(lambda h: (shown.said(h), heard.put(h)))
    return hearing, mic, shown, heard


def test_deepgrams_interim_words_show_as_the_user_speaks_and_the_final_text_replaces_them_before_the_request(deepgram):
    server = deepgram("Open the browser.", early=[FakeDeepgram.results("open", final=False),
                                                  FakeDeepgram.results("open the browse", final=False)])
    hearing, mic, shown, heard = hearing_shown(server)
    mic.feed(tone(0.5))
    assert wait_for(lambda: shown.last == "open the browse")
    assert heard.empty()  # an interim is never a request
    mic.feed(silence(0.45))
    assert heard.get(timeout=3).text == "Open the browser."
    kinds = [(kind, text) for _, kind, text in shown.events]
    assert kinds[-2:] == [("partial", "Open the browser."), ("said", "Open the browser.")]
    nothing_more(heard)
    hearing.close()


def test_a_held_clause_stays_on_the_island_and_the_next_words_follow_it(deepgram):
    server = deepgram("Write to Jev and", "no, the other Jev.")
    hearing, mic, shown, heard = hearing_shown(server)
    mic.feed(tone(0.5) + silence(0.45))
    assert wait_for(lambda: shown.last == "Write to Jev and") and heard.empty()  # held: no ending
    server.early = [FakeDeepgram.results("no the", final=False)]
    mic.feed(tone(0.2))
    assert wait_for(lambda: shown.last == "Write to Jev and no the")
    mic.feed(silence(0.45))
    assert heard.get(timeout=3).text == "Write to Jev and no, the other Jev."
    assert shown.last == "Write to Jev and no, the other Jev."
    hearing.close()


def test_a_stop_wipes_the_words_on_the_island_and_the_rest_of_that_utterance_never_shows(deepgram):
    server = deepgram("Delete everything.", early=[FakeDeepgram.results("delete", final=False)] + [
        FakeDeepgram.results("delete every", final=False)] * 20)
    hearing, mic, shown, heard = hearing_shown(server)
    mic.feed(tone(0.2))
    assert wait_for(lambda: shown.last == "delete")
    hearing.discard()
    assert shown.last == ""
    mic.feed(tone(0.3) + silence(0.45))
    time.sleep(0.3)
    assert shown.last == "" and heard.empty()
    hearing.close()


# ---------------------------------------------------------- a clip sent early in the pause


class Timed:
    """A per-clip engine that takes `delay`, answers by how much speech it was given, and notes each call."""

    def __init__(self, delay=0.2, answers=None):
        self.delay, self.calls = delay, []
        self.answers = answers or {}

    def __call__(self, pcm):
        self.calls.append(_voiced_s(pcm))
        time.sleep(self.delay)
        return self.answers.get(round(_voiced_s(pcm), 1), "Open the browser.")


def test_without_a_stream_the_clip_goes_early_in_the_pause_and_its_answer_is_the_request_when_the_pause_ends_it():
    stt = Timed(delay=0.2)
    hearing, mic, shown, heard = hearing_shown(stt=stt)
    mic.feed(tone(0.5) + silence(0.3))  # past EARLY_CLIP_AT of the 400 ms silence, short of its end
    assert wait_for(lambda: stt.calls) and heard.empty()  # asked for, but nothing acts before the pause is over
    time.sleep(0.25)  # the answer is in by the time the pause ends
    t0 = time.monotonic()
    mic.feed(silence(0.15))
    assert heard.get(timeout=3).text == "Open the browser."
    assert time.monotonic() - t0 < 0.1  # not asked again: the early answer was ready
    assert len(stt.calls) == 1
    nothing_more(heard)
    hearing.close()


def test_speech_that_resumes_after_an_early_clip_drops_its_answer_and_the_request_has_every_word():
    stt = Timed(delay=0.05, answers={0.5: "Write to Jev.", 1.0: "Write to Jev, the other one."})
    hearing, mic, shown, heard = hearing_shown(stt=stt)
    mic.feed(tone(0.5) + silence(0.3))
    assert wait_for(lambda: stt.calls)
    time.sleep(0.1)  # its answer, "Write to Jev.", is in: a cut-off sentence that must not be sent
    mic.feed(tone(0.5) + silence(0.45))
    assert heard.get(timeout=3).text == "Write to Jev, the other one."
    nothing_more(heard, 0.3)
    assert stt.calls[0] == pytest.approx(0.5, abs=0.06) and stt.calls[-1] == pytest.approx(1.0, abs=0.11)
    hearing.close()


def test_an_early_clip_of_speech_from_before_a_stop_is_never_a_request():
    stt = Timed(delay=0.1)
    hearing, mic, shown, heard = hearing_shown(stt=stt)
    mic.feed(tone(0.5) + silence(0.3))
    assert wait_for(lambda: stt.calls)
    hearing.discard()
    mic.feed(silence(0.15))
    nothing_more(heard, 0.3)
    hearing.close()


def test_a_click_is_not_sent_early_and_the_offline_model_never_is():
    stt = Timed()
    hearing, mic, shown, heard = hearing_shown(stt=stt)
    mic.feed(tone(0.1) + silence(0.5))
    nothing_more(heard, 0.2)
    assert stt.calls == []
    assert Hearing(LocalSTT(model_factory=lambda *a, **k: None).transcribe).early is False
    assert Hearing(stt).early is True
    hearing.close()


# ----------------------------------------------------- junk, the request check and the end of a whole command


def test_whispers_words_for_a_cough_never_become_a_request_and_the_speech_is_reported_as_come_to_nothing():
    quiet = []
    hearing, mic, stt, heard = listen("Thank you.", "you", "[BLANK_AUDIO]", "Stop.", on_quiet=lambda: quiet.append(1))
    mic.feed((tone(0.5) + silence(0.3)) * 4)
    assert heard.get(timeout=3).text == "Stop."
    nothing_more(heard)
    assert len(quiet) == 3  # the three that came to nothing; the request is not one


def test_the_engine_decides_what_is_junk_whisper_on_this_computer_but_deepgram_heard_it_said():
    assert Hearing(LocalSTT(model_factory=lambda *a, **k: None).transcribe).engine == "whisper"
    stream = FakeStream("Thank you.")
    hearing, mic, stt, heard = listen("Thank you.", stream=stream)
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "Thank you."  # streamed: Deepgram's words, and it does not make that up
    stream.fail = True  # the clip goes to the per-clip engine, which is Whisper's habits here
    mic.feed(tone(0.5) + silence(0.3))
    nothing_more(heard, 0.3)


def test_junk_after_a_held_clause_is_not_joined_to_it():
    hearing, mic, stt, heard = listen("Write to Jev and", "Thank you.", "say hi.")
    mic.feed(tone(0.5) + silence(0.15) + tone(0.5) + silence(0.15) + tone(0.5) + silence(0.15))
    assert heard.get(timeout=3).text == "Write to Jev and say hi."


def test_the_gate_has_the_last_word_and_what_it_ignores_leaves_the_island_and_is_reported():
    quiet, seen = [], []

    def gate(text):
        seen.append(text)
        return None if text.startswith("She") else text.upper()

    mic, shown = StreamMic(), Shown()
    hearing = Hearing(Script("She said click it.", "Open it."), mic_factory=mic, short_ms=SHORT, long_ms=LONG,
                      gate=gate, on_quiet=lambda: quiet.append(1), on_partial=shown)
    heard = queue.Queue()
    hearing.start(heard.put)
    mic.feed(tone(0.5) + silence(0.3))
    assert wait_for(lambda: quiet) and heard.empty() and "She said click it." not in shown.texts
    mic.feed(tone(0.5) + silence(0.3))
    assert heard.get(timeout=3).text == "OPEN IT."
    assert seen == ["She said click it.", "Open it."] and len(quiet) == 1


def test_a_held_clause_the_gate_ignores_once_the_long_pause_ends_is_reported_too():
    quiet = []
    hearing, mic, stt, heard = listen("my brother went home", gate=lambda text: None, on_quiet=lambda: quiet.append(1))
    mic.feed(tone(0.5) + silence(0.3))
    assert wait_for(lambda: quiet) and heard.empty()


class Interim:
    """A stream whose words so far are known as soon as audio is sent, as Deepgram's interim results are."""

    def __init__(self, words):
        self.words, self.closed = words, 0

    def begin(self):
        outer = self

        class Utterance:
            show = ear = None

            def send(self, pcm, speech=None):
                if self.show and any(pcm):
                    self.show(self, outer.words)

            def finalize(self):
                pass

            def finish(self):
                return outer.words

        return Utterance()

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("words, closes_at_ms", [("Scroll down.", 300), ("stop", 300), ("Open the browser.", 400),
                                                 ("Click save and", 400)])
def test_a_whole_command_closes_at_three_quarters_of_the_short_silence_and_anything_else_at_the_short_silence(
        words, closes_at_ms):
    hearing, mic, stt, heard = listen(stream=Interim(words), short_ms=400, long_ms=900)
    mic.feed(tone(0.5) + silence(closes_at_ms / 1000 - 0.05))
    assert heard.empty() and not wait_for(lambda: not heard.empty(), 0.15)  # one chunk short of the close
    mic.feed(silence(0.05))
    if words == "Click save and":  # closed, but it cannot end on "and": it waits for the long pause
        assert not wait_for(lambda: not heard.empty(), 0.2)
    assert heard.get(timeout=3).text == words
    hearing.close()


def test_a_held_clause_keeps_a_whole_command_after_it_from_closing_early():
    hearing, mic, stt, heard = listen(stream=Interim("scroll down"), short_ms=400, long_ms=900)
    hearing._rec[1].held = ("Write to Jev and", hearing.epoch)  # as the worker holds it
    mic.feed(tone(0.5) + silence(0.3))
    assert not wait_for(lambda: not heard.empty(), 0.2)
    hearing.close()


def test_an_unpunctuated_command_from_a_per_clip_engine_goes_at_once_without_the_long_wait():
    hearing, mic, stt, heard = listen("scroll down", "Click save and.", "Open it.")
    mic.feed(tone(0.5) + silence(0.15))
    t0 = time.monotonic()
    assert heard.get(timeout=3).text == "scroll down"
    assert time.monotonic() - t0 < (LONG - SHORT) / 1000 / 2
    mic.feed(tone(0.5) + silence(0.15))  # a full stop after "and" is the engine's guess: the sentence goes on
    assert not wait_for(lambda: not heard.empty(), 0.15)
    mic.feed(tone(0.5) + silence(0.15))
    assert heard.get(timeout=3).text == "Click save and. Open it."


def test_an_early_clip_that_is_back_and_is_a_whole_command_closes_the_utterance_early():
    stt = Timed(delay=0.0, answers={0.5: "Scroll down."})
    hearing, mic, shown, heard = hearing_shown(stt=stt)
    mic.feed(tone(0.5) + silence(0.25))  # the clip goes at 250 ms
    assert wait_for(lambda: hearing._rec[1].early is not None and hearing._rec[1].early.done())
    mic.feed(silence(0.05))
    assert heard.get(timeout=1).text == "Scroll down."  # at 300 ms, not 400
    hearing.close()
