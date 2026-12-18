"""Voice for the Linux app, with fakes only: no microphone is ever opened."""
from __future__ import annotations

import array
import io
import json
import math
import os
import queue
import random
import stat
import sys
import threading
import time
import wave

import httpx
import pytest

from do_it.linux.app import AUDIO_RATE, Failed, Said
from do_it.audio.vad import EnergyVAD, rms_dbfs
from do_it.config import Config
from do_it.linux.app.voice import (
    CHUNK_BYTES,
    RELEASE_SILENCE,
    DeepgramSTT,
    LiveMic,
    LocalSTT,
    Mic,
    MicError,
    PushToTalk,
    SarvamSTT,
    make_transcriber,
)


def tone(seconds, amp=8000):
    n = int(AUDIO_RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * 220 * i / AUDIO_RATE)) for i in range(n))).tobytes()


def silence(seconds):
    return b"\x00\x00" * int(AUDIO_RATE * seconds)


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def recorder(tmp_path, monkeypatch):
    """Put a fake `pw-record` alone on PATH. It writes a PCM fixture to stdout, then waits like a real one."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "pw-record"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\n"
        "d = os.environ['FAKE_REC_DIR']\n"
        "open(d + '/args.json', 'w').write(json.dumps(sys.argv[1:]))\n"
        "open(d + '/pid', 'w').write(str(os.getpid()))\n"
        "sys.stdout.buffer.write(open(d + '/audio.pcm', 'rb').read())\n"
        "sys.stdout.buffer.flush()\n"
        "time.sleep(60)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("FAKE_REC_DIR", str(tmp_path))

    class Rec:
        def play(self, pcm):
            (tmp_path / "audio.pcm").write_bytes(pcm)

        args = property(lambda self: json.loads((tmp_path / "args.json").read_text()))
        pid = property(lambda self: int((tmp_path / "pid").read_text()))

    return Rec()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_mic_hands_over_aligned_chunks_and_reaps_the_recorder(recorder):
    pcm = tone(0.5)
    recorder.play(pcm)
    got = []
    mic = Mic(got.append)
    mic.start()
    assert wait_for(lambda: sum(map(len, got)) == len(pcm))
    mic.stop()
    assert abs(rms_dbfs(b"".join(got)) - rms_dbfs(pcm)) < 0.2
    assert all(len(c) % 2 == 0 and len(c) <= CHUNK_BYTES for c in got)
    assert not alive(recorder.pid)


def test_mic_asks_for_24k_mono_pcm16_on_stdout(recorder):
    recorder.play(silence(0.1))
    mic = Mic(lambda c: None)
    mic.start()
    assert wait_for(lambda: os.path.exists(os.environ["FAKE_REC_DIR"] + "/args.json"))
    mic.stop()
    args = recorder.args
    assert args[args.index("--rate") + 1] == "24000"
    assert args[args.index("--channels") + 1] == "1"
    assert args[args.index("--format") + 1] == "s16"
    assert "--raw" in args and args[-1] == "-"


def test_mic_falls_back_to_parec(recorder, tmp_path, monkeypatch):
    (tmp_path / "bin" / "pw-record").rename(tmp_path / "bin" / "parec")
    recorder.play(silence(0.1))
    mic = Mic(lambda c: None)
    mic.start()
    assert wait_for(lambda: os.path.exists(os.environ["FAKE_REC_DIR"] + "/args.json"))
    mic.stop()
    assert "--rate=24000" in recorder.args and "--format=s16le" in recorder.args


def test_mic_says_what_to_install_when_no_recorder_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(MicError, match="pw-record.*parec"):
        Mic(lambda c: None).start()


def test_mic_that_cannot_start_its_recorder_raises_a_mic_error(tmp_path, monkeypatch):
    script = tmp_path / "pw-record"
    script.write_bytes(b"\x7fnot a program")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(MicError, match="could not start pw-record"):
        Mic(lambda c: None).start()


def test_mic_stop_without_start_and_double_stop_are_harmless(recorder):
    mic = Mic(lambda c: None)
    mic.stop()
    recorder.play(b"")
    mic.start()
    mic.stop()
    mic.stop()


def test_mic_reports_a_recorder_that_died_by_itself(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "pw-record"
    script.write_text("#!/bin/sh\nexit 3\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    ended = threading.Event()
    mic = Mic(lambda c: None, on_end=ended.set)
    mic.start()
    assert ended.wait(5) and "code 3" in mic.failure
    mic.stop()
    assert "code 3" in mic.failure


def test_a_mic_stopped_on_purpose_does_not_report_an_end(recorder):
    recorder.play(silence(0.1))
    ended = threading.Event()
    mic = Mic(lambda c: None, on_end=ended.set)
    mic.start()
    mic.stop()
    assert not ended.wait(0.3) and mic.failure is None


def test_speech_opens_an_utterance_on_a_mic_with_a_large_offset(recorder):
    rnd = random.Random(3)
    hush, said = int(AUDIO_RATE * 4), int(AUDIO_RATE * 1)
    pcm = array.array("h", (
        round(7030 + rnd.gauss(0, 300) + (3400 * math.sin(2 * math.pi * 220 * i / AUDIO_RATE) if i >= hush else 0))
        for i in range(hush + said)
    )).tobytes()
    recorder.play(pcm)
    got = []
    mic = Mic(got.append)
    mic.start()
    assert wait_for(lambda: sum(map(len, got)) == len(pcm))
    mic.stop()
    vad = EnergyVAD(rate=AUDIO_RATE)
    starts = [e.t for c in got for e in vad.feed(c) if e.kind == "start"]
    assert any(4.0 <= t <= 4.3 for t in starts), starts


class FakeMic:
    """Plays a fixed clip into the chunk callback as soon as it starts."""

    def __init__(self, pcm=b"", fail=None):
        self.pcm, self.fail = pcm, fail
        self.failure = None
        self.started = self.stopped = 0

    def __call__(self, on_audio, on_end=lambda: None):
        self.on_audio, self.on_end = on_audio, on_end
        return self

    def start(self):
        if self.fail:
            raise MicError(self.fail)
        self.started += 1
        for i in range(0, len(self.pcm), CHUNK_BYTES):
            self.on_audio(self.pcm[i : i + CHUNK_BYTES])

    def stop(self):
        self.stopped += 1


def make_ptt(mic, transcribe=None, **kw):
    seen = []

    def stt(pcm):
        seen.append(pcm)
        return "open the browser"

    return PushToTalk(transcribe or stt, mic_factory=mic, **kw), seen


def talk(ptt, release=True):
    """One press; its outcomes, in order, as they arrive."""
    heard = queue.Queue()
    ptt.start(heard.put)
    if release:
        ptt.stop()
    return heard


def only(heard, timeout=5):
    """The press's one outcome: there must be no second."""
    first = heard.get(timeout=timeout)
    time.sleep(0.1)
    assert heard.empty(), f"more than one outcome: {first}, {heard.get()}"
    return first


def test_a_spoken_clip_becomes_text():
    clip = tone(1.0)
    mic = FakeMic(clip)
    ptt, seen = make_ptt(mic)
    assert only(talk(ptt)) == Said("open the browser")
    assert seen == [clip] and mic.stopped == 1


def test_a_clip_under_a_third_of_a_second_is_skipped():
    ptt, seen = make_ptt(FakeMic(tone(0.2)))
    assert only(talk(ptt)) == Said("")
    assert seen == []


def test_a_silent_clip_is_skipped():
    ptt, seen = make_ptt(FakeMic(silence(1.0) + tone(0.5, amp=5)))
    assert only(talk(ptt)) == Said("")
    assert seen == []


def test_one_short_word_in_a_quiet_clip_still_counts():
    ptt, seen = make_ptt(FakeMic(silence(1.0) + tone(0.15) + silence(1.0)))
    assert only(talk(ptt)) == Said("open the browser")


def test_the_live_mic_forwards_every_chunk_then_a_second_of_silence():
    clip = tone(0.5)
    sink = []
    live = LiveMic(sink.append, mic_factory=FakeMic(clip))
    heard = talk(live, release=False)
    assert b"".join(sink) == clip
    live.stop()
    assert only(heard) == Said("")
    assert sink[-1] == RELEASE_SILENCE and len(RELEASE_SILENCE) == AUDIO_RATE * 2


def test_stop_before_start_does_nothing():
    mic = FakeMic(tone(1.0))
    ptt, seen = make_ptt(mic)
    ptt.stop()
    assert mic.stopped == 0


def test_a_second_start_while_recording_is_ignored():
    mic = FakeMic(tone(1.0))
    ptt, seen = make_ptt(mic)
    first = talk(ptt, release=False)
    second = talk(ptt, release=False)
    ptt.stop()
    assert only(first) == Said("open the browser")
    assert second.empty() and mic.started == 1 and len(seen) == 1


def test_it_can_record_again_after_a_clip():
    mic = FakeMic(tone(1.0))
    ptt, seen = make_ptt(mic)
    for _ in range(2):
        assert only(talk(ptt)) == Said("open the browser")
    assert mic.started == 2


def test_a_mic_that_cannot_start_ends_the_press_with_why():
    ptt, seen = make_ptt(FakeMic(fail="no recorder found"))
    assert only(talk(ptt)) == Failed("no recorder found")


def test_a_recorder_that_died_ends_the_press_with_why():
    mic = FakeMic(tone(1.0))
    mic.failure = "the microphone recorder exited with code 3"
    ptt, seen = make_ptt(mic)
    assert only(talk(ptt)) == Failed("the microphone recorder exited with code 3")
    assert seen == []


def test_a_failed_transcription_ends_the_press_with_why():
    def boom(pcm):
        raise RuntimeError("no internet to download the model")

    ptt, seen = make_ptt(FakeMic(tone(1.0)), transcribe=boom)
    assert only(talk(ptt)) == Failed("no internet to download the model")


def test_stop_returns_before_a_slow_transcription_finishes():
    def slow(pcm):
        time.sleep(0.5)
        return "late"

    ptt, seen = make_ptt(FakeMic(tone(1.0)), transcribe=slow)
    heard = talk(ptt, release=False)
    t0 = time.monotonic()
    ptt.stop()
    assert time.monotonic() - t0 < 0.3
    assert only(heard) == Said("late")


def test_close_drops_the_recording_and_delivers_nothing():
    mic = FakeMic(tone(1.0))
    ptt, seen = make_ptt(mic)
    heard = talk(ptt, release=False)
    ptt.close()
    ptt.stop()
    again = talk(ptt)
    assert mic.stopped == 1 and mic.started == 1
    time.sleep(0.1)
    assert heard.empty() and again.empty() and seen == []


class StreamMic(FakeMic):
    """A mic that stays open: the test feeds it chunks for as long as it likes."""

    def feed(self, pcm):
        for i in range(0, len(pcm), CHUNK_BYTES):
            self.on_audio(pcm[i : i + CHUNK_BYTES])

    def die(self, failure="the microphone recorder exited with code 1"):
        self.failure = failure
        self.on_end()


def test_a_live_mic_whose_recorder_dies_ends_in_why_with_no_stop():
    mic = StreamMic()
    live = LiveMic(lambda pcm: None, mic_factory=mic)
    heard = talk(live, release=False)
    mic.feed(tone(0.1))
    mic.die()
    assert only(heard) == Failed("the microphone recorder exited with code 1")
    assert mic.stopped == 1
    again = talk(live, release=False)
    assert mic.started == 2 and again.empty()


def test_the_live_mic_keeps_nothing_of_a_long_stream():
    import tracemalloc

    mic, sink = StreamMic(), []
    live = LiveMic(lambda pcm: sink.append(len(pcm)), mic_factory=mic)
    heard = talk(live, release=False)
    minute = tone(1.0) * 60
    tracemalloc.start()
    mic.feed(minute)
    grown = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    live.stop()
    assert only(heard) == Said("")
    assert sum(sink) == len(minute) + len(RELEASE_SILENCE)
    assert grown < len(minute) // 10, f"an always-open mic kept {grown} bytes of a {len(minute)}-byte minute"


def test_a_muted_mic_sends_silence_of_the_same_length():
    mic, sink, muted = StreamMic(), [], [True]
    live = LiveMic(sink.append, mic_factory=mic, muted=lambda: muted[0])
    talk(live, release=False)
    mic.feed(tone(0.2))
    muted[0] = False
    mic.feed(tone(0.2))
    live.stop()
    gated, unmuted = b"".join(sink[:4]), b"".join(sink[4:8])
    assert gated == silence(0.2) and unmuted == tone(0.2)


def test_push_to_talk_with_the_real_mic_cleans_up_its_subprocess(recorder):
    recorder.play(tone(1.0))
    sink = []
    tap = lambda on_chunk, on_end: Mic(lambda chunk: (sink.append(chunk), on_chunk(chunk)), on_end)  # noqa: E731
    ptt = PushToTalk(lambda pcm: f"{len(pcm)} bytes", mic_factory=tap)
    heard = talk(ptt, release=False)
    assert wait_for(lambda: sum(map(len, sink)) == len(tone(1.0)))
    ptt.stop()
    assert heard.get(timeout=5) == Said(f"{len(tone(1.0))} bytes")
    assert not alive(recorder.pid)


class FakeWhisper:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, language, beam_size):
        self.calls.append((len(audio), language))

        class Seg:
            def __init__(self, text):
                self.text = text

        return iter([Seg(" hello"), Seg(" world ")]), None


def test_local_stt_loads_lazily_once_and_resamples_to_16k():
    pytest.importorskip("numpy")
    model, loads = FakeWhisper(), []

    def factory(name, local_files_only):
        loads.append((name, local_files_only))
        return model

    stt = LocalSTT("base.en", model_factory=factory)
    assert loads == []
    assert stt.transcribe(tone(1.0)) == "hello world"
    stt.transcribe(tone(0.5))
    assert loads == [("base.en", True)]
    assert model.calls == [(16000, "en"), (8000, "en")]


def test_local_stt_can_load_its_model_ahead_and_a_failure_to_do_so_waits_for_the_transcription_to_say_it():
    pytest.importorskip("numpy")
    loads = []

    def factory(name, local_files_only):
        loads.append(name)
        return FakeWhisper()

    stt = LocalSTT("base.en", model_factory=factory)
    stt.warm()
    stt.warm()
    assert stt.transcribe(tone(0.5)) == "hello world" and loads == ["base.en"]

    def broken(name, local_files_only):
        raise ImportError("no faster-whisper")

    stt = LocalSTT("base.en", model_factory=broken)
    stt.warm()  # no raise: the user has not asked for anything yet
    with pytest.raises(ImportError):
        stt.transcribe(tone(0.5))


def test_the_local_model_loads_while_the_user_is_still_talking_not_after_the_key_comes_up():
    pytest.importorskip("numpy")
    loaded = threading.Event()

    def factory(name, local_files_only):
        loaded.set()
        return FakeWhisper()

    stt = LocalSTT("base.en", model_factory=factory)
    ptt = PushToTalk(stt.transcribe, mic_factory=FakeMic(tone(1.0)))
    heard = talk(ptt, release=False)
    assert loaded.wait(5), "the model was not loaded by the time the key was down"
    ptt.stop()
    assert only(heard) == Said("hello world")


def test_hands_free_listening_loads_the_local_model_when_the_mic_opens():
    pytest.importorskip("numpy")
    loaded = threading.Event()
    stt = LocalSTT("base.en", model_factory=lambda name, local_files_only: loaded.set() or FakeWhisper())
    from do_it.linux.app.voice import Hearing

    hearing = Hearing(stt.transcribe, mic_factory=FakeMic())
    hearing.start(lambda heard: None)
    assert loaded.wait(5)
    hearing.stop()


def test_an_engine_in_the_cloud_has_nothing_to_load_and_start_still_works():
    mic = FakeMic(tone(1.0))
    ptt, _ = make_ptt(mic)
    assert only(talk(ptt)) == Said("open the browser")


def test_local_stt_leaves_language_to_detection_for_multilingual_models():
    pytest.importorskip("numpy")
    model = FakeWhisper()
    LocalSTT("small", model_factory=lambda name, local_files_only: model).transcribe(tone(0.5))
    assert model.calls[0][1] is None


def test_local_stt_takes_a_set_language_on_multilingual_models():
    pytest.importorskip("numpy")
    model = FakeWhisper()
    LocalSTT("small", model_factory=lambda name, local_files_only: model, language="hi").transcribe(tone(0.5))
    assert model.calls[0][1] == "hi"


def test_local_stt_tells_the_user_when_it_has_to_download_the_model():
    pytest.importorskip("numpy")
    notices, loads = [], []

    def factory(name, local_files_only):
        loads.append(local_files_only)
        if local_files_only:
            raise OSError("not cached")
        return FakeWhisper()

    LocalSTT(model_factory=factory, on_notice=notices.append).transcribe(tone(0.5))
    assert loads == [True, False]
    assert notices == ["downloading the base.en speech model once"]


def test_local_stt_explains_a_failed_download():
    def factory(name, local_files_only):
        raise OSError("offline")

    with pytest.raises(RuntimeError, match="needs internet to download"):
        LocalSTT(model_factory=factory).transcribe(tone(0.5))


def deepgram(handler, seen=None):
    """DeepgramSTT on a fake transport: `handler(request)` answers, and every request lands in `seen`."""
    def record(request):
        if seen is not None:
            seen.append(request)
        return handler(request)

    return DeepgramSTT("dg-test-key", transport=httpx.MockTransport(record))


def transcript(text):
    return httpx.Response(200, json={"metadata": {}, "results": {"channels": [{"alternatives": [
        {"transcript": text, "confidence": 0.99}]}]}})


def test_deepgram_posts_the_clip_as_24k_mono_wav_to_listen():
    seen = []
    pcm = tone(0.5)
    deepgram(lambda r: transcript("hi"), seen).transcribe(pcm)
    (req,) = seen
    assert req.method == "POST"
    assert f"{req.url.scheme}://{req.url.host}{req.url.path}" == "https://api.deepgram.com/v1/listen"
    assert dict(req.url.params) == {"model": "nova-3", "smart_format": "true", "language": "en"}
    assert req.headers["authorization"] == "Token dg-test-key"
    assert req.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(req.content)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, AUDIO_RATE)
        assert w.readframes(w.getnframes()) == pcm


def test_deepgram_returns_the_top_transcript():
    assert deepgram(lambda r: transcript("  Open the settings.  ")).transcribe(tone(0.5)) == "Open the settings."


def test_deepgram_with_nothing_heard_gives_empty_text():
    assert deepgram(lambda r: transcript("")).transcribe(tone(0.5)) == ""


def test_deepgram_says_the_key_was_rejected():
    reject = lambda r: httpx.Response(401, json={"err_code": "INVALID_AUTH", "err_msg": "Invalid credentials."})  # noqa: E731
    with pytest.raises(RuntimeError, match="DEEPGRAM_API_KEY"):
        deepgram(reject).transcribe(tone(0.5))


def test_deepgram_says_when_it_is_rate_limited():
    with pytest.raises(RuntimeError, match="rate limit"):
        deepgram(lambda r: httpx.Response(429, json={"err_code": "TOO_MANY_REQUESTS"})).transcribe(tone(0.5))


def test_deepgram_passes_on_other_errors_with_their_message():
    deny = lambda r: httpx.Response(403, json={"err_msg": "Project does not have access to model."})  # noqa: E731
    with pytest.raises(RuntimeError, match="403.*does not have access"):
        deepgram(deny).transcribe(tone(0.5))


def test_deepgram_gives_up_after_a_few_seconds():
    seen = []

    def hang(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(RuntimeError, match="did not answer"):
        deepgram(hang, seen).transcribe(tone(0.5))
    assert seen[0].extensions["timeout"]["read"] <= 10


def test_deepgram_explains_a_network_failure():
    def offline(request):
        raise httpx.ConnectError("Name or service not known", request=request)

    with pytest.raises(RuntimeError, match="could not reach Deepgram"):
        deepgram(offline).transcribe(tone(0.5))


def test_deepgram_asks_for_the_language_it_is_given():
    seen = []
    DeepgramSTT("dg-test-key", "hi", transport=httpx.MockTransport(lambda r: seen.append(r) or transcript("hi"))
                ).transcribe(tone(0.5))
    assert seen[0].url.params["language"] == "hi"


def sarvam(handler, seen=None, language="hi-IN"):
    """SarvamSTT on a fake transport: `handler(request)` answers, and every request lands in `seen`."""
    def record(request):
        if seen is not None:
            seen.append(request)
        return handler(request)

    return SarvamSTT("sv-test-key", language, transport=httpx.MockTransport(record))


def said(text):
    return httpx.Response(200, json={"request_id": "r", "transcript": text, "language_code": "hi-IN"})


def form(request):
    """The multipart fields and the uploaded file of a request, as the email parser reads them."""
    from email.parser import BytesParser
    from email.policy import HTTP

    head = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    parts = BytesParser(policy=HTTP).parsebytes(head + request.content).iter_parts()
    fields = {p.get_param("name", header="content-disposition"): p for p in parts}
    upload = fields.pop("file")
    return {k: p.get_content() for k, p in fields.items()}, upload.get_content_type(), upload.get_payload(decode=True)


def test_sarvam_posts_the_clip_as_16k_mono_wav_with_model_and_language():
    seen = []
    sarvam(lambda r: said("नमस्ते"), seen).transcribe(tone(0.5))
    (req,) = seen
    assert req.method == "POST" and str(req.url) == "https://api.sarvam.ai/speech-to-text"
    assert req.headers["api-subscription-key"] == "sv-test-key"
    fields, kind, wav = form(req)
    assert fields == {"model": "saaras:v4", "language_code": "hi-IN"} and kind == "audio/wav"
    with wave.open(io.BytesIO(wav)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        assert abs(w.getnframes() - 8000) <= 1


def test_sarvam_returns_the_transcript():
    assert sarvam(lambda r: said("  सेटिंग्स खोलो  ")).transcribe(tone(0.5)) == "सेटिंग्स खोलो"


def test_sarvam_sends_a_long_clip_in_parts_under_its_30_s_limit():
    seen, replies = [], iter(["first part", "", "second part"])
    text = sarvam(lambda r: said(next(replies)), seen).transcribe(silence(60))
    assert text == "first part second part"
    lengths = [wave.open(io.BytesIO(form(r)[2])).getnframes() / 16000 for r in seen]
    assert len(lengths) == 3 and max(lengths) < 30 and sum(lengths) == pytest.approx(60, abs=0.01)


def test_sarvam_says_the_key_was_rejected():
    error = {"error": {"code": "invalid_api_key_error", "message": "Invalid API key"}}
    reject = lambda r: httpx.Response(403, json=error)  # noqa: E731
    with pytest.raises(RuntimeError, match="SARVAM_API_KEY"):
        sarvam(reject).transcribe(tone(0.5))


def test_sarvam_passes_on_other_errors_with_their_message():
    error = {"error": {"code": "invalid_request_error", "message": "Audio too long"}}
    bad = lambda r: httpx.Response(400, json=error)  # noqa: E731
    with pytest.raises(RuntimeError, match="Sarvam HTTP 400: Audio too long"):
        sarvam(bad).transcribe(tone(0.5))
    with pytest.raises(RuntimeError, match="Sarvam HTTP 503: upstream down"):
        sarvam(lambda r: httpx.Response(503, text="upstream down")).transcribe(tone(0.5))


def test_sarvam_says_when_it_is_rate_limited_or_offline():
    with pytest.raises(RuntimeError, match="Sarvam rate limit"):
        sarvam(lambda r: httpx.Response(429, json={"error": {"code": "rate_limit"}})).transcribe(tone(0.5))

    def offline(request):
        raise httpx.ConnectError("Name or service not known", request=request)

    with pytest.raises(RuntimeError, match="could not reach Sarvam"):
        sarvam(offline).transcribe(tone(0.5))


@pytest.fixture
def keys(monkeypatch):
    """Set exactly the speech keys named, e.g. keys("sarvam")."""
    def set_keys(*vendors):
        for vendor in ("sarvam", "deepgram"):
            name = f"{vendor.upper()}_API_KEY"
            if vendor in vendors:
                monkeypatch.setenv(name, f"{vendor}-test-key")
            else:
                monkeypatch.delenv(name, raising=False)
    return set_keys


def engine(language, local_model="base.en"):
    """Which engine make_transcriber picks: its name, the language code it sends, and the whisper model if local."""
    stt = make_transcriber(local_model, cfg=Config(), language=language).__self__
    return type(stt).__name__, stt.language, stt.model if isinstance(stt, LocalSTT) else None


@pytest.mark.parametrize("language, vendors, expected", [
    ("en", ("sarvam", "deepgram"), ("DeepgramSTT", "en", None)),
    ("en", ("sarvam",), ("LocalSTT", "en", "base.en")),
    ("hi-IN", ("sarvam", "deepgram"), ("SarvamSTT", "hi-IN", None)),
    ("hi-IN", ("deepgram",), ("DeepgramSTT", "hi", None)),
    ("hi-IN", (), ("LocalSTT", "hi", "small")),
    ("auto", ("sarvam",), ("SarvamSTT", "unknown", None)),
    ("auto", ("deepgram",), ("DeepgramSTT", "multi", None)),
    ("auto", (), ("LocalSTT", None, "small")),
    ("or-IN", ("sarvam",), ("SarvamSTT", "od-IN", None)),
    ("or-IN", ("deepgram",), ("LocalSTT", None, "small")),  # Deepgram has no Odia
    ("en-IN", (), ("LocalSTT", "en", "base.en")),
])
def test_transcriber_is_the_first_engine_with_a_key_that_takes_the_language(keys, language, vendors, expected):
    keys(*vendors)
    assert engine(language) == expected


def test_transcriber_keeps_a_chosen_multilingual_local_model(keys):
    keys()
    assert engine("ta-IN", local_model="medium") == ("LocalSTT", "ta", "medium")


def test_transcriber_is_deepgram_when_its_key_is_set(monkeypatch):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test-key")
    assert isinstance(make_transcriber("base.en", cfg=Config()).__self__, DeepgramSTT)


def test_transcriber_follows_a_configured_key_variable(monkeypatch):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.setenv("MY_DG_KEY", "dg-test-key")
    cfg = Config()
    cfg.key_envs["deepgram"] = ["MY_DG_KEY"]
    assert isinstance(make_transcriber("base.en", cfg=cfg).__self__, DeepgramSTT)


def test_transcriber_falls_back_to_local_whisper_without_a_key(monkeypatch):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    notices = []
    stt = make_transcriber("small.en", notices.append, cfg=Config()).__self__
    assert isinstance(stt, LocalSTT)
    assert stt.model == "small.en" and stt.on_notice == notices.append


def test_push_to_talk_drops_whispers_words_for_a_cough_and_keeps_a_short_command():
    for said, kept in (("Thank you.", ""), ("you", ""), ("Undo.", "Undo."), ("stop", "stop")):
        ptt, _ = make_ptt(FakeMic(tone(0.5)), transcribe=lambda pcm, said=said: said)
        assert only(talk(ptt)) == Said(kept)
