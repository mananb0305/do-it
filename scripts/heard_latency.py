"""SIMULATED: no microphone, no network, no real Deepgram, no real input. Nothing here measures a voice.

From the end of a spoken word to its key, for a `when heard` order. Synthetic speech (tone bursts) is fed to the real Hearing in real time, 50 ms at a
time, as the mic delivers it; a fake Deepgram WebSocket answers each Finalize after DEEPGRAM_S, which is an
assumption and not a measurement; the key lands in a recording hand behind the real Running, lease and InputPort.

    PYTHONPATH=src python scripts/heard_latency.py

Per word: the end of the word (the mic chunk that held its last voiced audio arrives), the Finalize leaving, the
answer arriving, the key posted. A real word ends somewhere inside its last 50 ms chunk, so a real voice adds
up to 50 ms (25 ms on average) to every number here."""
import logging
import os
import statistics
import sys
import time
from pathlib import Path

os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from stage import Stage  # noqa: E402
from test_app_hearing import FakeDeepgram  # noqa: E402
from test_app_voice import StreamMic, silence, tone  # noqa: E402

from do_it.linux.app import voice  # noqa: E402
from do_it.linux.app.voice import CHUNK_BYTES, DeepgramLive, Hearing  # noqa: E402

logging.getLogger("websockets.server").setLevel(logging.CRITICAL)  # the fake server's handler sees the socket close
DEEPGRAM_S = 0.15
LINE = "reflex press up,down,left,right when heard in 0 0 640 400 for 120s"


class Ear:
    def __init__(self, running):
        self.running, self.listening, self.told = running, True, []

    def hear(self, text, began):
        return self.running.hear(text, began, "en", self.told.append)

    def mic(self, open):
        pass


def play(mic, pcm, marks=None):
    """Feed `pcm` at the speed a mic delivers it; note when each chunk arrived."""
    for i in range(0, len(pcm), CHUNK_BYTES):
        time.sleep(0.05)
        mic.on_audio(pcm[i : i + CHUNK_BYTES])
        if marks is not None:
            marks.append(time.monotonic())


def run(words, gap_s, finalize_ms, word_s=0.3):
    sent, answered = [], []
    send, message = voice._Link.send, voice._Link.message

    def spy_send(self, frame):
        if frame == voice.FINALIZE:
            sent.append(time.monotonic())
        return send(self, frame)

    def spy_message(self, raw):
        if '"from_finalize": true' in raw:
            answered.append(time.monotonic())
        return message(self, raw)

    voice._Link.send, voice._Link.message = spy_send, spy_message
    voice.HEARD_FINALIZE_MS = finalize_ms
    server = FakeDeepgram(*[w for w in words], delay=DEEPGRAM_S)
    with Stage(frames=False) as stage:
        stage.start(LINE)
        mic = StreamMic()
        ear = Ear(stage.running)
        hearing = Hearing(lambda pcm: "", mic_factory=mic, stream=DeepgramLive("KEY", url=server.url), ear=ear)
        hearing.start(lambda heard: None)
        try:
            time.sleep(0.3)
            play(mic, silence(0.3))
            ends = []
            for i, _ in enumerate(words):
                marks = []
                play(mic, tone(word_s), marks)
                ends.append(marks[-1])
                if i < len(words) - 1:
                    play(mic, silence(gap_s))
            play(mic, silence(1.2))
            keys = [t for e, t in stage.hand.posted if e.kind == "key_down"]
        finally:
            hearing.close()
            server.stop()
            voice._Link.send, voice._Link.message = send, message
    if len(keys) != len(words) or len(sent) < len(words) or len(answered) < len(words):
        return None
    return [(k - e) * 1000 for e, k in zip(ends, keys)], [
        ((s - e) * 1000, (a - s) * 1000, (k - a) * 1000) for e, s, a, k in zip(ends, sent, answered, keys)]


def split(finalize_ms, replies, gap_s=0.12):
    """One word spoken as two bursts with a gap inside it, answered as the engine would if it heard each burst
    alone (`replies`, assumed). Returns the keys pressed, what the pill was told, and whether the order lives."""
    voice.HEARD_FINALIZE_MS = finalize_ms
    server = FakeDeepgram(*replies, delay=DEEPGRAM_S)
    with Stage(frames=False) as stage:
        stage.start(LINE)
        mic = StreamMic()
        ear = Ear(stage.running)
        hearing = Hearing(lambda pcm: "", mic_factory=mic, stream=DeepgramLive("KEY", url=server.url), ear=ear)
        hearing.start(lambda heard: None)
        try:
            time.sleep(0.3)
            play(mic, silence(0.3) + tone(0.15) + silence(gap_s) + tone(0.15) + silence(1.2))
            time.sleep(0.3)
            return [e.key for e, _ in stage.hand.posted if e.kind == "key_down"], ear.told, stage.running.ended is None
        finally:
            hearing.close()
            server.stop()


def main():
    default = voice.HEARD_FINALIZE_MS
    words = ["Up", "Left", "Down", "Right"]
    print(f"SIMULATED, Deepgram's answer assumed at {DEEPGRAM_S * 1000:.0f} ms. Milliseconds from the end of the word to the key.")
    print(f"{'250 ms between words':22} {'finalize after':>14} {'word to key':>12} {'max':>6}   split: silence wait + Deepgram + app")
    for finalize_ms in (200, default, 50):
        got = run(words, 0.25, finalize_ms)
        if got is None:
            print(f"{'':22} {finalize_ms:>11} ms  not every word was pressed")
            continue
        total, parts = got
        wait, dg, app = (statistics.median(p[i] for p in parts) for i in range(3))
        tag = " (default)" if finalize_ms == default else ""
        print(f"{'':22} {finalize_ms:>11} ms {statistics.median(total):9.0f} ms {max(total):4.0f}   "
              f"{wait:4.0f} + {dg:4.0f} + {app:4.1f}{tag}")
    print("\nOne word split by a 120 ms gap inside it (the engine's answers for the halves are assumed):")
    for finalize_ms, replies in ((default, ["Lef", "t"]), (200, ["Left"])):
        pressed, told, alive = split(finalize_ms, replies)
        print(f"  finalize after {finalize_ms:3} ms, heard {replies}: pressed {pressed}, pill {told}, order still running: {alive}")


if __name__ == "__main__":
    main()
