"""Do It's drawn cursor glides to each pointer act, and the act borrows the user's real pointer and puts it back."""
import asyncio
import math
import threading
import time

import pytest

from do_it.act import glide
from do_it.act.borrow import PATIENCE_S, STILL_S, Borrow
from do_it.act.events import OSEvent
from do_it.commands import parse_line
from do_it.control import Asked, Cause, Grant, Interrupt, Release, Source
from permit import allowed
from test_port import FRAME, SlowHand, desk

HOME = (900.0, 500.0)


# ------------------------------------------------------------------ the glide
def test_the_glide_takes_longer_the_further_it_goes_about_120_ms_for_a_hop_and_350_across_a_screen():
    times = [glide.travel_s(d) for d in (0.5, 10, 40, 200, 800, 2560, 5120)]
    assert times[0] == 0, "a pointer already there does not move"
    assert times[1:] == sorted(times[1:])
    assert 0.1 <= glide.travel_s(40) <= 0.14 and 0.3 <= glide.travel_s(2560) <= glide.LONGEST_S == 0.35
    assert all(glide.travel_s(d, fast=True) <= glide.FAST_S == 0.03 for d in (10, 400, 2560))


@pytest.mark.parametrize("a, b", [((0, 0), (1000, 0)), ((1000, 0), (0, 0)), ((10, 900), (600, 40)),
                                  ((300, 300), (300, 320)), ((0, 0), (2560, 1440))])
def test_the_glide_eases_along_a_slight_bounded_arc_and_never_passes_its_target(a, b):
    g = glide.Glide.to(a, b, 10.0)
    d = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d
    along, side = [], []
    for i in range(201):
        x, y = g.at(10.0 + g.dur_s * i / 200)
        along.append((x - a[0]) * ux + (y - a[1]) * uy)
        side.append(abs(-(x - a[0]) * uy + (y - a[1]) * ux))
    assert g.at(9.0) == g.at(10.0) == a and g.at(10.0 + g.dur_s) == g.at(99.0) == b
    assert all(q >= p - 1e-9 for p, q in zip(along, along[1:])), "progress never goes back"
    assert max(along) <= d + 1e-9, "no overshoot to settle back from"
    assert max(side) <= min(glide.ARC * d, glide.ARC_MAX) + 1e-9 and side[0] < 1e-9 and side[-1] < 1e-9
    if abs(b[0] - a[0]) > abs(b[1] - a[1]):
        mid = g.at(10.0 + g.dur_s / 2)
        assert mid[1] < a[1] + (b[1] - a[1]) / 2, "a sideways hop bows upwards"
    steps = [math.dist(g.at(10.0 + g.dur_s * i / 200), g.at(10.0 + g.dur_s * (i + 1) / 200)) for i in range(200)]
    assert steps[0] < steps[100] and steps[-1] < steps[100], "it starts and stops softly"


def test_the_cursor_shows_until_a_moment_after_its_last_act():
    g = glide.Glide.to((0, 0), (100, 0), 5.0)
    assert glide.showing(g, None, 5.0) and glide.showing(g, None, g.end + glide.IDLE_S - 0.01)
    assert not glide.showing(g, None, g.end + glide.IDLE_S)
    assert glide.showing(g, g.end + 3, g.end + 3 + glide.IDLE_S - 0.01) and not glide.showing(None, None, 0.0)


# ------------------------------------------------------------------ the borrow
class Desk:
    """The user's pointer, their hand, and the window with the keyboard, all writing to one log."""

    def __init__(self, port, hand, moved_at=None):
        self.log, self.at, self.moved = [], HOME, moved_at
        self.focus_calls = []
        hand.log = self.log
        post = hand.post

        def posting(e):
            post(e)
            self.log.append((e.kind, None if e.x is None else (round(e.x, 1), round(e.y, 1))))
            if e.kind in ("mouse_move", "mouse_drag"):
                self.at = (e.x, e.y)

        hand.post = posting
        port.hand = Borrow(self.where, lambda: self.moved, self)
        port.aimed = lambda: None  # a cursor is drawn (the app's layer)

    def where(self):
        self.log.append("where")
        return self.at

    def before(self):
        self.log.append("before")
        return "0xact"

    def after(self, was):
        self.log.append(("after", was))


def act(port, lease, line):
    return asyncio.run(port.execute(allowed(lease), parse_line(line), FRAME))


def target(line):
    from do_it.act.mapping import Mapping

    a = parse_line(line).args
    x, y = Mapping.for_frame(FRAME).to_global(a["x"], a["y"])
    return round(x, 1), round(y, 1)


def test_a_click_glides_waits_for_the_users_pointer_to_be_still_borrows_it_and_puts_it_back():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    began = time.monotonic()
    d = Desk(port, hand, moved_at=began - 0.03)  # the user's hand stopped 30 ms ago
    r = act(port, lease, "click 400 300")
    to = target("click 400 300")
    assert r.error is None
    assert d.log == ["where", "where", ("mouse_move", to), ("mouse_down", to), ("mouse_up", to),
                     "before", ("mouse_move", HOME), ("after", "0xact")], \
        "where the cursor sets off from, then wait, remember, move, act, put back"
    first = hand.posted[0][1]
    assert first >= port.glide.end and first >= began - 0.03 + STILL_S, "it acts when the cursor arrives, not before"
    assert port.glide.a == HOME and port.glide.b == to, "the cursor sets off from the user's pointer the first time"
    assert port.at == to and port.loan is None and d.at == HOME
    assert port.press[1] == to, "the press is there for its ripple"


def test_a_hand_that_never_stops_moving_delays_an_act_by_the_patience_at_most():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    stop = threading.Event()

    def wiggle():
        while not stop.is_set():
            d.moved = time.monotonic()
            time.sleep(0.005)

    threading.Thread(target=wiggle, daemon=True).start()
    began = time.monotonic()
    try:
        assert act(port, lease, "click 400 300").error is None
    finally:
        stop.set()
    took = hand.posted[0][1] - began
    assert PATIENCE_S - 0.01 <= took <= PATIENCE_S + 0.1


def test_keys_and_typing_never_touch_the_pointer():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    for line in ("type hello", "press ctrl+a", "hold shift", "release shift"):
        assert act(port, lease, line).error is None
    assert not [x for x in d.log if x == "where" or isinstance(x, tuple) and x[0].startswith("mouse")]
    assert port.glide is None and port.loan is None


def test_the_pointer_goes_back_when_the_act_fails_midway():
    class Breaks(SlowHand):
        def post(self, e):
            if e.kind == "mouse_down":
                raise OSError("the compositor hung up")
            super().post(e)

    hand = Breaks(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    with pytest.raises(OSError):
        act(port, lease, "click 400 300")
    assert d.log[-3:] == ["before", ("mouse_move", HOME), ("after", "0xact")] and port.loan is None


def test_a_stop_in_the_middle_of_a_drag_lets_go_and_puts_the_pointer_back():
    hand = SlowHand(0)
    port, authority, lease = desk(hand)
    d = Desk(port, hand)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=act(port, lease, "drag 100 100 600 400")))
    t.start()
    while not any(k == "mouse_drag" for k, _ in hand.kinds):
        time.sleep(0.001)
    authority.interrupt(Cause(Interrupt.STOP, Source.STOP_BUTTON))
    t.join(3)
    assert out["r"].error and port.held.button is None and port.loan is None
    moves = [x for x in d.log if isinstance(x, tuple) and x[0] == "mouse_move"]
    assert moves[-1] == ("mouse_move", HOME)
    ups = [i for i, x in enumerate(d.log) if isinstance(x, tuple) and x[0] == "mouse_up"]
    assert ups and ups[-1] < d.log.index(("mouse_move", HOME)), "the button goes up before the pointer goes home"


def test_a_hover_keeps_the_pointer_until_the_next_act_puts_it_back():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    act(port, lease, "move 400 300")
    assert port.loan is not None and port.loan.kept and d.at == target("move 400 300"), "a hover needs it to stay"
    act(port, lease, "click 500 300")
    assert d.log.count("where") == 2, "one read to set the cursor off, one to borrow: the kept loan is the same loan"
    assert d.at == HOME and port.loan is None


def test_a_user_who_moves_their_pointer_off_a_hover_has_it_back_and_nothing_is_put_back():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    act(port, lease, "move 400 300")
    d.moved, n = time.monotonic(), len(hand.posted)
    port.give_back()
    assert len(hand.posted) == n and port.loan is None


def test_a_user_who_nudges_the_pointer_during_an_act_gets_it_back_where_they_left_it_plus_the_nudge():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    post = hand.post

    def nudged(e):
        post(e)
        if e.kind == "mouse_down":
            d.moved, d.at = time.monotonic(), (d.at[0] + 5, d.at[1] - 3)

    hand.post = nudged
    act(port, lease, "click 400 300")
    assert d.at == pytest.approx((HOME[0] + 5, HOME[1] - 3))


def test_hold_and_release_mouse_press_where_do_its_cursor_is_and_keep_the_pointer_between():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    act(port, lease, "click 400 300")
    to = target("click 400 300")
    act(port, lease, "hold mouse")
    assert d.log[-1] == ("mouse_down", to) and port.loan.kept, "not where the user's pointer is"
    act(port, lease, "move 600 300")
    assert port.loan.kept and d.at == pytest.approx(target("move 600 300"), abs=0.06)
    act(port, lease, "release mouse")
    assert d.log[-3:] == ["before", ("mouse_move", HOME), ("after", "0xact")] and port.loan is None
    assert ("mouse_up", target("move 600 300")) in d.log


def test_without_a_borrow_the_port_acts_as_before_and_with_no_cursor_drawn_it_does_not_wait_for_one():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    began = time.monotonic()
    assert act(port, lease, "click 400 300").error is None
    assert [k for k, _ in hand.kinds] == ["mouse_move", "mouse_down", "mouse_up"] and port.loan is None
    assert hand.posted[0][1] - began < 0.03, "do-it mcp --live has no cursor to wait for"
    assert port.glide.b == target("click 400 300")


def test_a_reflex_click_borrows_and_puts_back_each_time():
    from stage import Stage

    with Stage([(40, 40, 60, 60, (30, 110, 235))]) as s:
        d = Desk(s.port, s.hand)
        s.start("reflex click like 70 70 fastest 1 times for 2s")
        assert s.running.wait(3)
        kinds = [x if isinstance(x, str) else x[0] for x in d.log]
        assert kinds == ["where", "where", "mouse_move", "mouse_down", "mouse_up", "before", "mouse_move", "after"]
        assert d.at == HOME


def test_the_borrow_waits_and_reads_in_the_right_order():
    clock = [10.0]
    b = Borrow(lambda: HOME, lambda: 9.99, clock=lambda: clock[0])
    assert b.wait_s(10.0, 10.2) == pytest.approx(0.2), "the cursor's glide is the longer wait"
    assert b.wait_s(10.0, 10.0) == pytest.approx(9.99 + STILL_S - 10.0)
    assert b.wait_s(9.0, 9.0) == 0, "past its patience it goes ahead"
    loan = b.take()
    assert loan.home == HOME and not b.taken_back(loan) and b.home(loan, (1, 1)) == HOME
    broken = Borrow(lambda: (_ for _ in ()).throw(OSError("gone")), lambda: None)
    assert broken.take() is None, "a pointer it cannot read is not borrowed"


def test_hyprland_gives_the_keyboard_back_only_when_the_warp_home_took_it(monkeypatch):
    from do_it.linux import hyprland

    log, active = [], ["0xclicked"]
    monkeypatch.setattr(hyprland, "ask", lambda cmd, path=None: log.append(cmd) or {"address": active[0]})
    monkeypatch.setattr(hyprland, "order", lambda cmd, path: log.append(cmd) or "ok")
    keeper = hyprland.KeyboardStays(lambda: log.append("sync"), "/sock")
    was = keeper.before()
    keeper.after(was)
    assert log == ["sync", "j/activewindow", "sync", "j/activewindow"], "nothing to give back"
    log.clear()
    was = keeper.before()
    active[0] = "0xusers"  # follow_mouse moved it with the pointer
    keeper.after(was)
    assert log[-1] == '/dispatch hl.dsp.focus({ window = "address:0xclicked" })', "the Lua form Hyprland 0.57 takes"


@pytest.mark.parametrize("follow, warps, needed", [(1, True, True), (0, True, False), (2, True, False),
                                                   (1, False, False)])
def test_hyprland_keeps_the_keyboard_only_where_the_pointer_takes_it_and_focusing_does_not_warp(
        monkeypatch, follow, warps, needed):
    from do_it.linux import hyprland

    options = {"j/getoption input:follow_mouse": {"int": follow}, "j/getoption cursor:no_warps": {"bool": warps}}
    monkeypatch.setattr(hyprland, "ask", lambda cmd, path=None: options[cmd])
    assert hyprland.KeyboardStays.needed("/sock") is needed


def test_the_virtual_input_backend_syncs_through_its_session():
    from do_it.linux.inject import PortalBackend

    calls = []

    class Session:
        closed = False

        def sync(self):
            calls.append("sync")

    PortalBackend(Session()).sync()
    assert calls == ["sync"]
    PortalBackend(type("Plain", (), {"closed": False})()).sync()  # a portal session has none: nothing to wait for


def test_release_held_alone_puts_the_pointer_back():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    d = Desk(port, hand)
    port.emit(allowed(lease), OSEvent("mouse_down", 50, 50))
    assert port.loan is not None
    port.release_held()
    assert d.log[-3:] == ["before", ("mouse_move", HOME), ("after", "0xact")]


def test_the_session_lends_through_hyprland_and_gives_the_pointer_back_when_the_request_ends(monkeypatch):
    from types import SimpleNamespace

    from do_it.config import Config
    from do_it.linux import hyprland
    from do_it.server.session import Session

    monkeypatch.setattr(hyprland, "cursor_at", lambda path=None: HOME)
    monkeypatch.setattr(hyprland.KeyboardStays, "needed", classmethod(lambda cls, path: True))
    s = Session(Config(provider="fake", decider="fake"), drive=True, app=False)
    s.input = SimpleNamespace(sync=lambda: None)
    s.monitor = SimpleNamespace(moved_at=None)
    hand = s.lender("/sock")
    assert isinstance(hand.focus, hyprland.KeyboardStays) and hand.where() == HOME and hand.moved_at() is None
    s.monitor.moved_at = 7.0
    assert hand.moved_at() == 7.0, "the user's hand, as the input monitor last saw it move"
    hand.focus = None
    backend = SlowHand(0)
    s.port.use(backend)
    s.port.hand = hand
    s.authority.post(Asked(time.monotonic()))
    lease = s.authority.post(Grant()).lease
    asyncio.run(s.port.execute(allowed(lease), parse_line("move 400 300"), FRAME))
    assert s.port.loan.kept and not s.holding()
    s.authority.post(Release(lease.epoch))
    s.end_request()
    assert s.port.loan is None and backend.posted[-1][0].x == HOME[0], "the hover's pointer goes home with the request"
