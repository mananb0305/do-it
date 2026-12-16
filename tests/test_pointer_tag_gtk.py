"""The tag's surfaces, on a Broadway display with a layer-shell that only writes down what it is told."""
import textwrap

from test_ink_gtk import broadway, needs_gtk  # noqa: F401

SCRIPT = textwrap.dedent("""
    import json, time
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink  # first: layer-shell before GTK
    from do_it.linux.app.tag import TagLayer
    from do_it.ink import tag, render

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

    class Source:
        pos = (200.0, 150.0)
        halted = False
        n = None
        def at(self): return self.pos
        def stopped(self): return self.halted
        def count(self): return self.n
        watch = None
        def watched(self): return self.watch
        g = None
        pointed_at = None
        pressed = None
        def glide(self): return self.g
        def pointed(self): return self.pointed_at
        def press(self): return self.pressed
        rects = []
        def placed(self, rect): self.rects.append(rect)
        island = None
        def avoid(self): return self.island

    t = [100.0]
    src = Source()
    ls = LayerShell()
    layer = TagLayer(ls, lambda: src, clock=lambda: t[0])
    ctx = GLib.MainContext.default()
    out = {}

    def pump(seconds=0.15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while ctx.iteration(False):
                pass
            time.sleep(0.005)

    def margins():
        return {c[1]: c[2] for c in ls.calls if c[0] == "set_margin"}

    s = layer.surfaces[0]
    out["area"] = list(s.area)
    out["start"] = s.get_mapped()
    out["targetable"] = s.get_can_target()
    layer.show("Clicking Send")
    pump()
    out["shown"] = s.get_mapped()
    m = margins()
    out["margins"] = [m["left"], m["top"]]
    out["canvas"] = [s.canvas.get_content_width(), s.canvas.get_content_height()]
    out["size"] = list(render.tag_size("Clicking Send"))

    src.pos = (s.area[2] - 3.0, s.area[3] - 3.0)
    layer.name.born = t[0] - 5   # past its entrance
    for i in range(40):
        t[0] += 0.016
        pump(0.02)
    m = margins()
    out["corner_margins"] = [m["left"], m["top"]]
    out["corner_pointer"] = list(src.pos)

    src.halted = True
    pump(0.15)
    out["stopped"] = [layer.name.kind, layer.name.label]
    src.halted = False
    t[0] += tag.HOLD_STOPPED_S + 0.5
    pump(0.15)
    out["after_stop"] = s.get_mapped()

    layer.show("Clicking by itself", "order")
    src.n = 342
    pump(0.15)
    out["order_canvas"] = list(s.canvas.get_content_width() for _ in [0])
    out["order_text"] = tag.label_text(layer.name.label, src.n)
    layer.hide()
    t[0] += 1
    pump(0.15)
    out["hidden"] = s.get_mapped()
    out["polling"] = bool(layer._poll)

    off = TagLayer(None, lambda: src)
    off.show("Clicking")
    out["off"] = len(off.surfaces)
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_the_tag_is_one_small_surface_that_follows_the_pointer_and_takes_no_input(broadway):
    r = broadway(SCRIPT)
    assert r["start"] is False and r["targetable"] is False
    assert r["shown"] is True
    from do_it.ink import tag
    pad = 8
    assert r["margins"] == [round(200 + tag.DX) - pad, round(150 + tag.DY) - pad]
    w, h = r["size"]
    assert r["canvas"] == [int(w) + 2 * pad, int(h) + 2 * pad], "as big as the words, not as big as the monitor"
    assert r["canvas"][0] < 400 and r["canvas"][1] < 80
    area_w, area_h = r["area"][2], r["area"][3]
    x, y = r["corner_margins"]
    assert x + r["canvas"][0] <= area_w and y + r["canvas"][1] <= area_h, "in the corner it stays on the screen"
    assert x < r["corner_pointer"][0] and y < r["corner_pointer"][1], "and goes to the other side of the pointer"
    assert r["stopped"] == ["stopped", "Stopped. It is yours."]
    assert r["after_stop"] is False, "the stopped tag goes after its moment"
    assert r["order_text"] == "Clicking by itself · 342"
    assert r["hidden"] is False and r["polling"] is False, "nothing watches while no tag shows"
    assert r["off"] == 0


ORDER = SCRIPT.split("    s = layer.surfaces[0]")[0] + textwrap.dedent("""
    s = layer.surfaces[0]
    aw, ah = s.area[2], s.area[3]
    pad = render.TAG_SHADOW
    layer.show("Clicking by itself", "order")
    src.n = 12
    layer.name.born = t[0] - 5

    def rect():
        m = margins()
        return [m["left"] + pad, m["top"] + pad, s.canvas.get_content_width() - 2 * pad,
                s.canvas.get_content_height() - 2 * pad]

    regions = {
        "middle": (aw / 2 - 150, ah / 2 - 150, 300, 300),
        "touching the top": (aw / 2 - 300, 0, 600, 200),
        "a column": (aw / 2 - 40, 0, 80, ah),
        "a strip across": (0, ah / 2 - 30, aw, 60),
        "bottom right corner": (aw - 150, ah - 150, 150, 150),
        "all of it": (0, 0, aw, ah),
    }
    seen = {}
    for name, (x, y, w, h) in regions.items():
        src.watch = tag.Watch((x, y, w, h))
        spots = [(x + fx * (w - 1), y + fy * (h - 1)) for fx in (0, 0.5, 1) for fy in (0, 0.5, 1)]
        rows = []
        for px, py in spots:
            src.pos = (px, py)
            pump(0.12)
            rows.append([s.get_mapped(), rect()])
        seen[name] = [[x, y, w, h], rows]
    out["seen"] = seen
    out["area"] = [aw, ah]
    src.watch = None
    src.pos = (300.0, 200.0)
    pump(0.4)
    out["free again"] = [s.get_mapped(), rect()]

    from types import SimpleNamespace as NS
    from do_it.linux.app.tag import HostSource
    m = NS(origin_x=100.0, origin_y=50.0, width_pt=2000.0, height_pt=1000.0, shot_w=1000, shot_h=500)
    def host(order, ended=None):
        reflex = None if order is None else NS(order=order, mapping=m, ended=ended, actions=3)
        return HostSource(NS(reflex=reflex, port=NS(at=None, glide=None, pointed_mono=None, press=None)))
    out["host"] = [host(None).watched(), host(NS(within=(10, 20, 30, 40))).watched().region,
                   host(NS(within=None)).watched().region, host(NS(within=(1, 2, 3, 4)), "over").watched()]
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_while_an_order_watches_a_region_the_tag_never_touches_it_wherever_the_pointer_is(broadway):
    from do_it.ink import tag
    r = broadway(ORDER)
    aw, ah = r["area"]
    for name, (region, rows) in r["seen"].items():
        assert len(rows) == 9
        for mapped, (x, y, w, h) in rows:
            if name == "all of it":
                assert mapped is False, "no side has room: no tag, the pill carries the count"
                continue
            assert mapped is True, name
            rx, ry, rw, rh = region
            apart = (x + w + tag.DOCK_GAP - 1 <= rx or rx + rw + tag.DOCK_GAP - 1 <= x
                     or y + h + tag.DOCK_GAP - 1 <= ry or ry + rh + tag.DOCK_GAP - 1 <= y)
            assert apart, (name, region, (x, y, w, h))
            assert 0 <= x and 0 <= y and x + w <= aw and y + h <= ah, (name, "on the screen")
    mapped, (x, y, w, h) = r["free again"]
    assert mapped is True and (x, y) == (round(300 + tag.DX), round(200 + tag.DY)), "when the order ends it is back by the pointer"
    assert r["host"] == [None, [120.0, 90.0, 60.0, 80.0], None, None], \
        "the watched box is in screen pixels (the frame's scale and origin), and only while the order runs"


CURSOR = SCRIPT.split("    s = layer.surfaces[0]")[0] + textwrap.dedent("""
    from do_it.act.glide import Glide, IDLE_S
    from do_it.ink import cursor
    s = layer.surfaces[0]
    out["hidden_at_first"] = s.get_mapped()
    src.g = Glide.to((100.0, 100.0), (600.0, 300.0), t[0])
    layer.aimed()  # the port's wake, as from its own thread
    pump(0.05)
    out["shown"] = s.get_mapped()
    out["ticking"] = bool(layer._tick)
    path = []
    for i in range(12):
        t[0] += src.g.dur_s / 10
        pump(0.02)
        m = margins()
        path.append([m["left"], m["top"], s.canvas.get_content_width(), s.canvas.get_content_height()])
    out["path"] = path
    out["arrived"] = list(src.rects[-1])
    out["reach"] = cursor.REACH
    src.pressed = (t[0], (600.0, 300.0))
    pump(0.05)
    out["press_ticks"] = bool(layer._tick)
    layer.show("Clicking Send")
    layer.name.born = t[0] - 5
    pump(0.1)
    out["with_tag"] = list(src.rects[-1])
    out["tag_size"] = list(render.tag_size("Clicking Send"))
    layer.hide()
    t[0] += IDLE_S + 1.0
    pump(0.2)
    out["faded"] = s.get_mapped()
    out["last_rect"] = src.rects[-1]
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_do_its_cursor_glides_on_the_tags_surface_wakes_on_its_own_and_fades_when_idle(broadway):
    r = broadway(CURSOR)
    reach = r["reach"]
    assert r["hidden_at_first"] is False and r["shown"] is True and r["ticking"] is True, \
        "the port's wake brings it up and it ticks on the frame clock while it glides"
    xs = [x for x, _, _, _ in r["path"]]
    assert xs == sorted(xs) and xs[0] < xs[-1], "it moves on, never back"
    assert all(w == h == 2 * reach for _, _, w, h in r["path"]), "as big as the arrow and its ripple, no more"
    assert r["arrived"] == [600 - reach, 300 - reach, 2 * reach, 2 * reach], "its rect is reported for the checks"
    assert r["press_ticks"] is True, "a press ripples"
    x, y, w, h = r["with_tag"]
    from do_it.ink import tag
    tw, th = r["tag_size"]
    assert x == 600 - reach and y == 300 - reach, "one surface: the cursor and the tag beside it"
    assert x + w >= 600 + tag.DX + tw and y + h >= 300 + tag.DY + th
    assert r["faded"] is False and r["last_rect"] is None, "idle, it fades and says it is gone"
