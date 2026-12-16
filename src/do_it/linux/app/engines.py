"""Which speech engine the app will use, and why, so the settings window can say it. No GTK here.

This mirrors voice.make_transcriber and voice.make_hearing, which pick the engine when the mic is built: Sarvam, then
Deepgram, each only when its key is set and it takes the language, else Whisper on this computer. Live mode sends
the audio to Gemini, so it uses none of them. A test runs both over every case.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .state import LANGUAGES

SARVAM, DEEPGRAM, WHISPER = "Sarvam", "Deepgram", "Whisper"
LOCAL_MODELS = ("tiny.en", "base.en", "small.en", "medium.en", "tiny", "base", "small", "medium", "large-v3")


@dataclass(frozen=True)
class Engine:
    name: str
    why: str
    local: bool = False


def speech_engine(mode: str, language: str, local_model: str, always_listening: bool,
                  key_set: Callable[[str], bool]) -> Engine:
    """`key_set("sarvam")`: whether that service's key is set. Nothing here reads a key."""
    from .voice import LANGUAGES as CODES, LOCAL_MULTILINGUAL

    if mode == "live":
        return Engine("Gemini Live", "It hears you directly, so no separate speech engine is used.")
    _, sarvam, deepgram, whisper = CODES.get(language, CODES["en"])
    spoken = "language detection" if language == "auto" else LANGUAGES.get(language, "English")
    if always_listening and deepgram and key_set("deepgram"):
        return Engine(f"{DEEPGRAM}, streaming", "Its key is set. It hears you as you speak, so the words are ready "
                                                "when you stop.")
    for name, code in ((SARVAM, sarvam), (DEEPGRAM, deepgram)):
        if code and key_set(name.lower()):
            return Engine(name, f"Its key is set and it handles {spoken}.")
    if not key_set("sarvam") and not key_set("deepgram"):
        why = "No Sarvam or Deepgram key is set, so your voice is understood on this computer."
    else:
        why = f"The keys that are set do not handle {spoken}, so your voice is understood on this computer."
    model = local_model or "base.en"
    if whisper != "en" and model.endswith(".en"):
        why += f" {model} hears English only, so it uses {LOCAL_MULTILINGUAL}."
        model = LOCAL_MULTILINGUAL
    return Engine(f"{WHISPER} ({model})", why, local=True)
