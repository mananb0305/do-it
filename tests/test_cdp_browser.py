"""Offline tests for Chromium CDP bridge, NocaController /browser/* routes, TaskStore checkpoints, and --verify."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from websockets.asyncio.server import serve

from do_it.decide.base import Answer
from do_it.linux import cdp, doctor
from do_it.noca import build_app
from do_it.safety.user_rules import Rule, compile_rules
from do_it.tasks import TaskStore
from test_noca_controller import _setup_fake_session


class _FakeCDPServer:
    """In-process fake Chromium /json/list HTTP server + CDP WebSocket server."""

    def __init__(self, tab_title="AmbitionBox Review", tab_url="https://www.ambitionbox.com/review"):
        self.tab_title = tab_title
        self.tab_url = tab_url
        self.calls: list[tuple[str, dict]] = []
        self.next_eval = None
        self.ws_port = 0
        self.http_port = 0
        self._stop = None
        self._ws_thread = None
        self._httpd = None

    async def __aenter__(self):
        ready = threading.Event()
        parent = self

        def run_ws():
            async def handler(ws):
                async for raw in ws:
                    req = json.loads(raw)
                    method, params = req["method"], req.get("params") or {}
                    parent.calls.append((method, params))
                    if method == "Runtime.evaluate":
                        expr = params.get("expression", "")
                        if callable(parent.next_eval):
                            val = parent.next_eval(expr)
                        else:
                            val = parent.next_eval
                        await ws.send(json.dumps({"id": req["id"], "result": {"result": {"value": val}}}))
                    elif method == "Page.navigate":
                        await ws.send(json.dumps({"id": req["id"], "result": {"frameId": "frame-1"}}))
                    elif method == "Input.dispatchMouseEvent":
                        await ws.send(json.dumps({"id": req["id"], "result": {}}))
                    else:
                        await ws.send(json.dumps({"id": req["id"], "result": {}}))

            async def main():
                parent._stop = asyncio.Event()
                async with serve(handler, "127.0.0.1", 0) as srv:
                    parent.ws_port = srv.sockets[0].getsockname()[1]
                    ready.set()
                    await parent._stop.wait()

            asyncio.run(main())

        self._ws_thread = threading.Thread(target=run_ws, daemon=True)
        self._ws_thread.start()
        assert ready.wait(5)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self_h):
                if self_h.path == "/json/list":
                    body = json.dumps([
                        {"id": "dev-1", "type": "other", "url": "devtools://devtools/bundled/inspector.html", "webSocketDebuggerUrl": f"ws://127.0.0.1:{parent.ws_port}/devtools/page/dev-1"},
                        {"id": "tab-1", "type": "page", "title": parent.tab_title, "url": parent.tab_url, "webSocketDebuggerUrl": f"ws://127.0.0.1:{parent.ws_port}/devtools/page/tab-1"},
                    ]).encode()
                    self_h.send_response(200)
                    self_h.send_header("Content-Type", "application/json")
                    self_h.end_headers()
                    self_h.wfile.write(body)
                else:
                    self_h.send_response(404)
                    self_h.end_headers()

            def log_message(self_h, *_a):
                pass

        self._httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.http_port = self._httpd.server_port
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    async def __aexit__(self, *_a):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._stop:
            self._stop.set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"


def test_cdp_discovery_fill_click_navigate_and_safety(monkeypatch, tmp_path):
    async def run():
        async with _FakeCDPServer() as fake:
            tabs = await cdp.list_tabs(fake.url)
            assert [t["id"] for t in tabs] == ["tab-1"]  # devtools filtered out

            fake.next_eval = {"url": fake.tab_url, "title": fake.tab_title, "elements": [
                {"idx": 0, "tag": "textarea", "label": "Likes", "sensitive": False},
            ]}
            snap = await cdp.snapshot_elements(tabs[0]["ws_url"])
            assert snap["elements"][0]["label"] == "Likes"

            fake.next_eval = {"ok": True, "label": "Likes", "length": 14}
            res = await cdp.fill_element(tabs[0]["ws_url"], "Likes", "On time salary")
            assert res == {"filled": True, "label": "Likes", "length": 14}

            # Sensitive password field & AWS-like secret refused
            fake.next_eval = {"ok": False, "refused": "refused to fill password or sensitive field"}
            with pytest.raises(cdp.CdpRefused, match="password"):
                await cdp.fill_element(tabs[0]["ws_url"], "#password", "hunter2")
            with pytest.raises(cdp.CdpRefused, match="secret"):
                await cdp.fill_element(tabs[0]["ws_url"], "Bio", "AKIAABCDEFGHIJKLMNOP")

            # Click dispatches mousePressed + mouseReleased
            fake.next_eval = {"ok": True, "x": 320, "y": 410, "label": "Next"}
            clicked = await cdp.click_element(tabs[0]["ws_url"], "Next")
            assert clicked == {"clicked": True, "label": "Next", "x": 320.0, "y": 410.0}
            mouse_types = [p["type"] for m, p in fake.calls if m == "Input.dispatchMouseEvent"]
            assert mouse_types == ["mousePressed", "mouseReleased"]

            # Navigate validates http/https only
            nav = await cdp.navigate(tabs[0]["ws_url"], "https://example.com")
            assert nav["navigated"] is True
            with pytest.raises(cdp.CdpRefused):
                await cdp.navigate(tabs[0]["ws_url"], "file:///etc/passwd")
            with pytest.raises(cdp.CdpRefused):
                await cdp.navigate(tabs[0]["ws_url"], "javascript:alert(1)")

    asyncio.run(run())


def test_noca_browser_routes_enforce_auth_dry_run_rules_and_idempotency(monkeypatch, tmp_path):
    async def run():
        async with _FakeCDPServer() as fake:
            bridge, _hand, _desk = _setup_fake_session(monkeypatch, tmp_path)
            token = "B" * 32
            app = build_app(bridge, token=token, require_auth=True)
            headers = {"Authorization": f"Bearer {token}"}

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                tabs_r = await c.get("/browser/tabs", headers=headers, params={"cdp_url": fake.url})
                assert tabs_r.status_code == 200 and tabs_r.json()["data"]["tabs"][0]["id"] == "tab-1"

                fake.next_eval = {"ok": True, "label": "Likes", "length": 5}
                r1 = await c.post("/browser/fill", headers=headers, json={
                    "cdp_url": fake.url, "target": "Likes", "value": "Great", "idempotency_key": "fill-1",
                })
                assert r1.status_code == 200 and r1.json()["data"]["filled"] is True
                evals_after_first = sum(1 for m, _ in fake.calls if m == "Runtime.evaluate")

                # Repeated idempotency_key replays cleanly without another CDP WebSocket call
                r2 = await c.post("/browser/fill", headers=headers, json={
                    "cdp_url": fake.url, "target": "Likes", "value": "Great", "idempotency_key": "fill-1",
                })
                assert r2.status_code == 200
                assert sum(1 for m, _ in fake.calls if m == "Runtime.evaluate") == evals_after_first

                # UserRules on browser tab title & URL blocks navigate & fill with 403
                bridge.local.safeguard.use_rules(
                    compile_rules([{"text": "Never touch Gmail or WhatsApp", "on": True}], ())
                )
                nav_blocked = await c.post("/browser/navigate", headers=headers, json={
                    "cdp_url": fake.url, "url": "https://web.whatsapp.com",
                })
                assert nav_blocked.status_code == 403 and nav_blocked.json()["error"]["code"] == "action_refused"
                fake.tab_title = "Inbox - Gmail"
                blocked = await c.post("/browser/fill", headers=headers, json={
                    "cdp_url": fake.url, "target": "Likes", "value": "Nope",
                })
                assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "action_refused"

                # Dry-run mode refuses live browser mutations
                bridge.local.safeguard.use_rules(compile_rules([], []))
                bridge.local.mode = "dry-run"
                dry = await c.post("/browser/click", headers=headers, json={
                    "cdp_url": fake.url, "target": "Next",
                })
                assert dry.status_code == 403
            await bridge.close()

    asyncio.run(run())


def test_doctor_detects_cdp_when_configured():
    async def run():
        async with _FakeCDPServer() as fake:
            row = doctor._chromium_cdp_row(fake.url)
            assert row == ("Chromium CDP", "ok", f"1 tab(s) at {fake.url}")

    asyncio.run(run())
    assert doctor._chromium_cdp_row("http://127.0.0.1:1")[0:2] == ("Chromium CDP", "off")


def test_task_store_checkpoints_cli_tasks_and_verify_outcome(tmp_path, capsys):
    from do_it.cli import cmd_tasks, verify_task_outcome
    from argparse import Namespace

    db = tmp_path / "tasks.sqlite"
    store = TaskStore(db, session="sess-1")
    t = store.add("Post review", activate=True)
    store.checkpoint("run_complete", {"turns": 2}, task_id=t.id)
    store.done(t.id)
    hist = store.history(t.id)
    assert len(hist) == 3 and hist[1]["kind"] == "checkpoint"

    class FakeDecider:
        def __init__(self, prob, reason):
            self.prob, self.reason = prob, reason

        async def decide(self, questions, *, text="", images=(), state=None):
            return [Answer(questions[0].name, questions[0].kind, probability=self.prob, reason=self.reason)]

    ans_ok = asyncio.run(verify_task_outcome(FakeDecider(0.95, "visible on page"), "Post review", "typed", [], store))
    ans_bad = asyncio.run(verify_task_outcome(FakeDecider(0.15, "field still empty"), "Post review", "typed", [], store))
    assert ans_ok.probability == 0.95 and ans_bad.probability == 0.15
    assert any(h["kind"] == "checkpoint" and "verify" in h["text"] for h in store.history())
    store.close()

    rc = cmd_tasks(Namespace(db=str(db), limit=10, json=True, config=None))
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tasks"][0]["title"] == "Post review" and out["tasks"][0]["status"] == "done"
    assert len(out["history"]) >= 4
