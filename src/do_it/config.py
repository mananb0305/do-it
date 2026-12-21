"""Typed configuration from TOML + environment + CLI overrides.

Lookup order (later wins): defaults, ~/.config/do-it/config.toml,
./do-it.toml, environment (DO_IT_*), CLI flags.

API keys are never stored in config. Config only names the environment
variable that holds each key, so `secret-run exec --use NAME` style injection
works without the key touching disk.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

# vendor -> env var names tried in order
DEFAULT_KEY_ENVS: dict[str, list[str]] = {
    "openai": ["OPENAI_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "openrouter": ["OPENROUTER_API_KEY"],
    "openai-compatible": ["OPENAI_COMPATIBLE_API_KEY"],
    "deepgram": ["DEEPGRAM_API_KEY"],
    "sarvam": ["SARVAM_API_KEY"],
    "typesafe": ["TYPESAFE_API_KEY"],
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://localhost:11434/v1",
    "lmstudio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "openai-compatible": "http://localhost:8000/v1",
}

CONFIG_PATHS = [
    Path.home() / ".config" / "do-it" / "config.toml",
    Path("do-it.toml"),
]


# Do It's own windows (the app's overlay and panel) are protected too: it must never click its own Stop button.
# dev.doit.app is the class they carry where a window cannot set its own. orca-ide is the Orca IDE.
# Secrets apps too: a click in a password manager copies a password, and one in an authentication prompt (polkit,
# pinentry, the keyring's prompter) allows what it asks. Each by its Wayland app id and its X11 class, lower case.
SECRETS_APPS = (
    "org.keepassxc.keepassxc", "keepassxc", "bitwarden", "com.bitwarden.desktop", "1password", "proton pass",
    "proton-pass", "me.proton.pass", "org.gnome.seahorse.application", "seahorse",
    "hyprpolkitagent", "org.hyprland.hyprpolkitagent", "org.kde.polkit-kde-authentication-agent-1",
    "polkit-kde-authentication-agent-1", "polkit-gnome-authentication-agent-1", "lxpolkit",
    "polkit-mate-authentication-agent-1", "pinentry", "pinentry-qt", "pinentry-qt5", "org.gnupg.pinentry-qt",
    "org.gnupg.pinentry-qt5", "pinentry-gtk", "pinentry-gtk-2", "pinentry-gnome3", "pinentry-fltk", "pinentry-efl",
    "gcr-prompter", "org.gnome.keyring.systemprompter")
DEFAULT_PROTECTED_APPS = ("org.kde.konsole", "konsole", "orca-ide", "do-it-overlay", "do-it-panel",
                          "dev.doit.app", *SECRETS_APPS)
# While a phone is enabled, scrcpy is its mirror: the phone is acted on only through its own channel (on="phone"),
# never through that window. With the phone off, the laptop treats scrcpy as any other app.
PHONE_PROTECTED_APPS = ("scrcpy",)


@dataclass
class Config:
    provider: str = "openrouter:google/gemini-3.1-flash-lite"
    decider: str = "openai:gpt-6-luna"
    dry_run: bool = True

    # capture
    max_edge: int = 1280
    fps: float = 4.0
    jpeg_quality: int = 70
    change_threshold: float = 1.5  # mean abs diff (0..255) on a small gray thumbnail
    heartbeat_s: float = 2.0  # keep a frame at least this often even if unchanged
    ring_size: int = 8
    display: int = 0  # 0 = display under the cursor, else CGDirectDisplayID index (1-based)
    exclude_bundle_ids: list[str] = field(default_factory=list)
    # Linux (KDE): live input never types into or clicks on these apps (KWin resource class or desktop file). A config
    # file's list is added to DEFAULT_PROTECTED_APPS by load_config.
    protected_apps: list[str] = field(default_factory=lambda: list(DEFAULT_PROTECTED_APPS))

    # brain
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    coordinate_space: str = "auto"  # how the planner writes X Y: auto (per provider) | pixels | norm1000

    # safety
    # The second model that looks at what the local rules cannot settle: Gemini through the app's key reviews
    # Claude, Claude reviews anything else. No Gemini key: a separate Claude session reviews Claude.
    reviewer: str = "gemini:gemini-3.1-flash-lite"
    reviewer_claude: str = "sonnet"  # the --model of the Claude reviewer
    review_timeout_s: float = 10.0  # no answer in this long is a no
    # Acts that send, delete, pay or post. "never": test mode, they always end as no and nothing can accept them.
    # "ask": the user decides on the overlay. "said": a send or a post the user's own words asked for (what they typed
    # or said in this request) goes ahead with no card; a delete, a payment and a system act still ask.
    consequences: str = "never"
    confirm_timeout_s: float = 30.0  # no answer in this long is a no

    # voice
    stt: str = "openai:gpt-4o-mini-transcribe"
    partial_every_s: float = 1.0

    # live mode (README: Live mode)
    live_provider: str = "gemini-live:gemini-4-live"
    grounder: str = "gemini-computer-use:gemini-3.5-flash-lite"  # "" = AX only
    live_silence_ms: int = 300  # end-of-speech silence before the live model answers

    # phone (src/do_it/phone): an Android phone over USB adb, seen and touched through Do It's own scrcpy server
    phone_enabled: bool = False  # off: nothing of do_it.phone is imported and no prompt mentions a phone
    phone_max_size: int = 1600  # long edge, in pixels, of the phone picture the model sees and taps in

    # storage
    runs_dir: str = "runs"
    log_sessions: bool = False  # serve: write one JSONL timing log per app session to runs_dir
    data_dir: str = str(Path.home() / ".do-it")
    cdp_url: str = ""  # optional Chromium CDP endpoint (e.g. http://127.0.0.1:9222)
    persist_tasks: bool = False  # persist TaskStore SQLite under data_dir/tasks.db
    verify: bool = False  # run post-task evidence verification after run completes

    key_envs: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_KEY_ENVS.items()})
    base_urls: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BASE_URLS))

    # ---- secrets (never stored, read from env at call time) ----
    def api_key(self, vendor: str) -> str | None:
        for name in self.key_envs.get(vendor, []):
            value = os.environ.get(name)
            if value:
                return value
        return None

    def api_key_source(self, vendor: str) -> str | None:
        """Name of the env var that supplies the key (never the value)."""
        for name in self.key_envs.get(vendor, []):
            if os.environ.get(name):
                return name
        return None

    def base_url(self, vendor: str) -> str:
        env = os.environ.get(f"DO_IT_{vendor.upper().replace('-', '_')}_BASE_URL")
        return (env or self.base_urls.get(vendor) or "").rstrip("/")

    def set_key_env(self, vendor: str, env_name: str) -> None:
        envs = self.key_envs.setdefault(vendor, [])
        if env_name in envs:
            envs.remove(env_name)
        envs.insert(0, env_name)

    def public_dict(self) -> dict[str, Any]:
        """Config for logs. Contains env var names only, never values."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _apply(cfg: Config, data: dict[str, Any]) -> None:
    names = {f.name for f in fields(cfg)}
    for key, value in data.items():
        key = key.replace("-", "_")
        if key == "keys" and isinstance(value, dict):
            for vendor, env_name in value.items():
                cfg.set_key_env(vendor, str(env_name))
        elif key == "base_urls" and isinstance(value, dict):
            cfg.base_urls.update({k: str(v) for k, v in value.items()})
        elif key in names:
            setattr(cfg, key, value)


def _coerce(current: Any, raw: str) -> Any:
    if isinstance(current, bool):
        return raw.lower() in {"1", "true", "yes", "on"}
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        return [p for p in raw.split(",") if p]
    return raw


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    paths = [Path(path)] if path else CONFIG_PATHS
    for p in paths:
        if p.is_file():
            with p.open("rb") as fh:
                _apply(cfg, tomllib.load(fh))
    for f in fields(cfg):
        raw = os.environ.get(f"DO_IT_{f.name.upper()}")
        if raw is not None and not isinstance(getattr(cfg, f.name), dict):
            setattr(cfg, f.name, _coerce(getattr(cfg, f.name), raw))
    if overrides:
        _apply(cfg, {k: v for k, v in overrides.items() if v is not None})
    # A config's list adds to the defaults and never replaces them: an old list must not unprotect a new default.
    cfg.protected_apps = list(dict.fromkeys([*DEFAULT_PROTECTED_APPS, *cfg.protected_apps]))
    return cfg


def split_spec(spec: str) -> tuple[str, str]:
    """"openrouter:google/gemini-2.5-flash" -> ("openrouter", "google/gemini-2.5-flash")."""
    vendor, sep, rest = spec.partition(":")
    if not sep:
        return vendor.strip().lower(), ""
    return vendor.strip().lower(), rest.strip()
