"""Spoken answers: what is worth saying aloud, which engine says it, and the thread that streams it to the Speaker.

Deepgram's text-to-speech says English and Sarvam's says the Indian languages, picked from the `speech_language`
setting and the keys that are set, as voice.make_transcriber picks the listening engine. The audio streams in as it is
made and goes to the Speaker, so sound starts before the whole answer exists. The text said is sent to that service.
No GTK here.
"""
from __future__ import annotations

import collections
import logging
import re
import shutil
import threading
import unicodedata
from typing import Callable, Iterator

import httpx

from ...config import Config
from . import AUDIO_RATE
from .state import APP_NAME, LANGUAGES as NAMES
from .voice import LANGUAGES, SENTENCE_END, TIMEOUT_S, _json

log = logging.getLogger(__name__)

SPEAK_ABOUT = f"{APP_NAME} reads its answers aloud"
SENTENCES = 2
MAX_CHARS = 500
REST = "The rest is in the window."
ALL = "The answer is in the window."
NO_PLAYER = "Install pipewire (pw-play) or pulseaudio-utils (pacat) to hear answers."
TIMEOUT = httpx.Timeout(TIMEOUT_S)
# The languages Sarvam's text-to-speech documents. Urdu is not one of them.
SARVAM_VOICES = {"bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN", "mr-IN", "od-IN", "pa-IN", "ta-IN", "te-IN"}
LETTERS = {"LATIN": "en-IN", "DEVANAGARI": "hi-IN", "BENGALI": "bn-IN", "GURMUKHI": "pa-IN", "GUJARATI": "gu-IN",
           "ORIYA": "od-IN", "TAMIL": "ta-IN", "TELUGU": "te-IN", "KANNADA": "kn-IN", "MALAYALAM": "ml-IN"}

ENDS = SENTENCE_END + ":;"
ABBREVIATIONS = {"dr", "mr", "mrs", "ms", "prof", "st", "vs", "e.g", "i.e", "etc"}
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_TABLE = re.compile(r"^\s*(?:\||:?-{3,}:?\s*\|)")
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MARKER = re.compile(r"^\s*(?:(?:[-*+]|\d{1,3}[.)])\s+|#{1,6}\s+|>\s?)+")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://[^\s<>)\]]*[^\s<>)\].,;:!?]")
_PATH = re.compile(r"(?<![\w/.~-])(?:~|\.{1,2})?/(?:[\w.@+-]+/)*([\w.@+-]*[\w@+-])")
_TAG = re.compile(r"</?[A-Za-z][^>]*>|<!--.*?-->")
_EMPHASIS = re.compile(r"(?<![\w*_~])(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1(?![\w*_~])")
_BREAK = re.compile(rf"([{SENTENCE_END}]+)[\"')\]]*\s+(?=\S)")


def _plain(line: str) -> str:
    line = _LINK.sub(r"\1", _IMAGE.sub("", line))
    line = _PATH.sub(r"\1", _URL.sub("a link", line))
    return _EMPHASIS.sub(r"\2", _TAG.sub("", line)).replace("`", "").strip()


def _sentences(text: str) -> list[str]:
    out, start = [], 0
    for m in _BREAK.finditer(text):
        word = text[start : m.start()].split()[-1:] or [""]
        if text[m.end()].islower() or m.group(1)[0] == "." and (word[0].lower() in ABBREVIATIONS or word[0].isdigit()):
            continue
        out.append(text[start : m.end()].strip())
        start = m.end()
    return out + [text[start:]]


def spoken(text: str) -> str:
    """What is read aloud of an answer: its first two sentences as plain words. Code and tables are left out, and
    saying so ends it. "" when there is nothing to say."""
    without = _FENCE.sub("", text)
    left_out = without != text
    lines = []
    for raw in without.splitlines():
        if _RULE.match(raw):
            continue
        if _TABLE.match(raw):
            left_out = True
            continue
        line = _plain(_MARKER.sub("", raw))
        if any(c.isalnum() for c in line):
            lines.append(line + "." if _MARKER.match(raw) and line[-1] not in ENDS else line)
    sentences = _sentences(" ".join(lines))
    body = " ".join(sentences[:SENTENCES]).strip()
    left_out = left_out or len(sentences) > SENTENCES
    if len(body) > MAX_CHARS:
        body, left_out = body[:MAX_CHARS].rsplit(" ", 1)[0], True
    if not any(c.isalnum() for c in body):
        return ALL if left_out else ""
    return f"{body} {REST}" if left_out else body


def vendor_for(language: str) -> str:
    """Deepgram for English, else Sarvam: the languages the speech table gives no Sarvam code are English's."""
    return "sarvam" if LANGUAGES.get(language, LANGUAGES["en"])[1] else "deepgram"


def problem(language: str, has_key: bool) -> str:
    """Why answers cannot be spoken in `language`, in the words the settings row shows. "" when they can."""
    vendor = vendor_for(language)
    name = "your language" if language == "auto" else NAMES.get(language) or LANGUAGES.get(language, ("English",))[0]
    code = LANGUAGES.get(language, LANGUAGES["en"])[1]
    if vendor == "sarvam" and code != "unknown" and code not in SARVAM_VOICES:
        return f"There is no voice for {name} yet."
    return "" if has_key else f"Add a {vendor.capitalize()} key to hear answers in {name}."


def has_player() -> bool:
    from .ui import PLAYERS  # the Speaker's own list

    return any(shutil.which(tool) for tool in PLAYERS)


def script_language(text: str) -> str | None:
    """The Sarvam code for the script most of the letters in `text` are written in, English for Latin (and for no
    letters). None when that script has no voice, such as Urdu's."""
    scripts = collections.Counter(unicodedata.name(c, "?").split()[0] for c in text if c.isalpha())
    return LETTERS.get(scripts.most_common(1)[0][0]) if scripts else "en-IN"


class SpeechError(RuntimeError):
    """A failure in plain words, safe to show the user."""


def _failed(service: str, env: str, resp: httpx.Response) -> SpeechError:
    body = _json(resp)
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    if resp.status_code == 401 or error.get("code") == "invalid_api_key_error":
        return SpeechError(f"{service} rejected the API key: check {env}")
    if resp.status_code == 429:
        return SpeechError(f"{service} rate limit reached: try again in a moment")
    detail = body.get("err_msg") or error.get("message")
    return SpeechError(f"{service} HTTP {resp.status_code}" + (f": {str(detail)[:200]}" if detail else ""))


def _stream(client: httpx.Client, service: str, env: str, url: str, **kwargs) -> Iterator[bytes]:
    try:
        with client.stream("POST", url, **kwargs) as resp:
            if resp.status_code >= 400:
                resp.read()
                raise _failed(service, env, resp)
            yield from resp.iter_bytes()
    except httpx.TimeoutException as e:
        raise SpeechError(f"{service} did not answer within {TIMEOUT_S:g} s") from e
    except httpx.HTTPError as e:
        log.warning("could not reach %s: %s", service, e)
        raise SpeechError(f"could not reach {service}. Check your connection") from e


class DeepgramTTS:
    """Deepgram's /v1/speak (Aura 2): raw mono PCM16 at AUDIO_RATE, streamed."""

    URL = "https://api.deepgram.com/v1/speak"

    def __init__(self, api_key: str, model: str = "aura-2-thalia-en", url: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.model, self.url = model, url or self.URL
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT, headers={"Authorization": f"Token {api_key}"})

    def stream(self, text: str) -> Iterator[bytes]:
        params = {"model": self.model, "encoding": "linear16", "sample_rate": AUDIO_RATE, "container": "none"}
        return _stream(self._client, "Deepgram", "DEEPGRAM_API_KEY", self.url, params=params, json={"text": text})

    def close(self) -> None:
        self._client.close()


class SarvamTTS:
    """Sarvam's /text-to-speech/stream (Bulbul): raw mono PCM16 at AUDIO_RATE, streamed. It takes no "detect":
    for the language "unknown" the answer's own script says which voice reads it."""

    URL = "https://api.sarvam.ai/text-to-speech/stream"
    MODEL, SPEAKER = "bulbul:v3", "shubh"

    def __init__(self, api_key: str, language: str, url: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.language, self.url = language, url or self.URL
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT, headers={"api-subscription-key": api_key})

    def stream(self, text: str) -> Iterator[bytes]:
        language = script_language(text.removesuffix(REST)) if self.language == "unknown" else self.language
        if language is None:
            raise SpeechError("Sarvam has no voice for the language of this answer")
        body = {"text": text, "language_code": language, "model": self.MODEL, "speaker": self.SPEAKER,
                "output_audio_codec": "linear16", "speech_sample_rate": AUDIO_RATE}
        return _stream(self._client, "Sarvam", "SARVAM_API_KEY", self.url, json=body)

    def close(self) -> None:
        self._client.close()


def make_voice(cfg: Config, language: str) -> DeepgramTTS | SarvamTTS | None:
    """The engine for `language` (a speech_language setting): `stream(text)` gives PCM chunks. None when it has no
    voice for the language or its key is not set."""
    key = cfg.api_key(vendor_for(language))
    if problem(language, bool(key)):
        return None
    if vendor_for(language) == "deepgram":
        return DeepgramTTS(key)
    return SarvamTTS(key, LANGUAGES[language][1])


class Talker:
    """Says one text at a time through the Speaker. say() returns at once: a thread makes the request and passes the
    audio on as it arrives. A stop is the Speaker's (see Speaker.begin): it silences what is playing and makes the
    thread's next chunk a refusal, so the thread ends and a stalled request waits for no one."""

    def __init__(self, engine, speaker, on_notice: Callable[[str], None]):
        self.engine, self.speaker, self.on_notice = engine, speaker, on_notice
        self._lock = threading.Lock()
        self._turn: int | None = None  # the turn whose audio has not all arrived yet

    def say(self, text: str, since: int | None = None) -> None:
        """Read `text`. Nothing is said if a stop came after `since` (the Speaker's stops when the text was made)."""
        text = spoken(text)
        if not text:
            return
        with self._lock:
            turn = self.speaker.begin(since)
            if turn is None:
                return
            self._turn = turn
        threading.Thread(target=self._run, args=(text, turn), name="do-it-talker", daemon=True).start()

    def speaking(self) -> bool:
        """Audio is coming, or still playing."""
        return self._turn == self.speaker.round or self.speaker.clock() < self.speaker.play_ends_at

    def close(self) -> None:
        self.engine.close()

    def _run(self, text: str, turn: int) -> None:
        carry = b""  # a chunk may end inside a sample
        try:
            for chunk in self.engine.stream(text):
                data = carry + chunk
                whole = len(data) // 2 * 2
                chunk, carry = data[:whole], data[whole:]
                if chunk and not self.speaker.play(chunk, turn):
                    return
        except Exception as exc:
            if turn == self.speaker.round:  # a failure of speech that was already cut off is nobody's news
                if not isinstance(exc, SpeechError):
                    log.warning("could not speak the answer", exc_info=True)
                self.on_notice("Could not read this answer aloud" + (f": {exc}" if isinstance(exc, SpeechError) else "."))
        finally:
            with self._lock:
                if self._turn == turn:
                    self._turn = None
