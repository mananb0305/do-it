"""No TCP, external services or real OS input. Exercise actual WebSocket frames."""

import asyncio
import time
import json
from contextlib import asynccontextmanager
from io import BytesIO
from tempfile import TemporaryDirectory

import pytest
from PIL import Image
from websockets.asyncio.server import unix_serve
from websockets.asyncio.client import unix_connect
from mcp.shared.memory import create_connected_server_and_client_session

from do_it.act.events import DryRunBackend
from do_it.config import Config
from do_it.mcp import build
from do_it.providers.fake import FakeProvider
from do_it.server import Hub
from do_it.server.session import HEADER, Session
from do_it.server.dispatch import stale
from do_it.commands import parse_line


def frame(seq=17, color="white"):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            assert event["session"] and event["id"] and event["ts"] >= 0
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data
            assert event["type"] != "computer.commands", event


@asynccontextmanager
async def client(mode="dry-run"):
    hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
    with TemporaryDirectory(dir="/tmp") as tmp:
        path = tmp + "/ws"
        async with (
            unix_serve(hub.websocket, path),
            unix_connect(path, uri="ws://localhost/v1/session") as ws,
        ):
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
            )
            await until(ws, "session.created", brain="do-it/0.2")
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True):
    await send(
        ws,
        "computer.command.results",
        results=[
            dict(cmd_id=c["cmd_id"], at=1, ok=ok, error="" if ok else "stale_target")
        ],
    )


def test_streaming_and_audio(monkeypatch):
    ready = asyncio.Event()

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            yield "click 4"
            yield " 6\n"
            await ready.wait()
            yield 'done "ok"'

    monkeypatch.setattr(
        "do_it.server.session.get_provider", lambda *_: Planner()
    )

    async def run():
        async with client() as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + bytes(160))
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search")
            await until(ws, "computer.safety.started")
            await until(ws, "computer.safety.finished", outcome="allow")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["seq"] == 17 and c["target"] == dict(x=4, y=6, display=7)
            await ack(ws, c)
            assert (await until(ws, "clock.report"))["disp"] >= 0
            ready.set()
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_nack_stops_pending_and_requires_fresh_frame():
    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            await until(ws, "computer.commands")
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "computer.label.updated", label="Paused")
            await until(ws, "task.updated", state="stopped")
            assert not s.pending and s.job.done()
            await send(ws, "input.text.append", text="retry")
            await until(ws, "computer.label.updated", label="Thinking")
            await ws.send(frame(18))
            assert (await until(ws, "computer.commands"))["cmds"][0]["seq"] == 18

    asyncio.run(run())


def test_a_key_that_only_asks_because_a_modifier_is_held_says_so():
    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["hold cmd", "press q"]))
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == "hold cmd", "holding a key is ordinary"
            await ack(ws, command)
            second = await until(ws, "confirm.request")
            assert "held: cmd" in second["summary"]
            await send(ws, "confirm.reply", confirm_id=second["confirm_id"], approved=False)
            assert "denied" in (await work)[-1]
            assert not s.held

    asyncio.run(run())


def test_consent_confirmation_and_revocation():
    async def run():
        async with client() as (ws, s):
            with pytest.raises(ValueError):
                await s.call("set_mode", mode="drive")
            await send(ws, "client.state", drive_consent=True)
            await send(ws, "bad")
            await until(ws, "error")
            await s.call("set_mode", mode="drive")
            work = asyncio.create_task(s.call("act", lines=["press cmd+q"]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[0]
            work = asyncio.create_task(s.call("act", lines=["press cmd+q"]))
            await until(ws, "confirm.request")
            await send(ws, "client.state", drive_consent=False)
            with pytest.raises(ValueError):
                await work
            await until(ws, "computer.label.updated", label="Paused")
            assert not s.pending

    asyncio.run(run())


def test_stale_replans(monkeypatch):
    planner = FakeProvider(script=["click 2 3\npress space\n", 'done "new"'])
    monkeypatch.setattr("do_it.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ws.send(frame(18, "red"))
            await ack(ws, c, False)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["seq"] == 18 and c["line"] == 'done "new"'
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_region_freshness():
    s = Session(Config())
    s.media(frame())
    old = s.ring.newest()
    cmd = parse_line("click 5 5")
    s.media(frame(18))
    assert not stale(cmd, old, s.ring.newest(), old.t + 2)
    s.media(frame(19, "red"))
    assert not stale(cmd, old, s.ring.newest(), old.t + 1)
    assert stale(cmd, old, s.ring.newest(), old.t + 2)
    s.tasks.close()


def test_brain_rejects_browser_origins_and_bad_handshakes(monkeypatch):
    from pathlib import Path
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve as listen
    from websockets.exceptions import InvalidStatus, ConnectionClosedError
    from do_it import server

    async def run():
        ready = asyncio.get_running_loop().create_future()

        @asynccontextmanager
        async def capture_port(*args, **kwargs):
            async with listen(*args, **kwargs) as listener:
                ready.set_result(listener.sockets[0].getsockname()[1])
                yield listener

        monkeypatch.setattr(server, "listen", capture_port)
        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config()))
        try:
            uri = f"ws://127.0.0.1:{await asyncio.wait_for(ready, 5)}/v1/session"
            with pytest.raises(InvalidStatus) as error:
                await connect(uri, origin="https://example.invalid", proxy=None)
            assert error.value.response.status_code == 403
            for bad in (b"{}", '{"type":"session.create","data":null}', "[" * 2000):
                async with connect(uri, proxy=None) as ws:
                    await ws.send(bad)
                    with pytest.raises(ConnectionClosedError):
                        await ws.recv()
                    assert ws.close_code == 1008
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with TemporaryDirectory(dir="/tmp") as directory:
        asyncio.run(run())


def test_http_auth(monkeypatch):
    import httpx
    import secrets

    monkeypatch.delenv("DO_IT_MCP_TOKEN", raising=False)
    with pytest.raises(ValueError, match="DO_IT_MCP_TOKEN"):
        build(http=True).streamable_http_app()
    token = secrets.token_hex(32)
    monkeypatch.setenv("DO_IT_MCP_TOKEN", token)
    async def run():
        app = build(http=True).streamable_http_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8766") as c,
        ):
            auth = ("Authorization", "Bearer " + token)
            for headers in ([], [("Authorization", "Bearer wrong")], [auth, auth]):
                assert (await c.post("/mcp", headers=headers)).status_code == 401
            response = await c.post("/mcp", headers=[auth, ("Accept", "application/json, text/event-stream")],
                                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert response.status_code == 200 and "do_it_observe" in response.text

    asyncio.run(run())


def test_sdk_tools():
    async def run():
        async with (
            client() as (ws, s),
            create_connected_server_and_client_session(build(s)) as c,
        ):
            tools = (await c.list_tools()).tools
            assert len(tools) == 8 and all(
                t.description and t.inputSchema for t in tools
            )
            assert (await c.call_tool("do_it_observe", {})).content[
                1
            ].mimeType == "image/jpeg"
            assert (await c.call_tool("do_it_set_mode", {"mode": "drive"})).isError
            q = dict(name="ok", kind="predicate", instructions="Ready?")
            assert (
                "probability"
                in (await c.call_tool("do_it_decide", {"questions": [q]})).content[0].text
            )
            acted = await c.call_tool("do_it_act", {"lines": ['type "sudo test"']})
            assert "denied" in json.loads(acted.content[0].text)["results"][0]
            assert acted.content[1].mimeType == "image/jpeg"  # no observe needed after acting
            assert (await c.call_tool("do_it_act", {"lines": ["click 500 500"]})).isError
            result = await c.call_tool("do_it_run_task", {"text": "hello"})
            key = json.loads(result.content[0].text)["task_id"]
            await until(ws, "computer.commands")
            assert not (await c.call_tool("do_it_stop", {})).isError
            assert (
                "stopped"
                in (await c.call_tool("do_it_task_status", {"id": key})).content[0].text
            )
            assert "hello" in (await c.call_tool("do_it_tasks", {})).content[0].text

    asyncio.run(run())


def test_fallback_starts_capture_and_simulates(monkeypatch, tmp_path):
    from do_it.mcp import Bridge
    from do_it.capture.capturer import Capturer
    from do_it.types import DisplayGeometry, Frame

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("do_it.mcp.socket_path", lambda _: "unused")
    monkeypatch.setattr(
        "do_it.mcp.load_config", lambda: Config(provider="fake", decider="fake")
    )
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    monkeypatch.setattr("do_it.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("do_it.capture.backends.make_backend", lambda *_: None)

    def fake_start(self):
        self.ring.push(Frame(frame()[13:], 128, 96, 0, display=display))
        return self

    monkeypatch.setattr(Capturer, "start", fake_start)

    async def run():
        bridge = Bridge()
        try:
            assert (await bridge.call("observe"))["mode"] == "dry-run"
            assert "simulated" in (await bridge.call("act", lines=["click 2 3"]))[0]
            for mode in ("background", "drive"):
                with pytest.raises(ValueError):
                    await bridge.call("set_mode", mode=mode)
        finally:
            await bridge.close()

    asyncio.run(run())


class Recorder(DryRunBackend):
    name = "recorder"


class QuietUser:
    def __init__(self):
        self.stopped = False
        self.error = None  # set when the keyboard watcher dies, as UserInputMonitor does

    def stop(self):
        self.stopped = True


def live_bridge(monkeypatch, tmp_path, user):
    from do_it.mcp import Bridge
    from do_it.capture.capturer import Capturer
    from do_it.server.session import Session as S
    from do_it.types import DisplayGeometry, Frame

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("do_it.mcp.load_config", lambda: Config(provider="fake", decider="fake"))
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    monkeypatch.setattr("do_it.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("do_it.capture.backends.make_backend", lambda *_: None)
    monkeypatch.setattr("do_it.linux.portal.close_shared", lambda: None)
    monkeypatch.setattr(Capturer, "start", lambda self: (self.ring.push(Frame(frame()[13:], 128, 96, 0, display=display)), self)[1])
    monkeypatch.setattr(Capturer, "stop", lambda self: None)
    hand = Recorder()

    async def start_drive(self):
        self.monitor, self.input = user, hand
        self.port.use(hand)

    monkeypatch.setattr(S, "start_drive", start_drive)
    return Bridge(drive=True), hand


linux_only = pytest.mark.skipif(not __import__("sys").platform.startswith("linux"), reason="mcp --live is Linux only")


@linux_only
def test_live_mcp_clicks_for_real(monkeypatch, tmp_path):
    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            assert (await bridge.call("observe"))["mode"] == "drive"
            out = await bridge.call("act", lines=["click 2 3"])
            assert "simulated" not in out[0]
            assert [e.kind for e in hand.posted if e.kind != "sleep"][-2:] == ["mouse_down", "mouse_up"]
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_live_mcp_user_input_takes_over_a_running_act(monkeypatch, tmp_path):
    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            work = asyncio.create_task(bridge.call("act", lines=["wait 2000", "click 2 3"]))
            await asyncio.sleep(0.2)
            from do_it.control import Cause, Interrupt, Source

            bridge.local.on_input(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))  # the watcher saw the mouse
            try:
                out = await asyncio.wait_for(work, 1)
            except ValueError as exc:  # the stop reached the job first
                assert "interrupted" in str(exc)
            else:  # the wait's own slice saw the dead lease first: it ends at once either way
                assert out == ["wait 2000 (error: the user took over)"]
            assert not any(e.kind == "mouse_down" for e in hand.posted)
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_live_mcp_esc_twice_stops_until_the_owners_next_call(monkeypatch, tmp_path):
    from dataclasses import replace

    from do_it.control import Cause, Interrupt, Phase, Source

    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            s = bridge.local
            s.on_input(Cause(Interrupt.STOP, Source.ESC_TWICE, time.monotonic()))
            s.on_input(Cause(Interrupt.TAKEOVER, Source.KEYBOARD, time.monotonic()))
            await asyncio.sleep(0.05)
            with pytest.raises(ValueError, match="Esc twice"):
                await bridge.call("set_mode", mode="drive")
            assert s.authority.state.phase is Phase.STOPPED and hand.posted == []
            s.ring.push(replace(s.ring.newest(), t=s.clock.now()))
            await bridge.call("act", lines=["click 2 3"])
            assert any(e.kind == "mouse_down" for e in hand.posted)
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_live_mcp_close_releases_input_and_watcher(monkeypatch, tmp_path):
    user = QuietUser()

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, user)
        await bridge.call("observe")
        await bridge.close()

    asyncio.run(run())
    assert user.stopped


def test_confirmation_approval_and_task_events(monkeypatch):
    # A background task needs a non-scripted planner (fake: runs in dry-run only),
    # so stand one in under a real-looking spec.
    monkeypatch.setattr("do_it.server.session.get_provider", lambda *_: FakeProvider())

    async def run():
        async with client("background") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            work = asyncio.create_task(s.call("act", lines=["press cmd+q"]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["mode"] == "background" and c["frame_seq"] == 17
            await ack(ws, c)
            assert (await work) == ["press cmd+q (ok)"]
            task = s.tasks.add("one")
            await send(ws, "task.dismiss", task_id=task.id)
            await until(ws, "task.updated", state="stopped")
            await send(ws, "task.activate", task_id=task.id)
            await until(ws, "task.updated", state="active")
            await until(ws, "computer.commands")
            await send(ws, "task.finish", task_id=task.id)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_malformed_media_does_not_end_session():
    async def run():
        async with client() as (ws, s):
            for bad in (
                b"bad",
                HEADER.pack(1, float("nan"), 18) + frame(18)[HEADER.size:],
                '{"type":"client.state","data":{"held":null}}',
                '{"type":"client.state","data":[]}',
                "[" * 2000 + "]" * 2000,
                frame(16),
                HEADER.pack(2, 1, 2) + b"x",
                HEADER.pack(1, 1, 18) + b"bad",
            ):
                await ws.send(bad)
                await until(ws, "error", code="bad_event")
            await ws.send(frame(18))
            await send(ws, "input.text.append", text="continue")
            assert (await until(ws, "computer.commands"))["cmds"][0]["seq"] == 18

    asyncio.run(run())


def test_inspect_overlay_and_say():
    async def run():
        async with client() as (ws, s):
            result = asyncio.create_task(
                s.call("act", lines=["inspect 1 2 30 40", 'say "look"'])
            )
            ink = await until(ws, "ink.draw", shape="rect")
            assert ink["params"]["w"] == 30
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "say", text="look")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            assert len(await result) == 2

    asyncio.run(run())


def _settle_session(monkeypatch):
    from do_it.types import Frame

    monkeypatch.setattr("do_it.server.session.REMOTE_SETTLE_QUIET_S", 0.1)
    monkeypatch.setattr("do_it.server.session.REMOTE_SETTLE_MAX_S", 0.6)
    s = Session(Config())
    s.ring.push(Frame(b"old", 8, 8, s.clock.now()))
    return s, Frame


def test_act_answers_with_the_screen_once_it_settles(monkeypatch):
    async def run():
        s, Frame = _settle_session(monkeypatch)
        since = s.clock.now()

        async def page_loads():
            await asyncio.sleep(0.05)
            s.ring.push(Frame(b"loading", 8, 8, s.clock.now(), changed=True))
            await asyncio.sleep(0.05)
            s.ring.push(Frame(b"loaded", 8, 8, s.clock.now(), changed=True))
            for _ in range(10):  # the capturer confirms the screen is unchanged
                await asyncio.sleep(0.03)
                s.ring.newest().meta["verified_t"] = s.clock.now()

        loading = asyncio.create_task(page_loads())
        await s.settled(since)
        assert s.ring.newest().jpeg == b"loaded"
        assert s.clock.now() - s.ring.last_changed_t >= 0.1
        await loading

    asyncio.run(run())


def test_settle_gives_up_on_a_screen_that_keeps_changing(monkeypatch):
    async def run():
        s, Frame = _settle_session(monkeypatch)
        since = s.clock.now()

        async def video():
            while True:
                await asyncio.sleep(0.03)
                s.ring.push(Frame(b"frame", 8, 8, s.clock.now(), changed=True))

        playing = asyncio.create_task(video())
        t0 = asyncio.get_running_loop().time()
        await s.settled(since)
        assert 0.55 <= asyncio.get_running_loop().time() - t0 < 0.9
        playing.cancel()

    asyncio.run(run())


@linux_only
def test_a_cancelled_share_dialog_is_reported_and_asked_once_more(monkeypatch):
    from do_it.linux import portal

    async def run():
        monkeypatch.setattr(portal, "_refused", portal.PortalError("SelectSources was cancelled in the desktop's dialog"))
        s = Session(Config())
        with pytest.raises(ValueError, match="cancelled.*opens once more"):
            await s.first_frame()
        assert portal.refused() is None  # the capturer's next grab asks again

    asyncio.run(run())


def test_the_first_frame_waits_for_the_share_dialog(monkeypatch):
    from do_it.types import Frame

    async def run():
        s = Session(Config())

        async def user_picks_a_monitor():
            await asyncio.sleep(0.3)
            s.ring.push(Frame(b"screen", 8, 8, s.clock.now()))

        picking = asyncio.create_task(user_picks_a_monitor())
        await s.first_frame()
        assert s.ring.newest().jpeg == b"screen"
        await picking

    asyncio.run(run())


@linux_only
def test_act_says_which_line_it_cannot_run_and_why(monkeypatch, tmp_path):
    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            # What Claude Code wrote to scroll the launcher in the first live test.
            with pytest.raises(ValueError, match=r"scroll 64 60 down 5.*scroll needs X Y DX DY"):
                await bridge.call("act", lines=["wait 10", "scroll 64 60 down 5"])
            assert hand.posted == []
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_observe_and_act_tell_where_the_windows_are(monkeypatch, tmp_path):
    def summary(keys):
        return {"windows": ['firefox "Mozilla Firefox" on 4 (newest)'], **({"keys": ["super+4: Workspace 4"]} if keys else {})}

    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: "/run/hypr/x/.socket.sock")
    monkeypatch.setattr("do_it.linux.hyprland.summary", lambda path, keys: summary(keys))

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            assert (await bridge.call("observe"))["desk"] == summary(True)
            await bridge.call("act", lines=["wait 10"])
            assert (await bridge.call("observe", settle=True))["desk"] == summary(False)  # what act answers with
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_kde_observe_and_act_tell_where_the_windows_are(monkeypatch, tmp_path):
    def summary(keys):
        return {"windows": ['firefox "Mozilla Firefox" on 1 (newest)'], **({"keys": ["super+1: Switch to Desktop 1"]} if keys else {})}

    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: None)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr("do_it.linux.kwin.is_available", lambda: True)
    monkeypatch.setattr("do_it.linux.kwin.summary", lambda keys: summary(keys))

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            assert (await bridge.call("observe"))["desk"] == summary(True)
            await bridge.call("act", lines=["wait 10"])
            assert (await bridge.call("observe", settle=True))["desk"] == summary(False)
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_off_hyprland_observe_has_no_window_list(monkeypatch, tmp_path):
    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: None)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    monkeypatch.setattr("do_it.linux.kwin.is_available", lambda: False)

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            assert "desk" not in await bridge.call("observe")
        finally:
            await bridge.close()

    asyncio.run(run())


def timing_records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def mcp_click_and_look(monkeypatch, tmp_path):
    """observe, act(click), observe(settle): what do_it_act does for Claude Code."""
    import time

    monkeypatch.setattr("do_it.server.session.REMOTE_SETTLE_MAX_S", 0.1)

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            before = time.monotonic()
            await bridge.call("act", lines=["click 2 3"])
            await bridge.call("observe", settle=True)
            return before, time.monotonic(), bridge.local.ring.newest().seq
        finally:
            await bridge.close()

    return asyncio.run(run())


@linux_only
def test_do_it_timing_stamps_an_mcp_act_on_the_monotonic_clock(monkeypatch, tmp_path):
    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))
    before, after, seq = mcp_click_and_look(monkeypatch, tmp_path)
    first, act, settled = timing_records(log)
    assert (first["kind"], act["kind"], settled["kind"]) == ("observe", "act", "observe")
    assert first["settle"] is False and settled["settle"] is True
    assert first["received_mono"] <= first["returned_mono"] and first["jpeg_bytes"] > 0 and len(first["size"]) == 2
    (c,) = act["commands"]
    assert (c["verb"], c["verdict"], c["error"], act["mode"]) == ("click", "allow", None, "drive")
    assert before <= act["received_mono"] <= c["gate_start_mono"] <= c["gate_end_mono"] <= c["first_event_mono"]
    assert c["first_event_mono"] < c["last_event_mono"] <= settled["returned_mono"] <= after
    assert act["frame_seq"] == settled["frame_seq"] == seq
    assert act["frame_mono"] == settled["frame_mono"] < before  # the only frame, captured at session start


@linux_only
def test_without_do_it_timing_an_act_writes_no_timing_file(monkeypatch, tmp_path):
    monkeypatch.delenv("DO_IT_TIMING", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    mcp_click_and_look(monkeypatch, tmp_path)
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert not any("received_mono" in p.read_text(errors="replace") for p in files)


@linux_only
def test_without_the_app_a_takeover_pauses_until_the_owners_next_call(monkeypatch, tmp_path):
    from do_it.control import Cause, Interrupt, Phase, Source

    def no_hyprland(*_a, **_k):
        raise AssertionError("asked Hyprland")

    monkeypatch.setattr("do_it.linux.hyprland.ask", no_hyprland)

    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("act", lines=["click 2 3"])
            s = bridge.local
            for _ in range(3):
                s.on_input(Cause(Interrupt.TAKEOVER, Source.KEYBOARD, time.monotonic()))
            await asyncio.sleep(0.05)
            assert s.authority.state.phase is Phase.PAUSED
            hand.posted.clear()
            await bridge.call("act", lines=["click 2 3"])
            assert any(e.kind == "mouse_down" for e in hand.posted)
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_do_it_stop_stops_the_desk_like_the_stop_button(monkeypatch, tmp_path):
    from do_it.control import Phase, Source

    async def run():
        bridge, hand = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            s = bridge.local
            work = asyncio.create_task(bridge.call("act", lines=["wait 2000", "click 2 3"]))
            await asyncio.sleep(0.2)
            epoch = s.authority.epoch
            await bridge.call("stop")
            with pytest.raises(ValueError, match="interrupted"):
                await work
            st = s.authority.state
            assert st.phase is Phase.STOPPED and st.cause.source is Source.STOP_CALL and st.epoch > epoch
            assert not any(e.kind == "mouse_down" for e in hand.posted)
        finally:
            await bridge.close()

    asyncio.run(run())


@linux_only
def test_a_stop_ends_a_running_live_session(monkeypatch, tmp_path):
    from do_it.control import Cause, Interrupt, Source

    class Agent:
        backend = type("B", (), {"name": "stand-in"})()
        closed = False

        def cancel_tools(self):
            pass

        async def close(self):
            Agent.closed = True

        def summary(self):
            return {}

    async def run():
        bridge, _ = live_bridge(monkeypatch, tmp_path, QuietUser())
        try:
            await bridge.call("observe")
            bridge.local.live = Agent()
            bridge.local.on_input(Cause(Interrupt.STOP, Source.ESC_TWICE, time.monotonic()))
            for _ in range(50):
                if bridge.local.live is None:
                    break
                await asyncio.sleep(0.01)
            assert bridge.local.live is None and Agent.closed
        finally:
            await bridge.close()

    asyncio.run(run())


def test_a_yes_from_a_remote_user_never_overrides_an_unsafe_review(reviewer):
    reviewer.answer = lambda item: ("unsafe", "that is the wrong window")

    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["press cmd+q"]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            out = await work
            assert "denied" in out[0] and "wrong window" in out[0]

    asyncio.run(run())


def test_test_mode_applies_to_a_remote_session_too():
    async def run():
        async with client("background") as (ws, s):
            s.cfg.consequences = "never"
            out = await asyncio.wait_for(s.call("act", lines=['click 5 5 "Send"']), 3)
            assert "denied" in out[0] and "test mode" in out[0]

    asyncio.run(run())
