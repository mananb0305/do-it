"""What the windows and the app agree on, with no GTK in it: the saved settings and the names."""
from __future__ import annotations

import json
import os
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path

APP_NAME = "Do It"  # the one place the name the user reads is written: window titles, the island, the tray, the speed test
APP_ID = "dev.doit.app"
OVERLAY_CLASS = "do-it-overlay"  # the island's layer namespace
PANEL_CLASS = "do-it-panel"
STOP_ICON = "media-playback-stop-symbolic"
MODES = {"claude": "Claude", "live": "Gemini Live"}
# Speech language setting -> its name. The keys are voice.LANGUAGES keys, which pick the engine's code.
LANGUAGES = {"en": "English", "auto": "Auto-detect", "hi-IN": "Hindi", "gu-IN": "Gujarati", "mr-IN": "Marathi",
             "ta-IN": "Tamil", "te-IN": "Telugu", "kn-IN": "Kannada", "bn-IN": "Bengali", "ml-IN": "Malayalam",
             "pa-IN": "Punjabi"}
# What happens at a send, delete, payment or post (config `consequences`). Only the settings window changes it.
CONSEQUENCES = {"never": "Never do it (test mode)", "ask": "Ask me first", "said": "Do it when I ask"}
CHECKS_OFF = "Checks off"  # what the island and the panel say while the testing switch is on


# ------------------------------------------------------------------ settings
def settings_path() -> Path:
    return Path.home() / ".do-it" / "app.json"


@dataclass
class Settings:
    mode: str = "claude"
    claude_model: str = ""  # empty: Claude Code's own default
    gemini_api_key: str = field(default="", repr=False)
    speech_model: str = "base.en"
    speech_language: str = "en"
    live_listen: bool = False
    wake_word: bool = False  # Always listening acts only on words that begin with the app's name: "Do it, open Firefox"
    speak_answers: bool = False
    sounds: bool = True  # short sounds when the mic opens, the words are heard, a task is done, fails or is stopped
    name: str = ""
    onboarded: bool = False  # the first-run screens were shown (or skipped) once; they do not come back
    consequences: str = ""  # "never", "ask" or "said" once the user has chosen; empty follows the config file, whose default is never
    quick_commands: bool = True  # exact commands ("scroll down", "press enter") run at once with no model turn; no UI, app.json only
    rules: list = field(default_factory=list)  # the user's own rules: {"text": "Never open my WhatsApp", "on": true}
    phone: bool = False  # Do It may see and use the user's Android phone over USB (config phone_enabled)
    claude_session: str = ""  # Claude's conversation, which the next start resumes if it is recent; no UI
    claude_session_at: float = 0.0  # time.time() its last request ended

    @classmethod
    def load(cls, path: Path) -> "Settings":
        """What is stored, or the defaults when the file is missing or unreadable."""
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return cls()
        kinds = {f.name: type(f.default if f.default is not MISSING else f.default_factory()) for f in fields(cls)}
        settings = cls(**{k: v for k, v in data.items() if k in kinds and type(v) is kinds[k]})
        settings.rules = [{"text": r["text"], "on": r.get("on", True)} for r in settings.rules if isinstance(r, dict)
                          and type(r.get("text")) is str and r["text"].strip() and type(r.get("on", True)) is bool]
        if settings.mode not in MODES:
            settings.mode = "claude"
        if settings.speech_language not in LANGUAGES:
            settings.speech_language = "en"
        if settings.consequences not in CONSEQUENCES:
            settings.consequences = ""
        return settings

    def save(self, path: Path) -> None:
        """Write the file private (0600) from the first byte: it holds the API key."""
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({f.name: getattr(self, f.name) for f in fields(self)}, f, indent=2)
        os.replace(tmp, path)
