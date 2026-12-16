"""Measure spoken answers off-line: no sound, no microphone, no real speech service, no Claude.

The real DeepgramTTS, Talker and Speaker run against a fake server on 127.0.0.1 and a fake player that only writes
down when audio reached it and when it was killed. Reported, over --runs runs:

  first sound   The answer is ready (Talker.say is called) to the first audio reaching the player.
  stop          A stop (what Esc twice, Stop, the talk key and a new request all end in: Speaker.stop) to the player
                being killed, and to the last audio the Talker handed over. Once while the server is still sending, and
                once while it has stalled with the request open.

Every delay the network and the service would add is an assumption, set by --first-byte-ms and --chunk-ms, so
the numbers are simulated. They show what Do It's own code adds, not what Deepgram or the audio device does.
"""
from __future__ import annotations

import argparse
import http.server
import statistics
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from do_it.linux.app import AUDIO_RATE, ui  # noqa: E402
from do_it.linux.app.speech import DeepgramTTS, Talker  # noqa: E402

CHUNK_S = 0.2  # seconds of audio in each chunk the fake server sends


class Server(http.server.ThreadingHTTPServer):
    """Answers any POST like Deepgram's /v1/speak: after a first-byte delay, chunked audio. With `stall`, it sends
    one chunk and then nothing, with the connection open, until `release` is set."""

    daemon_threads = True

    def __init__(self, first_byte_s: float, chunk_s: float, chunks: int):
        self.first_byte_s, self.chunk_s, self.chunks = first_byte_s, chunk_s, chunks
        self.stall, self.release = False, threading.Event()
        super().__init__(("127.0.0.1", 0), Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        s = self.server
        time.sleep(s.first_byte_s)
        self.send_response(200)
        self.send_header("Content-Type", "audio/l16;rate=24000")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        audio = bytes(int(AUDIO_RATE * 2 * CHUNK_S))
        try:
            for i in range(s.chunks):
                if s.stall and i == 1:
                    s.release.wait(30)
                    return
                self.wfile.write(b"%x\r\n%s\r\n" % (len(audio), audio))
                self.wfile.flush()
                time.sleep(s.chunk_s)
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass


class Player:
    """What pw-play is to the Speaker: it takes audio and notes the time, and it is killed."""

    made: list["Player"] = []

    def __init__(self, argv, **kwargs):
        self.writes: list[float] = []
        self.killed_at: float | None = None
        self.stdin = self
        Player.made.append(self)

    def write(self, pcm):
        self.writes.append(time.monotonic())

    def flush(self):
        pass

    def close(self):
        pass

    def poll(self):
        return None if self.killed_at is None else 0

    def kill(self):
        self.killed_at = time.monotonic()

    def wait(self):
        return 0


def one_run(first_byte_s: float, chunk_s: float, stall: bool) -> dict:
    server = Server(first_byte_s, chunk_s, chunks=40)
    server.stall = stall
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Player.made.clear()
    speaker = ui.Speaker(popen=Player)
    voice = DeepgramTTS("fake-key", url=f"http://127.0.0.1:{server.server_port}/v1/speak")
    talker = Talker(voice, speaker, lambda notice: print("notice:", notice, file=sys.stderr))
    try:
        t0 = time.monotonic()
        talker.say("The biggest video is trip.mkv at 3.1 GB. It is in Videos now.")
        while not Player.made or not Player.made[0].writes:
            time.sleep(0.001)
            if time.monotonic() - t0 > 5:
                raise SystemExit("no audio reached the player")
        first = Player.made[0].writes[0] - t0
        time.sleep(0.5)
        t1 = time.monotonic()
        speaker.stop()
        returned = time.monotonic() - t1
        player = Player.made[0]
        time.sleep(0.5 if stall else 0.4)
        server.release.set()
        time.sleep(0.2)
        late = [w for w in player.writes if w > t1]
        return {"first_sound_s": first, "stop_returns_s": returned, "stop_to_silence_s": player.killed_at - t1,
                "writes_after_stop": len(late), "players": len(Player.made)}
    finally:
        server.release.set()
        server.shutdown()
        speaker.close()


def ms(values: list[float]) -> str:
    return f"median {statistics.median(values) * 1000:.2f} ms, worst {max(values) * 1000:.2f} ms"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--first-byte-ms", type=float, default=250, help="assumed: the service's time to first audio")
    ap.add_argument("--chunk-ms", type=float, default=100, help="assumed: the gap between the service's chunks")
    args = ap.parse_args()
    ui.shutil = SimpleNamespace(which=lambda tool: f"/usr/bin/{tool}")  # a player exists; nothing starts it
    print(f"SIMULATED: a fake server on 127.0.0.1 with an assumed first byte at {args.first_byte_ms:g} ms, a "
          f"{CHUNK_S * 1000:g} ms chunk every {args.chunk_ms:g} ms; a fake player. {args.runs} runs each.")
    for label, stall in (("streaming", False), ("stalled request", True)):
        runs = [one_run(args.first_byte_ms / 1000, args.chunk_ms / 1000, stall) for _ in range(args.runs)]
        first = [r["first_sound_s"] for r in runs]
        print(f"[{label}]")
        print(f"  answer ready to first audio at the player: {ms(first)}"
              f" (assumed server delay {args.first_byte_ms:g} ms, so Do It adds"
              f" {(statistics.median(first) * 1000 - args.first_byte_ms):.1f} ms at the median)")
        print(f"  stop to the player killed:                  {ms([r['stop_to_silence_s'] for r in runs])}")
        print(f"  Speaker.stop() returned after:              {ms([r['stop_returns_s'] for r in runs])}")
        print(f"  audio handed over after the stop:           {sum(r['writes_after_stop'] for r in runs)} writes")
    print(f"Not measured: the real player's exit and the audio device's buffer, up to {ui.PLAYER_LATENCY_MS} ms "
          f"(the player's --latency), which only a run with sound can show.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
