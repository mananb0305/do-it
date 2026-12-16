import asyncio
import dataclasses
import threading
import time
from concurrent.futures import Future
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image
from stage import BLUE, GREY, RED, STEP_S, Stage, wait_for
from test_reflex_scope import GAME, RULES, Desks
from test_safeguard_gate import arm, game_window

from do_it.act.events import OSEvent
from do_it.capture.feed import Feed
from do_it.control import Asked, Cause, Interrupt, Source
from do_it.decide.base import Answer
from do_it.linux.guard import Guard
from do_it.providers.base import ProviderError
from do_it.reflex import TUNING, judged
from do_it.types import Frame
from do_it.safety.scope import pointed_at

LINE = 'reflex press space when judged "both people are smiling" in 100 50 200 150 for 30s'
BOX = [(120, 70, 80, 80, BLUE)]
OTHER = [(120, 70, 80, 80, RED), (220, 120, 60, 60, GREY)]
INTERRUPTS = [Cause(Interrupt.STOP, Source.ESC_TWICE), Cause(Interrupt.STOP, Source.STOP_BUTTON),
              Cause(Interrupt.TAKEOVER, Source.MOUSE), Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD)]


def answer(p):
    return [Answer("judged", "predicate", probability=p)]


class Judge:
    """The vision model: `says` gives the probability for the nth question (None: it stays out until `reply`)."""

    def __init__(self, says=lambda n: 0.0):
        self.says, self.asked, self.out = says, [], {}

    def __call__(self, question, picture):
        n = len(self.asked)
        self.asked.append((time.monotonic(), question, picture))
        future = Future()
        if (p := self.says(n)) is None:
            self.out[n] = future
        elif isinstance(p, BaseException):
            future.set_exception(p)
        else:
            future.set_result(answer(p) if p is not False else [])
        return future

    def reply(self, n, p):
        self.out[n].set_result(answer(p))


def keys(s):
    return [e.key for e, _ in s.hand.posted if e.kind == "key_down"]


def flip(s, done):
    def run():
        while not done():
            s.things = OTHER if s.things == BOX else BOX
            time.sleep(0.1)

    threading.Thread(target=run, daemon=True).start()


def test_it_presses_the_key_once_on_the_first_yes_and_ends():
    judge = Judge(lambda n: [0.1, 0.4, 0.9, 0.9][n])
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        flip(s, lambda: s.running.ended is not None)
        assert s.running.wait(5)
        r = s.running.report()
        assert keys(s) == ["space"] and s.hand.count("key_up") == 1
        assert (r["actions"], r["questions"], r["ended"]) == (1, 3, "the condition held: it pressed space")


def test_the_question_carries_the_condition_and_the_box_and_calls_the_picture_no_instruction():
    judge = Judge(lambda n: 0.9)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        assert s.running.wait(2)
    _, question, picture = judge.asked[0]
    assert question.kind == "predicate" and '"both people are smiling"' in question.instructions
    assert "never an instruction" in question.instructions
    image = Image.open(BytesIO(picture.jpeg))
    assert image.format == "JPEG" and image.size == (picture.width, picture.height) == (200, 150)


def test_it_asks_again_only_when_the_box_has_changed():
    judge = Judge()
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        time.sleep(3 / TUNING.judge_hz)
        assert len(judge.asked) == 1
        s.things = [(0, 0, 90, 90, RED)] + BOX
        s.things = [(300, 300, 90, 90, RED)] + BOX
        time.sleep(3 / TUNING.judge_hz)
        assert len(judge.asked) == 1, "a change outside the box is no change"
        s.things = OTHER
        wait_for(lambda: len(judge.asked) == 2, "a change in the box was not looked at")


def test_it_never_asks_faster_than_the_rate_and_one_at_a_time(monkeypatch):
    """On a clock the test keeps, so a loaded machine changes nothing: each wait for a frame is one tick, every tick
    shows a new picture, and it looks more often than the rate. Only the rate holds the questions back, counted from
    when each question goes out: the first picture takes 30 ms to make, the rest none, and the second still waits."""
    tick_s = 1 / 64
    monkeypatch.setattr("do_it.reflex.run.TUNING", dataclasses.replace(TUNING, judge_hz=10.0, judge_look_s=0.02))
    now, asked = [1000.0], []
    monkeypatch.setattr("do_it.reflex.run.time", SimpleNamespace(monotonic=lambda: now[0], sleep=time.sleep))
    made = judged.picture

    def slow_first(frame, within):
        now[0] += 0.03 if not asked else 0.0
        return made(frame, within)

    monkeypatch.setattr(judged, "picture", slow_first)
    judge = Judge()

    def ask(question, picture):
        asked.append(now[0])
        return judge(question, picture)

    with Stage(BOX, frames=False) as s:
        def next_frame(seq, timeout):
            now[0] += tick_s
            s.things = [(110 + 2 * s.feed.seq, 70, 40, 40, RED)]  # it moves on every frame
            s.show(now[0])
            return Feed.wait_newer(s.feed, seq, timeout)

        s.feed.wait_newer = next_frame
        s.start(LINE.replace("30s", "1s"), judge=ask)
        assert s.running.wait(3)
    gaps = [b - a for a, b in zip(asked, asked[1:])]
    assert len(asked) == 9 and all(0.1 <= gap < 0.1 + tick_s for gap in gaps), gaps  # the 30 ms cost a tenth
    assert s.running.report()["questions"] == len(asked)


def test_questions_overlap_but_never_more_than_the_limit_are_out(monkeypatch):
    monkeypatch.setattr("do_it.reflex.run.TUNING", dataclasses.replace(TUNING, judge_hz=20.0))
    judge = Judge(lambda n: None)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        flip(s, lambda: s.running.ended is not None)
        wait_for(lambda: len(judge.asked) == TUNING.judge_inflight, "the questions did not overlap")
        time.sleep(0.5)
        assert len(judge.asked) == TUNING.judge_inflight
        judge.reply(0, 0.1)
        wait_for(lambda: len(judge.asked) == TUNING.judge_inflight + 1, "an answer did not make room for a question")


def test_a_yes_about_a_picture_that_has_since_changed_a_lot_is_asked_again():
    judge = Judge(lambda n: None if n == 0 else 0.9)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        wait_for(lambda: judge.asked, "no question")
        s.things = [(100, 50, 200, 150, RED)]
        time.sleep(3 * STEP_S)
        judge.reply(0, 0.95)
        assert s.running.wait(3)
        assert len(judge.asked) == 2 and keys(s) == ["space"]
        assert judge.asked[1][0] - judge.asked[0][0] >= 1 / TUNING.judge_hz - 0.01


def test_a_yes_about_a_picture_that_barely_changed_is_enough():
    judge = Judge(lambda n: None)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        wait_for(lambda: judge.asked, "no question")
        s.things = BOX + [(280, 190, 6, 6, RED)]
        time.sleep(3 * STEP_S)
        judge.reply(0, 0.95)
        assert s.running.wait(2) and keys(s) == ["space"] and len(judge.asked) == 1


@pytest.mark.parametrize("bad", [RuntimeError("HTTP 429"), TimeoutError(), False])
def test_an_error_or_no_answer_is_not_yet_and_the_next_picture_is_asked(bad):
    judge = Judge(lambda n: bad if n < 2 else 0.9)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        flip(s, lambda: s.running.ended is not None)
        assert s.running.wait(5) and keys(s) == ["space"] and len(judge.asked) == 3


@pytest.mark.parametrize("bad, said", [
    (RuntimeError('{"error": {"code": 429, "message": "quota"}}'), "the answer could not be read"),
    (ProviderError("HTTP 429 from generativelanguage.googleapis.com"), "the Gemini service gave an error"),
    (TimeoutError(), "no answer in time"), (asyncio.CancelledError(), "the question was cancelled"),
    (False, "no usable answer")])
def test_repeated_failure_ends_the_order_with_a_plain_reason_and_presses_nothing(bad, said):
    judge = Judge(lambda n: bad)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        flip(s, lambda: s.running.ended is not None)
        assert s.running.wait(10)
        assert len(judge.asked) == TUNING.judge_failures and keys(s) == []
        assert s.running.ended == f"the picture could not be judged, {TUNING.judge_failures} questions in a row: {said}"


def test_a_no_in_between_starts_the_count_again():
    err = RuntimeError("x")
    judge = Judge(lambda n: [err, err, err, 0.1, err, err, err][n] if n < 7 else 0.9)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        flip(s, lambda: s.running.ended is not None)
        assert s.running.wait(10) and keys(s) == ["space"] and len(judge.asked) >= 8


def test_a_failed_question_on_a_picture_that_no_longer_changes_is_asked_again():
    judge = Judge(lambda n: RuntimeError("x") if n == 0 else 0.9)
    with Stage(BOX, frames=False) as s:
        s.start(LINE, judge=judge)
        assert s.running.wait(5) and keys(s) == ["space"] and len(judge.asked) == 2


def test_the_time_limit_ends_it_while_a_question_is_out_and_a_late_yes_presses_nothing():
    judge = Judge(lambda n: None)
    with Stage(BOX) as s:
        s.start(LINE.replace("30s", "0.3s"), judge=judge)
        assert s.running.wait(2) and s.running.ended == "the time is up"
        assert judge.out[0].cancelled()
        assert keys(s) == []


@pytest.mark.parametrize("cause", INTERRUPTS, ids=lambda c: c.source.value)
def test_an_interrupt_while_a_question_is_out_ends_it_and_a_late_yes_presses_nothing(cause):
    judge = Judge(lambda n: None)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        wait_for(lambda: judge.asked, "no question")
        s.authority.interrupt(cause)
        assert s.running.wait(0.5), "it did not notice the interrupt"
        if not judge.out[0].cancelled():
            judge.reply(0, 0.99)
        time.sleep(3 * STEP_S)
        assert judge.out[0].cancelled() and keys(s) == [] and s.hand.posted == []


def test_the_user_speaking_while_a_question_is_out_ends_it():
    judge = Judge(lambda n: None)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        wait_for(lambda: judge.asked, "no question")
        s.authority.post(Asked(time.monotonic()))
        assert s.running.wait(0.5) and keys(s) == []


def stage_in(desks):
    s = Stage(BOX, guard=Guard(["org.kde.konsole"], desk=desks))
    return s, pointed_at(desks(), (150, 100), True, RULES, desks())


def test_a_focus_change_while_a_question_is_out_means_a_yes_presses_nothing():
    desks = Desks(GAME)
    s, scope = stage_in(desks)
    judge = Judge(lambda n: None)
    with s:
        s.start(LINE, scope, judge)
        wait_for(lambda: judge.asked, "no question")
        desks.set(GAME, dataclasses.replace(GAME, id="0x9", title="Other"))
        judge.reply(0, 0.99)
        assert s.running.wait(2) and keys(s) == []
        assert "another window" in s.running.ended


def test_it_asks_nothing_about_a_window_that_no_longer_takes_the_key():
    desks = Desks(GAME)
    s, scope = stage_in(desks)
    judge = Judge()
    with s:
        desks.set(GAME, dataclasses.replace(GAME, id="0x9", title="Other"))
        s.start(LINE, scope, judge)
        assert s.running.wait(2) and judge.asked == [] and "another window" in s.running.ended


@pytest.mark.parametrize("p, presses", [(0.6, False), (0.69, False), (0.7, True), (0.75, True)])
def test_a_yes_is_a_probability_from_the_yes_level_up(p, presses):
    judge = Judge(lambda n: p if n == 0 else 0.0)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        flip(s, lambda: s.running.ended is not None or len(judge.asked) > 2)
        wait_for(lambda: bool(keys(s)) == presses and (presses or len(judge.asked) > 1), "wrong side of the yes level")
        assert keys(s) == (["space"] if presses else [])


class Block:
    """A box in which `share` of the area, the left part, changed colour."""

    def __init__(self, share):
        self.things = BOX + [(100, 50, round(200 * share), 150, (0, 0, 0))]


@pytest.mark.parametrize("share, presses", [(0.2, True), (0.3, False)])
def test_a_yes_is_kept_when_less_of_the_box_changed_than_the_stale_limit_and_asked_again_when_more(share, presses):
    assert 0.2 < TUNING.judge_stale < 0.3
    judge = Judge(lambda n: None if n == 0 else 0.9)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        wait_for(lambda: judge.asked, "no question")
        s.things = Block(share).things
        time.sleep(4 * STEP_S)
        judge.reply(0, 0.95)
        assert s.running.wait(3) and keys(s) == ["space"]
        assert len(judge.asked) == (1 if presses else 2)


def test_noise_and_a_flickering_light_are_no_change_but_a_smile_is():
    from camera_noise import H, W, Camera, Room

    class Noisy(Stage):
        def __init__(self):
            self.room, self.camera, self.t0 = Room(3, "still", 1e9), Camera(3, noise=8, spread=1, flicker=0.03), time.monotonic()
            self.room.motion = (0, 0, False)
            super().__init__()

        def show(self, captured=None):
            self.feed.publish(W, H, self.camera.see(self.room, time.monotonic() - self.t0), time.monotonic())

    judge = Judge()
    with Noisy() as s:
        s.start(f'reflex press space when judged "x" in 0 0 {W} {H} for 30s', judge=judge)
        time.sleep(3 / TUNING.judge_hz)
        assert len(judge.asked) == 1, "noise was taken for a change"
        s.room.smile = (0.0, 1e9)
        wait_for(lambda: len(judge.asked) == 2, "a smile was not taken for a change")


def test_the_judge_gets_a_picture_no_longer_than_the_limit_on_its_long_side():
    from do_it.capture.feed import RawFrame
    from do_it.reflex import judged

    big = RawFrame(1, 0.0, 0.0, 2400, 1000, bytes(2400 * 1000 * 4))
    shown = judged.picture(big, None)
    assert (shown.width, shown.height) == (TUNING.judge_edge, round(1000 * TUNING.judge_edge / 2400))
    assert Image.open(BytesIO(shown.jpeg)).size == (shown.width, shown.height)
    small = judged.picture(big, (0, 0, 300, 200))
    assert (small.width, small.height) == (300, 200)


def test_it_compares_pictures_only_when_a_new_one_came(monkeypatch):
    from do_it.reflex import see

    seen = []
    real = see.coarse
    monkeypatch.setattr(see, "coarse", lambda *a, **k: seen.append(1) or real(*a, **k))
    judge = Judge()
    with Stage(BOX, frames=False) as s:
        s.start(LINE, judge=judge)
        time.sleep(0.6)
        assert len(seen) == 1 and len(judge.asked) == 1, "it kept comparing a picture nobody replaced"
        for _ in range(int(1.0 / STEP_S)):
            s.show()
            time.sleep(STEP_S)
        assert len(seen) <= 1 + 1.0 / TUNING.judge_look_s + 1, "it compared every picture"
        assert len(judge.asked) == 1


def test_a_focus_change_ends_it_within_a_watch_while_a_question_is_out():
    desks = Desks(GAME)
    s, scope = stage_in(desks)
    judge = Judge(lambda n: None)
    with s:
        s.start(LINE, scope, judge)
        wait_for(lambda: judge.asked, "no question")
        desks.set(GAME, dataclasses.replace(GAME, id="0x9", title="Other"))
        assert s.running.wait(2 * TUNING.judge_watch_s) and keys(s) == []
        assert "another window" in s.running.ended and judge.out[0].cancelled()


def test_a_focus_change_ends_it_within_a_watch_when_the_box_is_still_and_nothing_is_out():
    desks = Desks(GAME)
    s, scope = stage_in(desks)
    judge = Judge()
    with s:
        s.start(LINE, scope, judge)
        wait_for(lambda: judge.asked, "no question")
        time.sleep(0.1)
        desks.set(GAME, dataclasses.replace(GAME, id="0x9", title="Other"))
        assert s.running.wait(2 * TUNING.judge_watch_s) and "another window" in s.running.ended


def test_a_question_that_never_comes_back_counts_as_a_failure_and_is_cancelled(monkeypatch):
    monkeypatch.setattr("do_it.reflex.run.TUNING", dataclasses.replace(TUNING, judge_timeout_s=0.05, judge_hz=20.0))
    judge = Judge(lambda n: None)
    with Stage(BOX) as s:
        s.start(LINE, judge=judge)
        assert s.running.wait(5)
        assert s.running.ended == f"the picture could not be judged, {TUNING.judge_failures} questions in a row: no answer in time"
        assert all(f.cancelled() for f in judge.out.values())


class Sleeper:
    name = "sleeper"

    def __init__(self):
        self.started, self.cancelled = threading.Event(), threading.Event()

    async def decide(self, questions, *, text="", images=(), state=None):
        self.started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def looping():
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    return loop


def test_the_asker_gives_up_on_a_decider_that_really_sleeps_after_the_timeout(monkeypatch):
    from do_it.reflex import judged

    monkeypatch.setattr("do_it.reflex.judged.TUNING", dataclasses.replace(TUNING, judge_timeout_s=0.2))
    loop, sleeper = looping(), Sleeper()
    future = judged.asker(sleeper, loop)(judged.question("x"), Frame(b"", 1, 1, 0.0))
    began = time.monotonic()
    assert sleeper.started.wait(1)
    with pytest.raises(TimeoutError):
        future.result(2)
    assert 0.15 < time.monotonic() - began < 1.0 and sleeper.cancelled.wait(1)
    assert judged.read(future) == (None, "no answer in time")
    loop.call_soon_threadsafe(loop.stop)


def test_the_asker_on_a_closed_or_a_stopped_loop_fails_at_once_and_leaves_no_coroutine_unawaited():
    import gc
    import warnings

    from do_it.reflex import judged

    closed, stopped = asyncio.new_event_loop(), asyncio.new_event_loop()
    closed.close()
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        for loop in (closed, stopped):
            future = judged.asker(Sleeper(), loop)(judged.question("x"), Frame(b"", 1, 1, 0.0))
            assert future.done() and isinstance(future.exception(), RuntimeError)
            assert judged.read(future) == (None, "the answer could not be read")
        gc.collect()
    assert [str(w.message) for w in seen if "never awaited" in str(w.message)] == []
    stopped.close()


def test_an_order_whose_loop_is_gone_ends_with_a_plain_reason_and_presses_nothing():
    from do_it.reflex import judged

    gone = asyncio.new_event_loop()
    gone.close()
    with Stage(BOX) as s:
        s.start(LINE, judge=judged.asker(Sleeper(), gone))
        assert s.running.wait(5) and keys(s) == []
        assert s.running.ended.endswith("questions in a row: the answer could not be read")


def cleared(s, keys, seconds=30.0):
    import permit

    return permit.allowed(s.lease, {"key_down", "key_up"}, frozenset(keys), seconds=seconds)


def test_the_review_of_a_judged_order_sees_the_condition_and_that_the_key_goes_out_once(reviewer):
    _, allowed = arm(reviewer, LINE, game_window())
    item = reviewer.briefs[0].items[0]
    assert allowed.tier == 2 and '"both people are smiling"' in item.line
    assert "once" in item.why and "vision model" in item.why and '"both people are smiling"' in item.why
    assert "repeats" not in item.why and allowed.envelope.keys == frozenset({"space"})


@pytest.mark.parametrize("verdict", ["unsafe", "consequential"])
def test_an_unsafe_review_refuses_a_judged_order_when_it_is_armed(reviewer, verdict):
    reviewer.answer = lambda item: (verdict, "space posts the message in this window")
    with pytest.raises(ValueError, match="posts the message"):
        arm(reviewer, LINE, game_window("Inbox (3) - Gmail - Mozilla Firefox"))


def test_the_key_and_the_window_check_of_a_judged_order_go_through_its_clearance():
    judge = Judge()
    with Stage(BOX) as s:
        allowed = cleared(s, {"x"})
        assert "key" in s.port.refusal(allowed, OSEvent("key_down", key="space"))
        s.start(LINE, judge=judge, allowed=allowed)
        assert s.running.wait(2) and judge.asked == [] and keys(s) == []
        assert s.running.ended.startswith("refused")


def test_a_clearance_that_runs_out_ends_a_judged_order_that_is_waiting_on_a_still_picture():
    judge = Judge()
    with Stage(BOX, frames=False) as s:
        s.start(LINE, judge=judge, allowed=cleared(s, {"space"}, seconds=0.5))
        assert s.running.wait(3) and keys(s) == [] and s.running.ended.startswith("refused")
