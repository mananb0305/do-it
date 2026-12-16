import dataclasses

import pytest
from stage import BLUE, GREY, SCALE, Stage, wait_for

from do_it.commands import Command
from do_it.linux.guard import Desk, Guard, Window, parse_report
from do_it.linux.hyprland import build_desk
from do_it.safety.rules import refusal
from do_it.safety.scope import pointed_at

GAME = Window(("firefox",), 0, 0, 700, 600, "0x1", "2048 — Mozilla Firefox")
MAIL = Window(("firefox",), 200, 0, 700, 600, "0x2", "Inbox — Mozilla Firefox")
KONSOLE = Window(("org.kde.konsole",), 0, 0, 960, 600, "0x3", "~ : zsh")
RULES = refusal


class Desks:
    def __init__(self, *windows):
        self.now = self.of(*windows)

    @staticmethod
    def of(*windows):
        top = windows[-1] if windows else None
        return Desk(top.names if top else (), tuple(windows), focus=top)

    def set(self, *windows):
        self.now = self.of(*windows)

    def __call__(self):
        return self.now


def stage(desks, things, at, keys=False):
    s = Stage(things, guard=Guard(["org.kde.konsole"], desk=desks))
    return s, pointed_at(desks(), (at[0] * SCALE, at[1] * SCALE), keys, RULES, desks())


def alternate(s):
    spots = [(20, 20, 60, 60, BLUE), (300, 200, 60, 60, BLUE)]
    n = {"clicks": 0}

    def click(x, y):
        n["clicks"] += 1
        s.things = [spots[n["clicks"] % 2]]

    s.hand.on_click = click
    s.things = [spots[0]]


def test_a_protected_window_that_comes_up_mid_run_gets_no_click():
    desks = Desks(GAME)
    s, scope = stage(desks, [(20, 20, 60, 60, BLUE)], (50, 50))
    with s:
        alternate(s)
        s.start("reflex click like 50 50 fastest for 30s", scope)
        wait_for(lambda: len(s.hand.clicks) > 3, "never clicked")
        desks.set(GAME, KONSOLE)
        assert s.running.wait(1)
        assert "konsole is protected" in s.running.report()["ended"]
        assert s.hand.count("mouse_down") == s.hand.count("mouse_up")


def test_a_click_stays_in_the_window_the_order_was_pointed_at():
    desks = Desks(GAME)
    s, scope = stage(desks, [(20, 20, 60, 60, BLUE)], (50, 50))
    with s:
        alternate(s)
        s.start("reflex click like 50 50 fastest for 30s", scope)
        wait_for(lambda: len(s.hand.clicks) > 3, "never clicked")
        dialog = dataclasses.replace(GAME, id="0x9", title="Delete this item?")
        desks.set(GAME, dialog)
        assert s.running.wait(1)
        assert "another window" in s.running.report()["ended"]


def keys_board(s):
    s.hand.on_key = lambda key: setattr(s, "things", [(20 + 200 * (s.hand.count("key_down") % 2), 20, 60, 60, GREY)])


@pytest.mark.parametrize("focus, why", [
    (KONSOLE, "protected"),
    (MAIL, "another window has focus"),
    (dataclasses.replace(GAME, title="New Message — Mozilla Firefox"), "write something"),
    (None, "another window has focus"),
])
def test_keys_stop_when_focus_goes_somewhere_the_order_did_not_ask_for(focus, why):
    desks = Desks(GAME)
    s, scope = stage(desks, [(20, 20, 60, 60, GREY)], (50, 50), keys=True)
    with s:
        keys_board(s)
        s.start("reflex press up,right when settles in 0 0 640 400 for 30s", scope)
        wait_for(lambda: s.hand.count("key_down") > 1, "never pressed")
        desks.set(*([focus] if focus else []))
        seen = s.hand.count("key_down")
        assert s.running.wait(2)
        assert why in s.running.report()["ended"]
        assert s.hand.count("key_down") <= seen + 1


@pytest.mark.parametrize("keys", [False, True])
def test_an_order_is_refused_at_a_place_to_write_and_says_what_to_do_instead(keys):
    compose = Window(("thunderbird",), 0, 0, 700, 600, "0x4", "Write: (no subject)")
    with pytest.raises(ValueError, match="place to write.*act step by step"):
        pointed_at(Desks.of(compose), (50, 50), keys, RULES, Desks.of(compose))


def test_a_click_ends_when_its_window_becomes_a_place_to_write():
    desks = Desks(GAME)
    s, scope = stage(desks, [(20, 20, 60, 60, BLUE)], (50, 50))
    with s:
        alternate(s)
        s.start("reflex click like 50 50 fastest for 30s", scope)
        wait_for(lambda: len(s.hand.clicks) > 3, "never clicked")
        desks.set(dataclasses.replace(GAME, title="Reply — Mozilla Firefox"))
        assert s.running.wait(1)
        assert "write something" in s.running.report()["ended"]
        assert s.hand.count("mouse_down") == s.hand.count("mouse_up")


@pytest.mark.parametrize("seen", [None, Desks.of(MAIL), Desks.of(dataclasses.replace(GAME, id="0x9"))])
def test_an_order_is_refused_when_the_window_there_is_not_the_one_in_the_frame_the_model_saw(seen):
    with pytest.raises(ValueError, match="not the one you saw"):
        pointed_at(Desks.of(GAME), (50, 50), False, RULES, seen)


def test_a_menu_that_takes_the_keyboard_gets_no_keys():
    desks = Desks(GAME)
    s, scope = stage(desks, [(20, 20, 60, 60, GREY)], (50, 50), keys=True)
    with s:
        keys_board(s)
        s.start("reflex press up when settles in 0 0 640 400 for 30s", scope)
        wait_for(lambda: s.hand.count("key_down") > 1, "never pressed")
        desks.now = dataclasses.replace(desks.now, keys_to_layer=True)
        assert s.running.wait(2) and "menu" in s.running.report()["ended"]


def test_a_key_that_the_gate_would_ask_about_is_refused_at_screen_rate():
    from do_it.act.events import OSEvent

    scope = pointed_at(Desks.of(GAME), (50, 50), True, RULES, Desks.of(GAME))
    assert scope(OSEvent("key_down", key="q"), None, [], Desks.of(GAME)) is None
    assert "quit" in scope(OSEvent("key_down", key="q"), None, ["control"], Desks.of(GAME))


def test_both_compositors_say_which_window_is_which():
    client = {"address": "0x55", "title": "2048", "class": "firefox", "initialClass": "firefox", "at": [0, 0],
              "size": [100, 100], "workspace": {"name": "1"}}
    monitor = {"activeWorkspace": {"name": "1"}}
    desk = build_desk(client, [monitor], [client], [])
    assert desk.focus == desk.windows[0] == Window(("firefox", "firefox"), 0, 0, 100, 100, "0x55", "2048")
    assert build_desk({}, [monitor], [client], []).focus is None
    kwin = parse_report('{"active": ["firefox", "", "{7}", "2048"], "wins": [["firefox", "", 0, 0, 100, 100, "{7}", "2048"]]}')
    assert kwin.focus.id == kwin.windows[0].id == "{7}" and kwin.focus.title == "2048"


@pytest.mark.parametrize("title", ["Checkout - Shoply — Mozilla Firefox", "Home / X — Mozilla Firefox",
                                   "Inbox - Gmail — Mozilla Firefox", "general - Acme - Slack — Mozilla Firefox"])
def test_an_order_is_refused_in_every_window_kind_the_gate_judges(title):
    window = dataclasses.replace(GAME, title=title)
    with pytest.raises(ValueError, match="place to write something"):
        pointed_at(Desks.of(window), (50, 50), False, RULES, Desks.of(window))


@pytest.mark.parametrize("title", ["Signal processing - Wikipedia — Mozilla Firefox", "HTML element — Mozilla Firefox"])
def test_an_order_is_not_refused_in_a_window_that_only_has_a_chat_word_in_its_title(title):
    window = dataclasses.replace(GAME, title=title)
    pointed_at(Desks.of(window), (50, 50), False, RULES, Desks.of(window))


CLICK_ON = [Command("click", {"x": 0, "y": 0, "button": "left", "count": 1, "target": "Send"}, "reflex")]


@pytest.mark.parametrize("label, what", [("Send", "Send this"), ("Delete all", "Delete this"), ("Pay now", "Pay for this"),
                                          ("Post reply", "Post this")])
def test_an_order_whose_label_sends_deletes_pays_or_posts_is_refused_not_asked(label, what):
    act = [Command("click", {"x": 0, "y": 0, "button": "left", "count": 1, "target": label}, "reflex")]
    with pytest.raises(ValueError, match=rf"{what}\?.*never repeats that.*step by step"):
        pointed_at(Desks.of(GAME), (50, 50), False, RULES, Desks.of(GAME), act)


def test_an_order_whose_label_is_harmless_or_missing_starts():
    for target in ("the red star", "Share screen", None):
        args = {"x": 0, "y": 0, "button": "left", "count": 1, **({"target": target} if target else {})}
        pointed_at(Desks.of(GAME), (50, 50), False, RULES, Desks.of(GAME), [Command("click", args, "reflex")])


def test_an_order_is_refused_even_when_the_window_cannot_be_named():
    with pytest.raises(ValueError, match="never repeats that"):
        pointed_at(None, (50, 50), False, RULES, None, CLICK_ON)
