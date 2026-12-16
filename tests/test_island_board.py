"""Where the island is, for those who must stay out of its way: the guard's refusal, the capture's mask and the
takeover filter, all read from one board the view alone writes. No GTK."""
import threading

from do_it.island import NOTHING, Footprint, IslandBoard
from do_it.island.board import KEEP_S, LAG_S
from do_it.island.motion import Rect

PILL = Rect(780, 2, 360, 26)
BOUND = Rect(768, 0, 384, 40)
CARD_BOUND = Rect(728, 0, 464, 112)


def test_nothing_answers_not_in_the_way():
    board, _pen = IslandBoard.open()
    assert board.now == NOTHING
    assert board.refusal("mouse_down", (960, 10)) is None
    assert not board.user_on_island((100, 100)) and board.masked(5.0) == ()


def test_hover_counts_only_when_the_user_put_the_pointer_there():
    board, pen = IslandBoard.open()
    pen.publish(Footprint(1.0, PILL, BOUND, hovered=True))
    assert board.user_on_island(agent_at=(100, 500))
    assert board.user_on_island(agent_at=None)
    assert not board.user_on_island(agent_at=(900, 10)), "the agent parked it there: the user's nudge is a takeover"
    pen.publish(Footprint(1.1, PILL, BOUND, hovered=False))
    assert not board.user_on_island(agent_at=(100, 500))


def test_the_agent_may_cross_the_island_but_never_press_drag_or_scroll_on_it():
    board, pen = IslandBoard.open()
    pen.publish(Footprint(1.0, PILL, BOUND, False))
    for kind in ("mouse_down", "mouse_drag", "scroll"):
        assert "status island" in board.refusal(kind, (900, 10))
    for kind in ("mouse_move", "mouse_up", "key_down"):
        assert board.refusal(kind, (900, 10)) is None
    assert board.refusal("mouse_down", (900, 400)) is None and board.refusal("mouse_down", None) is None


def test_a_frame_is_masked_with_every_bound_live_in_the_lag_before_it_was_grabbed():
    board, pen = IslandBoard.open()
    pen.publish(Footprint(1.0, PILL, BOUND, False))
    pen.publish(Footprint(1.2, None, CARD_BOUND, False))
    assert board.masked(1.1) == (BOUND,)
    assert board.masked(1.2 + LAG_S / 2) == (BOUND, CARD_BOUND), "the old shape may still be in that frame"
    assert board.masked(1.2 + LAG_S * 2) == (CARD_BOUND,)
    pen.publish(Footprint(3.0, None, None, False))
    assert board.masked(3.0 + LAG_S / 2) == (CARD_BOUND,)
    assert board.masked(3.0 + LAG_S * 2) == ()


def test_a_whole_task_under_one_shape_is_one_still_mask():
    board, pen = IslandBoard.open()
    for i in range(20):
        pen.publish(Footprint(1.0 + i * 0.3, PILL, BOUND, i % 2 == 0))
    assert {board.masked(1.0 + i * 0.1) for i in range(60)} == {(BOUND,)}


def test_the_history_keeps_only_what_a_late_capture_may_still_need():
    board, pen = IslandBoard.open()
    for i in range(200):
        pen.publish(Footprint(i * 0.01, PILL, Rect(i, 0, 10, 10), False))
    assert len(board._history) <= KEEP_S / 0.01 + 2
    assert board.masked(1.99) == (Rect(199, 0, 10, 10),) or Rect(199, 0, 10, 10) in board.masked(1.99)


def test_readers_on_other_threads_always_see_a_whole_footprint():
    board, pen = IslandBoard.open()
    stop, seen = threading.Event(), []

    def read():
        while not stop.is_set():
            fp = board.now
            seen.append((fp.drawn is None) == (fp.bound is None))
            board.masked(fp.t)

    readers = [threading.Thread(target=read) for _ in range(3)]
    for r in readers:
        r.start()
    for i in range(3000):
        pen.publish(Footprint(i * 0.001, PILL if i % 2 else None, BOUND if i % 2 else None, False))
    stop.set()
    for r in readers:
        r.join()
    assert seen and all(seen)
