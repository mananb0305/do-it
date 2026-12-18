"""Exact spoken commands run at once, with no model turn: the matcher (pure), the act lines it plans from the desk, and
the runner that sends them down the model's own act path (grammar, safeguard, input port, stops) and tells the model
afterwards. Everything is faked: no claude, no Hyprland, no real input."""
import concurrent.futures
import sys
import time

import pytest

from do_it.act.mapping import Mapping
from do_it.commands import Command as Line
from do_it.commands import parse_line
from do_it.config import Config
from do_it.linux.app import fastpath
from do_it.linux.app.brains import ClaudeRunner, Host
from do_it.linux.app.fastpath import Command, Desk, again, chord, failure, match, plan, recap
from do_it.linux.launch import Entry
from test_app_brains import Events, FakeClaude, StubHost, desktop, escape_twice, wait_for  # noqa: F401

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the app is Linux only")


# ------------------------------------------------------------------ matcher

POSITIVE = {
    "scroll down": Command("scroll", "down"),
    "Scroll down.": Command("scroll", "down"),
    "scroll up": Command("scroll", "up"),
    "Scroll down, please.": Command("scroll", "down"),
    "please scroll up": Command("scroll", "up"),
    "scroll down a little": Command("scroll", "down", "little"),
    "scroll up a bit": Command("scroll", "up", "little"),
    "scroll down a little bit more": Command("scroll", "down", "little"),
    "Scroll down a lot!": Command("scroll", "down", "lot"),
    "scroll down more": Command("scroll", "down"),
    "neeche scroll karo": Command("scroll", "down"),
    "scroll upar": Command("scroll", "up"),
    "a bit more": Command("again", size="little"),
    "a little more": Command("again", size="little"),
    "more": Command("again"),
    "keep scrolling": Command("again"),
    "a lot more": Command("again", size="lot"),
    "press enter": Command("press", "enter"),
    "Press Enter.": Command("press", "enter"),
    "press escape": Command("press", "escape"),
    "press esc": Command("press", "escape"),
    "press the enter key": Command("press", "enter"),
    "hit tab": Command("press", "tab"),
    "press up arrow": Command("press", "up"),
    "press page down": Command("press", "pagedown"),
    "press ctrl t": Command("press", "ctrl+t"),
    "ctrl t": Command("press", "ctrl+t"),
    "Ctrl+T": Command("press", "ctrl+t"),
    "control-shift-t": Command("press", "ctrl+shift+t"),
    "alt tab": Command("press", "alt+tab"),
    "go to workspace 3": Command("workspace", "3"),
    "switch to workspace three": Command("workspace", "3"),
    "workspace 10": Command("workspace", "10"),
    "close this window": Command("close_window"),
    "close window": Command("close_window"),
    "fullscreen": Command("fullscreen"),
    "full-screen": Command("fullscreen"),
    "go full screen": Command("fullscreen"),
    "open firefox": Command("open", "firefox"),
    "Open Google Chrome.": Command("open", "google chrome"),
    "switch to firefox": Command("focus", "firefox"),
    "undo": Command("press", "ctrl+z", done="Undone"),
    "copy": Command("press", "ctrl+c", done="Copied"),
    "paste": Command("press", "ctrl+v", done="Pasted"),
    "select all": Command("press", "ctrl+a", done="Selected all"),
    "next tab": Command("press", "ctrl+tab", done="Next tab"),
    "go to the previous tab": Command("press", "ctrl+shift+tab", done="Previous tab"),
    "new tab": Command("press", "ctrl+t", done="Opened a new tab"),
    "open a new tab": Command("press", "ctrl+t", done="Opened a new tab"),
    "close tab": Command("press", "ctrl+w", done="Closed the tab"),
}

NEGATIVE = [
    # questions
    "can you scroll down?", "scroll down?", "what is on this page?", "should I press enter?", "is firefox open?",
    # negations
    "don't scroll down", "do not press enter", "don't close this window", "never mind", "not that one",
    # corrections
    "no, scroll up", "no scroll up", "no, the other one", "actually scroll down", "wait, press escape", "no no undo",
    # extra words
    "scroll down to the comments", "scroll down until you see the price", "scroll down and click reply",
    "okay scroll down", "now scroll back up", "scroll down twice", "press enter twice", "press enter and then tab",
    "go to workspace 3 and open firefox", "close this window and the other one", "open firefox and search for cats",
    "open firefox in a new window", "select all the text in the box", "copy this link", "paste it here",
    "undo that", "undo the last change", "close all tabs", "go to the last tab", "new window",
    # needs the screen
    "click that", "press the send button", "press it", "scroll that list down",
    "open the email from Asha", "open the downloads folder", "open my files", "open this", "open it",
    "switch to the other one", "switch to that window", "open the link", "close that",
    # ambiguous or unknown
    "scroll", "open", "press", "workspace", "workspace 11", "go to workspace zero", "move to workspace 3",
    "enter", "escape", "tab", "control panel", "ctrl", "t ctrl", "press ctrl shift", "press t ctrl",
    "press banana", "press ctrl banana", "type hello", "click", "stop", "cancel", "hello", "thanks", "",
    "   ", "...", "full screen the video", "exit full screen", "make it bigger", "go back",
    "what time is it", "write to Jev", "reflex click like 70 70 for 60s",
]


@pytest.mark.parametrize("said,command", POSITIVE.items(), ids=list(POSITIVE))
def test_exact_commands_are_matched(said, command):
    assert match(said) == command


@pytest.mark.parametrize("said", NEGATIVE)
def test_anything_more_than_an_exact_command_goes_to_the_model(said):
    assert match(said) is None


def test_chords_are_said_modifiers_first_and_only_with_keys_the_grammar_knows():
    assert chord("ctrl shift t") == "ctrl+shift+t"
    assert chord("super 1") == "super+1"
    assert chord("command t") == "super+t"
    assert chord("alt f4") == "alt+f4"
    assert chord("space bar") == "space"
    assert chord("super") == "super"  # a lone key, said after "press": the launcher on many desks
    for bad in ("t ctrl", "ctrl shift", "ctrl ctrl t", "ctrl a b", "hyper t", "ctrl shift alt super t", ""):
        assert chord(bad) is None, bad


def test_a_bit_more_repeats_a_scroll_made_a_moment_ago_and_nothing_else():
    down = Command("scroll", "down", "lot")
    assert again(Command("again", size="little"), (down, 100.0), 110.0) == Command("scroll", "down", "little")
    assert again(Command("again"), (down, 100.0), 110.0) == down  # "more": the same again
    assert again(Command("again"), (down, 100.0), 100.0 + fastpath.AGAIN_S + 1) is None  # too long ago: the model
    assert again(Command("again"), None, 5.0) is None
    assert again(Command("press", "enter"), None, 5.0) == Command("press", "enter")


# ------------------------------------------------------------------ the desk

SCREEN = Mapping(1280, 720, 0, 0, 1920, 1080)  # a 1920x1080 display seen as 1280x720
FIREFOX = {"address": "0xa", "class": "firefox", "at": [0, 30], "size": [960, 1050]}
KITTY = {"address": "0xb", "class": "kitty", "at": [960, 30], "size": [960, 1050]}
BINDS = [  # as j/binds gives them on this desk
    {"modmask": 64, "key": "C", "description": "Close window"},
    {"modmask": 64, "key": "F", "description": "Toggle fullscreen"},
    {"modmask": 64, "key": "3", "description": "Workspace 3"},
    {"modmask": 64, "key": "0", "description": "Workspace 10"},
    {"modmask": 65, "key": "3", "description": "Move window to workspace 3"},
    {"modmask": 64, "key": "mouse_down", "description": "Next workspace (scroll)"},
    {"modmask": 0, "key": "Print", "description": "Region screenshot"},
    {"modmask": 65, "key": "S", "description": "Region screenshot"},
]


def entry(id, name, wm_class="", categories=(), terminal=False):
    return Entry(id, name, "", id.rsplit(".", 1)[-1], wm_class, tuple(categories), terminal)


APPS = (entry("org.mozilla.firefox", "Firefox", "firefox"), entry("chromium", "Chromium", "chromium"),
        entry("google-chrome", "Google Chrome", "google-chrome"), entry("kitty", "kitty", "kitty", ("TerminalEmulator",)))


def lines(cmd, desk=Desk(active=FIREFOX), mapping=SCREEN):
    p = plan(cmd, desk, mapping)
    return p and p.lines


def test_a_scroll_lands_under_the_pointer_when_it_is_over_the_window_in_front_else_in_its_middle():
    over = Desk(active=FIREFOX, cursor=(300.0, 600.0))
    assert lines(Command("scroll", "down"), over) == ("scroll 200 400 0 240",)
    elsewhere = Desk(active=FIREFOX, cursor=(1500.0, 600.0))
    assert lines(Command("scroll", "down"), elsewhere) == ("scroll 320 370 0 240",)  # the middle of (0,30 960x1050)
    assert lines(Command("scroll", "up", "little"), over) == ("scroll 200 400 0 -120",)
    assert lines(Command("scroll", "down", "lot"), over) == ("scroll 200 400 0 600",)
    assert plan(Command("scroll", "down"), over, SCREEN).done == "Scrolled down"
    assert plan(Command("scroll", "up", "little"), over, SCREEN).done == "Scrolled up a little"


def test_a_scroll_with_no_window_in_front_or_one_on_another_screen_or_no_screen_goes_to_the_model():
    assert lines(Command("scroll", "down"), Desk(active=None)) is None
    assert lines(Command("scroll", "down"), Desk(active={})) is None
    other = {**FIREFOX, "at": [1920, 0]}
    assert lines(Command("scroll", "down"), Desk(active=other, cursor=(2000.0, 10.0))) is None
    assert lines(Command("scroll", "down"), Desk(active=FIREFOX), mapping=None) is None


def test_desk_commands_press_the_keys_the_desk_binds_and_go_to_the_model_without_one():
    desk = Desk(active=FIREFOX, binds=tuple(BINDS))
    assert lines(Command("workspace", "3"), desk) == ("press super+3",)
    assert lines(Command("workspace", "10"), desk) == ("press super+0",)
    assert lines(Command("close_window"), desk) == ("press super+c",)
    assert lines(Command("fullscreen"), desk) == ("press super+f",)
    assert plan(Command("workspace", "3"), desk, SCREEN).done == "On workspace 3"
    assert lines(Command("workspace", "4"), desk) is None  # no such bind
    assert lines(Command("close_window"), Desk(active=FIREFOX)) is None  # no binds known


def test_a_description_bound_to_two_different_keys_is_not_guessed_between():
    twice = (*BINDS, {"modmask": 64, "key": "Q", "description": "Close window"})
    assert lines(Command("close_window"), Desk(active=FIREFOX, binds=twice)) is None


def test_shortcuts_said_by_name_are_not_pressed_in_a_terminal_but_a_key_said_as_a_key_is():
    assert lines(Command("press", "ctrl+c", done="Copied")) == ("press ctrl+c",)
    assert plan(Command("press", "ctrl+c", done="Copied"), Desk(active=FIREFOX), SCREEN).done == "Copied"
    assert lines(Command("press", "ctrl+c", done="Copied"), Desk(active=KITTY)) is None  # ctrl+c ends a program there
    assert lines(Command("press", "ctrl+w", done="Closed the tab"), Desk(active=KITTY)) is None
    assert lines(Command("press", "ctrl+z", done="Undone"), Desk(active={**KITTY, "class": "org.kde.konsole"})) is None
    assert lines(Command("press", "ctrl+c"), Desk(active=KITTY)) == ("press ctrl+c",)
    assert plan(Command("press", "enter"), Desk(active=FIREFOX), SCREEN).done == "Pressed enter"


def test_open_and_switch_to_take_only_an_app_of_this_desk_by_its_own_name():
    desk = Desk(active=FIREFOX, entries=APPS, clients=({"class": "firefox", "title": "Home", "address": "0xa",
                                                        "workspace": {"name": "1"}},))
    assert lines(Command("open", "firefox"), desk) == ('open "org.mozilla.firefox"',)
    assert plan(Command("open", "firefox"), desk, SCREEN).done == "Opened Firefox"
    assert lines(Command("open", "google chrome"), desk) == ('open "google-chrome"',)
    assert lines(Command("focus", "firefox"), desk) == ('focus "firefox"',)
    assert plan(Command("focus", "firefox"), desk, SCREEN).done == "Switched to Firefox"
    assert lines(Command("open", "firefx"), desk) is None  # a close spelling: the model decides what was meant
    assert lines(Command("open", "fire"), desk) is None  # part of a name
    assert lines(Command("open", "photoshop"), desk) is None  # not installed
    assert lines(Command("focus", "chromium"), desk) is None  # installed but not open: the model may open it


def test_every_planned_line_is_one_the_act_grammar_takes():
    desk = Desk(active=FIREFOX, cursor=(300.0, 600.0), binds=tuple(BINDS), entries=APPS,
                clients=({"class": "firefox", "title": "Home", "address": "0xa", "workspace": {"name": "1"}},))
    planned = 0
    for said in POSITIVE:
        cmd = again(match(said), (Command("scroll", "down"), time.monotonic()), time.monotonic())
        if p := plan(cmd, desk, SCREEN):
            planned += 1
            for line in p.lines:
                assert isinstance(parse_line(line, width=1280, height=720), Line), (said, line)
    assert planned >= len(POSITIVE) - 2  # all but the ones this desk has no bind or app for


def test_a_result_that_is_not_ok_says_why_and_the_model_hears_what_happened():
    assert failure(["press ctrl+t"], ["press ctrl+t (ok)"]) == ""
    assert failure(['open "x"'], ['open "x" (ok: started X (x); its window: x "X" on 1)']) == ""
    assert failure(["press super+c"], ["press super+c (denied: a system key)"]) == "denied: a system key"
    assert failure(["press super+c"], []) == "it did not run"
    told = recap("scroll down", ("scroll 200 400 0 240",), ["scroll 200 400 0 240 (ok)"], "")
    assert '"scroll down"' in told and "scroll 200 400 0 240 (ok)" in told and "without asking you" in told
    assert "did not work: denied" in recap("close window", ("press super+c",), [], "denied")


# ------------------------------------------------------------------ the runner


class ActHost(StubHost):
    """A host with a screen whose acts all go well, unless `answer` says otherwise."""

    def __init__(self):
        super().__init__(screen={"jpeg": "AAAA", "seq": 1})
        self.acts = []
        self.answer = lambda lines: [f"{line} (ok)" for line in lines]
        self.hold = None  # a threading.Event the act waits on

    def post(self, op, **args):
        if op != "act":
            return super().post(op, **args)
        self.calls.append(op)
        self.acts.append(args["lines"])
        done = concurrent.futures.Future()
        if self.hold is not None:
            self.hold.wait(5)
        done.set_result(self.answer(args["lines"]))
        return done


def fast(host, **kw):
    runner = ClaudeRunner(host, Events(), quick=True, **kw)
    runner.look = lambda host, cmd: plan(cmd, Desk(active=FIREFOX, cursor=(300.0, 600.0), binds=tuple(BINDS)), SCREEN)
    return runner


def settled(runner, kind="done"):
    wait_for(lambda: not runner.busy and any(k == kind for k, _ in runner.emit), f"no {kind}: {list(runner.emit)}")


@pytest.fixture
def claude(tmp_path, monkeypatch):
    return FakeClaude(tmp_path, monkeypatch)


def test_an_exact_command_acts_at_once_and_never_reaches_the_model(claude):
    host = ActHost()
    runner = fast(host)
    runner.start("scroll down", time.monotonic())
    settled(runner)
    assert host.acts == [["scroll 200 400 0 240"]]
    assert host.tasks == ["new", "end"]  # one request, opened and closed as the model's are
    assert [e for e in runner.emit if e[0] != "step"] == [("status", "Acting"), ("done", "Scrolled down")]
    assert ("step", "Scrolled") in runner.emit
    assert claude.runs() == [] and runner.proc is None  # no claude was even started


def test_with_the_fast_path_off_or_words_that_are_not_exact_the_model_gets_them(claude):
    host = ActHost()
    off = ClaudeRunner(host, Events())  # quick is off unless the app turns it on
    off.start("scroll down")
    wait_for(lambda: claude.requests() == ["scroll down"], f"{claude.requests()}")
    off.close()
    runner = fast(host)
    runner.start("scroll down to the comments")
    wait_for(lambda: claude.requests()[-1:] == ["scroll down to the comments"], f"{claude.requests()}")
    assert host.acts == []
    runner.close()


def test_with_no_screen_to_act_on_the_model_gets_the_words(claude):
    host = ActHost()
    host.screen = None
    runner = fast(host)
    runner.start("scroll down")
    wait_for(lambda: claude.requests() == ["scroll down"], f"{claude.requests()}")
    assert host.acts == []
    runner.close()


def test_words_the_desk_cannot_settle_go_to_the_model_before_anything_said_after_them(claude):
    host = ActHost()
    runner = fast(host)
    runner.look = lambda host, cmd: None  # say, firefox is not installed
    runner.start("open firefox")
    wait_for(lambda: claude.requests() == ["open firefox"], f"{claude.requests()}")
    assert host.acts == []
    runner.close()


def test_the_next_request_tells_the_model_what_ran_without_it(claude):
    host = ActHost()
    runner = fast(host)
    runner.start("scroll down")
    settled(runner)
    runner.start("now scroll back up")
    wait_for(lambda: claude.requests(), "claude got nothing")
    (told,) = claude.requests()
    assert told.endswith("now scroll back up")
    assert 'the user said "scroll down"' in told and "scroll 200 400 0 240 (ok)" in told
    runner.close()


def test_an_act_the_safeguard_refuses_is_an_error_and_the_model_hears_it_too(claude):
    host = ActHost()
    host.answer = lambda lines: [f"{lines[0]} (denied: a system key the user did not ask for)"]
    runner = fast(host)
    runner.start("close this window")
    settled(runner, "error")
    (error,) = [t for k, t in runner.emit if k == "error"]
    assert error == '"close this window" did not work: denied: a system key the user did not ask for'
    assert not any(k == "done" for k, _ in runner.emit)
    runner.start("why not")
    wait_for(lambda: claude.requests(), "claude got nothing")
    assert "denied: a system key" in claude.requests()[0]
    runner.close()


def test_an_act_the_session_refuses_outright_is_an_error(claude):
    host = ActHost()

    def refuse(lines):
        raise ValueError("refused: stopped by Esc twice")

    host.answer = refuse
    runner = fast(host)
    runner.start("press enter")
    settled(runner, "error")
    assert [t for k, t in runner.emit if k == "error"] == ['"press enter" did not work: refused: stopped by Esc twice']
    assert host.tasks == ["new", "end"]


def test_words_said_while_an_exact_command_runs_wait_for_it(claude):
    import threading

    host = ActHost()
    host.hold = threading.Event()
    runner = fast(host)
    runner.start("open a new tab")
    wait_for(lambda: host.acts, "never acted")
    assert runner.busy
    runner.start("scroll down")
    assert host.acts == [["press ctrl+t"]]
    host.hold.set()
    wait_for(lambda: len(host.acts) == 2 and not runner.busy, f"{host.acts}")
    assert host.acts[1] == ["scroll 200 400 0 240"] and claude.runs() == []


def test_a_stop_while_an_exact_command_runs_drops_its_done_and_what_was_said_meanwhile(claude):
    import threading

    host = ActHost()
    host.hold = threading.Event()
    runner = fast(host)
    runner.start("scroll down")
    wait_for(lambda: host.acts, "never acted")
    runner.start("press enter")
    runner.stop()
    assert "stop" in host.calls  # the act still running is cancelled, as for the model's
    host.hold.set()
    wait_for(lambda: not runner.busy and runner.emit[-1] == ("status", "Idle"), f"{list(runner.emit)}")
    assert not any(k == "done" for k, _ in runner.emit) and host.acts == [["scroll 200 400 0 240"]]


def test_a_bit_more_repeats_the_last_scroll_and_on_its_own_goes_to_the_model(claude):
    host = ActHost()
    runner = fast(host)
    runner.start("a bit more")
    wait_for(lambda: claude.requests() == ["a bit more"], f"{claude.requests()}")
    assert host.acts == []
    runner.close()
    runner = fast(host)
    runner.start("scroll up a lot")
    settled(runner)
    runner.emit.clear()
    runner.start("a bit more")
    settled(runner)
    assert host.acts[-1] == ["scroll 200 400 0 -120"] and runner.emit[-1] == ("done", "Scrolled up a little")


def test_the_app_turns_the_fast_path_on_from_its_settings(monkeypatch, tmp_path):
    from do_it.linux.app.state import Settings

    assert Settings().quick_commands is True
    path = tmp_path / "app.json"
    path.write_text('{"quick_commands": false}')
    assert Settings.load(path).quick_commands is False


# ------------------------------------------------------------------ the real act path


@pytest.fixture
def gate_lines(monkeypatch):
    """Every batch that reaches the safeguard's gate."""
    from do_it.safety.safeguard import Gate

    seen, batch = [], Gate.batch

    async def spy(self, pairs):
        seen.append([cmd.raw for cmd, _ in pairs])
        return await batch(self, pairs)

    monkeypatch.setattr(Gate, "batch", spy)
    return seen


def real_runner(host):
    runner = ClaudeRunner(host, Events(), quick=True)
    # The fake desktop is one 128x96 display; the window in front fills it and the pointer is over it.
    window = {"address": "0x1", "class": "firefox", "at": [0, 0], "size": [128, 96]}
    runner.look = lambda host, cmd: plan(cmd, Desk(active=window, cursor=(64.0, 48.0)),
                                         Mapping.for_frame(host.session.ring.newest()))
    return runner


@linux_only
def test_an_exact_command_goes_through_the_safeguard_to_the_input_port(claude, desktop, gate_lines):
    starts, hand, user = desktop
    host = Host(Config(provider="fake", decider="fake"))
    try:
        host.call("observe")
        runner = real_runner(host)
        runner.start("scroll down", time.monotonic())
        settled(runner)
        assert gate_lines == [["scroll 64 48 0 240"]]
        assert [e.kind for e in hand.posted if e.kind != "sleep"][-1] == "scroll"
        assert claude.runs() == []
    finally:
        host.close()


@linux_only
def test_after_esc_twice_an_exact_command_is_refused_like_any_act(claude, desktop):
    starts, hand, user = desktop
    host = Host(Config(provider="fake", decider="fake"))
    try:
        host.call("observe")
        escape_twice(host)
        runner = real_runner(host)
        runner.start("press enter", time.monotonic() - 5)  # said before the stop
        settled(runner, "error")
        assert "Esc twice" in [t for k, t in runner.emit if k == "error"][0]
        assert hand.posted == [] and claude.runs() == []
    finally:
        host.close()


# ------------------------------------------------------------------ KDE Plasma (kglobalaccel + look)


KDE_BINDS = [
    {"modmask": 8, "key": "f4", "description": "Window Close", "component": "kwin",
     "non_consuming": False, "mouse": False, "submap": ""},
    {"modmask": 64, "key": "f11", "description": "Window Fullscreen", "component": "kwin",
     "non_consuming": False, "mouse": False, "submap": ""},
    {"modmask": 4, "key": "f3", "description": "Switch to Desktop 3", "component": "kwin",
     "non_consuming": False, "mouse": False, "submap": ""},
]


def test_kde_kglobalaccel_binds_are_planned():
    desk = Desk(active=FIREFOX, binds=tuple(KDE_BINDS))
    assert lines(Command("workspace", "3"), desk) == ("press ctrl+f3",)
    assert lines(Command("close_window"), desk) == ("press alt+f4",)
    assert lines(Command("fullscreen"), desk) == ("press super+f11",)
    assert lines(Command("workspace", "4"), desk) is None


def test_fastpath_look_reads_kwin_on_kde(monkeypatch):
    from types import SimpleNamespace

    from do_it.capture.ring import FrameRing
    from do_it.types import DisplayGeometry, Frame

    ring = FrameRing(4)
    ring.push(Frame(b"", 1280, 720, 1.0, display=DisplayGeometry(1, 0, 0, 1920, 1080, 1)), seq=1)
    host = SimpleNamespace(session=SimpleNamespace(ring=ring, controls=None, numbered=(0.0, ())))

    win = {"address": "{ea23b062-1234-5678-9abc-def012345678}", "class": "firefox", "at": [0, 30], "size": [960, 1050],
           "mapped": True, "focusHistoryID": 0, "workspace": {"name": "1"}}
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.keybinds", lambda: KDE_BINDS)
    monkeypatch.setattr("do_it.linux.kwin.active_window", lambda: win)
    monkeypatch.setattr("do_it.linux.kwin.cursor_at", lambda: (300.0, 600.0))
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [win])
    monkeypatch.setattr("do_it.linux.launch.read_entries", lambda: list(APPS))

    assert fastpath.look(host, Command("workspace", "3")).lines == ("press ctrl+f3",)
    assert fastpath.look(host, Command("close_window")).lines == ("press alt+f4",)
    assert fastpath.look(host, Command("fullscreen")).lines == ("press super+f11",)
    assert fastpath.look(host, Command("scroll", "down")).lines == ("scroll 200 400 0 240",)
    assert fastpath.look(host, Command("focus", "firefox")).lines == ('focus "firefox"',)
    assert fastpath.look(host, Command("open", "firefox")).lines == ('open "org.mozilla.firefox"',)
    assert fastpath.look(host, Command("url", "https://example.com")).lines == ('open "https://example.com"',)

    monkeypatch.setattr("do_it.linux.desktop", lambda: "")
    assert fastpath.look(host, Command("close_window")) is None
