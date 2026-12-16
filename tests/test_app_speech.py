"""Spoken answers: what is said, which engine says it, and how the audio streams to the Speaker and stops."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from do_it.config import Config
from do_it.linux.app import speech
from do_it.linux.app.speech import (ALL, REST, DeepgramTTS, SarvamTTS, Talker, make_voice, problem, script_language,
                                       spoken)
from do_it.linux.app.state import LANGUAGES


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


# ---------------------------------------------------------------- what is said
SPOKEN = [
    ("a short answer is said whole", "Opened Downloads.", "Opened Downloads."),
    ("without an ending", "Done", "Done"),
    ("two sentences, then the rest is in the window",
     "The biggest is trip.mkv at 3.1 GB. It is in Videos now! Want me to rename it? I can also sort them.",
     f"The biggest is trip.mkv at 3.1 GB. It is in Videos now! {REST}"),
    ("titles, abbreviations, decimals and versions do not end a sentence",
     "Dr. Smith, e.g. firefox, uses v1.2.3 and 3.12. It works. Then more.",
     f"Dr. Smith, e.g. firefox, uses v1.2.3 and 3.12. It works. {REST}"),
    ("etc and i.e", "Files, i.e. docs, pictures, etc. are in Videos. Fine. Third.",
     f"Files, i.e. docs, pictures, etc. are in Videos. Fine. {REST}"),
    ("an ellipsis before a lower case word", "Opened it... then closed. Third. Fourth.",
     f"Opened it... then closed. Third. {REST}"),
    ("bold, italic, strike and code lose their marks", "I opened **Downloads**, _two_ __files__ and ~~one~~ `more`.",
     "I opened Downloads, two files and one more."),
    ("but a star or underscore that is not a mark is kept",
     "2 * 3 is 6, a*b stays, #1 is first, my_var_name too.", "2 * 3 is 6, a*b stays, #1 is first, my_var_name too."),
    ("a bare address is a link", "See https://example.com/a/b?x=1 for details.", "See a link for details."),
    ("a link keeps its words", "Open [the docs](https://example.com/x) now.", "Open the docs now."),
    ("an image is nothing", "![chart](http://x/y.png) The chart is up.", "The chart is up."),
    ("a path is its last part", "I edited /home/manan/src/app.py and ~/.config/foo.json.", "I edited app.py and foo.json."),
    ("and/or and 24/7 are not paths", "Use and/or at 24/7.", "Use and/or at 24/7."),
    ("tags and rules go", "<b>Opened</b> it.<br/>\n---\nThen this.", "Opened it. Then this."),
    ("a heading is a pause", "## Result\nThe file is big. Second.", f"Result. The file is big. {REST}"),
    ("a numbered list is not read as numbers",
     "Steps:\n1. Open Settings.\n2. Click Network.\n3. Toggle Wi-Fi.", f"Steps: Open Settings. Click Network. {REST}"),
    ("list items with no end get a pause",
     "I found:\n- The config is missing\n- The key is wrong\n- The port is closed",
     f"I found: The config is missing. The key is wrong. {REST}"),
    ("only a list", "- Alpha\n- Beta\n- Gamma", f"Alpha. Beta. {REST}"),
    ("code is left out and the end says so", "```python\nprint('hi')\n```\nThat prints hi. More.",
     f"That prints hi. More. {REST}"),
    ("only code", "```python\nprint('hi')\n```", ALL),
    ("only a table", "| a | b |\n|---|---|\n| 1 | 2 |", ALL),
    ("a table row after a sentence", "Here it is.\n| a | b |\n| 1 | 2 |", f"Here it is. {REST}"),
    ("Hindi", "यह हो गया। दूसरा वाक्य। तीसरा।", f"यह हो गया। दूसरा वाक्य। {REST}"),
    ("Hindi list", "- पहला\n- दूसरा\n- तीसरा", f"पहला. दूसरा. {REST}"),
    ("nothing", "...", ""),
    ("empty", "", ""),
    ("only marks", "* * *\n---", ""),
]


@pytest.mark.parametrize("what, text, said", SPOKEN, ids=[case[0] for case in SPOKEN])
def test_what_is_said_of_an_answer(what, text, said):
    assert spoken(text) == said


def test_the_cap_is_five_hundred_characters_of_the_answer_and_says_so_beyond_it():
    exact = ("word " * 100).strip()[:499] + "."
    assert len(exact) == speech.MAX_CHARS and spoken(exact) == exact
    over = spoken(exact[:-1] + " end.")
    assert over.endswith(REST) and len(over) - len(REST) - 1 <= speech.MAX_CHARS
    assert over.removesuffix(" " + REST)[-1] != " " and "end" not in over


# ------------------------------------------------------------------ the engine
def keys(monkeypatch, *have):
    for var in ("DEEPGRAM_API_KEY", "SARVAM_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    for vendor in have:
        monkeypatch.setenv(f"{vendor.upper()}_API_KEY", "fake-key")
    return Config()


def test_the_engine_follows_the_language_and_the_keys_that_are_set(monkeypatch):
    for language in LANGUAGES:
        wanted = "deepgram" if language == "en" else "sarvam"
        for have in ((), ("deepgram",), ("sarvam",), ("deepgram", "sarvam")):
            engine = make_voice(keys(monkeypatch, *have), language)
            assert (engine is not None) == (wanted in have), (language, have)
            assert isinstance(engine, DeepgramTTS if wanted == "deepgram" else SarvamTTS) or engine is None
            assert bool(problem(language, wanted in have)) == (wanted not in have)


def test_the_row_says_what_is_missing():
    assert problem("en", False) == "Add a Deepgram key to hear answers in English."
    assert problem("hi-IN", False) == "Add a Sarvam key to hear answers in Hindi."
    assert problem("auto", False) == "Add a Sarvam key to hear answers in your language."
    assert problem("hi-IN", True) == ""


def test_urdu_has_no_voice_whatever_keys_are_set(monkeypatch):
    assert problem("ur-IN", True) == "There is no voice for Urdu yet."
    assert make_voice(keys(monkeypatch, "sarvam", "deepgram"), "ur-IN") is None


def test_every_language_the_app_offers_but_english_is_one_sarvam_has_a_voice_for():
    from do_it.linux.app.voice import LANGUAGES as CODES

    for language in LANGUAGES:
        code = CODES[language][1]
        assert language == "en" or code == "unknown" or code in speech.SARVAM_VOICES, language


@pytest.mark.parametrize("text, code", [
    ("Opened the folder", "en-IN"), ("फ़ोल्डर खुल गया", "hi-IN"), ("ફોલ્ડર ખુલી ગયું", "gu-IN"),
    ("திறந்தது", "ta-IN"), ("Opened फ़ोल्डर and a file", "en-IN"), ("Opened the file called திறந்தது", "en-IN"),
    ("फ़ोल्डर खुल गया and ok", "hi-IN"), ("123", "en-IN"), ("افتح الملف", None), ("افتح الملف now", None)])
def test_auto_detect_reads_the_script_most_of_the_letters_are_in(text, code):
    assert script_language(text) == code


PCM = bytes(range(10))


def server(handler):
    seen = []

    def route(request: httpx.Request):
        seen.append(request)
        return handler(request)

    return seen, httpx.MockTransport(route)


def test_deepgram_asks_for_raw_pcm_at_the_apps_rate_and_returns_it_chunk_by_chunk():
    seen, transport = server(lambda r: httpx.Response(200, content=iter([PCM[:4], PCM[4:]])))
    chunks = list(DeepgramTTS("fake-key", transport=transport).stream("Hello there."))
    (request,) = seen
    assert b"".join(chunks) == PCM
    assert request.url.path == "/v1/speak"
    assert dict(request.url.params) == {"model": "aura-2-thalia-en", "encoding": "linear16",
                                        "sample_rate": "24000", "container": "none"}
    assert request.headers["authorization"] == "Token fake-key"
    assert json.loads(request.content) == {"text": "Hello there."}


def test_sarvam_asks_for_raw_pcm_at_the_apps_rate_in_the_language():
    seen, transport = server(lambda r: httpx.Response(200, content=PCM))
    assert b"".join(SarvamTTS("fake-key", "hi-IN", transport=transport).stream("नमस्ते")) == PCM
    (request,) = seen
    assert request.url.path == "/text-to-speech/stream"
    assert request.headers["api-subscription-key"] == "fake-key"
    assert json.loads(request.content) == {
        "text": "नमस्ते", "language_code": "hi-IN", "model": "bulbul:v3", "speaker": "shubh",
        "output_audio_codec": "linear16", "speech_sample_rate": 24000}


def test_auto_detect_sends_the_answers_script_language_and_never_en_in_for_a_script_it_has_no_voice_for():
    seen, transport = server(lambda r: httpx.Response(200, content=PCM))
    voice = SarvamTTS("fake-key", "unknown", transport=transport)
    list(voice.stream("ફોલ્ડર ખુલી ગયું"))
    list(voice.stream(f"Opened it. {REST}"))
    list(voice.stream(f"फ़ोल्डर खुल गया. {REST}"))
    assert [json.loads(r.content)["language_code"] for r in seen] == ["gu-IN", "en-IN", "hi-IN"]
    with pytest.raises(speech.SpeechError, match="no voice for the language"):
        list(voice.stream("افتح الملف"))
    assert len(seen) == 3


@pytest.mark.parametrize("status, body, said", [
    (401, {"err_code": "INVALID_AUTH"}, "Deepgram rejected the API key: check DEEPGRAM_API_KEY"),
    (429, {}, "Deepgram rate limit reached: try again in a moment"),
    (413, {"err_msg": "text too long"}, "Deepgram HTTP 413: text too long")])
def test_a_deepgram_refusal_is_said_in_plain_words(status, body, said):
    _, transport = server(lambda r: httpx.Response(status, json=body))
    with pytest.raises(speech.SpeechError) as err:
        list(DeepgramTTS("fake-key", transport=transport).stream("Hi."))
    assert str(err.value) == said


def test_a_sarvam_refusal_is_said_in_plain_words():
    bad_key = {"error": {"code": "invalid_api_key_error", "message": "no", "request_id": "r"}}
    _, transport = server(lambda r: httpx.Response(403, json=bad_key))
    with pytest.raises(speech.SpeechError, match="Sarvam rejected the API key: check SARVAM_API_KEY"):
        list(SarvamTTS("fake-key", "en-IN", transport=transport).stream("Hi."))
    _, transport = server(lambda r: httpx.Response(400, json={"error": {"message": "speaker does not match"}}))
    with pytest.raises(speech.SpeechError, match="Sarvam HTTP 400: speaker does not match"):
        list(SarvamTTS("fake-key", "en-IN", transport=transport).stream("Hi."))


def test_a_refusal_with_a_page_for_a_body_shows_only_its_code():
    _, transport = server(lambda r: httpx.Response(502, text="<html>Bad gateway at 10.0.0.1</html>"))
    with pytest.raises(speech.SpeechError) as err:
        list(DeepgramTTS("fake-key", transport=transport).stream("Hi."))
    assert str(err.value) == "Deepgram HTTP 502"


def test_network_trouble_is_said_in_plain_words_without_the_systems_own_text(caplog):
    def down(request):
        raise httpx.ConnectError("[Errno -2] Name or service not known")

    def slow(request):
        raise httpx.ReadTimeout("slow")

    _, transport = server(down)
    with pytest.raises(speech.SpeechError) as err:
        list(DeepgramTTS("fake-key", transport=transport).stream("Hi."))
    assert str(err.value) == "could not reach Deepgram. Check your connection" and "Errno" not in str(err.value)
    _, transport = server(slow)
    with pytest.raises(speech.SpeechError, match="Deepgram did not answer within 10 s"):
        list(DeepgramTTS("fake-key", transport=transport).stream("Hi."))


def test_the_clients_are_closed_with_the_engine(monkeypatch):
    for engine in (DeepgramTTS("fake-key"), SarvamTTS("fake-key", "hi-IN")):
        engine.close()
        assert engine._client.is_closed


# ------------------------------------------------------------- the talker
class FakeSpeaker:
    """What Talker needs of the Speaker: turns that a stop ends, and the audio that was accepted."""

    def __init__(self):
        self.round, self.stops, self.played, self.clock = 0, 0, [], lambda: 0.0
        self.play_ends_at = float("-inf")
        self.lock = threading.Lock()

    def begin(self, since=None):
        with self.lock:
            if since is not None and since != self.stops:
                return None
            self.round += 1
            return self.round

    def stop(self):
        with self.lock:
            self.round += 1
            self.stops += 1
            self.played.append("stop")

    def play(self, pcm, turn=None):
        with self.lock:
            if turn != self.round:
                return False
            self.played.append(pcm)
            return True


def engine_of(stream):
    return SimpleNamespace(stream=stream, close=lambda: None)


def talker(stream, speaker=None):
    notices = []
    return Talker(engine_of(stream), speaker or FakeSpeaker(), notices.append), notices


def test_the_answer_is_cut_to_what_is_said_and_streamed_in_order():
    asked = []

    def stream(text):
        asked.append(text)
        yield b"ab"
        yield b"cd"

    t, notices = talker(stream)
    t.say("**One.** Two. Three.")
    assert wait_for(lambda: t.speaker.played == [b"ab", b"cd"])
    assert asked == [f"One. Two. {REST}"] and notices == []


def test_a_chunk_that_ends_inside_a_sample_is_completed_by_the_next():
    def stream(text):
        yield b"abc"
        yield b"defg"
        yield b"h"

    t, _ = talker(stream)
    t.say("Hi.")
    assert wait_for(lambda: t.speaker.played == [b"ab", b"cdef", b"gh"])


def test_nothing_is_asked_of_the_engine_when_there_is_nothing_to_say():
    t, _ = talker(lambda text: pytest.fail("asked"))
    t.say("...")
    assert t.speaker.played == []


def test_a_stop_after_the_text_was_made_means_it_is_never_said_but_one_before_it_is_nothing():
    said = []

    def stream(text):
        said.append(text)
        yield b"ab"

    t, _ = talker(stream)
    since = t.speaker.stops
    t.speaker.stop()
    t.say("Opened.", since)
    time.sleep(0.05)
    assert said == [] and t.speaker.played == ["stop"]
    t.say("Opened.", t.speaker.stops)
    assert wait_for(lambda: said == ["Opened."])


def test_a_stop_stops_pulling_audio_and_never_waits_for_a_stalled_request():
    stalled, release = threading.Event(), threading.Event()
    pulled, closed = [], threading.Event()

    def stream(text):
        try:
            while True:
                pulled.append(1)
                yield b"ab"
                if len(pulled) == 2:
                    stalled.set()
                    release.wait(5)
        finally:
            closed.set()

    t, notices = talker(stream)
    t.say("Hi.")
    assert stalled.wait(3)
    t0 = time.monotonic()
    t.speaker.stop()
    assert time.monotonic() - t0 < 0.1
    assert not t.speaking()
    at_stop = len(pulled)
    release.set()
    assert closed.wait(3), "the request was closed"
    assert len(pulled) <= at_stop + 1, "at most the chunk that was already on its way"
    assert t.speaker.played.count(b"ab") == 2 and notices == []


def test_a_new_answer_replaces_the_one_being_said_and_the_old_thread_does_not_end_the_new_turn():
    release_old, release_new = threading.Event(), threading.Event()

    def stream(text):
        yield text.encode()[:2]
        (release_old if text.startswith("Aa") else release_new).wait(5)
        yield b"zz"

    t, _ = talker(stream)
    t.say("Aa.")
    assert wait_for(lambda: b"Aa" in t.speaker.played)
    t.say("Bb.")
    assert wait_for(lambda: b"Bb" in t.speaker.played)
    release_old.set()
    time.sleep(0.1)
    assert t.speaking(), "the old answer ending leaves the new one speaking"
    assert t.speaker.played.count(b"zz") == 0
    release_new.set()
    assert wait_for(lambda: t._turn is None)
    assert t.speaker.played.count(b"zz") == 1, "only the new answer's rest was said"


def test_a_failure_gives_one_plain_notice_and_a_cut_off_one_gives_none():
    def broken(text):
        yield b"ab"
        raise speech.SpeechError("Deepgram rate limit reached: try again in a moment")

    t, notices = talker(broken)
    t.say("Hi.")
    assert wait_for(lambda: notices)
    assert notices == ["Could not read this answer aloud: Deepgram rate limit reached: try again in a moment"]

    gate = threading.Event()

    def late(text):
        gate.wait(5)
        raise speech.SpeechError("boom")
        yield

    t, notices = talker(late)
    t.say("Hi.")
    t.speaker.stop()
    gate.set()
    assert wait_for(lambda: t._turn is None)
    assert notices == []


def test_an_error_that_is_not_in_plain_words_is_logged_and_not_shown(caplog):
    def broken(text):
        raise OSError("[Errno -2] Name or service not known")
        yield

    t, notices = talker(broken)
    with caplog.at_level("WARNING"):
        t.say("Hi.")
        assert wait_for(lambda: notices)
    assert notices == ["Could not read this answer aloud."]
    assert "Errno -2" in caplog.text


def test_the_talker_is_speaking_from_the_request_until_the_audio_has_played():
    gate = threading.Event()

    def stream(text):
        gate.wait(5)
        yield b"ab"

    t, _ = talker(stream)
    assert not t.speaking()
    t.say("Hi.")
    assert t.speaking(), "asked, nothing heard yet"
    gate.set()
    assert wait_for(lambda: t._turn is None)
    assert not t.speaking()
    t.speaker.play_ends_at = 10.0
    assert t.speaking(), "audio still queued"
