import asyncio
import threading
import time

import pytest

from do_it.act.events import OSEvent
from permit import allowed
from do_it.act.port import ExecResult, InputPort, InputRefused, Revoked
from do_it.commands import parse_line
from do_it.control import Asked, Authority, Cause, Grant, Interrupt, Phase, Source
from do_it.types import DisplayGeometry, Frame

STOP = Cause(Interrupt.STOP, Source.ESC_TWICE)
FRAME = Frame(b"", 1280, 831, 0.0, display=DisplayGeometry(1, 0, 0, 1512, 982))


class SlowHand:
    name = "slow"
    mod_hold_ms = 0

    def __init__(self, write_s=0.0002):
        self.write_s = write_s
        self.posted: list[tuple[OSEvent, float]] = []

    def ensure_open(self):
        pass

    def release_all(self):
        pass

    def post(self, e):
        time.sleep(self.write_s)
        self.posted.append((e, time.monotonic()))

    @property
    def kinds(self):
        return [(e.kind, e.key or e.button) for e, _ in self.posted]


def desk(hand, guard=None):
    port = InputPort(hand, guard=guard)
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    lease = authority.post(Grant()).lease
    return port, authority, lease


def wait_for(cond, what, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, what
        time.sleep(0.0005)


def test_no_write_after_interrupt_returns_while_eight_threads_hammer_the_port():
    for i in range(200):
        hand = SlowHand()
        port, authority, lease = desk(hand)
        port.emit(allowed(lease), OSEvent("key_down", key="shift"))
        refused = []

        def hammer(n):
            while True:
                try:
                    port.emit(allowed(lease), OSEvent("mouse_move", x=n, y=i))
                except Revoked:
                    refused.append(n)
                    return

        threads = [threading.Thread(target=hammer, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        wait_for(lambda: len(hand.posted) > 1 + i % 20, "the threads never posted")
        authority.interrupt(STOP)
        returned, seen = time.monotonic(), len(hand.posted)
        for t in threads:
            t.join(2)
        assert sorted(refused) == list(range(8)), f"iteration {i}: a thread kept posting"
        assert len(hand.posted) == seen, f"iteration {i}: {len(hand.posted) - seen} writes after interrupt() returned"
        assert all(t <= returned for _, t in hand.posted)
        assert hand.kinds[-1] == ("key_up", "shift"), f"iteration {i}: the held key was not released"


def test_a_batch_mid_flight_on_another_thread_stops_at_interrupt():
    for i in range(50):
        hand = SlowHand(write_s=0.001)
        port, authority, lease = desk(hand)
        out = {}
        moves = [OSEvent("mouse_move", x=n, y=n) for n in range(2000)]
        batch = threading.Thread(target=lambda: out.update(r=asyncio.run(port.perform(allowed(lease), moves, ExecResult(None, moves)))))
        batch.start()
        wait_for(lambda: len(hand.posted) > 2 + i % 10, "the batch never started")
        authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
        seen = len(hand.posted)
        batch.join(3)
        assert len(hand.posted) == seen, f"iteration {i}: the batch posted after interrupt() returned"
        assert out["r"].error == "the user took over" and len(out["r"].post_times) == seen


def test_interrupt_releases_held_keys_and_buttons():
    hand = SlowHand(0)
    port, authority, lease = desk(hand)
    for e in (OSEvent("key_down", key="cmd"), OSEvent("key_down", key="shift"), OSEvent("mouse_down", 5, 5)):
        port.emit(allowed(lease), e)
    authority.interrupt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD))
    assert hand.kinds[3:] == [("mouse_up", "left"), ("key_up", "shift"), ("key_up", "cmd")]
    assert not port.held.keys and port.held.button is None
    assert authority.state.phase is Phase.PAUSED


def test_a_stop_mid_drag_puts_the_item_back_where_the_drag_started():
    hand = SlowHand(0)
    port, authority, lease = desk(hand)

    async def go():
        work = asyncio.ensure_future(port.execute(allowed(lease), parse_line("drag 100 100 1100 600"), FRAME))
        await asyncio.sleep(0.14)  # the 80 ms press pause, then a few of the 25 ms steps
        authority.interrupt(STOP)
        return await work

    res = asyncio.run(go())
    moved = [e for e, _ in hand.posted if e.kind == "mouse_drag"]
    assert moved and moved[-1].x < 1100 * 1512 / 1280, "the stop came mid-drag"
    release, pressed = hand.posted[-1][0], next(e for e, _ in hand.posted if e.kind == "mouse_down")
    assert release.kind == "mouse_up" and (release.x, release.y) == (pressed.x, pressed.y)
    assert res.error == "stopped with Esc twice"


def test_the_guard_runs_before_the_lock_so_a_slow_desk_query_cannot_delay_a_stop():
    gate, inside = threading.Event(), threading.Event()

    def slow_guard(e, at, mods):
        inside.set()
        gate.wait(2)  # a stuck compositor IPC call
        return None

    hand = SlowHand(0)
    port, authority, lease = desk(hand, guard=slow_guard)
    errors = []

    def click():
        try:
            port.emit(allowed(lease), OSEvent("mouse_down", 1, 1))
        except Revoked as exc:
            errors.append(exc)

    t = threading.Thread(target=click)
    t.start()
    assert inside.wait(2)
    t0 = time.monotonic()
    authority.interrupt(STOP)
    assert time.monotonic() - t0 < 0.05, "interrupt() waited on the guard"
    gate.set()
    t.join(2)
    assert errors and hand.posted == []


def test_a_planned_sleep_never_holds_the_lock_and_ends_at_the_stop():
    hand = SlowHand(0)
    port, authority, lease = desk(hand)

    async def go():
        work = asyncio.ensure_future(port.execute(allowed(lease), parse_line("wait 5000"), FRAME))
        await asyncio.sleep(0.05)
        t0 = time.monotonic()
        authority.interrupt(STOP)
        assert time.monotonic() - t0 < 0.01
        res = await asyncio.wait_for(work, 0.1)
        return res, await port.execute(allowed(lease), parse_line("click 10 10"), FRAME)

    slept, clicked = asyncio.run(go())
    assert slept.error == "stopped with Esc twice"
    assert clicked.error == "stopped with Esc twice" and hand.posted == []


def test_a_refusing_guard_stops_the_command_and_lets_go_of_its_keys():
    hand = SlowHand(0)
    port, _, lease = desk(hand, guard=lambda e, at, mods: "konsole is protected" if e.key == "c" else None)
    res = asyncio.run(port.execute(allowed(lease), parse_line("press ctrl+c"), FRAME))
    assert res.error == "refused: konsole is protected"
    assert hand.kinds == [("key_down", "control"), ("key_up", "control")]
    with pytest.raises(InputRefused):
        port.emit(allowed(lease), OSEvent("key_down", key="c"))


def test_commands_post_through_the_port_and_report_their_times():
    hand = SlowHand(0)
    port, _, lease = desk(hand)
    res = asyncio.run(port.execute(allowed(lease), parse_line("click 10 10"), FRAME))
    assert res.error is None and res.injected
    assert [k for k, _ in hand.kinds] == ["mouse_move", "mouse_down", "mouse_up"]
    assert len(res.post_times) == 3 and hand.posted[-2][1] <= port.last_post_mono <= hand.posted[-1][1]


def test_a_modifier_tap_is_held_long_enough_to_open_the_launcher():
    """end-4's launcher opens on a Super tap; Hyprland's shell ignored a press and release microseconds apart."""
    from do_it.act.events import MOD_HOLD_MS

    hand = SlowHand(0)
    hand.mod_hold_ms = MOD_HOLD_MS
    port, _, lease = desk(hand)
    asyncio.run(port.execute(allowed(lease), parse_line("press cmd"), FRAME))
    (down, t0), (up, t1) = hand.posted
    assert (down.kind, up.kind) == ("key_down", "key_up") and t1 - t0 >= MOD_HOLD_MS / 1000


def test_user_input_through_the_watcher_ends_a_running_act_and_a_reflex_loop():
    """The watcher's own thread calls Authority.interrupt: Esc twice, the talk chord and a click each end whatever
    holds the lease, a batch on the loop or a reflex-style thread posting at screen rate. (A nudge of the mouse does
    not: the pointer is the user's, see test_island_wiring.)"""
    from do_it.act.interrupt import UserInputMonitor

    for inputs, phase in (([("key_down", "escape"), ("key_down", "escape")], Phase.STOPPED),
                          ([("key_down", "super"), ("key_down", "z")], Phase.PAUSED),
                          ([("mouse_down", None)], Phase.PAUSED)):
        hand = SlowHand(0.0005)
        port, authority, lease = desk(hand)
        watcher = UserInputMonitor(authority.interrupt)
        stopped = threading.Event()

        def reflex():
            while True:
                try:
                    port.emit(allowed(lease), OSEvent("mouse_down", 5, 5))
                    port.emit(allowed(lease), OSEvent("mouse_up", 5, 5))
                except Revoked:
                    return stopped.set()

        out = {}
        moves = [OSEvent("mouse_move", x=n, y=n) for n in range(5000)]
        batch = threading.Thread(target=lambda: out.update(r=asyncio.run(port.perform(allowed(lease), moves, ExecResult(None, moves)))))
        loop = threading.Thread(target=reflex)
        batch.start(), loop.start()
        wait_for(lambda: len(hand.posted) > 20, "nothing posted")

        def press():
            for kind, key in inputs:
                watcher.handle(kind, key, tagged=False)

        user = threading.Thread(target=press)
        user.start()
        user.join(2)
        seen = len(hand.posted)
        batch.join(3), loop.join(3)
        assert stopped.is_set() and out["r"].error, inputs
        assert authority.state.phase is phase, inputs
        assert len(hand.posted) == seen, f"{inputs}: posted after the interrupt returned"


def test_a_takeover_mid_drag_lets_go_where_the_users_hand_is():
    hand = SlowHand(0)
    port, authority, lease = desk(hand)
    port.emit(allowed(lease), OSEvent("mouse_down", 5, 5))
    port.emit(allowed(lease), OSEvent("mouse_drag", 50, 50))
    authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
    release = hand.posted[-1][0]
    assert release.kind == "mouse_up" and release.x is None and port.held.button is None


def test_an_interrupt_from_the_writing_thread_does_not_deadlock():
    class Reentrant(SlowHand):
        def post(self, e):
            super().post(e)
            if e.kind == "key_down":
                authority.interrupt(STOP)

    hand = Reentrant(0)
    port, authority, lease = desk(hand)
    out = {}
    t = threading.Thread(target=lambda: out.update(
        r=asyncio.run(port.execute(allowed(lease), parse_line("press shift+a"), FRAME))), daemon=True)
    t.start()
    t.join(2)
    assert not t.is_alive(), "interrupt() waited on the lock its own thread holds"
    assert out["r"].error == "stopped with Esc twice"
    assert hand.kinds == [("key_down", "shift"), ("key_up", "shift")] and not port.held.keys
