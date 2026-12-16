"""The phone's watches over FakeAdb: the foreground read (fresh-after, staleness, one read at a time, the poll while
engaged) and the touch watch (a finger is a takeover only while engaged; a dead watch says so)."""
import threading
import time

from do_it.phone._adb import FOREGROUND_SCRIPT, AdbError, Ran
from do_it.phone._watch import STALE_S, ForegroundWatch, TouchWatch
from do_it.phone.fakes import TOUCH_NODE, FakeAdb, FakePhone, foreground_text

FG = f"shell {FOREGROUND_SCRIPT}"


def _attached(phone=None, table=None) -> FakeAdb:
    adb = FakeAdb(phone or FakePhone(), table=table)
    adb.attach(adb.phone.serial)
    return adb


def _reads(adb: FakeAdb) -> int:
    return adb.calls.count(FG)


# ---- ForegroundWatch -------------------------------------------------------------------------------------------------
def test_a_young_reading_is_reused_and_a_stale_or_older_one_is_not():
    adb = _attached()
    watch = ForegroundWatch(adb, engaged=lambda: False)
    first = watch.read()
    assert first.app.package == "com.sec.android.app.launcher" and watch.latest is first
    assert watch.read() is first and _reads(adb) == 1
    act_ended = time.monotonic()
    adb.phone.launch("com.phonepe.app")
    fresh = watch.read(fresh_after=act_ended)
    assert fresh.app.package == "com.phonepe.app" and _reads(adb) == 2
    assert watch.read(fresh_after=act_ended) is fresh and _reads(adb) == 2


def test_a_reading_older_than_stale_s_is_read_again(monkeypatch):
    adb = _attached()
    watch = ForegroundWatch(adb, engaged=lambda: False)
    watch.read()
    real = time.monotonic
    monkeypatch.setattr("do_it.phone._watch.time.monotonic", lambda: real() + STALE_S + 0.1)
    watch.read()
    assert _reads(adb) == 2


def test_a_failed_read_is_an_unknown_app_not_an_exception():
    def boom(args):
        raise AdbError("error: device offline")

    watch = ForegroundWatch(_attached(table={FG: boom}), engaged=lambda: False)
    fg = watch.read()
    assert fg.app is None and watch.latest is fg


def test_a_read_that_began_before_the_act_ended_is_not_fresh():
    """A poll's dumpsys can show the app from before the act even if it returns after: freshness is by its start."""
    gate, started = threading.Event(), threading.Event()
    phone = FakePhone()

    def slow(args):
        started.set()
        out = phone.foreground()  # the phone as it was when the read began
        gate.wait(2)
        return out

    adb = _attached(phone, table={FG: slow})
    watch = ForegroundWatch(adb, engaged=lambda: False)
    poll = threading.Thread(target=watch.read)
    poll.start()
    started.wait(2)
    act_ended = time.monotonic()
    phone.launch("com.phonepe.app")
    got = []
    reader = threading.Thread(target=lambda: got.append(watch.read(fresh_after=act_ended)))
    reader.start()
    time.sleep(0.1)
    gate.set()
    poll.join(2)
    reader.join(2)
    assert got[0].app.package == "com.phonepe.app" and _reads(adb) == 2


def test_callers_share_a_read_that_began_after_their_fresh_after():
    gate, started = threading.Event(), threading.Event()
    phone = FakePhone()

    def slow(args):
        started.set()
        gate.wait(2)
        return phone.foreground()

    adb = _attached(phone, table={FG: slow})
    watch = ForegroundWatch(adb, engaged=lambda: False)
    asked = time.monotonic()
    got = []
    readers = [threading.Thread(target=lambda: got.append(watch.read(fresh_after=asked))) for _ in range(3)]
    for r in readers:
        r.start()
    started.wait(2)
    time.sleep(0.1)
    gate.set()
    for r in readers:
        r.join(2)
    assert len(got) == 3 and len({id(g) for g in got}) == 1 and _reads(adb) == 1


def test_the_poll_reads_only_while_engaged_and_stops():
    adb = _attached()
    engaged = threading.Event()
    watch = ForegroundWatch(adb, engaged=engaged.is_set, poll_s=0.02)
    watch.start()
    watch.start()
    try:
        time.sleep(0.15)
        assert _reads(adb) == 0
        engaged.set()
        _wait(lambda: _reads(adb) >= 3)
        adb.phone.launch("com.instagram.android")
        _wait(lambda: watch.latest is not None and watch.latest.app.package == "com.instagram.android")
    finally:
        watch.stop()
        watch.stop()
    n = _reads(adb)
    time.sleep(0.1)
    assert _reads(adb) <= n + 1


# ---- TouchWatch ------------------------------------------------------------------------------------------------------
def _touch(engaged, phone=None, table=None):
    adb = _attached(phone, table)
    seen = []
    watch = TouchWatch(adb, on_touch=seen.append, engaged=engaged)
    return adb, watch, seen


def test_a_finger_while_engaged_is_one_takeover_per_burst():
    adb, watch, seen = _touch(lambda: True)
    watch.start()
    try:
        assert watch.alive and watch.node == TOUCH_NODE
        before = time.monotonic()
        adb.phone.finger()
        _wait(lambda: len(seen) == 1)
        time.sleep(0.1)
        assert len(seen) == 1 and before <= seen[0] <= time.monotonic()
        time.sleep(TouchWatch.BURST_S)
        adb.phone.finger()
        _wait(lambda: len(seen) == 2)
    finally:
        watch.stop()


def test_a_finger_while_not_engaged_is_not_reported():
    engaged = threading.Event()
    adb, watch, seen = _touch(engaged.is_set)
    watch.start()
    try:
        adb.phone.finger()
        time.sleep(0.15)
        assert seen == []
        engaged.set()
        adb.phone.finger()
        _wait(lambda: len(seen) == 1)
    finally:
        watch.stop()


def test_a_dead_stream_reports_not_alive():
    adb, watch, seen = _touch(lambda: True)
    watch.start()
    assert watch.alive
    adb.children[-1].kill()  # adb died, the phone was unplugged
    _wait(lambda: not watch.alive)
    watch.start()  # a restart brings it back
    assert watch.alive
    watch.stop()
    watch.stop()
    assert not watch.alive
    assert all(c.waited for c in adb.children if c.cmd.startswith("shell getevent -lq")), "no zombie getevent"


def test_no_readable_touchscreen_means_no_watch():
    adb, watch, seen = _touch(lambda: True, table={"shell getevent -pl": "could not open /dev/input/event4, "
                                                                          "Permission denied\n"})
    watch.start()
    assert not watch.alive and watch.node is None
    assert not any(c.startswith("shell getevent -lq") for c in adb.calls)


def test_a_failing_node_lookup_means_no_watch():
    adb, watch, seen = _touch(lambda: True, table={"shell getevent -pl": Ran(1, b"", "error: closed")})
    watch.start()
    assert not watch.alive


def test_a_callback_that_raises_does_not_kill_the_watch():
    adb = _attached()
    calls = []

    def on_touch(mono):
        calls.append(mono)
        raise RuntimeError("the session is closing")

    watch = TouchWatch(adb, on_touch=on_touch, engaged=lambda: True)
    watch.start()
    try:
        adb.phone.finger()
        _wait(lambda: len(calls) == 1)
        time.sleep(TouchWatch.BURST_S + 0.05)
        adb.phone.finger()
        _wait(lambda: len(calls) == 2)
        assert watch.alive
    finally:
        watch.stop()


def test_foreground_text_round_trips_through_the_watch():
    adb = _attached(table={FG: foreground_text("com.whatsapp", ".Main", locked=True)})
    fg = ForegroundWatch(adb, engaged=lambda: False).read()
    assert fg.app.package == "com.whatsapp" and fg.locked


def _wait(cond, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        threading.Event().wait(0.005)
