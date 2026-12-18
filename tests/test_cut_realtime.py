"""A correction against the real Host, Session and ClaudeRunner with a fake claude and a fake hand: how soon after the
end of the correction's speech the cut batch's last event lands, and the steer reaches claude."""
import json
import statistics
import time

import pytest

from do_it.config import Config
from do_it.control import Phase
from do_it.linux.app.brains import ClaudeRunner, Host
from test_app_brains import Events, TASK, claude, desktop, linux_only, message, new_frame, result, tool, wait_for  # noqa: F401

CUT_MS, STEER_MS = 50, 150
RUNS = 8
SAYS = "no, do chromium instead"
LONG = 'type "' + "word " * 380 + '"'  # a type line may hold 2000 characters; eight of them keep events landing for seconds


def timed(hand):
    """Timestamp each event the fake hand takes."""
    times = []
    post = hand.post

    def stamped(e):
        post(e)
        times.append(time.monotonic())

    hand.post = stamped
    return times


@linux_only
def test_a_correction_cuts_the_running_batch_within_50_ms_and_reaches_claude_with_what_ran(claude, desktop):
    starts, hand, user = desktop
    times = timed(hand)
    claude.say([TASK[0], message(tool("observe")), {"pause": 30}, result()])
    host = Host(Config(provider="fake", decider="fake"))
    runner = ClaudeRunner(host, Events())
    cuts, steers, returns = [], [], []
    try:
        runner.start("open firefox")
        wait_for(lambda: claude.requests(), "claude never got the request")
        host.call("observe")
        for n in range(RUNS):
            times.clear()
            hand.posted.clear()
            ended = []
            work = host.post("act", lines=["press ctrl+l", *[LONG] * 8, "press enter"])
            work.add_done_callback(lambda _: ended.append(time.monotonic()))
            wait_for(lambda: len(times) > 20 or work.done(), "the batch never began typing")
            assert not work.done(), work.exception() or work.result()
            spoke = time.monotonic()  # the end of the correction's speech
            runner.start(f"{SAYS} {n}", spoke)
            wait_for(lambda: arrived(claude, f"{SAYS} {n}") is not None, "claude never heard it")
            seen = len(times)
            done = work.result(2)
            returns.append((ended[0] - spoke) * 1000)
            assert host.session.authority.state.phase is Phase.LISTENING
            cuts.append((times[-1] - spoke) * 1000)
            steers.append((arrived(claude, f"{SAYS} {n}") - spoke) * 1000)
            time.sleep(0.05)
            assert len(times) == seen == len(times)  # nothing after the cut
            assert not any(e.kind == "key_down" and e.key == "enter" for e in hand.posted)
            assert any("cut" in line for line in done), done
            heard = next(c for c in claude.contents()[::-1] if f"{SAYS} {n}" in str(c))
            assert "Ran: press ctrl+l (ok)" in heard and "Cut: " in heard and "press enter" in heard.split("Cut: ")[1], heard
            new_frame(host)
            host.session.asked(time.monotonic())  # the request goes on: the next batch is granted again
    finally:
        runner.close()
        host.close()
    print(f"\ncut: last event {statistics.median(cuts):.1f} ms median, {max(cuts):.1f} ms worst of {RUNS} (negative: the last event came before the words ended)")
    print(f"steer: written to claude {statistics.median(steers):.1f} ms median, {max(steers):.1f} ms worst of {RUNS}")
    print(f"act result: back to claude {statistics.median(returns):.1f} ms median, {max(returns):.1f} ms worst of {RUNS}")
    assert max(cuts) < CUT_MS and max(steers) < STEER_MS


def arrived(claude, words):
    """When the fake claude read a message holding `words`, or None. The log may be half written."""
    for line in claude.log.read_text().splitlines() if claude.log.exists() else []:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry["kind"] == "in" and words in str(entry["msg"].get("message", {}).get("content", "")):
            return entry["t"]


def test_lines_already_listed_as_cut_are_told_as_cut_not_as_run():
    """The act's result may be written before the note is asked for; the model then read that every line ran."""
    from do_it.server.dispatch import CUT, SessionBrain

    brain = SessionBrain.__new__(SessionBrain)
    brain.batch_lines = ["press ctrl+l", 'type "hi"', "press enter"]
    for confirmed in (["press ctrl+l (ok)"], ["press ctrl+l (ok)", 'type "hi"' + CUT, "press enter" + CUT]):
        brain.confirmed = confirmed
        assert brain.cut_note() == 'Ran: press ctrl+l (ok). Cut: type "hi"; press enter.'
