"""The "Checks: off" testing switch: with `Safeguard.checks_off` set every act goes ahead, with no card, no second look
and no tier-1 refusal, and each one is still logged. What is not a permission stays: the stop causes, the protected
apps, the window an act was meant for, and the keys held down."""
import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from desk import gate
from test_confirm import GMAIL, SEND, act, desk, posted, quick_test_mode, say  # noqa: F401
from test_rules import BINDS
from test_server import linux_only

from do_it.config import DEFAULT_PROTECTED_APPS
from do_it.control import Cause, Interrupt, No, Phase, Source
from do_it.safety import desk as deskmod
from do_it.safety.consequence import Where
from do_it.safety.safeguard import CHECKS_OFF, Record, Safeguard
from do_it.server.session import Session

REAL_WRITE = Record.write  # the conftest swaps it out for every test, so the user's log is never written
SHOP = Where("firefox", "Checkout - Shop - Mozilla Firefox", "0xc")
FEED = Where("firefox", "Home / X - Mozilla Firefox", "0xd")
SLACK = Where("slack", "general - Work - Slack", "0xe")
KITTY = Where("kitty", "~ : zsh", "0xf")
PLAIN = Where("firefox", "Wikipedia - Mozilla Firefox", "0xb")
PASSWORD = Where("firefox", "Enter password - Mozilla Firefox", "0xa")
# This desk's binds, plus a window kill and a command runner: the "system" keys the rules ask about.
DESK = deskmod.learn(BINDS + [{"modmask": 64, "key": "Y", "description": "Force kill window"},
                              {"modmask": 64, "key": "P", "description": "Command launcher"}])

# What the user is asked about today: (line, the window it lands in)
CONSEQUENCES = [
    (SEND, GMAIL), ('click 60 48 "Delete"', GMAIL), ('click 60 48 "Pay now"', SHOP), ('click 60 48 "Post"', FEED),
    ('type "ok sent\\n"', SLACK), ("press control+q", PLAIN),
    ("press cmd+m", PLAIN), ("press f10", PLAIN), ("press cmd+escape", PLAIN), ("press cmd+r", PLAIN),
    ("press cmd+y", PLAIN), ("press cmd+p", PLAIN), ("press control+alt+f3", PLAIN),
]
SYSTEM_KEYS = [line for line, _ in CONSEQUENCES if line.startswith("press")]
# What tier 1 refuses outright today.
DENIED = [('type "4111 1111 1111 1111"', PLAIN), ('type "sk-abcdefghijklmnopqrstuvwxyz0123"', PLAIN),
          ('type "rm -rf ~\\n"', KITTY), ('type "hunter2"', PASSWORD)]


@pytest.fixture(autouse=True)
def this_desk(monkeypatch):
    monkeypatch.setattr(deskmod, "read", lambda hypr=None, terminals=None: DESK)


@asynccontextmanager
async def checks(monkeypatch, tmp_path, off=True, **kw):
    async with desk(monkeypatch, tmp_path, **kw) as d:
        d.s.safeguard.checks_off = off
        d.s.safeguard.know = DESK
        yield d


def cards(d):
    return [v for v in d.canvas.views if v.bubble is not None]


# ------------------------------------------------------------------------- the switch itself
def test_a_session_starts_with_checks_on():
    assert Safeguard(gate().sg.cfg).checks_off is False


@linux_only
@pytest.mark.parametrize("mode", ["never", "ask", "said"])
@pytest.mark.parametrize("line,where", CONSEQUENCES)
def test_with_checks_off_a_send_delete_pay_post_or_system_key_goes_ahead_with_no_card(monkeypatch, tmp_path, reviewer,
                                                                                    mode, line, where):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences=mode, where=where) as d:
            assert await act(d, line) == [f"{line} (ok)"]
            assert posted(d), "it reached the hands"
            assert not cards(d), "no question was shown"
            assert d.s.authority.state.phase is not Phase.CONFIRMING
        assert reviewer.briefs == [], "the second model was never called"
    asyncio.run(run())


@linux_only
@pytest.mark.parametrize("line,where", CONSEQUENCES)
def test_the_same_acts_are_still_asked_about_or_refused_with_checks_on(monkeypatch, tmp_path, quick_test_mode, line, where):
    async def run():
        async with checks(monkeypatch, tmp_path, off=False, consequences="never", where=where) as d:
            work = act(d, line)
            async with asyncio.timeout(5):
                while not work.done():
                    if (b := d.canvas.bubble) and b.answerable:
                        say(d, No(b.ticket))
                    await asyncio.sleep(0.01)
            assert "denied" in (await work)[0] and not posted(d)
    asyncio.run(run())


@linux_only
@pytest.mark.parametrize("line,where", DENIED)
def test_with_checks_off_what_tier_1_refuses_outright_goes_ahead(monkeypatch, tmp_path, reviewer, line, where):
    async def run():
        async with checks(monkeypatch, tmp_path, off=False, where=where) as d:
            out = await act(d, line)
            assert "denied" in out[0] and not posted(d), "checks on: refused"
        async with checks(monkeypatch, tmp_path, where=where) as d:
            assert await act(d, line) == [f"{line} (ok)"] and posted(d, "unicode")
        assert reviewer.briefs == []
    asyncio.run(run())


@linux_only
def test_with_checks_off_the_second_model_is_not_waited_for(monkeypatch, tmp_path, reviewer):
    reviewer.delay = 2.0

    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=SLACK) as d:
            began = time.monotonic()
            assert await act(d, "press return", 'type "hi\\n"') == ["press return (ok)", 'type "hi\\n" (ok)']
            assert time.monotonic() - began < 1.0, "no review latency"
    asyncio.run(run())


@linux_only
def test_every_act_is_still_logged_as_allowed_because_checks_are_off(monkeypatch, tmp_path):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask") as d:
            await act(d, SEND, "press control+q", 'type "hello"', "move 5 5")
            lines = list(d.s.safeguard.record.lines)
            assert len(lines) == 4, lines
            for line in lines:
                assert "verdict=allow" in line and "why=checks off" in line, line
            assert 'act=click 60 48 "Send"' in lines[0] and "act=press control+q" in lines[1]
            assert "hello" not in lines[2] and "type [5 chars]" in lines[2], "typed text is still never logged"
    asyncio.run(run())


@linux_only
def test_the_log_file_gets_the_same_lines(monkeypatch, tmp_path):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask") as d:
            path = tmp_path / "actions.log"
            d.s.safeguard.record = Record(path)
            monkeypatch.setattr(Record, "write", REAL_WRITE)
            await act(d, SEND)
            text = path.read_text()
            assert "verdict=allow" in text and "why=checks off" in text and 'act=click 60 48 "Send"' in text
    asyncio.run(run())


def test_the_log_reason_is_the_switchs_own_words():
    assert CHECKS_OFF == "checks off"


# ---------------------------------------------------------------- the gate: a unit on Gate.batch and Gate.finalize
async def judge(g, line, where=None):
    from do_it.commands import parse_line

    cmd = parse_line(line, width=1280, height=720)
    return await g.finalize(cmd, (await g.batch([(cmd, None)]))[0])


@pytest.mark.parametrize("line,where", CONSEQUENCES + DENIED)
def test_the_gate_clears_everything_with_no_review_and_says_why(reviewer, line, where):
    reviewer.answer = lambda item: ("unsafe", "no")
    g = gate(live=True, windows=where)
    g.sg.know = DESK
    g.sg.checks_off = True
    v = asyncio.run(judge(g, line))
    assert v.action == "allow" and v.reason == CHECKS_OFF and v.allowed is not None
    assert reviewer.briefs == [] and not hasattr(g, "asked_about")
    assert any("verdict=allow" in s and f"why={CHECKS_OFF}" in s for s in g.sg.record.lines)


def test_a_key_is_still_bound_to_the_window_it_was_aimed_at_with_checks_off():
    g = gate(live=True, windows=PLAIN)
    g.sg.checks_off = True
    v = asyncio.run(judge(g, 'type "hi"'))
    assert v.allowed.window == PLAIN
    assert asyncio.run(judge(g, "click 10 10")).allowed.window is None, "a click is held to its place, not a window"


def test_what_was_assessed_with_checks_off_is_judged_again_if_they_are_on_by_the_time_it_runs():
    from do_it.commands import parse_line

    g = gate(live=True, windows=GMAIL)
    g.sg.know = DESK
    g.sg.checks_off = True
    cmd = parse_line(SEND, width=1280, height=720)

    async def go():
        (a,) = await g.batch([(cmd, None)])
        g.sg.checks_off = False
        return await g.finalize(cmd, a)

    v = asyncio.run(go())
    assert v.action == "deny" and v.reason == "nobody to ask", "the gate asked, as it does with checks on"


def test_with_checks_off_hold_and_release_are_still_remembered_for_the_next_act():
    g = gate(live=True, windows=PLAIN)
    g.sg.checks_off = True
    asyncio.run(judge(g, "hold shift"))
    assert g.held == {"shift"}
    asyncio.run(judge(g, "release shift"))
    assert g.held == set()


def test_turning_checks_back_on_asks_again():
    g = gate(live=True, windows=GMAIL)
    g.sg.know = DESK
    g.sg.checks_off = True
    assert asyncio.run(judge(g, SEND)).action == "allow"
    g.sg.checks_off = False
    assert asyncio.run(judge(g, SEND)).action == "deny" and g.asked_about, "asked, and nobody answered"


# ------------------------------------------------------------------------ a standing order
from stage import H, W  # noqa: E402
from test_reflex_session import GAME, LINE, rig, run as run_async, until  # noqa: E402

from do_it.linux.guard import Window  # noqa: E402

MAIL = Window(("thunderbird",), 0, 0, W * 1.5, H * 1.5, "0x5", "Write: (no subject)")
SEND_ORDER = 'reflex click like 70 70 "Send" fastest 3 times for 30s'
MAIL_ORDER = "reflex click like 70 70 fastest 3 times for 30s"
KEYS_ORDER = "reflex press up,down when heard at 70 70 for 30s"


@linux_only
def test_with_checks_off_an_order_may_repeat_a_send_and_is_not_reviewed(reviewer):
    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[SEND_ORDER])
            assert "refused" in out[0] and "never repeats that" in out[0], "checks on: refused"
            s.safeguard.checks_off = True
            out = await s.call("act", lines=[SEND_ORDER])
            assert "ok" in out[0] and "refused" not in out[0], out
            await until(lambda: not s.ordering(), "still running")
            assert r.hits == 3
            assert s.reflex is None or s.reflex.allowed.tier == 0
        assert reviewer.briefs == []
        assert any("verdict=allow" in line and "why=checks off" in line and "standing order" in line
                   for line in s.safeguard.record.lines)
    run_async(go)


@linux_only
def test_with_checks_off_an_order_may_run_in_a_place_to_write_and_press_keys(reviewer):
    async def go():
        async with rig(windows=(MAIL,)) as (r, s):
            await s.call("observe")
            out = await s.call("act", lines=[MAIL_ORDER])
            assert "place to write" in out[0], "checks on: refused"
            s.safeguard.checks_off = True
            out = await s.call("act", lines=[MAIL_ORDER])
            assert "ok" in out[0], out
            await until(lambda: not s.ordering(), "still running")
            assert r.hits == 3
            s.hands_free = True
            out = await s.call("act", lines=[KEYS_ORDER])
            assert "ok" in out[0] and s.taking_words, out
            s.reflex.cancel("test over")
        assert reviewer.briefs == []
    run_async(go)


@linux_only
def test_with_checks_off_an_order_is_still_held_to_the_window_it_was_pointed_at_and_the_protected_apps():
    async def go():
        for intruder, why in ((Window(("org.kde.konsole",), 0, 0, 960, 600, "0x2", "zsh"), "protected"),
                              (Window(("game",), 0, 0, 960, 600, "0x3", "Really quit?"), "another window")):
            async with rig() as (r, s):
                s.safeguard.checks_off = True
                await s.call("observe")
                await s.call("act", lines=[LINE])
                await until(lambda: r.hits > 2, "never clicked")
                r.windows.append(intruder)
                assert why in (await s.call("observe"))["reflex"]["ended"]
        async with rig() as (r, s):
            s.safeguard.checks_off = True
            await s.call("observe")
            r.windows = [GAME, replace(GAME, names=("chat",), id="0x9", title="chat")]
            out = await s.call("act", lines=[LINE])
            assert "not the one you saw" in out[0] and r.hand.posted == []
    run_async(go)


# ------------------------------------------------- what stays with checks off, 1: stopping and the user's hands
CAUSES = [
    pytest.param(Cause(Interrupt.STOP, Source.ESC_TWICE), Phase.STOPPED, id="esc-twice"),
    pytest.param(Cause(Interrupt.STOP, Source.STOP_BUTTON), Phase.STOPPED, id="stop-button"),
    pytest.param(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD), Phase.PAUSED, id="talk-key"),
    pytest.param(Cause(Interrupt.TAKEOVER, Source.MOUSE), Phase.PAUSED, id="takeover-mouse"),
    pytest.param(Cause(Interrupt.TAKEOVER, Source.KEYBOARD), Phase.PAUSED, id="takeover-keyboard"),
]


async def interrupted(d, cause, *lines):
    work = act(d, *lines)
    async with asyncio.timeout(3):
        while not posted(d, "key_down"):
            await asyncio.sleep(0.005)
    d.s.on_input(replace(cause, kernel_mono=time.monotonic()))
    try:
        return await asyncio.wait_for(work, 3)
    except ValueError as exc:
        return [str(exc)]


@linux_only
@pytest.mark.parametrize("off", [False, True], ids=["checks-on", "checks-off"])
@pytest.mark.parametrize("cause,phase", CAUSES)
def test_stop_talk_key_and_takeover_end_a_running_act_exactly_as_with_checks_on(monkeypatch, tmp_path, off, cause, phase):
    async def run():
        async with checks(monkeypatch, tmp_path, off=off, consequences="never") as d:
            out = await interrupted(d, cause, "press f1", "wait 5000", "press f2", "press f3")
            assert d.s.authority.state.phase is phase, out
            assert [e.key for e in posted(d, "key_down")] == ["f1"], "nothing was pressed after it"
            assert not [o for o in out if o.endswith("(ok)") and o.startswith("press f2")], out
    asyncio.run(run())


@linux_only
@pytest.mark.parametrize("cause,phase", CAUSES)
def test_a_send_that_is_under_way_with_checks_off_is_stopped_too(monkeypatch, tmp_path, cause, phase):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=GMAIL) as d:
            await interrupted(d, cause, "press f1", "wait 5000", SEND)
            assert d.s.authority.state.phase is phase and not posted(d, "mouse_down")
    asyncio.run(run())


@linux_only
def test_after_a_stop_a_late_act_gets_no_lease_with_checks_off(monkeypatch, tmp_path):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=GMAIL) as d:
            d.s.on_input(Cause(Interrupt.STOP, Source.ESC_TWICE, time.monotonic()))
            with pytest.raises(ValueError):
                await d.bridge.call("act", lines=[SEND])
            assert not posted(d)
    asyncio.run(run())


# --------------------------------------------------- what stays with checks off, 2: protected apps and the right window
def desk_of(active, *wins):
    from do_it.linux.guard import parse_report

    return parse_report(__import__("json").dumps({"active": [active, ""], "wins": [list(w) for w in wins]}))


KONSOLE = ("konsole", "org.kde.konsole", 0, 0, 128, 96)
OWN = ("do-it-panel", "do-it-panel", 0, 0, 128, 96)
FIREFOX = ("firefox", "firefox", 0, 0, 128, 96)


def guarded(d, desk):
    from do_it.linux.guard import Guard

    d.s.port.use(d.hand, Guard(DEFAULT_PROTECTED_APPS, desk=lambda: desk), live=True)


@linux_only
@pytest.mark.parametrize("protected", [KONSOLE, OWN], ids=["konsole", "do-its-own-window"])
def test_protected_apps_are_still_never_acted_on_with_checks_off(monkeypatch, tmp_path, protected):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=Where()) as d:
            guarded(d, desk_of(protected[0], protected))
            out = await act(d, "click 60 48", 'type "ls"', "press return", "scroll 60 48 0 100")
            assert all("refused" in o and "protected" in o for o in out), out
            assert not posted(d, "mouse_down", "key_down", "unicode", "scroll")
        async with checks(monkeypatch, tmp_path, consequences="ask", where=Where()) as d:
            guarded(d, desk_of("firefox", FIREFOX))
            assert await act(d, "click 60 48") == ["click 60 48 (ok)"], "an unprotected window is acted on"
    asyncio.run(run())


@linux_only
def test_a_key_is_still_refused_when_another_window_has_the_keyboard_than_the_one_it_was_meant_for(monkeypatch, tmp_path):
    seen = []

    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=PLAIN) as d:
            def where(self, point):
                seen.append(1)
                return PLAIN if len(seen) == 1 else SLACK  # the keyboard moves on after the act was aimed

            monkeypatch.setattr(Session, "where", where)
            out = await act(d, 'type "ok, sent\\n"')
            assert "refused: another window has the keyboard now" in out[0], out
            assert not posted(d, "unicode", "key_down")
    asyncio.run(run())


@linux_only
def test_a_key_goes_to_the_window_it_was_meant_for_when_nothing_moved(monkeypatch, tmp_path):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=PLAIN) as d:
            assert await act(d, 'type "ok"') == ['type "ok" (ok)']
            assert "".join(e.text for e in posted(d, "unicode")) == "ok"
    asyncio.run(run())


# ------------------------------------------------------------ what stays with checks off, 3: held keys are let go
@linux_only
@pytest.mark.parametrize("cause,phase", CAUSES)
def test_held_keys_and_buttons_are_released_on_stop_with_checks_off(monkeypatch, tmp_path, cause, phase):
    async def run():
        async with checks(monkeypatch, tmp_path, consequences="ask", where=PLAIN) as d:
            assert await act(d, "hold shift", "hold control", "move 20 20", "hold mouse") == [
                "hold shift (ok)", "hold control (ok)", "move 20 20 (ok)", "hold mouse (ok)"]
            assert d.s.port.held.keys == ["shift", "control"] and d.s.port.held.button
            d.s.on_input(replace(cause, kernel_mono=time.monotonic()))
            await asyncio.sleep(0.05)
            assert d.s.port.held.keys == [] and d.s.port.held.button is None
            ups = [(e.kind, e.key) for e in d.hand.posted if e.kind in ("key_up", "mouse_up")]
            assert ("key_up", "shift") in ups and ("key_up", "control") in ups and any(k == "mouse_up" for k, _ in ups), ups
            assert d.s.authority.state.phase is phase
    asyncio.run(run())
