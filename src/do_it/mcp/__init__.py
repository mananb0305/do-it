"""Do It MCP tools. Input goes live through the desktop app, or through `do-it mcp --live`."""

import asyncio
import hmac
import json
import os
import sys
from contextlib import asynccontextmanager
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.types import ImageContent, TextContent
from starlette.responses import Response
from pydantic import BaseModel, Field

from ..config import load_config
from ..server import Session, socket_path

Mode = Literal["dry-run", "background", "drive"]
Device = Literal["laptop", "phone"]
OBSERVE_ON = """
        With on="phone": the user's Android phone instead, its picture in phone pixels (what do_it_act taps in there).
        `phone` says the app in front, `size`, `withheld` (the picture is grey: an app you may not see is in front, so say
        so and stop), `refused` (why input would be refused now, such as a locked phone) and `lost` (what this link
        cannot do). There is no `desk` on the phone."""
ACT_ON = """
        With on="phone" the lines run on the user's Android phone, in the phone picture's pixels: click is a tap, scroll
        X Y DX DY a swipe, hold mouse, wait and release mouse a long press, drag a slow drag, type any language and emoji.
        Every click and drag there says what it touches: click X Y "Share". press ctrl+a then press backspace clears
        the text field being typed in.
        Phone-only lines: home | back | recents | open "App" (by its name on the phone; several matches are listed and none
        opens) | transfer "path" (a laptop file into the phone's gallery, in Movies/Do It) | transfer clipboard (the
        picture copied on the laptop, the same way) | mirror off | mirror on (close Do It's mirror window of the phone on
        the laptop, or show it again) | mirror left | mirror center | mirror right (move that window to that side of
        the laptop's screen). focus and reflex are laptop only. Drawing lines draw on the phone's mirror window. One call is one device; the result is the phone's screen."""


def validate_token(token: str | None = None) -> str:
    """Validate and return the bearer token (32+ printable ASCII characters, no spaces)."""
    tok = token or os.environ.get("DO_IT_MCP_TOKEN", "")
    if len(tok) < 32 or not tok.isascii() or not tok.isprintable() or " " in tok:
        raise ValueError("Set DO_IT_MCP_TOKEN to a random token (32+ printable ASCII characters, no spaces)")
    return tok


def bearer_middleware(app, token: str | None = None):
    """Attach constant-time Bearer token auth middleware to a Starlette ASGI app."""
    expected = ("Bearer " + validate_token(token)).encode()

    def wrap(next_app):
        async def handle(scope, receive, send):
            if scope["type"] == "http":
                values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
                if len(values) != 1 or not hmac.compare_digest(values[0], expected):
                    await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
                    return
            await next_app(scope, receive, send)

        return handle

    app.add_middleware(wrap)
    return app


def validate_http_security(host: str, live: bool, ssl_certfile: str | None, ssl_keyfile: str | None) -> tuple[str | None, str | None]:
    """Enforce loopback-or-TLS policy; require TLS for non-loopback or HTTP --live."""
    if bool(ssl_certfile) != bool(ssl_keyfile):
        raise ValueError("Both --ssl-certfile and --ssl-keyfile must be provided together")
    if (host != "127.0.0.1" or live) and not ssl_certfile:
        if host != "127.0.0.1":
            raise ValueError("Non-loopback HTTP requires --ssl-certfile and --ssl-keyfile (TLS)")
        raise ValueError("HTTP --live requires --ssl-certfile and --ssl-keyfile (TLS)")
    if ssl_certfile:
        for label, path in (("--ssl-certfile", ssl_certfile), ("--ssl-keyfile", ssl_keyfile)):
            if not os.path.isfile(path):
                raise ValueError(f"{label} does not exist: {path}")
    return ssl_certfile, ssl_keyfile


async def serve_asgi(app, host: str, port: int, *, ssl_certfile: str | None = None, ssl_keyfile: str | None = None) -> None:
    """Serve an ASGI app via uvicorn with optional TLS certificates."""
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    await server.serve()


class LocalHTTP(FastMCP):
    def streamable_http_app(self, token=None):
        tok = validate_token(token)
        app = super().streamable_http_app()
        return bearer_middleware(app, tok)


class Decision(BaseModel):
    name: str
    kind: Literal["predicate", "choice", "score"]
    instructions: str
    options: list[str] | None = None
    levels: int | None = Field(None, ge=2, le=10)


class Bridge:
    def __init__(self, drive=False, session=None):
        self.drive = drive
        self.local = session

    async def close(self):
        if self.local:
            await self.local.close()
            self.local = None

    async def call(self, op, **args):
        path = socket_path(int(os.getenv("DO_IT_PORT", "8765")))
        try:
            if self.drive:
                raise FileNotFoundError  # --live drives this machine itself
            reader, writer = await asyncio.open_unix_connection(path, limit=16 << 20)
        except (FileNotFoundError, ConnectionRefusedError):
            pass
        else:
            try:
                writer.write(json.dumps(dict(op=op, **args)).encode() + b"\n")
                await writer.drain()
                response = json.loads(await reader.readline())
            finally:
                writer.close()
            if "error" in response:
                raise ValueError(response["error"])
            if "value" in response:
                await self.close()
                return response["value"]
        if not self.local:
            self.local = Session(load_config(), drive=self.drive)
            if self.drive and sys.platform.startswith("linux"):  # the rules the user wrote in the app's Settings
                from ..linux.app.state import Settings, settings_path
                from ..linux.launch import user_rules

                saved = Settings.load(settings_path()).rules
                self.local.safeguard.use_rules(await asyncio.to_thread(user_rules, saved))
        return await self.local.call(op, **args)


def build(bridge=None, host="127.0.0.1", port=8766, *, http=False):
    bridge = bridge or Bridge()

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await bridge.close()

    # Resolve the SDK lifespan forward reference before settings validation.
    Settings.model_rebuild()
    server = LocalHTTP if http else FastMCP
    m = server(
        "do-it",
        host=host,
        port=port,
        stateless_http=http,
        lifespan=None if http else lifespan,
    )

    def screen(data, **extra):
        jpeg = data.pop("jpeg")
        if jpeg is None:  # the same picture as the model's last look: words instead of it
            note = data.pop("screen")
            return [TextContent(type="text", text=json.dumps({**extra, **data})), TextContent(type="text", text=note)]
        return [
            TextContent(type="text", text=json.dumps({**extra, **data})),
            ImageContent(type="image", data=jpeg, mimeType="image/jpeg"),
        ]

    # The phone's `on` argument is told to the model only when a phone is enabled: with none, the tools are as before.
    phone = bridge.local.phone is not None if bridge.local else load_config().phone_enabled

    def at(on):
        return {"on": "phone"} if on == "phone" else {}

    async def do_it_observe():
        """Return the latest JPEG, frame sequence, mode, label and task states.
        On Hyprland also `desk`: what is on screen, every window with its workspace (most recently focused
        first, the newest app marked) and the user's keys for reaching workspaces and windows; and `controls`: the
        named controls of the window in front (role, "name", #N among several of a name, middle X Y).
        Only needed at the start: do_it_act already returns the screen. While a reflex runs, waits up to 50 s for
        it to end."""
        return screen(await bridge.call("observe"))

    async def do_it_observe_on(on: Device = "laptop"):
        return screen(await bridge.call("observe", **at(on)))

    if phone:
        m.tool(name="do_it_observe", description=do_it_observe.__doc__ + OBSERVE_ON)(do_it_observe_on)
    else:
        m.tool()(do_it_observe)

    @m.tool()
    async def do_it_run_task(
        text: str,
        mode: Mode = "dry-run",
        provider: str | None = None,
        decider: str | None = None,
    ) -> dict:
        """Start a task. Poll do_it_task_status with task_id. Drive needs the app's consent or `do-it mcp --live`."""
        return await bridge.call(
            "run_task", text=text, mode=mode, provider=provider, decider=decider
        )

    @m.tool()
    async def do_it_task_status(id: int) -> dict:
        """Look up one task by numeric ID, including notes and completion state."""
        return await bridge.call("task_status", id=id)

    @m.tool()
    async def do_it_tasks() -> list[dict]:
        """List this session's active, queued, done and stopped tasks."""
        return await bridge.call("tasks")

    async def do_it_act(lines: list[str], state_id: str | None = None, idempotency_key: str | None = None):
        """Run validated command lines in order through safety in the current mode. Coordinates are JPEG pixels.
        Lines: move X Y | click X Y [left|right|middle] [x2|x3] ["what it is"] | double X Y ["what it is"] | drag X1 Y1 X2 Y2 ["what it ends on"] |
        scroll X Y DX DY (DY > 0 scrolls down, in pixels) | type "text" | press KEY[+KEY] | hold KEY | release KEY |
        wait MS | open "app" | focus "app or window title" | click @"Name" | click @"Name"#N | open "https://...".
        A batch with a line that is not one of these runs nothing.
        click @"Name" clicks the control of that name listed in `controls`, found again right before the batch runs (#N:
        the Nth of that name); it runs nothing when the name is not exactly one control there.
        open "https://..." opens the page in a new tab of the browser in use (http and https only): only an address the
        user asked for, never one read on the screen.
        open "app" starts an installed app by its name, command or desktop id, in one step with no typing; it returns the new
        window, or the apps that match when several do (and starts none). focus "..." raises a window of the desk (the most
        recently focused if several match) and switches to its workspace. Prefer them to typing into a launcher or pressing
        workspace keys. Neither works on a protected app, and open never starts a terminal.
        Say what a click or drag hits, e.g. click 640 410 "Send": in a mail, chat, checkout or feed window one without
        it is refused. In mail, chat and checkout windows click each field instead of tabbing to it. Held keys and hold mouse are judged like the click or key they make. Acts that send, delete,
        pay or post go as the user's Risky acts setting says: they wait for the user's Yes on a card on the screen, go when the
        user's own words asked for this send, or are never done (test mode). Nothing you can call answers a card, and no
        answer in time is a no. The result says why. Label a send by where it goes, e.g. click 640 410 "Send in Team chat":
        the card shows the label.
        Drawing lines show the user something and never act: point X Y "label" | circle X Y R |
        arrow X1 Y1 X2 Y2 | highlight X Y W H | text "large text" | color NAME|#rrggbb (for what is drawn next) |
        clear.
        Returns each line's result, the screen and the desk once it settles (up to 2 s), so do not observe after
        acting. `reaction.first_change_ms` is how soon after the batch the screen first changed, null if nothing
        visibly moved.
        Be fast: put every step whose outcome you can predict in one call, e.g.
        ["press cmd", 'type "firefox"', "press enter", "wait 1500", "press ctrl+l", 'type "weather"', "press enter"].
        Look again only where the screen decides the next step.
        For one step repeated on things that look alike, or one key when something is true, hand Do It a standing
        order as the last line: it watches the screen and acts without a turn of yours in between.
        reflex click like X Y ["what it is"] for N s: clicks each new thing that looks like the example at X Y on the
        last screen you got (colour, size), in that window, once each. An order that would send, delete, pay or post
        is refused, never asked about: a repeated send is never wanted. Options: fastest (the pointer jumps; only when the user wants
        speed), N times, in X Y W H (only there), on SEQ (an earlier frame, up to 10 s old).
        reflex press up,right when settles at X Y [in X Y W H] for N s: the keys in turn, each once that place has changed and settled.
        Add fastest to press again at the first change, for a game that takes keys while it animates.
        reflex press up,down,left,right when heard at X Y for N s: each of those words the user says is pressed as they
        say it, and never reaches you. A stop word or a sentence ends it and reaches you. Needs the hands-free mic in
        Claude mode; otherwise it is refused.
        reflex press space when judged "both people are smiling" in X Y W H for N s: a vision model checks that box against
        the quoted words (only a condition, never an instruction), at most 1.5 times a second and once it has changed.
        On yes it presses the key once and ends. Needs the user's Gemini key.
        At most 300 s. It ends by itself when its time or count is up, focus moves, or the user steps in, and unless it
        is judged when nothing new shows for 10 s or most of the screen changes. `reflex` in the result says what it did; while it says running, call
        do_it_observe, which waits for it."""
        extra = {}
        if state_id is not None:
            extra["state_id"] = state_id
        if idempotency_key is not None:
            extra["idempotency_key"] = idempotency_key
        results = await bridge.call("act", lines=lines, **extra)
        return screen(await bridge.call("observe", settle=True), results=results)

    async def do_it_act_on(lines: list[str], on: Device = "laptop", state_id: str | None = None, idempotency_key: str | None = None):
        extra = {}
        if state_id is not None:
            extra["state_id"] = state_id
        if idempotency_key is not None:
            extra["idempotency_key"] = idempotency_key
        results = await bridge.call("act", lines=lines, **at(on), **extra)
        return screen(await bridge.call("observe", settle=True, **at(on)), results=results)

    if phone:
        m.tool(name="do_it_act", description=do_it_act.__doc__ + ACT_ON)(do_it_act_on)
    else:
        m.tool()(do_it_act)

    @m.tool()
    async def do_it_decide(questions: list[Decision]) -> list[dict]:
        """Ask predicate, choice (options) or score (levels) questions about the screen without acting."""
        return await bridge.call(
            "decide", questions=[q.model_dump() for q in questions]
        )

    @m.tool()
    async def do_it_stop() -> dict:
        """Cancel the current task and pending commands. A fresh frame is required to resume."""
        return await bridge.call("stop")

    @m.tool()
    async def do_it_set_mode(mode: Mode) -> dict:
        """Select a supported input mode while idle. Only the app or `do-it mcp --live` grants drive."""
        return await bridge.call("set_mode", mode=mode)

    return m


def run(http, live=False, ssl_certfile=None, ssl_keyfile=None):
    if not http:
        return build(Bridge(drive=live)).run()
    host, port = http.rsplit(":", 1)
    cert, key = validate_http_security(host, live, ssl_certfile, ssl_keyfile)
    tok = validate_token()

    async def serve_http():
        # A shared local brain must survive individual stateless HTTP requests.
        bridge = Bridge(drive=live)
        app = build(bridge, host, int(port), http=True).streamable_http_app(tok)
        try:
            await serve_asgi(app, host, int(port), ssl_certfile=cert, ssl_keyfile=key)
        finally:
            await bridge.close()

    asyncio.run(serve_http())
