"""The island's GTK view, on its own Broadway display: nothing opens on the real one. Broadway has no layer-shell, so the
surface is a plain window made by a fake layer-shell; everything inside it is the real view."""
import textwrap

from test_app_windows import APP, PAINTED, PREFIX, once
from test_ink_gtk import broadway, needs_gtk  # noqa: F401

from do_it.island.motion import EDGE_GAP

SCRIPT = APP + PREFIX + textwrap.dedent("""
    from do_it import news
    from do_it.island import Button, Face, Tick
    from do_it.island.motion import capsule_for

    def glass():
        # The widget whose CSS backdrop-filter makes GTK ask the compositor for blur: where it is, and if it is on.
        v = app.island._view
        if v.canvas is None:
            return None
        g = v.canvas.glass
        ok, bounds = g.compute_bounds(v.canvas)
        return {"on": g.get_child_visible(), "wide": g.has_css_class("wide"),
                "rect": [bounds.get_x(), bounds.get_y(), bounds.get_width(), bounds.get_height()] if ok else None}

    def rgba(widget, x, y, opaque=True):
        # The colour at x, y; for a spot that should be painted, looked at again while Broadway is behind.
        for _ in range(8 if opaque else 1):
            try:
                found = rgba_at(widget, x, y)
            except AttributeError:  # nothing drawn at all yet
                found = [0, 0, 0, 0]
            if found[3] >= 200:  # glass: never quite opaque
                break
        return found

    stops = []
    app.activate_action = lambda name, param: stops.append(name)

    def tell(*items):
        for n in items:
            app.tell(n)
        app._drain()
        pump(0.4)

    def snap():
        v = app.island._view
        fp = app.island.board.now
        return {"face": app.island.look.face.value, "drawn": None if v.drawn is None else list(vars(v.drawn.rect).values()),
                "region": None if v.region is None else list(vars(v.region).values()),
                "fp drawn": None if fp.drawn is None else list(vars(fp.drawn).values()),
                "fp bound": None if fp.bound is None else list(vars(fp.bound).values()),
                "mapped": bool(v.window and v.window.get_visible()), "glass": glass()}

    def go():
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        out["hidden"] = snap()
        tell(news.Requested("send hello"), news.Planned(('Clicked Compose', 'Typed "hello"')))
        v = app.island._view
        out["acting"] = snap()
        out["screen"] = list(vars(v.screen.area).values()) + [v.screen.band, v.screen.bottom, v.screen.dock]
        out["size"] = list(v.size)
        d, board = v.drawn.rect, app.island.board
        out["refused"] = [board.refusal("mouse_down", (d.x + d.w / 2, d.y + d.h / 2)) is not None,
                          board.refusal("mouse_down", (d.x + d.w / 2, d.y - 44)) is not None]
        out["masked"] = [list(vars(m).values()) for m in board.masked(time.monotonic())]
        out["origin"] = list(v.origin)
        out["window size"] = [v.window.get_width(), v.window.get_height()]
        out["focusable"] = [v.window.get_focusable(), v.window.get_can_focus(),
                            v.new.stop_button.get_focusable(), v.new.stop_button.get_focus_on_click()]
        out["title"] = [w.get_label() for w in walk(v.new) if isinstance(w, Gtk.Label)]
        low = int(v.local(v.drawn.rect).y + v.drawn.rect.h - 5)  # inside the capsule, under its words
        out["pill rgba"] = rgba(v.window, v.size[0] // 2, low)
        out["pill bottom"] = v.drawn.rect.y + v.drawn.rect.h
        out["outside rgba"] = rgba(v.window, 2, v.size[1] - 2, opaque=False)
        v.new.stop_button.emit("clicked")
        out["stop"] = list(stops)
        tell(news.Planned(("Typed " + "x" * 400,)))
        out["long"] = snap()
        out["long width"] = v.new.get_width()
        app.tell(news.Asking(news.Card("Send this?", 3, True, False, time.monotonic(), time.monotonic() + 30)))
        app._drain()  # read at once: tell() would pump past the 0.4 s
        out["card buttons"] = [(b.get_label(), b.get_sensitive(), b.get_focusable()) for b in v.new.answers]
        pump(0.1)
        out["card"] = snap()
        out["card bottom"] = v.drawn.rect.y + v.drawn.rect.h
        wait(lambda: glass()["rect"][2] == 624, 3)  # Broadway's frame clock lays out about once a second
        out["card glass"] = glass()
        pump(0.6)
        out["card buttons later"] = [b.get_sensitive() for b in v.new.answers]
        answered = []
        app.answer_card = lambda yes: answered.append(yes)
        v.new.intents = v.new.intents.__class__(stop=lambda: None, answer=lambda yes: answered.append(yes), details=lambda: None)
        v.new.answers[-1].emit("clicked")
        out["answered"] = answered
        tell(news.Asking(None), news.Finished("It is sent."))
        out["done"] = snap()
        app.island.fold([(time.monotonic(), news.Voice(True, True, partial="open fire"))])
        pump(0.4)
        listening = v.new
        app.island.fold([(time.monotonic(), news.Voice(True, True, partial="open firefox and then search for the "
                                                                          "weather in Ahmedabad tomorrow morning"))])
        out["listening"] = [listening is v.new, v.new.detail.get_text(), v.new.detail.get_ellipsize().value_nick,
                            app.island.look.face.value, v.new.detail.get_label()]
        tell(news.Requested("again"), news.Halted(True, "Esc twice"), news.Thinking(), news.Idle())
        out["stopped"] = snap()
        out["stopped rgba"] = rgba(v.window, v.size[0] // 2, int(v.local(v.drawn.rect).y + v.drawn.rect.h - 5))
        out["windows"] = len(Gtk.Window.list_toplevels())
        app.island.fold([(time.monotonic() + 3600, Tick())])
        pump(2.6)  # hidden, then unmapped UNMAP_S later
        out["unmapped"] = snap()

    event_loop(go)
""")


@needs_gtk
def test_broadway_the_island_draws_a_light_glass_capsule_at_the_bottom_whose_input_region_is_the_capsule(broadway):
    r = once(broadway, SCRIPT)
    assert r["hidden"]["face"] == "hidden" and not r["hidden"]["mapped"], "no surface over a fullscreen app when idle"
    a = r["acting"]
    assert a["face"] == "acting" and a["mapped"]
    assert a["fp drawn"] is not None and a["fp bound"] is not None
    x, y, w, h = a["drawn"]
    sx, sy, sw, sh, band, bottom, dock = r["screen"]
    assert dock is None and bottom == 0, "Broadway: no Hyprland, no dock"
    assert (w, h) == (528, 48) and y + h == sy + sh - EDGE_GAP, "the pill above the bottom edge, bottom centre"
    assert x + w / 2 == sx + sw / 2
    assert r["refused"] == [True, False], "a press on the pill is refused, one above it is not"
    assert any(mx <= x and my <= y and mx + mw >= x + w and my + mh >= y + h for mx, my, mw, mh in r["masked"]), \
        "the capture masks the whole pill where it is now"
    assert r["origin"][1] + r["size"][1] == sy + sh, "the surface sits on the bottom edge"
    lx, ly = x - r["origin"][0], y - r["origin"][1]
    rx, ry, rw, rh = a["region"]
    assert rx <= lx and ry <= ly and rx + rw >= lx + w and ry + rh >= ly + h, "the whole capsule takes the pointer"
    assert lx - rx < 4 and ly - ry < 4 and rx + rw - lx - w < 4 and ry + rh - ly - h < 4, "and nothing else does"
    assert r["window size"] == r["size"], "the surface keeps its fixed size"
    red, green, blue, alpha = r["pill rgba"]
    assert min(red, green, blue) >= 225 and alpha >= 230, ("light glass, frosted (no compositor blur here)", r["pill rgba"])
    assert r["outside rgba"][3] == 0, "the rest of the surface is clear"
    assert "Clicking Compose" in r["title"] and "1/2" in r["title"]


@needs_gtk
def test_broadway_the_glass_widget_that_asks_for_blur_is_exactly_the_drawn_capsule(broadway):
    r = once(broadway, SCRIPT)
    ox, oy = r["origin"]
    for name, wide in (("acting", False), ("card", True), ("stopped", False)):
        x, y, w, h = r[name]["drawn"]
        seen = r["card glass"] if name == "card" else r[name]["glass"]
        assert seen == {"on": True, "wide": wide, "rect": [x - ox, y - oy, w, h]}, (name, seen)
    assert r["hidden"]["glass"] is None or not r["hidden"]["glass"]["on"]
    assert not r["unmapped"]["glass"]["on"] and not r["unmapped"]["mapped"], "hidden: no blur asked for"


@needs_gtk
def test_broadway_the_island_never_takes_focus_and_its_buttons_call_its_intents(broadway):
    r = once(broadway, SCRIPT)
    assert r["focusable"] == [False, False, False, False]
    assert r["stop"] == ["stop"]
    assert [(label, focusable) for label, _, focusable in r["card buttons"]] == [("No", False), ("Yes", False)]
    assert [sensitive for _, sensitive, _ in r["card buttons"]] == [False, False], "Yes/No wake after 0.4 s"
    assert r["card buttons later"] == [True, True]
    assert r["answered"] == [True]


@needs_gtk
def test_broadway_the_words_being_said_change_in_place_with_no_fade_and_the_latest_stay_in_sight(broadway):
    r = once(broadway, SCRIPT)
    same, text, ellipsize, face, markup = r["listening"]
    assert face == "listening" and same, "a new word swaps no face: a fade per word flickers"
    assert text.endswith("tomorrow morning") and text.startswith("…")
    assert ellipsize == "start", "what does not fit is cut from the oldest words"
    assert '<span foreground="#0a2472">weather</span>' in markup, "what to search for, in the accent"


@needs_gtk
def test_broadway_long_text_never_widens_the_capsule_the_card_grows_up_and_a_stop_is_red_glass_and_held(broadway):
    r = once(broadway, SCRIPT)
    assert r["long"]["drawn"][2:] == [528, 48] and r["long width"] <= 528
    assert r["card"]["face"] == "asking" and r["card"]["drawn"][2:] == [624, 144]
    assert r["card bottom"] == r["pill bottom"] and r["card"]["drawn"][1] < r["acting"]["drawn"][1], "grown upward"
    assert r["done"]["face"] == "done"
    assert r["stopped"]["face"] == "stopped", "the runner's late Thinking and Idle do not take the stop away"
    red, green, blue, alpha = r["stopped rgba"]
    assert red > 230 and red - green > 18 and red - blue > 18 and alpha > 200, ("soft red glass", r["stopped rgba"])


HOSTILE = SCRIPT.replace("ui.layer_shell = LayerShell", "ui.layer_shell = LayerShell\n"
                         "_hostile = Gtk.CssProvider()\n"
                         f"_hostile.load_from_string({PAINTED!r})\n"
                         "Gtk.StyleContext.add_provider_for_display(__import__('gi.repository.Gdk', fromlist=['Gdk']).Display.get_default(), _hostile, Gtk.STYLE_PROVIDER_PRIORITY_USER)")


@needs_gtk
def test_broadway_the_island_keeps_its_size_and_colours_under_a_hostile_gtk_css(broadway):
    r = once(broadway, HOSTILE)
    assert r["acting"]["drawn"][2:] == [528, 48]
    assert min(r["pill rgba"][:3]) >= 225 and r["outside rgba"][3] == 0
    assert r["long width"] <= 528


REPLY = ("The three biggest videos are holiday-2025.mp4 at 4.2 GB, trip.mkv at 3.1 GB and wedding-raw.mov at 2.8 GB. "
         "I moved all three to Videos.")
HINDI = ("डाउनलोड फ़ोल्डर की तीन सबसे बड़ी वीडियो फ़ाइलें वीडियो फ़ोल्डर में चली गई हैं। सबसे नई फ़ाइल एक घंटा बारह "
         "मिनट लंबी है और उसमें उपशीर्षक नहीं हैं।")
QUESTION = "Send this email to Asha, Jev and the whole design team with the March report and the screenshots attached?"

LONG = APP + PREFIX + textwrap.dedent(f"""
    from do_it import news
    from do_it.island import Dismiss

    def tell(*items):
        for n in items:
            app.tell(n)
        app._drain()
        pump(0.4)

    def controllers(widget, kind):
        found = widget.observe_controllers()
        return [found.get_item(i) for i in range(found.get_n_items()) if isinstance(found.get_item(i), kind)]

    def info():
        v, board = app.island._view, app.island.board
        wait(lambda: v.new.get_width() > 0)  # Broadway lays the new face out on a later frame
        d, r = v.drawn.rect, v.region
        layout = v.new.detail.get_layout()
        bound = board.now.bound
        return {{"face": app.island.look.face.value, "text": v.new.detail.get_label(),
                "ellipsized": layout.is_ellipsized(), "lines": layout.get_line_count(),
                "drawn": [d.x, d.y, d.w, d.h], "face size": [v.new.get_width(), v.new.get_height()],
                "needs": v.new.measure(Gtk.Orientation.VERTICAL, round(d.w))[0],
                "region": [r.x + v.origin[0], r.y + v.origin[1], r.w, r.h],
                "bound": [bound.x, bound.y, bound.w, bound.h],
                "refused low": board.refusal("mouse_down", (d.x + 30, d.y + d.h - 6)) is not None,
                "masked": [list(vars(m).values()) for m in board.masked(time.monotonic())],
                "size": list(v.size), "window": [v.window.get_width(), v.window.get_height()],
                "origin": list(v.origin)}}

    def go():
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        tell(news.Requested("x"), news.Finished("Opened Downloads."))
        out["short"] = info()
        tell(news.Requested("x"), news.Finished({REPLY!r}))
        out["long"] = info()
        tell(news.Requested("x"), news.Finished({HINDI!r}))
        out["hindi"] = info()
        tell(news.Requested("x"), news.Finished("word " * 300))
        out["capped"] = info()
        tell(news.Requested("x"), news.Failed({REPLY!r}))
        out["error"] = info()
        app.tell(news.Asking(news.Card("Send this?", 3, True, False, time.monotonic(), time.monotonic() + 30)))
        app._drain()
        pump(0.6)
        out["card"] = info()
        app.tell(news.Asking(news.Card({QUESTION!r}, 3, True, False, time.monotonic(), time.monotonic() + 30)))
        app._drain()
        pump(0.6)
        out["question"] = info()
        out["question answers"] = [b.get_label() for b in app.island._view.new.answers]
        tell(news.Asking(None), news.Requested("x"), news.Finished({REPLY!r}))
        v = app.island._view
        hover = controllers(v.canvas, Gtk.EventControllerMotion)[0]
        hover.emit("enter", 20.0, 20.0)
        model = app.island.model
        out["held"] = [model.hovered, model.ending.held is not None]
        hover.emit("leave")
        model = app.island.model
        out["left"] = [model.hovered, model.ending.held is None, model.ending.until > time.monotonic()]
        controllers(v.new, Gtk.GestureClick)[0].emit("released", 1, 40.0, 60.0)
        pump(0.4)
        out["clicked"] = app.island.look.face.value
        tell(news.Requested("x"), news.Finished("ok"))
        out["short has no click"] = len(controllers(app.island._view.new, Gtk.GestureClick))

    event_loop(go)
""")


@needs_gtk
def test_broadway_a_long_done_grows_the_island_and_shows_every_word_up_to_the_line_cap(broadway):
    from do_it.island.model import MAX_LINES
    from do_it.island.motion import CARD_H, CARD_W, LINE_H, TALL_H
    from do_it.linux.app.island import WRAP_W

    r = once(broadway, LONG)
    assert r["short"]["drawn"][2:] == [528, 48] and not r["short"]["ellipsized"], "a short Done stays the pill"
    for name in ("long", "hindi", "error"):
        f = r[name]
        assert f["face"] == ("error" if name == "error" else "done")
        assert not f["ellipsized"] and 2 <= f["lines"] < MAX_LINES, (name, f)
        assert f["text"] == " ".join((HINDI if name == "hindi" else REPLY).split()), "every word, none cut"
        assert f["drawn"][2:] == [CARD_W, TALL_H + f["lines"] * LINE_H], (name, f)
    capped = r["capped"]
    assert capped["ellipsized"] and capped["lines"] == MAX_LINES
    assert capped["drawn"][2:] == [CARD_W, TALL_H + MAX_LINES * LINE_H]
    q = r["question"]
    assert q["face"] == "asking" and not q["ellipsized"] and q["lines"] >= 2 and r["question answers"] == ["No", "Yes"]
    card = r["card"]
    assert card["drawn"][2:] == [CARD_W, CARD_H] and not card["ellipsized"] and card["lines"] == 1
    assert q["drawn"][3] == CARD_H + (q["lines"] - 1) * LINE_H
    assert q["needs"] - q["drawn"][3] <= card["needs"] - CARD_H, "each line of a question gets its own LINE_H"
    for name in ("long", "hindi", "error", "capped", "question"):
        f = r[name]
        x, y, w, h = f["drawn"]
        assert f["face size"][0] == WRAP_W, ("the words get WRAP_W", name, f)
        assert name == "question" or f["needs"] <= h, ("nothing is clipped", name, f)
        rx, ry, rw, rh = f["region"]
        assert rx <= x and ry <= y and rx + rw >= x + w and ry + rh >= y + h, "the whole expanded capsule takes input"
        assert rx + rw - x - w < 4 and ry + rh - y - h < 4, "and nothing below it does"
        assert f["refused low"], "the agent's press on the expanded capsule's bottom is refused"
        assert any(mx <= x and my <= y and mx + mw >= x + w and my + mh >= y + h for mx, my, mw, mh in f["masked"])
        assert f["window"] == f["size"] == r["short"]["size"], "the surface never resizes"
        assert y - f["origin"][1] >= 10, "the tallest capsule and its shadow fit the fixed surface"
        assert y + h == r["short"]["drawn"][1] + r["short"]["drawn"][3], "grown up from the pill's bottom edge"


@needs_gtk
def test_broadway_the_pointer_holds_an_expanded_done_and_a_click_dismisses_it(broadway):
    r = once(broadway, LONG)
    assert r["held"] == [True, True] and r["left"] == [False, True, True]
    assert r["clicked"] == "hidden"
    assert r["short has no click"] == 0, "only an expanded Done or error is clicked away"


CONTRAST = APP + PREFIX + textwrap.dedent("""
    from collections import Counter
    from functools import lru_cache
    from do_it import news
    from do_it.island import Hover
    from do_it.island.glass import DARK_BELOW, LIGHT_FROM, Wear

    @lru_cache(maxsize=None)
    def luminance(p):
        def lin(c):
            c /= 255
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * lin(p[0]) + 0.7152 * lin(p[1]) + 0.0722 * lin(p[2])

    def ratio(a, b):
        hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def node():
        # The canvas drawn now, not the last frame Broadway showed (it shows about one a second).
        snap = Gtk.Snapshot()
        app.island._view.canvas.do_snapshot(snap)
        return snap.to_node()

    class Frame:  # what the capture's feed holds: RGBX rows of the whole screen, here one grey
        def __init__(self, seq, grey, area):
            self.seq, self.width, self.height = seq, int(area.w), int(area.h)
            self.pixels = bytes((grey, grey, grey, 255)) * (self.width * self.height)

    # Each backdrop next to a threshold and at the ends, read from each glass: the glass the island picks for it.
    BACKDROPS = (0, DARK_BELOW - 1, DARK_BELOW, LIGHT_FROM - 1, LIGHT_FROM, 255)
    seq = [0]

    def picks():
        v = app.island._view
        chosen = {}
        for start in (False, True):
            for grey in BACKDROPS:
                v.wear(Wear(start), None)
                seq[0] += 1
                frame = Frame(seq[0], grey, v.screen.area)
                v.backdrop = lambda: (frame, v.screen.area)
                v.read()
                chosen[f"{grey} from {'dark' if start else 'light'}"] = v.shade.wear.dark
        v.backdrop = lambda: None
        return chosen

    def frames(n=2):
        v = app.island._view
        seen = []  # n frames, so every word is drawn as it is now
        v.canvas.add_tick_callback(lambda w, clock: seen.append(clock) or len(seen) < n)
        wait(lambda: len(seen) >= n)

    CHOSEN = {}

    def measure(state):
        # Each word's farthest pixel against the glass around it, in each glass over every backdrop it is picked for,
        # with the compositor's blur (the clearer tint) and without. A uniform backdrop is what the blur leaves. The
        # dense glass of a split screen has some of its words over each end.
        v = app.island._view
        wait(lambda: v.new is not None and v.new.get_width() > 0 and all(b.get_sensitive() for b in v.new.answers))
        for dark in (False, True):
            v.wear(Wear(dark), None)
            frames()
            labels = [l for l in walk(v.new) if isinstance(l, Gtk.Label) and l.get_mapped() and l.get_text().strip()]
            greys = sorted({int(k.split()[0]) for k, picked in CHOSEN.items() if picked == dark})
            for tint in ("blur", "solo", "dense"):
                v.blur = tint != "solo"
                v.wear(Wear(dark, tint == "dense"), None)
                drawn = node()
                for grey in (0, 255) if tint == "dense" else greys:
                    w, h = v.window.get_width(), v.window.get_height()
                    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
                    cr = cairo.Context(surface)
                    cr.set_source_rgb(grey / 255, grey / 255, grey / 255)
                    cr.paint()
                    drawn.draw(cr)
                    surface.flush()
                    data, stride = bytes(surface.get_data()), surface.get_stride()
                    key = f"{state} {tint} {'dark' if dark else 'light'} {grey}"
                    for l in labels:
                        ok, b = l.compute_bounds(v.canvas)
                        x0, y0 = int(b.get_x()), int(b.get_y())
                        x1, y1 = int(b.get_x() + b.get_width()), int(b.get_y() + b.get_height())
                        px = Counter()
                        for y in range(y0, y1):
                            row = data[y * stride + x0 * 4:y * stride + x1 * 4]
                            px.update(zip(row[2::4], row[1::4], row[0::4]))
                        bg = px.most_common(1)[0][0]  # the glass (or the chip) around the word
                        out[f"{key}: {l.get_text()[:20]}"] = round(max(ratio(p, bg) for p in px), 2)
                        blue = [p for p in px if p[2] - p[0] > 40 and p[2] > p[1]]  # the named things, in the accent
                        if blue:
                            out[f"{key}: accent"] = round(max(ratio(p, bg) for p in blue), 2)

    def go():
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        app.press = ui.Press()
        tell(news.ChecksOff(True))
        CHOSEN.update(picks())
        out["chosen"] = dict(CHOSEN)
        measure("listening")
        app.island.fold([(time.monotonic(), news.Voice(True, True, partial="search for the weather in Ahmedabad"))])
        measure("words")
        app.press = None
        tell(news.Requested("find the biggest videos"), news.Planned(("Clicked Compose", 'Typed "hello"')))
        measure("acting")
        tell(news.Thinking())
        measure("thinking")
        app.island.fold([(time.monotonic(), Hover(True))])  # the pointer holds each ending while it is read
        app.island.fold([(time.monotonic() + 60, news.Halted(True, "the Stop button"))])  # held past its 1.6 s
        measure("stopped")
        tell(news.Requested("y"))
        app.island.fold([(time.monotonic() + 60, news.Halted(False, "the mouse"))])
        measure("paused")
        tell(news.Requested("z"), news.Finished("word " * 60))
        measure("done")
        tell(news.Requested("z"), news.Failed("Konsole is protected"))
        measure("error")
        app.tell(news.Asking(news.Card("Send this email to Asha?", 3, True, False, time.monotonic(),
                                       time.monotonic() + 30)))
        app._drain()
        pump(0.8)
        measure("card")

    event_loop(go)
""")


@needs_gtk
def test_broadway_every_word_on_the_island_reads_at_aa_in_the_glass_picked_for_each_backdrop_with_and_without_blur(
        broadway):
    from do_it.island.glass import DARK_BELOW, LIGHT_FROM

    r = once(broadway, CONTRAST)
    chosen = r.pop("chosen")
    assert chosen[f"{DARK_BELOW} from light"] is False and chosen[f"{DARK_BELOW - 1} from light"] is True
    assert chosen[f"{LIGHT_FROM - 1} from dark"] is True and chosen[f"{LIGHT_FROM} from dark"] is False
    assert chosen["0 from light"] is True and chosen["255 from dark"] is False
    worst = {"light": DARK_BELOW, "dark": LIGHT_FROM - 1}  # the farthest each glass is held into the middle
    for state in ("acting", "thinking", "words", "listening", "paused", "stopped", "done", "error", "card"):
        for blur in ("blur", "solo"):
            for glass, greys in (("light", (worst["light"], LIGHT_FROM, 255)), ("dark", (0, DARK_BELOW - 1, worst["dark"]))):
                for grey in greys:
                    assert any(k.startswith(f"{state} {blur} {glass} {grey}:") for k in r), (state, blur, glass, grey)
        for glass in ("light", "dark"):
            for grey in (0, 255):
                assert any(k.startswith(f"{state} dense {glass} {grey}:") for k in r), (state, glass, grey)
    assert any(k.endswith(": accent") and " light " in k for k in r) and any(k.endswith(": accent") and " dark " in k for k in r), \
        "the named things are measured in both glasses"
    assert any("Yes" in k for k in r) and any("Checks off" in k or "checks" in k.lower() for k in r), r
    low = {k: v for k, v in r.items() if v < 4.5}
    assert not low, low


SHADE = APP + PREFIX + textwrap.dedent("""
    from gi.repository import Adw
    from do_it import news
    from do_it.island import Tick
    from do_it.island.glass import DARK_BELOW, LIGHT_FROM
    from do_it.linux.app import island as island_app

    class Frame:  # what the capture's feed holds: RGBX rows of the whole screen, here one grey, or two side by side
        def __init__(self, seq, grey, area, right=None):
            self.seq, self.width, self.height = seq, int(area.w), int(area.h)
            half = self.width // 2
            px = lambda g: bytes((g, g, g, 255))
            self.pixels = (px(grey) * half + px(grey if right is None else right) * (self.width - half)) * self.height

    def tell(*items):
        for n in items:
            app.tell(n)
        app._drain()
        pump(0.4)

    def glass():
        # Which glass it wears: what its words are painted in, and its tint in a corner with no words, over mid grey.
        v = app.island._view
        title = next(l for l in walk(v.new) if isinstance(l, Gtk.Label) and "ff-title" in l.get_css_classes())
        c = title.get_color()
        snap = Gtk.Snapshot()
        v.canvas.do_snapshot(snap)
        w, h = v.window.get_width(), v.window.get_height()
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(surface)
        cr.set_source_rgb(0.5, 0.5, 0.5)
        cr.paint()
        snap.to_node().draw(cr)
        surface.flush()
        r = v.local(v.drawn.rect)
        x, y = int(r.x + 30), int(r.y + r.h - 5)
        tint = bytes(surface.get_data())[y * surface.get_stride() + x * 4 + 1]
        return {"dark": v.window.has_css_class("dark"), "dense": v.shade.wear.dense, "words": round((c.red + c.green + c.blue) / 3, 2), "tint": tint}

    def up():
        tell(news.Requested("send hello"), news.Planned(('Clicked Compose', 'Typed "hello"')))
        wait(lambda: app.island._view.new.get_width() > 0)
        pump(0.6)

    def down():
        tell(news.Finished("ok"))
        app.island.fold([(time.monotonic() + 3600, Tick())])
        pump(2.6)  # hidden, then unmapped

    def go():
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        styles = Adw.StyleManager.get_default()
        styles.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        up()
        out["no frame, dark desktop"] = glass()
        down()
        styles.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        up()
        out["no frame, light desktop"] = glass()
        v = app.island._view
        v.blur = True  # the clear tint, as over a compositor that blurs
        area = v.screen.area
        frame = Frame(1, 30, area)
        v.backdrop = lambda: (frame, area)
        pump(1.0)
        out["dark screen"] = glass()
        frame.pixels = Frame(1, 240, area).pixels  # the same frame (seq): not read again
        pump(1.0)
        out["same frame"] = glass()
        frame = Frame(2, 240, area)
        pump(1.0)
        out["bright screen"] = glass()
        frame = Frame(3, (DARK_BELOW + LIGHT_FROM) // 2, area)
        pump(1.0)
        out["middle screen"] = glass()
        frame = Frame(4, DARK_BELOW - 1, area)
        pump(1.0)
        out["darker screen"] = glass()
        frame = Frame(5, 20, area, right=160)
        pump(2.0)
        out["split screen"] = glass()
        frame = Frame(6, 20, area)
        pump(2.0)
        out["whole again"] = glass()
        turns, wear = [], v.wear
        v.wear = lambda glass, now: (turns.append(time.monotonic()), wear(glass, now))
        for seq in range(7, 37):  # a video cutting between dark and bright ten times a second
            frame = Frame(seq, 250 if seq % 2 else 10, area)
            pump(0.1)
        v.wear = wear
        out["turns"] = [round(b - a, 2) for a, b in zip(turns, turns[1:])]
        out["hold"] = island_app.HOLD_S
        down()
        v.backdrop = lambda: None
        up()
        out["no frame again"] = glass()
        out["reading while up"] = v.reads != 0
        down()
        out["reading while hidden"] = v.reads != 0

    event_loop(go)
""")


@needs_gtk
def test_broadway_the_island_wears_dark_glass_over_a_dark_screen_and_light_over_a_bright_one(broadway):
    r = once(broadway, SHADE)
    assert r["no frame, dark desktop"]["dark"] and not r["no frame, light desktop"]["dark"], \
        "no frame: the desktop's own dark or light"
    for name in ("no frame, dark desktop", "dark screen", "same frame", "darker screen"):
        g = r[name]
        assert g["dark"] and g["words"] > 0.9 and g["tint"] < 128, ("dark glass, light words", name, g)
    for name in ("no frame, light desktop", "bright screen", "middle screen", "no frame again"):
        g = r[name]
        assert not g["dark"] and g["words"] < 0.1 and g["tint"] > 128, ("light glass, dark words", name, g)
    assert r["same frame"]["dark"], "only a new frame is read"
    assert r["split screen"]["dark"] and r["split screen"]["dense"], "a bright half under light words: denser glass"
    assert r["split screen"]["tint"] < r["whole again"]["tint"] and not r["whole again"]["dense"]
    assert all(gap >= r["hold"] - 0.05 for gap in r["turns"]), ("a video does not blink it", r["turns"])
    assert r["reading while up"] and not r["reading while hidden"], "nothing is read while it is hidden"
    assert not r["middle screen"]["dark"], "a screen between the thresholds keeps the glass it has"
