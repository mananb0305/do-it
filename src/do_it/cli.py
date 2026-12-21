"""do-it run | doctor | replay | bench"""
from __future__ import annotations

import argparse
import asyncio
import errno
import os
import sys
import time
from pathlib import Path

from . import __version__
from .config import Config, load_config, split_spec

DEFAULT_PING_MODELS = {
    "openai": "openai:gpt-6-luna",
    "anthropic": "anthropic:claude-haiku-5-5",
    "gemini": "gemini:gemini-3.1-flash-lite",
    "openrouter": "openrouter:google/gemini-3.1-flash-lite",
}


# --------------------------------------------------------------------- helpers
def _apply_key_envs(cfg: Config, pairs: list[str] | None) -> None:
    for pair in pairs or []:
        vendor, sep, env = pair.partition("=")
        if not sep or not env:
            raise SystemExit(f"--key-env expects VENDOR=ENV_NAME, got {pair!r}")
        cfg.set_key_env(vendor.strip().lower(), env.strip())


def _config_from_args(args) -> Config:
    overrides = {
        "provider": getattr(args, "provider", None),
        "decider": getattr(args, "decider", None),
        "max_turns": getattr(args, "max_turns", None),
        "fps": getattr(args, "fps", None),
        "display": getattr(args, "display", None),
        "stt": getattr(args, "stt", None),
        "runs_dir": getattr(args, "runs_dir", None),
        "cdp_url": getattr(args, "cdp_url", None),
    }
    cfg = load_config(getattr(args, "config", None), overrides)
    if getattr(args, "exclude_app", None):
        cfg.exclude_bundle_ids = list(cfg.exclude_bundle_ids) + list(args.exclude_app)
    _apply_key_envs(cfg, getattr(args, "key_env", None))
    return cfg


def _vendor_has_key(cfg: Config, spec: str) -> bool:
    vendor, rest = split_spec(spec)
    if vendor in {"local", "heuristic", "none", "fake"}:
        return True
    if vendor in {"openai", "openai-decisions", "decisions"}:
        return cfg.api_key("openai") is not None
    if vendor in {"jev", "typesafe"}:
        return cfg.api_key("typesafe") is not None
    if vendor == "structured":
        return _vendor_has_key(cfg, rest)
    if vendor in {"ollama", "lmstudio", "vllm", "openai-compatible"}:
        return True
    key_vendor = {
        "claude": "anthropic", "google": "gemini", "gemini-live": "gemini", "gemini-computer-use": "gemini",
    }.get(
        vendor, vendor
    )
    return cfg.api_key(key_vendor) is not None


# ---------------------------------------------------------------------- doctor
def _perm_checks() -> list[tuple[str, str, str]]:
    from .linux.doctor import checks

    return checks()


async def _ping(spec: str, cfg: Config) -> str:
    from .providers import get_provider
    from .providers.base import Message

    try:
        p = get_provider(spec, cfg)
        t0 = time.perf_counter()
        first = None
        text = ""
        async for chunk in p.stream([Message("user", "Reply with the single word: ok")], max_tokens=20):
            if first is None:
                first = (time.perf_counter() - t0) * 1000
            text += chunk
        total = (time.perf_counter() - t0) * 1000
        return f"ok  first token {first or 0:.0f} ms, total {total:.0f} ms, reply {text.strip()[:20]!r}"
    except Exception as exc:
        return f"FAIL {type(exc).__name__}: {str(exc)[:160]}"


async def _local_servers(cfg: Config) -> list[tuple[str, str]]:
    import httpx

    out = []
    async with httpx.AsyncClient(timeout=0.5) as c:
        for vendor in ("ollama", "lmstudio", "vllm"):
            url = cfg.base_url(vendor)
            try:
                r = await c.get(f"{url}/models")
                n = len(r.json().get("data", [])) if r.status_code == 200 else 0
                out.append((vendor, f"reachable at {url} ({n} models)"))
            except Exception:
                out.append((vendor, f"not running ({url})"))
    return out


KEY_ENV_FOR = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY",
               "openrouter": "OPENROUTER_API_KEY"}


def doctor_fixes(perms: list[tuple[str, str, str]], key_vendors: set[str], local_up: set[str], cfg: Config) -> list[str]:
    """Plain-word fixes for what `doctor` found. Empty list = nothing to fix."""
    from .linux.doctor import fix_for

    fixes: list[str] = []
    for name, status, _why in perms:
        if status != "ok" and (fix := fix_for(name)):
            fixes.append(fix)
    vendor, _ = split_spec(cfg.provider)
    usable = bool(key_vendors) or bool(local_up)
    if not usable:
        fixes.append("No model is reachable: no API key in the environment and no local server running. Pick one: "
                     "export OPENROUTER_API_KEY=... (one key, many models), or start Ollama (ollama serve). "
                     "To try it with no model at all: do-it run --provider fake:demo --text hi")
    elif not _vendor_has_key(cfg, cfg.provider):
        env = KEY_ENV_FOR.get(vendor, f"the {vendor} key")
        alt = next((DEFAULT_PING_MODELS[v] for v in DEFAULT_PING_MODELS if v in key_vendors), None)
        hint = f", or use a model you have a key for: --provider {alt}" if alt else ""
        fixes.append(f"The configured model {cfg.provider} needs {env}, which is not set. "
                     f"Export {env}=...{hint}.")
    return fixes


def doctor_notes(cfg: Config) -> list[str]:
    """Things that work but could be better. Not problems."""
    notes = []
    if not _vendor_has_key(cfg, cfg.decider):
        notes.append(f"The safety checker {cfg.decider} has no key, so the offline 'local' checker is used. "
                     "That works; set OPENAI_API_KEY for a smarter one.")
    return notes


def _port_open(host: str, port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def cmd_doctor(args) -> int:
    import json

    from .linux import desktop, session_type
    from .linux.doctor import notes as linux_notes

    cfg = _config_from_args(args)
    perms = _perm_checks()
    displays: list[dict] = []
    cursor_pos: tuple[float, float] | None = None
    cursor_err: str | None = None
    displays_err: str | None = None
    try:
        from .capture.displays import cursor_position, list_displays

        for d in list_displays():
            displays.append({
                "display_id": d.display_id,
                "main": d.is_main,
                "x": d.x,
                "y": d.y,
                "width_pt": d.width_pt,
                "height_pt": d.height_pt,
                "scale": d.scale,
            })
        try:
            cursor_pos = cursor_position()
        except Exception as exc:
            cursor_err = str(exc)
    except Exception as exc:
        displays_err = str(exc)

    vendors = ("openai", "anthropic", "gemini", "openrouter", "openai-compatible", "typesafe", "deepgram")
    key_sources = {vendor: cfg.api_key_source(vendor) for vendor in vendors}
    local = asyncio.run(_local_servers(cfg))
    brain_up = _port_open("127.0.0.1", 8765)
    pings: dict[str, str] = {}
    if args.ping:
        specs = args.ping_spec or [s for v, s in DEFAULT_PING_MODELS.items() if cfg.api_key(v)]
        for spec in specs:
            pings[spec] = asyncio.run(_ping(spec, cfg))

    keys = {v for v in KEY_ENV_FOR if cfg.api_key(v)}
    up = {v for v, s in local if s.startswith("reachable")}
    fixes = doctor_fixes(perms, keys, up, cfg)
    notes = doctor_notes(cfg) + linux_notes(perms)

    if getattr(args, "json", False):
        payload = {
            "version": __version__,
            "session": session_type(),
            "desktop": desktop(),
            "checks": [{"name": name, "status": status, "detail": why} for name, status, why in perms],
            "displays": displays,
            "keys": key_sources,
            "local_servers": {vendor: status for vendor, status in local},
            "configured": {"provider": cfg.provider, "decider": cfg.decider, "stt": cfg.stt},
            "brain_running": brain_up,
            "notes": notes,
            "fixes": fixes,
        }
        if args.ping:
            payload["ping"] = pings
        print(json.dumps(payload, indent=2))
        return 0

    print(f"do-it {__version__} doctor\n")
    print("Desktop access:")
    for name, status, why in perms:
        print(f"  {name:<17} {status:<14} {why}")
    if displays_err is not None:
        print(f"\nDisplays: error {displays_err}")
    else:
        print("\nDisplays:")
        for d in displays:
            main = " main" if d["main"] else ""
            print(f"  id {d['display_id']}{main}: origin ({d['x']:.0f},{d['y']:.0f}) "
                  f"{d['width_pt']:.0f}x{d['height_pt']:.0f} pt @{d['scale']:g}x")
        if cursor_pos is not None:
            print(f"  cursor at ({cursor_pos[0]:.0f},{cursor_pos[1]:.0f})")
        else:
            print(f"  cursor: unknown ({cursor_err}); display 0 means the main display")
    print("\nProvider keys (env var names only, values never printed):")
    for vendor in vendors:
        src = key_sources[vendor]
        status = f"found in ${src}" if src else "missing (" + " | ".join(cfg.key_envs.get(vendor, [])) + ")"
        print(f"  {vendor:<18} {status}")
    print("\nLocal OpenAI-compatible servers:")
    for vendor, status in local:
        print(f"  {vendor:<18} {status}")
    print(f"\nConfigured: provider={cfg.provider} decider={cfg.decider} stt={cfg.stt}")
    print("Brain on 127.0.0.1:8765: " + ("running" if brain_up else "not running (start one with: do-it serve)"))
    if args.ping:
        print("\nPing (tiny text request, a fraction of a cent each):")
        for spec, res in pings.items():
            print(f"  {spec:<40} {res}")
    for note in notes:
        print(f"\nNote: {note}")
    if not fixes:
        print("\nAll good. Try a safe dry run: do-it run --text \"open the Downloads folder\"")
    else:
        print(f"\nTo fix ({len(fixes)}):")
        for i, fix in enumerate(fixes, 1):
            print(f"  {i}. {fix}")
    return 0


# ------------------------------------------------------------------------- run
def _live_backend(cfg):
    from .linux.inject import make_guard, make_live_backend

    return make_live_backend(), make_guard(cfg.protected_apps)


async def _run_async(args, cfg: Config) -> int:
    from .act.port import Granted, InputPort
    from .act.events import DryRunBackend
    from .brain import Brain, BrainConfig, Printer, timing_table
    from .capture.backends import make_backend
    from .capture.capturer import Capturer
    from .capture.displays import cursor_position, pick_display
    from .capture.gate import ChangeGate
    from .capture.ring import FrameRing
    from .clock import SessionClock
    from .decide import get_decider
    from .providers import get_provider
    from .providers._http import aclose_all
    from .control import Asked, Authority, Interrupt, Phase
    from .safety.review import family_of
    from .safety.safeguard import Gate, Record, Safeguard
    from .tasks import TaskStore
    from .telemetry import Telemetry

    live = bool(args.live)
    clock = SessionClock()
    out = Printer(clock)
    tele = Telemetry(cfg.runs_dir, clock)
    out(f"do-it {__version__} | mode={'LIVE' if live else 'dry-run (nothing is injected)'} | session {tele.session_id}")

    provider = get_provider(cfg.provider, cfg)
    decider_spec = cfg.decider
    if not _vendor_has_key(cfg, decider_spec):
        out(f"decider {decider_spec}: key missing, using offline 'local' decider")
        decider_spec = "local"
    decider = get_decider(decider_spec, cfg)
    out(f"provider={provider.name} decider={getattr(decider, 'name', decider_spec)}")
    tele.event("session", version=__version__, live=live, provider=provider.name, decider=decider_spec,
               config={k: v for k, v in cfg.public_dict().items() if k not in {"key_envs", "base_urls"}})

    # The live backend comes first: on Wayland it opens the portal session
    # (one dialog) that the screen stream then shares.
    try:
        exec_backend, guard = _live_backend(cfg) if live else (DryRunBackend(), None)
    except Exception as exc:
        out(f"live input unavailable: {exc}")
        tele.close()
        return 2
    try:
        display = pick_display(cfg.display)
        backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    except Exception as exc:
        out(f"capture unavailable: {exc}")
        tele.close()
        return 2
    ring = FrameRing(cfg.ring_size)
    capturer = Capturer(
        backend, display, clock, ring, fps=cfg.fps, max_edge=cfg.max_edge, jpeg_quality=cfg.jpeg_quality,
        gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
    )
    out(f"capture: {backend.name} display {display.display_id} {display.width_pt:.0f}x{display.height_pt:.0f} pt "
        f"@{display.scale:g}x, <= {cfg.max_edge} px, {cfg.fps:g} fps max, change-gated")
    capturer.start()

    port = InputPort(exec_backend, guard, clock, live=live)
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    executor = Granted(port, authority)
    safeguard = Safeguard(cfg, Record(Path(cfg.data_dir) / "actions.log"))
    gate = Gate(safeguard, family_of(cfg.provider), live=live)
    tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session=tele.session_id)
    from .linux.atspi import element_chain

    brain = Brain(
        provider=provider, decider=decider, ring=ring, executor=executor, gate=gate, clock=clock,
        telemetry=tele, tasks=tasks, printer=out, cursor=cursor_position,
        ax_chain=element_chain,
        config=BrainConfig(max_turns=cfg.max_turns, max_seconds=cfg.max_seconds, max_tokens=cfg.max_tokens,
                           frames_per_turn=cfg.frames_per_turn, app_response_timeout_s=cfg.app_response_timeout_s,
                           coordinate_space=cfg.coordinate_space,
                           dry_run=not live, show_events=not args.quiet),
    )

    monitor = None
    if not args.no_tap:
        from .act.interrupt import UserInputMonitor

        def stopped(t):
            if t.after.phase in (Phase.STOPPED, Phase.PAUSED) and t.after.phase is not t.before.phase:
                out(f"{'KILL SWITCH: Esc x2' if t.after.phase is Phase.STOPPED else 'you took over'}, stopping")
                brain.halt("stopped by the user" if t.after.phase is Phase.STOPPED else "the user took over")

        authority.subscribe(stopped, asyncio.get_running_loop())

        def watch(cause):
            if live or cause.interrupt is Interrupt.STOP:
                authority.interrupt(cause)

        monitor = UserInputMonitor(watch).start()
        if monitor.error:
            out(f"warning: {monitor.error}; Esc x2 and user-input interruption are OFF")
            if live:
                out("refusing --live without the input tap (needs read access to /dev/input (the input group)). "
                    "Use --no-tap to override.")
                capturer.stop()
                return 2
        else:
            out(f"input tap on ({monitor.backend}): Esc twice within 1 s stops everything" + ("; your input ends the run" if live else ""))

    task_text = args.text
    voice_task = None
    try:
        if args.voice or args.voice_file:
            task_text = await _voice_start(args, cfg, decider, brain, out)
            if task_text is None:
                out("no utterance addressed to the agent; nothing to do")
                return 1
            voice_task = brain._voice_task  # type: ignore[attr-defined]
        if not task_text:
            out("nothing to do: pass --text or --voice/--voice-file")
            return 2
        out(f"task: {task_text}")
        recorded_task = tasks.add(task_text, activate=True)
        result = await brain.run(task_text)
        tasks.checkpoint("run_complete", {"status": result.status, "turns": result.turns, "summary": result.summary}, task_id=recorded_task.id)
        if (getattr(args, "verify", False) or cfg.verify) and live and result.status in {"done", "max_turns"}:
            ans = await verify_task_outcome(decider, task_text, result.summary, ring.latest(), tasks)
            if ans is not None:
                out(f"verify: probability={ans.probability} reason={ans.reason or 'n/a'}")
                if ans.probability is not None and ans.probability < 0.5:
                    result.status = "unverified"
                    result.error = f"post-run verification failed ({ans.probability:.2f}): {ans.reason or 'goal not visible'}"
        if result.status in {"done", "max_turns"}:
            tasks.done(recorded_task.id)
    except KeyboardInterrupt:
        brain.halt("Ctrl+C")
        raise
    finally:
        port.release_held()
        await safeguard.close()
        if hasattr(exec_backend, "close"):
            exec_backend.close()
        if guard is not None:
            guard.close()
        capturer.stop()
        if hasattr(backend, "stop"):
            backend.stop()
        if monitor:
            monitor.stop()
        from .linux.portal import close_shared

        close_shared()
        if voice_task:
            voice_task.cancel()
        await aclose_all()

    if result.status == "unverified":
        out(f"result: unverified after {result.turns} turn(s), {result.commands} command(s); "
            f"model claimed: {result.summary}")
        out(f"  why: {result.error}")
    else:
        out(f"result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"
            + (f": {result.summary}" if result.summary else "") + (f" [{result.error}]" if result.error else ""))
    print("\nPer-action clocks (ms): obs=observation net=transport inf=inference line=writing the line "
          "disp=dispatch app=app response fb=feedback")
    print(timing_table(result.timings))
    cs = capturer.stats
    print(f"\ncapture: {cs['grabs']} grabs, {cs['kept']} kept by change gate, last grab {cs['grab_ms']} ms, "
          f"encode {cs['encode_ms']} ms" + (f", errors {cs['errors']} ({capturer.last_error})" if cs["errors"] else ""))
    print(f"log: {tele.path}")
    tele.close()
    tasks.close()
    ok = {"done", "max_turns"} | ({"unverified"} if not live else set())  # dry-run cannot verify
    return 0 if result.status in ok else 1


async def _voice_start(args, cfg: Config, decider, brain, out):
    """Start the voice pipeline; return the first utterance addressed to us
    (possibly a partial, before the user finished speaking)."""
    from .audio import VoicePipeline, make_stt, mic_chunks, wav_chunks

    stt = make_stt(cfg.stt, cfg)
    first: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_intent(text: str) -> None:
        out(f"voice intent: {text!r}")
        brain.task_from_partial = True
        if not first.done():
            first.set_result(text)

    def on_final(text: str) -> None:
        out(f"voice final: {text!r}")
        brain.add_utterance(text)

    pipe = VoicePipeline(stt, decider, partial_every_s=cfg.partial_every_s, on_intent=on_intent, on_final=on_final)
    source = wav_chunks(args.voice_file, realtime=True) if args.voice_file else mic_chunks()
    out(f"voice: {'file ' + args.voice_file if args.voice_file else 'microphone'} -> VAD -> {stt.name}")

    async def run_pipe():
        await pipe.run(source)
        if not first.done():
            first.set_result(None)

    brain._voice_task = asyncio.create_task(run_pipe())  # type: ignore[attr-defined]
    return await first


async def verify_task_outcome(decider, task_text: str, summary: str, images, tasks=None):
    """Post-task evidence check (NOCA Assessor pattern) using Decide step_done()."""
    from .decide.base import step_done

    q = step_done()
    text = f"Goal: {task_text}\nObserved actions/summary: {summary or '(none)'}"
    try:
        answers = await decider.decide([q], text=text, images=images)
    except Exception as exc:
        if tasks is not None:
            tasks.checkpoint("verify_error", {"error": str(exc)})
        return None
    ans = answers[0] if answers else None
    if ans is not None and tasks is not None:
        tasks.checkpoint("verify", {"probability": ans.probability, "reason": ans.reason or ""})
    return ans


def cmd_run(args) -> int:
    cfg = _config_from_args(args)
    if args.live:
        if split_spec(cfg.provider)[0] == "fake":
            print(f"refusing --live: {cfg.provider} is a scripted model that does not look at the screen, "
                  "so it runs in dry-run only. Pick a real model for --live.")
            return 2
        cfg.dry_run = False
        if not args.yes_live:
            print(f"LIVE mode moves your mouse and types on this computer. Esc twice stops it.")
            if input("Type 'live' to continue: ").strip() != "live":
                print("aborted")
                return 2
    try:
        return asyncio.run(_run_async(args, cfg))
    except KeyboardInterrupt:
        print("\nstopped (Ctrl+C); held keys released")
        return 130


# ---------------------------------------------------------------------- replay
def cmd_replay(args) -> int:
    from .brain import timing_table
    from .clock import ActionTiming
    from .telemetry import read_run

    path = Path(args.run)
    if path.is_dir():
        files = sorted(path.glob("*.jsonl"))
        if not files:
            print(f"no runs in {path}")
            return 1
        path = files[-1]
    events = read_run(path)
    timings = []
    print(f"replay {path}")
    for ev in events:
        kind = ev["type"]
        if kind == "session":
            print(f"session: provider={ev.get('provider')} decider={ev.get('decider')} live={ev.get('live')}")
        elif kind == "turn":
            print(f"[{ev['t']:7.3f}] turn {ev['turn']} frame #{ev['frame_seq']}")
        elif kind == "turn_done":
            for line in (ev.get("text") or "").splitlines():
                if line.strip():
                    print(f"           | {line}")
        elif kind == "timing":
            fields = {k: ev.get(k) for k in ActionTiming.__dataclass_fields__}
            timings.append(ActionTiming(**fields))
        elif kind == "run_done":
            print(f"[{ev['t']:7.3f}] {ev['status']}: {ev.get('summary', '')}")
    if timings:
        print()
        print(timing_table(timings))
    return 0


# ----------------------------------------------------------------------- bench
def cmd_bench(args) -> int:
    from .capture.backends import make_backend
    from .capture.displays import pick_display
    from .capture.gate import encode_jpeg

    cfg = _config_from_args(args)
    display = pick_display(cfg.display)
    backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    grabs, encs, sizes = [], [], []
    for _ in range(args.n):
        t0 = time.perf_counter()
        img = backend.grab(display, cfg.max_edge)
        t1 = time.perf_counter()
        jpeg = encode_jpeg(img, cfg.jpeg_quality)
        t2 = time.perf_counter()
        grabs.append((t1 - t0) * 1000)
        encs.append((t2 - t1) * 1000)
        sizes.append(len(jpeg))
    med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
    print(f"capture {backend.name}: {img.width}x{img.height}, grab median {med(grabs):.1f} ms, "
          f"jpeg q{cfg.jpeg_quality} median {med(encs):.1f} ms, {med(sizes) // 1024} KB")
    if args.provider:
        for _ in range(args.provider_n):
            print(f"{args.provider}: {asyncio.run(_ping(args.provider, cfg))}")
    return 0


# ------------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="do-it", description="Voice-and-screen computer-use agent for Linux")
    p.add_argument("--version", action="version", version=f"do-it {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--config", help="TOML config path")
        sp.add_argument("--key-env", action="append", metavar="VENDOR=ENV",
                        help="read VENDOR's key from env var ENV (e.g. anthropic=MY_CLAUDE_KEY)")
        sp.add_argument("--display", type=int, help="0 = display under cursor (default), N = Nth display")
        sp.add_argument("--exclude-app", action="append", metavar="BUNDLE_ID", help="hide an app from capture")
        sp.add_argument("--capture-backend", default="auto",
                        choices=["auto", "mss", "pipewire", "spectacle", "grim", "gnome-screenshot", "portal"])

    r = sub.add_parser("run", help="run the agent loop")
    common(r)
    r.add_argument("--provider", help="vendor:model, e.g. openrouter:google/gemini-3.1-flash-lite")
    r.add_argument("--decider", help="local | openai:gpt-6-luna | structured:<provider> | jev")
    r.add_argument("--text", help="task text")
    r.add_argument("--voice", action="store_true", help="listen on the microphone")
    r.add_argument("--voice-file", help="use a 16-bit WAV file as the microphone")
    r.add_argument("--stt", help="speech-to-text spec, e.g. openai:gpt-4o-mini-transcribe")
    mode = r.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="print commands, inject nothing (default)")
    mode.add_argument("--live", action="store_true",
                      help="inject real input (XTEST on X11, Hyprland's virtual input or the RemoteDesktop portal on Wayland)")
    r.add_argument("--yes-live", action="store_true", help="skip the interactive live-mode confirmation")
    r.add_argument("--max-turns", type=int)
    r.add_argument("--fps", type=float)
    r.add_argument("--runs-dir")
    r.add_argument("--no-tap", action="store_true", help="do not install the listen-only input tap")
    r.add_argument("--quiet", action="store_true", help="hide mapped OS events")
    r.add_argument("--verify", action="store_true", help="verify end state after run completes using step_done()")
    r.add_argument("--cdp-url", help="optional Chromium CDP URL (e.g. http://127.0.0.1:9222)")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("doctor", help="check permissions, keys and providers")
    common(d)
    d.add_argument("--ping", action="store_true", help="send a tiny request to each provider with a key")
    d.add_argument("--ping-spec", action="append", help="provider spec to ping (repeatable)")
    d.add_argument("--json", action="store_true", help="print diagnostics as JSON")
    d.set_defaults(func=cmd_doctor)

    rp = sub.add_parser("replay", help="print a recorded run (JSONL) with its timing table")
    rp.add_argument("run", nargs="?", default="runs", help="run file or runs/ directory (latest)")
    rp.set_defaults(func=cmd_replay)

    b = sub.add_parser("bench", help="measure capture and provider latency")
    common(b)
    b.add_argument("target", nargs="?", default="capture", choices=["capture"])
    b.add_argument("-n", type=int, default=10)
    b.add_argument("--provider", help="also ping this provider")
    b.add_argument("--provider-n", type=int, default=3)
    b.set_defaults(func=cmd_bench)
    serve = sub.add_parser("serve", help="listen for v1 app sessions")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    for key in ("provider", "decider", "stt", "config"):
        serve.add_argument("--" + key)
    serve.add_argument("--runs-dir", help="write a JSONL timing log per app session here (local only)")
    serve.set_defaults(func=cmd_serve)
    mcp = sub.add_parser("mcp", help="expose local brain tools over stdio or HTTP")
    mcp.add_argument("--http", metavar="127.0.0.1:8766")
    mcp.add_argument("--live", action="store_true",
                     help="Linux: let the MCP client click and type on this desktop (Esc twice stops it)")
    mcp.add_argument("--ssl-certfile", help="TLS certificate path for HTTP/HTTPS mode")
    mcp.add_argument("--ssl-keyfile", help="TLS private key path for HTTP/HTTPS mode")
    mcp.set_defaults(func=cmd_mcp)
    noca = sub.add_parser("noca", help="serve NVIDIA NOCA-compatible Computer & Browser REST API")
    noca.add_argument("--host", default="127.0.0.1")
    noca.add_argument("--port", type=int, default=8000)
    noca.add_argument("--live", action="store_true",
                      help="Linux: allow input injection (requires --ssl-certfile and --ssl-keyfile)")
    noca.add_argument("--ssl-certfile", help="TLS certificate path")
    noca.add_argument("--ssl-keyfile", help="TLS private key path")
    noca.set_defaults(func=cmd_noca)
    tk = sub.add_parser("tasks", help="list persisted tasks and recent verification checkpoints")
    tk.add_argument("--config", help="TOML config path")
    tk.add_argument("--db", help="path to tasks.sqlite (defaults to data_dir/tasks.sqlite)")
    tk.add_argument("--limit", type=int, default=20, help="recent history rows to show")
    tk.add_argument("--json", action="store_true", help="print tasks and history as JSON")
    tk.set_defaults(func=cmd_tasks)
    app = sub.add_parser("app", help="Linux desktop app: tray, overlay, push to talk (or send a command to the running one)")
    commands = app.add_mutually_exclusive_group()
    for name in ("talk-start", "talk-stop", "talk-toggle", "toggle-panel", "stop", "confirm", "quit"):
        commands.add_argument(f"--{name}", dest="action", action="store_const", const=name,
                              help=f"tell the running app: {name}")
    app.set_defaults(func=cmd_app)
    profile = sub.add_parser("profile", help="print what Do It knows about this desk, exactly as the models get it")
    profile.add_argument("--json", action="store_true", help="the structured profile instead of the prompt text")
    profile.set_defaults(func=cmd_profile)
    return p


def serve_notes(cfg: Config) -> list[str]:
    """Adjust cfg for an unattended brain and say what changed, in plain words."""
    notes = []
    if not _vendor_has_key(cfg, cfg.decider):
        notes.append(f"safety checker {cfg.decider} has no key, using the offline 'local' checker")
        cfg.decider = "local"
    if not _vendor_has_key(cfg, cfg.provider):
        vendor, _ = split_spec(cfg.provider)
        env = KEY_ENV_FOR.get(vendor, f"a {vendor} key")
        notes.append(f"model {cfg.provider} needs {env}, which is not set: tasks will fail until you export it "
                     "or pick another model")
    return notes


def cmd_serve(args):
    from .server import serve

    cfg = _config_from_args(args)
    if getattr(args, "runs_dir", None):
        cfg.log_sessions = True
    for note in serve_notes(cfg):
        print(f"note: {note}", flush=True)
    print(f"brain listening on ws://{args.host}:{args.port}/v1/session "
          f"(provider={cfg.provider} decider={cfg.decider})", flush=True)
    try:
        asyncio.run(serve(args.host, args.port, cfg))
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"error: port {args.port} is already in use. Another brain may be running "
                  f"(check with: lsof -i :{args.port}), or pass --port.", file=sys.stderr)
            return 2
        raise
    except KeyboardInterrupt:
        return 0


def cmd_mcp(args):
    from .mcp import run
    run(args.http, args.live, ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile)


def cmd_noca(args):
    from .noca import run
    run(args.host, args.port, live=args.live, ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile)


def cmd_tasks(args) -> int:
    import json
    from .tasks import TaskStore

    cfg = _config_from_args(args) if getattr(args, "config", None) else load_config()
    db_path = Path(args.db) if getattr(args, "db", None) else Path(cfg.data_dir) / "tasks.sqlite"
    if not db_path.exists():
        payload = {"db": str(db_path), "tasks": [], "history": []}
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"no task database at {db_path}")
        return 0
    store = TaskStore(db_path)
    try:
        items = [{"id": t.id, "title": t.title, "status": t.status} for t in store.list()]
        hist = store.history(limit=args.limit)
    finally:
        store.close()
    if args.json:
        print(json.dumps({"db": str(db_path), "tasks": items, "history": hist}, indent=2))
        return 0
    print(f"Tasks ({db_path}):")
    if not items:
        print("  (none)")
    for t in items[-args.limit :]:
        print(f"  #{t['id']} [{t['status']}] {t['title']}")
    if hist:
        print("\nRecent checkpoints/history:")
        for h in hist[-args.limit :]:
            print(f"  #{h['task_id']} {h['kind']}: {h['text']}")
    return 0


def cmd_app(args):
    try:
        from .linux.app.ui import main as run_app
    except ImportError as exc:
        print(f"error: the desktop app needs GTK4, libadwaita and PyGObject ({exc}). "
              "Install your distribution's python-gobject and libadwaita packages "
              "(or pip install 'do-it[app]'), and use a venv with system site packages.", file=sys.stderr)
        return 2
    return run_app(args.action)


def cmd_profile(args):
    import dataclasses
    import json

    from .linux import profile

    desk = profile.read_profile()
    print(json.dumps(dataclasses.asdict(desk), indent=2) if args.json else profile.render(desk))


def _load_dotenv() -> None:
    """Load .env from the working directory or repo root without overriding explicit env vars."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    seen: set[Path] = set()
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"):
        resolved = candidate.resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        load_dotenv(resolved, override=False)


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
