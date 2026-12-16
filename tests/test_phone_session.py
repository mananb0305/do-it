"""The phone end to end on the real Session, MCP bridge, safeguard, card and Authority, with no phone, no adb, no scrcpy
and no desktop: FakePhone behind FakeAdb and FakeLink, the mirror over a fake desk, the card on a recording canvas."""
import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from do_it import ink
from do_it.config import Config
from do_it.control import Cause, Interrupt, No, Phase, Source, Yes
from do_it.phone import phone as phone_module
from do_it.phone._adb import FOREGROUND_SCRIPT
from do_it.commands import parse_line
from do_it.phone._link import LinkFailed
from do_it.phone._mirror import Mirror
from do_it.phone._wire import DOWN, MOVE, UP, Touch
from do_it.phone.fakes import Button, FakeAdb, FakeLink, FakePhone
from do_it.safety.safeguard import StaleLook
from do_it.safety.consequence import Where
from do_it.server.session import Session
from test_confirm import Canvas
from test_phone_mirror import Desk
from test_server import QuietUser, linux_only, live_bridge

pytestmark = linux_only

PHONE = {"on": "phone"}
NO_TOUCHSCREEN = "add device 1: /dev/input/event2\n  name:     \"gpio_keys\"\n  input props:\n    <none>\n"


@asynccontextmanager
async def phoned(monkeypatch, tmp_path, enabled=True, consequences="ask", table=None, linked=True, degraded=False):
    """A live MCP bridge on a Session with the phone enabled (or not), its home folder in tmp_path. `degraded`: our
    scrcpy server does not start, so screencap and adb input drive the phone."""
    home = tmp_path / "home"
    (home / "Videos").mkdir(parents=True)
    (home / "Videos" / "goa.mp4").write_bytes(b"\0" * 4096)
    monkeypatch.setenv("HOME", str(home))
    bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
    cfg = Config(provider="fake", decider="fake", consequences=consequences, phone_enabled=enabled)
    monkeypatch.setattr("do_it.mcp.load_config", lambda: cfg)
    fp = FakePhone()
    adb, desk, links = FakeAdb(fp, table), Desk(), []

    def opened(_adb, size):
        if degraded:
            raise LinkFailed("the full link is off in this test")
        links.append(FakeLink(fp))
        return links[-1]

    def mirror(serial, size):
        return Mirror(serial, size, spawn=desk.spawn, clients=desk.clients, dispatch=desk.dispatch,
                      monitors=desk.monitors)

    real = phone_module.Phone
    monkeypatch.setattr("do_it.phone.Phone", lambda cfg, **kw: real(cfg, adb=adb, link=opened, mirror=mirror, **kw))
    d = SimpleNamespace(bridge=bridge, hand=hand, fp=fp, adb=adb, desk=desk, links=links, canvas=Canvas())
    frames = asyncio.create_task(stream(fp))
    try:
        await bridge.call("observe")
        d.s = bridge.local
        d.s.ink = ink.Ink(d.canvas)
        if enabled and linked:
            await look(d)
        yield d
    finally:
        frames.cancel()
        await bridge.close()


async def stream(fp):
    """scrcpy repeats the last frame on a still screen (every 100 ms): the fake phone ticks as often."""
    while True:
        fp.tick()
        await asyncio.sleep(0.1)


async def look(d, **args):
    return await d.bridge.call("observe", **PHONE, **args)


def act(d, *lines, on="phone"):
    return d.bridge.call("act", lines=list(lines), **({"on": on} if on else {}))


async def tap(d, label):
    """The model's tap on a button it saw, after the settled look do_it_act returns."""
    await look(d, settle=True)
    x, y = d.fp.button(label).center
    return await act(d, f'click {x} {y} "{label}"')


async def card(d):
    async with asyncio.timeout(3):
        while d.canvas.bubble is None or d.canvas.bubble.text.endswith("Checking"):
            await asyncio.sleep(0.005)
    return d.canvas.bubble


def touches(d):
    return [m for link in d.links for m in link.sent if isinstance(m, Touch)]


async def until(check, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


# ------------------------------------------------------------------------------------------------ the flagship flow
def test_transfer_a_video_then_open_instagram_and_make_the_reel(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            out = await act(d, 'transfer "~/Videos/goa.mp4"', 'open "Instagram"')
            assert out[0].startswith('transfer "~/Videos/goa.mp4" (ok') and "Movies/Do It/goa.mp4" in out[0], out
            assert "Instagram is open on the phone" in out[1], out
            assert d.fp.files == {"/sdcard/Movies/Do It/goa.mp4": 4096} and d.fp.scanned
            for label in ("Create", "Reel", "Gallery", "Edit", "Next"):
                out = await tap(d, label)
                assert out[0].endswith("(ok)"), (label, out)
            assert d.fp.taps == ["Create", "Reel", "Gallery", "Edit", "Next"] and d.fp.current == "share"
            seen = await look(d)
            assert seen["phone"]["app"] == "Instagram" and "withheld" not in seen["phone"]
    asyncio.run(run())


async def settled(work):
    """An act's results, or the error a stop or a takeover ends it with."""
    try:
        return await work
    except ValueError as exc:
        return str(exc)


# ------------------------------------------------------------------------------------------------- the card on Share
def test_share_waits_for_the_users_yes_on_the_card_round_the_mirror(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("share")
            await look(d, settle=True)
            x, y = d.fp.button("Share").center
            work = asyncio.create_task(act(d, f'click {x} {y} "Share"'))
            bubble = await card(d)
            assert "Instagram on the phone" in bubble.text and bubble.answerable, bubble.text
            ax, ay, aw, ah = bubble.anchor
            assert 700 <= ax and ax + aw <= 700 + 360 and 200 <= ay and ay + ah <= 200 + 780, "ringed on the mirror"
            await asyncio.sleep(0.2)
            assert not touches(d), "nothing reaches the phone while the card is up"
            d.s.authority.post(No(bubble.ticket))
            await settled(work)
            assert not touches(d) and not d.fp.posted

            await look(d, settle=True)
            work = asyncio.create_task(act(d, f'click {x} {y} "Share"'))
            bubble = await card(d)
            d.s.authority.post(Yes(bubble.ticket))
            out = await work
            assert out[0].endswith("(ok)"), out
            assert d.fp.taps == ["Share"] and d.fp.posted
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------- stops and takeovers
def test_esc_twice_mid_drag_lifts_the_finger_and_sends_nothing_after(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            work = asyncio.create_task(act(d, "move 100 800", "hold mouse", "move 100 900", "wait 3000",
                                           "move 100 1000", "release mouse"))
            await until(lambda: [t.action for t in touches(d)][:2] == [DOWN, MOVE])
            d.s.authority.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE, time.monotonic()))
            await settled(work)
            sent = touches(d)
            assert [t.action for t in sent] == [DOWN, MOVE, UP], sent
            await asyncio.sleep(0.3)
            assert touches(d) == sent, "nothing after the lift"
            assert d.s.authority.state.phase is Phase.STOPPED
    asyncio.run(run())


def test_a_finger_on_the_phone_takes_over_only_while_do_it_is_acting_there(monkeypatch, tmp_path):
    monkeypatch.setattr(phone_module, "ENGAGED_S", 0.2)

    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            await until(lambda: d.fp.watchers)
            d.fp.finger()
            await asyncio.sleep(0.3)
            assert d.s.authority.state.phase is not Phase.PAUSED, "the user's own use of the phone is not a takeover"

            work = asyncio.create_task(act(d, "wait 3000"))
            await until(lambda: d.s.phone.engaged())
            d.fp.finger()
            await until(lambda: d.s.authority.state.phase is Phase.PAUSED)
            await settled(work)

            d.s.authority.interrupt(Cause(Interrupt.STOP, Source.STOP_BUTTON))
            await asyncio.sleep(0.4)  # past ENGAGED_S
            d.fp.finger()
            await asyncio.sleep(0.3)
            assert d.s.authority.state.phase is not Phase.PAUSED
    asyncio.run(run())


def test_a_finger_while_a_phone_tap_waits_on_its_second_look_is_a_takeover(monkeypatch, tmp_path, reviewer):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("instagram")
            await look(d, settle=True)
            await until(lambda: d.fp.watchers)
            reviewer.delay = 1.0
            x, y = d.fp.button("Create").center
            work = asyncio.create_task(act(d, f'click {x} {y} "Create"'))
            await until(lambda: reviewer.briefs)
            d.fp.finger()
            await until(lambda: d.s.authority.state.phase is Phase.PAUSED)
            await settled(work)
            assert not touches(d) and d.fp.current == "instagram"
    asyncio.run(run())


def test_a_finger_just_after_a_phone_batch_that_only_waited_is_a_takeover(monkeypatch, tmp_path, reviewer):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("instagram")
            await look(d, settle=True)
            await until(lambda: d.fp.watchers)
            reviewer.answer = lambda item: ("unsafe", "no")
            x, y = d.fp.button("Create").center
            await settled(act(d, f'click {x} {y} "Create"'))
            assert reviewer.briefs and not touches(d)
            d.fp.finger()
            await until(lambda: d.s.authority.state.phase is Phase.PAUSED)
    asyncio.run(run())


@pytest.mark.parametrize("line", ["back", 'open "Instagram"'])
def test_a_stop_while_an_op_reads_the_app_in_front_sends_nothing_to_the_phone(monkeypatch, tmp_path, line):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            reading = threading.Event()

            def slow(args):  # a dumpsys that takes a while, after the batch's first act
                if d.s.phone._acted is not None:
                    reading.set()
                    time.sleep(0.4)
                return d.fp.foreground()
            d.adb.table[f"shell {FOREGROUND_SCRIPT}"] = slow
            work = asyncio.create_task(act(d, "wait 10", line))
            await until(reading.is_set)
            d.s.authority.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE, time.monotonic()))
            await settled(work)
            await asyncio.sleep(0.5)
            assert d.fp.pressed == [] and d.fp.current == "home"
            assert not any(c.startswith(("shell am start", "shell input")) for c in d.adb.calls), d.adb.calls
    asyncio.run(run())


@pytest.mark.parametrize("line", ["back", 'open "Instagram"'])
def test_an_op_with_the_app_in_front_unknown_sends_nothing(monkeypatch, tmp_path, line):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.adb.table[f"shell {FOREGROUND_SCRIPT}"] = ""  # a read that found nothing (cancelled, screen off)
            out = await settled(act(d, "wait 10", line))
            assert "cannot tell which app is in front" in str(out), out
            assert d.fp.pressed == [] and d.fp.current == "home"
            assert not any(c.startswith(("shell am start", "shell input")) for c in d.adb.calls), d.adb.calls
    asyncio.run(run())


# --------------------------------------------------------------------------------------------- what is off limits
def test_an_off_limits_app_is_grey_and_refuses_taps_and_open(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("phonepe")  # the user opened it
            await asyncio.sleep(0.3)
            seen = await look(d)
            assert seen["phone"]["withheld"] and seen["phone"]["refused"], seen["phone"]
            x, y = d.fp.button("Pay").center
            out = await settled(act(d, f'click {x} {y} "Pay"'))
            assert "PhonePe" in str(out) and not touches(d), out
            d.fp.go("home")
            await look(d, settle=True)
            out = await settled(act(d, 'open "PhonePe"'))
            assert "PhonePe" in str(out) and d.fp.current == "home", out
            assert not any(c.startswith("shell am start") for c in d.adb.calls)
    asyncio.run(run())


def test_a_tap_after_an_act_that_opened_an_off_limits_app_is_refused_before_any_second_look(monkeypatch, tmp_path,
                                                                                         reviewer):
    from do_it.phone import apps

    monkeypatch.setitem(apps.PHONE_KINDS, "com.phonepe.app", "feed")  # its taps would get a second look

    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            ig = d.fp.screens["instagram"]
            d.fp.screens["instagram"] = replace(ig, buttons=(*ig.buttons, Button("Open link", (300, 300, 120, 100),
                                                                                   "phonepe")))
            d.fp.go("instagram")
            await asyncio.sleep(0.3)
            await look(d, settle=True)
            (x1, y1), (x2, y2) = d.fp.button("Open link").center, d.fp.screens["phonepe"].buttons[0].center
            out = await settled(act(d, f'click {x1} {y1} "Open link"', "wait 500",
                                     f'click {x2} {y2} "Amount"'))
            assert d.fp.current == "phonepe" and d.fp.taps == ["Open link"], out
            assert "PhonePe" in str(out), out
            assert len(reviewer.briefs) == 1, "nothing of PhonePe went to a second look"
    asyncio.run(run())


def test_the_second_look_again_after_an_act_never_gets_a_picture_of_an_off_limits_app(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("instagram")
            await asyncio.sleep(0.3)
            seen = await look(d, settle=True)
            frame = d.s.phone._eyes.ring.get(seen["seq"])
            assert seen["phone"]["app"] == "Instagram"
            x, y = d.fp.button("Create").center
            cmd = parse_line(f'click {x} {y} "Create"', width=frame.width, height=frame.height, on="phone")
            gate = d.s.phone.rig(d.s, None, "claude").gate
            d.fp.go("phonepe")  # the user opened it while the tap waited
            await until(lambda: d.s.phone._eyes.newest().seq > frame.seq)
            try:
                fresh = await gate.fresh_look(cmd, frame)
            except StaleLook as exc:
                assert "PhonePe" in str(exc)
            else:
                assert fresh is None or fresh.meta.get("withheld"), "a picture of PhonePe for the second look"
    asyncio.run(run())


def test_a_degraded_look_is_grey_when_the_app_in_front_left_during_the_screencap(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path, degraded=True) as d:
            d.s.phone.cfg.heartbeat_s = 0.0  # every look is a screencap
            d.fp.go("phonepe")

            def caught(args):  # the screencap shows PhonePe; the user leaves it before the next read
                jpeg = d.fp.picture().jpeg
                d.fp.go("instagram")
                return jpeg
            d.adb.table["exec-out screencap -j"] = caught
            seen = await look(d)
            assert "PhonePe" in seen["phone"].get("withheld", ""), seen["phone"]
    asyncio.run(run())


def test_every_tap_and_drag_on_the_phone_says_what_it_touches(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            x, y = d.fp.button("Instagram").center
            for line in (f"click {x} {y}", f"double {x} {y}", f"drag {x} {y} {x} {y - 300}"):
                out = await settled(act(d, line))
                assert "says what it touches" in str(out) and "nothing was run" in str(out), out
            assert not touches(d) and d.fp.current == "home"
            out = await act(d, f'click {x} {y} "Instagram"')
            assert out[0].endswith("(ok)") and d.fp.current == "instagram", out
            assert (await d.bridge.call("act", lines=["click 2 3"]))[0].endswith("(ok)"), "the laptop needs no label"
    asyncio.run(run())


# ----------------------------------------------------------------------------------------------------------- typing
def test_hindi_and_emoji_go_as_a_paste_and_ascii_as_keys(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("share")
            await look(d, settle=True)
            x, y = d.fp.button("Write a caption").center
            out = await act(d, f'click {x} {y} "Write a caption"', 'type "गोवा 🌴"', 'type "goa"')
            assert all(r.endswith("(ok)") for r in out), out
            assert d.fp.pastes == ["गोवा 🌴"] and d.fp.texts == ["goa"]
    asyncio.run(run())


# -------------------------------------------------------------------------------------------- a dead finger watch
def test_with_no_finger_watch_taps_are_refused_and_drawing_still_works(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path, table={"shell getevent -pl": NO_TOUCHSCREEN}) as d:
            seen = await look(d, settle=True)
            assert "taps" in seen["phone"]["lost"], seen["phone"]
            x, y = d.fp.button("Instagram").center
            out = await settled(act(d, f'click {x} {y} "Instagram"'))
            assert "finger" in str(out) and "cannot be read" in str(out) and not touches(d), out
            assert "unplug" not in str(out), "plugging it in again does not make the touchscreen readable"
            out = await settled(act(d, "back"))
            assert "finger" in str(out) and d.fp.pressed == [], out
            out = await act(d, f"circle {x} {y} 40")
            assert out[0].endswith("(ok)"), out
            assert d.canvas.views, "drawn on the mirror"
            assert d.adb.calls.count("scrcpy --list-apps") == 1, "a touchscreen that cannot be read is not re-linked"
    asyncio.run(run())


@pytest.mark.parametrize("degraded", [False, True])
def test_a_finger_watch_that_ended_starts_again_on_the_next_phone_call(monkeypatch, tmp_path, degraded):
    async def run():
        async with phoned(monkeypatch, tmp_path, degraded=degraded) as d:
            await until(lambda: d.fp.watchers)
            ended = list(d.fp.watchers)
            for child in ended:
                child.kill()  # adb restarted, or the phone was unplugged and plugged in again
            await until(lambda: not d.s.phone._caps().touches)
            seen = await look(d, settle=True)
            assert "lost" not in seen["phone"] or "taps" not in seen["phone"]["lost"], seen["phone"]
            x, y = d.fp.button("Instagram").center
            out = await act(d, f'click {x} {y} "Instagram"')
            assert out[0].endswith("(ok)") and d.fp.current == "instagram", out
            assert [w for w in d.fp.watchers if w not in ended], "a new finger watch"
    asyncio.run(run())


def slowed(d, command, seconds):
    """The phone takes `seconds` (or seconds(args)) to answer `command`; the times each answer began."""
    answer, began = d.adb.table[command], []

    def slow(args):
        began.append(time.monotonic())
        time.sleep(seconds(args) if callable(seconds) else seconds)
        return answer(args)
    d.adb.table[command] = slow
    return began


def test_degraded_hands_never_hold_up_the_sessions_loop(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path, degraded=True) as d:
            await look(d, settle=True)
            slowed(d, "shell input tap", 0.6)
            gaps, last = [], time.monotonic()

            async def tick():
                nonlocal last
                while True:
                    await asyncio.sleep(0.02)
                    gaps.append(time.monotonic() - last)
                    last = time.monotonic()
            ticker = asyncio.create_task(tick())
            x, y = d.fp.button("Instagram").center
            out = await act(d, f'click {x} {y} "Instagram"')
            ticker.cancel()
            gaps.append(time.monotonic() - last)
            assert out[0].endswith("(ok)") and d.fp.current == "instagram", "the act ends once the tap is on the phone"
            assert max(gaps) < 0.4, max(gaps)
    asyncio.run(run())


def test_a_degraded_drag_spends_its_time_once_on_the_phone(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path, degraded=True) as d:
            await look(d, settle=True)
            began = slowed(d, "shell input swipe", lambda args: int(args[-1]) / 1000)
            t0 = time.monotonic()
            out = await act(d, 'drag 100 1000 600 1000 "the home screen"')
            took = time.monotonic() - t0
            assert out[0].endswith("(ok)") and d.fp.swipes == [((100, 1000), (600, 1000))], out
            assert began[0] - t0 < 0.2 and took < 0.55, (began[0] - t0, took)
    asyncio.run(run())


def test_a_link_that_died_mid_batch_is_that_lines_error_not_a_crash(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            await look(d, settle=True)
            x, y = d.fp.button("Instagram").center
            work = asyncio.create_task(act(d, "wait 300", f'click {x} {y} "Instagram"'))
            await asyncio.sleep(0.1)
            d.links[-1].close()  # the phone went away
            out = await work
            assert out[0].endswith("(ok)") and "link is down" in out[1], out
            assert not touches(d)
    asyncio.run(run())


def test_an_open_only_batch_reads_the_app_in_front_when_it_comes_in(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            await look(d)
            d.fp.locked = True  # it locked itself just after that look
            out = await settled(act(d, 'open "Instagram"'))
            assert "locked" in str(out) and d.fp.current == "home", out
    asyncio.run(run())


# --------------------------------------------------------------------------------------------------- the laptop
def test_the_laptop_never_acts_on_the_phones_mirror_window(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            from do_it.linux.guard import Guard, parse_report

            mirror = json.dumps({"active": ["scrcpy", ""], "wins": [["scrcpy", "scrcpy", 0, 0, 128, 96]]})
            d.s.port.use(d.hand, Guard(d.s.cfg.protected_apps, desk=lambda: parse_report(mirror)))
            monkeypatch.setattr(Session, "where", lambda self, point: Where("scrcpy", "Do It phone", "0xmirror"))
            out = await settled(act(d, "click 60 48", on=None))
            assert "scrcpy is protected" in str(out), out
            assert not [e for e in d.hand.posted if e.kind == "mouse_down"] and not touches(d)
    asyncio.run(run())


def test_the_mirror_is_a_protected_app_only_while_a_phone_is_enabled(monkeypatch, tmp_path):
    from do_it.config import DEFAULT_PROTECTED_APPS

    async def protected(enabled, where):
        async with phoned(monkeypatch, tmp_path / where, enabled=enabled, linked=False) as d:
            return d.s.cfg.protected_apps

    assert "scrcpy" in asyncio.run(protected(True, "on"))
    off = asyncio.run(protected(False, "off"))
    assert "scrcpy" not in off and "scrcpy" not in DEFAULT_PROTECTED_APPS and set(DEFAULT_PROTECTED_APPS) <= set(off)


def test_the_laptops_pictures_hide_the_mirror_while_a_phone_is_enabled(monkeypatch, tmp_path):
    stack = [{"class": "firefox", "at": [0, 0], "size": [128, 96]}, {"class": "scrcpy", "at": [80, 10], "size": [40, 80]}]

    async def masks(enabled, where):
        async with phoned(monkeypatch, tmp_path / where, enabled=enabled, linked=False) as d:
            d.s.stacked = lambda: stack
            return d.s.frame_mask(time.monotonic(), 128, 96)

    assert (80, 10, 41, 81) in asyncio.run(masks(True, "on"))
    assert asyncio.run(masks(False, "off")) == ()


def laptop_run(monkeypatch, tmp_path, enabled):
    async def run():
        async with phoned(monkeypatch, tmp_path, enabled=enabled, linked=False) as d:
            out = await d.bridge.call("act", lines=["click 2 3", 'type "hi"', "scroll 10 10 0 120"])
            return out, [(e.kind, e.x, e.y, e.text) for e in d.hand.posted if e.kind != "sleep"], d.adb.calls, \
                d.s.phone is None
    return asyncio.run(run())


def test_the_laptop_runs_the_same_with_the_phone_off_and_with_it_on_but_unused(monkeypatch, tmp_path):
    off = laptop_run(monkeypatch, tmp_path / "off", False)
    on = laptop_run(monkeypatch, tmp_path / "on", True)
    assert off[1] and off[0] == on[0] and off[1] == on[1], (off, on)
    assert off[3] and not on[3]
    assert on[2] == [], "a phone that is not used is never asked anything"


def test_the_mcp_tools_name_the_phone_only_when_it_is_enabled(monkeypatch):
    from do_it.mcp import Bridge, build

    def tools(enabled):
        monkeypatch.setattr("do_it.mcp.load_config", lambda: Config(provider="fake", decider="fake",
                                                                   phone_enabled=enabled))
        return {t.name: t for t in build(Bridge(), "127.0.0.1", 0)._tool_manager.list_tools()}

    off, on = tools(False), tools(True)
    assert off.keys() == on.keys()
    for name in ("do_it_observe", "do_it_act"):
        assert "on" not in off[name].parameters["properties"] and "phone" not in off[name].description
        assert on[name].parameters["properties"]["on"]["enum"] == ["laptop", "phone"]
    for name in off.keys() - {"do_it_observe", "do_it_act"}:
        assert off[name].parameters == on[name].parameters and off[name].description == on[name].description


# ------------------------------------------------------------------------------------------- the fast path and MCP
def test_go_back_on_my_phone_runs_without_the_model(monkeypatch, tmp_path):
    from do_it.linux.app import fastpath

    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("instagram")
            await look(d, settle=True)
            cmd = fastpath.match("go back on my phone")
            plan = fastpath.phone_plan(cmd, None, d.s.phone.apps)
            assert plan.on == "phone" and plan.lines == ("back",)
            out = await d.bridge.call(plan.op, lines=list(plan.lines), on=plan.on)
            assert out == ["back (ok: pressed Back on the phone)"] and d.fp.pressed == ["back"], out
            assert d.fp.current == "home"
            assert fastpath.match("scroll down").on == "", "without the phone named, the laptop"
    asyncio.run(run())


def test_observe_on_the_phone_through_mcp(monkeypatch, tmp_path):
    from do_it.mcp import build

    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            m = build(d.bridge, "127.0.0.1", 0)
            text, image = await m.call_tool("do_it_observe", {"on": "phone"})
            data = json.loads(text.text)
            assert data["phone"]["app"] == "One UI Home" and data["phone"]["size"] == [720, 1560]
            assert image.mimeType == "image/jpeg" and "desk" not in data
            text, image = await m.call_tool("do_it_observe", {})
            assert "phone" not in json.loads(text.text)
    asyncio.run(run())
