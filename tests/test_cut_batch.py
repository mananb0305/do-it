"""The user's words while a batch acts cut it, on a session with a fake hand: no event after the cut, what is held is
let go, the model's act returns which lines ran and which were cut, and words from before the batch do nothing."""
import asyncio
import time

from stage import RED
from test_reflex_session import rig, run, until
from test_server import linux_only

from do_it.control import Phase

pytestmark = linux_only

LONG_TYPE = 'type "' + "word " * 400 + '"'


def keys_show(r):
    """Each key shows on the stage, as in a real window: a key that shows nothing ends its batch."""
    r.hand.on_key = lambda key: r.things.append((12 * len(r.things), 360, 8, 8, RED))


async def acting(r, lines):
    keys_show(r)
    s = r.session
    s.asked(time.monotonic())
    await s.call("observe")
    return asyncio.create_task(s.call("act", lines=lines))


def keys(r):
    return [(e.kind, e.key) for e, _ in r.hand.posted if e.kind in ("key_down", "key_up")]


def test_words_during_a_wait_end_the_batch_at_once_and_the_act_says_what_ran_and_what_was_cut():
    async def go():
        async with rig(app=True) as (r, s):
            work = await acting(r, ["press a", "wait 3000", "press b", 'type "c"'])
            await until(lambda: keys(r), "never pressed")
            await asyncio.sleep(0.1)  # inside the wait, once the screen has shown the key
            said = time.monotonic()
            s.steered(said, "no, chromium instead")
            out = await asyncio.wait_for(work, 1)
            ended = time.monotonic()
            assert ended - said < 0.5
            ran, cut, later, last = out[:4]
            assert ran == "press a (ok)"
            assert cut.startswith("wait 3000 (error: ") and "user said something" in cut
            assert later.startswith("press b (cut") and last.startswith('type "c" (cut')
            assert [k for k in keys(r) if k[1] == "b"] == []
            assert s.authority.state.phase is Phase.LISTENING
    run(go)


def test_words_inside_a_long_type_line_stop_the_typing_and_the_act_says_how_far_it_got():
    async def go():
        async with rig(app=True) as (r, s):
            work = await acting(r, [LONG_TYPE, "press enter"])
            await until(lambda: r.hand.count("unicode") >= 3, "never typed")
            s.steered(time.monotonic(), "stop, wrong box")
            out = await asyncio.wait_for(work, 1)
            typed = r.hand.count("unicode")
            await asyncio.sleep(0.1)
            assert r.hand.count("unicode") == typed < 100  # nothing typed after the cut
            assert "typed" in out[0] and "user said something" in out[0]
            assert out[1].startswith("press enter (cut") and ("key_down", "enter") not in keys(r)
    run(go)


def test_a_key_held_when_the_words_come_is_let_go_at_once():
    async def go():
        async with rig(app=True) as (r, s):
            work = await acting(r, ["hold shift", "wait 3000"])
            await until(lambda: ("key_down", "shift") in keys(r), "never held")
            s.steered(time.monotonic())
            assert ("key_up", "shift") in keys(r) and not r.port.held.keys  # before the batch has even noticed
            await asyncio.wait_for(work, 1)
    run(go)


def test_words_said_before_the_batch_began_do_not_cut_it():
    async def go():
        async with rig(app=True) as (r, s):
            said = time.monotonic()
            keys_show(r)
            s.asked(said)
            await s.call("observe")
            work = asyncio.create_task(s.call("act", lines=["press a", "wait 300", "press b"]))
            await until(lambda: keys(r), "never pressed")
            assert s.steered(said, "a sentence the user finished before the batch was granted") == ""
            out = await asyncio.wait_for(work, 2)
            assert out == ["press a (ok)", "wait 300 (ok)", "press b (ok)"]
    run(go)


def test_the_note_for_the_model_says_which_lines_ran_and_which_are_cut():
    async def go():
        async with rig(app=True) as (r, s):
            work = await acting(r, ["press a", "wait 3000", "press b"])
            await until(lambda: keys(r), "never pressed")
            await asyncio.sleep(0.05)  # inside the wait
            note = s.steered(time.monotonic(), "no")
            await work
            ran, cut = note.split("Cut:")
            assert "press a" in ran and "wait 3000" in cut and "press b" in cut and "press a" not in cut
    run(go)


def test_words_after_the_batch_is_over_cut_nothing_and_have_no_note():
    async def go():
        async with rig(app=True) as (r, s):
            work = await acting(r, ["press a"])
            await work
            assert s.steered(time.monotonic(), "thanks") == ""
    run(go)
