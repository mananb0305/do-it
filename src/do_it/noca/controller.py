"""NVIDIA NOCA Computer Controller adapter over Do It's Bridge/Session.

Exposes NOCA's state-bound HTTPS computer surface (/health/ready, /accessibility/roots,
/accessibility/windows, /screenshot/, /accessibility/snapshot, /keyboard/*, /pointer/*)
backed by Do It's native KDE Plasma 6 Wayland, Hyprland, X11, and Android Phone engine,
with Safeguard, protected_apps, and Esc-Esc hardware safety enforced on every call.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import sys
import uuid
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ..commands import quote
from ..linux.cdp import CdpError, CdpRefused
from ..mcp import Bridge, bearer_middleware, serve_asgi, validate_http_security, validate_token
from ..server.session import InFlightError, StaleStateError

VALID_BUTTONS = frozenset({"left", "right", "middle"})


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _device_args(root_id: str | None) -> dict:
    return {"on": "phone"} if root_id == "phone:android" else {}


def _filter_roots(roots: list[dict], *, kind: str | None = None, app: str | None = None, q: str | None = None) -> list[dict]:
    out = roots
    if kind:
        out = [r for r in out if r.get("kind") == kind]
    if app:
        needle = app.lower()
        out = [r for r in out if any(needle in n.lower() for n in r.get("names") or [])]
    if q:
        needle = q.lower()
        out = [r for r in out if needle in (r.get("title") or "").lower()
               or any(needle in n.lower() for n in r.get("names") or [])]
    return out


def _err(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **extra}}, status_code=status)


def _act_error(exc: Exception) -> JSONResponse:
    msg = str(exc) or exc.__class__.__name__
    if isinstance(exc, StaleStateError):
        return _err(409, "stale_state", msg)
    if isinstance(exc, InFlightError):
        return _err(409, "in_flight", msg)
    if isinstance(exc, (CdpRefused, PermissionError)):
        return _err(403, "action_refused", msg)
    if isinstance(exc, CdpError):
        return _err(502, "browser_error", msg)
    lower = msg.lower()
    if any(tok in lower for tok in ("protected", "refused", "dry-run", "dry run", "consent", "not allowed", "not granted")):
        return _err(403, "action_refused", msg)
    return _err(400, "invalid_action", msg)


async def _json_body(request: Request) -> dict | JSONResponse:
    try:
        data = await request.json()
    except Exception:
        return _err(400, "invalid_json", "Request body must be valid JSON")
    if not isinstance(data, dict):
        return _err(400, "invalid_json", "Request body must be a JSON object")
    return data


class NocaController:
    """State-bound NOCA Computer Controller backed by Do It Bridge."""

    def __init__(self, bridge: Bridge) -> None:
        self.bridge = bridge
        self.service_instance_id = f"do-it-noca-{uuid.uuid4().hex[:12]}"

    def _state_header(self, obs: dict, root_id: str | None = None) -> dict:
        device = "phone" if "phone" in obs else "desktop"
        resolved_root = root_id or ("phone:android" if device == "phone" else "desktop:display")
        now = dt.datetime.now(dt.timezone.utc)
        return {
            "state_id": obs.get("state_id", ""),
            "lane": "visual",
            "root_id": resolved_root,
            "device": device,
            "seq": obs.get("seq", 0),
            "created_at": now.isoformat(),
            "expires_at": (now + dt.timedelta(seconds=60)).isoformat(),
            "service_instance_id": self.service_instance_id,
        }

    async def health_ready(self, _request: Request) -> JSONResponse:
        desk_kind = "other"
        if sys.platform.startswith("linux"):
            from ..linux import desktop

            desk_kind = desktop()
        return JSONResponse({
            "status": "ready",
            "service": "do-it-noca",
            "service_instance_id": self.service_instance_id,
            "desktop": desk_kind,
            "timestamp": _utc_now(),
        })

    async def accessibility_roots(self, request: Request) -> JSONResponse:
        roots = await self.bridge.call("roots")
        filtered = _filter_roots(
            roots,
            app=request.query_params.get("app"),
            q=request.query_params.get("q"),
        )
        return JSONResponse({"data": {"roots": filtered}})

    async def accessibility_windows(self, request: Request) -> JSONResponse:
        roots = await self.bridge.call("roots")
        filtered = _filter_roots(
            roots,
            kind="window",
            app=request.query_params.get("app"),
            q=request.query_params.get("q"),
        )
        return JSONResponse({"data": {"roots": filtered}})

    async def screenshot(self, request: Request) -> JSONResponse:
        root_id = request.query_params.get("root_id")
        try:
            obs = await self.bridge.call("observe", **_device_args(root_id))
        except Exception as exc:
            return _err(503, "capture_unavailable", str(exc))
        size = obs.get("size") or (obs.get("phone") or {}).get("size")
        return JSONResponse({
            "data": {
                "state": {
                    "header": self._state_header(obs, root_id=root_id),
                    "image_b64": obs.get("jpeg"),
                    "mime_type": "image/jpeg",
                    "size": size,
                    "screen": obs.get("screen"),
                }
            }
        })

    async def accessibility_snapshot(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        root_id = body.get("root_id")
        try:
            obs = await self.bridge.call("observe", **_device_args(root_id))
        except Exception as exc:
            return _err(503, "snapshot_unavailable", str(exc))
        return JSONResponse({
            "data": {
                "state": {
                    "header": {**self._state_header(obs, root_id=root_id), "lane": "semantic"},
                    "controls": obs.get("controls", []),
                    "desk": obs.get("desk"),
                    "phone": obs.get("phone"),
                }
            }
        })

    async def _run_act(self, lines: list[str], body: dict) -> JSONResponse:
        extra: dict = {**_device_args(body.get("root_id"))}
        if body.get("state_id") is not None:
            extra["state_id"] = body["state_id"]
        if body.get("idempotency_key") is not None:
            extra["idempotency_key"] = body["idempotency_key"]
        try:
            results = await self.bridge.call("act", lines=lines, **extra)
        except Exception as exc:
            return _act_error(exc)
        for line in results or []:
            if isinstance(line, str) and line.startswith(("refused", "protected")):
                return _err(403, "action_refused", line, results=results)
        obs = await self.bridge.call("observe", settle=True, **_device_args(body.get("root_id")))
        return JSONResponse({
            "data": {
                "results": results,
                "state": {"header": self._state_header(obs, root_id=body.get("root_id"))},
                "reaction": obs.get("reaction"),
            }
        })

    async def keyboard_type(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        text = body.get("text")
        if not isinstance(text, str) or not text:
            return _err(400, "invalid_action", "`text` must be a non-empty string")
        return await self._run_act([f"type {quote(text)}"], body)

    async def keyboard_press(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        keys = body.get("keys")
        if isinstance(keys, list):
            combo = "+".join(str(k).strip().lower() for k in keys if str(k).strip())
        elif isinstance(keys, str):
            combo = keys.strip().lower()
        else:
            combo = ""
        if not combo or any(ch.isspace() for ch in combo):
            return _err(400, "invalid_action", "`keys` must be a non-empty key name or plus-separated combo")
        return await self._run_act([f"press {combo}"], body)

    async def pointer_click(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        try:
            x = int(round(float(body["x"])))
            y = int(round(float(body["y"])))
        except (KeyError, TypeError, ValueError):
            return _err(400, "invalid_action", "Numeric `x` and `y` coordinates are required")
        button = str(body.get("button", "left")).lower()
        if button not in VALID_BUTTONS:
            return _err(400, "invalid_action", f"Unsupported button: {button!r}")
        count = int(body.get("count", 1))
        if count not in (1, 2, 3):
            return _err(400, "invalid_action", "`count` must be 1, 2, or 3")
        parts = ["click", str(x), str(y), button]
        if count > 1:
            parts.append(f"x{count}")
        if isinstance(body.get("label"), str) and body["label"].strip():
            parts.append(quote(body["label"].strip()))
        return await self._run_act([" ".join(parts)], body)

    async def browser_tabs(self, request: Request) -> JSONResponse:
        try:
            res = await self.bridge.call("browser_tabs", cdp_url=request.query_params.get("cdp_url"))
            return JSONResponse({"data": res})
        except Exception as exc:
            return _act_error(exc)

    async def browser_elements(self, request: Request) -> JSONResponse:
        body = await _json_body(request) if request.method == "POST" else dict(request.query_params)
        if isinstance(body, JSONResponse):
            return body
        try:
            res = await self.bridge.call(
                "browser_elements",
                cdp_url=body.get("cdp_url"),
                tab_id=body.get("tab_id"),
                url_match=body.get("url_match"),
            )
            return JSONResponse({"data": res})
        except Exception as exc:
            return _act_error(exc)

    async def browser_navigate(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        if not body.get("url"):
            return _err(400, "invalid_action", "`url` is required")
        try:
            res = await self.bridge.call("browser_navigate", **body)
            return JSONResponse({"data": res})
        except Exception as exc:
            return _act_error(exc)

    async def browser_fill(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        if body.get("target") is None or body.get("value") is None:
            return _err(400, "invalid_action", "`target` and `value` are required")
        try:
            res = await self.bridge.call("browser_fill", **body)
            return JSONResponse({"data": res})
        except Exception as exc:
            return _act_error(exc)

    async def browser_click(self, request: Request) -> JSONResponse:
        body = await _json_body(request)
        if isinstance(body, JSONResponse):
            return body
        if body.get("target") is None:
            return _err(400, "invalid_action", "`target` is required")
        try:
            res = await self.bridge.call("browser_click", **body)
            return JSONResponse({"data": res})
        except Exception as exc:
            return _act_error(exc)


def build_app(bridge: Bridge, *, token: str | None = None, require_auth: bool = True):
    controller = NocaController(bridge)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await bridge.close()

    routes = [
        Route("/health/ready", controller.health_ready, methods=["GET"]),
        Route("/accessibility/roots", controller.accessibility_roots, methods=["GET"]),
        Route("/accessibility/windows", controller.accessibility_windows, methods=["GET"]),
        Route("/screenshot/", controller.screenshot, methods=["GET"]),
        Route("/accessibility/snapshot", controller.accessibility_snapshot, methods=["POST"]),
        Route("/keyboard/type", controller.keyboard_type, methods=["POST"]),
        Route("/keyboard/press", controller.keyboard_press, methods=["POST"]),
        Route("/keyboard/hotkey", controller.keyboard_press, methods=["POST"]),
        Route("/pointer/click", controller.pointer_click, methods=["POST"]),
        Route("/browser/tabs", controller.browser_tabs, methods=["GET"]),
        Route("/browser/elements", controller.browser_elements, methods=["GET", "POST"]),
        Route("/browser/navigate", controller.browser_navigate, methods=["POST"]),
        Route("/browser/fill", controller.browser_fill, methods=["POST"]),
        Route("/browser/click", controller.browser_click, methods=["POST"]),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    if require_auth:
        return bearer_middleware(app, validate_token(token))
    return app


def run(host: str = "127.0.0.1", port: int = 8000, *, live: bool = False,
        ssl_certfile: str | None = None, ssl_keyfile: str | None = None, token: str | None = None) -> None:
    cert, key = validate_http_security(host, live, ssl_certfile, ssl_keyfile)
    tok = validate_token(token or os.environ.get("DO_IT_MCP_TOKEN"))

    async def _serve() -> None:
        bridge = Bridge(drive=live)
        app = build_app(bridge, token=tok, require_auth=True)
        await serve_asgi(app, host, port, ssl_certfile=cert, ssl_keyfile=key)

    asyncio.run(_serve())
