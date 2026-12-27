"""What hands-free listening keeps of what it hears: tables over the pure rules in linux/app/listening.py."""
from __future__ import annotations

import pytest

from do_it.linux.app.listening import addressed, called, ending, heed, junk, stopping

# ---------------------------------------------------------------------------------------------------------- junk

WHISPER_HALLUCINATIONS = ["Thank you.", "Thank you", "thank you!", "Thanks for watching!", "Thank you for watching.",
                          "you", "You.", " you ", ".", "...", "?", "[BLANK_AUDIO]", "(music)", "[Music]", "*cough*",
                          "♪", "Um.", "uh, um", "Hmm...", "Mm-hmm.", "Thank you. Thank you.", "you you you",
                          "Bye.", "Please subscribe.", "Продолжение следует...", "Thanks for watching! Bye."]


@pytest.mark.parametrize("text", WHISPER_HALLUCINATIONS)
def test_whispers_words_for_a_cough_or_silence_are_junk(text):
    assert junk(text, "whisper")


REAL = ["stop", "Stop.", "undo", "Undo.", "scroll down", "Scroll down.", "yes", "Yes.", "no", "No.", "okay",
        "wait", "next", "enter", "go back", "Thank you, now close it.", "Thanks, open Firefox.", "You can close it.",
        "Open the browser.", "press enter", "a bit more", "neeche scroll karo", "Bye to the old tab, close it.",
        "Say thank you to Jev.", "the end of the page", "धन्यवाद, अब बंद करो"]


@pytest.mark.parametrize("engine", ["whisper", "deepgram", "sarvam"])
@pytest.mark.parametrize("text", REAL)
def test_a_real_short_command_is_never_junk_on_any_engine(text, engine):
    assert not junk(text, engine)


@pytest.mark.parametrize("text", ["Thank you.", "you", "Thanks for watching!", "Bye."])
def test_whispers_subtitle_phrases_were_said_when_another_engine_heard_them(text):
    """Deepgram and Sarvam do not make up "Thank you." on a cough; from them it was said."""
    assert not junk(text, "deepgram") and not junk(text, "sarvam")


@pytest.mark.parametrize("text", [".", "", "  ", "Uh.", "um um", "Mhm.", "(coughs)"])
@pytest.mark.parametrize("engine", ["deepgram", "sarvam"])
def test_no_words_or_only_filler_is_junk_on_every_engine(text, engine):
    assert junk(text, engine)


# ------------------------------------------------------------------------------------------- addressed to Do It

INSTRUCTIONS = [
    "Open Firefox.", "open the downloads folder", "Scroll down.", "click the blue button", "Close this tab.",
    "Type hello world.", "Search for flights to Delhi.", "can you open my mail", "Could you scroll a bit?",
    "I want you to reply to Jev.", "I need to send this file.", "Please save it.", "Let's look at the news.",
    "Show me the weather.", "Okay, now open Spotify.", "And then close it.", "so go to workspace 2",
    "double click the folder", "right click the icon", "What's on my screen?", "How do I change the wallpaper?",
    "Where is the settings button?", "is it done?", "did it work", "neeche scroll karo", "chrome kholo",
    "Take a screenshot.", "Mute the video.", "Turn up the volume.", "Do it again.", "one more time",
]
CORRECTIONS = [
    "stop", "Stop.", "No, the other one.", "no", "Actually, open Chrome.", "Instead, use the red one.",
    "Wait, not that one.", "Not that one.", "Don't send it.", "the other one", "That one.", "the second one",
    "the red one instead", "Never mind.", "Sorry, I meant the left one.", "undo", "cancel", "yes", "Yes.", "Okay.",
]
NOT_FOR_US = [
    "She said click the blue button.", "and then he clicked it", "I think it's going to rain.",
    "My brother went to the store.", "The weather today is sunny and warm.", "You know what I mean?",
    "He told me to open it.", "They were scrolling down all day.", "Coming up next, the news at nine.",
    "It was the best day of my life.", "We went to the beach yesterday.", "Thank you.", "Hello everyone.",
    "Right, so anyway.", "Firefox", "the president said today that",
]


@pytest.mark.parametrize("text", INSTRUCTIONS + CORRECTIONS)
def test_an_instruction_a_question_to_it_or_a_correction_is_addressed(text):
    assert addressed(text)


@pytest.mark.parametrize("text", NOT_FOR_US)
def test_narration_and_someone_elses_words_are_not(text):
    assert not addressed(text)


REQUEST_AFTER_A_LEAD_IN = [
    "Yeah, hi. Can you close Instagram on my phone?",
    "Yeah hi can you open chrome?",
    "Hello, please open Chrome.",
    "Yeah. Hi. Close Instagram on my mobile.",
    "Reading your messages now. Can you do one thing? Just close Instagram on my phone.",
    "Okay, it doesn't matter. Go back. Open WhatsApp and open the family group.",
    "Ok. Cool. Unlock the screen. Swipe up.",
    "First one, the veggie meal, that's fine. Ah, select the veggie meal.",
    "I'm tired of this. Ok. Now go back and remove the draft in the work group.",
    "This one. The videos. No. I mean open my phone screen, it's on the right.",
]
QUESTIONS_TO_IT = [
    "Why can't you close the phone mirror window?", "What don't you get?", "What you don't get?",
    "And why aren't you using my phone right now?", "But why can't you do it?", "Are you able to see it?",
]
ABOUT_MY_DEVICES = [
    "There is already a group open on my phone screen. Send it there.", "Now my phone is unlocked.",
    "The video on my laptop.", "My phone's screen, on the left side.",
]


@pytest.mark.parametrize("text", REQUEST_AFTER_A_LEAD_IN + QUESTIONS_TO_IT + ABOUT_MY_DEVICES)
def test_a_request_a_question_to_it_or_words_about_the_users_devices_anywhere_in_the_words_are_addressed(text):
    assert addressed(text)


@pytest.mark.parametrize("text", ["Testing.", "Hello.", "The podcast is back this week.", "Stay only people I"])
def test_chit_chat_and_background_speech_out_of_the_blue_are_still_not_addressed(text):
    assert not addressed(text)


@pytest.mark.parametrize("text, language", [("He went home.", "hi-IN"), ("वह घर गया", "en"), ("Er ging nach Hause.", "ta-IN")])
def test_the_check_is_english_only_so_other_languages_and_scripts_always_pass(text, language):
    assert addressed(text, language)


# ------------------------------------------------------------------------------------------------------- heed

def test_while_a_task_runs_every_word_steers_it_so_dictation_and_corrections_get_through():
    for text in ["Dear Jev, I hope you are well.", "She said yes.", "the blue one"]:
        assert heed(text, steering=True) == (text, "")


def test_a_new_request_must_read_as_one():
    assert heed("Open Firefox.") == ("Open Firefox.", "")
    kept, why = heed("She said click the blue button.")
    assert kept is None and why


@pytest.mark.parametrize("text, kept", [
    ("Do it, open Firefox.", "open Firefox."), ("do it open firefox", "open firefox"), ("Do-it: scroll down", "scroll down"),
    ("Hey Do it, stop.", "stop."), ("Doit, undo", "undo"), ("DO IT. Close the tab.", "Close the tab."),
])
def test_with_the_name_required_the_words_after_it_are_kept(text, kept):
    assert heed(text, named=True) == (kept, "")
    assert heed(text, steering=True, named=True) == (kept, "")


@pytest.mark.parametrize("text", ["Open Firefox.", "No, the other one.", "I said do it, open Firefox.", "Do it",
                                  "Do it.", "Stop the music.", "wait for it to load", "Don't send it."])
@pytest.mark.parametrize("steering", [False, True])
def test_with_the_name_required_words_without_it_or_with_nothing_after_it_are_ignored(text, steering):
    kept, why = heed(text, steering=steering, named=True)
    assert kept is None and why


@pytest.mark.parametrize("text", ["stop", "Stop.", "Stop!", "no stop", "No, stop.", "no no stop", "stop it",
                                  "Stop that please.", "stop stop", "wait", "Wait, wait.", "Hold on.", "cancel",
                                  "Cancel that.", "Never mind.", "pause", "Okay stop."])
@pytest.mark.parametrize("steering", [False, True])
def test_stopping_by_voice_never_needs_the_name(text, steering):
    assert stopping(text)
    assert heed(text, steering=steering, named=True) == (text, "")


@pytest.mark.parametrize("text", ["The phone window now.", "I don't understand.", "Cool.", "WhatsApp group.",
                                  "It's in the clipboard."])
def test_words_that_follow_do_its_answer_are_heard_however_they_read(text):
    kept, why = heed(text, following=True)
    assert kept == text and why
    assert heed(text)[0] is None


def test_words_that_read_as_a_request_are_heard_as_one_even_when_they_follow_an_answer():
    assert heed("Open Firefox.", following=True) == ("Open Firefox.", "")


def test_with_the_name_required_following_an_answer_is_not_enough():
    kept, why = heed("I don't understand.", named=True, following=True)
    assert kept is None and why


def test_without_the_setting_the_name_and_a_comma_is_taken_off_but_do_it_again_is_words():
    assert heed("Do it, scroll down.") == ("scroll down.", "")
    assert heed("Do it again.") == ("Do it again.", "")
    assert called("Do it again.") == "again."
    assert called("Open it.") is None


# ----------------------------------------------------------------------------------------------------- ending

@pytest.mark.parametrize("text", ["Scroll down.", "scroll down", "stop", "Undo.", "yes", "press enter",
                                  "Open Firefox.", "go to workspace 3", "Never mind.", "Close this tab"])
def test_a_whole_command_may_end_at_a_short_pause(text):
    assert ending(text) == "now"


@pytest.mark.parametrize("text", ["Click save and", "Open Firefox and...", "Open Firefox, then", "go to",
                                  "Type the", 'Type "hello', "Type “hello", "Search for", "Click.", "type",
                                  "Write to Jev and", "Send it to"])
def test_words_that_cannot_end_there_wait_even_after_a_full_stop(text):
    assert ending(text) == "wait"


@pytest.mark.parametrize("text", ["Open the browser.", "Write to Jev", "no", "wait", 'Type "hello".',
                                  "Click the second result", ""])
def test_anything_else_is_left_to_the_sentences_own_ending(text):
    assert ending(text) == ""
