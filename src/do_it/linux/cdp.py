"""Lightweight Chrome DevTools Protocol (CDP) client over httpx + websockets.

Gives Do It and NOCA direct DOM inspection, instant React-safe form filling,
and navigation in Chromium/Chrome without external dependencies or requiring
`--force-renderer-accessibility`.
"""
from __future__ import annotations

import json
import os
from urllib.parse import urlparse

import httpx

from ..safety.rules import secret_in

DEFAULT_CDP_URL = "http://127.0.0.1:9222"
SENSITIVE_AUTOCOMPLETE = frozenset({
    "current-password",
    "new-password",
    "cc-number",
    "cc-csc",
    "cc-exp",
    "one-time-code",
})
MAX_ELEMENTS = 120


class CdpError(RuntimeError):
    """CDP endpoint or command failure."""


class CdpRefused(PermissionError):
    """Safety policy refused a CDP browser operation."""


def resolve_cdp_url(explicit: str | None = None, *, default_if_unset: bool = False) -> str | None:
    """Return validated CDP HTTP base URL, or None when unset and default_if_unset is False."""
    raw = (explicit if explicit is not None else os.environ.get("DO_IT_CDP_URL", "")).strip()
    if not raw:
        raw = DEFAULT_CDP_URL if default_if_unset else ""
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid CDP URL {raw!r}: expected http://host:port")
    return raw.rstrip("/")


def check_navigation_url(url: str) -> str:
    """Allow only http/https navigation URLs."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise CdpRefused(f"refused navigation URL {url!r}: only http/https URLs are allowed")
    return raw


def check_fill_safety(value: str) -> None:
    """Block secret/key/card/password strings matching Do It's secret rules."""
    if not isinstance(value, str):
        raise ValueError("`value` must be a string")
    if secret_in(value):
        raise CdpRefused("refused to type secret, token, or card-like string into browser")


def _parse_tabs(raw, base_url: str) -> list[dict]:
    if not isinstance(raw, list):
        raise CdpError(f"Unexpected CDP /json/list response from {base_url}")
    tabs = []
    for item in raw:
        if not isinstance(item, dict) or item.get("type") != "page":
            continue
        tab_url = str(item.get("url") or "")
        ws_url = str(item.get("webSocketDebuggerUrl") or "")
        if not ws_url or tab_url.startswith("devtools://"):
            continue
        tabs.append({
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or ""),
            "url": tab_url,
            "ws_url": ws_url,
        })
    return tabs


def list_tabs_sync(base_url: str, *, timeout: float = 0.4) -> list[dict]:
    """Synchronously list open page targets (for doctor checks)."""
    url = resolve_cdp_url(base_url)
    if not url:
        raise CdpError("CDP URL is not configured")
    try:
        resp = httpx.get(f"{url}/json/list", timeout=timeout)
        resp.raise_for_status()
        raw = resp.json()
    except Exception as exc:
        raise CdpError(f"Chromium CDP unreachable at {url}: {exc}") from exc
    return _parse_tabs(raw, url)


async def list_tabs(base_url: str, *, timeout: float = 1.5) -> list[dict]:
    """Discover open page targets from a running Chromium `--remote-debugging-port` instance."""
    url = resolve_cdp_url(base_url)
    if not url:
        raise CdpError("CDP URL is not configured")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{url}/json/list")
            resp.raise_for_status()
            raw = resp.json()
    except Exception as exc:
        raise CdpError(f"Chromium CDP unreachable at {url}: {exc}") from exc
    return _parse_tabs(raw, url)


def pick_tab(tabs: list[dict], *, tab_id: str | None = None, url_match: str | None = None) -> dict:
    """Select matching tab by ID or URL substring, or return the first active page tab."""
    if not tabs:
        raise CdpError("no open browser tabs found on CDP")
    if tab_id:
        for tab in tabs:
            if tab["id"] == tab_id:
                return tab
        raise CdpError(f"browser tab {tab_id!r} not found")
    if url_match:
        needle = url_match.lower()
        for tab in tabs:
            if needle in tab["url"].lower() or needle in tab["title"].lower():
                return tab
        raise CdpError(f"no browser tab matching {url_match!r}")
    return tabs[0]


async def cdp_call(ws_url: str, method: str, params: dict | None = None, *, timeout: float = 5.0) -> dict:
    """Execute one CDP protocol method over WebSocket and return its `result` dict."""
    from websockets.asyncio.client import connect

    msg_id = 1
    payload = json.dumps({"id": msg_id, "method": method, "params": params or {}})
    try:
        async with connect(ws_url, open_timeout=timeout, close_timeout=1.0, max_size=8 << 20) as ws:
            await ws.send(payload)
            while True:
                raw = await ws.recv()
                msg = json.loads(raw)
                if msg.get("id") != msg_id:
                    continue
                if "error" in msg:
                    err = msg["error"]
                    raise CdpError(f"CDP {method} failed: {err.get('message', err)}")
                return msg.get("result") or {}
    except CdpError:
        raise
    except Exception as exc:
        raise CdpError(f"CDP WebSocket {method} failed: {exc}") from exc


async def cdp_eval(ws_url: str, expression: str, *, await_promise: bool = False, timeout: float = 5.0):
    """Evaluate JavaScript in the target tab and return the unwrapped value."""
    res = await cdp_call(
        ws_url,
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True, "awaitPromise": await_promise},
        timeout=timeout,
    )
    if "exceptionDetails" in res:
        detail = res["exceptionDetails"]
        text = ((detail.get("exception") or {}).get("description")) or detail.get("text") or "JS evaluation error"
        raise CdpError(text)
    return (res.get("result") or {}).get("value")


_SNAPSHOT_JS = """(() => {
  const MAX = %d;
  const nodes = Array.from(document.querySelectorAll(
    'a[href], button, input, textarea, select, [role="button"], [role="textbox"], [contenteditable="true"]'
  ));
  const out = [];
  for (const el of nodes) {
    if (out.length >= MAX) break;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || (tag === 'textarea' ? 'textarea' : '')).toLowerCase();
    const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
    const sensitive = inputType === 'password' || %s.includes(auto);
    const aria = el.getAttribute('aria-label') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const name = el.getAttribute('name') || '';
    let labelText = '';
    if (el.id) {
      const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (lbl) labelText = (lbl.innerText || '').trim();
    }
    const text = (el.innerText || el.value || '').trim();
    const label = aria || labelText || placeholder || name || (tag === 'a' || tag === 'button' ? text : '') || el.id || tag;
    const rawVal = tag === 'input' || tag === 'textarea' || tag === 'select' ? (el.value || '') : (el.isContentEditable ? (el.innerText || '') : '');
    out.push({
      idx: out.length,
      tag,
      role: el.getAttribute('role') || '',
      input_type: inputType,
      id: el.id || '',
      name,
      label: String(label).slice(0, 120),
      placeholder: String(placeholder).slice(0, 120),
      value_preview: sensitive ? '[redacted]' : String(rawVal).slice(0, 120),
      sensitive,
      disabled: Boolean(el.disabled),
      rect: { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) },
    });
  }
  return { url: location.href, title: document.title, elements: out };
})()""" % (MAX_ELEMENTS, json.dumps(sorted(SENSITIVE_AUTOCOMPLETE)))


_FIND_ELEMENT_JS = """((target, sensitiveAuto) => {
  const nodes = Array.from(document.querySelectorAll(
    'a[href], button, input, textarea, select, [role="button"], [role="textbox"], [contenteditable="true"]'
  )).filter(el => {
    const r = el.getBoundingClientRect();
    const s = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  });
  let el = null;
  if (typeof target === 'number' || (typeof target === 'string' && /^\\d+$/.test(target))) {
    el = nodes[Number(target)] || null;
  }
  if (!el && typeof target === 'string') {
    try { el = document.querySelector(target); } catch (_) {}
  }
  if (!el && typeof target === 'string') {
    const q = target.toLowerCase();
    el = nodes.find(n => {
      const aria = (n.getAttribute('aria-label') || '').toLowerCase();
      const ph = (n.getAttribute('placeholder') || '').toLowerCase();
      const nm = (n.getAttribute('name') || '').toLowerCase();
      const txt = (n.innerText || '').toLowerCase();
      return aria.includes(q) || ph.includes(q) || nm.includes(q) || txt.includes(q);
    }) || null;
  }
  if (!el) return { found: false };
  const inputType = (el.getAttribute('type') || '').toLowerCase();
  const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
  const sensitive = inputType === 'password' || sensitiveAuto.includes(auto);
  el.scrollIntoView({ block: 'center', inline: 'center' });
  const r = el.getBoundingClientRect();
  return {
    found: true,
    sensitive,
    disabled: Boolean(el.disabled),
    tag: el.tagName.toLowerCase(),
    contentEditable: Boolean(el.isContentEditable),
    label: el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || (el.innerText || '').trim().slice(0, 80) || el.tagName.toLowerCase(),
    x: Math.round(r.left + r.width / 2),
    y: Math.round(r.top + r.height / 2),
    targetRef: el,
  };
})"""


async def snapshot_elements(ws_url: str, *, timeout: float = 5.0) -> dict:
    """Return `{url, title, elements}` of visible interactive DOM controls."""
    data = await cdp_eval(ws_url, _SNAPSHOT_JS, timeout=timeout)
    return data if isinstance(data, dict) else {"url": "", "title": "", "elements": []}


async def fill_element(ws_url: str, target: str | int, value: str, *, timeout: float = 5.0) -> dict:
    """Fill an input/textarea/contenteditable element cleanly (React setter safe), refusing sensitive fields."""
    check_fill_safety(value)
    js = f"""(() => {{
      const find = {_FIND_ELEMENT_JS};
      const found = find({json.dumps(target)}, {json.dumps(sorted(SENSITIVE_AUTOCOMPLETE))});
      if (!found.found) return {{ ok: false, error: 'element_not_found' }};
      if (found.sensitive) return {{ ok: false, refused: 'refused to fill password or sensitive field' }};
      if (found.disabled) return {{ ok: false, refused: 'target element is disabled' }};
      const el = found.targetRef;
      el.focus();
      const val = {json.dumps(value)};
      if (found.contentEditable) {{
        el.textContent = val;
        el.dispatchEvent(new InputEvent('input', {{ bubbles: true, data: val, inputType: 'insertText' }}));
        el.dispatchEvent(new Event('change', {{ bubbles: true }}));
      }} else {{
        const proto = el.tagName === 'TEXTAREA'
          ? HTMLTextAreaElement.prototype
          : (el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype);
        const desc = Object.getOwnPropertyDescriptor(proto, 'value');
        if (desc && desc.set) desc.set.call(el, val);
        else el.value = val;
        el.dispatchEvent(new Event('input', {{ bubbles: true }}));
        el.dispatchEvent(new Event('change', {{ bubbles: true }}));
      }}
      return {{ ok: true, label: found.label, length: val.length }};
    }})()"""
    res = await cdp_eval(ws_url, js, timeout=timeout)
    if not isinstance(res, dict):
        raise CdpError("invalid response from browser fill")
    if res.get("refused"):
        raise CdpRefused(res["refused"])
    if not res.get("ok"):
        raise CdpError(f"element not found: {target!r}")
    return {"filled": True, "label": res.get("label", ""), "length": res.get("length", len(value))}


async def click_element(ws_url: str, target: str | int, *, timeout: float = 5.0) -> dict:
    """Click an element matching selector, index, or label using CDP pointer events."""
    js = f"""(() => {{
      const find = {_FIND_ELEMENT_JS};
      const found = find({json.dumps(target)}, {json.dumps(sorted(SENSITIVE_AUTOCOMPLETE))});
      if (!found.found) return {{ ok: false }};
      if (found.disabled) return {{ ok: false, refused: 'target element is disabled' }};
      return {{ ok: true, x: found.x, y: found.y, label: found.label }};
    }})()"""
    info = await cdp_eval(ws_url, js, timeout=timeout)
    if not isinstance(info, dict):
        raise CdpError("invalid response locating element")
    if info.get("refused"):
        raise CdpRefused(info["refused"])
    if not info.get("ok"):
        raise CdpError(f"element not found: {target!r}")
    x, y = float(info["x"]), float(info["y"])
    await cdp_call(ws_url, "Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1}, timeout=timeout)
    await cdp_call(ws_url, "Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1}, timeout=timeout)
    return {"clicked": True, "label": info.get("label", ""), "x": x, "y": y}


async def navigate(ws_url: str, url: str, *, timeout: float = 10.0) -> dict:
    """Navigate the target tab to a validated http/https URL."""
    safe_url = check_navigation_url(url)
    res = await cdp_call(ws_url, "Page.navigate", {"url": safe_url}, timeout=timeout)
    if res.get("errorText"):
        raise CdpError(f"navigation failed: {res['errorText']}")
    return {"navigated": True, "url": safe_url, "frameId": res.get("frameId", "")}
