"""The keyboard against a mail, chat, checkout or feed window, and what holding and dragging do elsewhere. In test
mode a question can only end as no, so a key that is in `posted` is a key that was not judged to need one."""
import asyncio
import time

import pytest
from test_confirm import GMAIL, SEND, Canvas, act, asked, desk, hold, posted, quick_test_mode, say, yes_to_each  # noqa: F401
from test_server import linux_only

from do_it import ink
from do_it.control import No, Phase, Yes
from do_it.safety.consequence import Where
from do_it.server.confirm import NO_OVERLAY, TEST_MODE
from do_it.server.session import Session

pytestmark = linux_only
FILES = Where("org.kde.dolphin", "Downloads - Dolphin", "0xf")
CANVAS = Where("firefox", "Whiteboard - Mozilla Firefox", "0xw")


def keys(d):
    return [e.key for e in posted(d, "key_down")]


async def acts(d, *calls):
    """Each call is one act, answered yes if it asks."""
    out = []
    for lines in calls:
        out += await yes_to_each(d, act(d, *([lines] if isinstance(lines, str) else lines)))
    return out


def test_enter_after_a_tab_in_a_mail_window_asks_because_it_may_be_on_the_send_button(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await acts(d, "press tab", "press return")
            assert out[1] == f"press return (denied: {TEST_MODE})" and keys(d) == ["tab"], out
    asyncio.run(run())


def test_space_after_a_shift_tab_asks_too(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await acts(d, "press shift+tab", "press space")
            assert "denied" in out[1] and keys(d) == ["shift", "tab"], out
    asyncio.run(run())


def test_only_a_click_ends_the_doubt_a_tab_left_and_a_refused_click_does_not(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await acts(d, "press tab", 'click 60 48 "Archive"', "press return")
            assert out[-1] == "press return (ok)", out
            out = await acts(d, "press tab", 'type "Lunch"', "press return")
            assert "denied" in out[-1], "typing leaves the keyboard where the Tab put it"
            out = await acts(d, "press tab", "click 60 48", "press return")  # no label in a mail window: refused
            assert "say what you are clicking" in out[1] and "denied" in out[2], out
    asyncio.run(run())


def test_text_with_a_space_typed_after_a_tab_is_refused_with_advice_not_asked(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask") as d:
            out = await acts(d, "press tab", 'type "ok thanks"')
            assert out[1].startswith('type "ok thanks" (denied: click the field you mean first, then type'), out
            assert d.canvas.bubble is None and not posted(d, "unicode") and keys(d) == ["tab"]
            out = await acts(d, 'click 60 48 "Message body"', 'type "ok thanks"')
            assert out == ['click 60 48 "Message body" (ok)', 'type "ok thanks" (ok)'], out
    asyncio.run(run())


def test_a_tab_typed_text_and_enter_is_asked_about(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await acts(d, "press tab", 'type "hello"', "press enter")
            assert out[1] == 'type "hello" (ok)' and out[2] == f"press enter (denied: {TEST_MODE})", out
    asyncio.run(run())


def test_a_tab_is_remembered_when_it_is_attempted_held_or_cut_off(monkeypatch, tmp_path, quick_test_mode):
    from do_it.act.port import Revoked

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await acts(d, "hold tab", "release tab", "press space")
            assert "denied" in out[2], out
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            real = d.hand.post

            def post(e):
                if e.kind == "key_up" and e.key == "tab":
                    raise Revoked("the user took over")
                real(e)
            d.hand.post = post
            out = await acts(d, "press tab")
            assert "took over" in out[0], out
            d.hand.post = real
            out = await acts(d, "press space")
            assert "denied" in out[0] and "test mode" in out[0], out
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            real = d.hand.post

            def crash(e):
                if e.kind == "key_up" and e.key == "tab":
                    raise RuntimeError("the keyboard backend died between down and up")
                real(e)
            d.hand.post = crash
            with pytest.raises(Exception):
                await d.bridge.call("act", lines=["press tab"])
            d.hand.post = real
            assert "denied" in (await acts(d, "press space"))[0]
    asyncio.run(run())


def test_a_tab_in_another_window_does_not_make_enter_here_ask(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            where = {"now": Where("firefox", "Compose: Re: lunch - Gmail - Mozilla Firefox", "0xa")}
            monkeypatch.setattr(Session, "where", lambda self, point: where["now"])
            await acts(d, "press tab")
            where["now"] = Where("firefox", "Compose: Re: other - Gmail - Mozilla Firefox", "0xb")
            assert (await acts(d, "press return"))[0] == "press return (ok)"
    asyncio.run(run())


def test_a_typed_line_break_after_held_control_in_a_mail_window_is_ctrl_enter(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never") as d:
            out = await acts(d, ["hold control", 'type "x\\n"', "release control"])
            assert out[1].startswith('type "x\\n" (denied: release Ctrl before typing'), out
            assert not posted(d, "unicode")
    asyncio.run(run())


def test_the_card_for_typed_text_shows_the_text_and_the_line_break(monkeypatch, tmp_path, quick_test_mode):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=Where("slack", "general - Slack", "0xa")) as d:
            work = act(d, 'type "meet me at the north door at nine\\n"')
            b = await asked(d)
            assert b.text.startswith('Send this?\nType "meet me at the north door at nine" and press Enter in general - Slack')
            await yes_to_each(d, work)
    asyncio.run(run())


# ------------------------------------------------------------------ holding and dragging are ordinary play elsewhere
def test_holding_a_key_tapping_others_and_dragging_in_an_ordinary_window_need_no_yes(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=CANVAS) as d:
            out = await asyncio.wait_for(d.bridge.call("act", lines=[
                "hold right", "press space", "press up", "release right", "drag 10 10 60 48",
                'drag 10 10 60 48 "move the cell"', "move 60 48", "hold mouse", "release mouse"]), 5)
            assert all(line.endswith("(ok)") for line in out), out
            assert d.canvas.bubble is None
    asyncio.run(run())


@pytest.mark.parametrize("held, line, said", [("control", "press q", "Ctrl+Q"), ("cmd", "press l", "Super+L")])
def test_a_held_modifier_that_makes_a_dangerous_combination_still_asks(monkeypatch, tmp_path, held, line, said):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask", where=FILES) as d:
            work = act(d, f"hold {held}", line, f"release {held}")
            b = await asked(d)
            assert b.answerable and f"Press {said}" in b.text, b.text
            say(d, No(b.ticket))
            out = await asyncio.wait_for(work, 5)
            assert out[0].endswith("(ok)") and "denied" in out[1], out
            assert len(keys(d)) == 1, "only the held modifier went out"
    asyncio.run(run())


# --------------------------------------------------------------------------------------------- the overlay answers
@pytest.mark.parametrize("consequences, said", [("ask", NO_OVERLAY), ("never", TEST_MODE)])
def test_an_overlay_that_cannot_take_clicks_is_no_place_to_ask(monkeypatch, tmp_path, consequences, said):
    async def run():
        canvas = Canvas()
        canvas.answers = False
        async with desk(monkeypatch, tmp_path, consequences=consequences) as d:
            d.s.ink = ink.Ink(canvas)
            out = await asyncio.wait_for(d.bridge.call("act", lines=['click 60 48 "Send"']), 5)
            assert out == [f'click 60 48 "Send" (denied: {said})'] and not posted(d)
            assert d.canvas.bubble is None and not canvas.views, "no card was shown that could not be answered"
            assert d.s.authority.state.phase is not Phase.ACTING
    asyncio.run(run())


def test_the_asker_itself_refuses_an_overlay_that_cannot_take_clicks():
    from do_it.control import Asked, Authority, Grant
    from do_it.server.confirm import Asker

    class Hands:
        last_post_mono = None

        def release_held(self, put_back):
            pass

    async def run():
        a = Authority(Hands())
        a.post(Asked(time.monotonic()))
        lease = a.post(Grant()).lease
        canvas = Canvas()
        canvas.answers = False
        out = await Asker(a, 1.0).ask(ink.Ink(canvas), lease, "Send this?", (0, 0, 10, 10), True)
        assert out == NO_OVERLAY and a.state.phase is Phase.ACTING
    asyncio.run(run())


# ------------------------------------------------------------------------ the request ends while a question is up
def test_a_question_ends_as_no_when_the_request_it_served_is_over(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.s.asked(time.monotonic())
            work, b = await hold(d)
            d.s.end_request()
            out = await asyncio.wait_for(work, 3)
            assert "denied" in out[0] and d.canvas.bubble is None
            assert d.s.authority.state.phase is not Phase.CONFIRMING and d.s.authority.state.ticket is None
            say(d, Yes(b.ticket))
            await asyncio.sleep(0.1)
            assert not posted(d)
    asyncio.run(run())


def test_a_cancel_while_the_pointer_is_read_after_the_yes_leaves_no_lease_acting(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path) as d:
            d.s.asked(time.monotonic())
            work, b = await hold(d)
            monkeypatch.setattr(Session, "pointer_box", lambda self: time.sleep(0.4))
            say(d, Yes(b.ticket))
            await asyncio.sleep(0.1)
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            await asyncio.sleep(0.6)
            assert d.s.authority.state.phase is not Phase.ACTING and not posted(d)
    asyncio.run(run())


# --------------------------------------------------------------------------- keys held across calls, and held while typing
def test_a_key_held_in_one_call_still_joins_the_press_of_the_next(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask", where=FILES) as d:
            assert await acts(d, "hold control") == ["hold control (ok)"]
            for _ in range(2):  # a No does not open the route either
                work = act(d, "press q")
                b = await asked(d)
                assert "Press Ctrl+Q" in b.text, b.text
                say(d, No(b.ticket))
                assert "denied" in (await work)[0]
            assert keys(d) == ["control"], "the q never went out"
    asyncio.run(run())


@pytest.mark.parametrize("held, text", [("control", "q"), ("super", "l"), ("alt", "s")])
def test_typing_while_control_alt_or_super_is_held_is_refused(monkeypatch, tmp_path, held, text):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask", where=FILES) as d:
            out = await acts(d, f"hold {held}", f'type "{text}"')
            assert "release" in out[1] and "before typing" in out[1] and not posted(d, "unicode"), out
    asyncio.run(run())


# -------------------------------------------------------------------------------------- a window that cannot be read
REAL_WHERE = Session.where


def test_a_desktop_that_can_name_windows_but_fails_to_refuses_acts_that_depend_on_the_window(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask") as d:
            monkeypatch.setattr(Session, "where", REAL_WHERE)

            def boom(point):
                raise TimeoutError("the compositor did not answer")
            d.s.windows = boom
            out = await asyncio.wait_for(d.bridge.call("act", lines=["click 60 48", 'type "a b\\n"', "press enter"]), 5)
            assert out == ["click 60 48 (denied: could not tell which window this is; look again)"], out
            out = await asyncio.wait_for(d.bridge.call("act", lines=["press a", 'click 60 48 "Archive"']), 5)
            assert all("could not tell which window" in line for line in out), "a letter may go to a terminal, a label to a checkout"
            assert not posted(d, "mouse_down")
    asyncio.run(run())


def test_a_desktop_that_never_names_windows_judges_by_the_label_alone(monkeypatch, tmp_path):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="ask") as d:
            monkeypatch.setattr(Session, "where", REAL_WHERE)
            d.s.windows = None
            assert REAL_WHERE(d.s, None).kinds == frozenset()
            out = await asyncio.wait_for(d.bridge.call("act", lines=["click 60 48", 'click 60 48 "Archive"']), 5)
            assert out == ["click 60 48 (ok)", 'click 60 48 "Archive" (ok)'], out
    asyncio.run(run())


# ------------------------------------------------------------------------- the pointer is read before the question too
def test_a_cancel_while_the_pointer_is_read_before_the_question_leaves_no_lease_acting(monkeypatch, tmp_path):
    from do_it.providers.fake import FakeProvider

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            yield f"{SEND}\n"
            yield 'done "sent"'

    async def run():
        monkeypatch.setattr("do_it.server.session.get_provider", lambda *_: Planner())
        async with desk(monkeypatch, tmp_path) as d:
            d.s.cfg.provider = "openrouter:test/planner"
            monkeypatch.setattr(Session, "pointer_box", lambda self: time.sleep(0.5))
            await d.bridge.call("run_task", text="send it", mode="drive")
            await asyncio.sleep(0.2)
            job = d.s.job
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            await asyncio.sleep(0.8)
            assert d.s.authority.state.phase is not Phase.ACTING and not posted(d)
    asyncio.run(run())


def test_the_act_tool_tells_the_model_to_click_fields_instead_of_tabbing():
    from do_it.mcp import Bridge, build

    tools = {t.name: t for t in build(Bridge(), "127.0.0.1", 0)._tool_manager.list_tools()}
    assert "click each field instead of tabbing" in tools["do_it_act"].description
