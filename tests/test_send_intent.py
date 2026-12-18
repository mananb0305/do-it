"""When do the user's own words explicitly ask for a send or a post? Plain text in, a short quote or None out.
A wrong None only costs the user a card; a wrong quote sends, so every doubt is a None."""
import pytest

from do_it.safety.intent import send_asked


@pytest.mark.parametrize("words", [
    "send the message",
    "Send it.",
    "reply and send it",
    "Reply to Priya and send it",
    "post it",
    "send it to Priya",
    "Please send the email to Bob.",
    "Tell Priya I'm running late and send it",
    "go ahead and post it on LinkedIn",
    "Could you send the message?",
    "publish it",
    "Open Gmail. Reply to the last email. Send it.",
    "SEND THE MESSAGE NOW",
    "Yes, send it.",
    "ok send it",
    "Reply to Priya, send it",
])
def test_plain_asks_to_send_or_post_count(words):
    assert send_asked([words]), words


@pytest.mark.parametrize("words", [
    "send it on my phone",
    "Send this in WhatsApp on my mobile.",
    "send it from my phone",
    "send the message in my phone's WhatsApp",
    "open the phone screen and send it",
    "Send it in the group that is open on the phone.",
])
def test_the_phone_named_as_the_device_the_send_happens_on_does_not_hold_it(words):
    """The user drives their phone by voice: "on my phone" says where to send, not where to send it to."""
    assert send_asked([words]), words


@pytest.mark.parametrize("words", [
    "",
    "   ",
    "open Gmail and read my inbox",
    "write a reply to Priya",
    "reply to the last email",
    "draft a reply to Priya",
    "don't send it, just draft",
    "Don't send it, just draft it.",
    "do not send it",
    "dont send it",
    "don’t post it",
    "don't post",
    "write it but don't send",
    "write but don't send",
    "reply without sending",
    "before sending, show me",
    "Before sending it, let me check.",
    "never send anything",
    "I haven't decided: should I send it?",
    "send it if it looks fine",
    "draft it and send it",
    "just write the reply, I'll send it myself",
    "show me the draft, then I'll tell you whether to send",
    "Send it. No wait, don't send it.",
    "Send it. Actually, hold off on sending.",
    "send it, but only if the address is right",
    "stop, do not send",
    "cancel the send",
    "open the first post in my feed",
    "like the latest post from Ada",
    "go to the post office website",
    "ask Bob to send me the report",
    "Reply to Priya saying: please send the file",
    'Reply to Priya "please send the file"',
    "Write a short reply to Priya saying I'm late, and send it",
    "hit send",
    'click "Send"',
    "reply to Priya and ask her to please send the file",
    "the sender is Priya",
    "I sent it yesterday",
    "he posted it already",
])
def test_anything_else_does_not(words):
    assert send_asked([words]) is None, words


def test_the_quote_is_the_users_own_sentence_and_short():
    assert send_asked(["Reply to Priya. Send it to her right away, please, and then close the window."]) == \
        "Send it to her right away, please, and then clos…"
    assert send_asked(["send the message"]) == "send the message"


def test_a_later_steer_that_holds_the_send_vetoes_an_earlier_ask():
    assert send_asked(["send the message to Priya", "no, don't send it"]) is None


def test_a_later_steer_cannot_lift_an_earlier_hold():
    assert send_asked(["draft a reply to Priya", "send it"]) is None
    assert send_asked(["don't send it yet", "ok send it"]) is None


def test_a_steer_alone_can_ask():
    assert send_asked(["reply to Priya", "and send it"]) == "and send it"


def test_only_the_latest_words_can_carry_the_order():
    """An order followed by any steer that is not itself an order is gone: the user is saying something else now."""
    assert send_asked(["send the message to Priya", "make it shorter"]) is None
    assert send_asked(["send the message to Priya", "which one is that"]) is None
    assert send_asked(["send the message to Priya", "ok", "send it"]) == "send it"


def test_the_words_a_hold_may_be_in_are_all_of_them_not_only_the_sentence_that_mentions_sending():
    assert send_asked(["Don't touch the settings. Send the message."]) is None
    assert send_asked(["I will check it myself. Send the message."]) is None
    assert send_asked(["Wait. Send the message."]) is None


def test_send_words_allow_only_a_send_and_post_words_only_a_post():
    from do_it.safety.intent import send_ask

    assert send_ask(["send it to Bob"]).kinds == {"send"}
    assert send_ask(["post it on LinkedIn"]).kinds == {"post"}
    assert send_ask(["publish it"]).kinds == {"post"}
    assert send_ask(["send it to Bob. post it too"]).kinds == {"send", "post"}


def test_words_that_may_have_been_cut_are_never_an_order():
    assert send_asked(["send it"] * 20) == "send it"
    assert send_asked(["ok"] * 20 + ["send it"]) is None
    assert send_asked(["send it" + " thanks" * 100]) is None
    assert send_asked(["x" * 492 + " send it"]) is None
    assert send_asked(["x" * 400 + ". send it"]) == "send it"


def test_nothing_said_is_nothing_asked():
    assert send_asked([]) is None
    assert send_asked(["", " "]) is None
