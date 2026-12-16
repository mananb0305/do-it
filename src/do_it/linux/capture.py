"""Screen grab backends for Linux. Each `grab` returns a PIL image of one
display, already downscaled to fit `max_edge`.

- spectacle / grim / gnome-screenshot: one screenshot tool run per grab.
  Slower (spectacle is about 0.5 s) but needs nothing extra.
- portal: the Screenshot portal, the last resort on Wayland.
- mss (X11): see capture/backends.py.

Screenshots are written to $XDG_RUNTIME_DIR (private, in memory) and deleted
right after they are read.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from PIL import Image

from ..capture.feed import Feed
from ..capture.gate import downscale, fit_size
from ..types import DisplayGeometry


class LinuxCaptureError(RuntimeError):
    pass


def _runtime_dir() -> str:
    d = os.environ.get("XDG_RUNTIME_DIR")
    return d if d and os.path.isdir(d) else tempfile.gettempdir()


def crop_display(img: Image.Image, display: DisplayGeometry, layout: list[DisplayGeometry]) -> Image.Image:
    """Cut one display out of a whole-desktop screenshot. The screenshot covers
    the layout's bounding box, possibly in physical pixels (scaled)."""
    if not layout:
        return img
    bx = min(d.x for d in layout)
    by = min(d.y for d in layout)
    bw = max(d.x + d.width_pt for d in layout) - bx
    bh = max(d.y + d.height_pt for d in layout) - by
    sx, sy = img.width / bw, img.height / bh
    box = (round((display.x - bx) * sx), round((display.y - by) * sy),
           round((display.x - bx + display.width_pt) * sx), round((display.y - by + display.height_pt) * sy))
    if box == (0, 0, img.width, img.height):
        return img
    return img.crop(box)


class ToolBackend:
    """Runs a screenshot tool per grab."""

    TOOLS = {
        "spectacle": lambda path: ["spectacle", "--background", "--nonotify", "--fullscreen", "--output", path],
        "grim": lambda path: ["grim", "-t", "png", path],
        "gnome-screenshot": lambda path: ["gnome-screenshot", "--file", path],
    }

    def __init__(self, tool: str):
        if tool not in self.TOOLS:
            raise LinuxCaptureError(f"unknown screenshot tool {tool}")
        if not shutil.which(tool):
            raise LinuxCaptureError(f"{tool} is not installed")
        self.name = tool
        self._layout: list[DisplayGeometry] | None = None

    def _layout_now(self) -> list[DisplayGeometry]:
        if self._layout is None:
            from .displays import list_displays

            self._layout = list_displays()
        return self._layout

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        fd, path = tempfile.mkstemp(prefix="do-it-", suffix=".png", dir=_runtime_dir())
        os.close(fd)
        try:
            r = subprocess.run(self.TOOLS[self.name](path), capture_output=True, timeout=10)
            if r.returncode != 0 or os.path.getsize(path) == 0:
                raise LinuxCaptureError(f"{self.name} failed: {r.stderr.decode(errors='replace').strip()[:200]}")
            with Image.open(path) as im:
                img = im.convert("RGB")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        return downscale(crop_display(img, display, self._layout_now()), max_edge)


class PortalScreenshotBackend:
    """org.freedesktop.portal.Screenshot, non-interactive."""

    name = "portal"

    def __init__(self):
        from .portal import _props

        if not _props("org.freedesktop.portal.Screenshot"):
            raise LinuxCaptureError("no Screenshot portal")
        self._layout: list[DisplayGeometry] | None = None

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        from jeepney.io.blocking import open_dbus_connection

        from .portal import request

        with open_dbus_connection("SESSION") as conn:
            res = request(conn, threading.Lock(), "org.freedesktop.portal.Screenshot", "Screenshot", "s", ("",),
                          {"interactive": ("b", False)}, 30)
        path = unquote(urlparse(res["uri"]).path)
        try:
            with Image.open(path) as im:
                img = im.convert("RGB")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if self._layout is None:
            from .displays import list_displays

            self._layout = list_displays()
        return downscale(crop_display(img, display, self._layout), max_edge)


# A registry rescan starts every plugin, and vulkan and nvcodec open the NVIDIA GPU. Before GStreamer 1.22 videoconvert
# and videoscale are two plugins. The registry is Do It's own: one written under another whitelist is rescanned.
GST_PLUGINS = "coreelements,app,videotestsrc,videorate,videoconvertscale,videoconvert,videoscale,pipewire"


def _gst():
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
    except (ImportError, ValueError) as exc:
        raise LinuxCaptureError(f"GStreamer for Python (PyGObject) is missing: {exc}") from exc
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    ours = {"GST_REGISTRY": str(cache / "do-it" / "gstreamer-registry.bin"), "GST_PLUGIN_LOADING_WHITELIST": GST_PLUGINS}
    ours = {k: v for k, v in ours.items() if k not in os.environ}
    os.environ.update(ours)  # the plugin scanner is a child process: it reads them from the environment
    try:
        Gst.init(None)
    finally:
        for k in ours:
            del os.environ[k]
    return Gst


def pipewire_plugin_available() -> bool:
    try:
        return _gst().ElementFactory.find("pipewiresrc") is not None
    except LinuxCaptureError:
        return False


MAX_FPS = 30
# Hyprland and KWin send frames only on damage, and videorate drops a frame that comes too soon after another.
# Resending the last frame this often lets the final state of a burst through within ~0.1 s.
KEEPALIVE_MS = 100


class GstStream:
    def __init__(self, source: str, width: int, height: int, feed: Feed):
        Gst = self._Gst = _gst()
        self.pipeline = Gst.parse_launch(
            f"{source} ! videorate drop-only=true max-rate={MAX_FPS} ! videoconvert ! videoscale "
            f"! video/x-raw,format=RGBx,width={width},height={height},pixel-aspect-ratio=1/1 "
            "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
        )
        self._error: str | None = None
        self.pipeline.get_bus().set_sync_handler(self._message)
        self.pipeline.get_by_name("sink").connect("new-sample", self._sample, feed, width, height)
        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self.stop()
            raise LinuxCaptureError(f"the capture pipeline did not start: {self._error or source}")

    def _message(self, bus, msg):
        Gst = self._Gst
        if self._error is None and msg.type == Gst.MessageType.ERROR:
            self._error = msg.parse_error()[0].message
        elif self._error is None and msg.type == Gst.MessageType.EOS:
            self._error = "the stream ended"
        return Gst.BusSyncReply.DROP

    def _sample(self, sink, feed: Feed, width: int, height: int):
        # The buffer's age on the pipeline clock, whatever that clock is (PipeWire brings its own),
        # moved onto time.monotonic(): capture time, not the later delivery time.
        clock_now, mono = self.pipeline.get_clock().get_time(), time.monotonic()
        sample = sink.emit("pull-sample")
        if sample is None:
            return self._Gst.FlowReturn.FLUSHING
        buf = sample.get_buffer()
        age = 0 if buf.pts == self._Gst.CLOCK_TIME_NONE else clock_now - self.pipeline.get_base_time() - buf.pts
        feed.publish(width, height, buf.extract_dup(0, buf.get_size()), mono - max(age, 0) / 1e9)
        return self._Gst.FlowReturn.OK

    def error(self) -> str | None:
        return self._error

    def stop(self) -> None:
        self.pipeline.set_state(self._Gst.State.NULL)


class PipeWireBackend:
    """The stream starts on the first grab (that is when the desktop may ask
    for permission) and restarts if the display or size changes."""

    name = "pipewire"

    def __init__(self):
        from .portal import screencast_info

        if not screencast_info():
            raise LinuxCaptureError("no ScreenCast portal")
        if not pipewire_plugin_available():
            raise LinuxCaptureError("GStreamer's pipewiresrc plugin (gst-plugin-pipewire) or PyGObject is missing")
        self.feed = Feed()
        self._stream: GstStream | None = None
        self._fd: int | None = None
        self._key = None
        self._seq_at_stream_start = 0
        self._lock = threading.Lock()
        self._closed = False

    def _start(self, display: DisplayGeometry, max_edge: int) -> None:
        from .portal import shared, stream_for_display

        self._teardown()
        session = shared(input=False)
        stream = stream_for_display(session.streams, display.x, display.y)
        w, h = fit_size(round(stream.width * display.scale), round(stream.height * display.scale), max_edge)
        self._fd = session.pipewire_fd()
        self._seq_at_stream_start = self.feed.seq
        self._stream = GstStream(
            f"pipewiresrc fd={self._fd} path={stream.node_id} always-copy=true keepalive-time={KEEPALIVE_MS}",
            w, h, self.feed,
        )
        self._key = (display.display_id, max_edge)

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        with self._lock:
            if self._closed:
                raise LinuxCaptureError("pipewire capture is stopped")
            if self._stream is None or self._key != (display.display_id, max_edge):
                self._start(display, max_edge)
            start = self._seq_at_stream_start
            deadline = time.monotonic() + 10.0
            while ((err := self._stream.error()) is None and not self._closed
                   and self.feed.seq <= start and time.monotonic() < deadline):
                self.feed.wait_newer(start, 0.1)
            if self._closed or err or self.feed.seq <= start:
                self._teardown()
                if self._closed:
                    raise LinuxCaptureError("pipewire capture is stopped")
                raise LinuxCaptureError(f"pipewire stream: {err}; try --capture-backend grim" if err
                                        else "pipewire stream sent no frame within 10 s")
            return self.feed.latest().image()

    def stop(self) -> None:
        self._closed = True
        with self._lock:
            self._teardown()

    def _teardown(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def wayland_backends(prefer: str = "auto"):
    """Try Wayland backends in order of speed; returns (backend, errors)."""
    order = ["pipewire", "spectacle", "grim", "gnome-screenshot", "portal"] if prefer == "auto" else [prefer]
    errors = []
    for name in order:
        try:
            if name == "pipewire":
                return PipeWireBackend(), errors
            if name == "portal":
                return PortalScreenshotBackend(), errors
            return ToolBackend(name), errors
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return None, errors
