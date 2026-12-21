# Using Do It with NVIDIA NOCA (Wayland, KDE Plasma, Hyprland & Android)

[NVIDIA NOCA](https://github.com/NVIDIA/NOCA) ships an X11-only Linux computer controller (`x11.py` / `semantic.py`) with no Wayland, KDE KWin, Hyprland, or Android phone support.

Do It closes that gap in two ways:
1. **NOCA-compatible Computer Controller REST API (`do-it noca`):** Exposes `/health/ready`, `/accessibility/roots`, `/accessibility/windows`, `/screenshot/`, `/accessibility/snapshot`, `/keyboard/type`, `/keyboard/press`, and `/pointer/click` backed by Do It's KDE Plasma 6, Hyprland, X11, and Android (`adb` + `scrcpy`) engine.
2. **State-bound Streamable HTTP MCP (`do-it mcp --http`):** Every `do_it_observe` returns an opaque `state_id`, `do_it_act` accepts optional `state_id` (409 on window drift) and `idempotency_key` deduplication, and both HTTP/MCP and NOCA routes share constant-time Bearer auth + TLS certificate gating.

## Start with TLS & Bearer Token

Non-loopback binding and `--live` HTTP input injection require both `DO_IT_MCP_TOKEN` (32+ printable ASCII chars, no spaces) and TLS certificates (`--ssl-certfile`, `--ssl-keyfile`):

```bash
export DO_IT_MCP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

# Generate a local dev/sandbox cert if needed:
openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/doit.key -out /tmp/doit.crt -days 7 -subj "/CN=localhost"

# 1. Start NOCA-compatible Computer Controller on port 8000 (KDE / Hyprland / Android):
.venv/bin/do-it noca --host 127.0.0.1 --port 8000 --live \
  --ssl-certfile /tmp/doit.crt --ssl-keyfile /tmp/doit.key

# OR 2. Start Do It's Streamable HTTP MCP with TLS:
.venv/bin/do-it mcp --http 127.0.0.1:8766 --live \
  --ssl-certfile /tmp/doit.crt --ssl-keyfile /tmp/doit.key
```

Dry-run mode (`--live` omitted) runs on loopback `127.0.0.1` without TLS for offline testing.

## Wiring into NOCA `agent.toml` (MCP)

```toml
[[mcp_servers]]
name = "do-it"
transport = "streamable-http"
url = "https://127.0.0.1:8766/mcp"
bearer_token_env = "DO_IT_MCP_TOKEN"
```

## Direct HTTPS Computer Client (State-Bound)

```python
import os, ssl, httpx

trust = ssl.create_default_context(cafile="/tmp/doit.crt")
headers = {"Authorization": f"Bearer {os.environ['DO_IT_MCP_TOKEN']}"}

with httpx.Client(base_url="https://127.0.0.1:8000", verify=trust, headers=headers) as c:
    shot = c.get("/screenshot/").json()["data"]["state"]
    state_id = shot["header"]["state_id"]

    # Rejected with HTTP 409 if foreground window changes before act runs:
    c.post("/keyboard/type", json={
        "state_id": state_id,
        "idempotency_key": "req-001",
        "text": "Hello from NOCA on KDE Wayland!",
    }).raise_for_status()
```

Pass `?root_id=phone:android` on `/screenshot/` or `"root_id": "phone:android"` in action payloads to inspect and control your linked Android device under the same `Safeguard`, `protected_apps`, and `Esc Esc` kill switch.

## Chromium CDP Browser Bridge (Instant DOM & React Forms)

If Chromium/Chrome runs with `--remote-debugging-port=9222` (or `DO_IT_CDP_URL` is set), `do-it doctor` detects it automatically (`Chromium CDP: ok`) and `do-it noca` exposes NOCA-style `/browser/*` routes without requiring `--force-renderer-accessibility`:

- `GET /browser/tabs` — list open pages
- `GET /browser/elements` / `POST /browser/elements` — visible interactive DOM controls (password values redacted)
- `POST /browser/navigate` — `{"url": "https://..."}` (`http`/`https` only)
- `POST /browser/fill` — `{"target": "Likes", "value": "...", "state_id": "...", "idempotency_key": "..."}` (React-safe native value setter; refuses password/sensitive fields and secret patterns)
- `POST /browser/click` — `{"target": "Submit", ...}` (respects `--live`, `consequences`, and UserRules)

## Persisted Task Checkpoints & Post-Run Verification

```bash
# Run with an independent end-state check (step_done() predicate) before exit
.venv/bin/do-it run --live --verify --provider gemini:gemini-3.1-flash-lite --text "Open Chromium"

# Inspect persisted tasks and verification checkpoints stored under ~/.do-it/tasks.sqlite
.venv/bin/do-it tasks --json
```

