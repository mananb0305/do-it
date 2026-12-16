"""The camera booth: its logic with no display, and its window on a Broadway display of its own. Nothing here opens
the camera or a window on the real display."""
import json
import sys
import textwrap
import time
from pathlib import Path

import pytest
from PIL import Image
from test_ink_gtk import broadway, needs_gtk  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import camera_booth  # noqa: E402
from camera_booth import SHOWN_S, Booth, Camera, DrawnPicture, main, smiling  # noqa: E402


def photos(booth):
    return [json.loads(line) for line in booth.log.read_text().splitlines()] if booth.log.exists() else []


def test_the_test_picture_moves_and_both_faces_smile_together_for_part_of_every_beat():
    pic = DrawnPicture(start=0.0)
    assert pic.frame(0.0).tobytes() != pic.frame(0.5).tobytes() and pic.frame(1).size == camera_booth.SIZE
    both = [t / 10 for t in range(0, 60) if smiling(t / 10, 0) and smiling(t / 10, 1)]
    assert both and min(both) >= 2.5 and max(both) < 4.0 and not smiling(0.5, 0) and not smiling(5.0, 0)


def test_a_photo_is_the_picture_on_screen_saved_with_a_monotonic_time_in_the_log(tmp_path):
    booth = Booth(DrawnPicture(), tmp_path / "photos")
    before = time.monotonic()
    path = booth.shoot()
    after = time.monotonic()
    assert path.parent == tmp_path / "photos" and path.suffix == ".jpg"
    assert Image.open(path).size == camera_booth.SIZE
    [line] = photos(booth)
    assert line["kind"] == "photo" and line["file"] == path.name and line["n"] == 1
    assert before <= line["mono"] <= after


def test_after_a_photo_it_shows_the_photo_with_saved_and_the_name_then_goes_back_to_live(tmp_path):
    booth = Booth(DrawnPicture(), tmp_path)
    assert booth.view(time.monotonic())[1:] == (camera_booth.LIVE_HINT, True)
    path = booth.shoot()
    image, line, ready = booth.view(time.monotonic())
    assert (line, ready) == (f"Saved  {path.name}", False) and image.size == camera_booth.SIZE
    assert booth.shoot() is None and len(photos(booth)) == 1
    later = time.monotonic() + SHOWN_S + 0.1
    assert booth.view(later)[1:] == (camera_booth.LIVE_HINT, True)


def test_a_photo_never_overwrites_an_earlier_one(tmp_path):
    first = Booth(DrawnPicture(), tmp_path).shoot()
    second = Booth(DrawnPicture(), tmp_path).shoot()
    assert first != second and first.read_bytes() and second.read_bytes()


def test_a_photo_count_is_the_photos_taken_even_when_an_earlier_run_left_files_with_the_same_stem(tmp_path):
    first, second = Booth(DrawnPicture(), tmp_path), Booth(DrawnPicture(), tmp_path)
    a, b = first.shoot(), second.shoot()
    assert a != b and a.exists() and b.exists()
    assert [r["n"] for r in photos(second)] == [1, 1]
    second.showing = None
    c = second.shoot()
    assert photos(second)[-1]["n"] == 2 and c.name not in (a.name, b.name)


def test_without_a_camera_picture_there_is_nothing_to_shoot(tmp_path):
    class Dark:
        error = None

        def frame(self):
            return None

    booth = Booth(Dark(), tmp_path)
    assert booth.view(0.0) == (None, "Waiting for the camera", False) and booth.shoot() is None and photos(booth) == []
    Dark.error = "The camera did not start"
    assert booth.view(0.0)[1] == "The camera did not start"


def test_the_folder_defaults_to_pictures_do_it_and_the_log_can_go_elsewhere(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(camera_booth, "run", lambda booth: seen.update(folder=booth.folder, log=booth.log))
    main(["--test-picture", "--log", str(tmp_path / "x.jsonl"), str(tmp_path / "p")])
    assert seen == {"folder": tmp_path / "p", "log": tmp_path / "x.jsonl"}
    monkeypatch.setattr(camera_booth.Path, "home", lambda: tmp_path)
    main(["--test-picture"])
    assert seen["folder"] == tmp_path / "Pictures" / "Do It"


WINDOW = textwrap.dedent("""
    import json, sys, time
    sys.path.insert(0, "scripts")
    import cairo, gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk
    from camera_booth import Booth, DrawnPicture, make_window
    from pathlib import Path

    tmp = Path(sys.argv[1])
    Gtk.init()
    ctx = GLib.MainContext.default()
    booth = Booth(DrawnPicture(), tmp / "photos")
    win, tick, key = make_window(booth)
    win.present()

    def pump(seconds=0.3):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while ctx.iteration(False):
                pass
            tick()
            time.sleep(0.02)

    def find(widget, kind):
        if isinstance(widget, kind):
            yield widget
        child = widget.get_first_child()
        while child:
            yield from find(child, kind)
            child = child.get_next_sibling()

    def shot(name):
        paintable = Gtk.WidgetPaintable.new(win)
        frames = []
        paintable.connect("invalidate-contents", lambda _p: frames.append(1))
        end = time.monotonic() + 10
        while len(frames) < 3 and time.monotonic() < end:
            win.queue_draw()
            pump(0.1)
        w, h = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        snap = Gtk.Snapshot()
        paintable.snapshot(snap, w, h)
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        snap.to_node().draw(cairo.Context(surface))
        surface.write_to_png(str(tmp / (name + ".png")))

    pump(0.5)
    button = next(find(win, Gtk.Button))
    label = next(find(win, Gtk.Label))
    live = [label.get_text(), button.get_sensitive(), button.get_focusable()]
    shot("live")
    out = {"live": live, "esc": [key(None, Gdk.KEY_Escape, 0, 0), len(list((tmp / "photos").glob("*.jpg")))]}
    out["space"] = key(None, Gdk.KEY_space, 0, 0)
    pump(0.3)
    out["saved"] = [label.get_text(), button.get_sensitive(), len(list((tmp / "photos").glob("*.jpg")))]
    button.emit("clicked")
    out["click while showing"] = len(list((tmp / "photos").glob("*.jpg")))
    shot("saved")
    pump(3.2)
    out["back"] = [label.get_text(), button.get_sensitive()]
    button.emit("clicked")
    out["click"] = len(list((tmp / "photos").glob("*.jpg")))
    out["size"] = [button.get_width(), button.get_height()]
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_the_window_takes_a_photo_on_space_or_a_click_and_esc_does_nothing(broadway, tmp_path):
    r = broadway(WINDOW)
    assert r["live"] == [camera_booth.LIVE_HINT, True, False]
    assert r["esc"] == [False, 0] and r["space"] is True
    assert r["saved"][0].startswith("Saved  photo-") and r["saved"][1:] == [False, 1]
    assert r["click while showing"] == 1
    assert r["back"] == [camera_booth.LIVE_HINT, True] and r["click"] == 2
    assert r["size"][0] >= 80 and r["size"][1] >= 80


class Broken:
    error = None

    def __init__(self):
        self.image = DrawnPicture().frame()

    def frame(self):
        return self.image


def test_while_the_camera_is_in_error_there_is_no_picture_no_shutter_and_one_plain_sentence(tmp_path):
    source = Broken()
    booth = Booth(source, tmp_path)
    assert booth.view(0.0)[2] and booth.shoot()
    source.error = "The camera stopped"
    assert booth.view(0.0) == (None, "The camera stopped", False)
    assert booth.shoot() is None and booth.showing is None and len(photos(booth)) == 1


def test_a_camera_that_sends_nothing_for_five_seconds_says_so_in_one_sentence(monkeypatch):
    monkeypatch.setattr(camera_booth, "NO_PICTURE_S", 0.05)
    camera = Camera("videotestsrc")
    assert camera.error is None
    time.sleep(0.1)
    assert camera.error == "No picture from the camera"


def test_a_camera_that_will_not_start_says_so_without_gstreamers_words_or_a_traceback(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    camera = Camera("nosuchelement ! video/x-raw,width=64,height=64").start()
    assert camera.error == "The camera did not start" and camera.frame() is None


def test_no_camera_found_is_said_in_one_sentence(monkeypatch):
    monkeypatch.setattr(camera_booth, "find_camera", lambda: None)
    assert Camera().start().error == "No camera found"


def dump(*nodes):
    return [{"type": "PipeWire:Interface:Node", "id": i, "info": {"props": props}} for i, props in enumerate(nodes)]


MIC = {"media.class": "Audio/Source", "node.name": "alsa_input.mic", "node.description": "Microphone"}
CAMERA = {"media.class": "Video/Source", "node.name": "v4l2_input.pci-0000_06_00.3-usb-0_3_1.0",
          "node.description": "HP Wide Vision HD Camera (V4L2)"}
INFRARED = {"media.class": "Video/Source", "node.name": "v4l2_input.ir", "node.description": "HP IR Camera (V4L2)"}


def test_the_camera_is_the_video_source_node_not_the_default_and_not_the_infrared_one():
    assert camera_booth.camera_node(dump(MIC, INFRARED, CAMERA)) == CAMERA["node.name"]
    assert camera_booth.camera_node(dump(MIC, INFRARED)) == INFRARED["node.name"]
    assert camera_booth.camera_node(dump(MIC, {"type": "x"})) is None and camera_booth.camera_node([]) is None
    assert camera_booth.camera_node([{"type": "PipeWire:Interface:Device", "info": {"props": CAMERA}}]) is None


@pytest.mark.parametrize("width, height, shown", [(1280, 720, (1280, 720)), (640, 480, (640, 480)),
                                                   (641, 361, (641, 361)), (1920, 1080, (1280, 720))])
def test_the_capture_chain_scales_converts_and_reads_rows_right_for_any_size(width, height, shown, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    camera = Camera(f"videotestsrc is-live=true pattern=smpte ! video/x-raw,width={width},height={height}").start()
    try:
        deadline = time.monotonic() + 5
        while camera.latest is None and time.monotonic() < deadline:
            time.sleep(0.02)
        image = camera.latest
        assert camera.error is None and image is not None and image.mode == "RGB" and image.size == shown
        top = image.crop((0, 0, image.width, int(image.height * 0.6)))
        columns = [{top.getpixel((x, y)) for y in range(0, top.height, 7)} for x in range(0, top.width, 5)]
        assert max(map(len, columns)) <= 2, "the colour bars shear: a row does not start where the last one ended"
        assert len({top.getpixel((x, 3)) for x in range(top.width)}) >= 6
    finally:
        camera.stop()
