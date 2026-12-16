"""What the island means and shows, folded from news. No GTK, no clock: time is an argument."""
import math
import typing

import pytest

from do_it.control import Cause, Interrupt, Phase, Snapshot, Source, Transition, Fx, Expire
from do_it.island import Button, Dismiss, Face, Hover, IslandModel, Shape, Tick, look, next_wake, reduce
from do_it.island import model as island_model
from do_it.island.model import (LINGER_MAX_S, LINGER_S, MAX_LINES, PAUSE_HOLD_S, QUIET_HINT, READ_FREE_WORDS,
                                   READ_WORD_S, STOP_HOLD_S, WAKE_S, lines)
from do_it.news import (Asking, Card, ChecksOff, Cut, Failed, Finished, Halted, Idle, IslandFacts, News, Note,
                           Planned, Requested, Said, Speaking, Thinking, Voice, You, from_runner, halted, plain)


def play(*items, start=0.0, step=0.1, m=None):
    m = m or IslandModel()
    for i, n in enumerate(items):
        m = reduce(m, n, start + i * step)
    return m


def card(**kw):
    return Card(**{"text": "Send this?", "ticket": 7, "answerable": True, "checking": False, "shown": 0.0,
                   "deadline": 30.0} | kw)


# ------------------------------------------------------------- one look per state
@pytest.mark.parametrize("items,face,title,detail,buttons", [
    ((), Face.HIDDEN, "Idle", "", Button.NONE),
    ((Voice(True, hands_free=True),), Face.DOT, "Listening", "", Button.NONE),
    ((Voice(True),), Face.LISTENING, "Listening", "", Button.NONE),  # push-to-talk: a mic merely open has no Stop
    ((Voice(True, partial="open my   mail"),), Face.LISTENING, "Listening", "open my mail", Button.NONE),
    ((Requested("x"),), Face.THINKING, "Thinking", "x", Button.STOP),  # what the user asked, until the model speaks
    ((Requested("", steering=True),), Face.LISTENING, "Listening", "", Button.STOP),  # Live: the user has the floor
    ((Requested("", steering=True), Thinking()), Face.THINKING, "Thinking", "", Button.STOP),
    ((Requested("x"), Said("Looking for the\nSearch box")), Face.THINKING, "Thinking", "Looking for the Search box",
     Button.STOP),
    ((Requested("x"), Planned(("Clicked Search",))), Face.ACTING, "Clicking Search", "", Button.STOP),
    ((Requested("x"), Planned(("Clicked",)), IslandFacts(("Clicked",), 0, reviewing=True)), Face.REVIEWING, "Clicking",
     "", Button.STOP),
    ((Requested("x"), Planned(("Repeating by itself: click like 4 5",)), IslandFacts(("Repeating by itself: click like 4 5",), 0, order=3)),
     Face.ORDER, "Clicking by itself", "", Button.STOP),
    ((Asking(card()),), Face.ASKING, "Waiting for you", "Send this?", Button.YES | Button.NO | Button.STOP),
    ((Requested("x"), Speaking(True), Asking(card())), Face.ASKING, "Waiting for you", "Send this?",
     Button.YES | Button.NO | Button.STOP),
    ((Voice(True, hands_free=True), Speaking(True)), Face.SPEAKING, "Speaking", QUIET_HINT, Button.STOP),
    ((Requested("x"), Finished("Opened Downloads.\nsecond   line")), Face.DONE, "Done", "Opened Downloads. second line",
     Button.NONE),
    ((Requested("x"), Failed("boom")), Face.ERROR, "Something went wrong", "boom", Button.DETAILS),
    ((Requested("x"), Halted(True, "Esc twice")), Face.STOPPED, "Stopped", "Nothing is held down", Button.NONE),
    ((Requested("x"), Halted(False, "the mouse")), Face.PAUSED, "Paused", island_model.PAUSED_LINE, Button.NONE),
])
def test_each_state_has_one_look(items, face, title, detail, buttons):
    shown = look(play(*items), 1.0)
    assert (shown.face, shown.title, shown.detail, shown.buttons) == (face, title, detail, buttons)


def test_every_face_during_a_task_is_the_same_pill_so_a_task_morphs_only_at_its_start_a_question_and_its_end():
    task = [Requested("x"), Thinking(), Planned(("Clicked Compose", "Typed hello")), Said("hm"), Thinking()]
    m, shapes = IslandModel(), []
    for i, n in enumerate(task):
        m = reduce(m, n, i * 0.1)
        shapes.append(look(m, i * 0.1).shape)
    assert set(shapes) == {Shape.PILL}
    assert look(reduce(m, Asking(card()), 1), 1).shape is Shape.CARD
    assert look(play(Voice(True, hands_free=True)), 0).shape is Shape.DOT
    assert look(IslandModel(), 0).shape is Shape.NONE
    assert {f for f in Face} == set(island_model.SHAPE_OF)


# ------------------------------------------------------------- a task, step by step
def test_a_task_reads_step_by_step_counting_only_the_lines_worth_showing():
    m = play(Requested("send hello to Asha"), Thinking(), Planned(("Clicked Compose", "Typed hello", "", "Clicked Send")))
    assert (look(m, 1).face, look(m, 1).title, look(m, 1).progress) == (Face.ACTING, "Clicking Compose", (1, 3))
    m = reduce(m, IslandFacts(("Clicked Compose", "Typed hello", "", "Clicked Send"), 1, reviewing=True), 1.1)
    assert (look(m, 1.2).face, look(m, 1.2).title, look(m, 1.2).progress) == (Face.REVIEWING, "Typing hello", (2, 3))
    m = reduce(m, IslandFacts(("Clicked Compose", "Typed hello", "", "Clicked Send"), 2), 1.3)
    assert (look(m, 1.4).title, look(m, 1.4).progress) == ("Clicking Send", (3, 3))  # the hidden line is skipped
    m = reduce(m, IslandFacts(("Clicked Compose", "Typed hello", "", "Clicked Send"), 1), 1.5)
    assert look(m, 1.6).progress == (3, 3), "the same batch never goes back"
    m = reduce(m, IslandFacts(("Clicked Compose", "Typed hello", "", "Clicked Send"), 4), 1.7)
    assert look(m, 1.8).progress == (3, 3) and look(m, 1.8).title == "Clicking Send", "all ran: the last line stays"


def test_facts_with_no_batch_leave_the_plan_and_a_tool_result_coming_back_is_thinking():
    m = play(Requested("x"), Planned(("Clicked A",)), IslandFacts((), 0))
    assert look(m, 1).face is Face.ACTING
    m = reduce(m, Thinking(), 1)
    assert look(m, 1).face is Face.THINKING
    assert look(reduce(m, IslandFacts((), 0), 1.1), 1.1).face is Face.THINKING
    assert look(reduce(m, IslandFacts(("Clicked B",), 0), 1.1), 1.1).title == "Clicking B"


def test_a_standing_order_counts_its_actions_and_what_a_heard_order_did_is_its_line():
    steps = ('Repeating by itself: press when heard',)
    m = play(Requested("x"), Planned(steps), IslandFacts(steps, 0, order=0), IslandFacts(steps, 0, order=371))
    shown = look(m, 1)
    assert (shown.face, shown.count, shown.buttons) == (Face.ORDER, 371, Button.STOP)
    assert look(reduce(m, Said("Heard left"), 1), 1).detail == "Heard left"
    assert look(play(Requested("x"), IslandFacts((), 0, order=2)), 1).title == "Working by itself"
    click = "Repeating by itself: click like 4 5"
    after_the_batch = play(Requested("x"), Planned((click,)), Thinking(), IslandFacts((), 0, order=5, ordered=click))
    assert look(after_the_batch, 1).title == "Clicking by itself", "the tool result came back: the order still runs"


def test_a_steer_keeps_the_plan_the_words_cut_and_a_new_request_starts_clean():
    m = play(Requested("x"), Planned(("Clicked A", "Clicked B")), Said("wait"))
    steered = reduce(m, Requested("no, B", steering=True), 1)
    assert steered.work.plan == m.work.plan and steered.work.said == "" and steered.work.asked == "no, B"
    fresh = reduce(play(Requested("x"), Finished("ok")), Requested("again"), 1)
    assert look(fresh, 1).face is Face.THINKING and fresh.ending is None


# ------------------------------------------------------------- stops
def test_a_stop_is_seen_and_not_overwritten_by_the_runner_going_idle():
    m = play(Requested("x"), Planned(("Clicked",)), Halted(True, "Esc twice"), Thinking(), Idle(), start=10)
    assert look(m, 10.5).face is Face.STOPPED and Button.STOP not in look(m, 10.5).buttons
    assert look(m, 10.2 + STOP_HOLD_S - 0.01).face is Face.STOPPED
    assert look(reduce(m, Tick(), 12.5), 12.5).face is Face.HIDDEN  # then nothing: not the old words


def test_request_news_after_a_stop_is_stale_and_changes_nothing():
    m = play(Requested("x"), Halted(True, "the Stop button"))
    for n in (Thinking(), Planned(("Clicked",)), Said("still here"), IslandFacts(("Clicked",), 0, order=3), Idle()):
        assert reduce(m, n, 1).work is None and look(reduce(m, n, 1), 1).face is Face.STOPPED


def test_the_last_word_after_a_stop_waits_behind_it_and_then_shows():
    m = play(Requested("x"), Halted(True, "do_it_stop"), Finished("A password was asked for, so I stopped."))
    assert look(m, 1.0).face is Face.STOPPED
    assert look(m, 0.1 + STOP_HOLD_S + 0.1).face is Face.DONE


def test_a_pause_lasts_until_the_models_last_word_or_its_hold():
    m = play(Requested("x"), Halted(False, "the mouse"))
    assert look(m, 5).face is Face.PAUSED and look(m, 0.1 + PAUSE_HOLD_S + 0.01).face is Face.HIDDEN
    assert look(reduce(m, Finished("You took over."), 1), 1).face is Face.DONE


def test_a_card_and_a_new_request_outrank_a_stop():
    m = play(Requested("x"), Halted(True, "Esc twice"))
    assert look(reduce(m, Asking(card(shown=0.2)), 0.3), 0.3).face is Face.ASKING
    assert look(reduce(m, Requested("next"), 0.3), 0.3).face is Face.THINKING


def test_halted_comes_from_authority_once_per_stop_and_only_when_something_was_going_on():
    def t(before, after, why):
        return Transition(Snapshot(phase=before), Snapshot(phase=after), why, Fx.NONE)

    stop = lambda s: Cause(Interrupt.STOP, s)  # noqa: E731
    assert halted(t(Phase.ACTING, Phase.STOPPED, stop(Source.ESC_TWICE))) == Halted(True, "Esc twice")
    assert halted(t(Phase.CONFIRMING, Phase.STOPPED, stop(Source.STOP_BUTTON))) == Halted(True, "the Stop button")
    assert halted(t(Phase.LISTENING, Phase.STOPPED, stop(Source.STOP_CALL))) == Halted(True, "do_it_stop")
    assert halted(t(Phase.ACTING, Phase.PAUSED, Cause(Interrupt.TAKEOVER, Source.MOUSE))) == Halted(False, "the mouse")
    assert halted(t(Phase.ACTING, Phase.PAUSED, Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD))) == \
        Halted(True, "the talk key")
    assert halted(t(Phase.STOPPED, Phase.STOPPED, stop(Source.ESC_TWICE))) is None, "a repeat says nothing new"
    assert halted(t(Phase.IDLE, Phase.STOPPED, stop(Source.ESC_TWICE))) is None, "nothing was going on"
    assert halted(t(Phase.LISTENING, Phase.IDLE, Expire())) is None


# ------------------------------------------------------------- the question
def test_a_question_outranks_everything_and_its_buttons_wake_late():
    m = play(Requested("x"), IslandFacts(("Clicked",), 0, order=42), Asking(card(shown=5.0, deadline=35.0)), start=5.0)
    shown = look(m, 5.3)
    assert shown.face is Face.ASKING and shown.buttons == Button.YES | Button.NO | Button.STOP
    assert shown.live_from == 5.0 + WAKE_S and shown.countdown == (5.0, 35.0)
    assert next_wake(m, 5.3) == pytest.approx(5.4)
    gone = reduce(m, Asking(None), 6)
    assert look(gone, 6).face is Face.ORDER


def test_a_question_the_second_model_still_checks_has_no_yes_and_a_test_mode_card_has_no_answers():
    assert look(play(Asking(card(checking=True))), 1).buttons == Button.NO | Button.STOP
    assert look(play(Asking(card(checking=True))), 1).reviewing
    assert look(play(Asking(card(answerable=False))), 1).buttons == Button.STOP


def test_words_are_never_a_yes():
    """What the user says only ever reaches the island as display (Voice.partial, Said): the card stays up, and
    nothing in the island can answer it: answers go to Authority from the buttons' Intents alone."""
    m = play(Requested("send it"), Asking(card()), Voice(True, partial="yes"), Said("yes"), You("yes"))
    assert m.card == card() and look(m, 1).face is Face.ASKING
    source = open(island_model.__file__).read()
    assert "Yes(" not in source and "authority" not in source.lower()


# ------------------------------------------------------------- the words the user is saying
def test_the_listening_line_keeps_the_latest_words_and_cuts_the_oldest_at_a_word():
    long = "open firefox and then search for the weather in Ahmedabad tomorrow   morning please"
    detail = look(play(Voice(True, hands_free=True, partial=long)), 1).detail
    assert detail.startswith("…") and len(detail) <= island_model.HEARD_CHARS
    assert island_model.one_line(long).endswith(" " + detail[1:])  # the latest words, from the start of a word
    assert island_model.tail("short words") == "short words"
    assert island_model.tail("x" * 80) == "…" + "x" * (island_model.HEARD_CHARS - 1)  # one long word: cut inside it


def test_the_final_words_replace_the_partial_ones_and_stay_while_it_thinks():
    m = play(Voice(True, hands_free=True), Voice(True, hands_free=True, partial="open fire"),
             Voice(True, hands_free=True, partial="Open Firefox."))
    assert (look(m, 1).face, look(m, 1).detail) == (Face.LISTENING, "Open Firefox.")
    m = play(Requested("Open Firefox."), Voice(True, hands_free=True), m=m)  # the app's next snapshot has no partial
    assert (look(m, 2).face, look(m, 2).detail) == (Face.THINKING, "Open Firefox.")
    assert look(reduce(m, Said("Opening it"), 3), 3).detail == "Opening it"  # the model's words, once it has any


def test_words_said_while_it_works_show_over_the_work_and_a_stop_leaves_no_words():
    m = play(Voice(True, hands_free=True), Requested("open it"), Planned(("Clicked Open",)))
    talking = reduce(m, Voice(True, hands_free=True, partial="no wait"), 1)
    assert (look(talking, 1).face, look(talking, 1).detail) == (Face.LISTENING, "no wait")
    assert Button.STOP in look(talking, 1).buttons
    stopped = play(Halted(True, "the Stop button"), Voice(True, hands_free=True), m=talking, start=2)
    assert look(stopped, 2.5).face is Face.STOPPED
    assert look(stopped, 2 + STOP_HOLD_S + 1).face is Face.DOT


# ------------------------------------------------------------- linger, wake
def test_done_lingers_then_the_hands_free_dot_remains():
    m = play(Voice(True, hands_free=True), Requested("what time is it"), Finished("It is 4 pm."))
    assert look(m, 1.0).face is Face.DONE and look(m, 1.0).detail == "It is 4 pm."
    assert next_wake(m, 1.0) == pytest.approx(0.2 + LINGER_S)
    assert look(m, 0.2 + LINGER_S).face is Face.DOT
    assert reduce(m, Tick(), 0.2 + LINGER_S).ending is None
    assert next_wake(reduce(m, Tick(), 5), 5) is None


def words(n: int) -> str:
    return " ".join(f"word{i}" for i in range(n))


def test_a_longer_done_or_error_stays_longer_up_to_a_cap_and_a_stop_does_not():
    assert play(Requested("x"), Finished(words(READ_FREE_WORDS))).ending.until == pytest.approx(0.1 + LINGER_S)
    m = play(Requested("x"), Finished(words(40)))
    assert m.ending.until == pytest.approx(0.1 + LINGER_S + 32 * READ_WORD_S)
    assert look(m, 0.1 + LINGER_S + 1).face is Face.DONE and next_wake(m, 1) == m.ending.until
    assert play(Requested("x"), Failed(words(40))).ending.until == m.ending.until
    assert play(Requested("x"), Finished(words(2000))).ending.until == pytest.approx(0.1 + LINGER_MAX_S)
    assert play(Requested("x"), Halted(True, words(40))).halt.until == pytest.approx(0.1 + STOP_HOLD_S)


def test_the_pointer_on_the_island_holds_an_ending_and_its_countdown_resumes_on_leave():
    m = play(Requested("x"), Finished("It is 4 pm."))  # until 0.1 + LINGER_S
    held = reduce(m, Hover(True), 1.1)
    assert held.ending.held == pytest.approx(LINGER_S - 1.0)
    assert look(held, 100).face is Face.DONE and next_wake(held, 2) is None
    assert reduce(held, Tick(), 100).ending == held.ending, "a stray tick does not drop a held ending"
    left = reduce(held, Hover(False), 100)
    assert left.ending.until == pytest.approx(100 + LINGER_S - 1.0) and next_wake(left, 100) == left.ending.until
    assert look(left, 100 + LINGER_S - 1.1).face is Face.DONE and look(left, 100 + LINGER_S - 1.0).face is Face.HIDDEN


def test_an_ending_that_arrives_under_the_pointer_waits_and_one_already_over_is_not_brought_back():
    m = play(Hover(True), Requested("x"), Finished("ok"))
    assert m.ending.held == pytest.approx(LINGER_S) and look(m, 50).face is Face.DONE
    over = play(Requested("x"), Finished("ok"))
    assert look(reduce(over, Hover(True), 0.1 + LINGER_S + 1), 0.1 + LINGER_S + 1).face is Face.HIDDEN
    paused = play(Requested("x"), Halted(False, "the mouse"), Hover(True))
    assert paused.halt.until == pytest.approx(0.1 + PAUSE_HOLD_S), "only a Done or an error waits for the pointer"


def test_a_held_ending_is_still_cut_short_by_a_new_request_a_stop_or_a_click():
    held = play(Hover(True), Requested("x"), Finished("ok"))
    assert look(reduce(held, Requested("again"), 1), 1).face is Face.THINKING
    assert look(reduce(held, Halted(True, "Esc twice"), 1), 1).face is Face.STOPPED
    assert look(reduce(held, Dismiss(), 1), 1).face is Face.HIDDEN
    assert look(play(Voice(True, hands_free=True), Requested("x"), Failed("boom"), Dismiss()), 1).face is Face.DOT


def chars(text: str, width: float) -> int:
    """A stand-in for Pango: 10 px a character, wrapped anywhere."""
    return max(1, math.ceil(len(text) * 10 / width))


@pytest.mark.parametrize("items,expected", [
    ((Requested("x"), Finished("Opened.")), 0),  # fits the pill's line: the compact capsule
    ((Requested("x"), Finished("x" * 45)), 1),  # not the pill's 300 px, but one line of the expanded 520 px
    ((Requested("x"), Finished("x" * 130)), 3),
    ((Requested("x"), Finished("x" * 5000)), MAX_LINES),  # the rest is cut with an ellipsis; the panel has it all
    ((Requested("x"), Failed("x" * 130)), 3),
    ((Asking(card(text="x" * 130)),), 3),
    ((Asking(card(text="Send this?")),), 0),
    ((Requested("x"), Planned(("Typed " + "x" * 400,))), 0),  # a running step stays one line: it changes too fast
    ((Requested("x"), Said("x" * 400)), 0),
    ((Speaking(True),), 0),
])
def test_only_an_ending_or_a_question_too_long_for_its_line_expands_and_never_past_max_lines(items, expected):
    assert lines(look(play(*items), 1), 300, 520, chars) == expected


def test_the_fit_is_the_measurers_word_not_a_character_count():
    long_in_pixels = lambda text, width: 1 if width >= 600 else 2  # noqa: E731  # e.g. wide glyphs, few characters
    shown = look(play(Requested("x"), Finished("ok")), 1)
    assert lines(shown, 300, 520, long_in_pixels) == 2 and lines(shown, 600, 600, long_in_pixels) == 0


def test_idle_after_an_ending_keeps_it_and_an_empty_clip_goes_back_to_nothing():
    m = play(Requested("x"), Failed("boom"), Idle())
    assert look(m, 1).face is Face.ERROR
    assert look(play(Voice(True), Voice(False)), 1).face is Face.HIDDEN


def test_reading_an_answer_aloud_keeps_it_readable_with_a_stop():
    m = play(Requested("x"), Finished("Opened."), Speaking(True))
    shown = look(m, 1)
    assert (shown.face, shown.detail, shown.speaking, shown.buttons) == (Face.DONE, "Opened.", True, Button.STOP)
    assert look(reduce(m, Speaking(False), 1), 1).buttons == Button.NONE
    assert look(play(Speaking(True), Speaking(False)), 1).face is Face.HIDDEN


def test_stop_shows_exactly_when_something_is_stoppable():
    stoppable = [play(Requested("x")), play(Asking(card())), play(Speaking(True)),
                 play(Voice(True, hands_free=True), Requested("x"))]
    not_stoppable = [play(Voice(True)), play(Voice(True, hands_free=True)), play(Requested("x"), Finished("ok")),
                     play(Requested("x"), Halted(True, "Esc twice")), IslandModel()]
    assert all(Button.STOP in look(m, 1).buttons for m in stoppable)
    assert not any(Button.STOP in look(m, 1).buttons for m in not_stoppable)


def test_checks_off_is_on_every_face_while_on_and_the_mic_level_on_every_face_while_open():
    m = play(ChecksOff(True), Voice(True, hands_free=True, level=0.6))
    for extra in ((), (Requested("x"),), (Requested("x"), Finished("ok")), (Asking(card()),),
                  (Requested("x"), Halted(True, "Esc twice"))):
        shown = look(play(*extra, m=m, start=1), 1.5)
        assert shown.checks_off and shown.level == 0.6, shown.face
    assert not look(reduce(m, ChecksOff(False), 2), 2).checks_off
    assert look(play(Voice(False, level=0.6)), 1).level is None


def test_snapshots_are_latest_wins_and_panel_news_changes_nothing():
    m = play(Requested("x"), Planned(("Clicked",)))
    for n in (Cut("Ran: a. Cut: b."), Note("could not read it aloud"), You("hello")):
        assert reduce(m, n, 1) is m
    assert play(Voice(True, level=0.2), Voice(True, level=0.7)).voice == Voice(True, level=0.7)


def test_every_news_type_is_handled():
    for t in typing.get_args(News):
        args = {f: (() if f == "steps" else None if f == "card" else "" if f in ("text", "reply", "reason", "note", "by")
                    else False) for f in t.__dataclass_fields__}
        reduce(IslandModel(), t(**args), 0.0)  # assert_never would raise for a type reduce does not match


# ------------------------------------------------------------- adapters
def test_act_lines_are_said_in_plain_words_with_what_is_clicked():
    assert plain('click 4 5 "Compose"') == "Clicked Compose"
    assert plain('click 4 5 right "File"') == "Right-clicked File"
    assert plain("click 4 5 right") == "Right-clicked"
    assert plain('type "hello"') == 'Typed "hello"'
    assert plain("wait 1500") == "" and plain('circle 4 5 6') == ""
    assert plain("reflex click like 4 5 for 60s") == "Repeating by itself: click like 4 5 for 60s"


@pytest.mark.parametrize("kind,text,news", [
    ("status", "Thinking", Thinking()), ("status", "Idle", Idle()), ("status", "Acting", None),
    ("status", "Listening", Requested("", steering=True)), ("say", "hm", Said("hm")), ("heard", "Heard up", Said("Heard up")),
    ("done", "ok", Finished("ok")), ("error", "boom", Failed("boom")), ("speaking", "", Speaking(True)),
    ("note", "n", Note("n")), ("cut", "c", Cut("c")), ("you", "y", You("y")), ("turn_end", "", Idle()),
    ("step", "Clicked", None), ("stopped", "", None), ("ended", "", None),
])
def test_a_runners_event_line_is_parsed_once_into_news(kind, text, news):
    assert from_runner(kind, text) == news
