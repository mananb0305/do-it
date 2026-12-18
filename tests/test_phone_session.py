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
from do_it.phone._adb import CORNER_SCRIPT, FOREGROUND_SCRIPT, MARK, NAME_SCRIPT
from do_it.commands import Command, Rejected, parse_line
from do_it.phone._link import LinkFailed
from do_it.phone._mirror import Mirror
from do_it.phone._wire import DOWN, MOVE, UP, Touch
from do_it.phone.fakes import Button, FakeAdb, FakeLink, FakePhone, Screen, corners_text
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

    def mirror(serial, size, title, corner):
        return Mirror(serial, size, title=title, corner=corner, spawn=desk.spawn, clients=desk.clients,
                      dispatch=desk.dispatch, monitors=desk.monitors)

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


def test_a_dated_screenshot_goes_to_the_phone_and_a_file_named_like_a_key_never_does(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            home = tmp_path / "home"
            shots = home / "Pictures" / "Screenshots"
            shots.mkdir(parents=True)
            (shots / "screenshot_2026-12-17_12-05-28.png").write_bytes(b"\x89PNG" + b"\0" * 60)
            out = await act(d, f'transfer "{shots}/screenshot_2026-12-17_12-05-28.png"')
            assert "(ok" in out[0] and "Movies/Do It/screenshot_2026-12-17_12-05-28.png" in out[0], out
            key = "Kq7ZpL2mX9vR4tB8nW1cY6hD3fJ0sG5aE2uQ8iOk"
            for folder, name in ((home / "Downloads", f"{key}.png"), (home / "Pictures" / key, "cat.png")):
                folder.mkdir(parents=True)
                (folder / name).write_bytes(b"\x89PNG")
                out = await settled(act(d, f'transfer "{folder}/{name}"'))
                assert "a key or token" in str(out), out
            assert list(d.fp.files) == ["/sdcard/Movies/Do It/screenshot_2026-12-17_12-05-28.png"]
    asyncio.run(run())


def test_transfer_clipboard_saves_the_copied_picture_in_pictures_and_sends_that(monkeypatch, tmp_path):
    picture = b"\x89PNG\r\n\x1a\n" + b"\1" * 100
    copied: list[bytes | str] = [picture]
    monkeypatch.setattr("do_it.phone._transfer.paste_png", lambda: copied[0])

    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            out = await act(d, "transfer clipboard")
            saved = list((tmp_path / "home" / "Pictures" / "Do It").iterdir())
            assert len(saved) == 1 and saved[0].suffix == ".png" and saved[0].read_bytes() == picture, saved
            assert "(ok" in out[0] and f"Movies/Do It/{saved[0].name}" in out[0], out
            assert d.fp.files == {f"/sdcard/Movies/Do It/{saved[0].name}": len(picture)}
            copied[0] = "the clipboard holds no picture"
            out = await settled(act(d, "transfer clipboard"))
            assert "the clipboard holds no picture" in str(out) and len(d.fp.files) == 1, out
    asyncio.run(run())


def test_transfer_clipboard_is_a_phone_line():
    assert parse_line("transfer clipboard", on="phone") == Command("transfer", {"clipboard": True}, "transfer clipboard")
    assert parse_line('transfer "clipboard"', on="phone").args == {"path": "clipboard"}, "quoted, it is a path"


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


# ---------------------------------------------------------------------------------- a send in an open chat, by setting
async def open_chat(d):
    """WhatsApp on the phone with a chat open, its message box and its Send button, once a picture of it has come."""
    seq = d.s.phone._eyes.newest().seq
    d.fp.screens["chat"] = Screen("chat", "com.whatsapp", ".Conversation",
                                  (Button("Type a message", (40, 1400, 520, 110)), Button("Send", (580, 1400, 110, 110), "sent")))
    d.fp.screens["sent"] = Screen("sent", "com.whatsapp", ".Conversation", ())
    d.fp.go("chat")
    await until(lambda: d.s.phone._eyes.newest().seq > seq)


async def send_in_open_chat(d, answer=None, words="Send it in the group that is open on my mobile."):
    """The user asks for the send in their own words (in the app they open the request, not the tool call); the model
    taps Send, labelled with the chat. `answer`: Yes or No for a card (No by default). Returns the result and the cards shown."""
    await open_chat(d)
    d.s.app = True
    d.s.asked(time.monotonic(), words)
    await look(d, settle=True)
    x, y = d.fp.button("Send").center
    work = asyncio.create_task(act(d, f'click {x} {y} "Send in Team chat"'))
    cards = []
    while not work.done():
        if (b := d.canvas.bubble) and b.answerable and b not in cards:
            cards.append(b)
            d.s.authority.post((answer or No)(b.ticket))
        await asyncio.sleep(0.01)
    return await settled(work), cards


@pytest.mark.parametrize("consequences", ["never", "ask", "said"])
def test_with_checks_off_a_send_on_the_phone_goes_with_no_card_whatever_the_setting(monkeypatch, tmp_path, consequences):
    async def run():
        async with phoned(monkeypatch, tmp_path, consequences=consequences) as d:
            d.s.safeguard.checks_off = True
            out, cards = await send_in_open_chat(d)
            assert out[0].endswith("(ok)") and not cards and d.fp.taps == ["Send"], out
            assert all(v.bubble is None for v in d.canvas.views)
    asyncio.run(run())


@pytest.mark.parametrize("words", ["Send it in the group that is open on my mobile.", "Send it on my phone.",
                                   "Send this in WhatsApp on my phone, in the chat that is open."])
def test_with_do_it_when_i_ask_a_send_the_user_asked_for_in_the_open_chat_goes_with_no_card(monkeypatch, tmp_path, reviewer,
                                                                                            words):
    async def run():
        async with phoned(monkeypatch, tmp_path, consequences="said") as d:
            out, cards = await send_in_open_chat(d, words=words)
            assert out[0].endswith("(ok)") and not cards and d.fp.taps == ["Send"], out
            assert any("the user asked for this send" in b.text() for b in reviewer.briefs)
    asyncio.run(run())


@pytest.mark.parametrize("answer, sent", [(Yes, True), (No, False)])
def test_with_ask_me_first_one_card_names_the_chat_and_its_answer_decides(monkeypatch, tmp_path, answer, sent):
    async def run():
        async with phoned(monkeypatch, tmp_path, consequences="ask") as d:
            out, cards = await send_in_open_chat(d, answer)
            (card,) = cards
            assert card.text.startswith("Send this?") and '"Send in Team chat"' in card.text, card.text
            assert "WhatsApp on the phone" in card.text, card.text
            assert (d.fp.taps == ["Send"]) is sent and out[0].endswith("(ok)") is sent, out
    asyncio.run(run())


def test_with_test_mode_the_send_is_refused_with_the_words_that_say_what_to_change(monkeypatch, tmp_path):
    from do_it.server.confirm import TEST_MODE

    monkeypatch.setattr("do_it.server.confirm.TEST_SHOW_S", 0.3)

    async def run():
        async with phoned(monkeypatch, tmp_path, consequences="never") as d:
            out, cards = await send_in_open_chat(d)
            assert out[0].endswith(f"(denied: {TEST_MODE})") and not cards and not d.fp.taps, out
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


def test_the_laptops_mouse_pausing_a_phone_batch_is_named_and_is_not_a_finger(monkeypatch, tmp_path, caplog):
    """Live, the laptop's mouse paused a phone batch and the model, told only "interrupted", told the user their finger
    was on the phone."""
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            await until(lambda: d.fp.watchers)
            work = asyncio.create_task(act(d, "wait 3000"))
            await until(lambda: d.s.phone.engaged())
            with caplog.at_level("INFO", logger="do_it.phone._watch"):
                d.s.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
                out = str(await settled(work))
            assert out == "interrupted: the mouse", out
            assert not [r for r in caplog.records if r.name == "do_it.phone._watch"], "the phone saw no finger"
    asyncio.run(run())


def test_a_finger_on_the_phone_mid_batch_is_named_and_logged_once_with_what_the_touchscreen_said(monkeypatch, tmp_path,
                                                                                                 caplog):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            await until(lambda: d.fp.watchers)
            work = asyncio.create_task(act(d, "wait 3000"))
            await until(lambda: d.s.phone.engaged())
            with caplog.at_level("INFO", logger="do_it.phone._watch"):
                d.fp.finger()
                out = str(await settled(work))
            assert out == "interrupted: your finger on the phone", out
            said = [r.getMessage() for r in caplog.records if r.name == "do_it.phone._watch"]
            assert len(said) == 1 and "/dev/input/event4" in said[0] and "ABS_MT_TRACKING_ID" in said[0], said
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


# ---------------------------------------------------------------------------------------------------------- scrolling
@pytest.mark.parametrize("degraded", [False, True])
def test_scroll_on_the_phone_is_a_swipe_of_that_length_against_the_content(monkeypatch, tmp_path, degraded):
    async def run():
        async with phoned(monkeypatch, tmp_path, degraded=degraded) as d:
            await look(d, settle=True)
            out = await act(d, "scroll 370 800 0 600", "scroll 370 800 0 -500", "scroll 370 1000 0 1200")
            assert all(r.endswith("(ok)") for r in out), out
            down, up, far = d.fp.swipes
            assert down == ((370, 800), (370, 200)), "scrolling down moves the finger up by DY"
            assert up == ((370, 800), (370, 1300)), "scrolling up moves it down"
            assert far == ((370, 1000), (370, 0)), "a swipe longer than the screen stops at its edge"
            assert d.fp.taps == []
    asyncio.run(run())


# ----------------------------------------------------------------------------------------------------------- typing
def test_each_typed_text_lands_whole_in_one_paste_whatever_its_language(monkeypatch, tmp_path):
    """Keys typed one by one reach the field over seconds through the phone's keyboard, so a look after the act saw
    half a reply, and typing the missing tail again doubled it. One paste lands all of it at once."""
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("share")
            await look(d, settle=True)
            x, y = d.fp.button("Write a caption").center
            reply = "Sure, I'll add you to the three projects today. I'll let you know once it's done."
            out = await act(d, f'click {x} {y} "Write a caption"', 'type "गोवा 🌴"', f'type "{reply}"')
            assert all(r.endswith("(ok)") for r in out), out
            assert d.fp.pastes == ["गोवा 🌴", reply] and d.fp.texts == []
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


@pytest.mark.parametrize("degraded", [False, True])
def test_the_mirror_takes_the_phones_shape_not_its_tiled_windows(monkeypatch, tmp_path, degraded):
    async def run():
        async with phoned(monkeypatch, tmp_path, linked=False, degraded=degraded) as d:
            d.desk.window_size = (770, 840)
            await look(d)
            assert 'hl.dsp.window.resize({ x = 349, y = 756, "exact", window = "address:0xmirror" })' \
                in d.desk.dispatched, d.desk.dispatched
    asyncio.run(run())


def test_the_mirror_is_titled_with_the_phones_name_read_once(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            await look(d)
            assert f"--window-title={d.fp.name}" in d.desk.spawned[0], d.desk.spawned
            assert d.adb.calls.count(f"shell {NAME_SCRIPT}") == 1
    asyncio.run(run())



def test_the_mirror_has_the_phones_own_corner_read_once(monkeypatch, tmp_path):
    async def run():
        tight = {f"shell {CORNER_SCRIPT}": corners_text(29)}  # 29 of the panel's 1440: 7 of the mirror's 349
        async with phoned(monkeypatch, tmp_path, table=tight) as d:
            await look(d)
            assert 'hl.dsp.window.set_prop({ prop = "rounding", value = 7, window = "address:0xmirror" })' \
                in d.desk.dispatched, d.desk.dispatched
            assert d.adb.calls.count(f"shell {CORNER_SCRIPT}") == 1
    asyncio.run(run())

def test_a_phone_with_no_name_titles_its_mirror_do_it_phone(monkeypatch, tmp_path):
    async def run():
        nameless = {f"shell {NAME_SCRIPT}": f"null\n{MARK}\nnull\n{MARK}\n\n"}
        async with phoned(monkeypatch, tmp_path, table=nameless) as d:
            assert "--window-title=Do It phone" in d.desk.spawned[0], d.desk.spawned
    asyncio.run(run())


def test_mirror_off_and_on_are_phone_lines():
    assert parse_line("mirror off") is None, "the laptop has no mirror line"
    assert parse_line("mirror off", on="phone") == Command("mirror", {"on": False}, "mirror off")
    assert parse_line("mirror on", on="phone") == Command("mirror", {"on": True}, "mirror on")
    assert isinstance(parse_line("mirror sideways", on="phone"), Rejected)
    assert parse_line("Mirror the screen to the TV", on="phone") is None, "prose"


def test_the_mirror_moves_to_the_left_the_middle_or_the_right_by_a_phone_line():
    for said, side in (("left", "left"), ("center", "center"), ("centre", "center"), ("middle", "center"),
                       ("right", "right")):
        assert parse_line(f"mirror {said}", on="phone") == Command("mirror", {"on": True, "at": side},
                                                                   f"mirror {said}")
    assert parse_line("mirror center") is None, "the laptop has no mirror line"


def test_bring_the_phone_to_the_middle_moves_the_mirror_and_its_name_follows(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            told = []
            d.s.phone.on_mirror = lambda: told.append(d.s.phone.mirror_label())
            d.desk.follow = True
            out = await act(d, "mirror center")
            assert out == ["mirror center (ok: the phone mirror is in the middle of the screen)"], out
            name, (x, y, w, h) = d.s.phone.mirror_label()
            assert x + w / 2 == pytest.approx(960.0, abs=1) and told and told[-1] == (name, (x, y, w, h))
            out = await act(d, "mirror left")
            assert out == ["mirror left (ok: the phone mirror is at the left of the screen)"], out
            assert d.s.phone.mirror_label()[1][0] == pytest.approx(8.0, abs=1)
            assert not touches(d) and d.fp.pressed == [] and len(d.desk.children) == 1
    asyncio.run(run())


def test_do_it_closes_and_shows_again_only_its_own_mirror_when_asked(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            ours = d.desk.children[0]
            out = await act(d, "mirror off")
            assert out == ["mirror off (ok: the phone mirror is closed)"], out
            assert ours.poll() is not None and ours.waited
            assert d.desk.others[0]["pid"] == 1234, "the user's own scrcpy is left alone"
            out = await act(d, "mirror on")
            assert out == ["mirror on (ok: the phone mirror is shown)"], out
            assert len(d.desk.children) == 2 and d.desk.children[1].poll() is None
            assert not touches(d) and d.fp.pressed == []
    asyncio.run(run())


def test_the_mirrors_label_is_the_phones_name_above_it_while_it_is_shown(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            assert d.s.phone.mirror_label() == ("Galaxy S26 Ultra", (700.0, 200.0 - 6 - 28, 360.0, 28.0))
            await act(d, "mirror off")
            assert d.s.phone.mirror_label() is None
            await act(d, "mirror on")
            assert d.s.phone.mirror_label() is not None
            d.desk.children[-1].kill()  # the user quit scrcpy
            assert d.s.phone.mirror_label() is None
    asyncio.run(run())


def test_mirror_off_works_while_the_finger_watch_is_dead(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path, table={"shell getevent -pl": NO_TOUCHSCREEN}) as d:
            out = await act(d, "mirror off")
            assert out == ["mirror off (ok: the phone mirror is closed)"], out
    asyncio.run(run())


def test_the_laptops_pictures_hide_the_mirror_while_a_phone_is_enabled(monkeypatch, tmp_path):
    stack = [{"class": "firefox", "at": [0, 0], "size": [128, 96]}, {"class": "scrcpy", "at": [80, 10], "size": [40, 80]}]

    async def masks(enabled, where):
        async with phoned(monkeypatch, tmp_path / where, enabled=enabled, linked=False) as d:
            d.s.stacked = lambda: stack
            return d.s.frame_mask(time.monotonic(), 128, 96)

    assert (80, 10 - 34, 41, 81 + 34) in asyncio.run(masks(True, "on")), "the mirror and its name above it"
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
    assert "mirror off" in on["do_it_act"].description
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


def test_phone_connect_handles_missing_desk_mirror_cleanly(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path, linked=False) as d:
            d.s.phone._mirror_of = lambda *a: None
            await look(d)
            assert d.s.phone._mirror is None
            assert d.s.phone.mirror_label() is None
            out = await act(d, "mirror on")
            assert out == ["mirror on (error: there is no phone mirror)"], out
    asyncio.run(run())
