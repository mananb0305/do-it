"""The app's short sounds: which one plays on which event, never over the voice or a standing order, and the switch."""
from __future__ import annotations

import time
from array import array
from types import SimpleNamespace

from do_it import news
from do_it.linux.app import AUDIO_RATE, Failed, Said, sounds
from do_it.news import IslandFacts
from test_app_speaking import app_with
from test_app_ui import FakePlayer, event, needs_gtk, players, ui, wait_for

PLAYERS = {"pw-play": ["--raw", "-"], "pacat": ["--playback"]}


class Chimes:
    """The sounds, silent: what was played and how often it was hushed."""

    def __init__(self):
        self.played, self.hushed = [], 0

    def play(self, name):
        self.played.append(name)

    def hush(self):
        self.hushed += 1

    def audible(self):
        return False


def chiming(tmp_path, **kwargs):
    app, backends, runner = app_with(tmp_path, speak=False, **kwargs)
    app.chimes = Chimes()
    return app, backends, runner


def ordering(backends, actions=3):
    """A standing order runs on the session, as island_facts says it."""
    backends.host = SimpleNamespace(session=SimpleNamespace(island_facts=lambda: IslandFacts(order=actions)))


# --------------------------------------------------------------- which sound
@needs_gtk
def test_done_error_and_a_stop_each_have_their_sound(tmp_path):
    app, _, _ = chiming(tmp_path)
    event(app, "done", "Opened Downloads.")
    event(app, "error", "Claude Code stopped unexpectedly.")
    app.tell(news.Halted(True, "the Stop button"))
    app._drain()
    assert app.chimes.played == ["done", "error", "stop"]


@needs_gtk
def test_the_mic_opening_and_the_words_heard_have_their_sounds(tmp_path):
    app, _, runner = chiming(tmp_path)
    app.listen()
    assert app.chimes.played == ["listen"]
    app._heard(app.press, Said("open my downloads"))
    assert app.chimes.played == ["listen", "heard"] and runner.tasks == ["open my downloads"]


@needs_gtk
def test_a_press_that_heard_nothing_or_failed_makes_no_heard_sound(tmp_path):
    app, _, _ = chiming(tmp_path)
    app.listen()
    app._heard(app.press, Said(""))
    app.listen()
    app._heard(app.press, Failed("No recorder found"))
    app._drain()
    assert app.chimes.played == ["listen", "listen", "error"], "a failure sounds like one; silence sounds like nothing"


@needs_gtk
def test_an_always_open_mic_makes_no_listening_sound(tmp_path):
    app, backends, _ = chiming(tmp_path)
    backends.voice_.continuous = True
    app.listen(latched=True)
    assert app.chimes.played == []


@needs_gtk
def test_progress_lines_and_a_when_heard_orders_words_make_no_sound(tmp_path):
    app, _, _ = chiming(tmp_path)
    for kind, text in (("status", "Thinking"), ("step", "Clicked Search"), ("heard", "Heard left"), ("say", "On it"),
                       ("note", "Could not read this answer aloud."), ("cut", "Ran: a. Cut: b.")):
        event(app, kind, text)
    app.tell(news.Halted(False, "the mouse"))  # a takeover pauses: it is no stop
    app._drain()
    assert app.chimes.played == []


# -------------------------------------------------------------- when not
@needs_gtk
def test_nothing_sounds_while_a_standing_order_repeats_by_itself_but_a_stop_ends_it_with_one(tmp_path):
    app, backends, _ = chiming(tmp_path)
    ordering(backends)
    for _ in range(20):  # the order fires, many times a second
        event(app, "heard", "Heard right")
        event(app, "step", "Clicked like")
    event(app, "done", "Liking every post until you stop me.")
    event(app, "error", "That one did not work.")
    app.listen()
    app._heard(app.press, Said("faster"))
    assert app.chimes.played == []
    app.tell(news.Halted(True, "Esc twice"))
    app._drain()
    assert app.chimes.played == ["stop"]
    ordering(backends, None)  # the order is over
    event(app, "done", "Liked 40 posts.")
    assert app.chimes.played == ["stop", "done"]


@needs_gtk
def test_no_sound_plays_over_the_voice_and_the_voice_cuts_a_sound_short(tmp_path):
    app, backends, _ = chiming(tmp_path)
    backends.talking = True
    event(app, "done", "Opened Downloads.")
    assert app.chimes.played == []
    backends.talking = False
    event(app, "done", "Opened Downloads.")
    event(app, "speaking")
    assert app.chimes.played == ["done"] and app.chimes.hushed == 1


@needs_gtk
def test_live_mode_makes_no_sound(tmp_path):
    app, _, _ = chiming(tmp_path, mode="live")
    event(app, "done", "Done.")
    app.tell(news.Halted(True, "the Stop button"))
    app._drain()
    assert app.chimes.played == []


@needs_gtk
def test_sounds_are_on_by_default_and_the_switch_silences_them_at_once(tmp_path):
    assert ui.Settings.load(tmp_path / "none.json").sounds is True
    app, _, _ = chiming(tmp_path)
    app.set_sounds(False)
    assert app.chimes.hushed == 1, "turning them off cuts the one playing"
    assert ui.Settings.load(app.path).sounds is False
    event(app, "done", "Opened Downloads.")
    event(app, "error", "No.")
    app.listen()
    app._heard(app.press, Said("hello"))
    app.tell(news.Halted(True, "the Stop button"))
    app._drain()
    assert app.chimes.played == []
    app.set_sounds(True)
    event(app, "done", "Opened Downloads.")
    assert app.chimes.played == ["done"]


@needs_gtk
def test_an_app_a_test_builds_makes_no_sound(tmp_path):
    app = ui.DoItApp(backends=lambda *_: None, make_tray=None, path=tmp_path / "app.json")
    assert app.chimes is None
    app.chime("done")  # nothing to play it with: nothing happens


@needs_gtk
def test_the_hands_free_mic_hears_silence_while_a_sound_is_in_the_room(monkeypatch):
    from test_app_speaking import real_backends

    backends, _, _, _ = real_backends(monkeypatch)
    clock = [100.0]
    try:
        backends.chimes = sounds.Chimes(PLAYERS, popen=players()[1], which=lambda tool: tool, clock=lambda: clock[0])
        assert backends.muted() is False
        backends.chimes.play("done")
        assert backends.muted() is True
        clock[0] += sounds.length("done") + sounds.ECHO_S
        assert backends.muted() is False
    finally:
        backends.close()


# -------------------------------------------------------------- the sounds
def test_every_sound_is_short_quiet_and_ends_in_silence():
    assert sounds.NOTES["error"] == sounds.NOTES["stop"], "four sounds: an error sounds like a stop"
    for name in sounds.NOTES:
        pcm = array("h", sounds.sound(name))
        assert 0.06 <= len(pcm) / AUDIO_RATE - sounds.TAIL_S <= 0.25, name
        assert max(abs(v) for v in pcm) <= sounds.VOLUME * 32767 + 1, name
        assert set(pcm[-int(sounds.TAIL_S * AUDIO_RATE):]) == {0}, name
        assert abs(pcm[0]) < 100, f"{name} starts without a click"


def test_a_sound_goes_to_the_first_player_installed_and_returns_at_once():
    made, popen = players()
    chimes = sounds.Chimes(PLAYERS, popen=popen, which=lambda tool: tool == "pacat")
    started = time.monotonic()
    chimes.play("listen")
    assert time.monotonic() - started < 0.05
    assert wait_for(lambda: made and made[0].data == sounds.sound("listen"))
    assert made[0].argv == ["pacat", "--playback"]


def test_a_newer_sound_or_hush_cuts_the_one_playing():
    made = []

    def popen(argv, **kwargs):
        made.append(FakePlayer(argv, block=True))
        return made[-1]

    chimes = sounds.Chimes(PLAYERS, popen=popen, which=lambda tool: True)
    chimes.play("listen")
    assert wait_for(lambda: made and made[0].writing.is_set())
    chimes.play("heard")
    assert wait_for(lambda: len(made) == 2 and made[0].killed.is_set())
    chimes.hush()
    assert made[1].killed.is_set() and not chimes.audible()


def test_with_no_player_nothing_is_started():
    made, popen = players()
    chimes = sounds.Chimes(PLAYERS, popen=popen, which=lambda tool: None)
    chimes.play("done")
    time.sleep(0.05)
    assert made == []
