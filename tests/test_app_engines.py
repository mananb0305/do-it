"""The settings window says which speech engine is in use; voice.py picks it. They must agree in every case."""
import itertools

import pytest

from do_it.config import Config
from do_it.linux.app.engines import speech_engine

try:
    from do_it.linux.app import voice
except ImportError:  # pragma: no cover
    voice = None
pytestmark = pytest.mark.skipif(voice is None, reason="voice needs its dependencies")

LANGUAGES = ["en", "auto", "hi-IN", "gu-IN", "mr-IN", "ta-IN", "pa-IN"]
CLASS_OF = {"Sarvam": voice.SarvamSTT if voice else None, "Deepgram": voice.DeepgramSTT if voice else None,
            "Whisper": voice.LocalSTT if voice else None}


@pytest.mark.parametrize("language, sarvam, deepgram, always", list(itertools.product(
    LANGUAGES, (False, True), (False, True), (False, True))))
def test_the_engine_shown_is_the_engine_voice_builds(monkeypatch, language, sarvam, deepgram, always):
    for var, on in (("SARVAM_API_KEY", sarvam), ("DEEPGRAM_API_KEY", deepgram)):
        monkeypatch.delenv(var, raising=False)
        if on:
            monkeypatch.setenv(var, "not-a-key")
    cfg = Config()
    shown = speech_engine("claude", language, "base.en", always, lambda vendor: bool(cfg.api_key_source(vendor)))
    if always:
        hearing = voice.make_hearing("base.en", cfg=cfg, language=language)
        built = type(hearing.stream).__name__ if hearing.stream else type(hearing.transcribe.__self__).__name__
        hearing.close()
        expected = "DeepgramLive" if shown.name.startswith("Deepgram, streaming") else CLASS_OF[shown.name.split()[0]].__name__
    else:
        built = type(voice.make_transcriber("base.en", cfg=cfg, language=language).__self__).__name__
        expected = CLASS_OF[shown.name.split()[0]].__name__
    assert built == expected
    assert shown.local == (built == "LocalSTT")


def test_a_local_model_that_hears_only_english_is_swapped_for_the_multilingual_one_and_the_reason_says_so():
    shown = speech_engine("claude", "hi-IN", "base.en", False, lambda vendor: False)
    assert shown.name == "Whisper (small)" and "base.en hears English only" in shown.why
    assert speech_engine("claude", "en", "base.en", False, lambda vendor: False).name == "Whisper (base.en)"


def test_live_mode_uses_no_speech_engine_of_ours():
    shown = speech_engine("live", "hi-IN", "base.en", True, lambda vendor: True)
    assert shown.name == "Gemini Live" and not shown.local
