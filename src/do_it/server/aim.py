"""Is the target of a model's click still where the model saw it? A page that loads late shifts under the pointer
between the look and the click; the click then lands on whatever moved there.

Right before a click the model planned, the patch confirm.moved() compares round a clicked point is cut from the
frame the model planned on and from the newest raw frame of the capture feed, and moved()'s calibrated rule decides.
A changed patch: the click is not sent and the batch ends, so the model looks again. Do It's own surfaces and the
real pointer are left out, as moved() and effect.still() leave them out. Standing orders fire through their own fresh
match and never come here.

Only a change from before the batch's own acts counts. Once an act of the batch has run, its later clicks are
compared with the screen as it was right before that first act: what changed after it is taken as the batch's own
doing (a menu it opened), which the model planned those clicks on. The effect watch cannot say so for a click, as it
judges none that moves the pointer."""
from __future__ import annotations

import asyncio
import time
from io import BytesIO

import numpy as np
from PIL import Image

from ..act.mapping import Mapping
from ..commands import MUTATING
from .confirm import STRONG, anchor_of, shot_box, target_box, target_changed

FRESH_S = 0.05  # a feed frame this new is the screen now; an older one from a polled backend is taken again
CLICKS = ("click", "double")
ACTS = MUTATING | {"move", "release"}  # what may change the screen: a pointer that moves may light a hover


class Aim:
    """One per sink. `planned`: the frame the model looked at, when the batch knows it; else each line's own frame.
    The planned frame is decoded once for all the clicks planned on it."""

    def __init__(self) -> None:
        self.planned = None
        self.said: str | None = None  # why a click was not sent: the batch ends there
        self.mark = None  # the feed frame right before the batch's first act: later changes are the batch's own
        self._look = self._frame = self._image = self._pointer = None

    def seen(self, s) -> None:
        """A batch of act lines was planned on the frame the model was last shown. Live mode streams frames and shows
        none, so there each line's own frame stands, as it does when the shown one is gone."""
        self.planned = s.ring.get(s.shown_seq) if s.live is None and s.shown_seq is not None else None

    async def check(self, s, cmd, frame) -> bool:
        """Before each act line: True when it is a click that must not be sent, as its target changed since the look
        and before the batch's first act."""
        frame = self.planned or frame
        if frame is not self._look:  # a new look (a planner's next turn): a new batch
            self._look, self.mark = frame, None
        if s.capture is None or cmd.verb not in ACTS:
            return False
        if cmd.verb not in CLICKS:
            self.mark = self.mark or s.capture.feed.latest()
            return False
        if await asyncio.to_thread(self.changed, s, cmd, frame):
            x, y = cmd.args["x"], cmd.args["y"]
            self.said = f"The target at {x:g},{y:g} changed before the click; look again."
            return True
        return False

    def told(self, lines: list[str]) -> str:
        """The one line for the model in place of the click's own, with the lines not run (the click first)."""
        return f"{self.said} Not run: {'; '.join(lines)}."

    def changed(self, s, cmd, frame) -> bool:
        """Can't tell (no feed frame, Do It's surfaces may be anywhere): False, the click goes as before."""
        m = Mapping.for_frame(frame)
        box = target_box(m, anchor_of(m.to_global(cmd.args["x"], cmd.args["y"]), frame, None))
        mine = s.ours(s.clock.to_mono(frame.t))
        if box is None or mine is None:
            return False
        feed = s.capture.feed
        now = self.mark
        if now is None:
            now = feed.latest()
            if now is None or time.monotonic() - now.capture_mono > FRESH_S and not streamed(s.capture):
                snap(s.capture)
                now = feed.latest()
            if now is None:
                return False
        if (now.width, now.height) != (frame.width, frame.height) or frame.display != s.capture.display:
            return True
        pointer = s.pointer_box()
        if self._frame is not frame:  # where the pointer is at the first click of a look is where the look shows it
            with Image.open(BytesIO(frame.jpeg)) as im:
                self._frame, self._image, self._pointer = frame, im.convert("RGB"), pointer
        before = np.asarray(self._image.crop(box), dtype=np.int16)
        after = np.frombuffer(now.pixels, np.uint8).reshape(now.height, now.width, 4)[box[1]:box[3], box[0]:box[2], :3].astype(np.int16)
        ignore = [shot_box(m, r) for r in [*mine, self._pointer, pointer] if r]
        animating = _animating_mask(feed.recent(), now, after, box)
        if not target_changed(before, after, box, ignore, mask=animating):
            self.mark = self.mark or now  # this click is the batch's first act
            return False
        snap(s.capture)  # the next look shows the change, even one the capture gate would hold until its heartbeat
        return True


def _crop_rgb(raw, box: tuple[int, int, int, int]) -> np.ndarray:
    return np.frombuffer(raw.pixels, np.uint8).reshape(raw.height, raw.width, 4)[box[1]:box[3], box[0]:box[2], :3].astype(np.int16)


def _animating_mask(recent: list, now, after: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray | None:
    """Pixels inside `box` that changed in 2+ consecutive transitions before/into `now` (e.g. a live video
    thumbnail in a bin), so previews do not block clicks while one-time UI shifts still do."""
    same = [f for f in recent if (f.width, f.height) == (now.width, now.height)]
    if len(same) < 3 or same[-1] is not now:
        return None
    crops = [_crop_rgb(f, box) for f in same[:-1]] + [after]
    counts = np.zeros(after.shape[:2], dtype=np.int16)
    for a, b in zip(crops, crops[1:]):
        counts += (np.abs(a - b).max(axis=2) > STRONG)
    return counts >= 2


def snap(capture) -> None:
    """A new capture into the feed and the ring. One that fails leaves the newest there is, as WireGate's does."""
    try:
        capture.snap()
    except Exception:
        pass


def streamed(capture) -> bool:
    """A backend that publishes into the feed itself (PipeWire) sends a frame on every change: its newest is the
    screen now however old it is. A polled one only has what the capture loop last grabbed."""
    return getattr(capture.backend, "feed", None) is capture.feed
