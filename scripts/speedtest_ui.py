"""The window of click_grid.py and dots_grid.py: the the speed test window (its name is APP_NAME and "speed test").

A header bar with a Grid | Dots switch, live stats above the board, and a result card with "Run again" when the
60 s are up. The games (Grid, Dots: the lit cell or dot, the seed, the hit test, the scoring, the timer rule, the
log records) are the fixtures' own, unchanged; this file only shows them and clicks go straight to them. Where the
board sits in the window is logged (grid_origin_window, rect_window, rect_screen), because it moved when the
window grew a header bar.

Switching the tab, and "Run again", start that fixture fresh with a new log. The switch is locked while a run is
going. A run that nobody started (no hit yet) is replaced without a word.

The screen holds still between clicks, as the runbook in click_grid.py asks: the stats change on a click. --demo is
for a recording and is never a measured run: the countdown ticks once a second and the lit square fades in over
FADE_S. Neither changes lit_mono, which is taken as before, or the hit area.
"""
import argparse
import json
import math
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from do_it.linux.app.state import APP_NAME  # noqa: E402
from do_it.linux.gpu import use_display_gpu  # noqa: E402

use_display_gpu()
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, GLib, Graphene, Gtk  # noqa: E402

NAME = f"{APP_NAME} speed test"
FADE_S = 0.07
CARD_FADE_MS = 160

CSS = """
window.speedtest { background-color: #101216; }
window.speedtest headerbar { background-color: #181a20; box-shadow: none; border-bottom: 1px solid alpha(white, .06); }
.speedtest .app-name { font-weight: 700; }
.speedtest .stat-value { font-size: 24px; font-weight: 700; font-feature-settings: "tnum"; }
.speedtest .stat-caption { font-size: 12px; color: alpha(white, .55); }
.speedtest .state { font-size: 15px; color: alpha(white, .7); }
.speedtest .board { border-radius: 16px; background-color: #212430; }
.speedtest .scrim { background-color: alpha(#0b0c10, .72); }
.speedtest .result { background-color: #1b1e27; border-radius: 18px; border: 1px solid alpha(white, .09);
  box-shadow: 0 16px 48px alpha(black, .5); padding: 28px 40px 30px 40px; }
.speedtest .result-title { font-size: 22px; font-weight: 700; }
"""


@dataclass
class Spec:
    key: str
    tab: str
    noun: str
    title: str  # the window's title, as it was before the tabs
    log_prefix: str
    make: object
    size: tuple


def specs():
    import click_grid
    import dots_grid

    return {s.key: s for s in (
        Spec("grid", "Grid", "square", "Click the lit square", "clickgrid", click_grid.Grid,
             (click_grid.WIDTH, click_grid.HEIGHT)),
        Spec("dots", "Dots", "dot", "Click the lit dot", "dotsgrid", dots_grid.Dots,
             (dots_grid.WIDTH, dots_grid.HEIGHT)))}


def default_log(spec):
    bench = Path.home() / ".do-it" / "bench"
    bench.mkdir(parents=True, exist_ok=True)
    bench.chmod(0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path, n = bench / f"{spec.log_prefix}-{stamp}.jsonl", 1
    while path.exists():
        n += 1
        path = bench / f"{spec.log_prefix}-{stamp}-{n}.jsonl"
    return path


class Run:
    """One run of one fixture: its game, its log file, and where its board is."""

    def __init__(self, spec, seed, seconds, log):
        self.spec, self.seed, self.log = spec, seed, log
        self.game = spec.make(seed, seconds)
        self.out = open(log, "a")
        self.written = 0
        self.origin = {"window": None, "screen": None}
        self.shown_light = -1  # the light whose fade-in began
        self.fade_since = 0.0
        self.ticking = False

    @property
    def running(self):
        return self.game.start is not None and not self.game.finished


class Stat:
    def __init__(self, caption):
        self.value = Gtk.Label(xalign=0, label="-")
        self.value.add_css_class("stat-value")
        self.caption = Gtk.Label(xalign=0, label=caption)
        self.caption.add_css_class("stat-caption")
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.box.append(self.value)
        self.box.append(self.caption)

    def set(self, text):
        self.value.set_text(text)


class Page:
    """One tab: the board, and the result card that covers it when the run is over."""

    def __init__(self, spec):
        self.spec = spec
        w, h = spec.size
        self.area = Gtk.DrawingArea(content_width=w, content_height=h)
        self.area.set_size_request(w, h)
        self.result = {name: Stat(name) for name in ("Hits", "Misses", "Per minute", "Median reaction", "p90 reaction")}
        self.again = Gtk.Button(label="Run again", halign=Gtk.Align.CENTER, margin_top=22)
        self.again.add_css_class("suggested-action")
        self.again.add_css_class("pill")
        title = Gtk.Label(label="Time is up")
        title.add_css_class("result-title")
        numbers = Gtk.Box(spacing=36, margin_top=18, halign=Gtk.Align.CENTER)
        for stat in self.result.values():
            numbers.append(stat.box)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        card.add_css_class("result")
        for child in (title, numbers, self.again):
            card.append(child)
        scrim = Gtk.Box(halign=Gtk.Align.FILL, valign=Gtk.Align.FILL)
        scrim.add_css_class("scrim")
        scrim.append(card)
        card.set_hexpand(True)
        self.card = Gtk.Revealer(child=scrim, transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                 transition_duration=CARD_FADE_MS)
        self.overlay = Gtk.Overlay(child=self.area, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, hexpand=True,
                                   vexpand=True)
        self.overlay.add_css_class("board")
        self.overlay.set_overflow(Gtk.Overflow.HIDDEN)
        self.overlay.add_overlay(self.card)
        self.run = None


class SpeedTest:
    def __init__(self, start, seed=1, seconds=60.0, log=None, demo=False):
        Adw.init()
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        self.seed, self.seconds, self.demo, self.first_log = seed, seconds, demo, log
        self.loop = GLib.MainLoop()
        self.specs = specs()
        self.pages = {key: Page(spec) for key, spec in self.specs.items()}
        self.page = self.pages[start]

        self.win = Adw.Window(title=self.page.spec.title, resizable=False)
        self.win.add_css_class("speedtest")
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(self.win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.tabs = Adw.ToggleGroup()
        for spec in self.specs.values():
            self.tabs.add(Adw.Toggle(name=spec.key, label=spec.tab))
        self.tabs.set_active_name(start)
        self.tabs.connect("notify::active-name", self.switched)
        name = Gtk.Label(label=NAME)
        name.add_css_class("app-name")
        header = Adw.HeaderBar(title_widget=self.tabs)
        header.pack_start(name)

        self.state = Gtk.Label(xalign=0, hexpand=True)
        self.state.add_css_class("state")
        self.stats = {n: Stat(n) for n in ("Time left", "Hits", "Misses", "Per minute", "Median reaction")}
        strip = Gtk.Box(spacing=40)
        strip.append(self.state)
        for stat in self.stats.values():
            strip.append(stat.box)

        w, h = (max(s.size[i] for s in self.specs.values()) for i in (0, 1))
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE)
        for key, page in self.pages.items():
            slot = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            slot.set_size_request(w, h)
            slot.append(page.overlay)
            self.stack.add_named(slot, key)
            page.area.set_draw_func(lambda _a, cr, _w, _h, page=page: self.draw(page, cr))
            click = Gtk.GestureClick()
            click.connect("released", lambda _g, _n, x, y, page=page: self.released(page, x, y))
            page.area.add_controller(click)
            page.again.connect("clicked", lambda _b, page=page: self.new_run(page))
        self.stack.set_visible_child_name(start)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_start=24, margin_end=24,
                       margin_top=18, margin_bottom=24)
        body.append(strip)
        body.append(self.stack)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        self.win.set_content(view)
        self.win.connect("close-request", self.close)
        self.new_run(self.page)

    # ---- runs
    def new_run(self, page):
        """A fresh game and a fresh log for this tab; the first draw lights the starter square."""
        if page.run is not None:
            page.run.out.close()
        spec = page.spec
        log, self.first_log = self.first_log or default_log(spec), None
        print(f"log: {log}", flush=True)
        page.run = Run(spec, self.seed, self.seconds, log)
        page.card.set_reveal_child(False)
        page.card.set_can_target(False)  # a hidden card must not take the board's clicks
        self.win.set_title(spec.title)
        self.show()
        page.area.queue_draw()

    def switched(self, group, _param):
        key = group.get_active_name()
        if key == self.page.spec.key:
            return
        if self.page.run.running:  # the switch is locked while a run goes; this only guards a call that is not a click
            group.set_active_name(self.page.spec.key)
            return
        self.page = self.pages[key]
        self.stack.set_visible_child_name(key)
        self.new_run(self.page)

    # ---- the log
    def flush(self, run):
        for rec in run.game.records[run.written:]:
            if "rect" in rec:
                x, y, w, h = rec["rect"]
                for key, o in (("rect_window", run.origin["window"]), ("rect_screen", run.origin["screen"])):
                    rec[key] = [o[0] + x, o[1] + y, w, h] if o else None
            run.out.write(json.dumps(rec) + "\n")
        run.written = len(run.game.records)
        run.out.flush()

    def locate(self, page, hypr):
        o = page.run.origin["window"]
        page.run.origin["screen"] = [hypr["at"][0] + o[0], hypr["at"][1] + o[1]] if hypr and o else None

    def header(self, page):
        from click_grid import hyprland_window

        run, win, area = page.run, self.win, page.area
        surface, display = win.get_surface(), win.get_display()
        _, p = area.compute_point(win, Graphene.Point().init(0, 0))
        run.origin["window"] = [p.x, p.y]
        wayland = "Wayland" in type(display).__name__
        hypr = hyprland_window() if wayland else None
        self.locate(page, hypr)
        utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if run.spec.key == "dots":
            import dots_grid

            return {"kind": "header", "fixture": "dots_grid", "version": 1,
                    "geometry": {"dots": dots_grid.COUNT, "radius_px": dots_grid.RADIUS,
                                 "grid_px": [dots_grid.WIDTH, dots_grid.HEIGHT]},
                    "seed": run.seed, "seconds": run.game.seconds, "utc": utc, "demo": self.demo,
                    "gdk": {"display": type(display).__name__, "scale": surface.get_scale()},
                    "area_px": [area.get_width(), area.get_height()], "window_screen": hypr,
                    "grid_origin_window": run.origin["window"], "grid_origin_screen": run.origin["screen"]}
        import click_grid as cg

        monitor = display.get_monitor_at_surface(surface)
        g = monitor.get_geometry()
        return {
            "kind": "header", "fixture": "click_grid", "version": 1,
            "geometry": {"cols": cg.COLS, "rows": cg.ROWS, "cell_px": cg.CELL, "grid_px": [cg.WIDTH, cg.HEIGHT]},
            "seed": run.seed, "seconds": run.game.seconds, "utc": utc, "demo": self.demo,
            "clock": "time.monotonic() seconds (CLOCK_MONOTONIC)",
            "gdk": {"display": type(display).__name__, "surface_px": [surface.get_width(), surface.get_height()],
                    "scale": surface.get_scale(), "surface_transform": list(win.get_surface_transform()),
                    "monitor": {"geometry": [g.x, g.y, g.width, g.height], "scale": monitor.get_scale()}},
            "area_px": [area.get_width(), area.get_height()],
            "grid_origin_window": run.origin["window"],
            # Hyprland's `at` is the window's top-left, which GTK's window coordinates start from.
            "window_screen": hypr,
            "grid_origin_screen": run.origin["screen"],
        }

    def window_record(self, page, run):
        from click_grid import hyprland_window

        hypr = hyprland_window() if "Wayland" in type(self.win.get_display()).__name__ else None
        self.locate(page, hypr)
        run.game.records.append({"kind": "window", "mono": time.monotonic(), "window_screen": hypr,
                                 "grid_origin_screen": run.origin["screen"]})
        self.flush(run)
        return False

    # ---- drawing
    def draw(self, page, cr):
        run = page.run
        game = run.game
        if game.n < 0:
            run.out.write(json.dumps(self.header(page)) + "\n")
            game.begin(time.monotonic())
            self.flush(run)
        game.paint(cr, self.fade(page))

    def fade(self, page):
        """1 outside --demo. In it, how far the lit shape is into its fade-in (drawing only: lit_mono is not touched)."""
        run = page.run
        if not self.demo or run.game.lit is None:
            return 1.0
        if run.shown_light != run.game.n:
            run.shown_light, run.fade_since = run.game.n, time.monotonic()
        p = min(1.0, (time.monotonic() - run.fade_since) / FADE_S)
        if p < 1 and not run.ticking:
            run.ticking = True
            page.area.add_tick_callback(lambda *_: self.fading(page, run))
        return 1 - (1 - p) ** 3

    def fading(self, page, run):
        page.area.queue_draw()
        if time.monotonic() - run.fade_since >= FADE_S:
            run.ticking = False
            return False
        return True

    # ---- clicks and the clock
    def released(self, page, x, y):
        run, game = page.run, page.run.game
        started = game.start is not None
        game.click(x, y, time.monotonic())
        due = getattr(game, "due", None)
        if due is not None:
            GLib.timeout_add(max(0, math.ceil((due - time.monotonic()) * 1000)), lambda: self.relight(page, run))
        page.area.queue_draw()
        self.show()
        self.flush(run)
        if not started and game.start is not None:
            GLib.timeout_add(int(game.seconds * 1000), lambda: self.end(page, run))
            if self.demo:
                GLib.timeout_add(1000, lambda: self.count(run))
            # After the paint: the first scored light must not wait on an IPC call.
            GLib.idle_add(lambda: self.window_record(page, run))

    def relight(self, page, run):
        if run.game.tick(time.monotonic()):
            page.area.queue_draw()
            self.flush(run)
        return False

    def count(self, run):
        if run.game.finished:
            return False
        self.show()
        return True

    def end(self, page, run):
        run.game.finish(run.game.end)
        summary = run.game.records[-1]
        page.area.queue_draw()
        self.flush(run)
        print(json.dumps(summary), flush=True)
        if run is page.run:
            self.show()
        return False

    def close(self, _win):
        for page in self.pages.values():
            run = page.run
            if run and run.game.start is not None:
                run.game.finish(time.monotonic())
                self.flush(run)
            if run:
                run.out.close()
        self.loop.quit()
        return False

    # ---- the stats
    def show(self):
        page = self.page
        run = page.run
        game = run.game
        noun = page.spec.noun
        now = time.monotonic()
        if game.finished:
            s = game.records[-1]
        else:
            s = game.summary(now)
        r = s["reaction_ms"]
        ms = lambda v: "-" if v is None else f"{v:.0f} ms"  # noqa: E731
        started = game.start is not None
        left = game.seconds if not started else max(0.0, game.end - now) if not game.finished else 0.0
        self.state.set_text(f"Click the lit {noun} to start" if not started else "Done" if game.finished else "Running")
        self.stats["Time left"].set(f"{math.ceil(left):g} s")
        self.stats["Hits"].set(str(s["hits"]))
        self.stats["Misses"].set(str(s["misses"]))
        self.stats["Per minute"].set(f"{s['clicks_per_min']:.0f}" if s["hits"] else "-")
        self.stats["Median reaction"].set(ms(r["median"]))
        self.tabs.set_sensitive(not run.running)
        if game.finished:
            page.result["Hits"].set(str(s["hits"]))
            page.result["Misses"].set(str(s["misses"]))
            page.result["Per minute"].set(f"{s['clicks_per_min']:.0f}")
            page.result["Median reaction"].set(ms(r["median"]))
            page.result["p90 reaction"].set(ms(r["p90"]))
            page.card.set_reveal_child(True)
            page.card.set_can_target(True)

    def present(self):
        self.win.present()

    def run(self):
        self.present()
        self.loop.run()


def main(start, argv=None):
    other = "dots_grid.py" if start == "grid" else "click_grid.py"
    p = argparse.ArgumentParser(description=f"The {NAME}: times a computer-use agent (see the runbook in "
                                            f"click_grid.py). The Grid | Dots switch is {other}'s window too.")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--seconds", type=float, default=60.0)
    p.add_argument("--log", type=Path, help="the log of the first run; later runs get a new one in ~/.do-it/bench")
    p.add_argument("--demo", action="store_true",
                   help="for a recording, never a measured run: a ticking countdown and a 70 ms fade-in")
    args = p.parse_args(argv)
    SpeedTest(start, args.seed, args.seconds, args.log, args.demo).run()
