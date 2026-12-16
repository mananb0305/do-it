"""An act line that changes nothing on screen: the model is told, the batch ends, and the same line is refused for
the rest of the request. A screen the model has already seen goes as words."""
import io
import json
import time

import numpy as np
from PIL import Image
from stage import BLUE, RED, Stage
from test_reflex_session import rig, run, until

from do_it import ink
from do_it.act.mapping import Mapping
from do_it.capture.feed import Feed
from do_it.commands import parse_line
from do_it.mcp import Bridge, build
from do_it.server import effect
from do_it.types import Frame

WHITE = (255, 255, 255)


def picture(w=200, h=100):
    return np.full((h, w, 4), 255, np.uint8)


# ---------------------------------------------------------------- the detector


def test_equal_pictures_a_faint_tint_and_a_blinking_caret_are_no_change():
    a = picture()
    assert not effect.changed(a, a.copy(), effect.RAW_LEVEL)
    tint = a.copy()
    tint[20:60, 20:120, :3] -= effect.RAW_LEVEL  # under the level, however large
    assert not effect.changed(a, tint, effect.RAW_LEVEL)
    caret = a.copy()
    caret[30:44, 50, :3] = 0
    assert not effect.changed(a, caret, effect.RAW_LEVEL)


def test_a_typed_dot_and_a_ticked_box_are_changes():
    a = picture()
    a[30:44, 50, :3] = 0  # the caret before
    dot = picture()
    dot[42:44, 50:52, :3] = 0
    dot[30:44, 53, :3] = 0  # the caret moved past it
    assert effect.changed(a, dot, effect.RAW_LEVEL)
    box = a.copy()
    box[60:68, 100:108, :3] = (40, 110, 230)
    assert effect.changed(a, box, effect.RAW_LEVEL)


def test_a_change_only_where_do_it_draws_is_no_change():
    a = picture()
    b = a.copy()
    b[10:30, 140:190, :3] = (255, 194, 61)  # the name tag
    assert effect.changed(a, b, effect.RAW_LEVEL)
    assert not effect.changed(a, b, effect.RAW_LEVEL, [(136, 6, 194, 34)])
    b[80:90, 10:30, :3] = 0
    assert effect.changed(a, b, effect.RAW_LEVEL, [(136, 6, 194, 34)])


def test_screen_rectangles_become_pixel_boxes_of_the_raw_frame():
    frame = Frame(b"", 640, 400, 0.0, display=Stage().frame().display)  # 960 x 600 points
    assert effect.boxes([(150.0, 75.0, 30.0, 15.0)], frame, 640, 400) == [(100, 50, 121, 61)]
    assert effect.boxes([(-30.0, -30.0, 60.0, 60.0)], frame, 640, 400) == [(0, 0, 21, 21)]


def test_still_waits_for_a_second_look_before_saying_nothing_changed():
    with Stage([(10, 10, 20, 20, BLUE)]) as st:
        before, since = st.feed.latest(), time.monotonic()
        assert effect.still(st.feed, before, since, lambda: []) is True
        assert time.monotonic() - since >= effect.RESAMPLE_S


def test_still_says_changed_at_the_first_frame_that_differs():
    with Stage([(10, 10, 20, 20, BLUE)]) as st:
        before, since = st.feed.latest(), time.monotonic()
        st.things.append((100, 100, 20, 20, RED))
        assert effect.still(st.feed, before, since, lambda: []) is False
        assert time.monotonic() - since < 0.1


def test_still_cannot_tell_without_frames_a_live_lease_or_where_its_own_surfaces_are(monkeypatch):
    monkeypatch.setattr(effect, "GIVE_UP_S", 0.15)
    feed = Feed()
    before = feed.publish(4, 4, bytes(64), time.monotonic())
    assert effect.still(feed, before, time.monotonic(), lambda: []) is None  # a slow backend sent nothing
    with Stage() as st:
        t0 = time.monotonic()
        assert effect.still(st.feed, st.feed.latest(), t0, lambda: [], alive=lambda: False) is None
        assert time.monotonic() - t0 < 0.05
        assert effect.still(st.feed, st.feed.latest(), time.monotonic(), lambda: None) is None


def test_the_same_act_is_the_same_signature_and_some_keys_are_never_judged():
    def sig(line):
        return effect.signature(parse_line(line, width=1280, height=720))

    assert sig("click 641 409") == sig('click 643 411 "Send"')
    assert sig("click 640 410") != sig("click 660 410") != sig("click 660 410 right")
    assert sig("press ctrl+l") != sig("press ctrl+k") and sig('type "a"') != sig('type "b"')
    assert sig("scroll 10 10 0 300") != sig("scroll 10 10 0 -300")
    for line in ("wait 300", "hold shift", "drag 1 1 9 9", "move 5 5", "circle 5 5 5"):
        assert sig(line) is None, line
    judged = {line: effect.judged(parse_line(line, width=1280, height=720))
              for line in ("press f5", 'type "x"', "press ctrl+c", "press escape", "press shift", "click 5 5")}
    assert judged == {"press f5": True, 'type "x"': True, "press ctrl+c": False, "press escape": False,
                      "press shift": False, "click 5 5": True}


def jpeg(img, quality=70):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return Frame(buf.getvalue(), img.width, img.height, 0.0)


def test_a_picture_the_model_saw_is_the_same_look_and_a_ticked_box_is_not():
    img = Image.new("RGB", (320, 200), WHITE)
    img.paste((30, 110, 235), (40, 40, 140, 80))
    seen = jpeg(img)
    assert effect.same_look(seen, jpeg(img))
    faint = img.copy()
    faint.putpixel((200, 150), (250, 250, 250))
    assert effect.same_look(seen, jpeg(faint))
    ticked = img.copy()
    ticked.paste((20, 20, 20), (250, 150, 258, 158))
    assert not effect.same_look(seen, jpeg(ticked))
    assert not effect.same_look(seen, jpeg(img.resize((300, 200))))


def test_drawings_are_left_out_only_while_they_fade():
    m = Mapping(1280, 800, 0.0, 0.0, 1280.0, 800.0)
    scene = ink.Scene().apply([parse_line("circle 100 100 20", width=1280, height=800)], m, 10.0)
    (box,) = scene.fading(9.9, 10.1)
    assert box[0] <= 80 and box[2] >= 40
    assert scene.fading(12.0, 12.5) == []  # shown, still
    assert scene.fading(15.5, 16.0) != []  # fading out
    banner = scene.apply([parse_line('text "hello"', width=1280, height=800)], m, 20.0)
    assert banner.fading(19.9, 20.1) is None


# ---------------------------------------------------------------- through the session


async def act(s, *lines):
    return await s.call("act", lines=list(lines))


def keys(r):
    return [e.key for e, _ in r.hand.posted if e.kind == "key_down"]


def test_a_key_that_changes_nothing_ends_the_batch_and_is_refused_until_the_next_request():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            out = await act(s, "press f5", "press f6")
            assert out == ["press f5 (ok)", effect.no_change("press f5", ["press f6"])]
            assert "Do not repeat it" in out[1] and "Not run: press f6." in out[1] and keys(r) == ["f5"]
            out = await act(s, "press f5")
            assert len(out) == 1 and effect.REPEAT in out[0] and keys(r) == ["f5"]
            out = await act(s, "press f6")
            assert keys(r) == ["f5", "f6"] and out[1].startswith("No visible change after press f6")
            s.asked(time.monotonic())  # a new request
            await act(s, "press f5")
            assert keys(r) == ["f5", "f6", "f5"]
    run(go)


def test_a_dead_click_is_caught_the_second_time_and_refused_the_third_and_a_live_one_runs():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            await s.call("observe")
            assert await act(s, "click 600 50") == ["click 600 50 (ok)"]  # the pointer moved: not judged
            out = await act(s, "click 600 50")
            assert out[-1] == effect.no_change("click 600 50", [])
            out = await act(s, "click 601 51")  # the same place on the coarse grid
            assert effect.REPEAT in out[0] and r.hand.count("mouse_down") == 2
            assert await act(s, "click 300 300") == ["click 300 300 (ok)"]  # another place is another act
            assert await act(s, "click 70 70") == ["click 70 70 (ok)"] and r.hits == 1
    run(go)


def test_a_batch_whose_lines_change_the_screen_runs_to_the_end_with_nothing_said():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            post = r.hand.post

            def shows(e):  # each key and each typed letter shows on the stage
                post(e)
                if e.kind in ("key_down", "unicode"):
                    r.things.append((40 * len(r.things), 300, 20, 20, RED))

            r.hand.post = shows
            await s.call("observe")
            assert await act(s, "press f5", 'type "a"', "press f6") == ["press f5 (ok)", 'type "a" (ok)', "press f6 (ok)"]
    run(go)


def test_a_change_only_in_the_tag_by_the_pointer_is_no_change():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            s.island.place("tag", (600.0, 300.0, 150.0, 60.0))  # screen points; the stage draws at 1.5 to one
            r.hand.on_key = lambda key: r.things.append((420, 210, 60, 20, RED))
            await s.call("observe")
            out = await act(s, "press f5")
            assert out[-1].startswith("No visible change after press f5")
    run(go)


def test_the_reaction_still_counts_a_change_seen_while_the_line_was_watched():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            r.hand.on_key = lambda key: r.things.append((300, 300, 20, 20, RED))
            await s.call("observe")
            await act(s, "press f5")
            seen = await s.call("observe", settle=True)
            assert seen["reaction"]["first_change_ms"] is not None
    run(go)


def test_an_unchanged_screen_goes_as_words_once_the_model_has_seen_it(monkeypatch):
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            first = await s.call("observe")
            assert first["jpeg"] and "screen" not in first
            again = await s.call("observe")
            assert again["jpeg"] is None and again["screen"] == effect.UNCHANGED and again["seq"]
            m = build(Bridge(session=s))
            monkeypatch.setattr("do_it.mcp.socket_path", lambda _: "unused")
            content = await m.call_tool("do_it_observe", {})
            content = content[0] if isinstance(content, tuple) else content
            assert [c.type for c in content] == ["text", "text"] and content[1].text == effect.UNCHANGED
            assert "jpeg" not in json.loads(content[0].text)
            seq = s.ring.seq
            r.things.append((300, 300, 40, 40, RED))
            await until(lambda: s.ring.seq > seq, "the change never reached the ring")
            assert (await s.call("observe"))["jpeg"]
            assert (await s.call("observe"))["jpeg"] is None
            s.asked(time.monotonic())
            assert (await s.call("observe"))["jpeg"], "a new request starts with a picture"
    run(go)


def test_a_still_screen_is_sent_once():
    async def go():
        async with rig(app=True) as (r, s):
            s.asked(time.monotonic())
            looks = [await s.call("observe") for _ in range(4)]
            sent = sum(len(o["jpeg"] or o["screen"]) for o in looks)
            whole = 4 * len(looks[0]["jpeg"])
            assert sent < whole / 3
    run(go)
