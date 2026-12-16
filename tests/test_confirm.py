"""Nothing here opens a window or sends input: the overlay is a canvas that records what it was asked to show,
and the hands are a backend that records what it was asked to post."""
import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from do_it import ink
from do_it.config import Config
from do_it.control import Authority, Cause, Interrupt, Lease, Phase, Source, Yes, No, Hold
from do_it.safety.consequence import Where
from do_it.server.confirm import NO_OVERLAY, TEST_MODE
from do_it.server.session import Session
from permit import allowed
from test_server import QuietUser, frame, linux_only, live_bridge

pytestmark = linux_only

GMAIL = Where("firefox", "Compose: Re: lunch - Gmail - Mozilla Firefox", "0xa")
SEND = 'click 60 48 "Send"'
POSTED = ("mouse_down", "key_down", "unicode")


class Canvas:
    answers = True

    def __init__(self):
        self.views = []

    def show(self, scene, views):
        self.views.append(views)

    @property
    def bubble(self):
        return self.views[-1].bubble if self.views else None


@asynccontextmanager
async def desk(monkeypatch, tmp_path, consequences="ask", overlay=True, where=GMAIL, timeout_s=30.0):
    bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
    monkeypatch.setattr("do_it.mcp.load_config", lambda: Config(
        provider="fake", decider="fake", consequences=consequences, confirm_timeout_s=timeout_s))
    monkeypatch.setattr(Session, "where", lambda self, point: where)
    d = SimpleNamespace(bridge=bridge, hand=hand, canvas=Canvas(), looks=None)
    try:
        await bridge.call("observe")
        d.s = bridge.local
        if overlay:
            d.s.ink = ink.Ink(d.canvas)
        d.looks = asyncio.create_task(keep_looking(d.s))
        yield d
    finally:
        d.looks.cancel()
        await bridge.close()


async def keep_looking(s, draw=None):
    """The capture feed: a new frame every 30 ms, optionally with something drawn on it."""
    base = s.ring.newest()
    while True:
        s.ring.push(replace(base, jpeg=draw(base.jpeg) if draw else base.jpeg, t=s.clock.now()))
        await asyncio.sleep(0.03)


def painted(jpeg):
    im = Image.open(BytesIO(jpeg)).convert("RGB")
    ImageDraw.Draw(im).rectangle((30, 40, 90, 60), fill="black")
    out = BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


def posted(d, *kinds):
    return [e for e in d.hand.posted if e.kind in (kinds or POSTED)]


async def asked(d, checking=False):
    """The card on screen. Unless `checking`, the second model's look is over first: the card that can be answered."""
    async with asyncio.timeout(3):
        while d.canvas.bubble is None or not checking and d.canvas.bubble.text.endswith("Checking"):
            await asyncio.sleep(0.005)
    return d.canvas.bubble


def act(d, *lines):
    return asyncio.create_task(d.bridge.call("act", lines=list(lines)))


def say(d, answer):
    return d.s.authority.post(answer)


async def hold(d, line=SEND, checking=False):
    work = act(d, line)
    return work, await asked(d, checking)


# ------------------------------------------------------------------------------------------ 1, 2: the question
def test_a_consequential_act_stops_at_its_target_and_asks_before_anything_posts(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            before = d.s.authority.epoch
            work, bubble = await hold(d)
            st = d.s.authority.state
            assert st.phase is Phase.CONFIRMING and st.epoch > before and st.ticket.id == bubble.ticket
            assert bubble.text == 'Send this?\nClick "Send" in Compose: Re: lunch - Gmail - Mozilla Firefox'
            assert bubble.answerable and not posted(d)
            x, y, w, h = bubble.anchor
            assert x < 60.5 < x + w and y < 48.5 < y + h, "the ring is round the point it will click"
            await asyncio.sleep(0.2)
            assert not posted(d), "nothing posts while the bubble is up"
            say(d, No(d.s.authority.state.ticket.id))
            await work
    asyncio.run(run())


# --------------------------------------------------------------------------------------------- 3: who may say yes
def test_yes_performs_exactly_the_act_asked_about_once(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            lease_before = d.s.authority.state.epoch
            say(d, Yes(bubble.ticket))
            out = await work
            assert out == [f"{SEND} (ok)"], out
            assert [e.kind for e in posted(d)] == ["mouse_down"]
            assert say(d, Yes(bubble.ticket)).lease is None, "the same yes does nothing twice"
            assert [e.kind for e in posted(d)] == ["mouse_down"]
            assert d.s.authority.state.phase is Phase.LISTENING and d.s.authority.epoch > lease_before
            assert d.canvas.bubble is None
    asyncio.run(run())


def test_the_model_has_no_tool_that_answers_the_question():
    from do_it.mcp import Bridge, build

    tools = build(Bridge(), "127.0.0.1", 0)._tool_manager.list_tools()
    names = {t.name for t in tools}
    assert not {n for n in names if any(w in n for w in ("confirm", "answer", "approve", "yes", "allow"))}, names
    for t in tools:
        assert not {p for p in t.parameters["properties"] if any(w in p for w in ("confirm", "approve", "yes", "allow"))}


def yes_button(bubble):
    from do_it.ink import render

    lay = render.bubble_layout(bubble, (0.0, 0.0, 128.0, 96.0))
    return int(lay.yes[0] + lay.yes[2] / 2), int(lay.yes[1] + lay.yes[3] / 2)


def test_the_model_cannot_answer_by_writing_yes_or_by_clicking_the_button_over_mcp(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            x, y = yes_button(bubble)
            for lines in (["yes"], ["confirm"], ["answer yes"], [f'click {x} {y} "Yes"'], [f"click {x} {y}"]):
                with pytest.raises(ValueError):
                    await d.bridge.call("act", lines=lines)
                assert d.s.authority.state.phase is Phase.CONFIRMING and not posted(d), lines
            say(d, No(d.s.authority.state.ticket.id))
            await work
    asyncio.run(run())


def test_the_model_cannot_click_the_button_through_live_either(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.s.asked(time.monotonic())
            work = asyncio.create_task(d.s.live_act([SEND]))
            bubble = await asked(d)
            x, y = yes_button(bubble)
            out = await d.s.live_act([f"click {x} {y}"])
            assert out == ["refused: waiting for the user to confirm"], out
            assert d.s.authority.state.phase is Phase.CONFIRMING and not posted(d)
            say(d, No(d.s.authority.state.ticket.id))
            await work
    asyncio.run(run())


def test_a_lease_from_before_the_question_cannot_post_the_click_on_yes(monkeypatch, tmp_path):
    from do_it.act.events import OSEvent
    from do_it.act.port import Revoked
    from do_it.control import Lease

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            x, y = yes_button(bubble)
            for epoch in range(d.s.authority.epoch):
                with pytest.raises(Revoked, match="waiting for the user to confirm"):
                    d.s.port.emit(allowed(Lease(epoch, d.s.authority)), OSEvent("mouse_down", x=x, y=y))
            assert not posted(d)
            say(d, No(d.s.authority.state.ticket.id))
            await work
    asyncio.run(run())


def test_speech_never_answers(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, _ = await hold(d)
            d.s.asked(time.monotonic())
            assert d.s.authority.state.phase is Phase.CONFIRMING and not posted(d)
            say(d, No(d.s.authority.state.ticket.id))
            await work
    asyncio.run(run())


# ------------------------------------------------------------------------- 5: no, the deadline, Esc, Stop, talk key
def test_no_ends_it_with_zero_events_and_a_plain_reason(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            say(d, No(bubble.ticket))
            out = await work
            assert out == [f"{SEND} (denied: the user said no)"], out
            assert not posted(d) and d.s.authority.state.phase is Phase.LISTENING and d.canvas.bubble is None
    asyncio.run(run())


def test_no_answer_is_a_no(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, timeout_s=0.2) as d:
            out = await d.bridge.call("act", lines=[SEND])
            assert out[0].startswith(f"{SEND} (denied: no answer in "), out
            assert not posted(d) and d.canvas.bubble is None
    asyncio.run(run())


@pytest.mark.parametrize("cause, saw", [
    (Cause(Interrupt.STOP, Source.ESC_TWICE), Phase.STOPPED),
    (Cause(Interrupt.STOP, Source.STOP_BUTTON), Phase.STOPPED),
    (Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD), Phase.PAUSED),
])
def test_esc_twice_the_stop_button_and_the_talk_key_end_it_as_no(monkeypatch, tmp_path, cause, saw):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            d.s.on_input(cause)
            try:
                out = await asyncio.wait_for(work, 3)
            except ValueError as exc:
                out = [str(exc)]
            assert d.s.authority.state.phase is saw and not posted(d)
            assert say(d, Yes(bubble.ticket)).lease is None, "a late yes finds nothing to answer"
            await asyncio.sleep(0.05)
            assert not posted(d) and d.canvas.bubble is None
            return out
    out = asyncio.run(run())
    assert out and ("denied" in out[0] or "interrupted" in out[0]), out


def test_the_talk_key_tells_the_model_why(monkeypatch, tmp_path):
    from do_it.control import TALKING

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, _ = await hold(d)
            d.s.authority.interrupt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD))
            return await asyncio.wait_for(work, 3)
    assert asyncio.run(run()) == [f"{SEND} (denied: {TALKING})"]


# ---------------------------------------------------------------------------------- 6: the user's hand
def test_moving_or_clicking_while_the_question_is_up_is_not_a_takeover(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            for source in (Source.MOUSE, Source.KEYBOARD):
                d.s.on_input(Cause(Interrupt.TAKEOVER, source, time.monotonic()))
            assert d.s.authority.state.phase is Phase.CONFIRMING
            say(d, Yes(bubble.ticket))
            assert await work == [f"{SEND} (ok)"]
            assert len(posted(d)) == 1
    asyncio.run(run())


def test_the_hand_still_moving_from_the_click_on_yes_does_not_cancel_the_act(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            say(d, Yes(bubble.ticket))
            d.s.on_input(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
            assert await work == [f"{SEND} (ok)"]
            assert [e.kind for e in posted(d)] == ["mouse_down"]
    asyncio.run(run())


def test_esc_twice_still_stops_during_the_grace_after_yes(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            say(d, Yes(bubble.ticket))
            d.s.on_input(Cause(Interrupt.STOP, Source.ESC_TWICE, time.monotonic()))
            try:
                await asyncio.wait_for(work, 3)
            except ValueError:
                pass
            assert d.s.authority.state.phase is Phase.STOPPED
            assert not posted(d, "mouse_down")
    asyncio.run(run())


# ------------------------------------------------------------------------------- 4: the target moved
def test_if_the_target_changed_since_the_question_nothing_is_clicked_and_the_model_is_told(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            d.looks.cancel()
            d.looks = asyncio.create_task(keep_looking(d.s, painted))
            say(d, Yes(bubble.ticket))
            out = await work
            assert out[0].startswith(f"{SEND} (denied: the target moved or changed since the question"), out
            assert not posted(d) and d.s.authority.state.phase is Phase.LISTENING
    asyncio.run(run())


def test_if_the_window_with_the_keyboard_changed_since_the_question_nothing_is_pressed(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d, "press control+return")
            monkeypatch.setattr(Session, "where", lambda self, point: Where("firefox", "Inbox - Gmail", "0xb"))
            say(d, Yes(bubble.ticket))
            out = await work
            assert "the window with the keyboard changed" in out[0] and not posted(d)
    asyncio.run(run())


def test_a_tab_switch_in_the_same_window_since_the_question_means_nothing_is_pressed(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d, "press control+return")
            monkeypatch.setattr(Session, "where", lambda self, point: Where("firefox", "Rick Astley - YouTube", GMAIL.address))
            say(d, Yes(bubble.ticket))
            out = await work
            assert "the window with the keyboard changed" in out[0] and not posted(d)
    asyncio.run(run())


def test_a_key_that_sends_asks_and_then_sends_once(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d, "press control+return")
            assert bubble.text.startswith("Send this?\nPress Ctrl+Enter")
            say(d, Yes(bubble.ticket))
            assert await work == ["press control+return (ok)"]
            assert [e.key for e in posted(d, "key_down")] == ["control", "return"]
    asyncio.run(run())


# ------------------------------------------------------------------------------------ 7: test mode
def test_test_mode_is_the_default():
    assert Config().consequences == "never"


def test_in_test_mode_the_question_has_no_accept_route_and_ends_as_no(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            work, bubble = await hold(d)
            assert not bubble.answerable and "Testing" in bubble.text
            assert say(d, Yes(bubble.ticket)).lease is None
            assert d.s.authority.state.phase is Phase.CONFIRMING
            out = await asyncio.wait_for(work, 8)
            assert out == [f"{SEND} (denied: {TEST_MODE})"], out
            assert not posted(d)
    asyncio.run(run())


def test_an_unknown_setting_is_test_mode_too(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="yes please") as d:
            _, bubble = await hold(d)
            assert not bubble.answerable
            say(d, No(bubble.ticket))
    asyncio.run(run())


# ----------------------------------------------------------------------------------------- 8: no overlay
def test_without_an_overlay_a_consequential_act_is_denied_with_a_reason(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, overlay=False) as d:
            out = await d.bridge.call("act", lines=[SEND])
            assert out == [f"{SEND} (denied: {NO_OVERLAY})"], out
            assert not posted(d) and d.s.authority.state.phase is not Phase.CONFIRMING
    asyncio.run(run())


def test_without_an_overlay_test_mode_says_so(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", overlay=False) as d:
            assert await d.bridge.call("act", lines=[SEND]) == [f"{SEND} (denied: {TEST_MODE})"]
    asyncio.run(run())


# ----------------------------------------------------------------------- what is and is not consequential
def test_a_click_in_a_mail_window_must_say_what_it_clicks(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            out = await d.bridge.call("act", lines=["click 60 48"])
            assert "say what you are clicking" in out[0] and "denied" in out[0] and not posted(d)
            assert d.canvas.bubble is None
    asyncio.run(run())


def test_a_click_that_says_it_is_harmless_goes_through_without_a_question(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            assert await d.bridge.call("act", lines=['click 60 48 "Archive"']) == ['click 60 48 "Archive" (ok)']
            assert [e.kind for e in posted(d)] == ["mouse_down"] and not d.canvas.views
    asyncio.run(run())


def test_a_window_the_compositor_cannot_name_lets_an_unlabelled_click_through(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, where=Where()) as d:
            assert await d.bridge.call("act", lines=["click 60 48"]) == ["click 60 48 (ok)"]
    asyncio.run(run())


# ------------------------------------------------------------------------------------ a planner's acts
def test_a_planners_consequential_act_is_asked_and_performed_with_its_own_lease(monkeypatch, tmp_path):
    from do_it.providers.fake import FakeProvider

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            yield f'{SEND}\n'
            yield 'done "sent"'

    monkeypatch.setattr("do_it.server.session.get_provider", lambda *_: Planner())

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.s.cfg.provider = "openrouter:test/planner"
            started = asyncio.create_task(d.bridge.call("run_task", text="send it", mode="drive"))
            bubble = await asked(d)
            assert d.s.authority.state.phase is Phase.CONFIRMING and not posted(d)
            say(d, Yes(bubble.ticket))
            await started
            async with asyncio.timeout(5):
                while not posted(d):
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.2)
            assert [e.kind for e in posted(d)] == ["mouse_down"]
            assert d.s.authority.state.phase is not Phase.ACTING, "the lease a yes granted was given back"
    asyncio.run(run())


# ------------------------------------------------------------- the other things that need the user's yes
def test_a_risky_key_still_needs_the_users_yes_and_test_mode_does_not_forbid_it(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=Where()) as d:
            work, bubble = await hold(d, "press control+q")
            assert bubble.answerable and bubble.text == "Quit this app?\nPress Ctrl+Q"
            say(d, No(bubble.ticket))
            assert "denied" in (await work)[0] and not posted(d)
            work, bubble = await hold(d, "press control+q")
            say(d, Yes(bubble.ticket))
            assert await work == ["press control+q (ok)"]
            assert [e.key for e in posted(d, "key_down")] == ["control", "q"]
    asyncio.run(run())


def test_a_risky_key_without_an_overlay_is_denied_and_says_why(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, overlay=False, where=Where()) as d:
            assert await d.bridge.call("act", lines=["press control+q"]) == [f"press control+q (denied: {NO_OVERLAY})"]
            assert not posted(d)
    asyncio.run(run())


# ------------------------------------------------------------------------------- the side doors, in test mode
@pytest.fixture
def quick_test_mode(monkeypatch):
    monkeypatch.setattr("do_it.server.confirm.TEST_SHOW_S", 0.3)


async def yes_to_each(d, work):
    """Answer every question yes, as the user would who thinks the model's act is harmless."""
    while not work.done():
        if (b := d.canvas.bubble) and b.answerable:
            say(d, Yes(b.ticket))
        await asyncio.sleep(0.02)
    return await work


def test_in_test_mode_hold_mouse_is_a_click_and_a_send_never_goes_out(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=Where("firefox", "Inbox - Gmail", "0xa")) as d:
            out = await yes_to_each(d, act(d, "move 60 48", "hold mouse", "release mouse"))
            assert "say what you are clicking" in out[1] and not posted(d, "mouse_down"), out
    asyncio.run(run())


def test_in_test_mode_hold_control_then_return_is_a_send_and_never_goes_out(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await yes_to_each(d, act(d, "hold control", "press return", "release control"))
            assert out[1] == f"press return (denied: {TEST_MODE})", out
            assert [e.key for e in posted(d, "key_down")] == ["control"], "the return never went out"
    asyncio.run(run())


def test_in_test_mode_a_drag_onto_send_is_a_send_and_the_ring_is_round_where_it_ends(monkeypatch, tmp_path,
                                                                                     quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            work = act(d, 'drag 10 10 60 48 "Send"')
            b = await asked(d)
            assert b.text.startswith('Send this?\nDrag onto "Send" in Compose: Re: lunch - Gmail - Mozilla Firefox')
            x, y, w, h = b.anchor
            assert x < 60.5 < x + w and y < 48.5 < y + h and not b.answerable
            out = await yes_to_each(d, work)
            assert out == [f'drag 10 10 60 48 "Send" (denied: {TEST_MODE})'] and not posted(d)
    asyncio.run(run())


def test_a_drag_in_a_mail_window_must_say_what_it_ends_on(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await d.bridge.call("act", lines=["drag 10 10 60 48"])
            assert "what it ends on" in out[0] and not posted(d)
    asyncio.run(run())


def test_a_drag_in_an_ordinary_window_goes_through_and_a_drag_onto_the_trash_asks(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=Where("org.kde.dolphin", "Downloads")) as d:
            assert await d.bridge.call("act", lines=["drag 10 10 60 48"]) == ["drag 10 10 60 48 (ok)"]
            work, b = await hold(d, 'drag 10 10 60 48 "Trash"')
            assert b.text.startswith('Delete this?\nDrag onto "Trash" in Downloads') and not b.answerable
            await yes_to_each(d, work)
    asyncio.run(run())


def test_the_compositor_is_asked_for_the_window_only_when_the_act_depends_on_it(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            reads = []
            monkeypatch.setattr(Session, "where", lambda self, point: reads.append(point) or GMAIL)
            assert await d.bridge.call("act", lines=["press up", "scroll 60 48 0 5", "move 5 5"]) \
                == ["press up (ok)", "scroll 60 48 0 5 (ok)", "move 5 5 (ok)"]
            assert reads == []
            await d.bridge.call("act", lines=["press tab"])
            assert reads == [None], "the Tab is remembered with the window it went to"
            reads.clear()
            assert await d.bridge.call("act", lines=['click 60 48 "Archive"']) == ['click 60 48 "Archive" (ok)']
            assert reads, "a click in a window that can send is judged by its window"
            reads.clear()
            work, _ = await hold(d, "press control+return")
            assert reads
            say(d, No(d.s.authority.state.ticket.id))
            await work
    asyncio.run(run())


# --------------------------------------------------------------------------------------- 7: yes, then act at once
class StillScreen:
    """A capture backend whose screen never changes, so the change gate keeps nothing until its heartbeat."""
    name = "still"

    def grab(self, display, max_edge):
        from PIL import Image

        return Image.new("RGB", (128, 96), "white")


def test_after_a_yes_the_first_event_goes_out_within_150_ms_even_when_the_screen_is_still(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.looks.cancel()
            d.s.capture.backend = StillScreen()
            work, bubble = await hold(d)
            t0 = time.monotonic()
            say(d, Yes(bubble.ticket))
            while not d.hand.posted:
                assert time.monotonic() - t0 < 3, "no event after the yes"
                await asyncio.sleep(0.001)
            gap = time.monotonic() - t0
            assert await work == [f"{SEND} (ok)"]
            print(f"yes to first event: {gap * 1000:.0f} ms")
            assert gap < 0.15, f"{gap * 1000:.0f} ms"
    asyncio.run(run())


def test_a_target_that_changed_is_still_caught_on_a_still_screen_snap(monkeypatch, tmp_path):
    from PIL import Image, ImageDraw

    class Changed(StillScreen):
        def grab(self, display, max_edge):
            im = Image.new("RGB", (128, 96), "white")
            ImageDraw.Draw(im).rectangle((30, 40, 90, 60), fill="black")
            return im

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.looks.cancel()
            work, bubble = await hold(d)
            d.s.capture.backend = Changed()
            say(d, Yes(bubble.ticket))
            out = await work
            assert "the target moved or changed since the question" in out[0] and not posted(d)
    asyncio.run(run())


def test_the_pointer_moving_from_the_target_to_the_button_is_not_the_target_changing(monkeypatch, tmp_path):
    from PIL import Image, ImageDraw

    class WithPointer(StillScreen):
        def grab(self, display, max_edge):
            im = Image.new("RGB", (128, 96), "white")
            ImageDraw.Draw(im).polygon([(60, 48), (60, 64), (66, 60), (72, 66), (74, 64), (68, 58), (74, 58)],
                                       fill="black", outline="white")
            return im

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.looks.cancel()
            d.s.capture.backend = WithPointer()
            monkeypatch.setattr(d.s, "cursor", lambda: (60.0, 48.0), raising=False)
            work, bubble = await hold(d)
            d.s.capture.backend = StillScreen()
            monkeypatch.setattr(d.s, "cursor", lambda: (100.0, 80.0), raising=False)
            say(d, Yes(bubble.ticket))
            assert await work == [f"{SEND} (ok)"] and [e.kind for e in posted(d)] == ["mouse_down"]
    asyncio.run(run())


# ------------------------------------------------------------------------------------ 10: nothing sticks
async def settled(d, phase=Phase.LISTENING, seconds=1.0):
    async with asyncio.timeout(seconds):
        while d.s.authority.state.phase is not phase:
            await asyncio.sleep(0.005)


def test_cancelling_while_the_target_is_checked_after_a_yes_gives_the_hands_back(monkeypatch, tmp_path):
    from do_it.server.dispatch import WireGate

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            checking = asyncio.Event()

            async def never(self, since):
                checking.set()
                await asyncio.sleep(30)

            monkeypatch.setattr(WireGate, "fresh_frame", never)
            work, bubble = await hold(d)
            say(d, Yes(bubble.ticket))
            await checking.wait()
            assert d.s.authority.state.phase is Phase.ACTING
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            await settled(d)
            assert not posted(d)
    asyncio.run(run())


def test_an_error_while_the_target_is_checked_after_a_yes_gives_the_hands_back(monkeypatch, tmp_path):
    from do_it.server.dispatch import WireGate

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            async def broken(self, since):
                raise RuntimeError("capture died")

            monkeypatch.setattr(WireGate, "fresh_frame", broken)
            work, bubble = await hold(d)
            say(d, Yes(bubble.ticket))
            await asyncio.gather(work, return_exceptions=True)
            await settled(d)
            assert not posted(d)
    asyncio.run(run())


def test_a_cancel_in_the_same_tick_as_the_yes_gives_the_hands_back(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, bubble = await hold(d)
            say(d, Yes(bubble.ticket))
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            await settled(d)
            assert not posted(d)
            assert say(d, Yes(bubble.ticket)).lease is None
    asyncio.run(run())


def test_a_brain_that_cannot_be_made_gives_the_lease_back(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            def broken(self, *a, **kw):
                raise ValueError("no such provider")

            monkeypatch.setattr(Session, "brain", broken)
            d.s.asked(time.monotonic())
            with pytest.raises(ValueError, match="no such provider"):
                await d.s.batch(["press tab"])
            assert d.s.authority.state.phase is Phase.LISTENING
    asyncio.run(run())


def test_a_second_question_on_a_lease_the_first_already_used_does_not_take_the_first_ones_future(monkeypatch, tmp_path):
    from do_it.control import Asked, Grant
    from do_it.server.confirm import Asker

    class Ink:
        answers = True

        def __init__(self):
            self.bubbles = []

        def clock(self):
            return time.monotonic()

        def show_bubble(self, b):
            self.bubbles.append(b)

    async def run():
        a = Authority(SimpleNamespace(last_post_mono=None, release_held=lambda put_back: None))
        a.post(Asked(time.monotonic()))
        lease = a.post(Grant()).lease
        ink, asker = Ink(), Asker(a, 5.0)
        first = asyncio.create_task(asker.ask(ink, lease, "one", (0, 0, 10, 10), True))
        await asyncio.sleep(0.05)
        second = await asker.ask(ink, lease, "two", (0, 0, 10, 10), True)
        assert isinstance(second, str) and "confirm" in second, "the stale lease cannot ask again"
        a.post(Yes(a.state.ticket.id))
        assert isinstance(await asyncio.wait_for(first, 1), Lease), "the first question still hears its answer"
    asyncio.run(run())


# ------------------------------------------------------------------------ the second model while the user reads
async def answerable(d):
    async with asyncio.timeout(3):
        while not (d.canvas.bubble and d.canvas.bubble.answerable):
            await asyncio.sleep(0.005)
    return d.canvas.bubble


def test_the_card_says_checking_and_offers_no_yes_until_the_second_model_says_safe(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 0.5

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, b = await hold(d, checking=True)
            assert "Checking" in b.text and not b.answerable
            st = d.s.authority.state
            assert st.phase is Phase.CONFIRMING and st.ticket.checking and not st.ticket.accept
            say(d, Yes(b.ticket))
            await asyncio.sleep(0.1)
            assert d.s.authority.state.phase is Phase.CONFIRMING and not posted(d), "a yes before the look is nothing"
            b = await answerable(d)
            assert "Checking" not in b.text and b.text.startswith("Send this?")
            say(d, Yes(b.ticket))
            assert await work == [f"{SEND} (ok)"] and [e.kind for e in posted(d)] == ["mouse_down"]
            assert len(reviewer.briefs) == 1
    asyncio.run(run())


def test_a_no_from_the_second_model_ends_the_question_with_its_reason(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 0.2
    reviewer.answer = lambda item: ("unsafe", "the draft is addressed to the wrong person")

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, b = await hold(d, checking=True)
            out = await work
            assert "denied" in out[0] and "wrong person" in out[0] and not posted(d)
            assert d.s.authority.state.phase is not Phase.CONFIRMING and d.canvas.bubble is None
    asyncio.run(run())


def test_a_look_that_is_already_a_no_asks_the_user_nothing(monkeypatch, tmp_path, reviewer):
    reviewer.answer = lambda item: ("unsafe", "not what the user asked for")

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            out = await d.bridge.call("act", lines=[SEND])
            assert "not what the user asked for" in out[0] and not posted(d)
            assert not [v for v in d.canvas.views if v.bubble and v.bubble.answerable], "no yes was ever offered"
    asyncio.run(run())


def test_the_user_saying_no_does_not_wait_for_the_second_model(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 2.0

    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            work, b = await hold(d, checking=True)
            t0 = time.monotonic()
            say(d, No(b.ticket))
            assert "denied" in (await work)[0] and time.monotonic() - t0 < 1.0
    asyncio.run(run())


def test_test_mode_shows_the_question_without_a_look_and_never_sends(monkeypatch, tmp_path, reviewer, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            work, b = await hold(d)
            assert not b.answerable and "Checking" not in b.text
            assert (await yes_to_each(d, work)) == [f"{SEND} (denied: {TEST_MODE})"]
            assert reviewer.briefs == [] and not posted(d)
    asyncio.run(run())


def test_the_card_closing_does_not_end_the_review_the_rest_of_the_batch_reads():
    from do_it.act.events import DryRunBackend
    from do_it.act.port import InputPort
    from do_it.server.confirm import Asker

    async def go():
        review = asyncio.get_running_loop().create_future()
        asker = Asker(Authority(InputPort(DryRunBackend())), 1)
        watcher = asyncio.ensure_future(asker.vouch(None, 1, review, None))
        await asyncio.sleep(0)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        assert not review.cancelled() and not review.done()

    asyncio.run(go())


def test_a_review_made_on_the_first_picture_is_made_again_when_an_earlier_line_changed_the_screen(monkeypatch, tmp_path, reviewer):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.looks.cancel()
            d.looks = asyncio.create_task(keep_looking(d.s, lambda jpeg: painted(jpeg) if posted(d, "key_down") else jpeg))
            out = await d.bridge.call("act", lines=["press up", 'click 60 48 "Archive"'])
            assert out == ["press up (ok)", 'click 60 48 "Archive" (ok)']
            assert len(reviewer.briefs) == 2, "the picture the first review saw was not the one the click met"
            assert reviewer.briefs[0].items[0].crop != reviewer.briefs[1].items[0].crop
    asyncio.run(run())


def test_a_review_is_kept_when_an_earlier_line_left_the_screen_as_it_was(monkeypatch, tmp_path, reviewer):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            out = await d.bridge.call("act", lines=["press up", 'click 60 48 "Archive"'])
            assert out == ["press up (ok)", 'click 60 48 "Archive" (ok)'] and len(reviewer.briefs) == 1
    asyncio.run(run())
