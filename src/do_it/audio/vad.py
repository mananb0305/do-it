"""Energy VAD with adaptive noise floor and hangover. Pure Python."""
from __future__ import annotations

import array
import math
from collections import deque
from dataclasses import dataclass, field


def rms_dbfs(pcm: bytes) -> float:
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 2 * 2])
    if not s:
        return -120.0
    acc = sum(x * x for x in s) / len(s)
    if acc <= 0:
        return -120.0
    return 20 * math.log10(math.sqrt(acc) / 32768.0)


# A voiced sound that holds within STEADY_RANGE_DB is background (a fan, a hum, a music bed): speech swings
# by more than that from one chunk to the next. See EnergyVAD._learn_background.
STEADY_RANGE_DB = 8.0
STEADY_MS = 2000
PLATEAU_MS = 500


@dataclass
class VADEvent:
    kind: str  # start | speech | end
    pcm: bytes = b""  # whole utterance so far (speech) or final (end)
    t: float = 0.0  # seconds since stream start


@dataclass
class EnergyVAD:
    rate: int = 16000
    margin_db: float = 12.0  # above the noise floor
    min_db: float = -45.0  # absolute floor for speech
    start_ms: int = 90  # speech needed to open
    hangover_ms: int = 500  # silence needed to close
    max_utterance_s: float = 20.0
    noise_db: float = -60.0
    _voiced_ms: int = 0
    _silent_ms: int = 0
    _active: bool = False
    _buf: bytearray = field(default_factory=bytearray)
    _pre: list[bytes] = field(default_factory=list)
    _t: float = 0.0
    _recent: deque = field(default_factory=deque)  # (ms since the start of the stream, dB) of the utterance's latest voiced chunks
    _ms: int = 0

    @property
    def silent_ms(self) -> int:
        """The silence heard since the last voiced chunk of the utterance in progress."""
        return self._silent_ms

    def feed(self, pcm: bytes) -> list[VADEvent]:
        ms = int(len(pcm) / 2 / self.rate * 1000)
        self._t += ms / 1000
        self._ms += ms
        db = rms_dbfs(pcm)
        voiced = db > max(self.min_db, self.noise_db + self.margin_db)
        if not voiced and not self._active:
            self.noise_db = 0.95 * self.noise_db + 0.05 * db
        out: list[VADEvent] = []
        if not self._active:
            self._pre = (self._pre + [pcm])[-10:]
            self._voiced_ms = self._voiced_ms + ms if voiced else 0
            if self._voiced_ms >= self.start_ms:
                self._active = True
                self._silent_ms = 0
                self._buf = bytearray(b"".join(self._pre))
                out.append(VADEvent("start", t=self._t))
            return out
        self._buf.extend(pcm)
        self._silent_ms = 0 if voiced else self._silent_ms + ms
        if voiced:
            self._learn_background(ms, db)
        else:
            self._recent.clear()
        out.append(VADEvent("speech", bytes(self._buf), self._t))
        if self._silent_ms >= self.hangover_ms or len(self._buf) / 2 / self.rate >= self.max_utterance_s:
            out.append(VADEvent("end", bytes(self._buf), self._t))
            self._active = False
            self._voiced_ms = 0
            self._buf = bytearray()
            self._pre = []
            self._recent.clear()
        return out

    def _learn_background(self, ms: int, db: float) -> None:
        """The noise floor only learns from silence, so a steady sound loud enough to count as voiced never
        teaches it, and the utterance it opened runs to the cap. This learns it from a voiced stretch that does
        not move like speech: the last 2 s, or the last 0.5 s when it sits a margin below the louder speech
        just before it (the pause between words)."""
        recent = self._recent
        recent.append((self._ms, db))
        while recent[0][0] <= self._ms - STEADY_MS:
            recent.popleft()
        plateau = [d for t, d in recent if t > self._ms - PLATEAU_MS]
        if len(plateau) * ms < PLATEAU_MS or max(plateau) - min(plateau) > STEADY_RANGE_DB:
            return
        window = [d for _, d in recent]
        if (recent[0][0] - (self._ms - STEADY_MS)) > ms:  # not yet 2 s of it
            return
        if max(window) - min(window) <= STEADY_RANGE_DB:
            self.noise_db = max(self.noise_db, sum(window) / len(window))
        elif (mean := sum(plateau) / len(plateau)) <= max(window) - self.margin_db:
            self.noise_db = max(self.noise_db, mean)

    def flush(self) -> list[VADEvent]:
        if self._active and self._buf:
            self._active = False
            pcm, self._buf = bytes(self._buf), bytearray()
            return [VADEvent("end", pcm, self._t)]
        return []
