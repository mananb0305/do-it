"""A model's click whose target changed between the model's look and the batch's first act is not sent: the batch
ends and the model is told in one line to look again. What the batch's own acts change goes as planned, and so do a
tint, a caret, Do It's own surfaces and standing orders."""
import io
import statistics
import time
from types import SimpleNamespace

from PIL import Image, ImageDraw
from stage import BLUE, RED
from test_reflex_session import rig, run, until
from test_server import linux_only

from do_it.capture.feed import Feed
from do_it.clock import SessionClock
from do_it.server import aim
from do_it.types import DisplayGeometry, Frame

pytestmark = linux_only

BOX = (40, 40, 60, 60, BLUE)  # the rig's target; frame pixels, drawn at 1.5 screen points to one
SAID = "The target at 70,70 changed before the click; look again."


async def looked(r, s):
    s.asked(time.monotonic())
    await s.call("observe")


async def shown(r, s, things):
    """The stage now draws `things`, and the feed has a frame of it."""
    seq = r.feed.seq
    r.things = things
    await until(lambda: r.feed.seq > seq + 1, "no frame of the change")


def test_a_target_that_shifted_since_the_look_is_not_clicked_and_the_model_is_told_once():
    async def go():
        async with rig(app=True) as (r, s):
            await looked(r, s)
            seq = s.ring.seq
            await shown(r, s, [(40, 80, 60, 60, BLUE)])  # a banner loaded above it: the page moved down
            out = await s.call("act", lines=["click 70 70", "press f5"])
            assert out == [f"{SAID} Not run: click 70 70; press f5."]
            assert r.hand.posted == []
            assert s.ring.seq > seq, "the next look shows the change"
            assert (await s.call("observe"))["jpeg"]
    run(go)


def test_a_shift_before_any_act_of_the_batch_stops_its_click_after_an_act_that_changed_the_screen():
    async def go():
        async with rig(app=True) as (r, s):
            r.hand.on_key = lambda key: r.things.append((300, 300, 20, 20, RED))
            await looked(r, s)
            await shown(r, s, [(40, 80, 60, 60, BLUE)])
            out = await s.call("act", lines=["press f5", "click 70 70"])
            assert out == ["press f5 (ok)", f"{SAID} Not run: click 70 70."]
            assert r.hand.count("mouse_down") == 0
    run(go)


def test_a_menu_the_batch_opened_is_clicked_as_planned():
    async def go():
        async with rig(app=True) as (r, s):
            menu = (40, 110, 120, 80, RED)  # opens under the button, over where the item was planned

            def opened(x, y):
                r.things.append(menu)
                r.show()  # the next frame shows it

            r.hand.on_click = opened
            await looked(r, s)
            out = await s.call("act", lines=["click 70 70", "click 100 150"])
            assert out == ["click 70 70 (ok)", "click 100 150 (ok)"]
            assert r.hand.count("mouse_down") == 2
    run(go)


def test_a_shift_after_the_batch_began_is_taken_as_its_own_doing():
    async def go():
        async with rig(app=True) as (r, s):
            r.hand.on_key = lambda key: r.things.__setitem__(0, (40, 80, 60, 60, BLUE))
            await looked(r, s)
            out = await s.call("act", lines=["press f5", "click 70 70"])
            assert out == ["press f5 (ok)", "click 70 70 (ok)"] and r.hand.count("mouse_down") == 1
    run(go)


def test_an_unchanged_target_is_clicked():
    async def go():
        async with rig(app=True) as (r, s):
            await looked(r, s)
            await shown(r, s, [BOX, (400, 300, 80, 40, RED)])  # a change elsewhere on the page
            assert await s.call("act", lines=["click 70 70"]) == ["click 70 70 (ok)"]
            assert r.hits == 1
    run(go)


def test_an_animating_preview_under_the_target_does_not_block_a_click():
    import threading

    async def go():
        async with rig(app=True) as (r, s):
            await looked(r, s)
            stop = threading.Event()
            shades = ((40, 120, 220), (220, 80, 60), (60, 200, 90), (200, 180, 40))

            def play():
                i = 0
                while not stop.is_set():
                    r.things = [(40, 40, 60, 60, shades[i % len(shades)])]
                    r.show()
                    i += 1
                    stop.wait(0.015)

            player = threading.Thread(target=play, daemon=True)
            player.start()
            try:
                await until(lambda: r.feed.seq >= 5, "not enough frames")
                assert await s.call("act", lines=["click 70 70 right"]) == ["click 70 70 right (ok)"]
                assert r.hits == 1
            finally:
                stop.set()
                player.join(2)
    run(go)


def test_a_hover_tint_and_a_blinking_caret_are_not_a_move():
    async def go():
        async with rig(app=True) as (r, s):
            await looked(r, s)
            tint = tuple(c + 20 for c in BLUE)
            await shown(r, s, [(*BOX[:4], tint), (62, 64, 2, 12, (0, 0, 0))])
            assert await s.call("act", lines=["click 70 70"]) == ["click 70 70 (ok)"]
            assert r.hits == 1
    run(go)


def test_do_its_own_surface_over_the_target_is_left_out():
    async def go():
        async with rig(app=True) as (r, s):
            await looked(r, s)
            await shown(r, s, [BOX, (61, 61, 25, 25, RED)])  # drawn where the tag is about to be placed
            out = await s.call("act", lines=["click 70 70"])
            assert out == [f"{SAID} Not run: click 70 70."], "not ours: a change"
            s.island.place("tag", (90.0, 90.0, 40.0, 40.0))  # screen points round it
            assert await s.call("act", lines=["click 70 70"]) == ["click 70 70 (ok)"]
            assert r.hits == 1
    run(go)


def test_a_standing_order_clicks_a_moving_target_unchecked(monkeypatch):
    checked = []
    monkeypatch.setattr(aim.Aim, "changed", lambda self, *a: checked.append(a) or True)

    async def go():
        async with rig() as (r, s):
            await s.call("observe")
            await s.call("act", lines=["reflex click like 70 70 fastest 3 times for 10s"])
            await until(lambda: not s.ordering(), "still running", timeout=8)
            assert r.hits == 3 and checked == []  # each hit moves the target; the order follows it
    run(go)


# ---------------------------------------------------------------- the cost


def realistic():
    """A 1280 x 800 page of text, as the capture encodes it, and its raw feed frame."""
    im = Image.new("RGB", (1280, 800), (245, 245, 247))
    d = ImageDraw.Draw(im)
    for i in range(300):
        d.text(((i * 97) % 1200, (i * 53) % 780), f"Item {i} of the list", fill=(20, 20, 20))
    d.rounded_rectangle((600, 384, 680, 416), 6, fill=BLUE)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    return im, buf.getvalue()


def test_a_check_with_a_fresh_feed_frame_costs_a_few_milliseconds():
    im, jpeg = realistic()
    display = DisplayGeometry(0, 0.0, 0.0, 1920.0, 1200.0, 1.0)
    clock, feed = SessionClock(), Feed()
    capture = SimpleNamespace(feed=feed, display=display, backend=SimpleNamespace(feed=feed),
                              snap=lambda: (_ for _ in ()).throw(AssertionError("no new capture")))
    s = SimpleNamespace(capture=capture, clock=clock, ours=lambda since: [], pointer_box=lambda: (960.0, 600.0, 40.0, 48.0))
    raw = im.convert("RGBX").tobytes()
    cmd = SimpleNamespace(verb="click", args={"x": 640, "y": 400})
    first, again = [], []
    for _ in range(30):
        frame = Frame(jpeg, 1280, 800, clock.now(), display=display)  # a new look: decoded once
        a = aim.Aim()
        for times in (first, again, again, again):
            feed.publish(1280, 800, raw, time.monotonic())
            t = time.perf_counter()
            assert not a.changed(s, cmd, frame)
            times.append((time.perf_counter() - t) * 1000)
    print(f"\nfirst click of a look {statistics.median(first):.2f} ms, later clicks {statistics.median(again):.3f} ms")
    assert statistics.median(first) < 15 and statistics.median(again) < 2  # loose: the suite may share the CPU
