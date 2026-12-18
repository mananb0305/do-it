"""One question to the user, on the overlay, and the wait for the answer."""
from __future__ import annotations

import asyncio
import time
from io import BytesIO
from typing import Sequence

import numpy as np
from PIL import Image

from ..act.mapping import Mapping
from ..act.port import revoked
from ..control import (TALKING, Authority, Cause, ConfirmTicket, Expire, Hold, Interrupt, Lease, No, Phase, Release,
                       Transition, Vouch, Yes)
from ..ink import Bubble, Ink
from ..safety.safeguard import TEST_MODE
from ..types import Frame

Rect = tuple[float, float, float, float]
Box = tuple[int, int, int, int]  # x0, y0, x1, y1 in screenshot pixels

TEST_NOTE = "Testing: Do It will not do this."
CHECKING = "Checking"  # the card while the second model looks; Yes is not offered until it says safe
NO_OVERLAY = ("nothing here can ask the user: the question is shown by the Do It app (do-it app), "
              "so open it and ask again")
TEST_SHOW_S = 4.0  # how long a test-mode question stays up before it ends as no
TARGET_W, TARGET_H = 80.0, 36.0  # the ring round a clicked point
KEYS_BELOW_TOP = 8.0  # the card for a key press hangs this far under the top edge of the active window
RING_MARGIN = 8.0  # the ring is drawn outside the anchor; what is compared stays clear of it
STRONG = 40  # a pixel differs by more than this, 0 to 255, in some channel
MIN_PIXELS = 12
CARET_COLS = 4


def anchor_of(at: tuple[float, float] | None, frame: Frame, window: Rect | None) -> Rect:
    """What the ring goes round, in screen logical pixels: the point the act lands on. Keys land nowhere, so their
    anchor is a point near the top of the active window and gets no ring."""
    if at:
        return (at[0] - TARGET_W / 2, at[1] - TARGET_H / 2, TARGET_W, TARGET_H)
    if window:
        return (window[0] + window[2] / 2, window[1] + KEYS_BELOW_TOP, 0.0, 0.0)
    m = Mapping.for_frame(frame)
    return (m.origin_x + m.width_pt / 2, m.origin_y + 40, 0.0, 0.0)


def moved(before: Frame, after: Frame, anchor: Rect, ignore: Sequence[Rect] = ()) -> bool:
    """Did the target change between two looks at the screen? `ignore`: rectangles (screen logical pixels) where the
    real pointer was drawn into either frame.

    Decided on measurements of drawn page, caret, pointer and label changes encoded as the capture does. A pixel
    counts as changed above STRONG in any channel: JPEG noise and a hover tint stay under it, a changed label, a
    disabled button or a button that moved do not. Fewer than MIN_PIXELS of those is noise. A blinking caret is a
    strip at most CARET_COLS wide, a changed word spans more. The pointer is a sprite the size of a changed word, so
    only the compositor's own position for it can tell the two apart: without it the pointer reads as a change."""
    if before.width != after.width or before.height != after.height or before.display != after.display:
        return True
    if before.jpeg == after.jpeg:
        return False
    m = Mapping.for_frame(before)
    box = target_box(m, anchor)
    if box is None:
        return False

    def crop(f: Frame):
        with Image.open(BytesIO(f.jpeg)) as im:
            return np.asarray(im.convert("RGB").crop(box), dtype=np.int16)

    return target_changed(crop(before), crop(after), box, [shot_box(m, r) for r in ignore])


def shot_box(m: Mapping, r: Rect) -> Box:
    """A rectangle in screen logical pixels -> the screenshot pixels it covers, clipped to the shot."""
    sx, sy = m.shot_w / m.width_pt, m.shot_h / m.height_pt
    x, y = r[0] - m.origin_x, r[1] - m.origin_y
    return (max(0, round(x * sx)), max(0, round(y * sy)), min(m.shot_w, round((x + r[2]) * sx)),
            min(m.shot_h, round((y + r[3]) * sy)))


def target_box(m: Mapping, anchor: Rect) -> Box | None:
    """The screenshot pixels compared for a target: its anchor less the ring's margin. None when nothing is left."""
    box = shot_box(m, (anchor[0] + RING_MARGIN, anchor[1] + RING_MARGIN, anchor[2] - 2 * RING_MARGIN,
                       anchor[3] - 2 * RING_MARGIN))
    return box if box[2] > box[0] and box[3] > box[1] else None


def target_changed(before: np.ndarray, after: np.ndarray, box: Box, ignore: Sequence[Box] = (),
                   mask: np.ndarray | None = None) -> bool:
    """moved()'s rule on the pixels of `box` (H x W x 3, int16) in two pictures; `ignore`: screenshot boxes;
    `mask`: boolean pixel mask of continuously animating preview pixels to exclude."""
    changed = np.abs(before - after).max(axis=2) > STRONG
    if mask is not None:
        changed &= ~mask
    for x0, y0, x1, y1 in ignore:
        changed[max(0, y0 - box[1]):max(0, y1 - box[1]), max(0, x0 - box[0]):max(0, x1 - box[0])] = False
    columns = np.flatnonzero(changed.any(axis=0))
    return changed.sum() >= MIN_PIXELS and columns[-1] - columns[0] + 1 > CARET_COLS


def reason(t: Transition) -> Lease | str:
    """What ended the question: a fresh lease for yes, otherwise why not, in words the model can act on."""
    match t.why:
        case Yes():
            return t.lease
        case Expire():
            return "the request ended before the user answered"
        case No(why=why):
            return why
        case Cause(interrupt=Interrupt.TALK_PRESS):
            return TALKING
        case Cause(source=source):
            return f"stopped with {source.value}"
    return "the question ended"


class Asker:
    def __init__(self, authority: Authority, timeout_s: float) -> None:
        self.authority, self.timeout_s = authority, timeout_s
        self._left: asyncio.Future | None = None
        self._ticket = 0
        self._heard = False

    def hear(self, t: Transition) -> None:
        if (t.before.phase is Phase.CONFIRMING and t.after.phase is not Phase.CONFIRMING and t.before.ticket
                and t.before.ticket.id == self._ticket and self._left and not self._left.done()):
            self._left.set_result(t)

    async def ask(self, ink: Ink | None, lease: Lease, text: str, anchor: tuple[float, float, float, float],
                  accept: bool, review: asyncio.Future | None = None) -> Lease | str:
        """A fresh lease when the user says yes, else the reason it is no. `accept` False: test mode, which only
        shows the question. `review`: a future of the second model's Review. The card says "Checking" and offers no
        Yes until it says safe, and a no from it ends the question with its reason."""
        if ink is None or not ink.answers:
            return NO_OVERLAY
        if not self._heard:
            self.authority.subscribe(self.hear, asyncio.get_running_loop())
            self._heard = True
        seconds = self.timeout_s if accept else TEST_SHOW_S
        since = time.monotonic()
        if review is not None and review.done() and review.result().verdict == "unsafe":
            return f"the second look says no: {review.result().reason}"
        checking = accept and review is not None and not review.done()
        held = self.authority.post(Hold(lease.epoch, ConfirmTicket(accept and not checking, checking)))
        if held.after is held.before or (ticket := held.after.ticket) is None:
            return revoked(lease)
        self._ticket, left = ticket.id, asyncio.get_running_loop().create_future()
        self._left = left
        shown = text if accept else f"{text}\n{TEST_NOTE}"
        deadline = ink.clock() + seconds
        ink.show_bubble(Bubble(anchor, f"{text}\n{CHECKING}" if checking else shown, deadline, seconds, ticket.id,
                               accept and not checking))
        watcher = asyncio.ensure_future(self.vouch(ink, ticket.id, review, Bubble(
            anchor, shown, deadline, seconds, ticket.id, accept))) if checking else None
        handed = False
        try:
            await asyncio.wait({left}, timeout=seconds)
            if not left.done():
                no = f"no answer in {seconds:.0f} s" if accept else TEST_MODE
                self.authority.post(No(ticket.id, no))
            t = await left
            answer = TEST_MODE if not accept and isinstance(t.why, No) else reason(t)  # words over it too: still test mode
            handed = isinstance(answer, Lease)
            return answer
        finally:
            self._left = None
            if watcher:
                watcher.cancel()
            ink.show_bubble(None)
            now = self.authority.state
            if now.ticket and now.ticket.id == ticket.id:
                self.authority.post(No(ticket.id, "the question was dropped"))
            elif not handed and now.phase is Phase.ACTING and now.confirmed_mono >= since:
                self.authority.post(Release(now.epoch))  # a yes that landed as this call was cancelled

    async def vouch(self, ink: Ink, ticket: int, review: asyncio.Future, card: Bubble) -> None:
        r = await asyncio.shield(review)  # the other acts of the batch read this future: the card closing must not end it
        if r.verdict == "unsafe":
            self.authority.post(No(ticket, f"the second look says no: {r.reason}"))
        elif (held := self.authority.post(Vouch(ticket)).after.ticket) and held.id == ticket and held.accept:
            ink.show_bubble(card)
