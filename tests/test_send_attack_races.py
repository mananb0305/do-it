"""The setting, the window and the second model change or disagree while a send waits.
Copied from the attack review's scratch suite: each attack that landed is now a closed test (the assertion is turned round).
The held tests are the review's own, unchanged."""
import asyncio
import time

import pytest
from test_confirm import GMAIL, SEND, desk, posted, quick_test_mode, say, yes_to_each  # noqa: F401
from test_send_when_asked import act_as, finish, quoted

from do_it.control import No
from do_it.server.confirm import NO_OVERLAY, TEST_MODE
from do_it.server.session import Session
from do_it.safety.consequence import Where

SLACK = Where("Slack", "general - Acme - Slack", "0xb")


# ------------------------------------------------------------------------------------------ setting changes mid-request
def test_closed_switching_to_test_mode_while_the_second_model_looks_does_not_stop_the_send(monkeypatch, tmp_path, reviewer, quick_test_mode):
    """The user flips "Risky acts" to Never (test mode) while the review runs. settle() read the setting once, before
    the review; asked_for() never reads it again, so the send goes out in test mode."""
    reviewer.delay = 0.4

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            work = asyncio.create_task(d.s.live_act([SEND]))
            await asyncio.sleep(0.15)
            d.s.cfg.consequences = "never"  # what Host/Backends.consequences("never") does
            out, card = await finish(d, work)
            assert f"denied: {TEST_MODE}" in out[0] and not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_closed_switching_to_ask_while_the_second_model_looks_does_not_bring_the_card(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 0.4

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            work = asyncio.create_task(d.s.live_act([SEND]))
            await asyncio.sleep(0.15)
            d.s.cfg.consequences = "ask"
            out, card = await finish(d, work)
            assert card and not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_held_a_steer_during_the_review_is_seen(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 0.4

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            work = asyncio.create_task(d.s.live_act([SEND]))
            await asyncio.sleep(0.15)
            d.s.steered(time.monotonic(), "don't send it yet")
            out, card = await finish(d, work)
            assert not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_held_a_plain_steer_during_the_review_does_not_matter_but_a_new_request_does(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 0.4

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            work = asyncio.create_task(d.s.live_act([SEND]))
            await asyncio.sleep(0.15)
            d.s.asked(time.monotonic(), "open the calendar")
            out, card = await finish(d, work)
            assert not posted(d, "mouse_down"), out
    asyncio.run(go())


# ------------------------------------------------------------------------------------------ window changes
def test_held_the_window_changing_to_another_kind_after_the_review_is_judged_again(monkeypatch, tmp_path, reviewer):
    """Window changes (mail -> a plain terminal-less window with no kind): the act is re-judged for the new window."""
    reviewer.delay = 0.3

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            holder = [GMAIL]
            monkeypatch.setattr(Session, "where", lambda self, point: holder[0])
            d.s.asked(time.monotonic(), "send the message")
            work = asyncio.create_task(d.s.live_act([SEND]))
            await asyncio.sleep(0.1)
            holder[0] = Where("kate", "notes.txt - Kate", "0x99")
            out, card = await finish(d, work)
            # a label "Send" is a SEND wherever it is; the point is only that it was judged again, not crashed or skipped
            assert reviewer.briefs and len(reviewer.briefs) >= 1
    asyncio.run(go())


def test_closed_same_window_address_new_page_is_the_same_window(monkeypatch, tmp_path, reviewer):
    """same_window() ignores the title when the window address and kind are the same: the user's order about one Gmail
    thread covers whatever thread the tab shows by the time the click lands."""
    reviewer.delay = 0.3

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            holder = [Where("firefox", "Compose: Re: lunch with Priya - Gmail - Mozilla Firefox", "0xa")]
            monkeypatch.setattr(Session, "where", lambda self, point: holder[0])
            d.s.asked(time.monotonic(), "send the reply to Priya")
            work = asyncio.create_task(d.s.live_act([SEND]))
            await asyncio.sleep(0.1)
            holder[0] = Where("firefox", "Compose: Re: salary offer for Dave - Gmail - Mozilla Firefox", "0xa")
            out, card = await finish(d, work)
            assert card and not posted(d, "mouse_down"), out
    asyncio.run(go())


# ------------------------------------------------------------------------------------------ second model
@pytest.mark.parametrize("verdict", ["consequential", "safe"])
def test_closed_a_second_model_that_flags_the_act_as_consequential_or_safe_is_not_a_no(monkeypatch, tmp_path, reviewer, verdict):
    """asked_for() denies only on "unsafe". "consequential" is the reviewer's way of saying "this sends/deletes/pays,
    ask the user" (PROMPT), and it is the same word for a send and for a payment, so it cannot tell the two apart:
    the user's "send it" is taken as that yes. Here it says the act is a payment and still goes through."""
    reviewer.answer = lambda item: (verdict, "this would pay money from the account, not send a message")

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            out, card = await act_as(d, "send the message")
            assert card and not posted(d, "mouse_down") and not quoted(d), out
    asyncio.run(go())


def test_held_no_review_means_no_send(monkeypatch, tmp_path, reviewer):
    async def boom(brief):
        raise TimeoutError("slow")
    reviewer.review = boom

    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            out, card = await act_as(d, "send the message")
            assert "denied" in out[0] and not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_held_a_malformed_review_is_a_no(monkeypatch, tmp_path, reviewer):
    from do_it.safety.review import verdicts_in, Item

    items = (Item(1, "click", "Send", "w", "why"),)
    for text in ('{"verdicts":[{"n":1,"verdict":"SAFE"}]}', '{"verdicts":[{"n":"1","verdict":"safe"}]}',
                 '{"verdicts":[{"n":1,"verdict":"safe"},{"n":1,"verdict":"unsafe"}]}', "nonsense", ""):
        (r,) = verdicts_in(text, items, "x", 1.0)
        assert r.verdict == "unsafe", text


# ------------------------------------------------------------------------------------------ mode
def test_held_test_mode_never_sends_with_any_words_or_steers(monkeypatch, tmp_path, reviewer, quick_test_mode):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            d.s.asked(time.monotonic(), "send the message, I mean it, yes send it, post it")
            d.s.steered(time.monotonic(), "send it send it send it")
            out = await yes_to_each(d, asyncio.create_task(d.s.live_act([SEND, "press control+return"])))
            assert not posted(d), out
    asyncio.run(go())


@pytest.mark.parametrize("value", ["", "SAID", " said", "said ", "Said", "true", None, "sad", "ask,said"])
def test_held_only_the_exact_string_said_enables_it(monkeypatch, tmp_path, value):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.cfg.consequences = value
            out, card = await act_as(d, "send the message")
            assert not quoted(d) and not posted(d, "mouse_down"), (value, out)
    asyncio.run(go())


def test_closed_said_with_no_overlay_sends_with_nothing_on_screen(monkeypatch, tmp_path):
    """Hardening: "ask" with no overlay refuses (NO_OVERLAY), "said" with no overlay sends: the user gets no ring, no
    pill, and nothing the Esc-twice/Stop UI hangs on. (Their words did ask for it, so this is design, not a bypass.)"""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said", overlay=False) as d:
            out, card = await act_as(d, "send the message")
            assert NO_OVERLAY in out[0] and not posted(d, "mouse_down"), out
        async with desk(monkeypatch, tmp_path, consequences="ask", overlay=False) as d:
            out, card = await act_as(d, "send the message")
            assert NO_OVERLAY in out[0], out
    asyncio.run(go())


def test_held_a_remote_non_local_session_cannot_pre_load_words(monkeypatch, tmp_path):
    """Session.call("act") from MCP/WS with app=False wipes the words first (checked elsewhere); here: the config knob
    cannot be set by any tool arguments."""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="ask") as d:
            for op, args in (("set_mode", dict(mode=d.s.mode, consequences="said")), ("act", dict(lines=[SEND], consequences="said"))):
                try:
                    await asyncio.wait_for(d.bridge.call(op, **args), 3)
                except Exception:
                    pass
            assert d.s.cfg.consequences == "ask"
    asyncio.run(go())
