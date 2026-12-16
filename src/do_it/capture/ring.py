"""Thread-safe ring buffer of timestamped frames with async waiting."""
from __future__ import annotations

import asyncio
import threading
import time
from collections import deque

from ..types import Frame

PIN_S = 10.0
PIN_MAX = 32


class FrameRing:
    def __init__(self, size: int = 8):
        self._frames: deque[Frame] = deque(maxlen=size)
        self._lock = threading.Lock()
        self._seq = 0
        self._pinned: dict[int, tuple[float, Frame]] = {}
        self.last_changed_t: float | None = None

    def push(self, frame: Frame, *, seq: int | None = None) -> Frame:
        with self._lock:
            self._seq = self._seq + 1 if seq is None else seq
            frame.seq = self._seq
            self._frames.append(frame)
            if frame.changed:
                self.last_changed_t = frame.t
        return frame

    def latest(self, n: int = 1) -> list[Frame]:
        with self._lock:
            return list(self._frames)[-n:] if n > 0 else []

    def newest(self) -> Frame | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    def get(self, seq: int) -> Frame | None:
        with self._lock:
            for f in self._frames:
                if f.seq == seq:
                    return f
            until, f = self._pinned.get(seq, (0.0, None))
            return f if until > time.monotonic() else None

    def pin(self, frame: Frame) -> None:
        with self._lock:
            now = time.monotonic()
            self._pinned.pop(frame.seq, None)
            self._pinned[frame.seq] = (now + PIN_S, frame)
            for seq, (until, _) in list(self._pinned.items()):
                if until <= now or len(self._pinned) > PIN_MAX:
                    del self._pinned[seq]

    @property
    def seq(self) -> int:
        return self._seq

    def changed_after(self, t: float) -> Frame | None:
        """First kept frame marked changed with capture time > t."""
        with self._lock:
            for f in self._frames:
                if f.changed and f.t > t:
                    return f
        return None

    async def wait_for(self, predicate, timeout: float, poll: float = 0.015) -> Frame | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            with self._lock:
                for f in self._frames:
                    if predicate(f):
                        return f
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(poll)

    async def wait_first(self, timeout: float = 5.0) -> Frame | None:
        return await self.wait_for(lambda f: True, timeout)

    async def wait_change_after(self, t: float, timeout: float) -> Frame | None:
        return await self.wait_for(lambda f: f.changed and f.t > t, timeout)
