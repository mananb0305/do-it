"""Offline tests for state_id binding, idempotency LRU, TLS MCP gating, and NocaController REST routes."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from do_it.capture.capturer import Capturer
from do_it.config import Config
from do_it.linux.guard import Desk, Window
from do_it.mcp import Bridge, validate_http_security, validate_token
from do_it.noca import build_app
from do_it.server.session import IDEMPOTENCY_MAX, Session, StaleStateError, mint_state_id, parse_state_id
from do_it.types import DisplayGeometry, Frame
from test_server import QuietUser, Recorder, frame


def _setup_fake_session(monkeypatch, tmp_path, active_win=("chromium", "AmbitionBox", "win-1")):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("do_it.mcp.socket_path", lambda _: "unused")
    monkeypatch.setattr("do_it.mcp.load_config", lambda: Config(provider="fake", decider="fake"))
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    monkeypatch.setattr("do_it.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("do_it.capture.backends.make_backend", lambda *_: None)
    monkeypatch.setattr("do_it.linux.portal.close_shared", lambda: None)
    monkeypatch.setattr(Capturer, "start", lambda self: (self.ring.push(Frame(frame()[13:], 128, 96, 0, display=display)), self)[1])
    monkeypatch.setattr(Capturer, "stop", lambda self: None)

    state = {"active": active_win}
    hand = Recorder()

    class FakeGuard:
        def __call__(self, *_a, **_k):
            return None

        def desk(self):
            cls, title, wid = state["active"]
            w = Window((cls,), 0, 0, 128, 96, id=wid, title=title)
            return Desk((cls,), (w,), focus=w)

    async def start_drive(self):
        self.monitor, self.input = QuietUser(), hand
        self.port.use(hand)
        self.port.guard = FakeGuard()

    monkeypatch.setattr(Session, "start_drive", start_drive)
    return Bridge(drive=True), hand, state


def test_state_id_roundtrip_and_invalid_rejected():
    sid = mint_state_id("desktop", 42, "win:123 abc", 1920, 1080)
    assert parse_state_id(sid) == ("desktop", 42, 1920, 1080, "win:123 abc")
    for bad in ("bad", "other:1:10x10:", "desktop:nan:10x10:", "desktop:1:bad:", "desktop:1:10x10:%%%"):
        with pytest.raises(StaleStateError):
            parse_state_id(bad)


def test_bearer_token_and_tls_policy(tmp_path):
    cert = tmp_path / "c.pem"
    key = tmp_path / "k.pem"
    cert.write_text("cert")
    key.write_text("key")

    with pytest.raises(ValueError, match="DO_IT_MCP_TOKEN"):
        validate_token("too-short")
    with pytest.raises(ValueError, match="no spaces"):
        validate_token("a" * 20 + " " + "b" * 15)
    assert validate_token("A" * 32) == "A" * 32

    assert validate_http_security("127.0.0.1", False, None, None) == (None, None)
    with pytest.raises(ValueError, match="HTTP --live requires"):
        validate_http_security("127.0.0.1", True, None, None)
    with pytest.raises(ValueError, match="Non-loopback HTTP requires"):
        validate_http_security("0.0.0.0", False, None, None)
    with pytest.raises(ValueError, match="provided together"):
        validate_http_security("127.0.0.1", True, str(cert), None)
    assert validate_http_security("0.0.0.0", True, str(cert), str(key)) == (str(cert), str(key))


def test_noca_auth_roots_screenshot_stale_state_and_idempotency(monkeypatch, tmp_path):
    bridge, hand, desk_state = _setup_fake_session(monkeypatch, tmp_path)
    token = "T" * 32
    app = build_app(bridge, token=token, require_auth=True)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            # 1. Unauthenticated / bad token -> 401
            assert (await c.get("/health/ready")).status_code == 401
            assert (await c.get("/health/ready", headers={"Authorization": "Bearer wrong"})).status_code == 401

            headers = {"Authorization": f"Bearer {token}"}
            ready = await c.get("/health/ready", headers=headers)
            assert ready.status_code == 200 and ready.json()["status"] == "ready"

            # 2. Screenshot mints state_id & root discovery shows foreground window
            shot = await c.get("/screenshot/", headers=headers)
            assert shot.status_code == 200
            state = shot.json()["data"]["state"]
            sid = state["header"]["state_id"]
            assert sid.startswith("desktop:") and state["image_b64"]

            wins = await c.get("/accessibility/windows", headers=headers)
            assert wins.status_code == 200
            roots = wins.json()["data"]["roots"]
            assert len(roots) == 1 and roots[0]["focused"] and roots[0]["title"] == "AmbitionBox"

            # 3. Matching state_id types text; idempotency_key replays without duplicate keystrokes
            r1 = await c.post("/keyboard/type", headers=headers, json={
                "state_id": sid, "idempotency_key": "k-1", "text": "Hi!",
            })
            assert r1.status_code == 200
            before_count = len(hand.posted)
            assert before_count > 0

            r2 = await c.post("/keyboard/type", headers=headers, json={
                "state_id": sid, "idempotency_key": "k-1", "text": "Hi!",
            })
            assert r2.status_code == 200 and len(hand.posted) == before_count
            assert r2.json()["data"]["results"] == r1.json()["data"]["results"]

            # 4. Foreground window changes -> old state_id fails with 409 without clicking
            desk_state["active"] = ("konsole", "Terminal", "win-2")
            stale = await c.post("/pointer/click", headers=headers, json={
                "state_id": sid, "x": 10, "y": 20, "label": "Submit",
            })
            assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_state"
            assert len(hand.posted) == before_count
        await bridge.close()

    asyncio.run(run())


def test_session_idempotency_cache_is_bounded(monkeypatch, tmp_path):
    bridge, hand, _ = _setup_fake_session(monkeypatch, tmp_path)

    async def run():
        obs = await bridge.call("observe")
        sid = obs["state_id"]
        for i in range(IDEMPOTENCY_MAX + 5):
            await bridge.call("act", lines=["wait 1"], state_id=sid, idempotency_key=f"k-{i}")
        assert len(bridge.local._idempotency) == IDEMPOTENCY_MAX
        await bridge.close()

    asyncio.run(run())
