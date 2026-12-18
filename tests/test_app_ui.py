"""The Linux app's UI logic and tray, without a display, a session bus or Hyprland."""
from __future__ import annotations

import os
import stat
import subprocess
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from jeepney import DBusAddress, HeaderFields, MessageFlag, new_error, new_method_call, new_method_return, new_signal

from do_it.cli import build_parser
from do_it.config import DEFAULT_PROTECTED_APPS
from do_it.island import Face
from do_it.linux.app.state import APP_NAME
from do_it.linux.app.tray import ICON, ITEM_IFACE, ITEM_PATH, MENU_IFACE, MENU_PATH, PROPS_IFACE, WATCHER, Tray

try:
    from do_it.linux.app import ui
except (ImportError, ValueError):  # no PyGObject, GTK4 or libadwaita here
    ui = None
needs_gtk = pytest.mark.skipif(ui is None, reason="PyGObject with GTK4 and libadwaita is not installed")

SECRET = "AIza-secret-key-0123456789"  # gitleaks:allow (fake key)


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ----------------------------------------------------------------- settings
@needs_gtk
def test_settings_file_is_private_even_over_a_world_readable_one(tmp_path):
    path = tmp_path / "home" / ".do-it" / "app.json"
    ui.Settings(gemini_api_key=SECRET).save(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    path.chmod(0o644)
    ui.Settings(gemini_api_key=SECRET).save(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob("*.tmp"))


@needs_gtk
def test_settings_round_trip_and_bad_files_fall_back_to_defaults(tmp_path):
    path = tmp_path / "app.json"
    assert ui.Settings.load(path) == ui.Settings()
    ui.Settings("live", "sonnet", SECRET, "small.en", "hi-IN").save(path)
    loaded = ui.Settings.load(path)
    assert (loaded.mode, loaded.claude_model, loaded.gemini_api_key, loaded.speech_model, loaded.speech_language) == (
        "live", "sonnet", SECRET, "small.en", "hi-IN")
    path.write_text("{not json")
    assert ui.Settings.load(path) == ui.Settings()
    path.write_text('{"mode": "banana", "extra": "x", "speech_model": 3, "speech_language": "klingon"}')
    assert ui.Settings.load(path) == ui.Settings()
    assert ui.Settings().speech_language == "en"


@needs_gtk
def test_always_listening_is_off_unless_saved_on(tmp_path):
    path = tmp_path / "app.json"
    assert ui.Settings.load(path).live_listen is False
    ui.Settings(mode="live", live_listen=True).save(path)
    assert ui.Settings.load(path).live_listen is True
    path.write_text('{"live_listen": "yes"}')
    assert ui.Settings.load(path).live_listen is False


@needs_gtk
def test_the_name_to_sign_with_is_saved_and_empty_by_default(tmp_path):
    path = tmp_path / "app.json"
    assert ui.Settings.load(path).name == ""
    ui.Settings(name="Aesha").save(path)
    assert ui.Settings.load(path).name == "Aesha"


@needs_gtk
def test_every_speech_language_offered_is_one_the_transcriber_knows():
    from do_it.linux.app.voice import LANGUAGES

    assert set(ui.LANGUAGES) <= set(LANGUAGES)
    assert list(ui.LANGUAGES)[:2] == ["en", "auto"]


@needs_gtk
def test_the_api_key_never_appears_in_repr_str_or_logs(tmp_path, caplog):
    settings = ui.Settings(gemini_api_key=SECRET)
    assert SECRET not in repr(settings) and SECRET not in str(settings)
    with caplog.at_level("DEBUG"):
        settings.save(tmp_path / "app.json")
        ui.Settings.load(tmp_path / "app.json")
    assert SECRET not in caplog.text


# -------------------------------------------------------- action forwarding
class FakeApp:
    def __init__(self, remote: bool):
        self.remote, self.sent, self.pending, self.ran = remote, [], None, 0
        self.flushed = False

    def register(self, _):
        return True

    def get_is_remote(self):
        return self.remote

    def activate_action(self, name, parameter):
        self.sent.append(name)

    def activate(self):
        self.sent.append("activate")

    def get_dbus_connection(self):
        app = self

        class Conn:
            def flush_sync(self, _):
                app.flushed = True

        return Conn()

    def run(self, argv):
        self.ran += 1
        return 0


@needs_gtk
@pytest.mark.parametrize("action", ["talk-start", "talk-stop", "talk-toggle", "toggle-panel", "stop", "confirm", "quit"])
def test_a_running_app_gets_the_action_and_the_message_is_flushed(action):
    app = FakeApp(remote=True)
    assert ui.forward(app, action) == 0
    assert app.sent == [action] and app.flushed and app.ran == 0


@needs_gtk
def test_without_an_action_a_second_launch_just_raises_the_panel():
    app = FakeApp(remote=True)
    assert ui.forward(app, None) == 0
    assert app.sent == ["activate"]


@needs_gtk
@pytest.mark.parametrize("action", ["talk-stop", "stop", "confirm", "quit"])
def test_stop_style_actions_do_not_start_the_app(action, capsys):
    app = FakeApp(remote=False)
    assert ui.forward(app, action) == 1
    assert app.ran == 0
    assert "not running" in capsys.readouterr().err


@needs_gtk
@pytest.mark.parametrize("action", ["talk-start", "talk-toggle", "toggle-panel", None])
def test_start_style_actions_start_the_app_and_run_once_up(action):
    app = FakeApp(remote=False)
    assert ui.forward(app, action) == 0
    assert app.ran == 1 and app.pending == action


def test_the_cli_takes_one_app_command_at_a_time():
    parser = build_parser()
    assert parser.parse_args(["app", "--talk-start"]).action == "talk-start"
    assert parser.parse_args(["app", "--talk-toggle"]).action == "talk-toggle"
    assert parser.parse_args(["app", "--quit"]).action == "quit"
    assert parser.parse_args(["app", "--confirm"]).action == "confirm"
    assert parser.parse_args(["app"]).action is None
    with pytest.raises(SystemExit):
        parser.parse_args(["app", "--talk-start", "--stop"])


def test_the_apps_own_windows_are_protected_apps():
    assert {"do-it-overlay", "do-it-panel", "konsole", "org.kde.konsole"} <= set(DEFAULT_PROTECTED_APPS)


# --------------------------------------------------------- island placement
class FakeHypr:
    def __init__(self, ours=None, others=()):
        base = {"address": "0xaaa", "class": "do-it-overlay", "mapped": True, "floating": False, "pinned": False,
                "monitor": 0, "focusHistoryID": 0, "workspace": {"id": 1, "name": "1"}}
        self.clients = [{**base, **ours}] if ours is not None else []
        self.clients += [{"address": "0xbbb", "class": "zoom", "mapped": True, "focusHistoryID": 1,
                          "workspace": {"id": 1, "name": "1"}}, *others]
        self.monitors = [{"id": 0, "x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 2.0, "transform": 0,
                          "reserved": [0, 40, 0, 0]}]
        self.dispatched = []

    def ask(self, command):
        if command == "j/layers":
            return {}  # no dock
        return self.clients if command == "j/clients" else self.monitors

    def dispatch(self, command):
        self.dispatched.append(command)


@needs_gtk
def test_the_island_goes_on_the_focused_monitor_in_logical_pixels_with_its_bar_band():
    from do_it.island import Rect

    hypr = FakeHypr()
    hypr.monitors = [dict(hypr.monitors[0], name="DP-1", focused=False),
                     {"id": 1, "name": "eDP-1", "x": 1440, "y": 0, "width": 1080, "height": 1920, "scale": 1.0,
                      "transform": 1, "reserved": [0, 30, 0, 0], "focused": True}]
    s = ui.island_screen(hypr)
    assert (s.name, s.area, s.band) == ("eDP-1", Rect(1440, 0, 1920, 1080), 30)  # rotated: its logical width
    hypr.monitors[1]["focused"] = False
    s = ui.island_screen(hypr)
    assert (s.name, s.area, s.band) == ("DP-1", Rect(0, 0, 1440, 900), 40)  # 2880 x 1800 at scale 2, a 40 px bar


class ActiveHypr:
    def __init__(self, active):
        self.active = active

    def ask(self, command):
        assert command == "j/activewindow"
        return self.active


@needs_gtk
def test_text_goes_beside_the_window_the_user_is_in_but_never_one_of_do_its_own():
    firefox = {"class": "firefox", "at": [10, 50], "size": [900, 700]}
    assert ui.active_window(ActiveHypr(firefox)) == (10.0, 50.0, 900.0, 700.0)
    assert ui.active_window(ActiveHypr({})) is None, "an empty workspace"
    assert ui.active_window(ActiveHypr({**firefox, "class": "do-it-panel"})) is None
    assert ui.active_window(None) is None, "no Hyprland"


class FakeKWin:
    def __init__(self, monitors=None, docks=None, clients=None, active=None):
        self._monitors = monitors if monitors is not None else [
            {"name": "DP-1", "x": 0, "y": 0, "width": 2560, "height": 1440, "scale": 1.0,
             "transform": 0, "reserved": [0, 0, 0, 0], "focused": False},
            {"name": "eDP-1", "x": 2560, "y": 0, "width": 2880, "height": 1620, "scale": 1.5,
             "transform": 0, "reserved": [0, 32, 0, 48], "focused": True},
        ]
        self._docks = docks if docks is not None else []
        self._clients = clients if clients is not None else []
        self._active = active
        self.focused: list[str] = []

    def monitors(self):
        return self._monitors

    def docks(self):
        return self._docks

    def clients(self):
        return self._clients

    def active(self):
        return self._active

    def focus(self, address):
        self.focused.append(address)
        return True


@needs_gtk
def test_kwin_island_screen_tracks_focused_monitor_and_avoids_floating_plasma_docks():
    from do_it.island import Rect
    from do_it.island.motion import GAP, Shape, capsule_for

    # Floating Plasma panel at bottom centre (not touching bottom edge, and no reserved band):
    docks = [
        {"cls": "plasmashell", "caption": "", "geo": [2560, 0, 1920, 32], "output": "eDP-1"},  # top bar
        {"cls": "plasmashell", "caption": "", "geo": [3100, 1004, 840, 60], "output": "eDP-1"},  # floating bottom dock
        {"cls": "plasmashell", "caption": "", "geo": [2560, 1020, 200, 56], "output": "eDP-1"},  # side widget
        {"cls": "do-it-overlay", "caption": "", "geo": [3200, 900, 600, 120], "output": "eDP-1"},  # ours: ignored
        {"cls": "plasmashell", "caption": "", "geo": [600, 950, 1000, 60], "output": "DP-1"},  # other monitor
    ]
    kwin_desk = FakeKWin(docks=docks)
    kwin_desk._monitors[1]["reserved"] = [0, 32, 0, 0]
    s = ui.island_screen(kwin_desk)
    assert (s.name, s.area, s.band, s.bottom, s.dock) == ("eDP-1", Rect(2560, 0, 1920, 1080), 32, 0, 1004.0)
    pill = capsule_for(Shape.PILL, s).rect
    assert pill.y + pill.h == 1004.0 - GAP

    # Bottom reserved zone without a dock still keeps above PlacementArea bottom:
    kwin_reserved = FakeKWin(docks=[])
    s2 = ui.island_screen(kwin_reserved)
    assert (s2.band, s2.bottom, s2.dock) == (32, 48, None)

    # KWin failure falls back to GDK monitor 0 (or None when headless without display):
    broken = FakeKWin()
    broken.monitors = lambda: (_ for _ in ()).throw(RuntimeError("dbus down"))
    try:
        from gi.repository import Gdk
        has_display = Gdk.Display.get_default() is not None
    except Exception:
        has_display = False
    if has_display:
        assert ui.island_screen(broken) is not None


@needs_gtk
def test_kwin_active_window_and_delegation(monkeypatch):
    from do_it.linux import kwin as kwin_mod
    from do_it.linux.app.desk import KWin

    firefox = {"class": "firefox", "at": [40, 80], "size": [1100, 720]}
    assert ui.active_window(FakeKWin(active=firefox)) == (40.0, 80.0, 1100.0, 720.0)
    assert ui.active_window(FakeKWin(active=None)) is None
    assert ui.active_window(FakeKWin(active={**firefox, "class": "do-it-panel"})) is None
    assert ui.active_window(FakeKWin(active={**firefox, "class": "do-it-overlay"})) is None

    broken = FakeKWin()
    broken.active = lambda: (_ for _ in ()).throw(RuntimeError("dbus down"))
    assert ui.active_window(broken) is None

    monkeypatch.setattr(kwin_mod, "is_available", lambda: True)
    monkeypatch.setattr(kwin_mod, "monitors", lambda: [{"name": "eDP-1"}])
    monkeypatch.setattr(kwin_mod, "clients", lambda: [{"address": "{1}"}])
    monkeypatch.setattr(kwin_mod, "active_window", lambda: firefox)
    monkeypatch.setattr(kwin_mod, "docks", lambda: [{"cls": "plasmashell"}])
    monkeypatch.setattr(kwin_mod, "focus_window", lambda addr: addr == "{1}")

    kw = KWin()
    assert kw.monitors() == [{"name": "eDP-1"}]
    assert kw.clients() == [{"address": "{1}"}]
    assert kw.active() == firefox
    assert kw.docks() == [{"cls": "plasmashell"}]
    assert kw.focus("{1}") is True

    monkeypatch.setattr(kwin_mod, "is_available", lambda: False)
    with pytest.raises(RuntimeError):
        KWin()


# ------------------------------------------------------- Live mode's voice
class FakePlayer:
    """A pw-play that keeps what it is fed. With `block`, a write waits until the player is killed."""

    def __init__(self, argv, block=False):
        self.argv, self.block, self.data = argv, block, bytearray()
        self.writing, self.killed = threading.Event(), threading.Event()
        self.stdin = self

    def write(self, pcm):
        self.writing.set()
        if self.block:
            self.killed.wait(3)
        if self.killed.is_set():
            raise BrokenPipeError
        self.data += pcm

    def flush(self):
        pass

    def close(self):
        pass

    def poll(self):
        return 0 if self.killed.is_set() else None

    def kill(self):
        self.killed.set()

    def wait(self):
        return 0


def players(block_first=False):
    made = []

    def popen(argv, **kwargs):
        assert kwargs["stdin"] is subprocess.PIPE
        made.append(FakePlayer(argv, block=block_first and not made))
        return made[-1]

    return made, popen


@needs_gtk
def test_live_speech_is_piped_to_one_player_in_order(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    speaker = ui.Speaker(popen=popen)
    try:
        for chunk in (b"ab", b"cd", b"ef"):
            speaker.play(chunk)
        assert wait_for(lambda: made and made[0].data == b"abcdef")
        assert len(made) == 1
        assert made[0].argv == ["pw-play", "--rate", "24000", "--channels", "1", "--format", "s16",
                                "--latency", "100ms", "--raw", "-"]
    finally:
        speaker.close()
    assert made[0].killed.is_set() and not speaker._thread.is_alive()


@needs_gtk
def test_stop_cuts_off_what_is_playing_and_drops_what_is_queued(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players(block_first=True)
    speaker = ui.Speaker(popen=popen)
    try:
        speaker.play(b"1")
        assert wait_for(lambda: made and made[0].writing.is_set())  # the player's pipe is full
        speaker.play(b"2")
        speaker.play(b"3")
        speaker.stop()
        assert made[0].killed.is_set()
        speaker.play(b"4")
        speaker.next_turn()
        speaker.play(b"5")
        assert wait_for(lambda: len(made) == 2 and made[1].data == b"5")
        assert made[0].data == b""
    finally:
        speaker.close()


@needs_gtk
def test_a_stop_after_the_reply_ended_drops_nothing_that_comes_next(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    speaker = ui.Speaker(popen=popen)
    try:
        speaker.play(b"1")
        speaker.next_turn()
        speaker.stop()
        speaker.play(b"2")
        assert wait_for(lambda: made and made[-1].data == b"2")
    finally:
        speaker.close()


@needs_gtk
def test_a_new_reply_replaces_the_old_and_a_stop_ends_only_its_own_turn(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    speaker = ui.Speaker(popen=popen)
    try:
        first = speaker.begin()
        assert speaker.play(b"1", first)
        second = speaker.begin()
        assert second != first and not speaker.play(b"x", first), "the replaced reply is refused"
        assert speaker.play(b"2", second)
        speaker.stop()
        assert not speaker.play(b"y", second), "a stop ends the turn even before it played anything"
        third = speaker.begin()
        assert speaker.play(b"3", third) and speaker.play(b"4")
        assert wait_for(lambda: made and made[-1].data == b"34")
        assert b"x" not in b"".join(p.data for p in made) and b"y" not in b"".join(p.data for p in made)
    finally:
        speaker.close()


@needs_gtk
def test_begin_is_one_locked_step_so_a_stop_cannot_fall_between_its_parts(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    speaker = ui.Speaker(popen=popen)

    class Counting:
        def __init__(self, lock):
            self.lock, self.taken = lock, 0

        def __enter__(self):
            self.taken += 1
            return self.lock.__enter__()

        def __exit__(self, *exc):
            return self.lock.__exit__(*exc)

    try:
        speaker._lock = counting = Counting(speaker._lock)
        turn = speaker.begin()
        assert counting.taken == 1
        speaker.stop()
        assert not speaker.play(b"x", turn)
        assert speaker.begin(since=0) is None, "a stop came after what was to be said was made"
        assert speaker.begin(since=speaker.stops) is not None
    finally:
        speaker.close()


@needs_gtk
def test_the_mic_is_silenced_until_three_tenths_of_a_second_after_the_voice_ends(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    now = [100.0]
    speaker = ui.Speaker(popen=popen, clock=lambda: now[0])
    try:
        speaker.play(bytes(ui.AUDIO_RATE * 2))  # one second
        for at, audible in ((100.0 + 1 + 0.29, True), (100.0 + 1 + 0.31, False)):
            now[0] = at
            assert speaker.audible() is audible, at
    finally:
        speaker.close()


@needs_gtk
def test_play_never_waits_for_a_player_that_is_starting(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    starting, go = threading.Event(), threading.Event()

    def slow(argv, **kwargs):
        starting.set()
        go.wait(3)
        return popen(argv, **kwargs)

    speaker = ui.Speaker(popen=slow)
    try:
        speaker.play(b"1")
        assert starting.wait(3)
        t0 = time.monotonic()
        speaker.play(b"2")
        assert time.monotonic() - t0 < 0.5
        go.set()
        assert wait_for(lambda: made and made[0].data == b"12")
    finally:
        go.set()
        speaker.close()


@needs_gtk
def test_without_a_player_speech_is_dropped_with_one_warning(monkeypatch, caplog):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: None)
    made, popen = players()
    speaker = ui.Speaker(popen=popen)
    with caplog.at_level("WARNING"):
        for chunk in (b"1", b"2", b"3"):
            speaker.play(chunk)
        assert wait_for(lambda: speaker._queue.empty() and "no audio player" in caplog.text)
        assert not speaker.audible()
        speaker.close()
    assert made == []
    assert caplog.text.count("no audio player") == 1


@needs_gtk
def test_the_speaker_knows_while_its_voice_is_still_in_the_room(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    now = [100.0]
    speaker = ui.Speaker(popen=popen, clock=lambda: now[0])
    half_second = bytes(ui.AUDIO_RATE)
    try:
        assert not speaker.audible()
        speaker.play(half_second)
        speaker.play(half_second)
        for t, audible in ((100.9, True), (101.0 + ui.ECHO_TAIL_S - 0.01, True), (101.0 + ui.ECHO_TAIL_S + 0.01, False)):
            now[0] = t
            assert speaker.audible() is audible, t
        speaker.play(half_second)
        assert speaker.audible()
        speaker.stop()
        assert not speaker.audible()
    finally:
        speaker.close()


@needs_gtk
def test_a_voice_that_begins_is_announced_once_however_many_chunks_it_has(monkeypatch):
    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    now = [100.0]
    speaker = ui.Speaker(popen=popen, clock=lambda: now[0])
    began = []
    speaker.on_begin = lambda: began.append(now[0])
    second = bytes(ui.AUDIO_RATE * 2)
    try:
        speaker.play(second)
        speaker.play(second)
        assert began == [100.0]
        now[0] = 103.0
        speaker.play(second)
        speaker.stop()
        now[0] = 104.0
        speaker.begin()
        speaker.play(second)
        assert began == [100.0, 103.0, 104.0]
    finally:
        speaker.close()


@needs_gtk
def test_live_mode_hears_silence_instead_of_do_its_own_voice(monkeypatch, tmp_path):
    from test_app_voice import StreamMic, tone

    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    mic, sink = StreamMic(), []
    settings = ui.Settings(mode="live")
    backends = ui.RealBackends(settings, lambda *e: None, sink.append, mic_factory=mic, popen=popen)
    try:
        backends.voice("live").start(lambda heard: None)
        backends.speaker.play(bytes(ui.AUDIO_RATE // 5))
        mic.feed(tone(0.1))
        assert wait_for(lambda: not backends.speaker.audible(), timeout=2)
        mic.feed(tone(0.1))
        backends.voice("live").stop()
        assert b"".join(sink[:2]) == bytes(len(tone(0.1)))
        assert b"".join(sink[2:4]) == tone(0.1)
    finally:
        backends.close()


@needs_gtk
def test_the_talk_key_cuts_off_a_reply_so_the_rest_of_it_never_mutes_the_user(monkeypatch):
    from test_app_voice import StreamMic, tone

    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    mic, sink = StreamMic(), []
    settings = ui.Settings(mode="live")
    backends = ui.RealBackends(settings, lambda *e: None, sink.append, mic_factory=mic, popen=popen)
    speaker = backends.speaker
    try:
        backends.voice("live").start(lambda heard: None)
        speaker.play(bytes(ui.AUDIO_RATE * 4))
        speaker.stop()
        speaker.play(bytes(ui.AUDIO_RATE * 4))
        mic.feed(tone(0.1))
        speaker.next_turn()
        speaker.play(bytes(ui.AUDIO_RATE * 4))
        mic.feed(tone(0.1))
        backends.voice("live").stop()
        assert b"".join(sink[:2]) == tone(0.1)
        assert b"".join(sink[2:4]) == bytes(len(tone(0.1)))
    finally:
        backends.close()


@needs_gtk
def test_speech_soon_after_do_its_voice_ends_is_logged_once_to_tune_the_echo_tail(monkeypatch, caplog):
    from test_app_voice import StreamMic, tone

    monkeypatch.setattr(ui.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    made, popen = players()
    mic, sink = StreamMic(), []
    backends = ui.RealBackends(ui.Settings(mode="live"), lambda *e: None, sink.append, mic_factory=mic, popen=popen)
    try:
        backends.voice("live").start(lambda heard: None)
        backends.speaker.play(bytes(ui.AUDIO_RATE // 10))
        assert wait_for(lambda: not backends.speaker.audible(), timeout=2)
        with caplog.at_level("INFO"):
            mic.feed(tone(0.2))
        backends.voice("live").stop()
    finally:
        backends.close()
    assert caplog.text.count("after Do It's voice ended") == 1


# ----------------------------------------------------------------- tray (SNI)
def call(path, iface, member, signature="", body=()):
    return new_method_call(DBusAddress(path, bus_name=":1.5", interface=iface), member, signature, body)


def labels(layout):
    return [child[1][1].get("label", ("s", "-"))[1] for child in layout[2]]


def test_the_item_publishes_a_themed_icon_status_tooltip_and_menu_path():
    tray = Tray(lambda name: None)
    reply = tray.handle(call(ITEM_PATH, PROPS_IFACE, "GetAll", "s", (ITEM_IFACE,)))
    (props,) = reply.body
    assert reply.header.fields[HeaderFields.reply_serial] == -1
    assert props["IconName"] == ("s", ICON)
    assert props["Category"] == ("s", "ApplicationStatus") and props["Status"] == ("s", "Active")
    assert props["Title"] == ("s", APP_NAME) and props["Id"] == ("s", "do-it")
    assert props["Menu"] == ("o", MENU_PATH) and props["ItemIsMenu"] == ("b", False)
    assert props["ToolTip"] == ("(sa(iiay)ss)", (ICON, [], APP_NAME, "Idle"))
    assert props["IconPixmap"] == ("a(iiay)", [])


def test_a_single_property_read_and_the_tooltip_following_the_status():
    tray = Tray(lambda name: None)
    tray.status = "Acting"
    reply = tray.handle(call(ITEM_PATH, PROPS_IFACE, "Get", "ss", (ITEM_IFACE, "ToolTip")))
    assert reply.body[0][1][3] == "Acting"
    unknown = tray.handle(call(ITEM_PATH, PROPS_IFACE, "Get", "ss", (ITEM_IFACE, "Nope")))
    assert unknown.header.fields[HeaderFields.error_name] == "org.freedesktop.DBus.Error.UnknownProperty"
    readonly = tray.handle(call(ITEM_PATH, PROPS_IFACE, "Set", "ssv", (ITEM_IFACE, "IconName", ("s", "x"))))
    assert readonly.header.fields[HeaderFields.error_name] == "org.freedesktop.DBus.Error.PropertyReadOnly"


def test_activate_toggles_the_panel_and_the_other_clicks_are_no_ops():
    seen = []
    tray = Tray(seen.append)
    assert tray.handle(call(ITEM_PATH, ITEM_IFACE, "Activate", "ii", (10, 10))).body == ()
    for member, sig, body in (("ContextMenu", "ii", (1, 1)), ("SecondaryActivate", "ii", (1, 1)), ("Scroll", "is", (1, "v"))):
        assert tray.handle(call(ITEM_PATH, ITEM_IFACE, member, sig, body)).body == ()
    assert seen == ["toggle-panel"]


def test_the_menu_layout_lists_the_five_entries_with_a_separator():
    tray = Tray(lambda name: None)
    revision, layout = tray.handle(call(MENU_PATH, MENU_IFACE, "GetLayout", "iias", (0, -1, []))).body
    assert revision == 1
    root_id, root_props, children = layout
    assert root_id == 0 and root_props["children-display"] == ("s", "submenu")
    assert labels(layout) == ["Show panel", "Talk", "Stop", "Settings", "-", "Quit"]
    assert [child[0] for child in children] == ["(ia{sv}av)"] * 6
    assert children[4][1][1] == {"type": ("s", "separator")}
    assert children[0][1][1]["enabled"] == ("b", True)


def test_a_menu_layout_of_depth_zero_has_no_children_and_property_names_filter():
    tray = Tray(lambda name: None)
    _, layout = tray.handle(call(MENU_PATH, MENU_IFACE, "GetLayout", "iias", (0, 0, []))).body
    assert layout[2] == []
    _, layout = tray.handle(call(MENU_PATH, MENU_IFACE, "GetLayout", "iias", (0, 1, ["label"]))).body
    assert layout[2][0][1][1] == {"label": ("s", "Show panel")}


def test_menu_group_properties_and_single_properties():
    tray = Tray(lambda name: None)
    (items,) = tray.handle(call(MENU_PATH, MENU_IFACE, "GetGroupProperties", "aias", ([6], ["label"]))).body
    assert items == [(6, {"label": ("s", "Quit")})]
    (everything,) = tray.handle(call(MENU_PATH, MENU_IFACE, "GetGroupProperties", "aias", ([], []))).body
    assert [item[0] for item in everything] == [1, 2, 3, 4, 5, 6]
    (value,) = tray.handle(call(MENU_PATH, MENU_IFACE, "GetProperty", "is", (1, "label"))).body
    assert value == ("s", "Show panel")
    assert tray.handle(call(MENU_PATH, MENU_IFACE, "AboutToShow", "i", (0,))).body == (False,)
    (props,) = tray.handle(call(MENU_PATH, PROPS_IFACE, "GetAll", "s", (MENU_IFACE,))).body
    assert props["Version"] == ("u", 3) and props["Status"] == ("s", "normal")


def test_clicking_menu_entries_runs_their_actions_and_ignores_other_events():
    seen = []
    tray = Tray(seen.append)
    for item_id in (1, 2, 3, 4, 6):
        tray.handle(call(MENU_PATH, MENU_IFACE, "Event", "isvu", (item_id, "clicked", ("s", ""), 0)))
    tray.handle(call(MENU_PATH, MENU_IFACE, "Event", "isvu", (6, "hovered", ("s", ""), 0)))
    tray.handle(call(MENU_PATH, MENU_IFACE, "Event", "isvu", (5, "clicked", ("s", ""), 0)))  # the separator
    group = [(1, "clicked", ("s", ""), 0), (3, "opened", ("s", ""), 0)]
    assert tray.handle(call(MENU_PATH, MENU_IFACE, "EventGroup", "a(isvu)", (group,))).body == ([],)
    assert seen == ["toggle-panel", "talk-toggle", "stop", "settings", "quit", "toggle-panel"]


def test_a_failing_action_does_not_break_the_tray():
    def boom(name):
        raise RuntimeError(name)

    tray = Tray(boom)
    assert tray.handle(call(ITEM_PATH, ITEM_IFACE, "Activate", "ii", (0, 0))).body == ()


def test_unknown_objects_and_methods_get_errors_and_no_reply_calls_get_none():
    tray = Tray(lambda name: None)
    assert tray.handle(call("/nope", ITEM_IFACE, "Activate", "ii", (0, 0))).header.fields[HeaderFields.error_name] \
        == "org.freedesktop.DBus.Error.UnknownObject"
    assert tray.handle(call(ITEM_PATH, ITEM_IFACE, "Explode")).header.fields[HeaderFields.error_name] \
        == "org.freedesktop.DBus.Error.UnknownMethod"
    quiet = call(ITEM_PATH, ITEM_IFACE, "Activate", "ii", (0, 0))
    quiet.header.flags = MessageFlag.no_reply_expected
    assert tray.handle(quiet) is None


def test_introspection_describes_both_interfaces():
    tray = Tray(lambda name: None)
    item, menu = (tray.handle(call(path, "org.freedesktop.DBus.Introspectable", "Introspect")).body[0]
                  for path in (ITEM_PATH, MENU_PATH))
    assert ITEM_IFACE in item and 'name="ToolTip"' in item
    assert MENU_IFACE in menu and 'name="GetLayout"' in menu


def test_published_property_types_match_the_introspection_and_kdes_interface():
    import xml.etree.ElementTree as ET

    from do_it.linux.app.tray import INTROSPECT

    tray = Tray(lambda name: None)
    for path, props in ((ITEM_PATH, tray.item_properties()), (MENU_PATH, tray.menu_properties())):
        declared = {p.get("name"): p.get("type") for p in ET.fromstring(INTROSPECT[path]).iter("property")}
        assert declared == {name: sig for name, (sig, _) in props.items()}
    assert tray.item_properties()["WindowId"] == ("i", 0)  # "i" in org.kde.StatusNotifierItem.xml


class FakeRouter:
    """Just enough of jeepney's router: it records sends and answers bus calls like a bus would."""

    def __init__(self, watcher_present=True):
        self.watcher_present, self.calls, self.sent = watcher_present, [], []

    def send_and_get_reply(self, msg, timeout=None):
        member = msg.header.fields[HeaderFields.member]
        self.calls.append((member, msg.body))
        if member == "RegisterStatusNotifierItem" and not self.watcher_present:
            return new_error(msg, "org.freedesktop.DBus.Error.ServiceUnknown", "s", ("no watcher",))
        return new_method_return(msg, "u", (1,)) if member == "RequestName" else new_method_return(msg)

    def send(self, msg):
        self.sent.append(msg)

    @contextmanager
    def filter(self, rule, queue=None, bufsize=1):
        yield queue


def running_tray(router, **kwargs):
    @contextmanager
    def connect():
        yield router

    tray = Tray(kwargs.pop("on_action", lambda name: None), connect=connect)
    tray.start()
    return tray


def test_the_tray_takes_a_name_and_registers_with_the_watcher_on_its_thread():
    router = FakeRouter()
    tray = running_tray(router)
    try:
        assert tray.registered.wait(3)
        members = [c[0] for c in router.calls]
        assert members == ["AddMatch", "RequestName", "RegisterStatusNotifierItem"]
        assert router.calls[1][1][0] == tray.name == f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        assert router.calls[2][1] == (tray.name,)
    finally:
        tray.close()
    assert not tray._thread.is_alive()


def test_the_tray_answers_incoming_calls_and_signals_a_new_tooltip():
    router = FakeRouter()
    seen = []
    tray = running_tray(router, on_action=seen.append)
    try:
        assert tray.registered.wait(3)
        tray._inbox.put(call(MENU_PATH, MENU_IFACE, "Event", "isvu", (6, "clicked", ("s", ""), 0)))
        assert wait_for(lambda: seen == ["quit"] and router.sent)
        assert router.sent[-1].header.fields[HeaderFields.reply_serial] == -1
        router.sent.clear()
        tray.set_status("Listening")
        tray.set_status("Listening")  # no change, no signal
        assert [m.header.fields[HeaderFields.member] for m in router.sent] == ["NewToolTip"]
        assert router.sent[0].header.fields[HeaderFields.path] == ITEM_PATH
    finally:
        tray.close()


def test_the_tray_registers_when_the_watcher_shows_up_later():
    router = FakeRouter(watcher_present=False)
    tray = running_tray(router)
    try:
        assert wait_for(lambda: [c[0] for c in router.calls].count("RegisterStatusNotifierItem") == 1)
        assert not tray.registered.is_set()
        router.watcher_present = True
        gone = new_signal(DBusAddress("/org/freedesktop/DBus", interface="org.freedesktop.DBus"),
                          "NameOwnerChanged", "sss", (WATCHER, ":1.9", ""))
        tray._inbox.put(gone)  # the watcher leaving is not a reason to register
        up = new_signal(DBusAddress("/org/freedesktop/DBus", interface="org.freedesktop.DBus"),
                        "NameOwnerChanged", "sss", (WATCHER, "", ":1.9"))
        tray._inbox.put(up)
        assert tray.registered.wait(3)
        assert [c[0] for c in router.calls].count("RegisterStatusNotifierItem") == 2
    finally:
        tray.close()


def test_a_session_without_a_bus_leaves_the_tray_off_instead_of_crashing():
    @contextmanager
    def no_bus():
        raise FileNotFoundError("no session bus")
        yield

    tray = Tray(lambda name: None, connect=no_bus)
    tray.start()
    tray._thread.join(3)
    assert not tray._thread.is_alive() and not tray.registered.is_set()
    tray.set_status("Acting")  # still safe to call
    tray.close()


# ------------------------------------------------------------- push-to-talk
class Island:
    """The island with no window: its real model, and every look it would show."""

    def __init__(self):
        from do_it.island.model import HIDDEN, IslandModel

        self.model, self.look, self.shown, self.board = IslandModel(), HIDDEN, [], None
        self.on_look = lambda shown: None

    def fold(self, batch):
        from do_it.island import look, reduce

        for at, n in batch:
            self.model = reduce(self.model, n, at)
        shown = look(self.model, time.monotonic())
        if shown != self.look:
            self.look = shown
            self.shown.append(shown)
            self.on_look(shown)
        return shown

    def close(self):
        pass


def event(app, kind, text=""):
    """A runner's line, delivered as the main loop would."""
    app.emit(kind, text)
    app._drain()


class Panel:
    def __init__(self, visible=False):
        self.events = []
        self.visible = visible

    def record(self, kind, text):
        self.events.append((kind, text))

    def show(self, look):
        pass

    def set_level(self, level):
        pass

    def get_visible(self):
        return self.visible

    def set_visible(self, visible):
        self.visible = visible

    def present(self):
        self.visible = True


class TaskRunner:
    name, busy = "claude", False

    def __init__(self):
        self.tasks, self.warmed = [], 0

    def start(self, task, started=None):
        self.tasks.append(task)

    def warm(self, screen=False):
        self.warmed += 1

    def stop(self):
        pass

    def feed_audio(self, pcm):
        pass

    def close(self):
        pass


def talking_app(tmp_path, mics, transcribe=lambda pcm: "open the downloads folder"):
    """The app with a real PushToTalk on fake mics (one per press), and no windows, tray or bus."""
    from types import SimpleNamespace

    from do_it.linux.app.voice import PushToTalk

    runner = TaskRunner()

    def backends(settings, on_event, on_audio, ink):
        voice = PushToTalk(transcribe, mic_factory=lambda *callbacks: mics.pop(0)(*callbacks))
        speaker = SimpleNamespace(stop=lambda: None, close=lambda: None)
        return SimpleNamespace(voice=lambda mode: voice, speaker=speaker, say=lambda text: None, speaking=lambda: False, runner=lambda mode: runner, close=voice.close,
                               interrupt=lambda cause: None, ink=ink)

    app = ui.DoItApp(backends=backends, make_tray=None, path=tmp_path / "app.json")
    app.island, app.panel = Island(), Panel()
    return app, runner


@needs_gtk
def test_yes_comes_from_the_confirm_action_or_a_click_on_the_button_and_goes_to_the_running_brain(tmp_path):
    from types import SimpleNamespace

    answers = []
    backends = SimpleNamespace(answer=lambda yes, ticket=None: answers.append((yes, ticket)), close=lambda: None)
    app = ui.DoItApp(backends=lambda *_: backends, make_tray=None, path=tmp_path / "app.json")
    app.answered(4, True)
    assert answers == [], "nothing is running, so there is nothing to answer"
    app.backends()
    app.lookup_action("confirm").activate(None)
    app.answered(4, False)
    app.answered(5, True)
    assert answers == [(True, None), (False, 4), (True, 5)]


def press(app, *actions):
    for name in actions:
        app.lookup_action(name).activate(None)
        pump()


def pump(cond=lambda: False, timeout=0.3):
    """Run the GTK main context, where voice and runner callbacks land, until cond() or the timeout."""
    from gi.repository import GLib

    context, end = GLib.MainContext.default(), time.monotonic() + timeout
    while time.monotonic() < end:
        while context.iteration(False):
            pass
        if cond():
            return True
        time.sleep(0.01)
    return cond()


@needs_gtk
def test_a_mic_that_cannot_start_says_why_and_releasing_does_not_leave_it_thinking(tmp_path):
    from test_app_voice import FakeMic

    app, runner = talking_app(tmp_path, [FakeMic(fail="no recorder found")])
    press(app, "talk-start")
    assert (app.island.look.face, app.island.look.detail) == (Face.ERROR, "no recorder found")
    press(app, "talk-stop")
    assert app.island.look.face is Face.ERROR


@needs_gtk
def test_after_a_failed_mic_and_a_stop_the_next_clip_still_becomes_a_task(tmp_path):
    from test_app_voice import FakeMic, tone

    app, runner = talking_app(tmp_path, [FakeMic(fail="no recorder found"), FakeMic(tone(1.0))])
    press(app, "talk-start", "stop", "talk-start", "talk-stop")
    assert pump(lambda: runner.tasks, timeout=3), "the transcript was dropped"
    assert runner.tasks == ["open the downloads folder"]


@needs_gtk
def test_stop_while_transcribing_drops_the_transcript(tmp_path):
    from test_app_voice import FakeMic, tone

    heard = threading.Event()

    def slow(pcm):
        heard.wait(5)
        return "delete my downloads"

    app, runner = talking_app(tmp_path, [FakeMic(tone(1.0))], transcribe=slow)
    press(app, "talk-start", "talk-stop")
    assert app.island.look.face is Face.LISTENING, "its words are still being made out"
    press(app, "stop")
    heard.set()
    pump(timeout=0.5)
    assert runner.tasks == [] and app.island.look.face is Face.HIDDEN


@needs_gtk
def test_a_clip_with_nothing_said_puts_the_island_back_to_hidden(tmp_path):
    from test_app_voice import FakeMic, silence

    app, runner = talking_app(tmp_path, [FakeMic(silence(1.0))])
    press(app, "talk-start", "talk-stop")
    assert pump(lambda: app.island.look.face is Face.HIDDEN, timeout=3)
    assert runner.tasks == []


@needs_gtk
@pytest.mark.parametrize("kind,text", [("done", "Opened Downloads"), ("error", "Konsole is protected"),
                                       ("status", "Idle")])
def test_labels_and_text_start_to_go_when_the_request_ends(tmp_path, kind, text):
    from do_it import ink
    from do_it.act.mapping import Mapping
    from do_it.commands import parse_all

    app, runner = talking_app(tmp_path, [])
    app.ink = ink.Ink(SimpleNamespace(show=lambda scene, views: None))
    app.submit("label everyone")
    app.ink.apply(parse_all('point 10 10 "Aesha"\ntext "Aesha is on the left"\n'), Mapping(100, 100, 0, 0, 100, 100))
    event(app, "step", "Labelled Aesha")
    assert all(i.until == ink.UNTIL_REQUEST_ENDS for i in app.ink.scene.items)
    event(app, kind, text)
    assert app.ink.scene.items and all(i.until < ink.UNTIL_REQUEST_ENDS for i in app.ink.scene.items)


@needs_gtk
def test_the_brains_draw_on_the_apps_ink(tmp_path):
    app, _ = talking_app(tmp_path, [])
    app.ink = object()
    assert app.backends().ink is app.ink


def panel_desk(panel_focused=True):
    """The first live test: the panel tiled beside Orca, Teams on workspace 3."""
    ws1 = {"id": 1, "name": "1"}
    hypr = FakeHypr()
    hypr.clients = [
        {"address": "0xpanel", "class": "do-it-panel", "mapped": True, "workspace": ws1,
         "focusHistoryID": 0 if panel_focused else 1},
        {"address": "0xteams", "class": "teams-for-linux", "mapped": True, "workspace": {"id": 3, "name": "3"},
         "focusHistoryID": 1 if panel_focused else 0},
        {"address": "0xorca", "class": "orca-ide", "mapped": True, "workspace": ws1, "focusHistoryID": 2},
    ]
    return hypr


@needs_gtk
def test_a_task_typed_in_the_panel_hides_it_and_gives_the_keyboard_back(tmp_path):
    app, runner = talking_app(tmp_path, [])
    app.panel, app.hypr = Panel(visible=True), panel_desk()
    app.submit("open firefox")
    assert runner.tasks == ["open firefox"]
    assert not app.panel.get_visible()  # it no longer covers half the screen, nor takes the keys
    # Back to the window the user was in on this workspace, not Teams on another one.
    assert app.hypr.dispatched == ['hl.dsp.focus({ window = "address:0xorca" })']
    press(app, "toggle-panel")
    assert app.panel.get_visible() is True  # back on demand


@needs_gtk
def test_a_spoken_task_leaves_focus_where_the_user_has_it(tmp_path):
    app, runner = talking_app(tmp_path, [])
    app.panel, app.hypr = Panel(visible=True), panel_desk(panel_focused=False)
    app.submit("open firefox")
    assert not app.panel.get_visible() and app.hypr.dispatched == []


@needs_gtk
def test_kwin_panel_step_aside_focuses_previous_window_on_current_desktop(tmp_path):
    ws1, ws2 = {"id": 1, "name": "1"}, {"id": 2, "name": "2"}
    clients = [
        {"address": "{panel}", "class": "do-it-panel", "mapped": True, "workspace": ws1, "focusHistoryID": 0},
        {"address": "{overlay}", "class": "do-it-overlay", "mapped": True, "workspace": ws1, "focusHistoryID": 1},
        {"address": "{code-ws2}", "class": "code", "mapped": True, "workspace": ws2, "focusHistoryID": 2},
        {"address": "{hidden}", "class": "konsole", "mapped": False, "workspace": ws1, "focusHistoryID": 3},
        {"address": "{orca}", "class": "orca-ide", "mapped": True, "workspace": ws1, "focusHistoryID": 4},
        {"address": "{firefox}", "class": "firefox", "mapped": True, "workspace": ws1, "focusHistoryID": 5},
    ]
    app, runner = talking_app(tmp_path, [])
    desk = FakeKWin(clients=clients)
    app.panel, app.hypr = Panel(visible=True), desk
    app.submit("open firefox")
    assert runner.tasks == ["open firefox"]
    assert not app.panel.get_visible()
    assert desk.focused == ["{orca}"]

    # Spoken task when user is already focused in another window leaves focus untouched:
    unfocused = FakeKWin(clients=[{**c, "focusHistoryID": 1 if c["address"] == "{panel}" else 0 if c["address"] == "{orca}" else c["focusHistoryID"]} for c in clients])
    app.panel, app.hypr = Panel(visible=True), unfocused
    app.submit("open firefox")
    assert unfocused.focused == []


@needs_gtk
def test_startup_selects_hypr_or_kwin_from_desktop_and_survives_unavailable_kwin(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.Adw.Application, "do_startup", lambda self: None)
    monkeypatch.setattr(ui.DoItApp, "hold", lambda self: None)
    monkeypatch.setattr(ui, "layer_shell", lambda: None)
    monkeypatch.setattr(ui, "PanelWindow", lambda app: Panel())
    monkeypatch.setattr(ui, "Island", lambda *a, **k: Island())
    monkeypatch.setattr(ui, "InkLayer", lambda ls: SimpleNamespace(mode="none", on_answer=None, stops=None,
                                                                   on_question=None, shown_since=0))
    monkeypatch.setattr(ui, "TagLayer", lambda *a, **k: None)
    monkeypatch.setattr(ui.phone_name, "PhoneNameLayer", lambda *a, **k: None)

    sentinel_kwin = object()
    monkeypatch.setattr(ui, "desktop", lambda: "kde")
    monkeypatch.setattr(ui, "KWin", lambda: sentinel_kwin)
    app = ui.DoItApp(make_tray=None, path=tmp_path / "kde-ok" / "app.json")
    app.do_startup()
    assert app.hypr is sentinel_kwin

    monkeypatch.setattr(ui, "KWin", lambda: (_ for _ in ()).throw(RuntimeError("no dbus")))
    app_fail = ui.DoItApp(make_tray=None, path=tmp_path / "kde-fail" / "app.json")
    app_fail.do_startup()
    assert app_fail.hypr is None

    sentinel_hypr = object()
    monkeypatch.setattr(ui, "desktop", lambda: "hyprland")
    monkeypatch.setattr(ui, "Hypr", lambda: sentinel_hypr)
    app_hypr = ui.DoItApp(make_tray=None, path=tmp_path / "hypr" / "app.json")
    app_hypr.do_startup()
    assert app_hypr.hypr is sentinel_hypr


class LiveTaskRunner(TaskRunner):
    name, busy = "live", True

    def __init__(self):
        super().__init__()
        self.held = []

    def talk(self, down):
        self.held.append(down)


@needs_gtk
def test_live_mode_knows_when_the_talk_key_is_held(tmp_path):
    from test_app_voice import FakeMic, tone

    app, _ = talking_app(tmp_path, [FakeMic(tone(1.0))])
    runner = LiveTaskRunner()
    app._backends = app.backends()
    app._backends.runner = lambda mode: runner
    app.settings.mode = "live"
    press(app, "talk-start")
    assert runner.held == [True]
    press(app, "talk-stop")
    assert runner.held == [True, False]


class LiveListener(TaskRunner):
    """Live mode as the app sees it: busy from start to stop, hearing what the mic sends."""
    name = "live"

    def __init__(self):
        super().__init__()
        self.busy, self.held, self.heard = False, [], bytearray()

    def start(self, task, started=None):
        self.tasks.append(task)
        self.busy = True

    def stop(self):
        self.busy = False

    def talk(self, down):
        self.held.append(down)

    def feed_audio(self, pcm):
        self.heard += pcm


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def listening_app(tmp_path, mic, listen=True):
    """Live mode with a stream-only voice on one fake mic that stays open, and no windows, tray or bus."""
    from types import SimpleNamespace

    from do_it.linux.app.voice import LiveMic

    runner, cut = LiveListener(), []

    def backends(settings, on_event, on_audio, ink):
        voice = LiveMic(on_audio, mic_factory=mic)
        speaker = SimpleNamespace(stop=lambda: cut.append(1), close=lambda: None)
        return SimpleNamespace(voice=lambda mode: voice, speaker=speaker, say=lambda text: None, speaking=lambda: False, runner=lambda mode: runner, close=voice.close,
                               interrupt=lambda cause: None)

    app = ui.DoItApp(backends=backends, make_tray=None, path=tmp_path / "app.json", clock=Clock())
    app.island, app.panel = Island(), Panel()
    app.settings.mode, app.settings.live_listen = "live", listen
    return app, runner, cut


def tap(app):
    press(app, "talk-start", "talk-stop")


def hold(app):
    press(app, "talk-start")
    app.clock.t += 1
    press(app, "talk-stop")


def mic_shown(app):
    app._drain()  # what is posted, as the main loop would fold it
    return app.island.look.level is not None


@needs_gtk
def test_with_always_listening_starting_the_app_opens_the_mic_with_no_key(tmp_path):
    from test_app_voice import StreamMic, tone

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    app.do_activate()
    assert runner.tasks == [""] and runner.held == [] and mic.started == 1
    assert pump(lambda: mic_shown(app))
    mic.feed(tone(0.2))
    assert bytes(runner.heard) == tone(0.2)

    quiet = StreamMic()
    app, runner, _ = listening_app(tmp_path, quiet, listen=False)
    app.do_activate()
    assert runner.tasks == [] and quiet.started == 0


@needs_gtk
def test_with_always_listening_the_mic_stays_open_after_the_key_that_started_live(tmp_path):
    from test_app_voice import StreamMic

    for start in (tap, hold):
        mic = StreamMic()
        app, runner, _ = listening_app(tmp_path, mic)
        start(app)
        assert runner.busy and runner.held == [True, False], start.__name__
        assert mic.stopped == 0 and mic_shown(app) and app.island.look.face is not Face.HIDDEN, start.__name__


@needs_gtk
def test_with_always_listening_a_tap_closes_the_mic_and_the_next_one_opens_it(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    app.do_activate()
    tap(app)
    assert mic.stopped == 1 and not mic_shown(app) and runner.busy
    app.emit("status", "Listening")  # what Live says while its session is up
    assert pump(lambda: app.island.look.face is Face.LISTENING and app.island.look.buttons and not mic_shown(app))
    tap(app)
    assert mic.started == 2 and mic_shown(app)


@needs_gtk
def test_holding_the_key_with_the_mic_closed_is_push_to_talk_and_without_always_listening_so_is_a_tap(tmp_path):
    from test_app_voice import StreamMic

    held = StreamMic()
    app, runner, _ = listening_app(tmp_path, held)
    app.do_activate()
    tap(app)
    press(app, "talk-start")
    assert mic_shown(app)
    app.clock.t += 1
    press(app, "talk-stop")
    assert held.started == 2 and held.stopped == 2 and not mic_shown(app)

    tapped = StreamMic()
    app, runner, _ = listening_app(tmp_path, tapped, listen=False)
    tap(app)
    assert tapped.stopped == 1 and not mic_shown(app)


@needs_gtk
def test_the_talk_key_while_listening_halts_do_it_and_a_hold_leaves_the_mic_open(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, cut = listening_app(tmp_path, mic)
    tap(app)
    press(app, "talk-start")
    assert runner.held == [True, False, True] and len(cut) == 2
    app.clock.t += 1
    press(app, "talk-stop")
    assert mic.stopped == 0 and mic_shown(app)


@needs_gtk
def test_a_talk_stop_with_no_talk_start_leaves_the_mic_alone(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    tap(app)
    press(app, "talk-stop")
    assert mic.stopped == 0 and mic_shown(app)


@needs_gtk
def test_the_toggle_action_closes_the_mic_however_it_was_opened(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    tap(app)
    app.clock.t += 60
    press(app, "talk-toggle")
    assert mic.stopped == 1 and not mic_shown(app)
    again = StreamMic()
    app, runner, _ = listening_app(tmp_path, again)
    press(app, "talk-toggle", "talk-toggle")
    assert again.started == 1 and again.stopped == 1 and not mic_shown(app)


@needs_gtk
def test_stop_closes_an_always_open_mic(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    tap(app)
    press(app, "stop")
    assert mic.stopped == 1 and not runner.busy
    assert app.island.look.face is Face.HIDDEN and not app.listening


@needs_gtk
def test_when_esc_twice_or_the_session_itself_ends_live_mode_the_mic_closes(tmp_path):
    from test_app_voice import StreamMic

    for kind, text in (("status", "Idle"), ("error", "live session closed")):
        mic = StreamMic()
        app, runner, _ = listening_app(tmp_path, mic)
        tap(app)
        runner.busy = False
        app.emit("ended", "")
        app.emit(kind, text)
        assert pump(lambda: mic.stopped == 1), kind
        assert not mic_shown(app) and app.island.look.face is (Face.HIDDEN if kind == "status" else Face.ERROR)


@needs_gtk
def test_a_session_end_that_arrives_after_quit_is_harmless(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    tap(app)
    app.on_quit()
    event(app, "ended", "")
    event(app, "status", "Idle")
    assert mic.stopped == 1 and not app.listening


@needs_gtk
def test_an_always_open_mic_whose_recorder_dies_says_so_and_stops_showing_mic_on(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    tap(app)
    mic.die()
    assert pump(lambda: app.island.look.face is Face.ERROR)
    assert app.island.look.detail == "the microphone recorder exited with code 1"
    assert not mic_shown(app) and not app.listening


@needs_gtk
def test_a_typed_request_with_always_listening_opens_the_mic_for_the_rest_of_the_session(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = listening_app(tmp_path, mic)
    app.submit("open firefox")
    assert runner.tasks == ["open firefox"] and mic.started == 1 and mic_shown(app)
    app.emit("status", "Acting")
    assert pump(lambda: app.island.look.face is Face.THINKING and mic_shown(app))

    quiet = StreamMic()
    app, runner, _ = listening_app(tmp_path, quiet, listen=False)
    app.submit("open firefox")
    assert runner.tasks == ["open firefox"] and quiet.started == 0 and not mic_shown(app)


class ClaudeLike(TaskRunner):
    """Claude mode as the app sees it: busy from a request until it is stopped or finished."""

    def __init__(self):
        super().__init__()
        self.busy, self.stopped = False, 0

    def start(self, task, started=None):
        self.tasks.append(task)
        self.busy = True

    def stop(self):
        self.busy = False
        self.stopped += 1


def hands_free_app(tmp_path, mic, *answers, listen=True):
    """Claude mode with a real Hearing on one fake mic that stays open, and no windows, tray or bus."""
    from types import SimpleNamespace

    from do_it.linux.app.voice import Hearing
    from test_app_hearing import Script

    runner, cut, interrupts = ClaudeLike(), [], []
    stt = Script(*answers)

    def backends(settings, on_event, on_audio, ink):
        voice = Hearing(stt, mic_factory=mic, short_ms=100, long_ms=300, on_partial=lambda text: made.on_partial(text))
        speaker = SimpleNamespace(stop=lambda: cut.append(1), close=lambda: None)
        made = SimpleNamespace(voice=lambda mode: voice, speaker=speaker, say=lambda text: None, speaking=lambda: False,
                               runner=lambda mode: runner, close=voice.close, interrupt=interrupts.append,
                               on_partial=lambda text: None)
        return made

    app = ui.DoItApp(backends=backends, make_tray=None, path=tmp_path / "app.json", clock=Clock())
    app.island, app.panel = Island(), Panel()
    app.settings.mode, app.settings.live_listen = "claude", listen
    return app, runner, interrupts


def say(app, mic, seconds=0.5):
    from test_app_voice import silence, tone

    mic.feed(tone(seconds) + silence(0.3))


@needs_gtk
def test_claude_mode_with_always_listening_warms_claude_and_opens_the_mic_with_no_key_and_no_request(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic)
    app.do_activate()
    assert runner.warmed == 1 and runner.tasks == [] and mic.started == 1
    assert pump(lambda: app.island.look.face is Face.DOT and mic_shown(app))


@needs_gtk
def test_claude_mode_without_always_listening_still_warms_claude_at_start(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic, listen=False)
    app.do_activate()
    assert runner.warmed == 0  # not before main() asks for it: a window test must not start a claude
    app.warm_on_start = True
    app.do_activate()
    assert runner.warmed == 1 and mic.started == 0


@needs_gtk
def test_what_the_user_says_becomes_a_request_with_no_key_press(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic, "Open the downloads folder.")
    app.do_activate()
    say(app, mic)
    assert pump(lambda: runner.tasks == ["Open the downloads folder."], 3)
    assert ("you", "Open the downloads folder.") in app.panel.events
    assert mic.stopped == 0 and app.listening  # the mic stays open for what comes next


@needs_gtk
def test_the_island_shows_the_words_heard_then_thinks_with_them_and_a_stop_wipes_words_not_yet_sent(tmp_path):
    from test_app_voice import StreamMic, silence, tone

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic, "Write to Jev and", "no, the other Jev.", "Delete it")
    app.do_activate()
    say(app, mic)  # no ending: held for the rest of the sentence, and shown meanwhile
    assert pump(lambda: (app.island.look.face, app.island.look.detail) == (Face.LISTENING, "Write to Jev and"), 3)
    assert runner.tasks == []
    say(app, mic)
    assert pump(lambda: runner.tasks == ["Write to Jev and no, the other Jev."], 3)
    assert pump(lambda: (app.island.look.face, app.island.look.detail)
                == (Face.THINKING, "Write to Jev and no, the other Jev."))
    mic.feed(tone(0.5) + silence(0.15))  # held again, while it works
    assert pump(lambda: (app.island.look.face, app.island.look.detail) == (Face.LISTENING, "Delete it"), 3)
    app.on_stop()
    assert pump(lambda: app.island.model.voice.partial == "" and app.island.look.face is not Face.LISTENING)
    pump(timeout=0.5)
    assert runner.tasks == ["Write to Jev and no, the other Jev."]  # the words before the stop never went


@needs_gtk
def test_speaking_while_claude_works_steers_it_instead_of_being_refused(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic, "Write to Jev.", "No, the other Jev.")
    app.do_activate()
    say(app, mic)
    assert pump(lambda: runner.busy, 3)
    say(app, mic)
    assert pump(lambda: len(runner.tasks) == 2, 3)
    assert runner.tasks == ["Write to Jev.", "No, the other Jev."] and runner.stopped == 0
    assert not any("Still working" in text for _kind, text in app.panel.events)


@needs_gtk
def test_text_typed_in_the_panel_while_claude_works_steers_it_too(tmp_path):
    from test_app_voice import StreamMic

    app, runner, _ = hands_free_app(tmp_path, StreamMic(), listen=False)
    app.submit("write to Jev")
    app.submit("no, the other Jev")
    assert runner.tasks == ["write to Jev", "no, the other Jev"]
    assert not any("Still working" in text for _kind, text in app.panel.events)


@needs_gtk
def test_steering_keeps_what_do_it_has_drawn_but_a_new_request_clears_it(tmp_path):
    from test_app_voice import StreamMic

    cleared = []
    app, runner, _ = hands_free_app(tmp_path, StreamMic(), listen=False)
    app.ink = SimpleNamespace(clear=lambda: cleared.append(1), end_request=lambda: None)
    app.submit("point at the save button")
    app.submit("the other one")
    assert cleared == [1]


@needs_gtk
def test_the_talk_key_while_claude_works_is_a_hard_stop_and_the_mic_stays_open(tmp_path):
    from do_it.control import Interrupt, Source
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, interrupts = hands_free_app(tmp_path, mic, "Open it.")
    app.do_activate()
    say(app, mic)
    assert pump(lambda: runner.busy, 3)
    tap(app)
    assert runner.stopped == 1 and not runner.busy
    assert [(c.interrupt, c.source) for c in interrupts] == [(Interrupt.TALK_PRESS, Source.TALK_CHORD)]
    assert mic.stopped == 0 and app.listening and mic_shown(app)


@needs_gtk
def test_the_talk_key_with_claude_idle_closes_the_mic_and_the_next_one_opens_it(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic)
    app.do_activate()
    tap(app)
    assert mic.stopped == 1 and not mic_shown(app) and runner.stopped == 0
    tap(app)
    assert mic.started == 2 and mic_shown(app)


@needs_gtk
def test_the_mic_button_only_mutes_and_unmutes_even_while_a_task_runs(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic)
    app.do_activate()
    runner.busy = True
    app.toggle_mic()
    assert mic.stopped == 1 and not mic_shown(app) and runner.stopped == 0 and runner.busy, "muted; the task goes on"
    app.toggle_mic()
    assert mic.started == 2 and mic_shown(app) and runner.stopped == 0
    press(app, "talk-toggle")
    assert runner.stopped == 1, "the talk key keeps its second job: while Do It works it stops the task"


@needs_gtk
def test_opening_settings_for_a_missing_key_puts_the_focus_on_the_row_to_fill(tmp_path):
    app, _, _ = hands_free_app(tmp_path, None, listen=False)
    asked = []
    app.prefs = type("Prefs", (), {"present": lambda self: asked.append("present"),
                                   "ask_for_key": lambda self: asked.append("key")})()
    app.open_settings(key=True)
    assert asked == ["present", "key"]
    app.open_settings()
    assert asked[2:] == ["present"]


@needs_gtk
def test_changing_a_setting_does_not_write_a_log_line_that_nothing_shows(tmp_path):
    app, _, _ = hands_free_app(tmp_path, None, listen=False)
    app.change(speech_language="hi-IN")
    assert app.panel.events == []


@needs_gtk
def test_a_name_changed_in_settings_reaches_the_next_request(tmp_path):
    app, _, _ = hands_free_app(tmp_path, None, listen=False)
    built = []
    make = app._make_backends
    app._make_backends = lambda s, *rest: built.append(s.name) or make(s, *rest)
    app.runner()
    app.change(name="Maya")
    assert app._backends is None  # the brains were built with the old name, so they are dropped
    app.runner()
    assert built == ["", "Maya"] and ui.Settings.load(app.path).name == "Maya"


def card(text="Send this?\nClick \"Send\" in Compose", answerable=True):
    """A question as the ink layer hands it to the app."""
    return SimpleNamespace(text=text, answerable=answerable, ticket=7, deadline=time.monotonic() + 30, total_s=30)


@needs_gtk
def test_while_a_question_is_up_the_island_says_so_keeps_saying_it_through_other_events_and_stop_works(tmp_path):
    from do_it import news

    app, runner, interrupts = hands_free_app(tmp_path, None, listen=False)
    app.runner()  # the brains are built once something has been asked
    app.tell(news.Requested("send it"))
    app.tell(news.Planned(("Clicked Compose", "Clicked Send")))
    assert pump(lambda: app.island.look.face is Face.ACTING)
    app.questioned(card())
    assert pump(lambda: (app.island.look.title, app.island.look.detail) == ("Waiting for you", "Send this?"))
    app.emit("step", "Clicked Compose")
    app.tell(news.IslandFacts(("Clicked Compose", "Clicked Send"), 1))
    pump()
    assert app.panel.events[-1] == ("step", "Clicked Compose")
    assert app.island.look.face is Face.ASKING, "a step does not take the question away"
    press(app, "stop")
    assert len(interrupts) == 1 and interrupts[0].source.name == "STOP_BUTTON"
    app.questioned(None)
    assert pump(lambda: app.island.look.face is not Face.ASKING)


@needs_gtk
def test_a_card_with_no_buttons_is_not_a_question_to_wait_for(tmp_path):
    app, _, _ = hands_free_app(tmp_path, None, listen=False)
    app.questioned(card(answerable=False))
    assert app.question == "" and not app.island.shown


@needs_gtk
def test_choosing_what_happens_at_a_send_applies_to_the_running_session_and_is_saved(tmp_path):
    from types import SimpleNamespace

    app, _, _ = hands_free_app(tmp_path, None, listen=False)
    seen = []
    app._backends = SimpleNamespace(consequences=seen.append, close=lambda: seen.append("closed"))
    app.set_consequences("ask")
    assert seen == ["ask"], "told to the live session, and the brains are not rebuilt"
    assert app.settings.consequences == "ask" and ui.Settings.load(app.path).consequences == "ask"
    app.set_consequences("anything else")
    assert seen == ["ask"] and app.settings.consequences == "ask"


def test_the_saved_choice_must_be_one_of_the_three_and_the_default_follows_the_config(tmp_path):
    assert ui.Settings().consequences == ""
    (tmp_path / "app.json").write_text('{"consequences": "yolo", "name": "Aesha"}')
    loaded = ui.Settings.load(tmp_path / "app.json")
    assert (loaded.consequences, loaded.name) == ("", "Aesha")


@needs_gtk
def test_the_real_backends_hand_the_choice_to_the_session_at_once_and_at_build(tmp_path, monkeypatch):
    from do_it.config import Config
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "load_config", lambda: Config(provider="fake", decider="fake"))
    default = ui.RealBackends(ui.Settings(), lambda *a: None, lambda pcm: None)
    chosen = ui.RealBackends(ui.Settings(consequences="ask"), lambda *a: None, lambda pcm: None)
    try:
        default.runner("claude")
        chosen.runner("claude")
        assert default.host.cfg.consequences == "never" and chosen.host.cfg.consequences == "ask"
        default.consequences("ask")
        assert default.host.cfg.consequences == "ask"
        default.consequences("never")
        assert default.host.cfg.consequences == "never"
    finally:
        default.close()
        chosen.close()


@needs_gtk
def test_the_users_rules_survive_a_relaunch_and_reach_the_session_at_build_and_at_once(tmp_path, monkeypatch):
    from do_it.config import Config
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "load_config", lambda: Config(provider="fake", decider="fake"))
    first = ui.DoItApp(backends=lambda *_: SimpleNamespace(close=lambda: None), make_tray=None, path=tmp_path / "app.json")
    first.known = []
    first.set_rules([{"text": "Never open my WhatsApp", "on": True}, {"text": "Don't open any .env file", "on": False}])
    again = ui.DoItApp(make_tray=None, path=tmp_path / "app.json")  # the app started again, with its real backends
    again.known = []
    assert again.settings.rules == first.settings.rules
    backends = again.backends()
    try:
        backends.runner("claude")
        safeguard = backends.host.session.safeguard
        assert [r.text for r in safeguard.rules.rules if r.blocks] == ["Never open my WhatsApp"]
        again.set_rules([{"text": "Don't open any .env file", "on": True}])
        assert [r.text for r in safeguard.rules.rules if r.blocks] == ["Don't open any .env file"], "no rebuild"
        assert again._backends is backends
    finally:
        backends.close()


@needs_gtk
def test_claudes_conversation_survives_a_relaunch_and_a_stop_forgets_it(tmp_path, monkeypatch):
    from test_app_brains import FakeClaude, wait_for

    from do_it.config import Config
    from do_it.linux.app import brains

    claude = FakeClaude(tmp_path, monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(brains, "load_config", lambda: Config(provider="fake", decider="fake"))
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")  # warm() must not start a capture of this desktop
    first = ui.DoItApp(make_tray=None, path=tmp_path / "app.json")
    first.known = []
    backends = first.backends()
    try:
        backends.keep("sess-9", time.time() - 60)  # what the runner saves as a request ends, from its own thread
        assert pump(lambda: ui.Settings.load(first.path).claude_session == "sess-9", timeout=2)
        again = ui.DoItApp(make_tray=None, path=tmp_path / "app.json")  # the app started again
        again.known = []
        relaunched = again.backends()
        try:
            relaunched.runner("claude").warm()
            wait_for(lambda: claude.runs(), "claude never started")
            argv = claude.runs()[0]["argv"]
            assert argv[argv.index("--resume") + 1] == "sess-9"
            relaunched.runner("claude").stop()
            assert pump(lambda: ui.Settings.load(again.path).claude_session == "", timeout=2)
        finally:
            relaunched.close()
    finally:
        backends.close()


@needs_gtk
def test_the_stop_button_stops_the_task_and_drops_words_not_yet_sent_but_keeps_listening(tmp_path):
    import threading

    from test_app_voice import StreamMic

    gate = threading.Event()
    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic, "Open it.")
    app.do_activate()
    voice = app._backends.voice("claude")
    transcribe = voice.transcribe
    voice.transcribe = lambda pcm: (gate.wait(2), transcribe(pcm))[1]
    say(app, mic)
    time.sleep(0.1)
    press(app, "stop")
    gate.set()
    time.sleep(0.3)
    pump(lambda: False, 0.3)
    assert runner.tasks == [] and runner.stopped == 1
    assert mic.stopped == 0 and app.listening


@needs_gtk
def test_a_clip_that_could_not_be_transcribed_says_why_and_the_mic_stays_open(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic, RuntimeError("Deepgram did not answer within 10 s"), "Open it.")
    app.do_activate()
    say(app, mic)
    assert pump(lambda: app.island.look.face is Face.ERROR, 3)
    assert app.island.look.detail == "Deepgram did not answer within 10 s" and app.listening
    say(app, mic)
    assert pump(lambda: runner.tasks == ["Open it."], 3)


@needs_gtk
def test_a_hands_free_mic_whose_recorder_dies_says_so_and_stops_showing_mic_on(tmp_path):
    from test_app_voice import StreamMic

    mic = StreamMic()
    app, runner, _ = hands_free_app(tmp_path, mic)
    app.do_activate()
    mic.die()
    assert pump(lambda: app.island.look.face is Face.ERROR, 3)
    assert not mic_shown(app) and not app.listening


@needs_gtk
def test_the_real_backends_build_the_hands_free_voice_for_claude_only_when_always_listening(tmp_path):
    from do_it.linux.app.voice import Hearing, PushToTalk

    backends = ui.RealBackends(ui.Settings(mode="claude", live_listen=True), lambda *a: None, lambda pcm: None)
    try:
        hearing = backends.voice("claude")
        assert isinstance(hearing, Hearing) and hearing.muted == backends.muted
    finally:
        backends.close()
    backends = ui.RealBackends(ui.Settings(mode="claude", live_listen=False), lambda *a: None, lambda pcm: None)
    try:
        assert isinstance(backends.voice("claude"), PushToTalk)
    finally:
        backends.close()


def test_the_app_log_is_private_and_size_capped(tmp_path):
    import logging
    import stat

    from do_it.linux.app import open_log

    path = tmp_path / ".do-it" / "app.log"
    handler = open_log(path)
    try:
        logging.getLogger("do_it.live").info("live on: gemini-live:gemini-4-live")
    finally:
        logging.getLogger("do_it").removeHandler(handler)
        handler.close()
    assert "live on: gemini-live:gemini-4-live" in path.read_text()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700 and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert 0 < handler.maxBytes <= 5_000_000


def test_the_stop_button_interrupts_on_its_own_thread_before_anything_else(tmp_path):
    from do_it.control import Interrupt, Source

    app, runner = talking_app(tmp_path, [])
    seen = []
    backends = app.backends()
    backends.interrupt = lambda cause: seen.append((cause.interrupt, cause.source, threading.current_thread()))
    app.on_stop()
    assert seen == [(Interrupt.STOP, Source.STOP_BUTTON, threading.current_thread())]


@needs_gtk
def test_ui_main_loads_dotenv_outside_pytest(monkeypatch):
    from do_it import cli

    loaded = []
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(cli, "_load_dotenv", lambda: loaded.append(True))
    monkeypatch.setattr("do_it.linux.app.open_log", lambda: None)
    monkeypatch.setattr(ui, "DoItApp", lambda: SimpleNamespace(warm_on_start=False, chimes=None))
    monkeypatch.setattr(ui, "forward", lambda _app, _action: 0)
    assert ui.main(None) == 0
    assert loaded == [True]
