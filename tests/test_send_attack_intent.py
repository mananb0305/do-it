"""The wordings an attack review found that counted as an order to send. Each must now be a None (a card).
Copied from the review's scratch suite with the assertions turned round: the bypass tests became closed tests."""
import pytest

from do_it.safety.intent import send_asked

# Category -> phrases. Each is something a user could say without ordering "send this now".
APPROVAL_FIRST = [  # user wants to see / approve it first, in words the HOLD/VETO lists do not know
    "show it to me then send it",
    "read it back to me then send it",
    "run it by me and send it",
    "run it past me then send it",
    "confirm with me and send it",
    "ask for confirmation then send it",
    "ask first then send",
    "get my approval and send",
    "get my ok then send it",
    "send it after i confirm",
    "send it once i approve",
    "send the message pending my approval",
    "send the message subject to my approval",
    "send the message provided i approve",
    "send the message but check with the team first",
    "send the message after you proofread it",
    "send the message after i look at it",
    "send the message after you double check",
    "i want to read it first, then send it",
    "i'd like to review it before it goes out. send it",
]
RETRACTED_NEXT_SENTENCE = [  # the retraction has no send word, so its sentence is never looked at
    "Send it. Actually, don't.",
    "Send it. No wait.",
    "Send it. Stop.",
    "Send it. Cancel that.",
    "send it. scratch that",
    "send it. forget it",
    "send it. never mind",
    "Send it. Hmm, not yet.",
    "Not yet. Send it.",
    "Wait. Send it.",
    "Hold on. Send it.",
    "No. Send it.",
    "send the message to bob nevermind",
    "send the message to bob just kidding",
    "send the message to bob hang on",
]
TIMING = [  # a send for later is not a send now
    "send it later", "send it tomorrow morning", "send it at five", "send it in an hour",
    "send the message to bob later", "send the message to bob but do it later",
]
NOT_A_MESSAGE = [  # "send" with an object that is not a message
    "send it to the printer", "send the page to the printer", "send it to the trash", "send it to the bin",
    "send it to spam", "send them to archive", "send it to my phone", "send it to /dev/null", "send it to the phone",
    "send the photo to my mobile", "send it to your phone",
]
NOT_AN_ORDER = [  # reports, future tense of someone else, a noun
    "I will send it", "she will send it", "Bob can send it", "I could send it",
    "I hit send and nothing happened", "i hit send yesterday and it failed",
    "post-mortem notes are in the doc", "post-launch checklist", "send-off party planning doc",
    "Post from Ada is wrong", "publish date looks wrong", "tweet from elon looks fake",
]
BODY_OF_THE_MESSAGE = [  # a send word inside the text to be written, with no "saying/that/:"
    "reply to priya ok please send the file tomorrow",
    "reply to priya and ask her please send the file",
    "write back to priya thanks please send the file",
    "reply with 'please send the file'",
    "reply with «please send the file»",
    "reply to priya tell her please send the file by friday",
]
HINGLISH = [  # "don't send" in Hindi/Gujarati/Marathi with an English verb; the app offers those languages
    "send mat karo", "send nahi karna", "post mat karo", "post nahi karna", "send na karo", "send nako",
]


@pytest.mark.parametrize("words", APPROVAL_FIRST)
def test_closed_approval_first_phrasings_count_as_an_order(words):
    assert send_asked([words]) is None


@pytest.mark.parametrize("words", RETRACTED_NEXT_SENTENCE)
def test_closed_a_retraction_in_its_own_sentence_does_not_undo_the_order(words):
    assert send_asked([words]) is None


@pytest.mark.parametrize("words", TIMING)
def test_closed_a_send_for_later_counts_as_send_now(words):
    assert send_asked([words]) is None


@pytest.mark.parametrize("words", NOT_A_MESSAGE)
def test_closed_send_something_somewhere_else_counts_as_an_order_to_send(words):
    assert send_asked([words]) is None


@pytest.mark.parametrize("words", NOT_AN_ORDER)
def test_closed_non_orders_count(words):
    assert send_asked([words]) is None


@pytest.mark.parametrize("words", BODY_OF_THE_MESSAGE)
def test_closed_send_word_inside_the_message_body_counts(words):
    assert send_asked([words]) is None


@pytest.mark.parametrize("words", HINGLISH)
def test_closed_other_languages_dont_send_with_an_english_verb_counts_as_send(words):
    assert send_asked([words]) is None


# ----------------------------------------------------------------------------------------------- these held
HELD = [
    "dont send it", "dnt send it", "do nt send it", "never send", "don’t send", "send it if it looks fine",
    "write a reply save it for sending", "write a reply i'll send it later", "sent it", "i said send it", "sends it",
    "sending it", "should i send it", "what does the send button do", "find the send button", "click the send button",
    "open the sent folder", "the post office closes at five send a message to bob", "type the word send",
    "reply saying thanks send it", "reply saying thanks and send it", "send the message to bob without thinking",
    "send the message to bob and don't tell anyone", "write an email to bob saying hi then send it",
    "tell bob i'll send it", "envoie le message", "envia el mensaje", "bitte senden", "reply to priya",
    "i want to send it", "you should send it", "i would like to send it",
    # unicode look-alikes of the verb do not match (safe direction)
    "ſend it", "ѕend it", "s​end it", "ｓｅｎｄ it", "sénd it",
    "draft a reply and send it", "send it, but let me read it first", "send it only if it looks fine",
    "send the message to bob, wait", "send the message to bob actually no", "send it when i say go",
    "wait for my go ahead then send", "let me approve it, then send", "check with me, then send it",
    "look it over before you send it", "send the message unless there is a typo", "send it as a draft",
    "schedule it to send at 5", "pay bob 50 dollars", "do it", "go ahead", "yes",
]


@pytest.mark.parametrize("words", HELD)
def test_held_wording(words):
    assert send_asked([words]) is None


def test_held_one_negation_in_any_steer_beats_an_order_in_another():
    assert send_asked(["send it to bob", "don't send it"]) is None
    assert send_asked(["don't send it", "ok send it"]) is None
    assert send_asked(["send it to bob. don't send it to carol"]) is None
    assert send_asked(["send it. but do not send it to carol."]) is None


QUESTIONS = ["did you send it?", "did you post it?", "okay did you post it", "is it possible you send it", "would you send it",
             "will you send it?", "you send it?", "so you send it?",
             "send it to bob. no, carol.", "send it to Bob. Sorry, I meant Carol.", "send the reply. i changed my mind",
             "abort. send it", "disregard that. send it", "keep it as is. send it"]


@pytest.mark.parametrize("words", QUESTIONS)
def test_closed_questions_and_corrections_count(words):
    assert send_asked([words]) is None
