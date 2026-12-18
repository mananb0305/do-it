"""Exact labels with no model: "click Downloads", "could you click Save?", "click Title then type 'x' then click Star" run
at once when each name is exactly one control of the window in front; anything else goes to the model unchanged. And
"go to example.com" opens the page in the browser in use. The matcher is pure; the plan reads a scan of the controls;
the runner sends the lines down the model's own act path, here a real session on a fake screen."""
import asyncio
import statistics
import threading
import time

import pytest
from test_app_brains import Events, FakeClaude, StubHost, wait_for  # noqa: F401
from test_atspi_wire import Presser
from test_named_click import PLAY, Controls
from test_reflex_session import Rig
from test_server import linux_only

from do_it.linux.app import fastpath
from do_it.linux.app.brains import ClaudeRunner
from do_it.linux.app.fastpath import Command, Desk, match, plan
from do_it.linux.atspi import Control, Scan


def click(*names):
    return ("click", tuple(names))


# ------------------------------------------------------------------ matcher

LABELS = {
    "click Downloads": (click("Downloads"),),
    "Click Downloads.": (click("Downloads"),),
    "click on Save": (click("Save"),),
    "could you click Save?": (click("Save"),),
    "Can you please click the Star button?": (click("the Star button", "Star button", "Star"),),
    "please tap Send": (click("Send"),),
    'click "Add to favorites"': (click("Add to favorites"),),
    "click Title then type 'x' then click Star": (click("Title"), ("type", "x"), click("Star")),
    "Click title. Then type hello world. Then click star.": (click("title."), ("type", "hello world"), click("star")),
    "click Search, then type cats and then press enter": (click("Search"), ("type", "cats"), ("press", "enter")),
}
NOT_LABELS = ["click that", "click it", "click this one", "click save?", "don't click save", "do not click Send",
              "no, click Cancel", "actually click Save", "click", "type hello", "click Save then", "then click Save",
              "click Save then dance", "scroll down and click reply", "press the send button",
              "click a then click b then click c then click d then click e then click f then click g",
              "type 'x' then press enter"]


@pytest.mark.parametrize("said,steps", LABELS.items(), ids=list(LABELS))
def test_clicks_by_name_and_their_chains_are_matched(said, steps):
    assert match(said) == Command("labels", steps=steps)


@pytest.mark.parametrize("said", NOT_LABELS)
def test_questions_negations_corrections_pronouns_and_loose_chains_go_to_the_model(said):
    assert match(said) is None


@pytest.mark.parametrize("said,link", [
    ("go to example.com", "https://example.com"),
    ("Go to Example.com/Path?q=1.", "https://example.com/Path?q=1"),
    ("open https://example.com/A", "https://example.com/A"),
    ("open www.notes.md", "https://www.notes.md"),
    ("visit github.io", "https://github.io"),
    ("please take me to news.ycombinator.com", "https://news.ycombinator.com"),
    ("go to http://localhost.dev:8080/x", "http://localhost.dev:8080/x"),
])
def test_a_page_said_by_its_address_is_matched(said, link):
    assert match(said) == Command("url", link)


@pytest.mark.parametrize("said", ["open notes.md", "open main.py", "go to the last tab", "go to example", "open the link",
                                  "go to example.com and sign in", "go to ftp://example.com", "go to file:///etc"])
def test_files_and_anything_more_than_an_address_are_not_pages(said):
    assert (match(said) or Command("")).kind != "url"


# ------------------------------------------------------------------ the plan

def scan(*names, complete=True):
    return Scan(tuple(Control("button", n, (i * 50.0, 0.0, 40.0, 20.0)) for i, n in enumerate(names)), complete)


WINDOW = scan("Downloads", "Title", "Star", "Save", "Close", "Close", "Send")


def planned(said, controls=WINDOW):
    return plan(match(said), Desk(controls=controls), None)


def test_a_unique_name_plans_a_click_by_name_and_the_chain_in_order():
    assert planned("click downloads").lines == ('click @"Downloads"',)
    assert planned("click downloads").done == "Clicked Downloads"
    p = planned("click Title then type 'x' then click Star then press enter")
    assert p.lines == ('click @"Title"', 'type "x"', 'click @"Star"', "press enter")
    assert p.done == "Clicked Title, typed, clicked Star, pressed enter"


def test_the_most_literal_way_of_saying_a_name_that_names_a_control_decides():
    assert planned("click the Star button").lines == ('click @"Star"',)
    both = scan("Star button", "Star")
    assert plan(match("click the Star button"), Desk(controls=both), None).lines == ('click @"Star button"',)


@pytest.mark.parametrize("said", ["click Close", "click Open", "click Title then click Close", "click Title then click Missing"])
def test_an_ambiguous_or_unknown_name_anywhere_in_the_chain_plans_nothing(said):
    assert planned(said) is None


def test_no_controls_or_a_window_not_fully_read_plans_nothing():
    assert planned("click Save", None) is None
    assert planned("click Save", scan("Save", complete=False)) is None
    assert planned("click Save", Scan(why="the window in front is a protected app", complete=True)) is None


def test_a_page_opens_only_when_a_browser_window_is_open():
    cmd = match("go to example.com")
    firefox = {"class": "firefox", "mapped": True, "focusHistoryID": 1}
    assert plan(cmd, Desk(clients=(firefox,)), None).lines == ('open "https://example.com"',)
    assert plan(cmd, Desk(clients=({"class": "kwrite", "focusHistoryID": 0},)), None) is None


# ------------------------------------------------------------------ end to end, through a real session

class SessionHost(StubHost):
    """The app's Host, cut down: a real session on the rig's fake screen, on its own loop thread."""

    def __init__(self):
        super().__init__()
        async def make():
            return Rig(app=True)

        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.rig = asyncio.run_coroutine_threadsafe(make(), self.loop).result(5)  # made on its loop's thread
        self.session, self.cfg = self.rig.session, self.rig.session.cfg

    def post(self, op, **args):
        if op not in ("act", "numbers"):
            return super().post(op, **args)  # the model's own observe never comes: it is a fake
        return asyncio.run_coroutine_threadsafe(self.session.call(op, **args), self.loop)

    def screen_ready(self):
        return self.session.ring.newest() is not None

    def new_task(self, started=None, text=""):
        self.loop.call_soon_threadsafe(self.session.asked, time.monotonic() if started is None else started, text)

    def end_task(self):
        self.loop.call_soon_threadsafe(self.session.end_request)

    def warm_reviewer(self):
        pass

    def close(self):
        asyncio.run_coroutine_threadsafe(self.session.close(), self.loop).result(5)
        self.rig._stop.set()
        self.loop.call_soon_threadsafe(self.loop.stop)


@pytest.fixture
def claude(tmp_path, monkeypatch):
    return FakeClaude(tmp_path, monkeypatch)


@pytest.fixture
def host():
    h = SessionHost()
    wait_for(h.screen_ready, "no frame")
    yield h
    h.close()


def runner_on(host):
    r = ClaudeRunner(host, Events(), quick=True)
    r.look = lambda h, cmd: plan(cmd, Desk(controls=fastpath.scan(h)), None)
    return r


def settled(runner, kind):
    wait_for(lambda: not runner.busy and any(k == kind for k, _ in runner.emit), f"no {kind}: {list(runner.emit)}")


@linux_only
def test_click_by_name_runs_with_no_model_and_presses_the_control(claude, host):
    s = host.session
    s.press_at, s.controls = Presser(host.rig), Controls(PLAY, Control("button", "Twin", (300.0, 300.0, 30.0, 30.0)))
    runner = runner_on(host)
    runner.start("could you click play?", time.monotonic())
    settled(runner, "done")
    assert ("done", "Clicked Play") in runner.emit and host.rig.hits == 1
    assert s.press_at.calls[0][:2] == (105.8, 105.8)
    assert claude.runs() == [] and runner.proc is None
    runner.close()


@linux_only
def test_an_ambiguous_name_goes_to_the_model_unchanged(claude, host):
    s = host.session
    twin = Control("button", "Twin", (300.0, 300.0, 30.0, 30.0))
    s.press_at, s.controls = Presser(host.rig), Controls(PLAY, twin, twin)
    runner = runner_on(host)
    runner.start("click twin")
    wait_for(lambda: claude.requests() == ["click twin"], f"{claude.requests()}")
    assert s.press_at.calls == [] and host.rig.hand.posted == []
    runner.close()


@linux_only
def test_a_risky_name_takes_the_consequence_path_as_a_model_act_does(claude, host):
    s = host.session
    s.press_at, s.controls = Presser(host.rig), Controls(Control("button", "Send", PLAY.box))
    s.windows = lambda point: {"class": "thunderbird", "title": "Write: hello", "address": "0x9"}
    runner = runner_on(host)
    runner.start("click send")
    settled(runner, "error")
    (why,) = [v for k, v in runner.emit if k == "error"]
    from do_it.server.confirm import TEST_MODE

    assert f"denied: {TEST_MODE}" in why and s.press_at.calls == [] and host.rig.hits == 0
    runner.close()


@linux_only
def test_exact_label_end_to_end_time(claude, host, capsys):
    """From the words to the click answered, through match, plan, the act path and a fake press: printed, not judged."""
    s = host.session
    press, pressed = Presser(host.rig, hit=False), []
    s.press_at = lambda x, y, protected=(): pressed.append(time.perf_counter()) or press(x, y, protected)
    s.controls = Controls(PLAY)
    to_press, to_done = [], []
    for _ in range(15):
        runner = runner_on(host)
        t = time.perf_counter()
        runner.start("click Play", time.monotonic())
        settled(runner, "done")
        to_done.append((time.perf_counter() - t) * 1000)
        to_press.append((pressed[-1] - t) * 1000)
        runner.close()

    def p(xs):
        xs = sorted(xs)
        return f"median {statistics.median(xs):.1f} ms, p90 {xs[int(len(xs) * 0.9)]:.1f} ms"
    with capsys.disabled():
        print(f"\nexact label, words to press (fakes): {p(to_press)}; to done, after the effect watch: {p(to_done)}")


# ------------------------------------------------------------------ show numbers, then "click 7"

class Ink:
    """The overlay's stand-in: what was drawn, and for how long."""

    answers = False

    def __init__(self):
        self.drawn = []

    def apply(self, cmds, mapping, ttl_s=None):
        self.drawn.append(([(c.args["x"], c.args["y"], c.args["label"]) for c in cmds], ttl_s))


@pytest.mark.parametrize("said", ["show numbers", "Show the numbers.", "show me the controls", "number the buttons"])
def test_show_numbers_is_matched(said):
    assert match(said) == Command("numbers")
    assert plan(match(said), Desk(), None).op == "numbers"


def test_while_badges_show_click_n_is_the_nth_badge_by_its_name_and_after_it_is_a_name_again():
    calc = scan("7", "Save")
    numbered = (("Save", 0), ("Close", 2))
    assert plan(match("click 2"), Desk(controls=calc, numbered=numbered), None).lines == ('click @"Close"#2',)
    assert plan(match("click two"), Desk(controls=calc, numbered=numbered), None).lines == ('click @"Close"#2',)
    assert plan(match("click 3"), Desk(controls=calc, numbered=numbered), None) is None  # no badge 3: the model
    assert plan(match("click 7"), Desk(controls=calc), None).lines == ('click @"7"',)  # no badges: the button "7"


@linux_only
def test_show_numbers_draws_badges_for_nine_seconds_and_click_n_presses_that_control(claude, host, monkeypatch):
    s = host.session
    twin = Control("button", "Twin", (300.0, 300.0, 30.0, 30.0))
    s.press_at, s.controls, s.ink = Presser(host.rig), Controls(twin, PLAY, twin), Ink()
    runner = runner_on(host)
    runner.look = lambda h, cmd: plan(cmd, Desk(controls=fastpath.scan(h), numbered=fastpath.badges(h)), None)
    runner.start("show numbers", time.monotonic())
    settled(runner, "done")
    (marks, ttl), = s.ink.drawn
    assert ttl == 9.0 and [m[2] for m in marks] == ["1", "2", "3"] and marks[1][:2] == (42, 42)  # PLAY's corner
    assert s.numbered[1] == (("Twin", 1), ("Play", 0), ("Twin", 2))
    runner.emit.clear()
    s.ink = None  # the stand-in draws nothing the act path could look at
    runner.start("click 3", time.monotonic())
    settled(runner, "done")
    assert s.press_at.calls[-1][:2] == (315.8, 315.8) and ("done", "Clicked 3 (Twin)") in runner.emit
    monkeypatch.setattr(fastpath.time, "monotonic", lambda: s.numbered[0] + 9.5)
    assert fastpath.badges(host) == ()
    assert claude.runs() == []
    runner.close()
