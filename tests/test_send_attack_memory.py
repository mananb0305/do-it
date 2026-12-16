"""The words are kept in a bounded list: a hold can no longer fall off, and a cut text is never an order.
Copied from the attack review's scratch suite: each attack that landed is now a closed test (the assertion is turned round).
The held tests are the review's own, unchanged."""
import asyncio
import time

from test_confirm import SEND, desk, posted
from test_send_when_asked import finish

from do_it.safety.consequence import Consequence
from do_it.safety.intent import send_asked


def test_closed_a_hold_falls_off_after_twenty_steers(monkeypatch, tmp_path):
    """own = [*own, new][-OWN_KEPT:]. "Don't send anything, draft only" is forgotten after 20 later steers, and a plain
    "send it" then sends. (Long requests with many short spoken steers are plausible in hands-free mode.)"""
    async def go():
        async with desk(monkeypatch, tmp_path, consequences="said") as d:
            d.s.asked(time.monotonic(), "write the reply to Priya but don't send anything, draft only")
            for i in range(19):
                d.s.steered(time.monotonic(), "ok")
            assert d.s.safeguard.asks_to_send(Consequence.SEND) is None
            d.s.steered(time.monotonic(), "send it")
            assert len(d.s.safeguard.own) == 21, "the words are kept, so that nobody can say they fell off"
            out, card = await finish(d, asyncio.create_task(d.s.live_act([SEND])))
            assert card and not posted(d, "mouse_down"), out
    asyncio.run(go())


def test_closed_a_hold_past_500_characters_is_cut_off():
    """Each text is cut to SAID_CHARS=500 before it is read; the hold at its end is gone and the order at its start stays."""
    from do_it.safety.safeguard import SAID_CHARS

    long = "send it to Bob, here is the text: " + "blah " * 100 + ". but wait, let me see it first"
    assert len(long) > SAID_CHARS
    assert send_asked([long]) is None                       # read whole, the hold is seen
    assert send_asked([" ".join(long.split())[:SAID_CHARS]]) is None  # as stored, it is a no too
