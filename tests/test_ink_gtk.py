"""Nothing here opens a window on the real display: the smoke run gets its own Broadway display and no
Wayland, X11 or Hyprland variables."""
import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAYER_LIB = Path("/usr/lib/libgtk4-layer-shell.so.0")

try:
    from do_it.linux.app import ink as app_ink
except (ImportError, ValueError):
    app_ink = None
needs_gtk = pytest.mark.skipif(app_ink is None, reason="PyGObject with GTK4 is not installed")


class LayerShell:
    class Layer:
        OVERLAY = "overlay"

    class Edge:
        TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"

    class KeyboardMode:
        NONE = "none"

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda window, *args: self.calls.append((name, *args))


@needs_gtk
def test_the_layer_is_overlay_full_monitor_over_bars_and_never_takes_the_keyboard():
    ls = LayerShell()
    app_ink.make_layer("win", "monitor", ls)
    assert ("init_for_window",) == ls.calls[0]
    assert {c for c in ls.calls[1:]} == {
        ("set_namespace", "do-it-ink"), ("set_layer", "overlay"), ("set_monitor", "monitor"),
        ("set_anchor", "top", True), ("set_anchor", "bottom", True), ("set_anchor", "left", True),
        ("set_anchor", "right", True), ("set_exclusive_zone", -1), ("set_keyboard_mode", "none"),
    }


def _clean_env(**extra):
    keep = {k: os.environ[k] for k in ("PATH", "LANG") if k in os.environ}
    return {**keep, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT / 'scripts'}", **extra}


@needs_gtk
@pytest.mark.skipif(not LAYER_LIB.exists(), reason="gtk4-layer-shell is not installed")
def test_the_app_loads_layer_shell_before_gtk_resolves_its_wayland_calls(tmp_path):
    out = subprocess.run(
        [sys.executable, "-c", "import do_it.linux.app.ui"],
        env=_clean_env(HOME=str(tmp_path), LD_BIND_NOW="1", LD_DEBUG="bindings"),
        capture_output=True, text=True, timeout=60,
    )
    binds = [ln for ln in out.stderr.splitlines() if "libgtk-4.so" in ln and "`wl_proxy_marshal_flags'" in ln]
    assert binds and all("libgtk4-layer-shell" in ln for ln in binds), binds or out.stderr[-2000:]


SMOKE = textwrap.dedent("""
    import json, time
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink
    from do_it import ink
    from do_it.act.mapping import Mapping
    from do_it.commands import parse_all

    drawn = []
    real = app_ink.render.draw
    app_ink.render.draw = lambda cr, scene, views, now, area: (drawn.append(len(scene.items)),
                                                                real(cr, scene, views, now, area))

    class LayerShell:
        class Layer:
            OVERLAY = "overlay"
        class Edge:
            TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"
        class KeyboardMode:
            NONE = "none"
        def __getattr__(self, name):
            return lambda window, *args: None

    off = app_ink.InkLayer(None)
    layer = app_ink.InkLayer(LayerShell())
    owner = ink.Ink(layer)
    m = Mapping(800, 600, 0, 0, 800, 600)
    owner.apply(parse_all('color red\\ncircle 100 100 20\\npoint 300 200 "Aesha"\\ntext "Hello"\\n'), m)
    end = time.monotonic() + 5
    ctx = GLib.MainContext.default()
    while time.monotonic() < end and not drawn:
        ctx.iteration(False)
        time.sleep(0.005)
    s = layer.surfaces[0]
    print(json.dumps({
        "off": [off.mode, len(off.surfaces)], "mode": layer.mode, "surfaces": len(layer.surfaces),
        "mapped": s.get_mapped(), "drawn": max(drawn or [0]), "area": s.area,
    }))
""")


def _claim_display():
    """A display number and the lock that keeps it: no other test run holds the same one, and the lock goes when its
    file is closed or this process dies. Looking for a free port is not enough: runs at once all find the same one,
    and the server that loses the bind exits after it has printed its socket."""
    for n in range(37, 60):
        lock = open(Path(tempfile.gettempdir()) / f"do-it-test-broadway-{n}.lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            continue
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 8080 + n)) != 0:
                return n, lock
        lock.close()
    pytest.skip("no free Broadway display")


def test_two_runs_at_once_never_claim_the_same_broadway_display():
    n1, first = _claim_display()
    try:
        n2, second = _claim_display()
        second.close()
        assert n2 != n1
    finally:
        first.close()


@pytest.fixture
def broadway(tmp_path):
    """Runs a script on its own Broadway display; returns its last stdout line as JSON. It draws with cairo:
    gtk4-broadwayd 4.24 aborts on some of the nodes GTK's Broadway renderer sends it (decode_nodes)."""
    if shutil.which("gtk4-broadwayd") is None:
        pytest.skip("gtk4-broadwayd is not installed")
    n, lock = _claim_display()
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    env = _clean_env(HOME=str(tmp_path), XDG_RUNTIME_DIR=str(runtime), GDK_BACKEND="broadway", GSK_RENDERER="cairo",
                     BROADWAY_DISPLAY=f":{n}", XDG_CONFIG_HOME=str(tmp_path / "config"))
    server = subprocess.Popen(["gtk4-broadwayd", "--address", "127.0.0.1", f":{n}"], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 5
    while not list(runtime.glob("broadway*.socket")) and time.monotonic() < deadline:
        time.sleep(0.05)

    def run(script):
        out = subprocess.run([sys.executable, "-c", script, str(tmp_path)], env=env, capture_output=True, text=True,
                             timeout=60)
        assert out.returncode == 0, out.stderr[-3000:]
        return json.loads(out.stdout.strip().splitlines()[-1])

    yield run
    server.terminate()
    server.wait(5)
    lock.close()


@needs_gtk
def test_broadway_smoke_builds_the_ink_and_draws_the_scene(broadway):
    r = broadway(SMOKE)
    assert r["off"] == ["off", 0], "no layer-shell: no ink rather than a window that takes focus or clicks"
    assert r["mode"] == "layer-shell" and r["surfaces"] >= 1 and r["mapped"]
    assert r["drawn"] == 3, "the circle, the label and the text reached the surface"
    assert r["area"][2] > 0


FRAMES = textwrap.dedent("""
    import json, time
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink
    from do_it import ink
    from do_it.act.mapping import Mapping
    from do_it.commands import parse_all

    class LayerShell:
        class Layer:
            OVERLAY = "overlay"
        class Edge:
            TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"
        class KeyboardMode:
            NONE = "none"
        def __getattr__(self, name):
            return lambda window, *args: None

    t = [0.0]
    layer = app_ink.InkLayer(LayerShell(), clock=lambda: t[0])
    owner = ink.Ink(layer, clock=lambda: t[0])
    ctx = GLib.MainContext.default()

    def pump(until, seconds=3.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not until():
            ctx.iteration(False)
            time.sleep(0.002)
        return {"ticking": layer.ticking, "wake_at": layer.wake_at}

    m = Mapping(800, 600, 0, 0, 800, 600)
    out = {}
    owner.apply(parse_all("circle 100 100 20\\n"), m)
    out["fading in"] = pump(lambda: layer.ticking)
    t[0] = 5.0
    out["still"] = pump(lambda: not layer.ticking)
    t[0] = 6.0 - 0.8 + 0.1
    out["fading out"] = pump(lambda: layer.ticking)
    t[0] = 8.0
    owner.clear()
    out["nothing"] = pump(lambda: not layer.ticking)
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_frames_run_only_while_something_moves(broadway):
    r = broadway(FRAMES)
    assert r["fading in"] == {"ticking": True, "wake_at": None}
    assert r["still"] == {"ticking": False, "wake_at": 6.0 - 0.8}, "no frames; one wake for the fade-out"
    assert r["fading out"]["ticking"] is True
    assert r["nothing"] == {"ticking": False, "wake_at": None}


LAYER_SHELL = textwrap.dedent("""
    class LayerShell:
        class Layer:
            OVERLAY = "overlay"
        class Edge:
            TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"
        class KeyboardMode:
            NONE = "none"
        def __getattr__(self, name):
            return lambda window, *args: None
""")

THEMED = LAYER_SHELL + textwrap.dedent("""
    import json, sys, time
    from pathlib import Path
    from ink_demo import alpha_at
    from gi.repository import GLib, Gtk
    from do_it import news
    from do_it.linux.app import ui
    from do_it.act.mapping import Mapping
    from do_it.commands import parse_all

    ui.layer_shell = LayerShell
    app = ui.DoItApp(make_tray=None, path=Path(sys.argv[1]) / "app.json")
    out = {}

    def start():
        global ink, panel, pill
        app.tell(news.Requested("search"))
        app.tell(news.Planned(("Clicked Search",)))
        app._drain()
        ink, panel, pill = (Gtk.WidgetPaintable.new(w) for w in (app.ink.canvas.surfaces[0], app.panel, app.island.window))
        app.panel.queue_draw()
        out["mapped while idle"] = any(s.get_mapped() for s in app.ink.canvas.surfaces)
        app.ink.apply(parse_all("circle 100 100 40\\n"), Mapping(800, 600, 0, 0, 800, 600))
        GLib.timeout_add(50, look, time.monotonic() + 5)

    def look(deadline):
        w, h = pill.get_intrinsic_width(), pill.get_intrinsic_height()
        v = app.island._view
        middle = v.local(v.drawn.rect) if v.drawn else None
        x, y = w // 2, int(middle.y + middle.h / 2) if middle else 0
        drawn = (alpha_at(ink, 140, 100) or 0) > 200 and alpha_at(panel, 20, 20) and middle and (alpha_at(pill, x, y) or 0) > 200
        if not drawn and time.monotonic() < deadline:
            return GLib.SOURCE_CONTINUE
        out["pill corners"] = [alpha_at(pill, x, y) for x, y in ((1, 1), (w - 2, 1), (1, h - 2), (w - 2, h - 2))]
        out["pill"] = alpha_at(pill, x, y)
        w, h = ink.get_intrinsic_width(), ink.get_intrinsic_height()
        out["empty"] = [alpha_at(ink, x, y) for x, y in ((1, 1), (w - 2, 1), (1, h - 2), (w - 2, h - 2))]
        out["ring"] = alpha_at(ink, 140, 100)
        out["panel"] = alpha_at(panel, 20, 20)
        app.quit()

    app.connect("activate", lambda a: GLib.timeout_add(300, start))
    app.run([])
    print(json.dumps(out))
""")


themes = pytest.mark.parametrize("theme", [
    "window { background: @window_bg_color; }",
    "* { background: linear-gradient(red, red); box-shadow: inset 0 0 0 999px blue; border: 9px solid lime; "
    "outline: 9px solid lime; outline-offset: -9px; }",
], ids=["window colour", "everything painted"])


def _users_gtk_css(tmp_path, theme):
    css = tmp_path / "config" / "gtk-4.0" / "gtk.css"
    css.parent.mkdir(parents=True)
    css.write_text(theme)


@needs_gtk
@themes
def test_broadway_the_desktop_shows_around_the_island_whatever_the_users_gtk_css(broadway, tmp_path, theme):
    _users_gtk_css(tmp_path, theme)
    r = broadway(THEMED)
    assert r["pill corners"] == [0, 0, 0, 0]
    assert r["pill"] > 200, "the island's capsule itself is drawn"
    assert r["panel"] == 255, "the app's own window keeps the user's theme"


@needs_gtk
@themes
def test_broadway_the_desktop_shows_through_the_ink_whatever_the_users_gtk_css(broadway, tmp_path, theme):
    _users_gtk_css(tmp_path, theme)
    r = broadway(THEMED)
    assert r["empty"] == [0, 0, 0, 0]
    assert r["ring"] > 200, "the circle is drawn"
    assert r["panel"] == 255, "the app's own window keeps the user's theme"


@needs_gtk
def test_broadway_an_idle_app_has_no_ink_window(broadway):
    assert broadway(THEMED)["mapped while idle"] is False


LIFE = LAYER_SHELL + textwrap.dedent("""
    import json, time
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink
    from do_it import ink
    from do_it.act.mapping import Mapping
    from do_it.commands import parse_all

    t = [0.0]
    layer = app_ink.InkLayer(LayerShell(), clock=lambda: t[0])
    owner = ink.Ink(layer, clock=lambda: t[0])
    window = layer.surfaces[0]
    ctx = GLib.MainContext.default()
    out = {}

    def see(wanted, what):
        end = time.monotonic() + 3
        while time.monotonic() < end and window.get_mapped() != wanted:
            ctx.iteration(False)
            time.sleep(0.002)
        out[what] = window.get_mapped()

    def draw(text):
        owner.apply(parse_all(text), Mapping(800, 600, 0, 0, 800, 600))

    see(False, "start")
    draw("circle 100 100 20\\n")
    see(True, "a circle")
    t[0] = 5.5
    see(True, "fading out")
    t[0] = ink.SHAPE_TTL_S + 0.1
    see(False, "it ran out")
    draw('text "Hello"\\n')
    see(True, "text")
    owner.clear()
    see(False, "cleared")
    owner.show_bubble(ink.Bubble((10, 10, 20, 20), "Send", t[0] + 5, 5))
    see(True, "a bubble")
    owner.show_bubble(None)
    see(False, "no bubble")
    owner.show_pointer((50, 50))
    see(True, "the pointer")
    owner.show_pointer(None)
    see(False, "no pointer")
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_the_ink_window_is_there_only_while_something_is_drawn(broadway):
    assert broadway(LIFE) == {
        "start": False, "a circle": True, "fading out": True, "it ran out": False, "text": True,
        "cleared": False, "a bubble": True, "no bubble": False, "the pointer": True, "no pointer": False,
    }


DEMO = LAYER_SHELL + textwrap.dedent("""
    import contextlib, io, json
    import ink_demo
    from gi.repository import Gdk, Gtk

    def painted_ink(ls):
        css = Gtk.CssProvider()
        css.load_from_string("window { background: @window_bg_color; }")
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, 2 ** 31)
        return InkLayer(ls)

    InkLayer, ink_demo.InkLayer, ink_demo.layer_shell = ink_demo.InkLayer, painted_ink, LayerShell
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        code = ink_demo.main()
    print(json.dumps([code, said.getvalue().splitlines()[1:]]))
""")


@needs_gtk
def test_broadway_the_demo_stops_at_once_when_the_ink_hides_the_desktop(broadway):
    """The colour is libadwaita's, so this also fails when the demo is not the kind of application the app is."""
    assert broadway(DEMO) == [1, ["FAIL: the ink's empty corner has opacity 255 of 255"]]


SIZE = LAYER_SHELL + textwrap.dedent("""
    import json, time
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink
    from do_it import ink
    from do_it.act.mapping import Mapping
    from do_it.commands import parse_all

    layer = app_ink.InkLayer(LayerShell())
    owner = ink.Ink(layer)
    window = layer.surfaces[0]
    ctx = GLib.MainContext.default()
    sizes = []

    def wait(done):
        end = time.monotonic() + 5
        while time.monotonic() < end and not done():
            ctx.iteration(False)
            time.sleep(0.002)

    def draw():
        owner.apply(parse_all('text "Hello"\\n'), Mapping(800, 600, 0, 0, 800, 600))
        wait(window.get_mapped)

    def layout():
        sizes.clear()
        window.queue_resize()
        wait(lambda: sizes)
        return sizes[-1] if sizes else None

    draw()
    surface = window.get_surface()
    surface.connect("layout", lambda _s, w, h: sizes.append([w, h]))
    configure = surface.connect("compute-size", lambda _s, size: size.set_size(*map(int, window.area[2:])))
    out = {"monitor": window.area[2:], "configured": layout()}
    surface.disconnect(configure)
    out["next layout"] = layout()
    owner.clear()
    wait(lambda: not window.get_mapped())
    out["hidden"] = not window.get_mapped()
    draw()
    out["shown again"] = layout()
    out["same surface"] = window.get_surface() == surface
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_the_ink_keeps_the_size_the_compositor_gave_it(broadway):
    """A compositor sends a layer surface its size once. GTK 4.24 keeps it for the layouts after that only for a
    resizable window (should_remember_size, gtk/gtkwindow.c); another goes back to its natural size."""
    r = broadway(SIZE)
    assert r["configured"] == r["monitor"] != [200, 200]
    assert r["next layout"] == r["monitor"]


@needs_gtk
def test_broadway_hiding_the_ink_keeps_its_size_and_its_surface(broadway):
    """The empty input region is set once, on the surface, so a new surface would take every click."""
    r = broadway(SIZE)
    assert r["hidden"] and r["shown again"] == r["monitor"] and r["same surface"]


ISLAND = textwrap.dedent("""
    import json, sys
    from pathlib import Path
    from gi.repository import GLib
    from do_it import news
    from do_it.island import Button
    from do_it.linux.app import ui

    app = ui.DoItApp(make_tray=None, path=Path(sys.argv[1]) / "app.json")
    out = {}

    def go():
        for name, items in (("Acting", (news.Requested("search"), news.Planned(("Clicked Search",)))),
                            ("Done", (news.Finished("Opened Downloads"),))):
            for n in items:
                app.tell(n)
            app._drain()
            shown = app.island.look
            out[name] = [shown.face.value, shown.title, shown.detail, Button.STOP in shown.buttons]
        out["island window"] = app.island.window is None
        out["ink"] = [app.ink.canvas.mode, len(app.ink.canvas.surfaces)]
        out["answers go to the app"] = app.ink.canvas.on_answer == app.answered
        app.quit()

    app.connect("activate", lambda a: GLib.timeout_add(200, go))
    app.run([])
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_smoke_the_island_follows_the_news_with_a_stop_while_working(broadway):
    r = broadway(ISLAND)
    assert r["Acting"] == ["acting", "Clicking Search", "", True]
    assert r["Done"] == ["done", "Done", "Opened Downloads", False]
    assert r["island window"], "Broadway has no layer-shell: the app opens no island window"
    assert r["ink"] == ["off", 0], "Broadway has no layer-shell: the app opens no ink window"
    assert r["answers go to the app"]


ANSWER = LAYER_SHELL + textwrap.dedent("""
    import json, time
    import cairo
    from gi.repository import Gdk, GLib, Gtk
    from do_it.linux.app import ink as app_ink
    from do_it import ink
    from do_it.ink import render

    regions = []
    real = Gdk.Surface.set_input_region

    def spy(surface, region):
        regions.append(sorted((r.x, r.y, r.width, r.height) for r in map(region.get_rectangle, range(region.num_rectangles()))))
        real(surface, region)

    Gdk.Surface.set_input_region = spy

    answers = []
    layer = app_ink.InkLayer(LayerShell())
    layer.on_answer = lambda ticket, yes: answers.append((ticket, yes))
    questions = []
    layer.on_question = lambda card: questions.append(card.text if card else None)
    since = []
    layer.stops = lambda: 41
    layer.on_question = lambda card, ask=layer.on_question: (ask(card), since.append(layer.shown_since))
    owner = ink.Ink(layer)
    window = layer.surfaces[0]
    ctx = GLib.MainContext.default()
    out = {"answers": layer.answers}

    def settle(done):
        end = time.monotonic() + 3
        while time.monotonic() < end and not done():
            ctx.iteration(False)
            time.sleep(0.002)

    def click(x, y):
        gesture = next(c for c in window.canvas.observe_controllers() if isinstance(c, Gtk.GestureClick))
        gesture.emit("released", 1, x, y)

    ox, oy = window.area[:2]
    bubble = ink.Bubble((100.0 + ox, 100.0 + oy, 80.0, 30.0), "Send this?", time.monotonic() + 30, 30, 7, True)
    owner.show_bubble(bubble)
    settle(lambda: window.buttons)
    lay = render.bubble_layout(bubble, window.area)
    yes, no = window.buttons[True], window.buttons[False]
    out["buttons are the layout"] = [list(yes), list(no)] == [[lay.yes[0] - ox, lay.yes[1] - oy, lay.yes[2], lay.yes[3]],
                                                             [lay.no[0] - ox, lay.no[1] - oy, lay.no[2], lay.no[3]]]
    settle(lambda: window.get_surface() and regions and len(regions[-1]) == 2)
    out["region while asking"] = len(regions[-1])
    out["region is the two buttons"] = regions[-1] == sorted((round(b[0]), round(b[1]), round(b[2]), round(b[3]))
                                                              for b in (yes, no))
    click(100 + 40, 100 + 15)
    click(yes[0] + 5, yes[1] + 5)
    out["answers in the first 400 ms"] = list(answers)
    settle(lambda: time.monotonic() > bubble.deadline - bubble.total_s + ink.ANSWER_AFTER_S)
    click(yes[0] + 5, yes[1] + 5)
    click(no[0] + 5, no[1] + 5)
    out["answers"] = answers

    owner.show_bubble(None)
    settle(lambda: not window.buttons)
    settle(lambda: len(regions[-1]) == 0)
    out["buttons after"] = len(window.buttons)
    out["region after"] = len(regions[-1])
    click(yes[0] + 5, yes[1] + 5)
    out["answers after"] = len(answers)

    owner.show_bubble(ink.Bubble((100.0 + ox, 100.0 + oy, 80.0, 30.0), "Send this?", time.monotonic() + 3, 3, 8, False))
    settle(lambda: window.get_mapped())
    out["test mode buttons"] = len(window.buttons)
    out["test mode region"] = len(regions[-1])
    out["off"] = app_ink.InkLayer(None).answers
    out["questions"] = questions
    out["stops counted when the card was made"] = since
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_only_the_buttons_of_a_question_take_clicks(broadway):
    r = broadway(ANSWER)
    assert r["answers in the first 400 ms"] == [], "a click meant for the last question cannot answer this one"
    assert r["answers"] == [[7, True], [7, False]], "a click beside the buttons answers nothing"
    assert r["buttons are the layout"] and r["region is the two buttons"] and r["region while asking"] == 2
    assert r["buttons after"] == 0 and r["region after"] == 0 and r["answers after"] == 2
    assert r["test mode buttons"] == 0 and r["test mode region"] == 0, "no accept route in test mode"
    assert "Send this?" in r["questions"] and None in r["questions"], "the app is told when a card goes up and comes down"
    assert set(r["stops counted when the card was made"]) == {41}, "a stop between the card and its delivery is known"


REBUILD = LAYER_SHELL + textwrap.dedent("""
    import json, time
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink
    from do_it import ink

    layer = app_ink.InkLayer(LayerShell())
    owner = ink.Ink(layer)
    ctx = GLib.MainContext.default()

    def settle(done, seconds=3):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not done():
            ctx.iteration(False)
            time.sleep(0.002)

    ox, oy = layer.surfaces[0].area[:2]
    owner.show_bubble(ink.Bubble((100.0 + ox, 100.0 + oy, 80.0, 30.0), "Send this?", time.monotonic() + 30, 30, 7, True))
    settle(lambda: layer.surfaces[0].buttons)
    before = len(layer.surfaces[0].buttons)
    layer.rebuild()
    settle(lambda: layer.surfaces[0].buttons)
    print(json.dumps({"before": before, "after": len(layer.surfaces[0].buttons), "up": layer.views.bubble is not None}))
""")


@needs_gtk
def test_broadway_a_monitor_plugged_in_or_out_keeps_the_buttons_of_the_question_that_is_up(broadway):
    assert broadway(REBUILD) == {"before": 2, "after": 2, "up": True}
