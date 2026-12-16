"""Small things every window uses."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

try:
    gi.require_version("GdkWayland", "4.0")
    from gi.repository import GdkWayland  # noqa: E402
except (ValueError, ImportError):
    GdkWayland = None


def set_window_class(window: Gtk.Window, name: str) -> None:
    """GTK gives every window the application id as its class. On Wayland each toplevel can
    carry its own, which is what Hyprland rules and the protected-app guard match on.

    On "map", not "realize": GDK ignores the id until the xdg_toplevel exists, and GtkWindow's own
    map handler creates it (with the app's id) just before this runs, ahead of the first frame."""
    def mapped(win):
        surface = win.get_surface()
        if GdkWayland and isinstance(surface, GdkWayland.WaylandToplevel):
            surface.set_application_id(name)

    window.connect("map", mapped)


def named(widget: Gtk.Widget, name: str, tooltip: str | None = None) -> None:
    """A name a screen reader says for a button that shows only an icon, and the tooltip a pointer gets."""
    widget.set_tooltip_text(tooltip or name)
    widget.update_property([Gtk.AccessibleProperty.LABEL], [name])


def motion_ms(widget: Gtk.Widget, ms: int) -> int:
    """How long a transition takes: nothing when the desktop asks for no animations."""
    return ms if widget.get_settings().get_property("gtk-enable-animations") else 0


class Level(Gtk.DrawingArea):
    """Bars that lean with the voice while the mic is open: the island's bars in the box where the words will land (the
    panel's, hidden while the mic is closed so it takes no room) or on the first-run screen (always there)."""

    def __init__(self, bars: int = 7, width: int = 34, height: int = 22, hidden: bool = False) -> None:
        super().__init__(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, visible=not hidden)
        self.bars, self.hidden = bars, hidden
        self.set_content_width(width)
        self.set_content_height(height)
        self.heights = [0.0] * bars
        self.set_draw_func(self._draw)

    def set_active(self, on: bool) -> None:
        if self.hidden:
            self.set_visible(on)
        if not on:
            self.heights = [0.0] * self.bars
            self.queue_draw()

    def set_level(self, level: float) -> None:
        if self.get_visible():
            self.heights = self.heights[1:] + [max(0.0, min(1.0, level))]  # the newest on the right, the rest slide left
            self.queue_draw()

    def _draw(self, _area, cr, width: int, height: int) -> None:
        cr.set_source_rgba(1.0, 0.76, 0.24, 1)
        step = width / self.bars
        cr.set_line_width(max(3.0, step * 0.4))
        cr.set_line_cap(1)  # round
        pad = max(3.0, step * 0.4) / 2
        for i, h in enumerate(self.heights):
            half = (pad * 2 + h * (height - pad * 2 - 2)) / 2
            x = i * step + step / 2
            cr.move_to(x, height / 2 - half + pad)
            cr.line_to(x, height / 2 + half - pad)
            cr.stroke()
