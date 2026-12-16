import asyncio
import builtins
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from do_it.capture import feed as feedmod
from do_it.capture.capturer import Capturer
from do_it.capture.feed import Feed, settle
from do_it.clock import SessionClock
from do_it.types import DisplayGeometry

W, H = 128, 80
DISPLAY = DisplayGeometry(1, 0, 0, W, H, 1)


def screen(color, patch=None, size=(W, H)):
    img = Image.new("RGBX", size, color)
    if patch:
        img.paste(patch[0], patch[1])
    return img


def show(feed, img):
    return feed.publish(img.width, img.height, img.tobytes(), time.monotonic())


def later(steps):
    def run():
        for delay, fn in steps:
            time.sleep(delay)
            fn()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def test_a_reader_wakes_on_the_next_frame_not_a_poll():
    feed = Feed()
    first = show(feed, screen("black"))
    assert feed.wait_newer(first.seq, 0.05) is None
    later([(0.05, lambda: show(feed, screen("white")))])
    t0 = time.monotonic()
    f = feed.wait_newer(first.seq, 2.0)
    assert f.seq == first.seq + 1 and time.monotonic() - t0 < 0.5
    assert f.image().convert("RGB").getpixel((0, 0)) == (255, 255, 255)


def test_nothing_moved_is_reported_a_quarter_second_after_the_action():
    feed = Feed()
    show(feed, screen("black"))
    since = time.monotonic()
    later([(0.05, lambda: show(feed, screen("black")))] * 3)
    r = settle(feed, since)
    elapsed = time.monotonic() - since
    assert r.first_change_ms is None
    assert feedmod.NOTHING_S <= elapsed < feedmod.NOTHING_S + 0.15


def test_settle_returns_soon_after_the_screen_stops_changing():
    feed = Feed()
    show(feed, screen("black"))
    since = time.monotonic()
    later([(0.05, lambda: show(feed, screen("gray"))), (0.08, lambda: show(feed, screen("white")))])
    r = settle(feed, since)
    elapsed = time.monotonic() - since
    assert 30 <= r.first_change_ms < 150
    assert 0.13 + feedmod.QUIET_S <= elapsed < 0.13 + feedmod.QUIET_S + 0.15


def test_settle_gives_up_on_a_screen_that_keeps_changing(monkeypatch):
    monkeypatch.setattr(feedmod, "MAX_S", 0.6)
    feed = Feed()
    show(feed, screen("black"))
    since = time.monotonic()
    playing = later([(0.03, lambda c=c: show(feed, screen(c))) for c in ("white", "black") * 15])
    r = settle(feed, since)
    assert r.first_change_ms is not None
    assert 0.6 <= time.monotonic() - since < 0.75
    playing.join()


def test_a_change_that_lands_before_settle_starts_still_counts():
    feed = Feed()
    show(feed, screen("black"))
    since = time.monotonic()
    time.sleep(0.01)
    show(feed, screen("white"))
    assert settle(feed, since).first_change_ms is not None


def test_a_small_button_lighting_up_counts_as_a_change():
    full = (1280, 800)
    feed = Feed()
    show(feed, screen("white", size=full))
    since = time.monotonic()
    later([(0.03, lambda: show(feed, screen("white", (Image.new("RGBX", (24, 16), (220, 220, 220)), (600, 400)), full)))])
    assert settle(feed, since).first_change_ms is not None


class StreamingScreen:
    name = "streaming"

    def __init__(self):
        self.feed = Feed()
        self.grabs = 0

    def grab(self, display, max_edge):
        self.grabs += 1
        return self.feed.latest().image()


def test_after_settling_the_ring_shows_the_settled_screen():
    from do_it.config import Config
    from do_it.server.session import Session

    async def run():
        s = Session(Config())
        backend = StreamingScreen()
        s.capture = Capturer(backend, DISPLAY, s.clock, s.ring)
        show(backend.feed, screen("black"))
        s.capture.capture_once()
        since = s.clock.now()
        later([(0.05, lambda: show(backend.feed, screen("white")))])
        reaction = await s.settled(since)
        assert reaction.first_change_ms is not None
        assert Image.open(io.BytesIO(s.ring.newest().jpeg)).getpixel((0, 0)) == (255, 255, 255)

    asyncio.run(run())


def test_catching_up_grabs_only_when_the_feed_has_something_new():
    backend = StreamingScreen()
    cap = Capturer(backend, DISPLAY, SessionClock())
    show(backend.feed, screen("black"))
    cap.capture_once()
    cap.catch_up()
    assert backend.grabs == 1
    show(backend.feed, screen("white"))
    cap.catch_up()
    assert backend.grabs == 2


def test_catching_up_knows_the_frame_a_grab_returned():
    class ArrivesDuringGrab(StreamingScreen):
        def grab(self, display, max_edge):
            show(self.feed, screen("white"))
            return super().grab(display, max_edge)

    backend = ArrivesDuringGrab()
    show(backend.feed, screen("black"))
    cap = Capturer(backend, DISPLAY, SessionClock())
    cap.capture_once()
    cap.catch_up()
    assert backend.grabs == 1


def test_a_grab_backend_feeds_settle_through_the_capturer():
    class Screenshots:
        name = "screenshots"
        color = "black"

        def grab(self, display, max_edge):
            return Image.new("RGB", (W, H), self.color)

    shots = Screenshots()
    cap = Capturer(shots, DISPLAY, SessionClock())
    cap.capture_once()
    since = time.monotonic()
    shots.color = "white"
    later([(0.03, cap.capture_once)])
    assert settle(cap.feed, since).first_change_ms is not None


needs_gst = pytest.mark.skipif(importlib.util.find_spec("gi") is None, reason="PyGObject is not installed")


GST_PLUGINS = Path("/usr/lib/gstreamer-1.0")
ELEMENTS = "pipewiresrc videorate videoconvert videoscale appsink videotestsrc".split()
SCAN = f"""
import json
from do_it.linux.capture import _gst
find = _gst().ElementFactory.find
print(json.dumps([n for n in {[*ELEMENTS, "audiotestsrc"]!r} if find(n)]))
"""


@needs_gst
@pytest.mark.skipif(not (GST_PLUGINS / "libgstpipewire.so").exists(), reason="gst-plugin-pipewire is not installed")
def test_gstreamer_starts_only_the_plugins_capture_uses_and_keeps_its_own_registry(tmp_path):
    """Starting the vulkan or nvcodec plugin opens the NVIDIA GPU. audiotestsrc stands in for them here: this
    directory holds no plugin that opens a GPU."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    for name in "pipewire videorate videoconvertscale app videotestsrc coreelements audiotestsrc".split():
        (plugins / f"libgst{name}.so").symlink_to(GST_PLUGINS / f"libgst{name}.so")
    out = subprocess.run([sys.executable, "-c", SCAN], capture_output=True, text=True, timeout=60, env={
        "PATH": os.environ["PATH"], "HOME": str(tmp_path), "GST_PLUGIN_SYSTEM_PATH_1_0": str(plugins),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout) == ELEMENTS
    assert [p.name for p in (tmp_path / ".cache").iterdir()] == ["do-it"]


ENV_AT_INIT = """
import json, os
import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst
KEYS = ("GST_REGISTRY", "GST_PLUGIN_LOADING_WHITELIST")
seen, real = {}, Gst.init
Gst.init = lambda argv: (seen.update({k: os.environ.get(k) for k in KEYS}), real(argv))[1]
from do_it.linux.capture import GST_PLUGINS, _gst
_gst()
print(json.dumps([seen, {k: os.environ.get(k) for k in KEYS}, GST_PLUGINS]))
"""


@needs_gst
@pytest.mark.parametrize("preset", [{}, {"GST_REGISTRY": "/their/registry.bin"}])
def test_gstreamer_settings_are_in_the_environment_only_while_it_starts(tmp_path, preset):
    out = subprocess.run([sys.executable, "-c", ENV_AT_INIT], capture_output=True, text=True, timeout=60, env={
        "PATH": os.environ["PATH"], "HOME": str(tmp_path), **preset,
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert out.returncode == 0, out.stderr[-2000:]
    during, after, plugins = json.loads(out.stdout)
    assert during["GST_PLUGIN_LOADING_WHITELIST"] == plugins
    assert during["GST_REGISTRY"] == preset.get("GST_REGISTRY", str(tmp_path / ".cache/do-it/gstreamer-registry.bin"))
    assert after == {"GST_REGISTRY": preset.get("GST_REGISTRY"), "GST_PLUGIN_LOADING_WHITELIST": None}


@needs_gst
def test_a_gstreamer_stream_publishes_raw_frames_continuously_and_stops():
    from do_it.linux.capture import GstStream

    feed = Feed()
    stream = GstStream("videotestsrc is-live=true pattern=ball ! video/x-raw,framerate=60/1", 320, 200, feed)
    try:
        first = feed.wait_newer(0, 5.0)
        assert first is not None
        time.sleep(1.0)
        last = feed.latest()
    finally:
        stream.stop()
    stopped = feed.seq
    time.sleep(0.2)
    assert feed.seq == stopped
    assert (last.width, last.height, len(last.pixels)) == (320, 200, 320 * 200 * 4)
    assert 20 <= last.seq - first.seq <= 33


@needs_gst
def test_a_frame_is_stamped_when_its_buffer_was_captured_not_when_it_arrived():
    from do_it.linux.capture import GstStream

    feed = Feed()
    stream = GstStream("appsrc name=src is-live=true format=time "
                       "caps=video/x-raw,format=RGBx,width=64,height=40,framerate=30/1", 64, 40, feed)
    Gst, pipeline = stream._Gst, stream.pipeline
    ages = []
    try:
        time.sleep(0.5)
        for age in (0.3, 0.05):
            buf = Gst.Buffer.new_wrapped(bytes(64 * 40 * 4))
            buf.pts = pipeline.get_clock().get_time() - pipeline.get_base_time() - int(age * 1e9)
            pipeline.get_by_name("src").emit("push-buffer", buf)
            f = feed.wait_newer(feed.seq, 2.0)
            ages.append(f.delivered_mono - f.capture_mono)
    finally:
        stream.stop()
    assert 0.29 <= ages[0] < 0.33
    assert 0.04 <= ages[1] < 0.08


@needs_gst
def test_a_stream_that_ends_says_so_and_queues_no_messages():
    from do_it.linux.capture import GstStream

    feed = Feed()
    stream = GstStream("videotestsrc num-buffers=5", 64, 40, feed)
    try:
        deadline = time.monotonic() + 5.0
        while stream.error() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert stream.error() == "the stream ended"
        assert not stream.pipeline.get_bus().have_pending()
    finally:
        stream.stop()


@needs_gst
def test_a_stream_that_cannot_start_says_why():
    from do_it.linux.capture import GstStream, LinuxCaptureError

    with pytest.raises(LinuxCaptureError, match="not found"):
        GstStream("filesrc location=/nonexistent/screen", 64, 40, Feed())


def test_a_failed_catch_up_grab_is_counted_not_raised():
    class Breaks(StreamingScreen):
        def grab(self, display, max_edge):
            if self.grabs:
                raise RuntimeError("the stream ended")
            return super().grab(display, max_edge)

    backend = Breaks()
    show(backend.feed, screen("black"))
    cap = Capturer(backend, DISPLAY, SessionClock())
    cap.capture_once()
    show(backend.feed, screen("white"))
    cap.catch_up()
    assert cap.stats["errors"] == 1 and cap.last_error == "the stream ended"


def test_settle_judges_frames_by_when_they_were_captured_not_delivered():
    feed = Feed()
    show(feed, screen("black"))
    since = time.monotonic()
    time.sleep(0.01)
    feed.publish(W, H, screen("white").tobytes(), capture_mono=since - 0.001)
    later([(0.05, lambda: show(feed, screen("white")))])
    r = settle(feed, since)
    assert r.first_change_ms is None


@needs_gst
def test_frames_never_reach_a_file(monkeypatch, tmp_path):
    from do_it.linux.capture import GstStream

    real_open, real_save = builtins.open, Image.Image.save
    writes = []

    def guarded_open(file, mode="r", *a, **k):
        if any(m in mode for m in "wax+"):
            writes.append(file)
        return real_open(file, mode, *a, **k)

    def guarded_save(self, fp, *a, **k):
        if not isinstance(fp, io.BytesIO):
            writes.append(fp)
        return real_save(self, fp, *a, **k)

    monkeypatch.delenv("DO_IT_TIMING", raising=False)
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(Image.Image, "save", guarded_save)
    backend = StreamingScreen()
    stream = GstStream("videotestsrc is-live=true pattern=ball", 320, 200, backend.feed)
    try:
        backend.feed.wait_newer(0, 5.0)
        cap = Capturer(backend, DISPLAY, SessionClock())
        cap.capture_once()
        settle(backend.feed, time.monotonic())
        cap.catch_up()
    finally:
        stream.stop()
    assert cap.ring.newest() is not None
    assert writes == []


def test_a_frame_a_model_saw_outlives_a_moving_screen(monkeypatch):
    from do_it.capture import ring as ringmod
    from do_it.config import Config
    from do_it.server.session import Session

    monkeypatch.setattr(ringmod, "PIN_S", 0.3)
    s = Session(Config())
    backend = StreamingScreen()
    s.capture = Capturer(backend, DISPLAY, s.clock, s.ring)
    colors = iter(range(10_000))

    def moving_frame():
        show(backend.feed, screen("white" if next(colors) % 2 else "black"))
        frame = s.capture.capture_once()
        s.ring.newest(), s.ring.latest(8)
        return frame

    moving_frame()
    seen = asyncio.run(s.call("observe"))["seq"]
    passed_by = moving_frame()
    for _ in range(40):
        moving_frame()
    assert s.ring.get(seen).seq == seen
    assert s.ring.get(passed_by.seq) is None
    time.sleep(0.35)
    moving_frame()
    assert s.ring.get(seen) is None


def test_pinned_frames_are_bounded():
    from do_it.capture import ring as ringmod
    from do_it.capture.ring import FrameRing
    from do_it.types import Frame

    ring = FrameRing(8)
    handed = []
    for i in range(200):
        handed.append(ring.push(Frame(b"x", 8, 8, i, changed=True)))
        ring.pin(handed[-1])
    assert [ring.get(f.seq) for f in handed[-ringmod.PIN_MAX:]] == handed[-ringmod.PIN_MAX:]
    assert ring.get(handed[-ringmod.PIN_MAX - 1].seq) is None


def test_a_slow_grab_backend_shows_the_screen_after_the_action_before_judging_it():
    class SlowScreenshots:
        name = "slow"
        color = "black"

        def grab(self, display, max_edge):
            color = self.color
            time.sleep(0.45)
            return Image.new("RGB", (W, H), color)

    shots = SlowScreenshots()
    cap = Capturer(shots, DISPLAY, SessionClock(), fps=4).start()
    try:
        cap.feed.wait_newer(0, 2.0)
        since = time.monotonic()
        shots.color = "white"
        r = settle(cap.feed, since)
    finally:
        cap.stop()
    assert r.first_change_ms is not None
    assert Image.open(io.BytesIO(cap.ring.newest().jpeg)).getpixel((0, 0)) == (255, 255, 255)


def test_a_frame_captured_before_the_action_never_counts_as_its_reaction():
    feed = Feed()
    show(feed, screen("black"))
    since = time.monotonic()
    later([(0.03, lambda: feed.publish(W, H, screen("white").tobytes(), capture_mono=since - 0.01)),
           (0.03, lambda: show(feed, screen("white")))])
    r = settle(feed, since)
    assert r.first_change_ms is None


@pytest.fixture
def fake_pipewire(monkeypatch):
    from types import SimpleNamespace

    from do_it.linux import capture as lc
    from do_it.linux import portal

    pw = SimpleNamespace(dialog=threading.Event(), streams=[], fds=[], publishes=True, error=lc.LinuxCaptureError)

    class Session:
        streams = [SimpleNamespace(x=0, y=0, width=W, height=H, node_id=7)]

        def pipewire_fd(self):
            pw.fds.append(os.open(os.devnull, os.O_RDONLY))
            return pw.fds[-1]

    def shared(*, input):
        pw.dialog.wait(5.0)
        return Session()

    class Stream:
        def __init__(self, source, width, height, feed):
            self.running = True
            pw.streams.append(self)
            if pw.publishes:
                feed.publish(width, height, bytes(width * height * 4), time.monotonic())

        def error(self):
            return None

        def stop(self):
            self.running = False

    monkeypatch.setattr(portal, "screencast_info", lambda: {"version": 5})
    monkeypatch.setattr(portal, "shared", shared)
    monkeypatch.setattr(lc, "pipewire_plugin_available", lambda: True)
    monkeypatch.setattr(lc, "GstStream", Stream)
    pw.backend = lc.PipeWireBackend()
    return pw


def open_fd(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


@pytest.mark.parametrize("publishes", [True, False], ids=["stopped in the share dialog", "stopped before the first frame"])
def test_stopping_pipewire_mid_grab_leaves_nothing_running(fake_pipewire, publishes):
    pw = fake_pipewire
    pw.publishes = publishes
    if not publishes:
        pw.dialog.set()
    outcome = []

    def grab():
        try:
            outcome.append(pw.backend.grab(DISPLAY, 1280))
        except Exception as exc:
            outcome.append(exc)

    grabbing = threading.Thread(target=grab)
    grabbing.start()
    time.sleep(0.1)
    stopping = threading.Thread(target=pw.backend.stop)
    stopping.start()
    time.sleep(0.1)
    pw.dialog.set()
    stopping.join(2.0)
    grabbing.join(2.0)
    assert not stopping.is_alive() and not grabbing.is_alive()
    assert isinstance(outcome[0], pw.error)
    assert not any(s.running for s in pw.streams)
    assert not any(open_fd(fd) for fd in pw.fds)
    with pytest.raises(pw.error):
        pw.backend.grab(DISPLAY, 1280)
    assert not any(s.running for s in pw.streams)


FULL = DisplayGeometry(1, 0, 0, 1280, 800, 1)


@pytest.fixture
def local_bridge(monkeypatch, tmp_path):
    from do_it.config import Config
    from do_it.mcp import Bridge

    backend = StreamingScreen()
    show(backend.feed, screen("black", size=(1280, 800)))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("do_it.mcp.socket_path", lambda _: "unused")
    monkeypatch.setattr("do_it.mcp.load_config", lambda: Config(provider="fake", decider="fake"))
    monkeypatch.setattr("do_it.capture.displays.pick_display", lambda _: FULL)
    monkeypatch.setattr("do_it.capture.backends.make_backend", lambda *_: backend)
    monkeypatch.setattr(Capturer, "start", lambda self: self.capture_once() and self)
    return Bridge(), backend


def act_then_observe(bridge, lines, screen_after):
    async def run():
        try:
            await bridge.call("observe")
            await bridge.call("act", lines=lines)
            later(screen_after)
            return await bridge.call("observe", settle=True)
        finally:
            await bridge.close()

    return asyncio.run(run())


def test_act_answers_with_how_soon_the_screen_moved(local_bridge, monkeypatch, tmp_path):
    import json

    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))
    bridge, backend = local_bridge
    white = screen("black", (Image.new("RGBX", (200, 100), "white"), (540, 350)), (1280, 800))
    out = act_then_observe(bridge, ["click 640 400"], [(0.05, lambda: show(backend.feed, white))])
    assert 30 <= out["reaction"]["first_change_ms"] < 200
    assert out["reaction"]["settled_ms"] >= out["reaction"]["first_change_ms"] + feedmod.QUIET_S * 1000
    stamped = [json.loads(line) for line in log.read_text().splitlines()]
    observed = [r for r in stamped if r["kind"] == "observe" and r["settle"]][-1]
    assert observed["first_change_ms"] == out["reaction"]["first_change_ms"]
    assert observed["settled_ms"] == out["reaction"]["settled_ms"]


def test_act_says_when_nothing_moved(local_bridge):
    bridge, backend = local_bridge
    out = act_then_observe(bridge, ["click 640 400"], [(0.05, lambda: show(backend.feed, screen("black", size=(1280, 800))))])
    assert out["reaction"]["first_change_ms"] is None
    assert out["reaction"]["settled_ms"] < feedmod.NOTHING_S * 1000 + 150


def blinking_corner_after(backend, target_change):
    corner = Image.new("RGBX", (120, 120), "white")
    steps = [(0.03, lambda: show(backend.feed, target_change))]
    for i in range(40):
        lit = target_change.copy()
        if i % 2 == 0:
            lit.paste(corner, (0, 0))
        steps.append((0.04, lambda lit=lit: show(backend.feed, lit)))
    return steps


def test_settle_judges_the_screen_near_the_click_not_a_video_elsewhere(local_bridge, monkeypatch):
    monkeypatch.setattr(feedmod, "MAX_S", 1.2)
    bridge, backend = local_bridge
    button = screen("black", (Image.new("RGBX", (80, 40), "white"), (600, 380)), (1280, 800))
    out = act_then_observe(bridge, ["click 640 400"], blinking_corner_after(backend, button))
    assert out["reaction"]["first_change_ms"] is not None
    assert out["reaction"]["settled_ms"] < 600


def test_without_a_target_settle_watches_the_whole_screen(local_bridge, monkeypatch):
    monkeypatch.setattr(feedmod, "MAX_S", 1.2)
    bridge, backend = local_bridge
    button = screen("black", (Image.new("RGBX", (80, 40), "white"), (600, 380)), (1280, 800))
    out = act_then_observe(bridge, ["press a"], blinking_corner_after(backend, button))
    assert out["reaction"]["settled_ms"] >= 1200
