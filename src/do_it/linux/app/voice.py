"""Voice for the Linux app: microphone capture, speech-to-text, push-to-talk, hands-free listening and
Live mode's mic.

The mic is read from `pw-record` (or `parec`) as a subprocess. Push-to-talk transcribes the clip on release.
Hands-free listening (Hearing) keeps the mic open and cuts it into utterances by voice activity; with a
Deepgram key the speech is streamed while it is spoken. Transcription goes to Sarvam (Indian languages) or
Deepgram when their key is set, else runs offline with faster-whisper; see make_transcriber.
"""
from __future__ import annotations

import array
import collections
import concurrent.futures
import contextlib
import json
import logging
import math
import queue
import shutil
import socket
import subprocess
import threading
import time
from typing import Callable
from urllib.parse import urlencode

import httpx
import numpy as np
from websockets.exceptions import ConnectionClosed

from ...audio.sources import resample
from ...audio.stt import pcm_to_wav
from ...config import Config, load_config
from ...audio.vad import EnergyVAD, rms_dbfs
from . import AUDIO_RATE, Ear, Failed, Heard, Said, listening

log = logging.getLogger(__name__)

CHUNK_BYTES = AUDIO_RATE * 2 * 50 // 1000  # 50 ms of mono PCM16
MIN_CLIP_S = 0.3
SPEECH_DB = -45.0  # same absolute floor the VAD uses for speech
WHISPER_RATE = 16000
MODEL_NOTICE = "downloading the {} speech model once"
TIMEOUT_S = 10.0
# A realtime model ends the user's turn only after hearing silence, not when the audio stops.
RELEASE_SILENCE = bytes(AUDIO_RATE * 2)
# Hands-free: how long a silence closes an utterance. SHORT closes one whose transcript is a finished
# sentence. A clause that stops short of an ending waits until LONG, in case the sentence goes on.
# scripts/voice_latency.py --pauses measures SHORT against real speech: the longest silence inside a phrase.
SHORT_SILENCE_MS = 400
LONG_SILENCE_MS = 900
# A transcript so far that is a whole command ("scroll down", "stop": listening.ending) closes at this fraction of
# SHORT: 300 ms of 400. Only a streamed utterance, or one whose early clip is back, has words that soon.
QUICK_AT = 3 / 4
MIN_VOICED_S = 0.2  # less speech than this in an utterance is a click or a cough, not words
# While a `when heard` order runs, a pause this long ends a piece of speech, so each word is asked for as soon as it
# is said. Unchecked with a real voice: the pause inside "left" or "right" may be longer, which splits the word.
HEARD_FINALIZE_MS = 100
# The words of an utterance are asked for this far into the silence that may end it, so they are back by the time it
# does. A stream's Finalize costs nothing when the speaker goes on; a clip sent early is a wasted request then, so it
# waits longer. Both are fractions of the short silence: 150 ms and 250 ms of 400.
FINALIZE_AT = 3 / 8
EARLY_CLIP_AT = 5 / 8
PARTIAL_EVERY_S = 1 / 15  # what the user is saying reaches the island at most this often
SENTENCE_END = ".?!…।॥"  # what the speech engines end a finished sentence with

# Both write raw mono PCM16 LE at 24 kHz to stdout.
RECORDERS = {
    "pw-record": ["--rate", str(AUDIO_RATE), "--channels", "1", "--format", "s16",
                  "--latency", "50ms", "--raw", "-"],
    "parec": ["--raw", f"--rate={AUDIO_RATE}", "--channels=1", "--format=s16le",
              "--latency-msec=50"],
}


class MicError(RuntimeError):
    pass


class DCBlock:
    """Takes out the constant offset some mics add to every sample: the built-in one on an AMD laptop sits near +7030,
    which the voice detector would hear as loud sound. A one-pole high-pass, y[n] = x[n] - x[n-1] + R*y[n-1], cuts
    below about 20 Hz at 24 kHz. It starts from the first chunk's mean, so the offset is gone from the first sample."""

    R = 0.995
    BLOCK = 4096  # R**-BLOCK stays far inside a float

    def __init__(self) -> None:
        self._x: float | None = None
        self._y = 0.0

    def __call__(self, pcm: bytes) -> bytes:
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
        if not len(x):
            return pcm
        if self._x is None:
            self._x = x.mean()
        y = np.empty_like(x)
        for i in range(0, len(x), self.BLOCK):
            part = x[i : i + self.BLOCK]
            gain = self.R ** np.arange(1, len(part) + 1)
            y[i : i + len(part)] = gain * (self._y + np.cumsum(np.diff(part, prepend=self._x) / gain))
            self._x, self._y = part[-1], y[i + len(part) - 1]
        return np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes()


class Mic:
    """Records the default microphone, handing `on_audio` ~50 ms chunks on a reader thread.
    A recorder that dies by itself sets `failure` and calls `on_end`, from that thread."""

    def __init__(self, on_audio: Callable[[bytes], None], on_end: Callable[[], None] = lambda: None):
        self.on_audio, self.on_end = on_audio, on_end
        self.failure: str | None = None
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._proc:
            return
        tool = next((t for t in RECORDERS if shutil.which(t)), None)
        if tool is None:
            raise MicError("no recorder found: install pipewire (pw-record) or pulseaudio-utils (parec)")
        self.failure = None
        try:
            self._proc = subprocess.Popen(
                [tool, *RECORDERS[tool]],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
        except OSError as e:
            raise MicError(f"could not start {tool}: {e}") from e
        self._thread = threading.Thread(target=self._read, args=(self._proc, DCBlock()), daemon=True)
        self._thread.start()

    def _read(self, proc: subprocess.Popen, clean: DCBlock) -> None:
        # A buffered read(n) blocks until n bytes, so chunks stay sample-aligned.
        while chunk := proc.stdout.read(CHUNK_BYTES):
            self.on_audio(clean(chunk[: len(chunk) // 2 * 2]))
        if proc is self._proc:
            self.failure = f"the microphone recorder exited with code {proc.wait()}"
            self.on_end()

    def stop(self) -> None:
        """End the recording and reap the recorder. Blocks for up to about a second."""
        proc, thread = self._proc, self._thread
        self._proc = self._thread = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        thread.join(timeout=2)
        proc.stdout.close()


class MicMeter:
    """How loud the voice is, 0 to 1, from the chunks the mic delivers: up at once, down by a quarter a chunk. It reads
    every sixth sample, after the listener has the chunk, so the audio waits for nothing."""

    FLOOR_DB, CEIL_DB, FALL = -58.0, -16.0, 0.75
    STRIDE = 6

    def __init__(self) -> None:
        self.level = 0.0
        self.on_level: Callable[[float], None] = lambda level: None  # every new level, on the mic's thread

    def feed(self, pcm: bytes) -> None:
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) // 2 * 2])
        picked = samples[:: self.STRIDE]
        if not picked:
            return
        mean = sum(x * x for x in picked) / len(picked)
        db = 20 * math.log10(math.sqrt(mean) / 32768.0) if mean > 0 else -120.0
        now = min(1.0, max(0.0, (db - self.FLOOR_DB) / (self.CEIL_DB - self.FLOOR_DB)))
        self.level = now if now >= self.level else max(now, self.level * self.FALL)
        if self.level < 0.005:
            self.level = 0.0
        self.on_level(self.level)

    def wrap(self, factory):
        """A mic factory that measures what the mics it makes deliver."""
        def make(on_audio, *args, **kwargs):
            def chunk(pcm: bytes) -> None:
                on_audio(pcm)
                self.feed(pcm)

            return factory(chunk, *args, **kwargs)

        return make


class LocalSTT:
    """Offline transcription with faster-whisper on CPU. The model loads on first use."""

    early = False  # Hearing sends it no clip early: a wasted run on the CPU would slow the one that counts

    def __init__(self, model: str = "base.en", on_notice: Callable[[str], None] = lambda text: None,
                 model_factory: Callable[..., object] | None = None, language: str | None = None):
        self.model = model
        self.language = language  # a whisper code ("hi"); None detects it
        self.on_notice = on_notice
        self._factory = model_factory or _whisper_model
        self._loaded = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._loaded is None:
                try:
                    self._loaded = self._factory(self.model, local_files_only=True)
                except ImportError:
                    raise
                except Exception:
                    self.on_notice(MODEL_NOTICE.format(self.model))
                    try:
                        self._loaded = self._factory(self.model, local_files_only=False)
                    except ImportError:
                        raise
                    except Exception as e:
                        raise RuntimeError(
                            f"could not load the speech model {self.model!r} "
                            f"(the first use needs internet to download it): {e}"
                        ) from e
            return self._loaded

    def warm(self) -> None:
        """Load the model now, so the first transcription does not wait for it. A failure is the transcription's to
        report: nobody has asked for words yet."""
        try:
            self._load()
        except Exception:
            pass

    def transcribe(self, pcm: bytes) -> str:
        """Text for mono PCM16 at AUDIO_RATE."""
        import numpy as np

        model = self._load()
        audio = np.frombuffer(resample(pcm, AUDIO_RATE, WHISPER_RATE), dtype=np.int16)
        language = "en" if self.model.endswith(".en") else self.language
        segments, _ = model.transcribe(audio.astype(np.float32) / 32768.0, language=language, beam_size=1)
        return " ".join(s.text.strip() for s in segments).strip()


def _whisper_model(name: str, local_files_only: bool):
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise ImportError("local speech-to-text needs faster-whisper: pip install 'do-it[voice-local]'") from e
    return WhisperModel(name, device="cpu", compute_type="int8", local_files_only=local_files_only)


def _post(client: httpx.Client, service: str, url: str, **kwargs) -> httpx.Response:
    """POST, with network trouble and rate limits as plain-words errors. Other HTTP errors are the caller's."""
    try:
        resp = client.post(url, **kwargs)
    except httpx.TimeoutException as e:
        raise RuntimeError(f"{service} did not answer within {TIMEOUT_S:g} s") from e
    except httpx.HTTPError as e:
        raise RuntimeError(f"could not reach {service}: {e}") from e
    if resp.status_code == 429:
        raise RuntimeError(f"{service} rate limit reached: try again in a moment")
    return resp


def _json(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class DeepgramSTT:
    """Transcription with one prerecorded request to Deepgram's /v1/listen."""

    URL = "https://api.deepgram.com/v1/listen"

    def __init__(self, api_key: str, language: str = "en", model: str = "nova-3",
                 transport: httpx.BaseTransport | None = None):
        self.language, self.model = language, model
        # One client for the app's life, so each clip reuses the TLS connection.
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT_S,
                                    headers={"Authorization": f"Token {api_key}"})

    def transcribe(self, pcm: bytes) -> str:
        """Text for mono PCM16 at AUDIO_RATE."""
        resp = _post(self._client, "Deepgram", self.URL,
                     params={"model": self.model, "smart_format": "true", "language": self.language},
                     headers={"Content-Type": "audio/wav"}, content=pcm_to_wav(pcm, AUDIO_RATE))
        if resp.status_code == 401:
            raise RuntimeError("Deepgram rejected the API key: check DEEPGRAM_API_KEY")
        if resp.status_code >= 400:
            detail = _json(resp).get("err_msg") or resp.text
            raise RuntimeError(f"Deepgram HTTP {resp.status_code}: {detail[:200]}")
        return resp.json()["results"]["channels"][0]["alternatives"][0]["transcript"].strip()


class SarvamSTT:
    """Transcription with Sarvam AI's speech-to-text REST API (saaras:v4: 22 Indian languages and English)."""

    URL = "https://api.sarvam.ai/speech-to-text"
    MODEL = "saaras:v4"
    RATE = 16000  # the rate Sarvam's models work best at
    MAX_CLIP_S = 29  # the REST API takes clips under 30 s, so a longer one goes in parts

    def __init__(self, api_key: str, language: str = "unknown", transport: httpx.BaseTransport | None = None):
        self.language = language  # a Sarvam code ("hi-IN"); "unknown" detects it
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT_S,
                                    headers={"api-subscription-key": api_key})

    def transcribe(self, pcm: bytes) -> str:
        """Text for mono PCM16 at AUDIO_RATE."""
        pcm = resample(pcm, AUDIO_RATE, self.RATE)
        step = self.RATE * 2 * self.MAX_CLIP_S
        return " ".join(filter(None, (self._part(pcm[i : i + step]) for i in range(0, len(pcm), step))))

    def _part(self, pcm: bytes) -> str:
        resp = _post(self._client, "Sarvam", self.URL,
                     data={"model": self.MODEL, "language_code": self.language},
                     files={"file": ("clip.wav", pcm_to_wav(pcm, self.RATE), "audio/wav")})
        if resp.status_code >= 400:
            error = _json(resp).get("error")
            error = error if isinstance(error, dict) else {}
            if error.get("code") == "invalid_api_key_error":
                raise RuntimeError("Sarvam rejected the API key: check SARVAM_API_KEY")
            raise RuntimeError(f"Sarvam HTTP {resp.status_code}: {(error.get('message') or resp.text)[:200]}")
        return resp.json()["transcript"].strip()


# The `language` setting -> (name, Sarvam code, Deepgram nova-3 code, whisper code). None: that engine does
# not take the language. English is Deepgram's or whisper's; "auto" lets the engine detect the language.
LANGUAGES: dict[str, tuple[str, str | None, str | None, str | None]] = {
    "en": ("English", None, "en", "en"),
    "auto": ("Detect (Indian languages and English)", "unknown", "multi", None),
    "en-IN": ("English (India)", "en-IN", "en-IN", "en"),
    "hi-IN": ("Hindi", "hi-IN", "hi", "hi"),
    "bn-IN": ("Bengali", "bn-IN", "bn", "bn"),
    "gu-IN": ("Gujarati", "gu-IN", "gu", "gu"),
    "kn-IN": ("Kannada", "kn-IN", "kn", "kn"),
    "ml-IN": ("Malayalam", "ml-IN", "ml", "ml"),
    "mr-IN": ("Marathi", "mr-IN", "mr", "mr"),
    "or-IN": ("Odia", "od-IN", None, None),
    "pa-IN": ("Punjabi", "pa-IN", "pa", "pa"),
    "ta-IN": ("Tamil", "ta-IN", "ta", "ta"),
    "te-IN": ("Telugu", "te-IN", "te", "te"),
    "ur-IN": ("Urdu", "ur-IN", "ur", "ur"),
}
LOCAL_MULTILINGUAL = "small"  # base is too weak for Indian languages


def make_transcriber(local_model: str, on_notice: Callable[[str], None] = lambda text: None,
                     cfg: Config | None = None, language: str = "en") -> Callable[[bytes], str]:
    """The first engine that takes `language` (a LANGUAGES key) and has a key: Sarvam, then
    Deepgram. Else offline faster-whisper, on a multilingual model for anything but English."""
    cfg = cfg or load_config()
    _, sarvam, deepgram, whisper = LANGUAGES.get(language, LANGUAGES["en"])
    for vendor, code, engine in (("sarvam", sarvam, SarvamSTT), ("deepgram", deepgram, DeepgramSTT)):
        if code and (key := cfg.api_key(vendor)):
            return engine(key, code).transcribe
    if whisper != "en" and local_model.endswith(".en"):
        local_model = LOCAL_MULTILINGUAL
    return LocalSTT(local_model, on_notice=on_notice, language=whisper).transcribe


def engine_name(transcribe: Callable[[bytes], str]) -> str:
    """Whose habits to drop junk words by (listening.junk): "deepgram", "sarvam", else "whisper"."""
    owner = getattr(transcribe, "__self__", None)
    return {DeepgramSTT: "deepgram", SarvamSTT: "sarvam"}.get(type(owner), "whisper")


def _is_silent(pcm: bytes) -> bool:
    step = CHUNK_BYTES
    return all(rms_dbfs(pcm[i : i + step]) < SPEECH_DB for i in range(0, len(pcm), step))


MicFactory = Callable[[Callable[[bytes], None], Callable[[], None]], Mic]


class MicVoice:
    """The mic for the app: start() opens it, stop() closes it and works out what was heard on
    a worker thread. Both return at once, so the GTK main thread can make them. Every start
    ends in exactly one on_heard: Failed when the mic cannot start or the recorder died, else
    what the subclass heard."""

    continuous = False

    def __init__(self, mic_factory: MicFactory = Mic):
        self._mic_factory = mic_factory
        self._lock = threading.Lock()
        self._rec: tuple[Mic, bytearray | None, Callable[[Heard], None]] | None = None
        self._closed = False

    def start(self, on_heard: Callable[[Heard], None]) -> None:
        with self._lock:
            if self._rec or self._closed:
                return
            engine = getattr(getattr(self, "transcribe", None), "__self__", None)
            if warm := getattr(engine, "warm", None):
                threading.Thread(target=warm, daemon=True).start()  # a local model loads while the user speaks
            clip = self._clip()
            mic = self._mic_factory(lambda chunk: self._chunk(clip, chunk), lambda: self._release(mic))
            try:
                mic.start()
            except MicError as e:
                failed = Failed(str(e))
            else:
                self._rec = (mic, clip, on_heard)
                return
        on_heard(failed)

    def stop(self) -> None:
        self._release(None)

    def _release(self, mic: Mic | None) -> None:
        """End the recording: any, or only `mic`'s when its recorder died."""
        with self._lock:
            rec = self._rec
            if rec is None or mic not in (None, rec[0]):
                return
            self._rec = None
        threading.Thread(target=self._finish, args=rec, daemon=True).start()

    def _finish(self, mic: Mic, clip: bytearray | None, on_heard: Callable[[Heard], None]) -> None:
        mic.stop()
        if self._closed:
            return
        heard = self._hear(mic, clip)
        if not self._closed:
            on_heard(heard)

    def close(self) -> None:
        """Drop any recording in progress and stop delivering what was heard."""
        with self._lock:
            self._closed = True
            rec, self._rec = self._rec, None
        if rec:
            rec[0].stop()

    def _clip(self) -> bytearray | None:
        raise NotImplementedError

    def _chunk(self, clip: bytearray | None, chunk: bytes) -> None:
        raise NotImplementedError

    def _hear(self, mic: Mic, clip: bytearray | None) -> Heard:
        raise NotImplementedError


class PushToTalk(MicVoice):
    """Records the clip and transcribes it on release: Said("") for a clip too short or silent,
    Failed when the transcription failed, else Said(transcript)."""

    def __init__(self, transcribe: Callable[[bytes], str],
                 mic_factory: MicFactory = Mic):
        super().__init__(mic_factory)
        self.transcribe = transcribe

    def _clip(self) -> bytearray:
        return bytearray()

    def _chunk(self, clip: bytearray, chunk: bytes) -> None:
        clip.extend(chunk)

    def _hear(self, mic: Mic, clip: bytearray) -> Heard:
        if mic.failure:
            return Failed(mic.failure)
        pcm = bytes(clip)
        if len(pcm) / 2 / AUDIO_RATE < MIN_CLIP_S or _is_silent(pcm):
            return Said("")
        try:
            text = self.transcribe(pcm)
        except Exception as e:
            return Failed(str(e))
        return Said("" if listening.junk(text, engine_name(self.transcribe)) else text)


class LiveMic(MicVoice):
    """Live mode's mic: it hears the user itself, so every chunk goes to `on_audio` and nothing
    is kept. Release sends a second of silence and ends in Said(""). While `muted()` each chunk
    is sent as silence of the same length."""

    def __init__(self, on_audio: Callable[[bytes], None],
                 mic_factory: MicFactory = Mic,
                 muted: Callable[[], bool] = lambda: False):
        super().__init__(mic_factory)
        self.on_audio, self.muted = on_audio, muted

    def _clip(self) -> None:
        return None

    def _chunk(self, clip: None, chunk: bytes) -> None:
        self.on_audio(bytes(len(chunk)) if self.muted() else chunk)

    def _hear(self, mic: Mic, clip: None) -> Heard:
        self.on_audio(RELEASE_SILENCE)
        return Failed(mic.failure) if mic.failure else Said("")


def _voiced_s(pcm: bytes) -> float:
    step = CHUNK_BYTES
    return sum(rms_dbfs(pcm[i : i + step]) >= SPEECH_DB for i in range(0, len(pcm), step)) * 0.05


class _Take:
    """What the order took from one utterance, a piece at a time as its text comes in."""

    def __init__(self, hearing: "Hearing", began: float):
        self.hearing, self.began, self.n = hearing, began, 0

    def __call__(self, text: str) -> bool:
        ear = self.hearing.ear
        if ear is None or not text:
            return False
        self.n += 1  # counted before the ear runs: a stream that closes meanwhile must not hand the clip on
        taken = False
        try:
            taken = ear.hear(text, self.began)
        except Exception:  # this runs on the Deepgram reader thread: an error must not take the connection down
            log.warning("the order could not hear %r", text, exc_info=True)
        finally:
            self.n -= not taken
        return taken


class _Partial:
    """What the user is saying, for the island (display only, never a request): the latest text wins, at most one
    goes to `show` every PARTIAL_EVERY_S, and the last is never dropped. now() shows at once and drops any that waits."""

    def __init__(self, show: Callable[[str], None], every: float = PARTIAL_EVERY_S):
        self.show, self.every = show, every
        self.lock = threading.Lock()
        self.text = self.shown = ""
        self.at = float("-inf")
        self.waiting = 0  # the timer that shows the latest text, by number; 0: none
        self.timers = 0

    def __call__(self, text: str) -> None:
        with self.lock:
            self.text = text
            if self.waiting:
                return  # the timer that waits shows the latest
            wait = self.at + self.every - time.monotonic()
            if wait <= 0:
                return self._show()
            self.timers += 1
            self.waiting = self.timers
            timer = threading.Timer(wait, self._due, args=(self.timers,))
            timer.daemon = True
            timer.start()

    def now(self, text: str) -> None:
        with self.lock:
            self.waiting = 0
            self.text = text
            self._show()

    def _due(self, n: int) -> None:
        with self.lock:
            if n == self.waiting:
                self.waiting = 0
                self._show()

    def _show(self) -> None:
        """With the lock held, so the texts go out in the order they were made."""
        if self.text != self.shown:
            self.shown, self.at = self.text, time.monotonic()
            self.show(self.text)


class _Hearer:
    """One listening session: the VAD over the mic's chunks, and a worker that turns each utterance
    into text and decides when a request is complete."""

    def __init__(self, hearing: "Hearing", deliver: Callable[[Heard], None]):
        self.hearing, self.deliver = hearing, deliver
        self.vad = EnergyVAD(rate=AUDIO_RATE, hangover_ms=hearing.short_ms)
        self.jobs: queue.Queue = queue.Queue()
        self.utterance = None  # the stream's handle for the utterance being spoken
        self.epoch = 0  # Hearing.epoch when the utterance being spoken began
        self.take: _Take | None = None
        self.sent = 0
        self.closed = False
        self.last_end: float | None = None  # when the last utterance closed
        self.last_voiced = 0.0  # when the last voiced chunk arrived: the end of speech, not of the silence after it
        self.early: concurrent.futures.Future | None = None  # the clip's text, asked for in the pause before its end
        self.held: tuple[str, int] = ("", 0)  # the worker's held clause and its epoch, for the island
        self.words = ""  # what the stream has made of the utterance being spoken, for the island
        self.source = hearing.engine  # the engine whose words the worker has now, for listening.junk
        self.worker: threading.Thread | None = None

    @property
    def finalize_ms(self) -> int:
        """The stream is asked for the words this long into the silence."""
        ear = self.hearing.ear
        early = int(self.hearing.short_ms * FINALIZE_AT)
        return min(early, HEARD_FINALIZE_MS) if ear is not None and ear.listening else early

    def close_ms(self) -> int:
        """The silence that ends the utterance being spoken: shorter once its words so far are a whole command."""
        short = self.hearing.short_ms
        if self.utterance is not None:
            words = self.words
        elif self.early is not None and self.early.done() and self.early.exception() is None:
            words = self.early.result()
        else:
            return short
        held = self.held[0] if self.held[1] == self.hearing.epoch else ""
        return int(short * QUICK_AT) if listening.ending(f"{held} {words}") == "now" else short

    def feed(self, chunk: bytes) -> None:
        if self.closed:
            return
        self.vad.hangover_ms = self.close_ms()
        for event in self.vad.feed(chunk):
            if self.vad.silent_ms == 0:
                self.last_voiced = self.hearing.clock()
                self.early = None  # the speaker went on: a clip sent early is short of these words, and is dropped
            if event.kind == "start":
                self.begin()
            else:
                self.stream(event.pcm)
                if self.utterance is not None and self.vad.silent_ms >= self.finalize_ms:
                    self.utterance.finalize()
                elif self.utterance is None and self.early is None and self.hearing.early \
                        and self.vad.silent_ms >= self.hearing.short_ms * EARLY_CLIP_AT and self.vad.silent_ms < self.hearing.short_ms \
                        and _voiced_s(event.pcm) >= MIN_VOICED_S:
                    self.early = self.send_early(event.pcm)
                if event.kind == "end":
                    pcm, utterance, self.utterance = event.pcm, self.utterance, None
                    early, self.early = self.early, None
                    self.last_end = self.hearing.clock()
                    self.jobs.put((pcm, utterance, self.epoch, self.last_voiced, self.take, early))

    def send_early(self, pcm: bytes) -> concurrent.futures.Future:
        """Transcribe the utterance so far while the pause goes on. Its text is the utterance's if the pause ends it:
        the clip at its end only has more silence. If the speaker goes on the answer is never read."""
        early: concurrent.futures.Future = concurrent.futures.Future()

        def run() -> None:
            try:
                early.set_result(self.hearing.transcribe(pcm))
            except Exception as exc:
                early.set_exception(exc)

        threading.Thread(target=run, name="do-it-early-clip", daemon=True).start()
        return early

    def begin(self) -> None:
        if self.worker is None:
            self.worker = threading.Thread(target=self.work, name="do-it-hearing", daemon=True)
            self.worker.start()
        self.jobs.put("speaking")
        self.hearing.on_speech()
        self.sent = 0
        self.epoch = self.hearing.epoch  # a stop before the utterance ends drops all of it, the words after the stop too
        self.take = _Take(self.hearing, self.hearing.clock())
        if self.last_end is not None and (gap := self.hearing.clock() - self.last_end) < 3:
            log.info("speech resumed %.0f ms after the last utterance closed", gap * 1000)
        stream = self.hearing.stream
        try:
            self.utterance = stream.begin() if stream else None
        except Exception:
            log.warning("could not start a streaming transcription", exc_info=True)
            self.utterance = None
        self.words = ""
        if self.utterance is not None:
            self.utterance.ear = self.take
            self.utterance.show = self.heard

    def heard(self, utterance, words: str) -> None:
        """The stream's text so far for `utterance`, on its reader thread. Only the one being spoken shows: a closed
        one's text comes from the worker."""
        if utterance is self.utterance:
            self.words = words
            self.show()

    def show(self) -> None:
        """The island's line for the request being made: the held clause, then the words being spoken."""
        epoch = self.hearing.epoch
        held = self.held[0] if self.held[1] == epoch else ""
        words = self.words if self.utterance is not None and self.epoch == epoch else ""
        if not self.closed:
            self.hearing.partial(f"{held} {words}".strip())

    def stream(self, pcm: bytes) -> None:
        """The audio the VAD has gathered since the last call goes to the streaming engine as it comes,
        so its text is ready when the speaker stops."""
        if self.utterance is not None:
            self.utterance.send(pcm[self.sent :], speech=self.vad.silent_ms == 0)
        self.sent = len(pcm)

    def close(self) -> None:
        self.closed = True
        self.jobs.put(None)

    def work(self) -> None:
        hearing = self.hearing
        held, held_at, held_epoch, speaking = "", 0.0, 0, False
        while True:
            timeout = max(0.0, held_at + hearing.long_ms / 1000 - hearing.clock()) if held and not speaking else None
            try:
                job = self.jobs.get(timeout=timeout)
            except queue.Empty:
                self.held = ("", 0)
                self.say(held, held_at, held_epoch)
                held = ""
                continue
            if job is None:
                return
            if job == "speaking":
                speaking = True
                continue
            pcm, utterance, epoch, at, take, early = job
            speaking = False
            try:
                text = self.text(pcm, utterance, take, epoch, early).strip()
            except Exception as exc:
                self.report(Failed(str(exc) or "could not transcribe that", fatal=False), epoch)
                self.quiet(held)
                continue
            if epoch != hearing.epoch:
                held = ""
                self.quiet(held)
                continue
            if not any(c.isalnum() for c in text) or listening.junk(text, self.source):
                if text:
                    log.info("dropped what %s made of a sound that was not words: %r", self.source, text)
                self.show()  # a cough's words go from the island; a held clause stays
                self.quiet(held)
                continue
            if held and held_epoch == epoch:
                text = f"{held} {text}"
            end = listening.ending(text)
            if end == "now" or end != "wait" and text.rstrip()[-1] in SENTENCE_END:
                self.held = ("", 0)
                self.say(text, at, epoch)
                held = ""
            else:
                held, held_at, held_epoch = text, at, epoch
                self.held = (held, epoch)
                self.show()

    def text(self, pcm: bytes, utterance, take: _Take, epoch: int,
             early: concurrent.futures.Future | None = None) -> str:
        enough = _voiced_s(pcm) >= MIN_VOICED_S
        self.source = self.hearing.engine
        if utterance is not None:
            try:
                said = utterance.finish()
                self.source = "deepgram"
                return said if enough else ""
            except Exception:
                if take.n:  # the clip holds the words the order took: sending it would have them pressed twice
                    log.warning("streaming transcription failed after the order took words", exc_info=True)
                    if utterance.missing:
                        self.report(Failed("Deepgram dropped out while you spoke: the last words may be missing",
                                           fatal=False), epoch)
                    return " ".join(utterance.finals)
                log.warning("streaming transcription failed; sending the clip instead", exc_info=True)
        if not enough:
            return ""
        text = early.result() if early is not None else self.hearing.transcribe(pcm)
        return "" if take(text.strip()) else text

    def say(self, text: str, at: float, epoch: int) -> None:
        if text and not self.closed and epoch == self.hearing.epoch:
            if not (kept := self.hearing.gate(text)):
                self.hearing.partial.now("")
                return self.hearing.on_quiet()
            self.hearing.partial.now(kept)  # the island shows the words until the request they make replaces them
            self.deliver(Said(kept, at))

    def quiet(self, held: str) -> None:
        """Speech that began has come to nothing: no words, junk, or words from before a stop. Unless a clause is held
        for more, nothing will come of it."""
        if not held and not self.closed:
            self.hearing.on_quiet()

    def report(self, heard: Heard, epoch: int) -> None:
        if not self.closed and epoch == self.hearing.epoch:
            self.deliver(heard)


class Hearing(MicVoice):
    """Hands-free listening: the mic stays open and speech is cut into utterances by voice activity.

    An utterance ends after SHORT of silence when its transcript is a finished sentence, and after LONG
    when it is not (the words so far wait, and join the next utterance if the speaker goes on). Each
    finished one is delivered as Said(text). Partial transcripts are never acted on: they only go to
    `on_partial` (throttled, from any thread) for the island to show, as does the final text just before its Said.
    It is called with "" when there is nothing to show (a stop).

    With a `stream` engine the audio goes to it while the user speaks, and it is asked to finalize early in the
    pause; if it fails the clip is transcribed by `transcribe` instead. Without one, the clip is sent to `transcribe`
    early in the pause (EARLY_CLIP_AT) and that answer is used if the pause ends the utterance. While `muted()` the
    mic hears silence, so Do It's own sound is never taken for a request. `on_speech` is called, on the mic's
    thread, when speech begins that was not muted. See Voice.continuous for how it reports.

    An engine's words for a cough or silence (listening.junk) are dropped. `gate` has the last word on what is
    delivered: the text to deliver, or None to ignore it (listening.heed). `on_quiet` is called, from the worker,
    when speech that began comes to nothing: dropped, ignored, or from before a stop."""

    continuous = True

    def __init__(self, transcribe: Callable[[bytes], str], mic_factory: MicFactory = Mic, stream=None,
                 muted: Callable[[], bool] = lambda: False, short_ms: int = SHORT_SILENCE_MS,
                 long_ms: int = LONG_SILENCE_MS, clock: Callable[[], float] = time.monotonic,
                 on_speech: Callable[[], None] = lambda: None, ear: Ear | None = None,
                 on_partial: Callable[[str], None] = lambda text: None,
                 gate: Callable[[str], str | None] = lambda text: text, on_quiet: Callable[[], None] = lambda: None):
        super().__init__(mic_factory)
        self.transcribe, self.stream, self.muted, self.ear = transcribe, stream, muted, ear
        self.gate, self.on_quiet = gate, on_quiet
        self.engine = engine_name(transcribe)
        self.short_ms, self.long_ms, self.clock, self.on_speech = short_ms, long_ms, clock, on_speech
        self.partial = _Partial(on_partial)
        self.early = getattr(getattr(transcribe, "__self__", None), "early", True)  # see LocalSTT.early
        self.epoch = 0
        self._deliver: Callable[[Heard], None] = lambda heard: None

    def start(self, on_heard: Callable[[Heard], None]) -> None:
        self._deliver = on_heard
        super().start(on_heard)
        self._tell_ear()

    def _tell_ear(self) -> None:
        if self.ear is not None:
            self.ear.mic(self._rec is not None)

    def discard(self) -> None:
        """Forget what has been said and is not yet delivered, as Stop does. Later speech counts."""
        self.epoch += 1
        self.partial.now("")

    def _clip(self) -> _Hearer:
        return _Hearer(self, lambda heard: self._deliver(heard) if not self._closed else None)

    def _chunk(self, hearer: _Hearer, chunk: bytes) -> None:
        hearer.feed(bytes(len(chunk)) if self.muted() else chunk)

    def _hear(self, mic: Mic, hearer: _Hearer) -> Heard:
        hearer.close()
        self.partial.now("")
        self._tell_ear()
        if self.stream:
            self.stream.close()
        return Failed(mic.failure) if mic.failure else Said("")

    def close(self) -> None:
        rec = self._rec
        super().close()
        self._tell_ear()
        if rec and rec[1]:
            rec[1].close()
        if self.stream:
            self.stream.close()


KEEPALIVE = json.dumps({"type": "KeepAlive"})
FINALIZE = json.dumps({"type": "Finalize"})
FINAL_SLACK_S = 0.025  # a final this close short of the end of the speech covers it: Deepgram rounds its times


class _Utterance:
    """What one stretch of speech has had back from Deepgram so far. Positions are seconds of the audio sent on the
    connection, the clock Deepgram stamps each result with (`start` and `duration`)."""

    def __init__(self, link: "_Link", began: float):
        self.link = link
        self.began = began  # where its audio starts
        self.spoke_to = began  # where its speech ends, so far
        self.asked_to = began  # where its speech ended when it last sent a Finalize
        self.finals: list[str] = []
        self.done = threading.Event()
        self.error: Exception | None = None
        self.ending = False  # finish() was called: once finals cover its speech, the utterance is complete
        self.ear = None
        self.interim = ""  # Deepgram's guess at the words after the last final: shown, never used
        self.show = None  # show(utterance, words): the text so far, for the island

    def shown(self) -> None:
        """Pass the text so far on, on the reader thread with no lock held."""
        if self.show is not None:
            self.show(self, " ".join([*self.finals, self.interim]).strip())

    @property
    def missing(self) -> bool:
        """Speech has gone out that no final covers yet."""
        return self.spoke_to > self.began and self.link.heard < self.spoke_to - FINAL_SLACK_S

    def send(self, pcm: bytes, speech: bool | None = None) -> None:
        """`speech`: whether `pcm` ends in speech, as the caller's VAD heard it. Without one, any of it loud enough."""
        if pcm:
            try:
                at = self.link.send(pcm)
            except Exception as exc:
                self.error = exc  # finish() reports it
                return
            if speech if speech is not None else _voiced_s(pcm) > 0:
                self.spoke_to = at

    def finalize(self) -> None:
        """Ask for the words so far while the speaker may still go on, so the answer is already on its way when
        the utterance closes. Words said after it are finalized again by finish(). Deepgram need not answer a
        Finalize when its own finals already cover the audio, so nothing waits on the answer itself: see missing."""
        if self.spoke_to <= self.asked_to:
            return
        self.asked_to = self.spoke_to
        try:
            self.link.send(FINALIZE)
        except Exception as exc:
            self.error = self.error or exc

    def finish(self) -> str:
        """The text, once Deepgram's finals cover the speech sent."""
        engine = self.link.engine
        self.finalize()
        with self.link.lock:
            self.ending = True
            if self.error is None and not self.missing:
                self.link.complete(self)
        if self.error is None and not self.done.wait(engine.finalize_wait_s):
            with self.link.lock:
                connected = self.link.was_connected
                where = (f"finals reach {self.link.heard:.2f} s, its speech {self.spoke_to:.2f} s, "
                         f"{self.link.sent:.2f} s sent{'' if self.link.ws else ', not connected'}")
            engine._note_failure(connected=connected)
            self.link.close()  # a connection that leaves speech unfinalized this long is not kept
            raise TimeoutError(f"Deepgram gave no final transcript within {engine.finalize_wait_s:g} s: {where}")
        if self.error is not None:
            raise ConnectionError(f"Deepgram connection failed: {self.error}")
        return " ".join(self.finals).strip()


class _Link:
    """One WebSocket to Deepgram, on a reader thread. Utterances are answered in the order they began."""

    def __init__(self, engine: "DeepgramLive"):
        self.engine = engine
        self.lock = threading.Lock()
        self.sending = threading.Lock()  # one frame at a time, in order, onto the socket
        self.ws = None
        self.was_connected = False
        self.dead = False
        self._closed = False
        self.error: Exception | None = None
        self.backlog: list[str | bytes] = []  # frames made before the connection was up
        self.waiting: collections.deque[_Utterance] = collections.deque()
        self.sent = 0.0  # seconds of audio sent, the backlog's too
        self.heard = 0.0  # how far into that audio Deepgram's finals reach
        self.stop = threading.Event()
        threading.Thread(target=self.run, name="do-it-deepgram", daemon=True).start()

    def begin(self) -> _Utterance:
        with self.lock:
            utterance = _Utterance(self, self.sent)
            if self.dead:
                utterance.error = self.error or ConnectionError("Deepgram connection closed")
            else:
                self.waiting.append(utterance)
        return utterance

    def send(self, frame: str | bytes) -> float:
        """Returns the seconds of audio sent, this frame's included."""
        with self.lock:
            if self.dead:
                raise self.error or ConnectionError("Deepgram connection closed")
            if isinstance(frame, bytes):
                self.sent += len(frame) / 2 / AUDIO_RATE
            at = self.sent
            if self.ws is None:
                self.backlog.append(frame)
                return at
            ws = self.ws
        with self.sending:  # not under self.lock: a stalled network must not hold up close, begin and fail
            ws.send(frame)
        return at

    def run(self) -> None:
        engine = self.engine
        try:
            ws = engine.connect(engine.address(), additional_headers={"Authorization": f"Token {engine.api_key}"},
                                open_timeout=5)
        except Exception as exc:
            return self.fail(exc)
        try:
            with self.sending:  # frames sent once ws is set wait for the backlog, which goes first
                with self.lock:
                    if self.dead:
                        return ws.close()
                    self.ws = ws
                    self.was_connected = True
                    backlog, self.backlog = self.backlog, []
                for frame in backlog:
                    ws.send(frame)
            threading.Thread(target=self.keep_alive, daemon=True).start()
            for message in ws:
                if isinstance(message, str):
                    self.message(message)
        except Exception as exc:
            return self.fail(exc)
        self.fail(ConnectionError("Deepgram closed the connection"))

    def keep_alive(self) -> None:
        while not self.stop.wait(self.engine.keepalive_s):
            try:
                self.send(KEEPALIVE)
            except (OSError, ConnectionClosed):
                return

    def message(self, raw: str) -> None:
        try:
            event = json.loads(raw)
            if event.get("type") != "Results":
                return
            text = event["channel"]["alternatives"][0]["transcript"].strip()
            end = float(event.get("start", 0)) + float(event.get("duration", 0))
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            return
        if not event.get("is_final"):
            with self.lock:  # an interim result is only shown: it is of the newest audio, the last utterance's
                owner = self.waiting[-1] if self.waiting else None
            if owner is not None and not owner.ending:
                owner.interim = text
                owner.shown()
            return
        with self.lock:  # the words are the last utterance's that began before the audio they end in
            owner = next((u for u in reversed(self.waiting) if u.began < end), None)
        # Not under the lock: the ear can end the order, which waits for the input port, and a lock held
        # that long would stop the audio thread's begin() and send() behind it.
        taken = bool(text) and owner is not None and owner.ear is not None and owner.ear(text)
        with self.lock:
            if owner is not None:
                if text and not taken:
                    owner.finals.append(text)
                owner.interim = ""
            self.heard = max(self.heard, end)  # only now: a finish() meanwhile must wait for these words
            for utterance in [u for u in self.waiting if u.ending and not u.missing]:
                self.complete(utterance)
        if owner is not None:
            owner.shown()

    def complete(self, utterance: _Utterance) -> None:
        """Finals cover its speech. With the lock held."""
        with contextlib.suppress(ValueError):  # already ended by a failure
            self.waiting.remove(utterance)
        if not self.dead and self.was_connected and utterance.error is None:
            self.engine._note_success()
        utterance.done.set()

    def fail(self, exc: Exception) -> None:
        with self.lock:
            if self.dead:
                return
            self.dead, self.error = True, exc
            connected, intentional = self.was_connected, self._closed
            waiting, self.waiting = list(self.waiting), collections.deque()
            ws = self.ws
        if not intentional:
            self.engine._note_failure(connected=connected)
        self.stop.set()
        for utterance in waiting:
            utterance.error = exc
            utterance.done.set()
        if ws is not None:
            # close() alone waits for a send stuck on a stalled network, then for the closing handshake.
            # Shutting the socket first ends both.
            with contextlib.suppress(Exception):
                ws.socket.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(Exception):
                ws.close()

    def close(self) -> None:
        self._closed = True
        self.fail(ConnectionError("Deepgram connection closed"))


class DeepgramLive:
    """Streaming transcription with Deepgram's /v1/listen WebSocket: raw PCM goes up while the user
    speaks, and a Finalize at the end of the utterance returns the rest at once. One connection serves
    every utterance, kept alive between them; the audio sent is only the speech, never the silence."""

    URL = "wss://api.deepgram.com/v1/listen"

    def __init__(self, api_key: str, language: str = "en", model: str = "nova-3", url: str | None = None,
                 keepalive_s: float = 4.0, finalize_wait_s: float = 2.5, cooldown_s: float = 30.0):
        from websockets.sync.client import connect

        self.api_key, self.language, self.model = api_key, language, model
        self.url, self.keepalive_s, self.finalize_wait_s = url or self.URL, keepalive_s, finalize_wait_s
        self.cooldown_s = cooldown_s
        self.connect = connect
        self._lock = threading.Lock()
        self._link: _Link | None = None
        self._failures = 0
        self._cooldown_until = 0.0

    def _note_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._cooldown_until = 0.0

    def _note_failure(self, *, connected: bool) -> None:
        with self._lock:
            self._failures += 1
            # A connected socket whose Finalize stalled gets one immediate reconnect before backing off;
            # an unreachable handshake (or repeated stalls) backs off so clip fallback runs early via Sarvam/local.
            if self.cooldown_s > 0 and (not connected or self._failures >= 2):
                delay = min(self.cooldown_s * (2 ** max(0, self._failures - (1 if not connected else 2))), 300.0)
                self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)

    def address(self) -> str:
        # Interim results only show the user's words on the island as they speak: one is never acted on.
        return self.url + "?" + urlencode({
            "model": self.model, "language": self.language, "encoding": "linear16",
            "sample_rate": AUDIO_RATE, "channels": 1, "smart_format": "true", "interim_results": "true"})

    def begin(self) -> _Utterance | None:
        with self._lock:
            if time.monotonic() < self._cooldown_until:
                return None
            if self._link is None or self._link.dead:
                self._link = _Link(self)
            link = self._link
        return link.begin()

    def close(self) -> None:
        with self._lock:
            link, self._link = self._link, None
        if link:
            link.close()


def make_hearing(local_model: str, on_notice: Callable[[str], None] = lambda text: None,
                 cfg: Config | None = None, language: str = "en", mic_factory: MicFactory = Mic,
                 muted: Callable[[], bool] = lambda: False, on_speech: Callable[[], None] = lambda: None,
                 ear: Ear | None = None, on_partial: Callable[[str], None] = lambda text: None,
                 gate: Callable[[str], str | None] = lambda text: text,
                 on_quiet: Callable[[], None] = lambda: None) -> Hearing:
    """Hands-free listening on the best engine there is: Deepgram's streaming API when its key is set and it
    takes the language, so the words are ready when the user stops. Else each utterance goes to the engine
    make_transcriber picks. That engine is also the fallback when a stream fails."""
    cfg = cfg or load_config()
    _, _, deepgram, _ = LANGUAGES.get(language, LANGUAGES["en"])
    key = cfg.api_key("deepgram") if deepgram else None
    stream = DeepgramLive(key, deepgram) if key else None
    return Hearing(make_transcriber(local_model, on_notice, cfg, language), mic_factory, stream, muted,
                   on_speech=on_speech, ear=ear, on_partial=on_partial, gate=gate, on_quiet=on_quiet)
