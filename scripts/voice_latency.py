"""Measure hands-free listening off-line: no microphone, no network, no real `claude`, no speech service.

  latency   Synthetic speech (tone bursts with word gaps) is fed to the real Hearing in real time, 50 ms at a time.
            A fake Deepgram WebSocket and a fake per-clip engine answer after a stated delay, and a fake persistent
            `claude` on PATH records the moment a line reaches its stdin. Reported per run: the end of the last
            word to the transcript being ready, and to the request reaching the model's process (a new request,
            and words steering a task that is already running).
  pauses    The longest silence inside real recorded speech (/usr/share/sounds/alsa/*.wav) and how many pieces the
            voice activity detector cuts each clip into at several silence lengths.

Every delay a service would add is an assumption, set by the flags, and is labelled so. Nothing here is a
measurement of Deepgram, of Claude, or of the user's voice.
"""
from __future__ import annotations

import argparse
import array
import glob
import math
import os
import queue
import statistics
import stat
import sys
import tempfile
import time
import wave
from pathlib import Path

os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)  # the desk profile would ask the real compositor
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from do_it.audio.sources import resample  # noqa: E402
from do_it.audio.vad import EnergyVAD  # noqa: E402
from do_it.config import Config  # noqa: E402
from do_it.linux.app import AUDIO_RATE  # noqa: E402
from do_it.linux.app.brains import ClaudeRunner  # noqa: E402
from do_it.linux.app.voice import (CHUNK_BYTES, EARLY_CLIP_AT, FINALIZE_AT, LONG_SILENCE_MS,  # noqa: E402
                                      SHORT_SILENCE_MS, DeepgramLive, Hearing)

FAKE_CLAUDE = """#!{python}
import json, os, queue, sys, threading, time
log = open(os.environ["VL_LOG"], "a")
inbox = queue.Queue()
def out(e):
    if e.get("subtype") != "session_state_changed" or os.environ.get("CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS") == "1":
        sys.stdout.write(json.dumps(e) + "\\n"); sys.stdout.flush()
def read():
    for line in sys.stdin:
        m = json.loads(line)
        log.write(json.dumps({{"t": time.monotonic(), "text": m["message"]["content"]}}) + "\\n"); log.flush()
        inbox.put(m)
threading.Thread(target=read, daemon=True).start()
while True:
    m = inbox.get()
    if "while you were working" in m["message"]["content"]:
        continue
    out({{"type": "system", "subtype": "session_state_changed", "state": "running"}})
    time.sleep(float(os.environ["VL_TURN_S"]))
    out({{"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "s"}})
    out({{"type": "system", "subtype": "session_state_changed", "state": "idle"}})
"""


def tone(seconds: float, amp: int = 8000) -> bytes:
    n = int(AUDIO_RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * 220 * i / AUDIO_RATE)) for i in range(n))).tobytes()


def silence(seconds: float) -> bytes:
    return b"\x00\x00" * int(AUDIO_RATE * seconds)


def phrase(words: int = 4) -> bytes:
    """Words of 250 ms with 80 ms gaps, as a stand-in for a short command."""
    return b"".join(tone(0.25) + silence(0.08) for _ in range(words))[: -len(silence(0.08))]


class Mic:
    """Feeds chunks in real time and notes when the last voiced one went in."""

    def __init__(self):
        self.last_voiced = 0.0

    def __call__(self, on_audio, on_end=lambda: None):
        self.on_audio = on_audio
        return self

    def start(self):
        pass

    def stop(self):
        pass

    failure = None

    def play(self, pcm: bytes) -> None:
        for i in range(0, len(pcm), CHUNK_BYTES):
            chunk = pcm[i : i + CHUNK_BYTES]
            if any(chunk):
                self.last_voiced = time.monotonic() + 0.05
            self.on_audio(chunk)
            time.sleep(0.05)


def stats(values: list[float]) -> str:
    ms = sorted(v * 1000 for v in values)
    p90 = ms[min(len(ms) - 1, math.ceil(0.9 * len(ms)) - 1)]
    return (f"median {statistics.median(ms):5.0f} ms  p90 {p90:5.0f} ms  range {min(ms):5.0f} to {max(ms):5.0f} ms  "
            f"(n={len(ms)})")


def run_latency(args) -> None:
    from test_app_hearing import FakeDeepgram

    work = Path(tempfile.mkdtemp(prefix="voice-latency-"))
    (work / "bin").mkdir()
    exe = work / "bin" / "claude"
    exe.write_text(FAKE_CLAUDE.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    os.environ["PATH"] = f"{work / 'bin'}:{os.environ['PATH']}"
    os.environ["VL_TURN_S"] = str(args.turn)

    class Host:
        cfg = Config()

        def mcp_config(self):
            return {"mcpServers": {}}

        def post(self, *a, **k):
            pass

        def new_task(self, started=None, text=""):
            pass

        def steer(self, started, text=""):
            return ""

        def end_task(self):
            pass

        def warm_reviewer(self):
            pass

        def warm_screen(self):
            pass

        def screen_ready(self):
            return False  # the request goes without a screen, at once

    log = work / "claude.log"

    def line_with(text: str, after: float) -> float:
        import json

        end = time.monotonic() + 8
        while time.monotonic() < end:
            if log.exists():
                for row in map(json.loads, log.read_text().splitlines()):
                    if row["t"] > after and row["text"].endswith(text):
                        return row["t"]
            time.sleep(0.005)
        raise SystemExit(f"the fake claude never got {text!r}")

    print(f"Transcript: {args.words!r}")
    print(f"SIMULATED. Real-time synthetic speech, {len(phrase())/AUDIO_RATE/2:.2f} s per phrase. "
          f"Service delays are assumptions: Deepgram finalize {args.finalize*1000:.0f} ms, "
          f"per-clip request {args.clip*1000:.0f} ms.")
    print(f"Silence that ends an utterance: short {SHORT_SILENCE_MS} ms, long {LONG_SILENCE_MS} ms.\n")

    for name in ("stream", "clip"):
        log = work / f"{name}.log"
        os.environ["VL_LOG"] = str(log)
        ready, started, steered = [], [], []
        words = [args.words.format(i=i) for i in range(args.runs * 2)]
        server = FakeDeepgram(*words, delay=args.finalize) if name == "stream" else None
        mic, counter, arrived = Mic(), iter(words), queue.Queue()

        def clip(pcm: bytes) -> str:
            time.sleep(args.clip)
            return next(counter)

        runner = ClaudeRunner(Host(), lambda kind, text: None)

        def heard(h) -> None:
            """What the app does with an utterance: hand it to the runner at once."""
            arrived.put((time.monotonic(), h.text))
            runner.start(h.text, h.at)

        hearing = Hearing(clip, mic_factory=mic, stream=DeepgramLive("KEY", url=server.url) if server else None)
        runner.warm()
        hearing.start(heard)
        time.sleep(0.5)

        def speak() -> tuple[float, str, float]:
            begun = time.monotonic()
            mic.play(silence(0.3) + phrase() + silence(1.0))
            at, text = arrived.get(timeout=5)
            return at - mic.last_voiced, text, begun

        for _ in range(args.runs):
            lag, text, begun = speak()
            ready.append(lag)
            started.append(line_with(text, begun) - mic.last_voiced)
            time.sleep(args.turn + 0.3)
        for _ in range(args.runs):
            runner.start("long task", None)
            time.sleep(0.2)
            lag, text, begun = speak()
            steered.append(line_with(text, begun) - mic.last_voiced)
            time.sleep(args.turn + 0.3)
        hearing.close()
        runner.close()
        if server:
            server.stop()
        label = "Deepgram streaming" if name == "stream" else "per-clip engine  "
        print(f"{label}  end of speech -> transcript ready : {stats(ready)}")
        print(f"{label}  end of speech -> request in claude: {stats(started)}")
        print(f"{label}  end of speech -> steering in claude: {stats(steered)}\n")

    print("Limiters. The floor is the silence that closes the utterance, plus the engine's reply:")
    print(f"  streaming: the later of {SHORT_SILENCE_MS} ms and {SHORT_SILENCE_MS * FINALIZE_AT:.0f} ms + the finalize "
          f"round trip ({args.finalize*1000:.0f} ms assumed), since Finalize goes out early in the silence, + the pipe.")
    print(f"  per clip : the later of {SHORT_SILENCE_MS} ms and {SHORT_SILENCE_MS * EARLY_CLIP_AT:.0f} ms + the whole "
          f"request ({args.clip*1000:.0f} ms assumed), since the clip goes out early in the silence, + the pipe.")
    print("  The steering line reaches the process at the same moment as a request; Claude Code gives it to the")
    print("  model at the turn's next step, so the model sees it after the step in flight ends (real call: 3.1 s")
    print("  after sending with a 3.0 s tool running).")


def real_speech() -> dict[str, bytes]:
    clips = {}
    for path in sorted(glob.glob("/usr/share/sounds/alsa/*.wav")):
        if path.endswith("Noise.wav"):
            continue
        with wave.open(path) as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                continue
            clips[os.path.basename(path)] = resample(w.readframes(w.getnframes()), w.getframerate(), AUDIO_RATE)
    return clips


def pieces(pcm: bytes, hangover_ms: int) -> int:
    vad = EnergyVAD(rate=AUDIO_RATE, hangover_ms=hangover_ms)
    n = 0
    for i in range(0, len(pcm), CHUNK_BYTES):
        n += sum(e.kind == "end" for e in vad.feed(pcm[i : i + CHUNK_BYTES]))
    return n + sum(e.kind == "end" for e in vad.flush())


def longest_gap_ms(pcm: bytes) -> int:
    """Longest run of silent 50 ms chunks between the first and last voiced chunk."""
    from do_it.audio.vad import rms_dbfs

    voiced = [rms_dbfs(pcm[i : i + CHUNK_BYTES]) > -45 for i in range(0, len(pcm) - CHUNK_BYTES + 1, CHUNK_BYTES)]
    first, last = voiced.index(True), len(voiced) - 1 - voiced[::-1].index(True)
    best = run = 0
    for v in voiced[first : last + 1]:
        run = 0 if v else run + 1
        best = max(best, run)
    return best * 50


def run_pauses(_args) -> None:
    clips = real_speech()
    print("Real recorded speech from /usr/share/sounds/alsa (short spoken phrases, 'Front, Center' and the like),")
    print("with 0.5 s of silence after each. The VAD's hangover is the silence that ends an utterance.\n")
    print(f"{'clip':18s} {'longest gap inside':>20s}")
    for name, pcm in clips.items():
        print(f"{name:18s} {longest_gap_ms(pcm):>17d} ms")
    gaps = [longest_gap_ms(p) for p in clips.values()]
    print(f"\nlongest silence inside a phrase across {len(clips)} clips: {max(gaps)} ms\n")
    print("pieces each clip is cut into (1 is right), by hangover:")
    print(f"{'hangover':>10s}  " + " ".join(f"{n[:11]:>11s}" for n in clips) + "   split clips")
    for hangover in range(100, 801, 50):
        counts = [pieces(p + silence(0.5), hangover) for p in clips.values()]
        print(f"{hangover:>7d} ms  " + " ".join(f"{c:>11d}" for c in counts) + f"   {sum(c != 1 for c in counts)}")
    safe = next(h for h in range(50, 2001, 50) if all(pieces(p + silence(0.5), h) == 1 for p in clips.values()))
    print(f"\nsmallest hangover that keeps every clip whole: {safe} ms; SHORT_SILENCE_MS is {SHORT_SILENCE_MS} ms")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pauses", action="store_true", help="measure silences inside real speech instead")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--finalize", type=float, default=0.15, help="assumed Deepgram finalize reply delay, s")
    parser.add_argument("--clip", type=float, default=0.6, help="assumed per-clip engine request time, s")
    parser.add_argument("--turn", type=float, default=4.0, help="how long the fake claude's turn runs, s")
    parser.add_argument("--words", default="Open the browser {i}.",
                        help="what the engines hear each time ({i}: the run's number), e.g. 'Scroll down.'")
    args = parser.parse_args()
    (run_pauses if args.pauses else run_latency)(args)


if __name__ == "__main__":
    main()
