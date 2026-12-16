"""What accessibility says an act lands on, as the safeguard reads it: typing into a password field is refused whatever
the window is called, and a click the model labels one thing on a button named as a send, delete, payment or post is
refused. When accessibility knows nothing, every verdict is what it was before."""
import asyncio

import pytest
from desk import gate

from do_it.commands import parse_line
from do_it.safety.consequence import Control, Where
from do_it.safety.rules import NEVER_SECRET, Act, Deny, Escalate, Pass, check

GMAIL = Where("firefox", "Inbox (3) - Gmail - Mozilla Firefox", "0xa")
SHOP = Where("firefox", "Checkout - Acme Store - Mozilla Firefox", "0xd")
HOME = Where("firefox", "Acme - Home - Mozilla Firefox", "0xb")  # a sign-in field on a page whose title says nothing
EDITOR = Where("org.gnome.TextEditor", "notes.txt", "0xc")


def act(line, where, control=Control()):
    return Act(parse_line(line, width=1280, height=720), where, control=control)


def judged(lines, where, control, answer=None):
    """Each line through a live gate: tier 1, the second model (the fake says safe) and the card (`answer`)."""
    reads = []
    g = gate(live=True, windows=where, answer=answer)

    def read_control(cmd, frame):
        reads.append(cmd.raw)
        return control

    g.read_control = read_control

    async def go():
        out = []
        for line in lines:
            cmd = parse_line(line, width=1280, height=720)
            out.append(await g.finalize(cmd, await g.assess(cmd)))
        return out

    return asyncio.run(go()), reads, g


# ------------------------------------------------------------------------------------------ a password field
@pytest.mark.parametrize("line", ['type "hunter2"', 'type "correct horse battery staple"', "press a", "press shift+x",
                                  "press space"])
def test_nothing_is_typed_into_a_password_field_whatever_the_window_is_called(line):
    (v,), reads, _ = judged([line], HOME, Control(password=True))
    assert v.action == "deny" and "password field" in v.reason and NEVER_SECRET in v.reason, v.reason
    assert reads, "the field was asked about"


@pytest.mark.parametrize("line", ["press return", "press tab", "press ctrl+a"])
def test_keys_that_type_no_character_still_go_to_a_password_field(line):
    (v,), _, _ = judged([line], HOME, Control(password=True))
    assert v.action == "allow", v.reason


def test_a_password_field_refuses_typing_in_an_editor_or_a_terminal_too():
    assert isinstance(check(act('type "hunter2"', EDITOR, Control(password=True))), Deny)
    assert isinstance(check(act('type "hunter2"', Where("kitty", "zsh"), Control(password=True))), Deny)


@pytest.mark.parametrize("control", [Control(), Control(password=False), Control(name="Password")])
def test_with_no_password_field_known_typing_is_judged_as_before(control):
    verdicts, _, _ = judged(['type "hunter2"', 'type "weather in pune"'], HOME, control)
    assert [v.action for v in verdicts] == ["allow", "allow"]
    for line in ('type "hunter2"', 'type "weather in pune"', "press a"):
        assert check(act(line, HOME, control)) == check(act(line, HOME)) == Pass(), line
    assert isinstance(check(act('type "hunter2"', Where("firefox", "Enter your password - Mozilla Firefox"), control)), Deny)


# ------------------------------------------------------------------------------------------ the name of a button
def test_a_button_named_send_is_not_clicked_as_archive():
    got = check(act('click 10 10 "Archive"', GMAIL, Control(name="Send")))
    assert got == Deny(got.reason) and got.reason.startswith("the control here is 'Send', not 'Archive'"), got


def test_the_refusal_comes_before_any_card_or_second_look():
    (v,), reads, g = judged(['click 10 10 "Archive"'], GMAIL, Control(name="Send"), answer=True)
    assert v.action == "deny" and "'Send', not 'Archive'" in v.reason
    assert not hasattr(g, "asked_about"), "no card is shown for a refused act"
    assert reads


@pytest.mark.parametrize("label,name,where", [
    ("Archive", "Delete", GMAIL),
    ("Next", "Place order", SHOP),
    ("Close", "Delete conversation", Where("slack", "general - Work - Slack")),
    ("Delete", "Send", HOME),  # a click whose label names a consequence is checked in any window
    ("Like", "Reply", Where("firefox", "Home / X - Mozilla Firefox")),  # Reply posts on a feed
])
def test_a_name_that_says_more_than_the_label_is_refused(label, name, where):
    got = check(act(f'click 10 10 "{label}"', where, Control(name=name)))
    assert isinstance(got, Deny) and f"'{name}', not '{label}'" in got.reason, got


@pytest.mark.parametrize("label,name,where", [
    ("Archive", "Archive", GMAIL),
    ("Send", "Send", GMAIL),
    ("Send button", "Send", GMAIL),
    ("Delete", "Delete", GMAIL),
    ("Pay now", "Pay ₹499", SHOP),
    ("Archive", "", GMAIL),  # no name known
    ("Archive", "Send feedback", GMAIL),  # a name that is not the act
])
def test_a_name_that_agrees_with_the_label_changes_nothing(label, name, where):
    line = f'click 10 10 "{label}"'
    assert check(act(line, where, Control(name=name))) == check(act(line, where))
    assert not isinstance(check(act(line, where, Control(name=name))), Deny)


def test_a_matching_name_is_allowed_after_the_card_as_before():
    (v,), reads, _ = judged(['click 10 10 "Send"'], GMAIL, Control(name="Send"), answer=True)
    assert v.action == "allow" and v.consequence is None and "confirmed by user" in v.reason, v
    (v,), _, _ = judged(['click 10 10 "Archive"'], GMAIL, Control(name="Archive"))
    assert v.action == "allow" and v.tier == 2, "the second look still looks at a click in a mail window"


def test_a_click_no_consequence_is_judged_for_never_asks_accessibility():
    verdicts, reads, _ = judged(['click 10 10 "Save"', 'click 10 10 "Wikipedia"'], Where("firefox", "Wikipedia"),
                                Control(name="Delete"))
    assert [v.action for v in verdicts] == ["allow", "allow"]
    assert reads == [], "a plain click in a plain window costs no lookup"


def test_a_standing_order_is_judged_with_nothing_known_about_controls():
    assert check(Act(parse_line('click 10 10 "Archive"'), GMAIL)) == check(act('click 10 10 "Archive"', GMAIL, Control()))
    assert isinstance(check(act('click 10 10 "Archive"', GMAIL)), Escalate)
