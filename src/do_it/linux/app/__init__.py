"""Do It for Linux as a desktop app: a tray icon, a small always-on-top
overlay, push-to-talk or a mic that stays open, driving the desktop with one of
two brains.

Threads: GTK runs on the main thread. Brains and voice work on their own
threads (each brain owns an asyncio loop) and report through callbacks that
may fire on any thread; the UI hops to GTK with GLib.idle_add.

The pieces meet only through these interfaces:

    brains.py   Runner: ClaudeRunner (Claude Code on the user's subscription,
                Do It's MCP tools) and LiveRunner (Do It Live mode,
                realtime voice and screen, needs a Gemini key).
    voice.py    Voice: microphone capture, push-to-talk or hands-free listening
                (utterances cut by voice activity), speech-to-text.
    ui.py       the GTK4 application: tray, overlay, prompt panel, settings.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Protocol

EventKind = Literal["status", "step", "heard", "say", "done", "error", "note", "speaking", "ended", "stopped", "cut"]
# status: short state for the overlay ("Thinking", "Acting", "Listening", "Idle")
# step:   one human-readable action just taken ("Clicked Search", "Typed weather")
# heard:  what a `when heard` order did with a word ("Heard right"): for the island, never the conversation
# say:    text the brain says to the user
# done:   the task finished; text is a one-line summary
# error:  the task failed or was refused; text says why in plain words
# note:   something to know about the answer, such as that it could not be read aloud
# speaking: Do It's voice began to play; text is empty
# ended:  Live mode's session is over, just before its Idle or error; text is empty
# stopped: a stop came (Esc twice, Stop, a click or key of the user's, Claude's own stop); text is empty. Only the tag by the pointer reads it
# cut:    the user's words cut a batch short; text is the model's note, "Ran: a; b. Cut: c; d."
OnEvent = Callable[[EventKind, str], None]

# Audio everywhere in the app: mono signed 16-bit little-endian PCM at 24 kHz
# (what Do It Live mode takes).
AUDIO_RATE = 24000


class Runner(Protocol):
    name: str  # "claude" or "live"

    @property
    def busy(self) -> bool: ...

    def start(self, task: str, started: float | None = None) -> None:
        """Begin a task and return at once; progress arrives through on_event. ClaudeRunner takes words
        that arrive while it works as steering for that task, not as a new one."""

    def stop(self) -> None:
        """Cancel the task and drop requests made before the stop. Safe to call any time, from any thread."""

    def feed_audio(self, pcm: bytes) -> None:
        """Live audio for brains that listen themselves (LiveRunner). ClaudeRunner ignores it."""

    def warm(self, screen: bool = False) -> None:
        """Get ready for the first request (ClaudeRunner starts its process); no request yet, and no error. `screen`:
        the mic is always open, so a request is likely: start the screen capture too."""

    def talk(self, down: bool) -> None:
        """The push-to-talk key went down or up. LiveRunner holds its acts until it is up."""

    def close(self) -> None:
        """Stop and release everything (subprocesses, screen capture, input)."""


class Ear(Protocol):
    """A running `when heard` order, which hears the user's words before the model does."""

    @property
    def listening(self) -> bool: ...

    def hear(self, text: str, began: float) -> bool:
        """One finished piece of speech that began at `began` (time.monotonic()), from the voice's thread. True: the
        order took the words, to press or to ignore, and nothing else may act on them."""

    def mic(self, open: bool) -> None:
        """The hands-free mic opened or closed."""


@dataclass(frozen=True)
class Said:
    text: str  # "" when nothing was said
    at: float | None = None  # time.monotonic() when the user stopped speaking, for a hands-free utterance


@dataclass(frozen=True)
class Failed:
    reason: str  # in plain words
    fatal: bool = True  # False: this utterance failed, a mic that stays open keeps listening


Heard = Said | Failed  # how one push-to-talk press ended


class Voice(Protocol):
    continuous: bool  # True: a hands-free mic, whose start() ends in one on_heard per utterance

    def start(self, on_heard: Callable[[Heard], None]) -> None:
        """Push-to-talk pressed: record. The press ends in exactly one on_heard call, from any
        thread: why the mic failed, or the transcript once released. Ignored while recording.

        A continuous voice instead calls on_heard with Said(text) for every utterance, Failed(fatal=False)
        for one it could not transcribe, and once at the end: Said("") when stopped, Failed when the mic died."""

    def stop(self) -> None:
        """Released: stop recording; the press's on_heard follows."""

    def close(self) -> None:
        """Drop any recording in progress; nothing more is heard."""


LOG_PATH = Path.home() / ".do-it" / "app.log"


def open_log(path: Path = LOG_PATH) -> logging.handlers.RotatingFileHandler:
    """The app's log, private to the user and capped at about 2 MB. A Hyprland bind starts the app
    with no terminal, so this is the only record of a run."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    path.chmod(0o600)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("do_it")
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return handler
