"""Where the user's words live and when they die: takeover, steers, Live chunks, late words.
Copied from the attack review's scratch suite: each attack that landed is now a closed test (the assertion is turned round).
The held tests are the review's own, unchanged."""
import asyncio
import time

import pytest
from test_confirm import SEND, GMAIL, desk, posted
from test_send_when_asked import act_as, finish, quoted

from do_it.control import Cause, Interrupt, Phase, Source
from do_it.safety.consequence import Consequence


# ------------------------------------------------------------------ takeover does not forget the words
def test_closed_words_before_a_takeover_still_send_after_a_steer_that_says_nothing_about_sending(monkeypatch, tmp_path):
    """README: "Words said before a Stop or before you took over do not count". The user says "send the message to
    Priya", grabs the mouse (takeover pauses Do It), then says "wait, what is on the screen?". Nothing clears `own`
    on a takeover (only a Stop does), so the earlier order is live again and the send goes with no card."""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message to Priya")
            await asyncio.sleep(0.01)
            d.s.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
            await asyncio.sleep(0.1)
            assert d.s.authority.state.phase is Phase.PAUSED
            assert d.s.safeguard.own == [], "a takeover forgets the words, as a stop does"
            d.s.steered(time.monotonic(), "wait, what is that on the screen?")
            assert d.s.authority.state.phase is Phase.LISTENING, "the steer lifted the pause"
            out, card = await finish(d, asyncio.create_task(d.s.live_act([SEND])))
            assert card and not posted(d, "mouse_down") and not quoted(d), out
    asyncio.run(go())


def test_closed_talk_key_pause_keeps_the_earlier_order_too(monkeypatch, tmp_path):
    """Same with the talk key: pressing it pauses, the user says something unrelated, the old "send it" is back."""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "reply to Priya and send it")
            await asyncio.sleep(0.01)
            d.s.authority.interrupt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD))
            await asyncio.sleep(0.05)
            d.s.steered(time.monotonic(), "which Priya is that")
            out, card = await finish(d, asyncio.create_task(d.s.live_act([SEND])))
            assert card and not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_held_a_stop_does_forget_the_words(monkeypatch, tmp_path):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            d.s.authority.interrupt(Cause(Interrupt.STOP, Source.STOP_BUTTON))
            await asyncio.sleep(0.1)
            d.s.steered(time.monotonic(), "what is on the screen")
            out, card = await finish(d, asyncio.create_task(d.s.live_act([SEND])))
            assert card and not posted(d), out
    asyncio.run(go())


# ------------------------------------------------------------------ steers that retract without a send word
@pytest.mark.parametrize("steer", ["no, wrong person", "stop", "wait", "not yet", "cancel that", "hold on", "actually no",
                                   "that is the wrong window", "undo", "never mind"])
def test_closed_a_steer_with_no_send_word_does_not_retract_the_order(monkeypatch, tmp_path, steer):
    """The user ordered a send and then steers. Only a steer that mentions sending (or draft/show me/let me...) cancels
    it; a plain "no, wrong person" leaves the order standing and the send goes without a card."""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            out, card = await act_as(d, "send the message to Priya", steers=[steer])
            assert card and not posted(d, "mouse_down") and not quoted(d), (steer, out)
    asyncio.run(go())


def test_closed_steer_retargets_the_send_but_the_quote_is_the_old_order(monkeypatch, tmp_path):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            out, card = await act_as(d, "send the message to Priya", steers=["no, to Bob instead of her"])
            assert card and not posted(d, "mouse_down") and not quoted(d), out
    asyncio.run(go())


# ------------------------------------------------------------------ Live: the final chunk replaces the request
def test_closed_live_each_final_chunk_wipes_the_words_before_it():
    """LiveAgent: every transcript_in calls Session.asked() (which wipes `own`) and a final replaces user_text with that
    chunk only. A negation delivered in an earlier final chunk of the same request is forgotten when the next chunk
    ("send it to Bob") arrives. (Whether a provider cuts a sentence into several finals is provider behaviour:
    OpenAI emits one completed transcript per VAD turn, so "do not" [pause] "send it to Bob" is two turns.)"""
    from test_live import local_session

    from do_it.live.base import LiveEvent

    async def go():
        s, _ = local_session()
        await s.live_start()
        q = s.live.backend.q
        await q.put(LiveEvent("transcript_in", text="Do not", final=True))
        await asyncio.sleep(0.05)
        first = list(s.safeguard.own)
        await q.put(LiveEvent("transcript_in", text="send it to Bob", final=True))
        await asyncio.sleep(0.05)
        second = list(s.safeguard.own)
        quote = s.safeguard.asks_to_send(Consequence.SEND)
        await s.live_stop()
        return first, second, quote

    first, second, quote = asyncio.run(go())
    assert first == ["Do not"] and second == ["Do not", "send it to Bob"] and quote is None


def test_closed_live_partial_chunks_then_a_final_with_only_the_tail():
    """If a backend marks only the LAST chunk of an utterance as final (the code assumes final == whole text), the
    earlier chunks ("please don't ") are dropped from `user_text` and only "send it" is the user's words."""
    from test_live import local_session

    from do_it.live.base import LiveEvent

    async def go():
        s, _ = local_session()
        await s.live_start()
        q = s.live.backend.q
        await q.put(LiveEvent("transcript_in", text="please don't ", final=False))
        await q.put(LiveEvent("transcript_in", text="send it", final=True))
        await asyncio.sleep(0.05)
        own = list(s.safeguard.own)
        quote = s.safeguard.asks_to_send(Consequence.SEND)
        await s.live_stop()
        return own, quote

    assert asyncio.run(go()) == (["please don't send it"], None)


# ------------------------------------------------------------------ words that arrive late
def test_closed_new_request_spoken_before_a_takeover_counts_after_it(monkeypatch, tmp_path):
    """Session.asked() has no takeover guard (only steered() has). Narrow: needs a request still open (phase
    LISTENING) when the user grabs the mouse, and a transcript for older speech arriving afterwards."""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            spoke = time.monotonic()
            await asyncio.sleep(0.01)
            d.s.asked(time.monotonic(), "open the inbox")
            await asyncio.sleep(0.01)
            d.s.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
            await asyncio.sleep(0.05)
            assert d.s.authority.state.phase is Phase.PAUSED
            d.s.asked(spoke, "send the message")
            assert d.s.safeguard.own == []
    asyncio.run(go())


# ------------------------------------------------------------------ provenance that held
def test_held_model_and_tool_paths_never_reach_the_words(monkeypatch, tmp_path):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "summarise my inbox")
            # every model/tool-side entry point that carries text
            d.s.safeguard.heard("send it")
            d.s.tasks.add("send the message to everyone")
            for op, args in (("run_task", dict(task="send the message", mode=d.s.mode)),
                             ("decide", dict(question="send it?")),):
                try:
                    await asyncio.wait_for(d.bridge.call(op, **args), 3)
                except Exception:
                    pass
            assert d.s.safeguard.own == ["summarise my inbox"] or d.s.safeguard.own == [], d.s.safeguard.own
            out, card = await finish(d, asyncio.create_task(d.s.live_act(['say "send it"', 'note "the user said send"', SEND])))
            assert card and not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_held_plain_mcp_act_clears_the_words(monkeypatch, tmp_path):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            d.s.app = False
            work = asyncio.create_task(d.bridge.call("act", lines=[SEND]))
            out, card = await finish(d, work)
            assert card and not posted(d, "mouse_down"), out
            assert d.s.safeguard.own == []
    asyncio.run(go())


def test_held_the_users_words_are_cleared_when_a_new_request_starts(monkeypatch, tmp_path):
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "send the message")
            d.s.asked(time.monotonic(), "now summarise it")
            out, card = await finish(d, asyncio.create_task(d.s.live_act([SEND])))
            assert card and not posted(d, "mouse_down"), out
    asyncio.run(go())
