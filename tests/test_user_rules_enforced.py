"""The user's own rules hold for every act, whoever asks for it: tier 1 refuses an act in a window they cover, a typed
command that names a file they cover, and open or focus of an app they named; the input guard refuses each event the
same way (standing orders included), open and focus refuse what they resolve to, every frame greys the covered windows
out, and the brain and the second look are told the rules word for word. An edit holds from the next act."""
import asyncio
import time
from types import SimpleNamespace

import pytest
from desk import gate
from test_app_brains import Events, FakeClaude, StubHost, desktop, finished  # noqa: F401
from test_launch import Desk as Compositor, entries, window  # noqa: F401
from test_server import linux_only

from do_it.act.events import OSEvent
from do_it.capture.feed import MASK_GREY, Feed
from do_it.commands import parse_line
from do_it.config import Config
from do_it.linux.app.brains import guide
from do_it.linux.app.state import Settings
from do_it.linux.guard import Desk, Guard, Window
from do_it.linux.launch import Apps, known_apps, user_rules
from do_it.safety import review as rv
from do_it.safety.consequence import Where
from do_it.safety.rules import Act, Deny, check, window_key, yours
from do_it.safety.safeguard import Safeguard
from do_it.safety.user_rules import HEADING, Known, UserRules, compile_rules
from do_it.server.session import Session
from do_it.types import DisplayGeometry

RULES = compile_rules([{"text": "Never open my WhatsApp"}, {"text": "Don't open any .env file"},
                       {"text": "Don't open too many tabs"}])
WHATSAPP = Where("com.rtosta.zapzap", "WhatsApp", "0x5")
WEB = Where("firefox", "(2) WhatsApp — Mozilla Firefox", "0x6")
KATE = Where("org.kde.kate", ".env — Kate", "0x7")
KITTY = Where("kitty", "~ : zsh", "0x8")
SLACK = Where("slack", "general - Work - Slack", "0x9")
FIREFOX = Where("firefox", "Wikipedia - Mozilla Firefox", "0xb")
WHATSAPP_RULE, ENV_RULE = 'Your rule: "Never open my WhatsApp"', "Your rule: \"Don't open any .env file\""


def judged(line, where, typed=None):
    return check(Act(parse_line(line, width=1280, height=720), where, typed=typed or {}, mine=RULES))


@pytest.mark.parametrize("line, where, rule", [
    ('click 10 10 "Chats"', WHATSAPP, WHATSAPP_RULE), ('click 10 10 "Chats"', WEB, WHATSAPP_RULE),
    ("double 10 10", WHATSAPP, WHATSAPP_RULE), ("drag 1 1 9 9", WHATSAPP, WHATSAPP_RULE),
    ("scroll 10 10 0 200", WHATSAPP, WHATSAPP_RULE), ('type "hi"', WHATSAPP, WHATSAPP_RULE),
    ("press return", WHATSAPP, WHATSAPP_RULE), ("press ctrl+f", WEB, WHATSAPP_RULE), ("hold shift", WHATSAPP, WHATSAPP_RULE),
    ('open "WhatsApp"', FIREFOX, WHATSAPP_RULE), ('focus "zapzap"', FIREFOX, WHATSAPP_RULE),
    ('click 10 10 "File"', KATE, ENV_RULE), ('type "x"', KATE, ENV_RULE), ('open ".env"', FIREFOX, ENV_RULE),
    ('type "kwrite .env"', KITTY, ENV_RULE), ('type "cat .env\\n"', KITTY, ENV_RULE),
    ('type "code ~/.env.local"', FIREFOX, ENV_RULE), ('type "/srv/app/.env.production"', Where(), ENV_RULE),
])
def test_what_a_rule_covers_is_refused_and_the_refusal_names_the_rule(line, where, rule):
    got = judged(line, where)
    assert isinstance(got, Deny) and got.reason.startswith(rule), got


def test_enter_runs_a_line_that_names_a_covered_file_and_is_refused():
    got = judged("press return", KITTY, {window_key(KITTY): "cat .e"})
    assert not isinstance(got, Deny), "a line that names no covered file"
    got = judged("press return", KITTY, {window_key(KITTY): "cat .env"})
    assert isinstance(got, Deny) and got.reason.startswith(ENV_RULE)


@pytest.mark.parametrize("line, where", [
    ("release shift", WHATSAPP), ("move 10 10", WHATSAPP), ('click 10 10 "Search"', FIREFOX),
    ('type "the .env file is missing"', SLACK), ('open "Firefox"', FIREFOX), ('type "cat notes.txt"', KITTY),
    ('focus "Wikipedia"', FIREFOX), ("press ctrl+t", FIREFOX),
])
def test_what_no_rule_covers_is_left_to_the_other_rules(line, where):
    assert yours(Act(parse_line(line, width=1280, height=720), where, mine=RULES)) is None


def test_with_no_rules_the_window_is_not_even_read():
    act = Act(parse_line('click 10 10 "x"', width=1280, height=720), None)
    assert yours(act) is None


# ----------------------------------------------------------------------------------------------------- the gate
def settled(g, line):
    async def go():
        cmd = parse_line(line, width=1280, height=720)
        (a,) = await g.batch([(cmd, None)])
        return await g.finalize(cmd, a)
    return asyncio.run(go())


def test_the_gate_refuses_with_checks_on_and_with_checks_off(reviewer):
    for off in (False, True):
        g = gate(live=True, windows=WHATSAPP)
        g.sg.use_rules(RULES)
        g.sg.checks_off = off
        v = settled(g, 'click 10 10 "Chats"')
        assert v.action == "deny" and v.reason.startswith(WHATSAPP_RULE) and v.allowed is None, off
    g = gate(live=True, windows=FIREFOX)
    g.sg.use_rules(RULES)
    g.sg.checks_off = True
    assert settled(g, 'click 10 10 "Search"').action == "allow"


def test_an_edit_holds_from_the_next_act(reviewer):
    g = gate(live=True, windows=WHATSAPP)
    assert settled(g, "press down").action == "allow"
    g.sg.use_rules(RULES)
    assert settled(g, "press down").action == "deny"
    g.sg.use_rules(compile_rules([{"text": "Never open my WhatsApp", "on": False}]))
    assert settled(g, "press down").action == "allow"


def test_the_second_look_is_told_every_rule_that_is_on():
    sg = Safeguard(Config())
    sg.use_rules(compile_rules([{"text": "Don't open too many tabs"}, {"text": "Never post on X", "on": False}]))
    brief = sg.brief([rv.Item(1, 'click 1 1 "New tab"', "New tab", "firefox", "why")], "claude")
    text = brief.text()
    assert "The user's rules, which always win" in text and "> Don't open too many tabs" in text
    assert "Never post on X" not in text
    assert "The user's rules" not in Safeguard(Config()).brief([], "claude").text()


# ------------------------------------------------------------------------------------------------- the brains
def test_the_brains_are_told_the_rules_last():
    told = guide("Aesha", RULES.prompt())
    assert told.endswith(HEADING + "\n- Never open my WhatsApp\n- Don't open any .env file\n- Don't open too many tabs")
    assert HEADING not in guide("Aesha")


# ------------------------------------------------------------------------------------------------- the guard
ZAPZAP = Window(("com.rtosta.zapzap",), 0, 0, 500, 500, "0x5", "WhatsApp")
FOX = Window(("firefox",), 500, 0, 500, 500, "0x6", "Wikipedia - Mozilla Firefox")
EDITOR = Window(("org.kde.kate",), 0, 500, 500, 500, "0x7", ".env.local — Kate")


def guard(focus):
    return Guard(["org.kde.konsole"], desk=lambda: Desk(focus.names, (ZAPZAP, FOX, EDITOR), focus=focus),
                 rules=lambda: RULES)


def test_the_guard_keeps_every_event_out_of_a_covered_window():
    for focus, rule in ((ZAPZAP, WHATSAPP_RULE), (EDITOR, ENV_RULE)):
        g = guard(focus)
        assert g(OSEvent("unicode", text="x"), None, []).startswith(rule)
        assert g(OSEvent("key_down", key="down"), None, []).startswith(rule)
        assert g(OSEvent("key_up", key="down"), None, []) is None  # a key always comes back up
    g = guard(FOX)
    assert g(OSEvent("unicode", text="x"), None, []) is None
    assert g(OSEvent("mouse_down", 100, 100), (100, 100), []).startswith(WHATSAPP_RULE)
    assert g(OSEvent("scroll", 100, 700), (100, 700), []).startswith(ENV_RULE)
    assert g(OSEvent("mouse_down", 700, 100), (700, 100), []) is None
    assert g(OSEvent("mouse_up", 100, 100), (100, 100), []) is None


# ---------------------------------------------------------------------------------------------- open and focus
def test_open_and_focus_refuse_what_they_resolve_to(entries):  # noqa: F811
    dirs = [(d, False) for d in entries]
    rules = user_rules([{"text": "Never open Kate"}, {"text": "Never open my WhatsApp"}], dirs, clients=lambda: [])
    assert [r.caption for r in rules.rules] == ["Blocks the app: Kate", "Blocks the app: WhatsApp"]
    desk = Compositor([window("com.rtosta.zapzap", "WhatsApp", address="0x5"), window("firefox", "Wiki", address="0x6", focus=2)])
    a = Apps(dirs=dirs, clients=desk.list_clients, monitors=desk.monitors, active=desk.active, spawn=desk.spawn,
             dispatch=desk.dispatch, rules=lambda: rules)
    for said in ("kate", "Advanced Text Editor"):
        out = asyncio.run(a.open(said))
        assert out.error.startswith('Your rule: "Never open Kate"'), said
    out = asyncio.run(a.focus("Chats with friends"))
    assert out.error.startswith("no window matches")
    out = asyncio.run(a.focus("WhatsApp"))
    assert out.error.startswith(WHATSAPP_RULE)
    assert asyncio.run(a.focus("Wiki")).error is None
    assert desk.spawned == [] and desk.dispatched == [["hyprctl", "dispatch", "focuswindow", "address:0x6"]]


def test_the_apps_of_this_desk_include_its_open_windows(entries):  # noqa: F811
    known = known_apps([(d, False) for d in entries], clients=lambda: [{"class": "com.rtosta.zapzap"}, {"class": "do-it-panel"}])
    assert Known("com.rtosta.zapzap", frozenset({"comrtostazapzap", "zapzap"})) in known
    assert not any("doit" in n for k in known for n in k.names)
    assert user_rules([{"text": "  "}], clients=lambda: 1 / 0) == UserRules()  # no rules: nothing is read


# ---------------------------------------------------------------------------------------------------- the frames
def masked_session(stacked):
    s = Session(Config(provider="fake", decider="fake"))
    s.capture = SimpleNamespace(display=DisplayGeometry(1, 0, 0, 1280, 720, 1))
    s.stacked = stacked
    return s


def test_every_frame_greys_out_the_windows_a_rule_covers():
    clients = [{"class": "com.rtosta.zapzap", "title": "WhatsApp", "at": [0, 0], "size": [640, 720]},
               {"class": "firefox", "title": "Wiki", "at": [640, 0], "size": [640, 720]}]
    s = masked_session(lambda: clients)
    assert s.frame_mask(time.monotonic(), 640, 360) == ()  # no rules: nothing is hidden, and the desk is not read
    s.safeguard.use_rules(RULES)
    assert s.frame_mask(time.monotonic(), 640, 360) == ((0, 0, 321, 361),)
    feed = Feed(mask=s.frame_mask)
    f = feed.publish(640, 360, bytes(640 * 360 * 4), time.monotonic())
    row = f.pixels[(100 * 640) * 4:(100 * 640 + 640) * 4]
    assert row[:4] == MASK_GREY and row[319 * 4:320 * 4] == MASK_GREY and row[400 * 4:401 * 4] == bytes(4)


def test_a_desk_that_cannot_be_read_hides_the_whole_frame():
    def broken():
        raise OSError("no socket")

    s = masked_session(broken)
    s.safeguard.use_rules(RULES)
    assert s.frame_mask(time.monotonic(), 640, 360) == ((0, 0, 640, 360),)


# ------------------------------------------------------------------------------------------------- the settings
def test_rules_are_saved_and_what_is_not_a_rule_is_dropped(tmp_path):
    path = tmp_path / "app.json"
    s = Settings()
    assert s.rules == []
    s.rules = [{"text": "Never open my WhatsApp", "on": False}]
    s.save(path)
    assert Settings.load(path).rules == [{"text": "Never open my WhatsApp", "on": False}]
    path.write_text('{"rules": [{"text": "a"}, {"text": ""}, {"on": true}, "b", {"text": "c", "on": "yes"}], "name": "x"}')
    loaded = Settings.load(path)
    assert loaded.rules == [{"text": "a", "on": True}] and loaded.name == "x"
    path.write_text('{"rules": "Never open WhatsApp"}')
    assert Settings.load(path).rules == []


# ------------------------------------------------------------------------------------------ the standing orders
@linux_only
def test_a_standing_order_is_never_armed_in_a_covered_window_and_ends_when_a_rule_starts_covering_it():
    from test_reflex_session import LINE, rig, until

    game = compile_rules([{"text": "Never open my game"}], [Known("A game", frozenset({"game"}))])

    async def go():
        async with rig() as (r, s):
            s.port.use(r.hand, Guard(["org.kde.konsole"], desk=r.desk, rules=lambda: s.safeguard.rules))  # as start_drive
            await s.call("observe")
            s.safeguard.use_rules(game)
            out = await s.call("act", lines=[LINE])
            assert 'refused: Your rule: "Never open my game"' in out[0] and r.hits == 0
            s.safeguard.use_rules(UserRules())
            out = await s.call("act", lines=[LINE])
            assert "ok" in out[0]
            await until(lambda: r.hits > 2, "never clicked")
            s.safeguard.use_rules(game)  # edited in Settings while the order runs
            await until(lambda: not s.ordering(), "the order kept running")
            seen = await s.call("observe", settle=True)
            assert 'Your rule: "Never open my game"' in seen["reflex"]["ended"]
    asyncio.run(go())


def test_gemini_live_is_told_the_rules(monkeypatch):
    import sys

    from test_live import local_session

    monkeypatch.setattr(sys, "platform", "linux")

    async def run():
        s, _ = local_session()
        s.safeguard.use_rules(RULES)
        await s.live_start(name="Aesha")
        prompt = s.live.prompt
        await s.live_stop()
        return prompt

    assert asyncio.run(run()).endswith(RULES.prompt())


def test_claude_is_told_an_edit_with_its_next_request_and_a_new_process_has_them_in_its_brief(tmp_path, monkeypatch):
    from do_it.linux.app.brains import ClaudeRunner

    claude = FakeClaude(tmp_path, monkeypatch)
    host, events = StubHost(), Events()
    host.session = SimpleNamespace(safeguard=Safeguard(Config()))
    host.session.safeguard.use_rules(RULES)
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    finished(runner, events)
    brief = claude.runs()[0]["argv"]
    assert brief[brief.index("--append-system-prompt") + 1].endswith(RULES.prompt())
    events.clear()
    runner.start("open kate")
    finished(runner, events)
    host.session.safeguard.use_rules(compile_rules([{"text": "Never open Kate"}]))
    events.clear()
    runner.start("open kate again")
    finished(runner, events)
    assert claude.requests()[:2] == ["open firefox", "open kate"]
    assert claude.requests()[2] == ("The user changed their rules in Settings; these replace any you were given before. "
                                    f"{HEADING}\n- Never open Kate\n\nopen kate again")
    runner.close()


def test_the_session_hands_its_rules_to_open_focus_and_the_guard(monkeypatch):
    s = Session(Config(provider="fake", decider="fake"))
    s.safeguard.use_rules(RULES)
    assert s.apps.rules() is RULES
    made = {}
    monkeypatch.setattr("do_it.linux.inject.make_guard", lambda protected, rules: made.setdefault("rules", rules))
    monkeypatch.setattr("do_it.linux.inject.make_live_backend", lambda: SimpleNamespace(sync=None))
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr(s, "watch", lambda: None)
    asyncio.run(s.start_drive())
    assert made["rules"]() is RULES
    s.safeguard.use_rules(UserRules())
    assert made["rules"]() == UserRules(), "read when asked, so an edit holds at once"


@linux_only
def test_an_exact_command_without_the_model_is_held_to_the_rules(tmp_path, monkeypatch, desktop):  # noqa: F811
    from test_fastpath import real_runner, settled

    from do_it.linux.app.brains import Host

    claude = FakeClaude(tmp_path, monkeypatch)
    starts, hand, user = desktop
    host = Host(Config(provider="fake", decider="fake"))
    try:
        host.call("observe")
        host.session.windows = lambda point: {"class": "com.rtosta.zapzap", "title": "WhatsApp", "address": "0x5"}
        host.session.safeguard.use_rules(RULES)
        runner = real_runner(host)
        runner.start("scroll down", time.monotonic())
        settled(runner, "error")
        assert any(kind == "error" and WHATSAPP_RULE in text for kind, text in runner.emit)
        assert not [e for e in hand.posted if e.kind == "scroll"] and claude.runs() == []
    finally:
        host.close()
