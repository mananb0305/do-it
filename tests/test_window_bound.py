"""The judgement is about a window, so the clearance is too: an act is judged again when the window it will land in is not
the one that was judged, and InputPort refuses keys and text once another window has the keyboard."""
import asyncio

import pytest
from test_confirm import act, asked, desk, posted, say
from test_server import linux_only

from do_it.control import No
from do_it.safety.consequence import Where

pytestmark = linux_only
TERM = Where("kitty", "kitty", "0xt")
SLACK = Where("slack", "general - Acme - Slack", "0xs")
PLAIN = Where("firefox", "Some page - Mozilla Firefox", "0xp")
SHOP = Where("firefox", "Checkout - Shop - Mozilla Firefox", "0xc")
GMAIL = Where("firefox", "Compose: Re: lunch - Gmail - Mozilla Firefox", "0xa")


def typed(d):
    return "".join(e.text for e in posted(d, "unicode"))


def keys(d):
    return [e.key for e in posted(d, "key_down")]


def moving(monkeypatch, d, box):
    from do_it.server.session import Session

    monkeypatch.setattr(Session, "where", lambda self, point: box[0])


@pytest.mark.parametrize("mode", ["never", "ask"])
def test_focus_moving_to_chat_while_a_terminal_line_is_reviewed_posts_nothing(monkeypatch, tmp_path, reviewer, mode):
    reviewer.delay = 0.4
    box = [TERM]

    async def run():
        async with desk(monkeypatch, tmp_path, consequences=mode, where=TERM) as d:
            moving(monkeypatch, d, box)
            work = act(d, 'type "make deploy\\n"')
            await asyncio.sleep(0.1)
            box[0] = SLACK
            if mode == "ask":
                say(d, No((await asked(d)).ticket))
            out = await work
            assert not posted(d), out
            assert "refused" in out[0] or "test mode" in out[0] or "said no" in out[0], out
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["never", "ask"])
@pytest.mark.parametrize("later,line", [(SLACK, "press return"), (SLACK, 'type "ok, sent\\n"'), (SHOP, "press space")])
def test_a_wait_does_not_keep_the_window_that_was_read_before_it(monkeypatch, tmp_path, reviewer, mode, later, line):
    box = [PLAIN]

    async def run():
        async with desk(monkeypatch, tmp_path, consequences=mode, where=PLAIN) as d:
            moving(monkeypatch, d, box)
            work = act(d, "wait 600", line)
            await asyncio.sleep(0.2)
            box[0] = later
            if mode == "ask":
                say(d, No((await asked(d)).ticket))
            await work
            assert not posted(d)
    asyncio.run(run())


def test_the_same_window_is_not_judged_again_for_a_wait(monkeypatch, tmp_path, reviewer):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=PLAIN) as d:
            out = await act(d, "wait 100", 'type "hello"')
            assert typed(d) == "hello", out
    asyncio.run(run())


def test_focus_moving_in_the_middle_of_a_long_type_stops_the_rest(monkeypatch, tmp_path, reviewer):
    box = [PLAIN]

    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=PLAIN) as d:
            from do_it.server.session import Session

            def where(self, point):
                if len(posted(d, "unicode")) >= 2:
                    box[0] = SLACK
                return box[0]

            monkeypatch.setattr(Session, "where", where)
            out = await act(d, 'type "' + "a" * 200 + '"')
            assert 20 <= len(typed(d)) < 200 and "refused" in out[0], (len(typed(d)), out)
    asyncio.run(run())


def test_a_title_that_changes_inside_the_same_kind_of_window_does_not_break_typing(monkeypatch, tmp_path, reviewer):
    async def run():
        async with desk(monkeypatch, tmp_path, consequences="never", where=GMAIL) as d:
            from do_it.server.session import Session

            def where(self, point):
                n = len(posted(d, "unicode"))
                return Where(GMAIL.app, f"Compose: Re: lunch plans {n} - Gmail - Mozilla Firefox", GMAIL.address)

            monkeypatch.setattr(Session, "where", where)
            out = await act(d, 'type "' + "a" * 100 + '"')
            assert typed(d) == "a" * 100, out
    asyncio.run(run())


def test_a_key_up_and_a_mouse_up_always_get_through():
    import time

    from do_it.act.events import OSEvent
    from do_it.act.port import InputPort, InputRefused
    from do_it.control import Asked, Authority, Grant
    from do_it.safety import safeguard

    class Hand:
        mod_hold_ms = 0
        gate = None

        def __init__(self):
            self.posted = []

        def ensure_open(self): ...

        def post(self, e):
            self.posted.append(e.kind)

        def release_all(self): ...

    port = InputPort(Hand())
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    lease = authority.post(Grant()).lease
    kinds = frozenset({"key_down", "key_up", "mouse_up", "unicode"})
    env = safeguard.Envelope(kinds, None, None, None, time.monotonic() + 30, SLACK)
    cleared = safeguard.Allowed(safeguard._KEY, "t", 1, "", env, lease)
    port.focused = lambda: PLAIN
    for e in (OSEvent("key_down", key="a"), OSEvent("unicode", text="a")):
        with pytest.raises(InputRefused):
            port.emit(cleared, e)
    port.emit(cleared, OSEvent("key_up", key="a"))
    port.emit(cleared, OSEvent("mouse_up", x=1, y=1))
    assert port.backend.posted == ["key_up", "mouse_up"]
    port.focused = lambda: Where("slack", "random - Acme - Slack", "0xs")
    port.emit(cleared, OSEvent("unicode", text="a"))
