"""The phone's name above the mirror, on a Broadway display with a layer-shell that only writes down what it is told."""
import textwrap

from test_ink_gtk import broadway, needs_gtk  # noqa: F401

SCRIPT = textwrap.dedent("""
    import json, time
    import cairo
    from gi.repository import GLib
    from do_it.linux.app import ink as app_ink  # first: layer-shell before GTK
    from do_it.linux.app import phone_name
    from do_it.linux.app.island import DARK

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
        now = None
        def label(self): return self.now
        rects = []
        def placed(self, rect): self.rects.append(rect)

    src, ls = Source(), LayerShell()
    worn = [phone_name.LIGHT]
    layer = phone_name.PhoneNameLayer(ls, lambda: src, lambda: worn[0])
    ctx = GLib.MainContext.default()
    out = {}

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while ctx.iteration(False):
                pass
            time.sleep(0.005)

    def margins():
        return {c[1]: c[2] for c in ls.calls if c[0] == "set_margin"}

    s = layer.surfaces[0]
    ax, ay, aw, ah = s.area
    out["namespace"] = [c[1] for c in ls.calls if c[0] == "set_namespace"][0]
    out["keyboard"] = [c[1] for c in ls.calls if c[0] == "set_keyboard_mode"][0]
    pump(0.4)
    out["start"] = s.get_mapped()
    src.now = ("Galaxy S26 Ultra", (ax + aw - 357.0, ay + 38.0, 349.0, 28.0))
    pump(0.6)
    out["shown"], out["targetable"] = s.get_mapped(), s.get_can_target()
    m = margins()
    out["margins"] = [m["left"], m["top"]]
    out["want"] = [round(aw - 357.0), 38]
    out["canvas"] = [s.canvas.get_content_width(), s.canvas.get_content_height()]
    out["placed"] = list(src.rects[-1])
    src.now = ("Galaxy S26 Ultra", (ax + 100.0, ay + 300.0, 349.0, 28.0))
    pump(0.6)
    m = margins()
    out["moved"] = [m["left"], m["top"]]
    light = s.glass
    worn[0] = DARK
    pump(0.6)
    out["glass"] = [light is phone_name.LIGHT, s.glass is DARK]
    src.now = None
    pump(0.6)
    out["gone"], out["gone_placed"] = s.get_mapped(), src.rects[-1]

    img = cairo.ImageSurface(cairo.FORMAT_ARGB32, 349, 28)
    phone_name.draw(cairo.Context(img), "Galaxy S26 Ultra", 349, 28)
    px = lambda x, y: img.get_data()[(y * img.get_stride() + x * 4) + 3]
    out["corner"], out["middle"], out["side"] = px(0, 0), px(174, 14), px(2, 14)
    def grey(glass):  # the pill's glass beside its words
        img = cairo.ImageSurface(cairo.FORMAT_ARGB32, 349, 28)
        phone_name.draw(cairo.Context(img), "Galaxy S26 Ultra", 349, 28, glass)
        left = round((349 - phone_name.pill_width("Galaxy S26 Ultra", 349)) / 2)
        return img.get_data()[14 * img.get_stride() + (left + 6) * 4]
    out["greys"] = [grey(phone_name.LIGHT), grey(DARK)]
    out["pill"] = phone_name.pill_width("Galaxy S26 Ultra", 349)
    out["long"] = phone_name.pill_width("A phone with a very long name indeed, longer than the mirror", 349)
    print(json.dumps(out))
""")


@needs_gtk
def test_broadway_the_phones_name_is_a_small_pill_above_the_mirror_that_follows_it_and_takes_no_input(broadway):
    r = broadway(SCRIPT)
    assert r["namespace"].startswith("do-it") and r["keyboard"] == "none"
    assert r["start"] is False, "nothing shows with no mirror"
    assert r["shown"] is True and r["targetable"] is False
    assert r["margins"] == r["want"] and r["canvas"] == [349, 28], "the band above the mirror, no bigger"
    assert r["placed"][2:] == [349.0, 28.0], "it says where it is, so a check of the screen leaves it out"
    assert r["moved"] == [100, 300], "it follows the mirror"
    assert r["glass"] == [True, True] and r["greys"][0] > 200 and r["greys"][1] < 60, "it wears the island's glass"
    assert r["gone"] is False and r["gone_placed"] is None
    assert r["corner"] == 0 and r["middle"] > 200, "a rounded pill in the middle of the band"
    assert r["side"] == 0 and r["pill"] < 349, "as wide as the name, not the mirror"
    assert r["long"] <= 349, "a long name is cut to the mirror's width"
