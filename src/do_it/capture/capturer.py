"""Continuous change-gated capture loop on a background thread."""
from __future__ import annotations

import threading
import time
from typing import Callable

from PIL import Image

from ..clock import SessionClock, stamp
from ..types import DisplayGeometry, Frame
from .feed import Feed
from .gate import ChangeGate, encode_jpeg
from .ring import FrameRing


class Capturer:
    """Grabs the chosen display at up to `fps`, keeps changed (or heartbeat)
    frames, encodes them to JPEG and pushes them into a FrameRing."""

    def __init__(
        self,
        backend,
        display: DisplayGeometry,
        clock: SessionClock,
        ring: FrameRing | None = None,
        *,
        fps: float = 4.0,
        max_edge: int = 1280,
        jpeg_quality: int = 70,
        gate: ChangeGate | None = None,
        on_frame: Callable[[Frame], None] | None = None,
    ):
        self.backend = backend
        self.display = display
        self.clock = clock
        self.ring = ring or FrameRing()
        self.fps = fps
        self.max_edge = max_edge
        self.jpeg_quality = jpeg_quality
        self.gate = gate or ChangeGate()
        self.on_frame = on_frame
        self.feed = getattr(backend, "feed", None)
        self._publish = self.feed is None
        if self._publish:
            self.feed = Feed()
        self._ring_seen_seq = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stats = {"grabs": 0, "kept": 0, "errors": 0, "grab_ms": 0.0, "encode_ms": 0.0}
        self.last_error: str | None = None

    def capture_once(self) -> Frame | None:
        with self._lock:
            return self._capture()

    def snap(self) -> Frame:
        """The screen now, kept even when the gate would drop it: for a check that cannot wait for the heartbeat."""
        with self._lock:
            return self._capture(force=True)

    def catch_up(self) -> None:
        with self._lock:
            if self.feed.seq > self._ring_seen_seq:
                self._capture_or_record()

    def _capture_or_record(self) -> None:
        try:
            self._capture()
        except Exception as exc:
            self.stats["errors"] += 1
            self.last_error = str(exc)

    def _capture(self, force: bool = False) -> Frame | None:
        t = self.clock.now()
        t0 = time.monotonic()
        img: Image.Image = self.backend.grab(self.display, self.max_edge)
        t1 = time.monotonic()
        if self._publish:
            raw = self.feed.publish(img.width, img.height, img.convert("RGBX").tobytes(), t0)
            self._ring_seen_seq, img = raw.seq, raw.image()  # the published frame: masked where the island is
        else:
            self._ring_seen_seq = img.info["feed_seq"]
        self.stats["grabs"] += 1
        self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
        keep, changed, score = self.gate.check(img, t)
        if not keep and not force:
            # The screen still matches the newest kept frame: record that so the
            # observation clock measures real staleness, not gate hold time.
            newest = self.ring.newest()
            if newest is not None:
                newest.meta["verified_t"] = t
            return None
        jpeg = encode_jpeg(img, self.jpeg_quality)
        self.stats["encode_ms"] = round((time.monotonic() - t1) * 1000, 1)
        self.stats["kept"] += 1
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=self.display,
            changed=changed,
            diff=round(score, 2),
            meta={"grab_ms": self.stats["grab_ms"], "encode_ms": self.stats["encode_ms"], "backend": self.backend.name},
        )
        self.ring.push(frame)
        stamp("frame", seq=frame.seq, mono=self.clock.to_mono(t))
        if self.on_frame:
            self.on_frame(frame)
        return frame

    def _run(self) -> None:
        period = 1.0 / max(self.fps, 0.1)
        while not self._stop.is_set():
            start = time.monotonic()
            with self._lock:
                self._capture_or_record()
            elapsed = time.monotonic() - start
            self._stop.wait(max(0.0, period - elapsed))

    def start(self) -> "Capturer":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="do-it-capture", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
