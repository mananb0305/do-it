"""What the panel shows for the runner's events, and its words for the state. No GTK: the model has none."""
import pytest

from do_it.linux.app.conversation import MAX_TURNS, Conversation, Said, Steps, You, spoken_error, status_of
from do_it.island import IslandModel, look, reduce
from do_it import news
from do_it.news import Asking, Card, Failed, Finished, Halted, Planned, Requested, Voice


def play(*events):
    conversation = Conversation()
    for event in events:
        conversation.record(*event)
    return conversation


def test_steps_land_under_the_request_they_followed_in_the_order_they_happened():
    c = play(("you", "Open downloads"), ("status", "Thinking"), ("say", "On it."), ("step", "Opened Files"),
             ("step", "Went to Downloads"), ("say", "Found it."), ("step", "Sorted by size"), ("done", "Opened."))
    assert len(c.turns) == 1
    assert c.turns[0].blocks == [You("Open downloads"), Said("On it."), Steps(["Opened Files", "Went to Downloads"]),
                                 Said("Found it."), Steps(["Sorted by size"])]
    assert (c.turns[0].outcome.kind, c.turns[0].outcome.text) == ("done", "Opened.")


def test_status_events_are_the_states_business_not_rows():
    c = play(("you", "Hi"), ("status", "Thinking"), ("status", "Acting"), ("status", "Settings saved"))
    assert c.turns[0].blocks == [You("Hi")]


def test_words_said_while_it_works_join_the_open_turn_and_the_next_request_starts_a_new_one():
    c = play(("you", "Open downloads"), ("step", "Opened Files"), ("you", "No, music"), ("done", "Opened Music."),
             ("you", "Thanks"))
    assert [len(t.blocks) for t in c.turns] == [3, 1]
    assert c.turns[0].ended and not c.turns[1].ended


def test_stopped_ends_the_open_turn_and_does_nothing_with_none_open():
    c = play(("you", "Open downloads"), ("step", "Opened Files"), ("status", "Stopped"))
    assert c.turns[0].outcome.kind == "stopped" and c.stopped and c.open is None
    c = play(("status", "Stopped"))
    assert c.turns == [] and not c.stopped, "changing a setting stops nothing and says nothing"


def test_a_late_idle_closes_a_turn_that_never_got_an_outcome():
    c = play(("say", "Hello."), ("step", "Opened Files"), ("status", "Idle"), ("say", "Hello again."))
    assert len(c.turns) == 2 and c.turns[0].outcome is None and c.turns[0].ended


def test_things_with_no_request_open_a_turn_of_their_own():
    c = play(("error", "could not start pw-record: boom"))
    assert c.turns[0].blocks == [] and c.turns[0].outcome.kind == "error"


def test_an_empty_reply_still_says_something_and_an_empty_say_says_nothing():
    c = play(("you", "x"), ("say", "  "), ("done", ""))
    assert c.turns[0].blocks == [You("x")] and c.turns[0].outcome.text == "Done"


def test_a_day_of_use_keeps_the_last_turns_and_drops_the_older_ones():
    c = Conversation()
    for i in range(MAX_TURNS * 10):
        c.record("you", f"request {i}")
        c.record("step", "Opened Files")
        c.record("done", "ok")
    assert len(c.turns) == MAX_TURNS
    assert c.turns[-1].blocks[0] == You(f"request {MAX_TURNS * 10 - 1}")
    assert c.turns[0].blocks[0] == You(f"request {MAX_TURNS * 9}")


@pytest.mark.parametrize("ending", [("status", "Stopped"), ("error", "Claude Code stopped unexpectedly (exit 1).")])
def test_steps_and_words_that_arrive_after_a_stop_or_an_error_are_dropped_not_given_a_turn_of_their_own(ending):
    c = play(("you", "Open downloads"), ending)
    assert c.record("step", "Clicked Search") is None
    assert c.record("say", "Found it.") is None
    assert len(c.turns) == 1
    c.record("you", "Try again")
    assert len(c.turns) == 2 and c.turns[1].blocks == [You("Try again")]


def test_a_live_session_that_speaks_after_its_turn_ended_without_a_stop_still_gets_a_turn():
    c = play(("you", "Hi"), ("say", "Hello."), ("turn_end", ""), ("say", "Also, the mail is in."))
    assert len(c.turns) == 2 and c.turns[1].blocks == [Said("Also, the mail is in.")]


def test_the_end_of_the_models_turn_closes_the_open_turn_with_no_outcome():
    c = play(("you", "Hi"), ("say", "Hello."), ("turn_end", ""), ("you", "And now"))
    assert len(c.turns) == 2 and c.turns[0].ended and c.turns[0].outcome is None
    assert play(("turn_end", "")).turns == [], "nothing open: nothing to end"


@pytest.mark.parametrize("error, fragment", [
    ("Live mode needs a Gemini API key. Set GEMINI_API_KEY in the environment, or add one in settings.", None),
    ("Deepgram rejected the API key: check DEEPGRAM_API_KEY", "Check that key"),
    ("could not load the speech model 'small' (the first use needs internet to download it): boom", "internet"),
    ("could not reach Sarvam: boom", "connection"),
    ("Claude Code stopped unexpectedly (exit 1).", "Try again"),
    ("Konsole is protected", "app.log"),
])
def test_an_error_says_what_to_do_next(error, fragment):
    outcome = play(("you", "x"), ("error", error)).turns[0].outcome
    assert outcome.text == error and outcome.kind == "error"
    if fragment:
        assert fragment in outcome.next_step


def test_errors_that_already_say_what_to_do_add_nothing_and_a_missing_key_offers_settings():
    key = play(("error", "Live mode needs a Gemini API key. Add one in settings, then start again.")).turns[0].outcome
    assert key.next_step == "" and key.opens_settings
    gone = play(("error", "Claude Code is not installed. Install it and log in, then try again.")).turns[0].outcome
    assert gone.next_step == "" and not gone.opens_settings
    assert not play(("error", "Konsole is protected")).turns[0].outcome.opens_settings


def shown(*items):
    """The island's look after these news items, as the panel is handed it."""
    m = IslandModel()
    for n in items:
        m = reduce(m, n, 0.0)
    return look(m, 0.0)


@pytest.mark.parametrize("items, word, stoppable", [
    ((), "Ready", False),
    ((Voice(True),), "Listening", False),
    ((Requested("", steering=True), Voice(True)), "Listening", True),
    ((Requested("x"),), "Thinking", True),
    ((Requested("x"), Planned(("Clicked Search",))), "Working", True),
    ((Requested("x"), Finished("Opened.")), "Done", False),
    ((Requested("x"), Failed("boom")), "Something went wrong", False),
    ((Requested("x"), Halted(True, "Esc")), "Stopped", False),
])
def test_stop_is_offered_exactly_while_there_is_something_to_stop(items, word, stoppable):
    status = status_of(shown(*items), Conversation())
    assert (status.word, status.stoppable) == (word, stoppable)


def test_the_state_names_the_step_while_working_and_a_stop_after_one():
    assert status_of(shown(Requested("x"), Planned(("Clicked Search",))), Conversation()).detail == "Clicking Search"
    assert status_of(shown(Requested("x"), news.Said("Clicked Search")), Conversation()).detail == ""
    stopped = play(("you", "x"), ("status", "Stopped"))
    assert status_of(shown(), stopped).word == "Stopped"
    assert status_of(shown(), play(("you", "x"), ("done", "ok"))).word == "Ready"
    assert status_of(shown(), Conversation(), always_listening=True).detail == "Mic muted"


def test_a_question_on_the_screen_is_the_state_and_can_be_stopped():
    card = Card("Send this?", 7, True, False, 0.0, 30.0)
    status = status_of(shown(Requested("x"), Planned(("Clicked Search",)), Asking(card)), Conversation())
    assert (status.word, status.detail, status.kind, status.stoppable) == ("Waiting for you", "Send this?", "asking", True)
    assert status_of(shown(Requested("x"), Planned(("Clicked Search",))), Conversation()).word == "Working"


def test_a_note_goes_under_the_answer_it_is_about_and_never_opens_a_turn_of_its_own():
    assert play(("note", "Could not read this answer aloud: x")).turns == []
    c = play(("you", "Hi"), ("step", "Composing"), ("note", "Could not read this question aloud"))
    assert c.turns[0].note == "Could not read this question aloud", "a question is asked in the middle of a turn"
    c = play(("you", "Hi"), ("done", "Hello."), ("note", "Could not read this answer aloud: x"))
    assert c.turns[0].note == "Could not read this answer aloud: x"
    assert c.record("note", "") is None and c.record("note", "again") is None, "one notice per answer"
    assert len(c.turns) == 1 and c.turns[0].outcome.text == "Hello."


@pytest.mark.parametrize("text, said", [
    ("Claude Code is not installed. Install it and log in, then try again.",
     "Claude Code is not installed. Install it and log in, then try again."),
    ("Claude Code stopped unexpectedly (exit 1).",
     "Claude Code stopped unexpectedly. Try again. If it keeps happening, check that `claude` runs in a terminal."),
    ("Sarvam rejected the API key: check SARVAM_API_KEY",
     "Sarvam rejected the API key: check SARVAM_API_KEY. Check that key where Do It starts from, then try again."),
    ("Traceback: pw-record: error: connection refused (os error 111)", "Something went wrong. Try again."),
    ("the microphone recorder exited with code 1", "Something went wrong. Try again.")])
def test_an_error_is_read_as_the_panel_says_it_or_as_something_went_wrong(text, said):
    assert spoken_error(text) == said


# ------------------------------------------------------------------ a correction forks the path
from do_it.linux.app.conversation import Redirect, cut_lines  # noqa: E402


def test_words_said_after_a_step_are_a_correction_and_the_first_request_is_not():
    c = play(("you", "open firefox then youtube"), ("step", "Opened Firefox"), ("you", "no, Chromium instead"))
    first, correction = c.turns[0].blocks[0], c.turns[0].blocks[2]
    assert first == You("open firefox then youtube") and not first.fix
    assert correction == You("no, Chromium instead", fix=True)


def test_a_second_request_in_a_turn_with_no_steps_yet_is_not_called_a_correction():
    assert not play(("you", "a"), ("you", "b")).turns[0].blocks[1].fix


@pytest.mark.parametrize("note,ran,cut", [
    ("Ran: Opened Firefox. Cut: Clicked; Typed youtube.com.", ["Opened Firefox"], ["Clicked", "Typed youtube.com"]),
    ("Ran: nothing. Cut: Clicked.", [], ["Clicked"]),
    ("Ran: Clicked; Typed hi. Cut: nothing.", ["Clicked", "Typed hi"], []),
    ("something else", [], []),
])
def test_the_note_about_a_cut_batch_is_two_lists(note, ran, cut):
    assert cut_lines(note) == (ran, cut)


def test_a_cut_batch_keeps_what_ran_as_steps_and_leaves_what_was_cut_struck_beside_them():
    c = play(("you", "open firefox then youtube"), ("step", "Opened Firefox, Clicked, Typed youtube.com"),
             ("you", "no, Chromium instead"), ("cut", "Ran: Opened Firefox. Cut: Clicked; Typed youtube.com."),
             ("step", "Focused Chromium"))
    blocks = c.turns[0].blocks
    assert [type(b).__name__ for b in blocks] == ["You", "Steps", "You", "Redirect", "Steps"]
    assert blocks[1].lines == ["Opened Firefox"] and blocks[1].cut == ["Clicked", "Typed youtube.com"]
    assert blocks[3] == Redirect(after=1, cut=2)
    assert blocks[4].lines == ["Focused Chromium"]


def test_a_cut_that_cut_nothing_still_says_where_the_words_came_in_and_a_stray_one_changes_nothing():
    c = play(("you", "a"), ("step", "Clicked"), ("you", "b"), ("cut", "Ran: Clicked. Cut: nothing."))
    assert c.turns[0].blocks[3] == Redirect(after=1, cut=0)
    assert play(("cut", "Ran: x. Cut: y.")).turns == []
    c = play(("you", "a"), ("cut", "Ran: nothing. Cut: Clicked."))
    assert [type(b).__name__ for b in c.turns[0].blocks] == ["You"], "no correction came in: nothing to fork"
