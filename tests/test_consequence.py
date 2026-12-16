import pytest

from do_it.commands import parse_line
from do_it.safety.consequence import Consequence, Held, NeedsTarget, Where, judge

GMAIL = Where("firefox", "Compose: Re: lunch - Gmail - Mozilla Firefox")
SLACK = Where("slack", "general - Acme - Slack")
SHOP = Where("firefox", "Checkout - Shoply - Mozilla Firefox")
FEED = Where("firefox", "Home / X - Mozilla Firefox")
FILES = Where("org.kde.dolphin", "Downloads - Dolphin")
UNKNOWN = Where()


def verdict(line, where):
    return judge(parse_line(line), where)


@pytest.mark.parametrize("line, where, consequence", [
    ('click 10 10 "Send"', GMAIL, Consequence.SEND),
    ('click 10 10 "Send now"', FILES, Consequence.SEND),
    ('click 10 10 "Submit order"', UNKNOWN, Consequence.SEND),
    ('click 10 10 "Delete forever"', FILES, Consequence.DELETE),
    ('click 10 10 "Empty trash"', FILES, Consequence.DELETE),
    ('click 10 10 "Place order"', SHOP, Consequence.PAY),
    ('click 10 10 "Pay $40"', UNKNOWN, Consequence.PAY),
    ('click 10 10 "Post"', FEED, Consequence.POST),
    ('click 10 10 "Publish"', UNKNOWN, Consequence.POST),
    ('double 10 10 "Delete"', FILES, Consequence.DELETE),
    ("press control+return", GMAIL, Consequence.SEND),
    ("press cmd+return", GMAIL, Consequence.SEND),
    ("press return", SLACK, Consequence.SEND),
    ("press return", SHOP, Consequence.PAY),
    ("press control+return", FEED, Consequence.POST),
    ('type "see you at 5\\n"', SLACK, Consequence.SEND),
    ("press shift+delete", FILES, Consequence.DELETE),
    ("press shift+forwarddelete", UNKNOWN, Consequence.DELETE),
])
def test_what_the_user_is_asked_about(line, where, consequence):
    v = verdict(line, where)
    assert isinstance(v, Held) and v.consequence is consequence


@pytest.mark.parametrize("line, where", [
    ('click 10 10 "Compose"', GMAIL),
    ('click 10 10 "Search"', FEED),
    ('click 10 10 "Archive"', GMAIL),
    ("click 10 10", FILES),
    ("click 10 10", UNKNOWN),
    ("press return", GMAIL),
    ("press return", UNKNOWN),
    ("press control+return", FILES),
    ("press shift+return", SLACK),
    ('type "see you at 5"', SLACK),
    ('type "a\\nb"', GMAIL),
    ("press tab", SLACK),
    ("move 10 10", SLACK),
    ('say "Send"', SLACK),
    ('point 10 10 "Send"', SLACK),
])
def test_what_passes_without_asking(line, where):
    assert verdict(line, where) is None


@pytest.mark.parametrize("where", [GMAIL, SLACK, SHOP, FEED])
@pytest.mark.parametrize("line", ["click 10 10", "double 10 10", "click 10 10 right"])
def test_a_click_in_a_mail_chat_checkout_or_feed_window_must_say_what_it_clicks(line, where):
    v = verdict(line, where)
    assert isinstance(v, NeedsTarget) and 'click X Y "' in v.reason


def test_the_question_names_the_act_and_where_it_happens():
    v = verdict('click 10 10 "Send"', GMAIL)
    assert v.question == 'Send this?\nClick "Send" in Compose: Re: lunch - Gmail - Mozilla Firefox'
    assert verdict("press control+return", Where("thunderbird", "")).question == "Send this?\nPress Ctrl+Enter"
    long = verdict('click 1 1 "Delete"', Where("x", "t" * 200)).question
    assert len(long.splitlines()[1]) < 80


def test_a_label_the_model_made_up_for_the_window_still_counts():
    assert verdict('click 10 10 "Send"', FEED).consequence is Consequence.SEND


# ---------------------------------------------------------------------------------------- the side doors
def held_verdict(line, where, *held):
    return judge(parse_line(line), where, held)


@pytest.mark.parametrize("held, line, where, consequence", [
    (("control",), "press return", GMAIL, Consequence.SEND),
    (("cmd",), "press return", GMAIL, Consequence.SEND),
    (("control",), "press return", FEED, Consequence.POST),
    (("shift",), "press delete", FILES, Consequence.DELETE),
    ((), "hold return", SLACK, Consequence.SEND),
    (("control",), "hold return", GMAIL, Consequence.SEND),
])
def test_held_keys_count_like_the_chord_they_make(held, line, where, consequence):
    v = held_verdict(line, where, *held)
    assert isinstance(v, Held) and v.consequence is consequence


@pytest.mark.parametrize("held, line, where", [
    ((), "press return", GMAIL),
    (("shift",), "press return", SLACK),
    (("control",), "press return", FILES),
    (("mouse",), "press return", GMAIL),
    ((), "hold control", GMAIL),
    ((), "hold shift", SLACK),
])
def test_held_keys_that_do_not_make_a_consequence_pass(held, line, where):
    assert held_verdict(line, where, *held) is None


def test_the_question_for_a_held_chord_reads_like_the_chord():
    assert held_verdict("press return", GMAIL, "control").question.splitlines()[1].startswith("Press Ctrl+Enter")


@pytest.mark.parametrize("where", [GMAIL, SLACK, SHOP, FEED])
@pytest.mark.parametrize("line", ["hold mouse", "hold mouse right", 'drag 10 10 60 48'])
def test_hold_mouse_and_drag_in_a_mail_chat_checkout_or_feed_window_must_say_what_they_hit(line, where):
    assert isinstance(verdict(line, where), NeedsTarget)


@pytest.mark.parametrize("line, where, consequence", [
    ('drag 10 10 60 48 "Send"', GMAIL, Consequence.SEND),
    ('drag 10 10 60 48 "Delete"', FILES, Consequence.DELETE),
    ('drag 10 10 60 48 "Place order"', SHOP, Consequence.PAY),
])
def test_a_drag_is_judged_by_what_it_ends_on(line, where, consequence):
    v = verdict(line, where)
    assert isinstance(v, Held) and v.consequence is consequence and v.question.splitlines()[1].startswith(
        'Drag onto "')


@pytest.mark.parametrize("line, where", [
    ('drag 10 10 60 48 "Archive"', GMAIL),
    ("drag 10 10 60 48", FILES),
    ("drag 10 10 60 48", UNKNOWN),
    ("hold mouse", FILES),
    ("hold mouse", UNKNOWN),
])
def test_a_drag_or_hold_that_says_it_is_harmless_or_is_in_an_ordinary_window_passes(line, where):
    assert verdict(line, where) is None


@pytest.mark.parametrize("line, said", [
    ('click 10 10 "Send"', 'Click "Send"'),
    ('click 10 10 x3 "Send"', 'Click "Send" 3 times'),
    ('click 10 10 right "Send"', 'Right-click "Send"'),
    ('click 10 10 middle "Send"', 'Middle-click "Send"'),
    ('double 10 10 "Send"', 'Double-click "Send"'),
    ('click 10 10 right x2 "Send"', 'Right-click "Send" 2 times'),
])
def test_the_question_says_how_many_clicks_and_with_which_button(line, said):
    assert verdict(line, FILES).question == f"Send this?\n{said} in Downloads - Dolphin"


@pytest.mark.parametrize("line", ['click 10 10 x3 "Send"', "press control+q", 'drag 1 2 3 4 "Send"',
                                  "press ctrl+shift+delete", "hold mouse"])
def test_what_the_user_is_shown_has_no_coordinates_or_command_lines(line):
    import re

    from do_it.safety.consequence import describe

    assert not re.search(r"\d|\+[a-z]{3,}", describe(parse_line(line)).replace("3 times", ""))


# ------------------------------------------------------------------------------- the window is read only when needed
def reads(line, *held):
    calls = []
    judge(parse_line(line), lambda: calls.append(1) or GMAIL, held)
    return len(calls)


@pytest.mark.parametrize("line", ['type "hello"', "press a", "press tab", "press control+c",
                                  "move 5 5", "scroll 5 5 0 3", "hold shift", "release shift"])
def test_the_window_is_not_read_for_what_cannot_depend_on_it(line):
    assert reads(line) == 0


@pytest.mark.parametrize("line", ["press return", "press space", "press shift+return", 'click 10 10 "Archive"',
                                  "press control+return", "press shift+delete", 'type "a\\nb"',
                                  "click 10 10", 'click 10 10 "Send"', "hold mouse", "drag 1 1 2 2"])
def test_the_window_is_read_once_when_it_decides_the_answer(line):
    assert reads(line) == 1


# ------------------------------------------------------------------------------------------- false alarms
def W(app, title):
    return Where(app, title, "0x1")


EVERYDAY = [
    ("press return", W("firefox", "HTML element - MDN Web Docs - Mozilla Firefox")),
    ("press return", W("firefox", "Signal processing - Wikipedia - Mozilla Firefox")),
    ("press return", W("firefox", "NBA teams ranking - Google Search - Mozilla Firefox")),
    ("press return", W("firefox", "How to compose a symphony - Wikipedia - Mozilla Firefox")),
    ("press return", W("firefox", "ChatGPT - Mozilla Firefox")),
    ("press return", W("firefox", "Threads of the Dragon - Game - Mozilla Firefox")),
    ("press return", W("firefox", "Elementary OS review - Mozilla Firefox")),
    ("press return", W("firefox", "Live chat support - Acme - Mozilla Firefox")),
    ("press return", W("firefox", "Google Search - Mozilla Firefox")),
    ("press return", W("firefox", "New Tab - Mozilla Firefox")),
    ("press return", W("firefox", "Git checkout documentation - Mozilla Firefox")),
    ("press return", W("firefox", "git-checkout Documentation - Mozilla Firefox")),
    ("press return", W("firefox", "Payment methods in medieval Europe - Wikipedia - Mozilla Firefox")),
    ("press return", W("firefox", "Cartoon Network - Mozilla Firefox")),
    ("press return", W("firefox", "LinkedIn - Wikipedia - Mozilla Firefox")),
    ("press return", W("firefox", "Pay attention to the signal - Mozilla Firefox")),
    ("press return", W("steam", "Stronghold")),
    ("press return", W("code", "chat.py - Visual Studio Code")),
    ("press return", W("kitty", "~/chat-app")),
    ("press return", W("org.kde.konsole", "signal-cli")),
    ("press control+return", W("firefox", "Inbox Zero: a method - Mozilla Firefox")),
    ("press control+return", W("firefox", "Gmail filters - Google Workspace Help - Mozilla Firefox")),
    ("press control+return", W("firefox", "Jupyter Notebook - Mozilla Firefox")),
    ('click 5 5 "Remove filter"', FILES), ('click 5 5 "Share screen"', FILES), ('click 5 5 "Share link"', FILES),
    ('click 5 5 "Submit"', W("firefox", "Search results - Mozilla Firefox")),
    ('click 5 5 "Submit search"', FILES), ('click 5 5 "Submit answer"', FILES),
    ('click 5 5 "the first post in the feed"', W("firefox", "Home - Mozilla Firefox")),
    ('click 5 5 "Posts"', FILES), ('click 5 5 "Post office hours"', FILES), ('click 5 5 "Posted by Ada"', FILES),
    ('click 5 5 "Posting guidelines"', FILES), ('click 5 5 "Publish settings"', FILES),
    ('click 5 5 "Send feedback"', FILES), ('click 5 5 "Send me a code"', FILES), ('click 5 5 "Resend code"', FILES),
    ('click 5 5 "Sent"', FILES), ('click 5 5 "Remove from playlist"', FILES), ('click 5 5 "Remove bookmark"', FILES),
    ('click 5 5 "Discard changes"', FILES), ('click 5 5 "Payment settings"', FILES),
    ('click 5 5 "Pay attention tab"', FILES), ('click 5 5 "Order by price"', FILES),
    ('click 5 5 "Buy me a coffee link"', FILES), ('click 5 5 "Check out the new features"', FILES),
    ('click 5 5 "Transfer files"', FILES), ('click 5 5 "Subscribe to newsletter"', FILES),
    ('click 5 5 "Erase board"', FILES), ('click 5 5 "Search"', GMAIL),
    ('click 5 5 "search box next to Submit"', FILES),
    # a news page that only mentions a product, and labels that only contain a verb
    ("press return", W("firefox", "Telegram bans scam channels - BBC News - Mozilla Firefox")),
    ("press return", W("firefox", "WhatsApp update adds channels - The Verge - Mozilla Firefox")),
    ("press return", W("firefox", "Stripe raises $6.5bn at $50bn valuation - Reuters - Mozilla Firefox")),
    ("press return", W("Brave-browser", "Why Slack is changing its pricing - TechCrunch - Brave - Personal")),
    ('click 5 5 "The Washington Post"', FILES), ('click 5 5 "Check out more stories"', FILES),
    ('click 5 5 "Send tips"', FILES), ('click 5 5 "Share to Facebook"', FILES),
    ('click 5 5 "Reply"', GMAIL), ('click 5 5 "Comment count"', FEED),
    # plain navigation and form fields in a checkout
    ('click 5 5 "Back"', SHOP), ('click 5 5 "Add to cart"', SHOP), ('click 5 5 "Card number"', SHOP),
    ('click 5 5 "Email address"', SHOP), ('click 5 5 "Edit cart"', SHOP), ('click 5 5 "Continue shopping"', SHOP),
    # holding and dragging are ordinary play outside a mail, chat, checkout or feed window
    ("hold right", FILES), ("press space", FILES), ("press return", W("firefox", "2048 - Mozilla Firefox")),
    ('drag 10 10 60 48 "move the cell"', FILES), ("drag 10 10 60 48", FILES), ("hold mouse", FILES),
    ("press tab", GMAIL), ("press space", GMAIL),
    ('click 5 5 "Post code"', FILES), ('click 5 5 "Post town"', FILES), ('click 5 5 "Post box"', FILES),
    ('click 5 5 "Post code"', SHOP),
    ('type "a\\nb\\n\\nthanks\\n"', GMAIL), ('type "a\\nb"', W("firefox", "Wikipedia - Mozilla Firefox")),
]

CONSEQUENTIAL = [
    ("press return", W("firefox", "Slack | general | Acme - Mozilla Firefox")),
    ("press return", W("slack", "general - Acme - Slack")),
    ("press return", W("discord", "#general - Discord")),
    ("press return", W("firefox", "Discord | #general | Acme - Mozilla Firefox")),
    ("press return", W("org.telegram.desktop", "Family")),
    ("press return", W("firefox", "Telegram Web - Mozilla Firefox")),
    ("press return", W("firefox", "WhatsApp Web - Mozilla Firefox")),
    ("press return", W("signal", "Signal")),
    ("press return", W("Element", "Element | #general")),
    ("press return", W("firefox", "Microsoft Teams - Mozilla Firefox")),
    ("press return", W("firefox", "Messenger - Mozilla Firefox")),
    ("press return", W("firefox", "Checkout - Shoply - Mozilla Firefox")),
    ("press return", W("firefox", "Secure checkout | Store - Mozilla Firefox")),
    ("press return", W("firefox", "Shopping cart (3) - Store - Mozilla Firefox")),
    ("press return", W("firefox", "Payment - Store - Mozilla Firefox")),
    ("press return", W("firefox", "Pay with PayPal - Mozilla Firefox")),
    ("press control+return", W("firefox", "Inbox (3) - a@b.com - Gmail - Mozilla Firefox")),
    ("press control+return", W("firefox", "Compose: Re: lunch - Gmail - Mozilla Firefox")),
    ("press control+return", W("thunderbird", "Write: (no subject)")),
    ("press control+return", W("firefox", "Mail - Ada - Outlook - Mozilla Firefox")),
    ("press control+return", W("firefox", "Inbox | a@proton.me | Proton Mail - Mozilla Firefox")),
    ("press control+return", W("firefox", "Home / X - Mozilla Firefox")),
    ("press control+return", W("firefox", "(3) Facebook - Mozilla Firefox")),
    ("press control+return", W("firefox", "Feed | LinkedIn - Mozilla Firefox")),
    ("press control+return", W("firefox", "Ada (@ada) • Instagram photos and videos - Mozilla Firefox")),
    ("press control+return", W("firefox", "Threads - Mozilla Firefox")),
    ("click 5 5", W("firefox", "Inbox (3) - a@b.com - Gmail - Mozilla Firefox")),
    ("click 5 5", W("slack", "general - Acme - Slack")),
    ("click 5 5", W("firefox", "Checkout - Shoply - Mozilla Firefox")),
    ("click 5 5", W("firefox", "Home / X - Mozilla Firefox")),
    ('click 5 5 "Send"', FILES), ('click 5 5 "Send message"', FILES), ('click 5 5 "the blue Send button"', FILES),
    ('click 5 5 "Delete"', FILES), ('click 5 5 "Delete forever"', FILES), ('click 5 5 "Empty trash"', FILES),
    ('click 5 5 "Remove"', FILES), ('click 5 5 "Remove account"', FILES), ('click 5 5 "Erase all data"', FILES),
    ('click 5 5 "Pay"', FILES), ('click 5 5 "Pay now"', FILES), ('click 5 5 "Pay $40"', FILES),
    ('click 5 5 "Place order"', FILES), ('click 5 5 "Buy now"', FILES), ('click 5 5 "Confirm order"', FILES),
    ('click 5 5 "Donate"', FILES), ('click 5 5 "Complete purchase"', FILES), ('click 5 5 "Transfer $200"', FILES),
    ('click 5 5 "Post"', FILES), ('click 5 5 "Post reply"', FILES), ('click 5 5 "Post comment"', FILES),
    ('click 5 5 "Publish"', FILES), ('click 5 5 "Publish now"', FILES), ('click 5 5 "Tweet"', FILES),
    ('click 5 5 "Repost"', FILES), ('click 5 5 "Share post"', FILES), ('click 5 5 "Submit order"', FILES),
    ('click 5 5 "the Post button"', FILES), ('click 5 5 "Submit application"', FILES),
    # a browser that adds a profile or a mode to its name
    ("press control+return", W("Brave-browser", "Inbox (3) - a@b.com - Gmail - Brave - Personal")),
    ("press control+return", W("firefox", "Inbox - a@b.com - Gmail \u2014 Mozilla Firefox Private Browsing")),
    ("press return", W("Brave-browser", "Secure checkout - Brave - Work")),
    ("press control+return", W("chromium", "Inbox - a@b.com - Gmail - Chromium - Profile 1 - Work")),
    ("press return", W("chromium", "general - Acme - Slack - Chromium (Incognito)")),
    # the other spellings of Enter
    ("press control+shift+return", GMAIL), ("press control+shift+return", SLACK), ("press control+m", SLACK),
    ("press control+j", SLACK), ("press control+m", GMAIL), ("press control+j", FEED),
    ("press return", FEED), ("press space", SHOP), ("press shift+return", SHOP),
    # a line break is an Enter in every marked kind
    ('type "123\\n"', SHOP), ('type "nice\\n"', FEED), ('type "a\\tb\\n"', GMAIL),
    # labels that pay, send, delete or post
    ('click 5 5 "Complete order"', FILES), ('click 5 5 "Proceed to payment"', FILES),
    ('click 5 5 "Make a payment"', FILES), ('click 5 5 "Buy"', FILES), ('click 5 5 "Confirm"', SHOP),
    ('click 5 5 "I agree"', SHOP), ('click 5 5 "Yes, I\'m sure"', SHOP), ('click 5 5 "Reply"', FEED),
    ('click 5 5 "Move to trash"', GMAIL), ('click 5 5 "Move to bin"', FILES), ('click 5 5 "Checkout"', FILES),
    ('click 5 5 "Save and post"', FILES), ('click 5 5 "Done"', SHOP), ('click 5 5 "Send_"', FILES),
    ('click 5 5 "Sendâ"', FILES), ('click 5 5 "SEND"', FILES), ('click 5 5 "Send-"', FILES),
]


def test_the_table_of_everyday_targets_is_long_enough_on_both_sides():
    assert len(EVERYDAY) >= 25 and len(CONSEQUENTIAL) >= 25


@pytest.mark.parametrize("line, where", EVERYDAY, ids=[f"{w.title[:40]}|{line}" for line, w in EVERYDAY])
def test_everyday_targets_are_not_asked_about(line, where):
    assert verdict(line, where) is None


@pytest.mark.parametrize("line, where", CONSEQUENTIAL, ids=[f"{w.title[:40]}|{line}" for line, w in CONSEQUENTIAL])
def test_a_real_send_delete_pay_or_post_is_still_asked_about_or_asks_for_a_label(line, where):
    assert isinstance(verdict(line, where), (Held, NeedsTarget))


# ----------------------------------------------------- the keyboard: Tab then Enter, and a line break is an Enter
TAB_MAIL, TAB_CHAT, TAB_SHOP = (W("thunderbird", "Write: lunch"), W("slack", "general - Acme - Slack"),
                                W("firefox", "Checkout - Shoply - Mozilla Firefox"))


@pytest.mark.parametrize("line", ["press return", "press space", "press shift+return", "press enter"])
@pytest.mark.parametrize("where", [TAB_MAIL, TAB_CHAT, W("firefox", "Home / X - Mozilla Firefox")])
def test_enter_or_space_after_a_tab_may_be_on_a_button_so_it_asks(line, where):
    assert isinstance(judge(parse_line(line), where, tabbed={"0x1"}), Held)


def test_a_tab_in_another_window_or_none_at_all_leaves_a_plain_enter_in_a_mail_body_alone():
    assert judge(parse_line("press return"), TAB_MAIL) is None
    assert judge(parse_line("press space"), TAB_MAIL, tabbed={"0x2"}) is None


ADVICE = "click the field you mean first, then type"


@pytest.mark.parametrize("text", ["ok thanks", "a\\nb", "4242 4242", "x\\n"])
@pytest.mark.parametrize("where", [TAB_MAIL, TAB_CHAT, TAB_SHOP, W("firefox", "Home / X - Mozilla Firefox")])
def test_typing_a_space_or_a_line_break_after_a_tab_is_refused_with_advice(text, where):
    v = judge(parse_line(f'type "{text}"'), where, tabbed={"0x1"})
    assert isinstance(v, NeedsTarget) and ADVICE in v.reason and "after a Tab" in v.reason


@pytest.mark.parametrize("line", ['type "hello"', 'type "a-b"'])
def test_typing_without_a_space_after_a_tab_is_fine_but_leaves_the_doubt(line):
    assert judge(parse_line(line), TAB_MAIL, tabbed={"0x1"}) is None


def test_typing_in_a_window_of_no_marked_kind_or_where_no_tab_was_pressed_is_not_refused():
    other = W("firefox", "Wikipedia - Mozilla Firefox")
    assert judge(parse_line('type "ok thanks"'), other, tabbed={"0x1"}) is None
    assert judge(parse_line('type "ok thanks"'), TAB_MAIL, tabbed={"0x2"}) is None
    assert judge(parse_line('type "ok thanks"'), TAB_MAIL) is None


@pytest.mark.parametrize("text", ["Subject\\tBody text", "a\\tb\\n", "a\\t b"])
def test_one_text_with_a_tab_and_later_a_space_or_a_line_break_is_refused(text):
    assert isinstance(judge(parse_line(f'type "{text}"'), TAB_MAIL), NeedsTarget)


def test_a_tab_typed_with_nothing_after_it_but_words_is_not_refused():
    assert judge(parse_line('type "Subject\\tBody"'), TAB_MAIL) is None


@pytest.mark.parametrize("held", [("control",), ("option",), ("cmd",), ("rightcontrol",), ("shift", "control")])
@pytest.mark.parametrize("text", ["q", "j", "hello"])
def test_typing_while_control_alt_or_super_is_held_sends_shortcuts_so_it_is_refused(held, text):
    v = judge(parse_line(f'type "{text}"'), UNKNOWN, held)
    assert isinstance(v, NeedsTarget) and v.reason.startswith("release ") and "before typing" in v.reason


def test_the_refusal_names_the_key_to_release():
    assert judge(parse_line('type "q"'), UNKNOWN, ("control",)).reason.startswith("release Ctrl before typing")
    assert judge(parse_line('type "s"'), UNKNOWN, ("option",)).reason.startswith("release Alt before typing")


def test_typing_with_shift_held_is_fine():
    assert judge(parse_line('type "Hello"'), UNKNOWN, ("shift",)) is None


def test_held_control_and_return_make_ctrl_enter():
    assert isinstance(judge(parse_line("press return"), TAB_MAIL, ("control", "shift")), Held)


@pytest.mark.parametrize("held, line, where", [
    (("shift",), 'type "x\\n"', TAB_CHAT), (("shift",), 'type "x\\n"', TAB_MAIL), (("right",), "press space", TAB_MAIL),
])
def test_a_held_shift_or_arrow_does_not_make_a_line_break_send(held, line, where):
    assert judge(parse_line(line), where, held) is None


def test_the_question_for_typed_text_shows_the_text_that_would_be_sent_shortened():
    v = judge(parse_line('type "I will pay you back on Friday, promise, and then some more words\\n"'), TAB_CHAT)
    assert v.question.startswith("Send this?\nType \"I will pay you back on Friday") and "…" in v.question
    assert "\n\n" not in v.question and "Enter" in v.question
    short = judge(parse_line('type "ok\\n"'), TAB_CHAT)
    assert 'Type "ok"' in short.question and "…" not in short.question
