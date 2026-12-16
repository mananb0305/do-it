"""Short sounds for what the user cannot be looking at: the mic opened, the words were heard, the task is done, it
failed or was stopped.

Each is a few soft sine notes under a quick attack and a bell-like decay, made here once (no files), quiet next to the
voice. They play through the voice's own tool (pw-play or pacat), one short process per sound, so a sound never waits
on the Speaker, never queues behind it and never holds up input. No GTK here.
"""
from __future__ import annotations

import logging
import math
import shutil
import subprocess
import sys
import threading
import time
from array import array

from . import AUDIO_RATE

log = logging.getLogger(__name__)

VOLUME = 0.12  # peak, of full scale: well under the voice
ATTACK_S = 0.006
TAIL_S = 0.06  # silence after the last note, so a player that cuts its last buffer short cuts nothing heard
OVERTONE = 0.18  # the octave above each note, for a little shimmer
ECHO_S = 0.3  # past its end a sound is still in the room: the player's buffer and the echo, as ui.ECHO_TAIL_S
# name -> its notes, (start s, frequency Hz, length s). Two-note motifs: up as the mic opens, down when it has heard,
# an open fifth for done, a low falling fourth for an error or a stop. None is longer than 0.25 s.
NOTES = {
    "listen": ((0.0, 659.25, 0.09), (0.07, 987.77, 0.13)),
    "heard": ((0.0, 987.77, 0.09), (0.07, 659.25, 0.13)),
    "done": ((0.0, 1046.5, 0.2), (0.05, 1567.98, 0.18)),
    "stop": ((0.0, 523.25, 0.1), (0.08, 392.0, 0.16)),
}
NOTES["error"] = NOTES["stop"]  # the same sound; the app tells them apart (a stop may end a standing order)


def sound(name: str) -> bytes:
    """The sound `name` as mono PCM16 LE at AUDIO_RATE, ending in a little silence."""
    notes = NOTES[name]
    mix = [0.0] * round(length(name) * AUDIO_RATE)
    for start, freq, dur in notes:
        first, n = round(start * AUDIO_RATE), round(dur * AUDIO_RATE)
        for i in range(n):
            t = i / AUDIO_RATE
            envelope = min(1.0, t / ATTACK_S) * math.exp(-5 * t / dur) * (1 - i / n)  # the last factor ends on zero
            wave = math.sin(2 * math.pi * freq * t) + OVERTONE * math.sin(4 * math.pi * freq * t)
            mix[first + i] += envelope * wave
    peak = max(abs(v) for v in mix) or 1.0
    pcm = array("h", (round(v / peak * VOLUME * 32767) for v in mix))
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm.tobytes()


def length(name: str) -> float:
    return max(start + dur for start, _, dur in NOTES[name]) + TAIL_S


class Chimes:
    """Plays one sound at a time. play() returns at once; a newer sound, or hush(), cuts the one playing."""

    def __init__(self, players: dict[str, list[str]], popen=subprocess.Popen, which=shutil.which,
                 clock=time.monotonic) -> None:
        self.players, self._popen, self._which, self.clock = players, popen, which, clock
        self._until = float("-inf")
        self._lock = threading.Lock()
        self._round = 0  # bumped by every play() and hush(): a sound of an older round is cut
        self._proc: subprocess.Popen | None = None
        self._made: dict[str, bytes] = {}

    def play(self, name: str) -> None:
        with self._lock:
            self._round += 1
            turn = self._round
            self._until = self.clock() + length(name) + ECHO_S
        threading.Thread(target=self._run, args=(name, turn), name="do-it-chime", daemon=True).start()

    def hush(self) -> None:
        with self._lock:
            self._round += 1
            self._until = float("-inf")
            proc, self._proc = self._proc, None
        _end(proc)

    def audible(self) -> bool:
        """A sound may still be in the room: an open mic would hear it."""
        return self.clock() < self._until

    def _run(self, name: str, turn: int) -> None:
        tool = next((t for t in self.players if self._which(t)), None)
        if tool is None:
            return
        pcm = self._made.get(name) or self._made.setdefault(name, sound(name))
        try:
            proc = self._popen([tool, *self.players[tool]], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        except OSError:
            log.warning("could not play a sound", exc_info=True)
            return
        with self._lock:
            current = turn == self._round
            if current:
                older, self._proc = self._proc, proc
        _end(older if current else proc)
        if not current:
            return
        try:
            proc.stdin.write(pcm)
            proc.stdin.close()  # the player plays what it has and exits
        except (OSError, ValueError):  # hush() ended it under us
            pass
        proc.wait()
        with self._lock:
            if self._proc is proc:
                self._proc = None


def _end(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    proc.kill()
    proc.wait()
    try:
        proc.stdin.close()
    except (OSError, ValueError):
        pass
