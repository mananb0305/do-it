"""A camera booth to test Do It on: the live camera picture, a round shutter button, and Space takes the photo.

    PYTHONPATH=src python scripts/camera_booth.py [FOLDER] [--test-picture] [--log FILE]

After a photo the booth shows it with "Saved" and the file name for a few seconds, then goes back to the live
picture. Esc does nothing: it is Do It's stop key. Photos go to FOLDER (default ~/Pictures/Do It) and each
one adds a JSON line to FOLDER/photos.jsonl (or FILE) with `mono`, the time.monotonic() second its key or click
arrived, and `n`, how many photos this run has taken.

`--test-picture` draws two faces that smile in turn instead of opening the camera, so tests and scripts never
touch it. The camera is the PipeWire node `pw-dump` lists as a Video/Source, read at the first of CAMERA_MODES it
offers and scaled down to fit 1280x720. While the camera is in error the window says so in one sentence, shows no
picture and takes no photo.
"""
import argparse
import json
import logging
import math
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw

log = logging.getLogger("camera_booth")

SIZE = (640, 360)
CAMERA_MODES = "video/x-raw,width=1280,height=720;video/x-raw,width=640,height=480;video/x-raw,width=640,height=360"
CHAIN = ("videoconvert ! videoscale ! video/x-raw,format=RGBx,width=[1,1280],height=[1,720],pixel-aspect-ratio=1/1 "
         "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false")  # RGBx rows have no padding
NO_PICTURE_S = 5.0
SHOWN_S = 3.0
BEAT_S = 6.0
FACES = (((255, 214, 170), 1.0, 4.0), ((224, 172, 130), 2.5, 5.5))  # skin, and when in a beat it smiles
BACKGROUND = (58, 76, 92)
LIVE_HINT = "Press Space or the button to take a photo"
CSS = b"""
window.booth { background: #101418; }
.caption { color: white; background: rgba(0, 0, 0, 0.55); border-radius: 999px; padding: 6px 16px; }
.shutter { min-width: 88px; min-height: 88px; padding: 0; border-radius: 999px; background: white;
           border: 6px solid rgba(255, 255, 255, 0.45); background-clip: padding-box;
           box-shadow: 0 2px 14px rgba(0, 0, 0, 0.45);
           transition: transform 160ms cubic-bezier(0.23, 1, 0.32, 1), opacity 160ms ease-out; }
.shutter:active { transform: scale(0.96); }
.shutter:disabled { opacity: 0.4; }
"""


def smiling(t: float, face: int) -> bool:
    start, end = FACES[face][1:]
    return start <= t % BEAT_S < end


class DrawnPicture:
    """Two faces that drift about and smile in turn. Both smile together from 2.5 s to 4 s of every 6 s beat."""

    def __init__(self, size=SIZE, start=None):
        self.size = size
        self.start = time.monotonic() if start is None else start

    def frame(self, now=None) -> Image.Image:
        t = (time.monotonic() if now is None else now) - self.start
        w, h = self.size
        image = Image.new("RGB", self.size, BACKGROUND)
        d = ImageDraw.Draw(image)
        r = h * 0.3
        for i, (skin, *_) in enumerate(FACES):
            x = w * (0.3 + 0.4 * i) + math.sin(t * 0.7 + i) * w * 0.04
            y = h * 0.5 + math.sin(t * 0.9 + 2 * i) * h * 0.03
            d.ellipse((x - r, y - r, x + r, y + r), fill=skin)
            for dx in (-0.35, 0.35):
                e = r * 0.09
                d.ellipse((x + dx * r - e, y - 0.25 * r - e, x + dx * r + e, y - 0.25 * r + e), fill=(40, 30, 30))
            m = r * 0.5
            if smiling(t, i):
                d.arc((x - m, y - m * 0.6, x + m, y + m * 0.8), 20, 160, fill=(120, 40, 40), width=max(2, int(r * 0.06)))
            else:
                d.line((x - m * 0.6, y + 0.4 * r, x + m * 0.6, y + 0.4 * r), fill=(120, 40, 40), width=max(2, int(r * 0.06)))
        return image


def camera_node(dump: list[dict]) -> str | None:
    """The name of the PipeWire node to read, from `pw-dump`: a camera, and not the infrared one when there are two."""
    nodes = [o["info"]["props"] for o in dump
             if o.get("type") == "PipeWire:Interface:Node" and o.get("info", {}).get("props", {}).get("media.class") == "Video/Source"]
    plain = [n for n in nodes if not re.search(r"\b(ir|infrared)\b", n.get("node.description", ""), re.I)]
    return (plain or nodes or [{}])[0].get("node.name")


def find_camera() -> str | None:
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5, check=True).stdout
        return camera_node(json.loads(out))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class Camera:
    """The newest picture from a camera. Nothing opens until `start`. `front` is the head of the GStreamer pipeline,
    which ends in raw video of a fixed size: the node's own, or a test source."""

    def __init__(self, front: str | None = None):
        self.front = front
        self.latest: Image.Image | None = None
        self.failed: str | None = None
        self.began = self.seen = time.monotonic()

    @property
    def error(self) -> str | None:
        """One plain sentence, or None while pictures arrive."""
        if self.failed:
            return self.failed
        return "No picture from the camera" if time.monotonic() - self.seen > NO_PICTURE_S else None

    def start(self) -> "Camera":
        self.began = self.seen = time.monotonic()
        try:
            from do_it.linux.capture import _gst

            Gst = self._Gst = _gst()
            if self.front is None:
                if (node := find_camera()) is None:
                    self.failed = "No camera found"
                    return self
                self.front = f"pipewiresrc target-object={node} ! {CAMERA_MODES}"
            self.pipeline = Gst.parse_launch(f"{self.front} ! {CHAIN}")
            self.pipeline.get_bus().set_sync_handler(self._message)
            self.pipeline.get_by_name("sink").connect("new-sample", self._sample)
            if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError("the pipeline would not play")
        except Exception as exc:
            log.warning("the camera did not start: %s", exc)
            self.failed = "The camera did not start"
        return self

    def _message(self, bus, msg):
        if self.failed is None and msg.type == self._Gst.MessageType.ERROR:
            log.warning("the camera stopped: %s", msg.parse_error()[0].message)
            self.failed = "The camera stopped"
        return self._Gst.BusSyncReply.DROP

    def _sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return self._Gst.FlowReturn.FLUSHING
        s = sample.get_caps().get_structure(0)
        buf = sample.get_buffer()
        self.latest = Image.frombytes("RGBX", (s.get_value("width"), s.get_value("height")),
                                      buf.extract_dup(0, buf.get_size())).convert("RGB")
        self.seen = time.monotonic()
        return self._Gst.FlowReturn.OK

    def frame(self) -> Image.Image | None:
        return self.latest

    def stop(self) -> None:
        if hasattr(self, "pipeline"):
            self.pipeline.set_state(self._Gst.State.NULL)


class Booth:
    """What the window shows and what a shutter press does, with no display."""

    def __init__(self, source, folder: Path, log: Path | None = None):
        self.source, self.folder = source, Path(folder)
        self.log = Path(log) if log else self.folder / "photos.jsonl"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.photos = 0
        self.showing: tuple[Image.Image, Path, float] | None = None

    def view(self, now: float) -> tuple[Image.Image | None, str, bool]:
        """The picture to show, the line over it, and whether the shutter works."""
        if error := getattr(self.source, "error", None):
            self.showing = None
            return None, error, False
        if self.showing and now < self.showing[2]:
            return self.showing[0], f"Saved  {self.showing[1].name}", False
        self.showing = None
        image = self.source.frame()
        return image, LIVE_HINT if image else "Waiting for the camera", image is not None

    def shoot(self) -> Path | None:
        mono = time.monotonic()
        image, _, ready = self.view(mono)
        if not ready:
            return None
        stem = f"photo-{datetime.now():%Y%m%d-%H%M%S}"
        k = self.photos + 1
        while (path := self.folder / f"{stem}-{k:02d}.jpg").exists():
            k += 1
        image.save(path, quality=92)
        self.photos += 1
        self.showing = (image, path, mono + SHOWN_S)
        with self.log.open("a") as out:
            out.write(json.dumps({"kind": "photo", "mono": mono, "n": self.photos, "file": path.name}) + "\n")
        return path


def make_window(booth: Booth):
    """The window, the function that brings it up to date (the caller runs GTK's loop and calls it often) and the
    window's key handler."""
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk

    css = Gtk.CssProvider()
    css.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    win = Gtk.Window(title="Camera booth", default_width=960, default_height=600)
    win.add_css_class("booth")
    picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, hexpand=True, vexpand=True)
    caption = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.START, margin_top=18)
    caption.add_css_class("caption")
    shutter = Gtk.Button(halign=Gtk.Align.CENTER, valign=Gtk.Align.END, margin_bottom=28, focusable=False)
    shutter.add_css_class("shutter")
    shutter.update_property([Gtk.AccessibleProperty.LABEL], ["Take a photo"])
    overlay = Gtk.Overlay(child=picture)
    overlay.add_overlay(caption)
    overlay.add_overlay(shutter)
    win.set_child(overlay)

    def take(*_):
        booth.shoot()
        tick()

    def key(_controller, keyval, _code, _state):
        if keyval != Gdk.KEY_space:
            return False
        take()
        return True

    keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", key)
    win.add_controller(keys)
    shutter.connect("clicked", take)
    shown = None

    def tick() -> bool:
        nonlocal shown
        image, line, ready = booth.view(time.monotonic())
        if image is not shown:
            shown = image
            if image is None:
                picture.set_paintable(None)
            else:
                w, h = image.size
                picture.set_paintable(Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8,
                                                            GLib.Bytes.new(image.tobytes()), w * 3))
        caption.set_text(line)
        shutter.set_sensitive(ready)
        return True

    return win, tick, key


def run(booth: Booth) -> None:
    from do_it.linux.gpu import use_display_gpu

    use_display_gpu()
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk

    Gtk.init()
    loop = GLib.MainLoop()
    win, tick, _ = make_window(booth)
    win.connect("close-request", lambda _w: loop.quit() or False)
    GLib.timeout_add(33, tick)
    win.present()
    loop.run()


def main(argv=None):
    p = argparse.ArgumentParser(description="A camera booth to test Do It on (see the top of this file).")
    p.add_argument("folder", nargs="?", type=Path, default=Path.home() / "Pictures" / "Do It")
    p.add_argument("--test-picture", action="store_true", help="a drawn moving picture instead of the camera")
    p.add_argument("--log", type=Path, help="where the JSON lines go (default FOLDER/photos.jsonl)")
    args = p.parse_args(argv)
    source = DrawnPicture() if args.test_picture else Camera().start()
    print(f"photos: {args.folder}", flush=True)
    try:
        run(Booth(source, args.folder, args.log))
    finally:
        if isinstance(source, Camera):
            source.stop()


if __name__ == "__main__":
    sys.exit(main())
