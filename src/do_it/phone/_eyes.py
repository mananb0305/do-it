"""What the model sees of the phone, and when the screen has gone quiet. Private to do_it.phone.

StreamEyes reads Link.pictures() into a phone-only FrameRing; SnapEyes (the degraded channel) takes an adb screencap
when asked. Both give the same five things, so the session and the sink never ask which one they have.

The phone's frames are core Frames whose `display` is phone_display(size): origin 0, one point per pixel. So
Mapping.for_frame(frame) maps a phone pixel to itself (+0.5, act/mapping.py), the safeguard's envelope, the region
check and the aim check work unchanged, and the hands receive phone pixels. Only ink needs a second map (phone pixels
-> the mirror window), and that is _mirror.Mirror.mapping.

The mask is one choke point, as the laptop Feed's is: before a picture enters the ring, `withhold()` is read; when it
says why (an off-limits or rule-covered app is in front), a grey frame of the same size goes in instead, with
meta["withheld"] = why. The model, the sink and the reviewer never see that app's pixels.

Threads: StreamEyes runs one reader thread from start() to stop(). `settle` and `snap` block their caller (the sink
runs them with asyncio.to_thread). `newest` and `busy` are reads, any thread.
"""
from __future__ import annotations

import io
import math
import threading
import time
from collections import Counter, deque
from typing import Callable, Protocol

from PIL import Image, ImageChops

from ..capture.feed import Reaction
from ..capture.gate import ChangeGate, downscale, encode_jpeg
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..types import DisplayGeometry, Frame
from ._adb import Adb, AdbError
from ._link import Link
from ._wire import Size

PHONE_DISPLAY_ID = 0x70686F6E  # "phon": never a real monitor id; only for logs and Frame equality
QUIET_S = 0.15  # no change outside busy tiles for this long: settled
CAP_S = 1.2  # a screen that never goes quiet is returned as it is at this point
BUSY_GRID = (12, 26)  # columns, rows over the phone picture
BUSY_WINDOW_S = 1.0  # a tile that changed in most picture pairs over this long, with no act of Do It's, is busy
GREY = (128, 128, 128)
NOTHING_S = 0.4  # pictures came and nothing changed by then: the act had no visible effect (the stream is ~0.1 s late)
TILE_LEVEL = 3  # a tile changed when its mean grey (0..255) moved this much: a cursor blink, not encoder noise
NEAR_TILES = 1  # `near` judges quiet over its own tile and this many tiles around it
MIN_PAIRS = 4  # fewer picture pairs than this in the window: too few to call anything busy
KEEP_S = 3.0  # how long each picture's changed tiles are kept (BUSY_WINDOW_S before an act, CAP_S after it)
IDLE_SNAP_S = 0.35  # an alive stream that stays still this long on snap() is sampled via adb screencap instead
SNAP_SETTLE_S = 0.25

Box = tuple[int, int, int, int]  # x, y, w, h in phone frame pixels
Withhold = Callable[[], str]  # () -> "" when the phone may be seen, else why not (apps.Refusal.why of a hiding fence)


def phone_display(size: Size) -> DisplayGeometry:
    """The geometry every phone Frame carries: the picture is its own coordinate space."""
    return DisplayGeometry(PHONE_DISPLAY_ID, 0.0, 0.0, float(size.width), float(size.height), 1.0, is_main=False)


class Eyes(Protocol):
    ring: FrameRing
    video: bool  # a live stream (fast); False: one screencap per look (about 0.7 s), told to the model as a cap

    def start(self) -> None:
        """Begin filling `ring`. Idempotent."""
        ...

    def stop(self) -> None:
        """Stop the reader. Idempotent, any thread. The ring keeps its frames."""
        ...

    def newest(self) -> Frame | None:
        """The newest frame in the ring, None before the first."""
        ...

    def snap(self, timeout: float = 2.0) -> Frame:
        """A frame captured after this call began (the after-Yes check, an observe after a long idle). Blocking.
        Raises TimeoutError when none arrives."""
        ...

    def settle(self, since: float, near: tuple[float, float] | None = None) -> Reaction:
        """Wait from `since` (time.monotonic()) until the screen shows an effect and holds still for QUIET_S, or
        CAP_S passes. With `near` (phone pixels), quiet is judged around that point first. Busy tiles never count as
        change, so a playing preview does not hold every act to CAP_S. Blocking."""
        ...

    def busy(self) -> tuple[Box, ...]:
        """Tiles that keep changing on their own (a playing preview): the target-moved check and settle skip them.
        Accepted risk: a button that moved over a playing video is not caught."""
        ...


class StreamEyes:
    """Eyes over a Link. One reader thread: picture -> withhold? -> change gate (thumbnail difference, as
    capture/gate.py; a heartbeat frame every cfg.heartbeat_s) -> Frame -> ring. A size change (rotation) starts a new
    display, so a frame from before it is stale to the aim check.

    Every picture, kept or not, also leaves the set of BUSY_GRID tiles that changed since the picture before it. Settle
    and busy read those sets: settle waits on change outside the busy tiles, and busy is what kept changing while Do It
    was not acting (outside the last act, from its start until it settled)."""
    video = True

    def __init__(self, link: Link, ring_size: int, clock: SessionClock, withhold: Withhold,
                 adb: Adb | None = None, max_size: int = 0) -> None:
        self.link, self.clock, self.withhold = link, clock, withhold
        self.adb, self.max_size = adb, max_size
        self.ring = FrameRing(ring_size)
        self._new = threading.Condition()
        self._changes: deque[tuple[float, frozenset[tuple[int, int]]]] = deque()  # (picture mono, tiles changed)
        self._kept: tuple[float, Frame] | None = None  # the newest frame in the ring and its picture's mono
        self._snap_after: float | None = None  # a snap waits: keep the next picture after this whatever the gate says
        self._act = (math.inf, math.inf)  # Do It's last act: from its start until it settled
        self._ended = False
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._snap_gate = ChangeGate()
        self._snap_lock = threading.Lock()

    def start(self) -> None:
        with self._new:
            if self._reader is not None and self._reader.is_alive():
                return
            self._stop.clear()
            self._ended = False
            self._reader = threading.Thread(target=self._read, name="phone-eyes", daemon=True)
            self._reader.start()

    def stop(self) -> None:
        """The reader leaves at its next picture, or when the link ends."""
        self._stop.set()
        with self._new:
            self._new.notify_all()

    def newest(self) -> Frame | None:
        return self.ring.newest()

    def _read(self) -> None:
        gate, last, size = ChangeGate(), None, None
        try:
            for p in self.link.pictures():
                if self._stop.is_set():
                    break
                why = self.withhold()
                jpeg = grey(p.size) if why else p.jpeg
                small = _small(jpeg)
                cells = small.convert("L").resize(BUSY_GRID, Image.Resampling.BOX)
                t = self.clock.from_mono(p.mono)
                keep, changed, score = gate.check(small, t)
                new_display = p.size != size
                with self._new:
                    self._note(p.mono, _all_tiles() if new_display or last is None else _changed(last, cells))
                    snapped = self._snap_after is not None and p.mono > self._snap_after
                    if keep or new_display or snapped:
                        frame = Frame(jpeg, p.size.width, p.size.height, t, display=phone_display(p.size),
                                      changed=changed or new_display, diff=score, meta={"withheld": why} if why else {})
                        self.ring.push(frame)
                        self._kept = (p.mono, frame)
                        if snapped:  # a picture from before the snap was asked leaves it waiting
                            self._snap_after = None
                    self._new.notify_all()
                last, size = cells, p.size
        finally:
            with self._new:
                self._ended = True
                self._new.notify_all()

    def _note(self, mono: float, tiles: frozenset[tuple[int, int]]) -> None:
        """Lock held."""
        self._changes.append((mono, tiles))
        while self._changes[0][0] < mono - KEEP_S:
            self._changes.popleft()

    def snap(self, timeout: float = 2.0) -> Frame:
        asked = time.monotonic()
        wait_s = min(timeout, IDLE_SNAP_S) if self._kept is not None and self.adb is not None else timeout
        with self._new:
            self._snap_after = asked if self._snap_after is None else min(self._snap_after, asked)
            self._new.wait_for(lambda: self._kept is not None and self._kept[0] > asked or self._ended, wait_s)
            if self._kept is not None and self._kept[0] > asked:
                return self._kept[1]
            ended = self._ended
        # scrcpy only pushes H.264 frames when pixels change (and ffmpeg holds 1 frame waiting for the next NAL).
        # On a static/idle screen while the link is still alive, grab one adb screencap instead of reporting NO_PICTURE.
        if not ended and self.link.alive and self.adb is not None and self.max_size > 0:
            frame = grab_screencap(self.adb, self.max_size, self.clock, self.withhold, self.ring,
                                   self._snap_gate, self._snap_lock)
            with self._new:
                self._kept = (time.monotonic(), frame)
                self._snap_after = None
            return frame
        raise TimeoutError(f"no picture from the phone in {timeout:.1f} s")

    def settle(self, since: float, near: tuple[float, float] | None = None) -> Reaction:
        cap = since + CAP_S
        size = self.link.size
        with self._new:
            busy = self._busy(since)
            self._act = (since, math.inf)
            around = _around(near, size) if near is not None and size is not None else frozenset()
            while True:
                now = time.monotonic()
                after = [(mono, tiles - busy) for mono, tiles in self._changes if mono > since]
                changes = [mono for mono, tiles in after if tiles]
                near_changes = [mono for mono, tiles in after if tiles & around]
                quiet_from = near_changes[-1] if near_changes else changes[-1] if changes else None
                due = quiet_from + QUIET_S if quiet_from is not None else since + (NOTHING_S if after else CAP_S)
                due = min(due, cap)
                if now >= due or self._ended:
                    break
                self._new.wait(due - now)
            self._act = (since, now)
        first = changes[0] if changes else None
        return Reaction(None if first is None else round((first - since) * 1000, 1), round((now - since) * 1000, 1))

    def _busy(self, at: float) -> frozenset[tuple[int, int]]:
        """Tiles busy in the BUSY_WINDOW_S before `at`, leaving out the pictures of Do It's last act. Lock held."""
        start, end = self._act
        pairs = [tiles for mono, tiles in self._changes
                 if at - BUSY_WINDOW_S < mono <= at and not start <= mono <= end]
        return busy_tiles(pairs) if len(pairs) >= MIN_PAIRS else frozenset()

    def busy(self) -> tuple[Box, ...]:
        size = self.link.size
        with self._new:
            tiles = self._busy(time.monotonic())
        if size is None:
            return ()
        cols, rows = BUSY_GRID
        w, h = size.width / cols, size.height / rows
        return tuple((math.floor(c * w), math.floor(r * h), math.ceil(w), math.ceil(h)) for c, r in sorted(tiles))


class SnapEyes:
    """Eyes over adb screencap, for the degraded channel: newest() is the last snap, snap() takes one (scaled to
    max_size), settle() waits 250 ms and snaps once. busy() is always empty (two snaps are too far apart to tell)."""
    video = False

    def __init__(self, adb: Adb, ring_size: int, clock: SessionClock, withhold: Withhold, max_size: int) -> None:
        self.adb, self.clock, self.withhold, self.max_size = adb, clock, withhold, max_size
        self.ring = FrameRing(ring_size)
        self._gate = ChangeGate(heartbeat_s=0.0)
        self._lock = threading.Lock()

    def start(self) -> None:
        """Nothing runs between looks."""

    def stop(self) -> None:
        """Nothing runs between looks."""

    def newest(self) -> Frame | None:
        return self.ring.newest()

    def snap(self, timeout: float = 2.0) -> Frame:
        """`timeout` is adb's: a screencap that fails or hangs raises TimeoutError."""
        return grab_screencap(self.adb, self.max_size, self.clock, self.withhold, self.ring, self._gate, self._lock)

    def settle(self, since: float, near: tuple[float, float] | None = None) -> Reaction:
        time.sleep(max(0.0, since + SNAP_SETTLE_S - time.monotonic()))
        frame = self.snap()
        settled = round((time.monotonic() - since) * 1000, 1)
        return Reaction(settled if frame.changed else None, settled)

    def busy(self) -> tuple[Box, ...]:
        return ()


def grab_screencap(adb: Adb, max_size: int, clock: SessionClock, withhold: Withhold, ring: FrameRing,
                   gate: ChangeGate, lock: threading.Lock) -> Frame:
    """Take one adb screencap, scale to `max_size`, mask if withheld, and push into `ring`."""
    try:
        jpeg = adb.screencap()
    except AdbError as exc:
        raise TimeoutError(f"no screencap from the phone: {exc}") from exc
    t = clock.now()
    full = Image.open(io.BytesIO(jpeg))
    img = downscale(full, max_size)
    size = Size(*img.size)
    why = withhold()
    if why:
        jpeg, img = grey(size), Image.new("RGB", size, GREY)
    elif img is not full:
        jpeg = encode_jpeg(img)
    with lock:
        _, changed, score = gate.check(img, t)
        frame = Frame(jpeg, size.width, size.height, t, display=phone_display(size), changed=changed, diff=score,
                      meta={"withheld": why} if why else {})
        return ring.push(frame)


def grey(size: Size, quality: int = 70) -> bytes:
    """A uniform GREY JPEG of `size`: what goes into the ring while the app in front is withheld."""
    return encode_jpeg(Image.new("RGB", size, GREY), quality)


def busy_tiles(changes: list[frozenset[tuple[int, int]]], grid: tuple[int, int] = BUSY_GRID) -> frozenset[tuple[int, int]]:
    """Pure: the (column, row) tiles that changed in more than half of the consecutive picture pairs in `changes`
    (each the set of tiles that differed in one pair, already limited to BUSY_WINDOW_S and to pairs after Do It's
    last act)."""
    counts = Counter(tile for tiles in changes for tile in tiles)
    return frozenset(tile for tile, n in counts.items() if 2 * n > len(changes)
                     and 0 <= tile[0] < grid[0] and 0 <= tile[1] < grid[1])


def _small(jpeg: bytes) -> Image.Image:
    """The picture decoded at a fraction of its size (JPEG's DCT scaling): enough for the gate and the tiles."""
    img = Image.open(io.BytesIO(jpeg))
    img.draft("RGB", (BUSY_GRID[0] * 8, BUSY_GRID[1] * 8))
    return img.convert("RGB")


def _changed(a: Image.Image, b: Image.Image) -> frozenset[tuple[int, int]]:
    """The tiles whose mean grey moved by TILE_LEVEL or more between two BUSY_GRID-sized pictures."""
    cols = a.width
    diff = ImageChops.difference(a, b).tobytes()
    return frozenset((i % cols, i // cols) for i, d in enumerate(diff) if d >= TILE_LEVEL)


def _all_tiles() -> frozenset[tuple[int, int]]:
    return frozenset((c, r) for c in range(BUSY_GRID[0]) for r in range(BUSY_GRID[1]))


def _around(near: tuple[float, float], size: Size) -> frozenset[tuple[int, int]]:
    cols, rows = BUSY_GRID
    c, r = int(near[0] * cols / size.width), int(near[1] * rows / size.height)
    return frozenset((c + dc, r + dr) for dc in range(-NEAR_TILES, NEAR_TILES + 1)
                     for dr in range(-NEAR_TILES, NEAR_TILES + 1))
