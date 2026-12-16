"""Live check for the ink: draws a short sequence on every monitor, then quits. Posts no input.

    python scripts/ink_demo.py            # about 14 s

While it runs: click and type through the drawings (they must not take a click or the keyboard), and run
`hyprctl layers -j` to see the `do-it-ink` namespace on the overlay layer (level 3). It prints whether
layer-shell is in use (without it the ink is off), what GTK draws with and which GPU devices it opened, whether the
desktop shows through the ink, whether the ink covers every monitor, and whether it is gone once nothing is drawn. If
any of that fails, the demo stops and exits with 1. The desktop check runs half a second after the first drawing.

It is an Adw.Application, as the app is: libadwaita defines the colours a user's gtk.css may paint windows with.
"""
from __future__ import annotations

import os
import sys
import time

from do_it.linux.app.ink import InkLayer, layer_shell  # first: loads gtk4-layer-shell before GTK

import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from do_it import ink  # noqa: E402
from do_it.act.mapping import Mapping  # noqa: E402
from do_it.commands import parse_all  # noqa: E402


def gpu_devices() -> list[str]:
    paths = {os.path.realpath(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd")}
    return sorted(p for p in paths if p.startswith(("/dev/dri/", "/dev/nvidia")))


def alpha_at(picture: Gtk.WidgetPaintable, x: int, y: int) -> int | None:
    """How opaque the widget was at x, y when it was last drawn: 0 (clear) to 255. None when it has not been drawn.
    GTK drops a widget's drawing when it needs a new one, so make `picture` before the drawing to look at."""
    snapshot = Gtk.Snapshot()
    picture.snapshot(snapshot, picture.get_intrinsic_width(), picture.get_intrinsic_height())
    node = snapshot.to_node()
    if node is None:
        return None
    pixel = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
    cr = cairo.Context(pixel)
    cr.translate(-x, -y)
    node.draw(cr)
    pixel.flush()
    return int.from_bytes(pixel.get_data(), sys.byteorder) >> 24


def main() -> int:
    failed = False
    app = Adw.Application(application_id="dev.doit.InkDemo")

    def activate(_app):
        app.hold()
        layer = InkLayer(layer_shell())
        print(f"ink: {layer.mode}, {len(layer.surfaces)} surface(s)", flush=True)
        pictures = [Gtk.WidgetPaintable.new(s) for s in layer.surfaces]
        owner = ink.Ink(layer)
        g = Gdk.Display.get_default().get_monitors().get_item(0).get_geometry()
        m = Mapping(1000, 1000, g.x, g.y, g.width, g.height)

        def report(ok, what):
            nonlocal failed
            failed |= not ok
            print(f"{'PASS' if ok else 'FAIL'}: {what}", flush=True)
            if failed:
                app.quit()

        def check_clear():
            for picture in pictures:
                alpha = alpha_at(picture, 1, 1)
                report(alpha == 0, f"the ink's empty corner has opacity {alpha} of 255")

        def check_gone():
            report(not any(s.get_mapped() for s in layer.surfaces), "no ink window is left once nothing is drawn")

        def check():
            check_clear()
            for s in layer.surfaces:
                print(f"drawn with {type(s.get_renderer()).__name__} on {', '.join(gpu_devices()) or 'no GPU'}")
                drawn = [s.get_surface().get_width(), s.get_surface().get_height()]
                report(drawn == list(s.area[2:]),
                       f"the ink is {drawn[0]}x{drawn[1]} on a {s.area[2]:.0f}x{s.area[3]:.0f} monitor")
            if not layer.surfaces:
                report(False, "there is no ink")

        def draw(text):
            return lambda: owner.apply(parse_all(text, width=1000, height=1000), m)

        def to(x, y):
            return g.x + x * g.width / 1000, g.y + y * g.height / 1000

        def bubble(total_s, awaiting_second_check):
            return ink.Bubble((*to(650, 690), 120, 36), "Send this email to Jev", time.monotonic() + total_s,
                              total_s, awaiting_second_check)

        steps = [
            (0.0, draw('text "Do It ink check: click through everything you see"\n')),
            (0.5, check_clear),
            (1.0, draw("circle 300 400 40\narrow 500 600 330 430\nhighlight 600 300 200 60\n")),
            (2.5, draw('point 650 200 "Aesha"\npoint 780 210 "Jev"\n')),
            (4.0, draw('color red\npoint 120 150 "Score 12"\ncircle 700 700 50\n')),
            (5.0, check),
            (5.5, lambda: owner.show_pointer(to(700, 700), 0.45, start=to(100, 800))),
            (7.0, lambda: owner.show_bubble(bubble(6.0, awaiting_second_check=True))),
            (9.0, lambda: owner.show_bubble(bubble(4.0, awaiting_second_check=False))),
            (12.0, lambda: (owner.show_bubble(None), owner.show_pointer(None), owner.clear())),
            (13.5, check_gone),
            (14.0, lambda: app.quit()),
        ]
        for at, fn in steps:
            GLib.timeout_add(int(at * 1000), lambda fn=fn: (fn(), GLib.SOURCE_REMOVE)[1])

    app.connect("activate", activate)
    return app.run(sys.argv[:1]) or int(failed)


if __name__ == "__main__":
    sys.exit(main())
