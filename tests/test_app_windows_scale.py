"""What a day of use does to the panel, what a screen reader is told, and whether the dim text can be read."""
import textwrap

from test_app_windows import APP, PREFIX, once
from test_ink_gtk import LAYER_SHELL, broadway, needs_gtk  # noqa: F401

SCALE = APP + PREFIX + textwrap.dedent("""
    def count(widget):
        return sum(1 for _ in walk(widget))

    def rss():
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS"):
                return int(line.split()[1]) // 1024

    def go():
        panel = app.panel
        panel.present()
        pump(0.3)
        base = rss()
        for i in range(1000):
            app.record("you", f"request {i}")
            app.record("say", f"I will do {i}")
            for j in range(3):
                app.record("step", f"step {i}.{j}")
            app.record("done", f"done {i}")
        pump(0.8)
        out["turns"] = [len(panel.conversation.turns), len(panel.views)]
        out["widgets after 1000 turns"] = count(panel.log)
        out["MB after 1000 turns"] = rss() - base

        base = rss()
        app.record("you", "a big job")
        for i in range(10000):
            app.record("step", f"Clicked item {i}")
        pump(2.5)  # long enough for the text to be laid out and drawn: that is where the memory goes
        big = panel.views[-1]
        out["widgets in a turn of 10000 steps"] = count(big)
        out["MB for 10000 steps"] = rss() - base
        steps = big.rows[1]
        out["listed while open"] = steps.body.get_label().splitlines()[:1] + [len(steps.body.get_label().splitlines())]
        app.record("done", "ok")
        pump(0.5)
        out["folded"] = [steps.opened, steps.body.get_label()]
        steps._clicked(None)
        pump(0.3)
        out["unfolded"] = steps.body.get_label().splitlines()[-1]
        out["count"] = steps.count.get_label()

    event_loop(go)
""")


@needs_gtk
def test_broadway_a_day_of_use_keeps_the_panel_small(broadway):
    r = once(broadway, SCALE)
    assert r["turns"] == [100, 100]
    assert r["widgets after 1000 turns"] < 3000, "it was 20001"
    assert r["widgets in a turn of 10000 steps"] < 40, "a label for all the steps, not one widget for each"
    assert r["MB for 10000 steps"] < 30, "it was 110"


@needs_gtk
def test_broadway_a_turns_steps_are_one_label_built_only_while_they_are_unfolded(broadway):
    r = once(broadway, SCALE)
    assert r["listed while open"] == ["9,500 earlier steps are not shown", 501]
    assert r["folded"] == [False, ""]
    assert r["unfolded"] == "Clicked item 9999" and r["count"] == "10,000 steps"


A11Y = APP + PREFIX + textwrap.dedent("""
    import os
    errors = open(sys.argv[1] + "/stderr.txt", "w")
    os.dup2(errors.fileno(), 2)

    def go():
        app.record("you", "Open downloads")
        app.record("step", "Opened Files")
        row = app.panel.views[0].rows[1]
        row._clicked(None)
        row._clicked(None)
        app.record("done", "ok")
        pump(0.3)
        errors.flush()
        out["complaints"] = [l for l in open(sys.argv[1] + "/stderr.txt") if "HOLDS_INT" in l or "Critical" in l]

    event_loop(go)
""")


@needs_gtk
def test_broadway_the_steps_toggle_tells_a_screen_reader_folded_or_unfolded_without_complaint(broadway):
    assert once(broadway, A11Y)["complaints"] == []


ISLAND = APP + PREFIX + textwrap.dedent("""
    from do_it.island.model import MAX_LINES
    from do_it.island.motion import CARD_W

    def go():
        app.press = ui.Press()
        tell()
        out["mic open"] = island()[0::2]
        tell(news.Requested("search"), news.Planned(("Clicked Search",)))
        out["working, mic open"] = island()[2]
        tell(news.Thinking())
        out["thinking"] = island()[2]
        app.press = None
        tell(news.Finished("word " * 200 + "\\nsecond line"))
        face = app.island._view.new
        detail = next(w for w in walk(face) if isinstance(w, Gtk.Label) and w.has_css_class("ff-detail"))
        out["long reply"] = [detail.get_label().count("\\n"), detail.get_ellipsize().value_nick,
                             face.get_width() <= CARD_W, detail.get_layout().get_line_count() == MAX_LINES]

    event_loop(go)
""")


@needs_gtk
def test_broadway_the_island_offers_stop_only_when_there_is_something_to_stop(broadway):
    r = once(broadway, ISLAND)
    assert r["mic open"] == ["listening", False], "the mic is merely open: Stop would do nothing"
    assert r["working, mic open"] is True and r["thinking"] is True


@needs_gtk
def test_broadway_the_island_shortens_a_long_reply_to_its_last_line(broadway):
    assert once(broadway, ISLAND)["long reply"] == [0, "end", True, True], "MAX_LINES lines, the last ellipsized"


CONTRAST = APP + PREFIX + textwrap.dedent("""
    from gi.repository import Adw

    SCALE = 3

    def luminance(p):
        def lin(c):
            c /= 255
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * lin(p[0]) + 0.7152 * lin(p[1]) + 0.0722 * lin(p[2])

    def ratio(a, b):
        hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def shoot(window):
        frames = []  # the first frame after a theme change restyles; the second shows it
        window.add_tick_callback(lambda w, clock: frames.append(clock) or len(frames) < 2)
        wait(lambda: len(frames) >= 2)
        paintable = Gtk.WidgetPaintable.new(window)
        w, h = window.get_width(), window.get_height()
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, w, h)
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * SCALE, h * SCALE)
        cr = cairo.Context(surface)
        cr.scale(SCALE, SCALE)
        snapshot.to_node().draw(cr)
        surface.flush()
        return surface

    def contrast_of(window, surface, label):
        ok, b = label.compute_bounds(window)
        x0, y0 = int(b.get_x() * SCALE), int(b.get_y() * SCALE)
        x1, y1 = int((b.get_x() + b.get_width()) * SCALE), int((b.get_y() + b.get_height()) * SCALE)
        if not ok or x0 < 0 or y0 < 0 or x1 >= surface.get_width() or y1 >= surface.get_height() or x1 <= x0:
            return None
        data, stride = surface.get_data(), surface.get_stride()
        pixel = lambda x, y: (data[y * stride + x * 4 + 2], data[y * stride + x * 4 + 1], data[y * stride + x * 4])
        bg = pixel(x0, y0)
        return max(ratio(pixel(x, y), bg) for y in range(y0, y1) for x in range(x0, x1))

    def go():
        panel = app.panel
        panel.present()
        app.record("you", "Find videos")
        app.record("say", "On it.")
        app.record("step", "Opened Files")
        app.record("step", "Went to Downloads")
        app.record("error", "Konsole is protected")
        show(news.Requested("x"), news.Planned(("Selected holiday.mp4",)))
        app.on_settings()
        app.prefs.set_default_size(560, 1600)  # tall enough that every row is on screen
        pump(0.8)
        # a theme change fades each row's background for 200 ms while its text changes at once: as the fade starts,
        # the dark theme's text is on the light theme's row (contrast 1.21). Read the text once the theme is in place.
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        for name, scheme in (("light", Adw.ColorScheme.FORCE_LIGHT), ("dark", Adw.ColorScheme.FORCE_DARK)):
            Adw.StyleManager.get_default().set_color_scheme(scheme)
            found = {}
            for win in (panel, app.prefs):
                surface = shoot(win)
                for l in walk(win):
                    if isinstance(l, Gtk.Label) and l.get_mapped() and l.get_label() and any(
                            l.has_css_class(c) for c in ("dim-label", "caption", "subtitle")):
                        value = contrast_of(win, surface, l)
                        if value:
                            found[f"{type(win).__name__}: {l.get_label()[:24]} {len(found)}"] = round(value, 2)
            out[name] = found

    event_loop(go)
""")


@needs_gtk
def test_broadway_dim_text_can_be_read_in_the_light_and_the_dark_theme(broadway):
    r = once(broadway, CONTRAST)
    for theme in ("light", "dark"):
        assert len(r[theme]) >= 8, r[theme]
        assert min(r[theme].values()) >= 4.5, {k: v for k, v in r[theme].items() if v < 4.5}


DIRECTION = APP + PREFIX + textwrap.dedent("""
    def go():
        for text in ("Open downloads", "افتح مجلد التنزيلات", "פתח את תיקיית ההורדות", "ડાઉનલોડ્સ ફોલ્ડર ખોલો"):
            app.record("say", text)
        labels = [l for l in walk(app.panel.log) if isinstance(l, Gtk.Label)]
        out["xalign"] = [[l.get_label()[:6], l.get_xalign()] for l in labels]

    event_loop(go)
""")


@needs_gtk
def test_broadway_text_that_reads_right_to_left_sits_against_the_right_edge_of_its_column(broadway):
    assert [x for _text, x in once(broadway, DIRECTION)["xalign"]] == [0, 1, 1, 0]
