"""The Do It desktop app: a libadwaita application with a tray icon, a status
island at the bottom centre, a prompt panel and settings.

GTK runs on the main thread. Runner, session and voice news arrive on other
threads through one inbox (`tell`, `emit`) drained by one GLib idle. Everything the user can do is a Gio
action (talk-start, talk-stop, toggle-panel, stop, quit...), so a second
`do-it app --talk-start` process reaches the running one over D-Bus and
Hyprland binds can drive push-to-talk.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Callable, Protocol

from .ink import InkLayer, layer_shell  # first: it loads gtk4-layer-shell before GTK

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib  # noqa: E402

from ... import ink  # noqa: E402
from ...capture.feed import RawFrame  # noqa: E402
from ...config import load_config  # noqa: E402
from ...control import Cause, Interrupt, Source  # noqa: E402
from ... import news  # noqa: E402
from ...island import Look  # noqa: E402
from ...island.motion import Rect  # noqa: E402
from ...safety.user_rules import UserRules, compile_rules  # noqa: E402
from . import AUDIO_RATE, Failed, Heard, OnEvent, Runner, Said, Voice  # noqa: E402
from .. import desktop  # noqa: E402
from .desk import Hypr, KWin, active_window, give_back_focus, island_screen  # noqa: E402,F401
from .state import APP_ID, APP_NAME, CONSEQUENCES, LANGUAGES, Settings, settings_path  # noqa: E402,F401
from .sounds import Chimes  # noqa: E402
from .conversation import spoken_error  # noqa: E402
from .tray import Tray  # noqa: E402
from .island import Intents, Island  # noqa: E402
from .tag import HostSource, TagLayer  # noqa: E402
from . import phone_name  # noqa: E402
from ...ink import tag as name_tag  # noqa: E402
from .onboarding import OnboardingWindow  # noqa: E402
from .panel import PanelWindow  # noqa: E402
from .preferences import SettingsWindow  # noqa: E402

log = logging.getLogger(__name__)

SPEECH_POLL_MS = 100  # how often the app looks whether the voice is still playing: playback has no end event
FACTS_MS = 100  # how often the island reads the session's live numbers while a request is open
ACTIONS = ("talk-start", "talk-stop", "talk-toggle", "toggle-panel", "settings", "stop", "confirm", "quit")
STARTERS = ("talk-start", "talk-toggle", "toggle-panel")  # actions that make sense when the app is not running yet
TAP_S = 0.3
FOLLOW_S = 30.0  # words this soon after Do It answered are heard however they read: the user reads the answer first


@dataclass(eq=False)
class Press:
    """The push-to-talk press the overlay follows: recording until released, then waiting
    for what was heard. Compared by identity, so an outcome from an older press is known."""
    recording: bool = True
    started: float = field(default_factory=time.monotonic)
    latched: bool = False
    continuous: bool = False  # a hands-free mic: it hears many utterances and the press ends when the mic does


@dataclass(frozen=True)
class KeyDown:
    at: float
    mic_was_latched: bool


# ------------------------------------------------------------------- backends
PLAYER_LATENCY_MS = 100
PLAYERS = {  # each reads raw mono PCM16 LE at AUDIO_RATE on stdin
    "pw-play": ["--rate", str(AUDIO_RATE), "--channels", "1", "--format", "s16",
                "--latency", f"{PLAYER_LATENCY_MS}ms", "--raw", "-"],
    "pacat": ["--playback", "--raw", f"--rate={AUDIO_RATE}", "--channels=1", "--format=s16le",
              f"--latency-msec={PLAYER_LATENCY_MS}"],
}
# Gemini Live does no echo cancellation: its own voice coming back through the mic would interrupt it and
# be heard as the user. Past the player's buffer, the tail covers the mic's 50 ms buffer and the room's echo.
ECHO_TAIL_S = PLAYER_LATENCY_MS / 1000 + 0.2


class Speaker:
    """Plays Live mode's voice through pw-play or pacat. play() only queues, so the brain's
    event loop never waits on the audio device; a writer thread feeds the player."""

    def __init__(self, popen=subprocess.Popen, clock=time.monotonic) -> None:
        self._popen = popen
        self.clock = clock
        self.play_ends_at = float("-inf")
        self.on_begin: Callable[[], None] = lambda: None  # a voice begins, from the thread that plays it
        self._queue: Queue = Queue()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._round = 0  # bumped by stop() and begin(): audio queued before it is dropped
        self.stops = 0  # how many times stop() has been called
        self._replying = False
        self._cut = False
        self._missing = False
        self._thread = threading.Thread(target=self._write, name="do-it-speaker", daemon=True)
        self._thread.start()

    def play(self, pcm: bytes, turn: int | None = None) -> bool:
        """Queue audio. False when it is dropped: a stop cut the reply, or `turn` (from begin()) has been stopped."""
        with self._lock:
            if self._cut or turn not in (None, self._round):
                return False
            self._replying = True
            began = self.clock() >= self.play_ends_at
            self.play_ends_at = max(self.play_ends_at, self.clock()) + len(pcm) / 2 / AUDIO_RATE
            turn = self._round
        self._queue.put((turn, pcm))
        if began:
            self.on_begin()
        return True

    def begin(self, since: int | None = None) -> int | None:
        """A new reply that takes the place of what is playing; pass its turn to play(), and a stop ends it. None, and
        nothing begun, when a stop came after `since`, the `stops` when what is to be said was made."""
        with self._lock:
            if since is not None and since != self.stops:
                return None
            self._round += 1
            self._replying = self._cut = False
            self.play_ends_at = float("-inf")
            proc, self._proc = self._proc, None
            turn = self._round
        _end(proc)
        return turn

    @property
    def round(self) -> int:
        return self._round

    def audible(self) -> bool:
        return not self._missing and self.clock() < self.play_ends_at + ECHO_TAIL_S

    def stop(self) -> None:
        """Cut off what is playing and what is queued. The rest of a reply still coming in is
        dropped too, until next_turn()."""
        with self._lock:
            self._round += 1
            self.stops += 1
            self._cut = self._replying
            self.play_ends_at = float("-inf")
            proc, self._proc = self._proc, None
        _end(proc)

    def next_turn(self) -> None:
        """The reply ended or was interrupted: what comes next is a new one."""
        with self._lock:
            self._replying = self._cut = False

    def close(self) -> None:
        self.stop()
        self._queue.put(None)
        self._thread.join(timeout=2)

    def _write(self) -> None:
        while (item := self._queue.get()) is not None:
            turn, pcm = item
            proc = self._player(turn)
            if proc is None:
                continue
            try:
                proc.stdin.write(pcm)
                proc.stdin.flush()
            except (OSError, ValueError):  # stop() ended the player under us, or it died
                pass

    def _player(self, turn: int) -> subprocess.Popen | None:
        """The player for `turn`, started outside the lock so play() never waits on it."""
        with self._lock:
            if turn != self._round:
                return None
            proc = self._proc
        if proc is not None and proc.poll() is None:
            return proc
        proc = self._start()
        with self._lock:
            if turn == self._round:
                self._proc = proc
                return proc
        _end(proc)
        return None

    def _start(self) -> subprocess.Popen | None:
        tool = next((t for t in PLAYERS if shutil.which(t)), None)
        if tool is None:
            if not self._missing:
                self._missing = True
                log.warning("no audio player: install pipewire (pw-play) or pulseaudio-utils (pacat) to hear Live mode")
            return None
        return self._popen([tool, *PLAYERS[tool]], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)


def _end(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    proc.kill()
    proc.wait()
    try:
        proc.stdin.close()
    except OSError:  # a write was cut off with audio still buffered
        pass


class Backends(Protocol):
    speaker: Speaker

    def runner(self, mode: str) -> Runner: ...

    def voice(self, mode: str) -> Voice: ...

    def say(self, text: str, since: int | None = None) -> None: ...

    def speaking(self) -> bool: ...

    def interrupt(self, cause: Cause) -> None: ...

    def answer(self, yes: bool, ticket: int | None = None) -> None: ...

    def consequences(self, value: str) -> None: ...

    def checks_off(self, value: bool) -> None: ...

    def rules(self, value: UserRules) -> None: ...

    def close(self) -> None: ...


BackendFactory = Callable[[Settings, OnEvent, Callable[[bytes], None], "ink.Ink | None"], Backends]


class RealBackends:
    """The real brains and voice. Built on first use: the host binds a port and starts a thread."""

    def __init__(self, settings: Settings, on_event: OnEvent, on_audio: Callable[[bytes], None],
                 ink: ink.Ink | None = None, mic_factory=None, popen=subprocess.Popen) -> None:
        from .voice import Mic, MicMeter

        self.settings, self.on_event, self.on_audio, self.ink = settings, on_event, on_audio, ink
        self.tell: news.Tell | None = None  # the app's channel, for the host built later (Planned, Halted)
        self.island = None  # the app's IslandBoard, for the host built later
        self.aimed: Callable[[], None] | None = None  # wakes the cursor's layer as the cursor sets off, any thread
        self.on_partial: Callable[[str], None] = lambda text: None  # what the user is saying, for the island
        self.keep: Callable[[str, float], None] = lambda session, at: None  # saves Claude's conversation, any thread
        self.meter = MicMeter()  # the island's bars follow it
        self.mic_factory = self.meter.wrap(mic_factory or Mic)
        self.host = None
        self.off = False  # the testing switch, for a host built later
        self.mine: UserRules | None = None  # the user's own rules, for a host built later
        self.runners: dict[str, Runner] = {}
        self.voices: dict[str, Voice] = {}
        self.speaker = Speaker(popen)
        self.speaker.on_begin = lambda: self.on_event("speaking", "")
        self.talker = None  # built when there is first an answer to say
        self.chimes: Chimes | None = None  # the app's sounds, which the hands-free mic must not take for the user
        self.hands_free = False
        self._echo_checked = float("-inf")
        self.loose = False  # the last words were kept only as following an answer: the next must read as a request

    def voice(self, mode: str) -> Voice:
        from .voice import LiveMic, PushToTalk, make_hearing, make_transcriber

        if mode not in self.voices:
            s = self.settings
            notice = lambda text: self.on_event("step", text)  # noqa: E731
            if mode == "live":
                voice = LiveMic(self.heard, self.mic_factory, muted=self.speaker.audible)
            elif s.live_listen:
                voice = make_hearing(s.speech_model or "base.en", notice, language=s.speech_language,
                                     mic_factory=self.mic_factory, muted=self.muted, on_speech=self.speech_began,
                                     ear=self, on_partial=lambda text: self.on_partial(text), gate=self.heed,
                                     on_quiet=self.unhold)
            else:
                voice = PushToTalk(make_transcriber(s.speech_model or "base.en", language=s.speech_language,
                                                    on_notice=notice), self.mic_factory)
            self.voices[mode] = voice
        return self.voices[mode]

    def level(self) -> float:
        """How loud the voice in the mic is now, 0 to 1."""
        return self.meter.level

    def say(self, text: str, since: int | None = None) -> None:
        """Read `text` aloud, if there is a voice for the language: the key it needs is set. Not if a stop came after
        `since` (see Speaker.begin), nor while a `when heard` order waits for words: they must not be talked over."""
        from .speech import Talker, make_voice

        if self.listening:
            return
        if self.talker is None:
            engine = make_voice(load_config(), self.settings.speech_language)
            if engine is None:
                return
            self.talker = Talker(engine, self.speaker, lambda text: self.on_event("note", text))
        self.talker.say(text, since)

    def speaking(self) -> bool:
        """An answer is being read, or Live mode's voice is playing."""
        return self.speaker.clock() < self.speaker.play_ends_at or self.talker is not None and self.talker.speaking()

    def hush(self) -> None:
        """The user began to speak into a mic that was not muted: a gap in the answer, so cut the rest of it."""
        if self.speaking():
            self.speaker.stop()

    def speech_began(self) -> None:
        """Hands-free: the user began to speak. Cut Do It's voice, and hold a batch that is acting before its next line
        until the words are made out: a correction then cuts it before that line, not after."""
        self.hush()
        if self.host is not None:
            self.host.hold()

    def unhold(self) -> None:
        """The speech that held the batch came to nothing: the batch goes on."""
        if self.host is not None:
            self.host.unhold()

    def heed(self, text: str) -> str | None:
        """What Always listening acts on of `text`, or None to ignore it (listening.heed)."""
        from .listening import heed

        runner = self.runners.get(self.settings.mode)
        busy = bool(runner and runner.busy)
        answered = getattr(runner, "last", None)  # ClaudeRunner: when its last request ended
        following = not self.loose and answered is not None and time.time() - answered < FOLLOW_S
        kept, why = heed(text, steering=busy, language=self.settings.speech_language, named=self.settings.wake_word,
                         following=following)
        if kept is None:
            log.info("ignored what was heard, as %s: %r", why, text)
        elif why:
            log.info("heard what does not read as a request, as %s: %r", why, text)
        if kept is not None and not busy:
            self.loose = bool(why)
        return kept

    def muted(self) -> bool:
        """The hands-free mic hears silence while Do It's voice is in the room, except for a `when heard` order,
        which must hear every word: the voice is cut for it."""
        if self.listening and self.speaker.audible():
            self.speaker.stop()
        return self.speaker.audible() or bool(self.chimes and self.chimes.audible())

    @property
    def listening(self) -> bool:
        session = self.host and self.host.session
        return bool(session and session.taking_words)

    def hear(self, text: str, began: float) -> bool:
        session = self.host and self.host.session
        return bool(session and session.hear(text, began, self.settings.speech_language,
                                             lambda said: self.on_event("heard", said)))

    def mic(self, open: bool) -> None:
        self.hands_free = open
        if self.host and self.host.session:
            self.host.session.hands_free = open

    def heard(self, pcm: bytes) -> None:
        """Live mode's mic. Speech within a second of Do It's voice ending is logged once, to tune ECHO_TAIL_S."""
        from ...live.agent import voiced

        ended = self.speaker.play_ends_at
        if ended != self._echo_checked and self.speaker.clock() - ended < 1 and voiced(pcm):
            self._echo_checked = ended
            log.info("voice in the mic %.2f s after Do It's voice ended (echo tail %.2f s)",
                     self.speaker.clock() - ended, ECHO_TAIL_S)
        self.on_audio(pcm)

    def runner(self, mode: str) -> Runner:
        from .brains import ClaudeRunner, Host, LiveRunner, lend_key

        if mode not in self.runners:
            self.host = self.host or Host(on_escape=self.escaped, ink=self.ink, tell=self.tell, island=self.island,
                                          aimed=self.aimed, phone=self.settings.phone)
            self.host.session.hands_free = self.hands_free
            s = self.settings
            lend_key(self.host.cfg, s.gemini_api_key)
            if s.consequences:
                self.host.cfg.consequences = s.consequences
            if self.off:
                self.host.session.safeguard.checks_off = True
            if self.mine is not None:
                self.host.session.safeguard.use_rules(self.mine)
            self.runners[mode] = (ClaudeRunner(self.host, self.on_event, s.claude_model or None, s.name, s.quick_commands,
                                               (s.claude_session, s.claude_session_at), lambda *kept: self.keep(*kept))
                                  if mode == "claude"
                                  else LiveRunner(self.host, self.on_event, api_key=s.gemini_api_key or None,
                                                  on_audio=self.speaker.play, on_reply_end=self.speaker.next_turn,
                                                  user=s.name))
        return self.runners[mode]

    def escaped(self, cause: Cause) -> None:
        """A stop, on the host's loop: end the running task, whichever brain runs it. Claude's own do_it_stop
        leaves Claude running: interrupting it would cut off the explanation GUIDE tells it to give."""
        self.on_event("stopped", "")  # the tag by the pointer, before the rest
        if cause.source is not Source.STOP_CALL:
            self.speaker.stop()
            for voice in self.voices.values():
                if voice.continuous:
                    voice.discard()  # whatever the user began saying before the stop
        for runner in list(self.runners.values()):
            if not (cause.source is Source.STOP_CALL and runner.name == "claude"):
                runner.stop()

    def interrupt(self, cause: Cause) -> None:
        if self.host:
            self.host.interrupt(cause)

    def answer(self, yes: bool, ticket: int | None = None) -> None:
        if self.host:
            self.host.answer(yes, ticket)

    def consequences(self, value: str) -> None:
        """The session reads this at every question, so a change holds for the next act."""
        if self.host:
            self.host.cfg.consequences = value

    def checks_off(self, value: bool) -> None:
        """The testing switch. The safeguard reads it for every act, so a change holds for the next one; a host built
        later starts with it too."""
        self.off = value
        if self.host and self.host.session:
            self.host.session.safeguard.checks_off = value

    def rules(self, value: UserRules) -> None:
        """The user's own rules. The safeguard, the guard and the mask read them for every act and frame, and Claude is
        told them with its next request, so a change holds from the next act; a host built later starts with them."""
        self.mine = value
        if self.host and self.host.session:
            self.host.session.safeguard.use_rules(value)

    def close(self) -> None:
        for voice in self.voices.values():
            voice.close()
        for runner in self.runners.values():
            runner.close()
        self.speaker.close()
        if self.talker:
            self.talker.close()
        if self.host:
            self.host.close()


# ------------------------------------------------------------------------ app
class DoItApp(Adw.Application):
    def __init__(self, backends: BackendFactory = RealBackends, make_tray=Tray, hypr=None,
                 path: Path | None = None, clock=time.monotonic) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.path = path or settings_path()
        self.settings = Settings.load(self.path)
        self.question = ""  # the first line of the card the island shows, while there is one
        self.reads_question = False  # that line was handed to the voice, which the card closing cuts off
        self.pending: str | None = None  # an action to run once we are up, from `do-it app --talk-start`
        self.hypr = hypr
        self.press: Press | None = None
        self.key: KeyDown | None = None
        self.clock = clock
        self.warm_on_start = False  # main() turns it on: a test of the windows must not start a claude
        self.panel = self.island = self.prefs = self.tray = self.onboarding = None
        self.onboard_on_start = False  # main() turns it on: a test of the windows must not open a welcome window
        self.ink: ink.Ink | None = None
        self.tag: TagLayer | None = None
        self.chimes: Chimes | None = None  # main() makes the real ones: a test must not make a sound
        self._tag_eyes: tuple | None = None  # (session, its HostSource)
        self._backends: Backends | None = None
        self.checks_off = False  # the testing switch: in memory only, so every start begins with checks on
        self.known: list | None = None  # the apps of this desk the user's rules are read against, read once when needed
        self._make_backends, self._make_tray = backends, make_tray
        self._inbox: list[tuple[float, tuple[str, str] | None, object, int | None]] = []
        self._inbox_lock = threading.Lock()
        self._draining = False
        self._level = 0.0  # the mic's level, from the mic's thread: the island's Voice is made on this one
        self._shown_level = 0.0
        self._partial = ""  # what the user is saying (Hearing, throttled), for the island's Listening line
        self._facts = None  # the session's last IslandFacts folded in
        self._facts_poll = 0
        self._speech_poll = 0
        for name in ACTIONS:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", getattr(self, "on_" + name.replace("-", "_")))
            self.add_action(action)

    # ---- lifecycle
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.hold()  # closing the panel must not end the app: it lives in the tray
        self.panel = PanelWindow(self)
        if self.hypr is None:
            kind = desktop()
            if kind == "hyprland":
                try:
                    self.hypr = Hypr()
                except Exception:
                    log.warning("Hyprland IPC not reachable; the island goes on the first monitor")
            elif kind == "kde":
                try:
                    self.hypr = KWin()
                except Exception:
                    log.warning("KWin IPC not reachable; the island goes on the first monitor")
        self.island = Island(layer_shell(), Intents(stop=lambda: self.activate_action("stop", None),
                                                    answer=self.answer_card, details=lambda: self.panel.present()),
                             screen=lambda: island_screen(self.hypr), backdrop=self.backdrop)
        self.island.on_look = self.looked
        layer = InkLayer(layer_shell())
        layer.on_answer = self.answered
        layer.stops = self.stops
        layer.on_question = lambda bubble: self.questioned(bubble, layer.shown_since)
        log.info("ink: %s", layer.mode)
        self.ink = ink.Ink(layer, window=lambda: active_window(self.hypr))
        self.tag = TagLayer(layer_shell(), self.tag_source)
        self.phone_name = phone_name.PhoneNameLayer(layer_shell(), self.phone_name_source, lambda: self.island.glass)
        if self._make_tray:
            self.tray = self._make_tray(lambda name: GLib.idle_add(self._from_tray, name))
            self.tray.start()

    def do_activate(self) -> None:
        if self.pending:
            action, self.pending = self.pending, None
            self.activate_action(action, None)
        else:
            self.panel.present()
            self.first_run()
        if self.always_listening:
            self.go_live()
        elif self.warm_on_start:
            self.warm()

    def first_run(self) -> None:
        """The welcome screens, to someone who has not seen them, once."""
        if self.onboard_on_start and not self.settings.onboarded:
            self.show_onboarding()

    def show_onboarding(self) -> None:
        self.onboarding = self.onboarding or OnboardingWindow(self)
        self.onboarding.present()

    def onboarded(self) -> None:
        self.settings.onboarded = True
        self.settings.save(self.path)
        self.onboarding = None

    def tag_source(self) -> HostSource | None:
        """What the name tag reads, once the brains exist; the same object for as long as their session does."""
        host = getattr(self._backends, "host", None)
        session = getattr(host, "session", None)
        if session is None:
            return None
        if self._tag_eyes is None or self._tag_eyes[0] is not session:
            self._tag_eyes = (session, HostSource(session))
        return self._tag_eyes[1]

    def backdrop(self) -> tuple[RawFrame, Rect] | None:
        """The screen as last captured and the monitor it shows, once there is a capture: what the island's glass is
        picked from."""
        capture = getattr(self._session(), "capture", None)
        frame = capture.feed.latest() if capture is not None else None
        if frame is None:
            return None
        d = capture.display
        return frame, Rect(d.x, d.y, d.width_pt, d.height_pt)

    def phone_name_source(self) -> phone_name.HostSource | None:
        """What the phone's name over its mirror reads, once the brains exist."""
        session = getattr(getattr(self._backends, "host", None), "session", None)
        return phone_name.HostSource(session) if session is not None else None

    def _from_tray(self, name: str) -> bool:
        self.activate_action(name, None)
        return GLib.SOURCE_REMOVE

    def on_quit(self, *_) -> None:
        for source in (self._speech_poll, self._facts_poll):
            if source:
                GLib.source_remove(source)
        self._speech_poll = self._facts_poll = 0
        if self.island:
            self.island.close()
        if self.tray:
            self.tray.close()
        if self._backends:
            self.mic_off()
            self._backends.close()
            self._backends = None
        self.quit()

    # ---- state shown to the user
    def tell(self, item: news.News) -> None:
        """Every producer's news (the session, Authority, the app itself), from any thread; never blocks."""
        self._post(None, item)

    def emit(self, kind: str, text: str) -> None:
        """Runner and voice event lines come here from any thread. An answer is read only if no stop comes between
        here and the main loop, so the stops are counted on this thread."""
        self._post((kind, text), news.from_runner(kind, text), self.stops() if kind in ("done", "error") else None)

    def _post(self, line: tuple[str, str] | None, item, since: int | None = None) -> None:
        with self._inbox_lock:
            self._inbox.append((time.monotonic(), line, item, since))
            kick, self._draining = not self._draining, True
        if kick:
            GLib.idle_add(self._drain)

    def stops(self) -> int | None:
        """How many times speech has been stopped, or None when nothing would be said anyway."""
        if self.settings.speak_answers and self._backends:
            return self._backends.speaker.stops
        return None

    def _drain(self) -> bool:
        """GTK thread. Takes the whole inbox: the panel records the runners' lines, answers are read aloud, the ink and
        the tag follow, and the island folds everything and renders once."""
        with self._inbox_lock:
            batch, self._inbox, self._draining = self._inbox, [], False
        folded = []
        for at, line, item, since in batch:
            if line is not None:
                self._line(*line, since)
            elif item is not None:
                log.info("news: %s", item)
            match item:
                case news.Halted(stopped=True):
                    self.record("status", "Stopped")
                    self.chime("stop")
                    if self.ink:
                        self.ink.end_request()
                case news.Finished() | news.Failed() | news.Idle():
                    if self.ink:
                        self.ink.end_request()
                    if self.tag:
                        self.tag.hide()
            if item is not None:
                folded.append((at, item))
        if self.island is not None:
            self.island.fold(folded + [(time.monotonic(), self._voice())])
            self._watch()
        return GLib.SOURCE_REMOVE

    def _line(self, kind: str, text: str, since: int | None) -> None:
        log.info("%s: %s", kind, text)
        if kind == "ended":
            self.mic_off()
        elif kind == "stopped":  # a stop: the tag by the pointer says so now, before anything else is done about it
            if self.tag:
                self.tag.stop()
        elif kind == "speaking":
            if self.chimes:
                self.chimes.hush()  # the voice is never played over
        else:
            self.record(kind, text)
        if kind in ("done", "error"):
            self.chime(kind)
            self.say(text if kind == "done" else spoken_error(text), since if since is not None else self.stops())
        if kind == "step" and self.tag and (doing := name_tag.now_doing(text)):
            self.tag.show(*doing)

    def _voice(self) -> news.Voice:
        """The mic, whole, as the GTK thread knows it: open while it records or its words are made out."""
        press = self.press
        return news.Voice(press is not None, hands_free=bool(press and press.continuous),
                          level=round(self._level, 2) if press is not None else 0.0,
                          partial=self._partial if press is not None else "")

    def heard_partial(self, text: str) -> None:
        """What the user is saying, from the hands-free mic's threads, already throttled: the island's Listening line.
        Display only: the request is made from Said alone."""
        self._partial = text
        self._post(None, None)

    def heard_level(self, level: float) -> None:
        """The mic's level moved (MicMeter, on the mic's thread): the island's bars, at most ~20 a second."""
        self._level = level
        if abs(level - self._shown_level) > news.LEVEL_STEP:
            self._shown_level = level
            self._post(None, None)

    def _watch(self) -> None:
        """While a request is open the island reads the session's live numbers; while the voice plays, it looks
        whether it is still playing."""
        open_ = self.island.model.work is not None
        if open_ and not self._facts_poll and self._session() is not None:
            self._facts_poll = GLib.timeout_add(FACTS_MS, self._read_facts)
        if self.island.model.speaking and not self._speech_poll:
            self._speech_poll = GLib.timeout_add(SPEECH_POLL_MS, self._speech_over)

    def _session(self):
        return getattr(getattr(self._backends, "host", None), "session", None)

    def _read_facts(self) -> bool:
        session = self._session()
        if session is None or self.island.model.work is None:
            self._facts_poll, self._facts = 0, None
            return GLib.SOURCE_REMOVE
        facts = session.island_facts()
        if facts != self._facts:
            self._facts = facts
            self.island.fold([(time.monotonic(), facts)])
        return GLib.SOURCE_CONTINUE

    def looked(self, look: Look) -> None:
        """The island shows something new: the panel's state line, the tray's tooltip, the mic's bars."""
        self.panel.show(look)
        if look.level is not None:
            self.panel.set_level(look.level)
            if self.onboarding:
                self.onboarding.set_level(look.level)
        if self.tray:
            self.tray.set_status(look.title)

    def record(self, kind: str, text: str) -> None:
        self.panel.record(kind, text)

    def say(self, text: str, since: int | None) -> bool:
        """Read an answer, an error or a question aloud, when the user has asked for it. Claude only: Live talks.
        Whether it was passed on."""
        if self.settings.speak_answers and self.settings.mode == "claude" and self._backends:
            self._backends.say(text, since)
            return True
        return False

    def chime(self, name: str) -> None:
        """A short sound (sounds.NOTES), when the user wants them. Claude only, as for answers read aloud: Live talks,
        and its mic would hear it. Never over the voice, and never while a standing order repeats by itself: a stop
        is the one sound that ends one."""
        if (self.chimes is None or not self.settings.sounds or self.settings.mode != "claude" or self.speaking
                or name != "stop" and self._ordering()):
            return
        self.chimes.play(name)

    def _ordering(self) -> bool:
        session = self._session()
        return session is not None and session.island_facts().order is not None

    def _speech_over(self) -> bool:
        """The voice has no end event: while it plays, look again until it is done."""
        if self.speaking:
            return GLib.SOURCE_CONTINUE
        self._speech_poll = 0
        self.tell(news.Speaking(False))
        return GLib.SOURCE_REMOVE

    def _voice_changed(self) -> None:
        self._post(None, None)

    # ---- what the user asks for
    def backends(self) -> Backends | None:
        if self._backends is None:
            try:
                self._backends = self._make_backends(self.settings, self.emit, self.audio, self.ink)
                if hasattr(self._backends, "rules"):
                    self._backends.rules(self.understood())
                if hasattr(self._backends, "tell"):
                    self._backends.tell = self.tell
                    self._backends.chimes = self.chimes
                    self._backends.island = self.island.board if self.island else None
                    self._backends.aimed = self.tag.aimed if self.tag and self.tag.surfaces else None
                if meter := getattr(self._backends, "meter", None):
                    meter.on_level = self.heard_level
                if hasattr(self._backends, "on_partial"):
                    self._backends.on_partial = self.heard_partial
                if hasattr(self._backends, "keep"):
                    self._backends.keep = self.keep_session
                if self.checks_off:
                    self._backends.checks_off(True)
            except Exception as exc:
                self.emit("error", f"Could not start: {exc}")
                self._drain()
        return self._backends

    def runner(self) -> Runner | None:
        backends = self.backends()
        if backends is None:
            return None
        try:
            return backends.runner(self.settings.mode)
        except Exception as exc:
            self.emit("error", f"Could not start: {exc}")
            self._drain()
            return None

    def submit(self, text: str, started: float | None = None) -> None:
        self._partial = ""  # the words are the request now: Thinking shows them
        text = text.strip()
        runner = self.runner() if text else None
        if runner is None:
            return
        steering = runner.busy and runner.name == "claude"  # words to a running task go to it, not a new task
        self.record("you", text)
        if self.settings.mode == "claude":
            self._backends.speaker.stop()
        self.step_aside()
        if self.ink and not steering:
            self.ink.clear()
        if self.tag and not steering:
            self.tag.hide()
        self.tell(news.Requested(text, steering))  # before the runner's own news, which may come from its threads
        runner.start(text, started)
        self.latch(runner)

    def warm(self) -> None:
        """Have the brain ready before the first request."""
        if runner := self.runner():
            runner.warm()

    def go_live(self) -> None:
        runner = self.runner()
        if runner is None:
            return
        runner.warm(screen=True)
        if runner.name == "live" and not runner.busy:
            runner.start("")
        self.latch(runner)
        self._voice_changed()

    def latch(self, runner: Runner) -> None:
        """Always listening: the mic is open for as long as Live runs, or for good in Claude mode, with no key press."""
        if self.always_listening and (runner.busy or runner.name == "claude") and not self.listening:
            self.listen(latched=True)

    def step_aside(self) -> None:
        """The task needs the screen and the keyboard; toggle-panel or the tray brings the panel back."""
        if not self.panel.get_visible():
            return
        if self.hypr:
            try:
                give_back_focus(self.hypr)
            except Exception:
                log.warning("could not give focus back", exc_info=True)
        self.panel.set_visible(False)

    @property
    def listening(self) -> bool:
        return self.press is not None and self.press.recording

    @property
    def speaking(self) -> bool:
        return bool(self._backends and self._backends.speaking())

    @property
    def always_listening(self) -> bool:
        return self.settings.live_listen

    @property
    def hands_free(self) -> bool:
        """Claude mode with the mic always open: speech starts and steers tasks, the talk key only stops or mutes."""
        return self.always_listening and self.settings.mode == "claude"

    def listen(self, latched: bool = False) -> None:
        voice = self.voice()
        press = self.press = Press(latched=latched, continuous=voice.continuous)
        self._level = self._shown_level = 0.0
        if not press.continuous:  # an always-open mic would hear it
            self.chime("listen")
        self._partial = ""
        voice.start(lambda heard: GLib.idle_add(self._heard, press, heard))
        self._voice_changed()

    def voice(self) -> Voice:
        return self._backends.voice(self.settings.mode)

    def mic_off(self) -> None:
        if self.listening:
            self.voice().stop()
        if self.press is not None:
            self.press = None
            self._partial = ""
            self._voice_changed()

    def _heard(self, press: Press, heard: Heard) -> bool:
        if press is not self.press:  # cut off by Stop, or a newer press took over
            return GLib.SOURCE_REMOVE
        if press.continuous:
            match heard:
                case Said(text, at) if text.strip():
                    if at:
                        log.info("request %.0f ms after the end of speech", (time.monotonic() - at) * 1000)
                    self.submit(text, at or press.started)
                    return GLib.SOURCE_REMOVE
                case Failed(reason, fatal=False):
                    self.emit("error", reason)
                    return GLib.SOURCE_REMOVE
        self.press = None
        self._voice_changed()
        match heard:
            case Failed(reason):
                self.emit("error", reason)
            case Said(text) if text.strip():
                self.chime("heard")
                self.submit(text, press.started)
        return GLib.SOURCE_REMOVE

    def audio(self, pcm: bytes) -> None:
        """Microphone audio from the voice thread, for the brain that listens itself."""
        backends = self._backends
        if backends and self.settings.mode == "live":
            backends.runner("live").feed_audio(pcm)

    def talk_hands_free(self) -> None:
        """The talk key with the mic always open: a hard stop while Do It works, else it mutes or unmutes the mic."""
        runner = self.runner()
        if runner is None:
            return
        if runner.busy:
            return self.halt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD), keep_mic=True)
        if self._backends.speaking():
            return self._backends.speaker.stop()  # the key that says "quiet", not "mute the mic", while it talks
        self.toggle_mic()

    def toggle_mic(self) -> None:
        """Mute the always-open mic, or open it again. Never touches a running task: that is the Stop button's."""
        if self.listening:
            self.mic_off()
        else:
            self.go_live()

    def on_talk_start(self, *_) -> None:
        if self.hands_free:
            return self.talk_hands_free()
        if self.listening and not self.press.latched:
            return
        runner = self.runner()
        if runner is None:
            return
        new_session = False
        self._backends.speaker.stop()  # the user talks over Do It: it stops talking
        if runner.name == "live":
            if not runner.busy:
                runner.start("")  # Live mode listens and watches until Stop
                if not runner.busy:  # refused at once, for instance with no key; it said why
                    return
                new_session = True
            runner.talk(True)
        self.key = KeyDown(self.clock(), mic_was_latched=self.listening)
        if not self.listening:
            self.listen(latched=new_session and self.always_listening)

    def on_talk_stop(self, *_) -> None:
        if self._backends and self.settings.mode == "live":
            self._backends.runner("live").talk(False)  # the key is up even when the press already ended
        key, self.key = self.key, None
        if key and self.listening:
            self.release(tap=self.clock() - key.at < TAP_S, mic_was_latched=key.mic_was_latched)

    def release(self, tap: bool, mic_was_latched: bool) -> None:
        """A tap closes a mic that was latched open before the key went down, and latches open one it
        opened when always listening. A hold keeps a latched mic open and ends push-to-talk."""
        if mic_was_latched:
            if tap:
                self.end_press()
            return
        if tap and self.always_listening:
            self.press.latched = True
        if not self.press.latched:
            self.end_press()

    def end_press(self) -> None:
        self.press.recording = False  # the island keeps listening until the words are made out
        self.voice().stop()

    def on_talk_toggle(self, *_) -> None:
        if self.hands_free:
            return self.talk_hands_free()
        if not self.listening:
            return self.on_talk_start()
        self.key = None
        self.on_talk_stop()
        self.end_press()

    def on_toggle_panel(self, *_) -> None:
        if self.panel.get_visible():
            self.panel.set_visible(False)
        else:
            self.panel.present()

    def on_settings(self, *_) -> None:
        self.open_settings()

    def open_settings(self, key: bool = False) -> None:
        """`key`: the user is here to fill in the Gemini key, so the cursor goes to it."""
        self.prefs = self.prefs or SettingsWindow(self)
        self.prefs.present()
        if key:
            self.prefs.ask_for_key()

    def on_stop(self, *_) -> None:
        self.halt(Cause(Interrupt.STOP, Source.STOP_BUTTON), keep_mic=self.hands_free)

    def halt(self, cause: Cause, keep_mic: bool = False) -> None:
        """End what Do It is doing. A hands-free mic stays open, minus the words not yet sent."""
        if self._backends:
            self._backends.interrupt(cause)
            if not keep_mic:
                self.mic_off()
            elif self.press and self.press.continuous:
                self.voice().discard()
            self._backends.speaker.stop()
            try:
                self._backends.runner(self.settings.mode).stop()
            except Exception as exc:
                self.emit("error", f"Could not stop: {exc}")
        if self.ink:
            self.ink.clear()
        if self.tag:
            self.tag.stop()
        self.record("status", "Stopped")  # the island hears of it from Authority, as for every other stop

    def answered(self, ticket: int, yes: bool) -> None:
        """A click on the question's Yes or No."""
        if self._backends:
            self._backends.answer(yes, ticket)

    def answer_card(self, yes: bool) -> None:
        """A click on the Yes or No of the pill: the answer to the question on the screen, which waits the same 0.4 s
        before it takes one."""
        bubble = self.ink.views.bubble if self.ink else None
        if bubble is not None and bubble.answerable and bubble.takes_clicks(self.ink.clock()):
            self.answered(bubble.ticket, yes)

    def questioned(self, bubble, since: int | None = None) -> None:
        """The overlay put up a question, or took it down. Only one the user can answer counts: in test mode the card
        has no buttons and the act has already ended as no."""
        text = bubble.text.partition("\n")[0] if bubble is not None and bubble.answerable else ""
        if text != self.question:
            self.question = text
            if self.tag:
                self.tag.waiting() if text else self.tag.hide()
            if text:
                self.reads_question = self.say(text, since if since is not None else self.stops())
            elif self.reads_question:
                self.reads_question = False
                self._backends.speaker.stop()
            card = news.Card(text, bubble.ticket, True, False, bubble.deadline - bubble.total_s, bubble.deadline) \
                if text else None
            self.tell(news.Asking(card))

    def on_confirm(self, *_) -> None:
        """`do-it app --confirm`: yes to the question on the overlay, from the user's own shell or key bind."""
        if self._backends:
            self._backends.answer(True)

    # ---- settings
    def set_mode(self, mode: str) -> None:
        if mode == self.settings.mode:
            return
        self.change(mode=mode)
        self.panel.show_mode(mode)
        if self.prefs:
            self.prefs.show_mode(mode)

    def set_speak(self, on: bool) -> None:
        """Whether answers are read aloud. Called only by the settings window; it applies to the running session
        at once and needs no restart, so it does not rebuild the brains."""
        self.settings.speak_answers = on
        self.settings.save(self.path)
        if not on and self._backends:
            self._backends.speaker.stop()

    def set_sounds(self, on: bool) -> None:
        """Whether the app makes its short sounds. Called only by the settings window; it applies at once."""
        self.settings.sounds = on
        self.settings.save(self.path)
        if not on and self.chimes:
            self.chimes.hush()

    def set_consequences(self, value: str) -> None:
        """What happens at a send, delete, payment or post. Called only by the settings window, from the user's own
        click; it applies to the running session at once and needs no restart, so it does not rebuild the brains."""
        if value not in CONSEQUENCES:
            return
        self.settings.consequences = value
        self.settings.save(self.path)
        if self._backends:
            self._backends.consequences(value)

    def set_checks_off(self, off: bool) -> None:
        """The testing switch. Called only by the settings window, from the user's own click; it is not saved, so the
        next start has checks on, and it applies to the running session at once."""
        self.checks_off = off
        if self._backends:
            self._backends.checks_off(off)
        self.tell(news.ChecksOff(off))

    def understood(self) -> UserRules:
        """The user's rules, as Do It understands them on this desk."""
        if self.known is None and self.settings.rules:
            from ..launch import known_apps

            self.known = known_apps()
        phone = getattr(getattr(getattr(self._backends, "host", None), "session", None), "phone", None)
        extra = []
        if phone is not None and phone.apps:
            from ...phone.apps import known

            extra = known(phone.apps)
        return compile_rules(self.settings.rules, [*(self.known or ()), *extra])

    def set_rules(self, rules: list[dict]) -> UserRules:
        """The user's own rules ({"text", "on"}). Called only by the settings window; they hold from the next act, with
        no restart, so the brains are not rebuilt."""
        self.settings.rules = [{"text": r["text"], "on": bool(r.get("on", True))} for r in rules]
        self.settings.save(self.path)
        understood = self.understood()
        if self._backends and hasattr(self._backends, "rules"):
            self._backends.rules(understood)
        return understood

    def keep_session(self, session: str, at: float) -> None:
        """Claude's conversation, from any thread: saved for the next start of the app, which resumes it if recent."""
        GLib.idle_add(self._keep_session, session, at)

    def _keep_session(self, session: str, at: float) -> bool:
        if (self.settings.claude_session, self.settings.claude_session_at) != (session, at):
            self.settings.claude_session, self.settings.claude_session_at = session, at
            self.settings.save(self.path)
        return GLib.SOURCE_REMOVE

    def change(self, **values: str | bool) -> None:
        """Save new settings. The brains read them when built, so drop the built ones."""
        for name, value in values.items():
            setattr(self.settings, name, value)
        self.settings.save(self.path)
        self.panel.show(self.island.look)
        if self._backends:
            self.on_stop()
            self.mic_off()
            self._backends.close()  # a closed voice delivers no more transcripts
            self._backends = None
        if self.settings.mode == "claude" and (self.always_listening or self.warm_on_start):
            self.go_live() if self.always_listening else self.warm()


# ------------------------------------------------------------------------ CLI
def forward(app, action: str | None) -> int:
    """Send `action` to the running app, or become the app. Only actions that start something
    start the app: `--stop` or `--quit` with nothing running just say so."""
    app.register(None)
    if app.get_is_remote():
        if action:
            app.activate_action(action, None)
        else:
            app.activate()
        app.get_dbus_connection().flush_sync(None)  # the call is queued; we exit right after
        return 0
    if action not in (None, *STARTERS):
        print(f"{APP_NAME} is not running.", file=sys.stderr)
        return 1
    app.pending = action
    return app.run(sys.argv[:1])


def main(action: str | None = None) -> int:
    from ...cli import _load_dotenv
    from . import open_log

    if "PYTEST_CURRENT_TEST" not in os.environ:
        _load_dotenv()
    open_log()
    app = DoItApp()
    app.warm_on_start = True
    app.chimes = Chimes(PLAYERS)
    # app.onboard_on_start = True  # the first-run screens are built and tested but not switched on yet
    return forward(app, action)
