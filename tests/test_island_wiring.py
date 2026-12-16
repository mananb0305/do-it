"""The island's board where the rest of Do It reads it: the guard's refusal, the takeover filter, the capture mask,
the session's live numbers and its own-pixels question. No GTK, no desktop."""
from types import SimpleNamespace

from do_it.act.events import DryRunBackend, OSEvent
from do_it.act.interrupt import UserInputMonitor, counts_as_takeover
from do_it.act.port import InputPort
from do_it.capture.feed import MASK_GREY, Feed, paint
from do_it.config import Config
from do_it.control import Interrupt
from do_it.island import Footprint, IslandBoard
from do_it.island.board import REFUSAL
from do_it.island.motion import Rect
from do_it.news import IslandFacts
from do_it.server.session import Session

PILL = Rect(780, 2, 360, 26)
BOUND = Rect(768, 0, 384, 40)


def board_with(hovered=False, t=1.0):
    board, pen = IslandBoard.open()
    pen.publish(Footprint(t, PILL, BOUND, hovered))
    return board, pen


def test_the_port_refuses_a_press_on_the_island_with_the_islands_own_reason_and_lets_a_move_cross_it():
    port = InputPort(DryRunBackend(), live=False)
    assert port._refusal(OSEvent("mouse_down", 900, 10), (900, 10), None) is None, "no island: nothing refused"
    port.island, _ = board_with()
    assert port._refusal(OSEvent("mouse_down", 900, 10), (900, 10), None) == REFUSAL
    assert port._refusal(OSEvent("scroll", 900, 10), (900, 10), None) == REFUSAL
    assert port._refusal(OSEvent("mouse_move", 900, 10), (900, 10), None) is None
    assert port._refusal(OSEvent("mouse_down", 900, 300), (900, 300), None) is None


def test_the_users_hand_on_the_island_is_not_a_takeover_but_a_key_always_is():
    assert counts_as_takeover("mouse_down", on_island=False) and counts_as_takeover("key_down", on_island=True)
    assert not counts_as_takeover("mouse_down", on_island=True) and not counts_as_takeover("scroll", on_island=True)


def test_moving_the_mouse_or_scrolling_is_not_a_takeover_unless_do_it_holds_a_button():
    for kind in ("mouse_move", "mouse_drag", "scroll"):
        assert not counts_as_takeover(kind, on_island=False), kind
        assert counts_as_takeover(kind, on_island=False, holding=True), f"{kind} while Do It holds a button drags"
    assert counts_as_takeover("mouse_down", on_island=False) and counts_as_takeover("unicode", on_island=False)
    seen, holding = [], [False]
    mon = UserInputMonitor(seen.append, holding=lambda: holding[0])
    mon.handle("mouse_move", None, tagged=False, now=1.0)
    mon.handle("scroll", None, tagged=False, now=1.1)
    assert seen == [] and mon.moved_at == 1.1, "the pointer is free: motion is only remembered, for the borrow"
    mon.handle("mouse_move", None, tagged=True, now=1.2)
    assert mon.moved_at == 1.1, "Do It's own motion (the warp back included) is never the user's"
    holding[0] = True
    mon.handle("mouse_move", None, tagged=False, now=1.3)
    mon.handle("mouse_down", None, tagged=False, now=1.4)
    assert [(c.interrupt, c.kernel_mono) for c in seen] == [(Interrupt.TAKEOVER, 1.3), (Interrupt.TAKEOVER, 1.4)]
    seen, on = [], [True]
    mon = UserInputMonitor(seen.append, on_island=lambda: on[0])
    mon.handle("mouse_down", None, tagged=False, now=1.0)
    mon.handle("mouse_move", None, tagged=False, now=1.1)
    assert seen == [], "pressing Stop or Yes on the island does not pause the task"
    mon.handle("key_down", "a", tagged=False, now=1.2)
    on[0] = False
    mon.handle("mouse_down", None, tagged=False, now=1.3)
    assert [c.interrupt for c in seen] == [Interrupt.TAKEOVER, Interrupt.TAKEOVER]


def test_the_feed_paints_the_island_grey_in_every_frame_and_copies_nothing_when_there_is_nothing_to_paint():
    w, h = 4, 3
    pixels = bytes(range(w * h * 4))
    assert paint(pixels, w, h, ()) is pixels and paint(pixels, w, h, [(9, 9, 2, 2)]) is pixels
    out = paint(pixels, w, h, [(-1, 1, 3, 5)])  # clipped to the frame
    rows = [bytes(out[y * w * 4:(y + 1) * w * 4]) for y in range(h)]
    assert rows[0] == pixels[:w * 4]
    assert rows[1][:8] == rows[2][:8] == MASK_GREY * 2 and rows[1][8:] == pixels[w * 4 + 8:w * 8]
    asked = []
    feed = Feed(mask=lambda mono, fw, fh: asked.append((mono, fw, fh)) or ((0, 0, 1, 1),))
    frame = feed.publish(w, h, pixels, 5.0)
    assert asked == [(5.0, w, h)] and bytes(frame.pixels[:4]) == MASK_GREY and bytes(frame.pixels[4:8]) == pixels[4:8]


def session():
    return Session(Config(provider="fake", decider="fake"), drive=True, app=False)


def test_the_session_reads_its_live_numbers_in_one_go():
    s = session()
    assert s.island_facts() == IslandFacts()
    s.planned = ("Clicked Compose", "Clicked Send")
    s.running = SimpleNamespace(confirmed=["click 1 2"])
    s.safeguard.awaiting = 1
    assert s.island_facts() == IslandFacts(("Clicked Compose", "Clicked Send"), 1, reviewing=True)
    s.reflex = SimpleNamespace(ended=None, actions=4, order=SimpleNamespace(line='click like 4 5 "Like"'))
    facts = s.island_facts()
    assert (facts.order, facts.ordered) == (4, "Clicked Like")


def test_our_own_pixels_are_one_board_the_island_and_the_tag_both_on_it():
    s = session()
    assert s.ours(0.0) == [] and not s.on_island()
    s.island.place("tag", (600.0, 300.0, 150.0, 60.0))
    assert s.ours(0.0) == [(600.0, 300.0, 150.0, 60.0)]
    board, pen = board_with(hovered=True)
    board.place("tag", (600.0, 300.0, 150.0, 60.0))
    s.island = board
    assert s.ours(1.0) == [(768, 0, 384, 40), (600.0, 300.0, 150.0, 60.0)]
    pen.publish(Footprint(2.0, None, None, False))
    board.place("tag", None)
    assert s.ours(1.5) == [(768, 0, 384, 40)], "the island was there when the act began"
    assert s.ours(2.5) == []
