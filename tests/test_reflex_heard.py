import dataclasses
import threading
import time

import pytest
from stage import BLUE, Stage, wait_for

from do_it.control import Cause, Interrupt, Source
from do_it.reflex import TUNING

LINE = "reflex press up,down,left,right when heard in 0 0 640 400 for 30s"
ESC = Cause(Interrupt.STOP, Source.ESC_TWICE)


def keys(s):
    return [e.key for e, _ in s.hand.posted if e.kind == "key_down"]


def say(s, text, ago=0.0, language="en", tell=None):
    return s.running.hear(text, time.monotonic() - ago, language, tell)


def test_a_word_is_a_key_and_a_list_is_its_keys_in_order():
    with Stage() as s:
        s.start(LINE)
        assert say(s, "Up.")
        wait_for(lambda: keys(s) == ["up"], "no key for the word")
        assert say(s, "Left, left, down.")
        assert say(s, "right")
        wait_for(lambda: keys(s) == ["up", "left", "left", "down", "right"], "keys out of order or missing")
        assert s.hand.count("key_up") == 5 and s.running.report()["last_pressed"] == keys(s)
        assert s.running.last_action_mono == s.port.last_post_mono


def test_the_word_wakes_the_order_and_waits_for_neither_a_poll_nor_a_screen(monkeypatch):
    monkeypatch.setattr("do_it.reflex.run.TUNING", dataclasses.replace(TUNING, heard_poll_s=30.0))
    with Stage(frames=False) as s:
        s.start(LINE)
        say(s, "up")
        wait_for(lambda: keys(s) == ["up"], "the word waited for the next poll", timeout=2)


@pytest.mark.parametrize("word, key", [("write", "right"), ("Rite.", "right"), ("dawn", "down"), ("lift", "left"),
                                        ("app", "up"), ("op", "up")])
def test_a_close_sounding_word_is_the_key_it_sounds_like(word, key):
    with Stage() as s:
        s.start(LINE)
        assert say(s, word)
        wait_for(lambda: keys(s) == [key], f"{word!r} was not taken for {key}")


def test_a_sound_alike_only_counts_for_a_key_the_order_has():
    with Stage() as s:
        s.start("reflex press up,left when heard in 0 0 640 400 for 30s")
        told = []
        for word in ("write", "dawn"):
            assert say(s, word, tell=told.append)
        say(s, "lift")
        wait_for(lambda: keys(s) == ["left"], "a word for a key it does not press was pressed")
        assert told[:2] == ["Didn't catch 'write'", "Didn't catch 'dawn'"]


@pytest.mark.parametrize("text, pressed", [("up, uh", ["up"]), ("Okay, left, then down.", ["left", "down"]),
                                            ("go up", ["up"]), ("um, yeah, right, please", ["right"]),
                                            ("now left and down", ["left", "down"])])
def test_filler_words_are_dropped_and_the_keys_that_are_left_are_pressed(text, pressed):
    with Stage() as s:
        s.start(LINE)
        assert say(s, text)
        wait_for(lambda: keys(s) == pressed, f"{text!r} did not press {pressed}")


@pytest.mark.parametrize("text", ["uh", "Um, okay.", "hmm", "yeah, ok", "and then now please"])
def test_only_fillers_are_ignored_and_nothing_is_said_about_it(text):
    with Stage() as s:
        s.start(LINE)
        told = []
        assert say(s, text, tell=told.append)
        time.sleep(0.05)
        assert keys(s) == [] and told == [] and s.running.ended is None


@pytest.mark.parametrize("word", ["lep", "done", "let", "town", "on"])
def test_exactly_one_unknown_word_is_ignored_and_shown_and_the_order_goes_on(word):
    with Stage() as s:
        s.start(LINE)
        told = []
        assert say(s, word + ".", tell=told.append) is True
        assert told == [f"Didn't catch '{word}'"]
        time.sleep(0.05)
        assert keys(s) == [] and s.running.ended is None
        say(s, "down")
        wait_for(lambda: keys(s) == ["down"], "the order stopped listening")


@pytest.mark.parametrize("text", ["go back", "close it", "start over", "up lep", "right click", "scroll down",
                                   "left, lep, lep", "no go back to the left",
                                   "what is the weather today"])
def test_anything_else_ends_the_order_and_is_left_for_the_model(text):
    with Stage() as s:
        s.start(LINE)
        assert say(s, text) is False
        assert s.running.wait(1) and "read it" in s.running.ended
        assert keys(s) == []


@pytest.mark.parametrize("text", ["stop", "Wait.", "enough", "pause", "Stop it", "up, up, stop", "hold on", "no wait",
                                   "no", "No.", "don't", "Don’t do that", "undo", "up, no"])
def test_a_stop_word_ends_the_order_at_once_with_nothing_pressed_and_is_left_for_the_model(text):
    with Stage() as s:
        s.start(LINE)
        assert say(s, text) is False
        assert s.running.wait(1) and "read it" in s.running.ended
        assert keys(s) == []


@pytest.mark.parametrize("text, pressed, missed", [("up left lep", ["up", "left"], ["lep"]),
                                                    ("Up, uh, left, lep, down.", ["up", "left", "down"], ["lep"]),
                                                    ("left lef left lep right", ["left", "left", "right"], ["lef", "lep"])])
def test_key_words_that_outnumber_the_unknown_ones_are_pressed_and_the_misses_shown(text, pressed, missed):
    with Stage() as s:
        s.start(LINE)
        told = []
        assert say(s, text, tell=told.append) is True
        wait_for(lambda: keys(s) == pressed, f"{text!r} did not press {pressed}")
        assert [t for t in told if t.startswith("Didn't")] == [f"Didn't catch '{w}'" for w in missed]
        assert s.running.ended is None


@pytest.mark.parametrize("language, text", [("hi-IN", "रुको"), ("auto", "arrête"), ("auto", "para ya"), ("hi-IN", "lep"),
                                             ("fr", "uh"), ("auto", "up, uh"), ("hi-IN", "up left lep")])
def test_outside_english_any_unknown_word_ends_the_order_and_goes_to_the_model(language, text):
    with Stage() as s:
        s.start(LINE)
        told = []
        assert say(s, text, language=language, tell=told.append) is False
        assert s.running.wait(1) and keys(s) == [] and told == []


@pytest.mark.parametrize("language", ["hi-IN", "auto", "en-IN"])
def test_the_key_words_are_still_keys_in_any_language(language):
    with Stage() as s:
        s.start(LINE)
        assert say(s, "Left, left.", language=language)
        wait_for(lambda: keys(s) == ["left", "left"], "the key words were not pressed")


def test_words_in_another_script_are_words_and_do_not_break_the_reading_in_english():
    with Stage() as s:
        s.start(LINE)
        told = []
        assert say(s, "रुको", tell=told.append) is True and told == ["Didn't catch 'रुको'"]


def test_words_begun_before_the_order_was_armed_do_nothing():
    with Stage() as s:
        s.start(LINE)
        assert say(s, "up", ago=time.monotonic() - s.running.armed_mono + 0.01) is False
        time.sleep(0.05)
        assert keys(s) == [] and s.running.ended is None


def test_an_order_for_the_screen_takes_no_words():
    with Stage([(40, 40, 60, 60, BLUE)]) as s:
        s.start("reflex press up when settles in 0 0 640 400 for 30s")
        assert say(s, "up") is False


INTERRUPTS = [Cause(Interrupt.STOP, Source.ESC_TWICE), Cause(Interrupt.STOP, Source.STOP_BUTTON),
              Cause(Interrupt.TAKEOVER, Source.MOUSE), Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD)]


@pytest.mark.parametrize("cause", INTERRUPTS)
def test_every_interrupt_ends_it_and_no_key_follows(cause):
    for i in range(20):
        with Stage() as s:
            s.start(LINE)
            for _ in range(3 + i % 4):
                say(s, "up, down")
            time.sleep((i % 7) * 0.001)
            s.authority.interrupt(cause)
            seen = len(s.hand.posted)
            assert s.running.wait(0.5), "it did not notice the interrupt"
            assert say(s, "up") is False
            time.sleep(0.05)
            assert len(s.hand.posted) == seen, f"iteration {i}: events after the interrupt"
            assert not s.port.held.keys


def began_before(s, cause):
    """The time words began that are older than the stop and newer than the order."""
    time.sleep(0.05)
    began = time.monotonic()
    time.sleep(0.02)
    s.authority.interrupt(cause)
    return began


@pytest.mark.parametrize("cause", INTERRUPTS)
def test_words_begun_before_a_hard_stop_are_dropped_and_words_begun_after_it_are_the_models(cause):
    with Stage() as s:
        s.start(LINE)
        began = began_before(s, cause)
        assert s.running.wait(1)
        assert s.running.hear("up", began) is True, "words from before the stop were handed on"
        assert say(s, "up") is False
        assert keys(s) == []


def test_the_same_goes_in_the_instant_before_the_order_has_noticed_the_stop():
    with Stage(frames=False) as s:
        s.start(LINE)
        began = began_before(s, ESC)
        assert s.running.hear("up", began) is True and say(s, "up") is False


def test_words_after_the_order_ended_for_any_other_reason_are_the_models():
    with Stage() as s:
        s.start(LINE)
        assert say(s, "stop") is False and s.running.wait(1)
        assert say(s, "up", ago=0.5) is False
    with Stage() as s:
        s.start("reflex press up when heard in 0 0 640 400 for 0.2s")
        assert s.running.wait(2) and s.running.ended == "the time is up"
        assert say(s, "up") is False and say(s, "up", ago=5.0) is False and keys(s) == []


def test_it_stops_at_its_count_and_takes_no_piece_it_cannot_press_whole():
    with Stage() as s:
        s.start("reflex press up when heard in 0 0 640 400 3 times for 30s")
        assert say(s, "up up") is True
        assert say(s, "up up") is False, "a piece with more keys than the order has left was taken"
        assert say(s, "up") is True
        assert s.running.wait(2) and s.running.ended == "it acted 3 times"
        assert keys(s) == ["up"] * 3
        assert say(s, "up") is False


def test_every_word_it_took_is_pressed_however_many_threads_speak_as_it_ends():
    for _ in range(10):
        with Stage(frames=False) as s:
            s.start("reflex press up when heard in 0 0 640 400 25 times for 30s")
            taken, go = [], threading.Event()

            def talk():
                go.wait()
                for _ in range(20):
                    if say(s, "up"):
                        taken.append(1)

            threads = [threading.Thread(target=talk) for _ in range(4)]
            for t in threads:
                t.start()
            go.set()
            for t in threads:
                t.join()
            assert s.running.wait(3)
            assert len(taken) == s.hand.count("key_down") == 25


def test_keys_still_queued_when_the_time_runs_out_are_not_pressed():
    with Stage(frames=False) as s:
        s.hand.on_key = lambda key: time.sleep(0.1)
        s.start("reflex press up when heard in 0 0 640 400 for 0.25s")
        assert say(s, "up up up up up up up up up up")
        assert s.running.wait(2) and s.running.ended == "the time is up"
        assert all(t <= s.running.armed_mono + 0.25 + 0.01 for e, t in s.hand.posted if e.kind == "key_down")
        assert 1 <= len(keys(s)) < 10


def test_it_stops_at_its_time():
    with Stage() as s:
        s.start("reflex press up when heard in 0 0 640 400 for 0.2s")
        assert s.running.wait(2) and s.running.ended == "the time is up"


def test_the_pill_is_told_each_word_after_its_key_went_out():
    with Stage() as s:
        told = []
        s.start(LINE)
        say(s, "left, up", tell=lambda text: told.append((text, len(keys(s)))))
        wait_for(lambda: len(told) == 2, "not told")
        assert told == [("Heard left", 1), ("Heard up", 2)]


def test_it_waits_for_words_without_looking_at_the_clock_all_the_time(monkeypatch):
    from do_it.reflex.run import Running

    looks, check = [], Running._check
    monkeypatch.setattr(Running, "_check", lambda self: (looks.append(1), check(self))[1])
    with Stage(frames=False) as s:
        s.start(LINE)
        time.sleep(0.5)
        assert len(looks) <= 0.5 / TUNING.heard_poll_s * 3, f"{len(looks)} looks in half a second"
