import threading
import time

import pytest
from stage import BLUE, GREY, RED, STEP_S, Stage, wait_for

from do_it.control import Asked, Cause, Interrupt, Phase, Release, Source
from do_it.reflex import TUNING

PLACES = [(40, 40), (300, 60), (520, 300), (80, 280), (400, 200)]


def square(i, color=BLUE):
    return (*PLACES[i % len(PLACES)], 60, 60, color)


def mole(stage, dark_s=0.0):
    state = {"i": 0, "hits": 0, "misses": 0}

    def click(x, y):
        hit = stage.things and all(a <= v < a + 60 for v, a in zip((x, y), stage.things[0]))
        if not hit:
            state["misses"] += 1
            return
        state["hits"] += 1
        state["i"] += 1
        stage.things = [] if dark_s else [square(state["i"])]
        if dark_s:
            threading.Timer(dark_s, lambda: setattr(stage, "things", [square(state["i"])])).start()

    stage.hand.on_click = click
    stage.things = [square(0)]
    return state


def test_it_clicks_each_new_thing_like_the_example_and_never_misses():
    with Stage(late_s=0.01) as s:
        state = mole(s)
        s.start("reflex click like 70 70 fastest for 2s")
        assert s.running.wait(4)
        r = s.running.report()
        assert r["ended"] == "the time is up" and state["misses"] == 0
        assert r["actions"] == state["hits"] == len(s.hand.clicks) > 10


def test_a_target_is_clicked_once_however_many_late_frames_still_show_it():
    with Stage([square(0)], late_s=0.015) as s:
        s.hand.on_click = lambda x, y: threading.Timer(0.3, lambda: setattr(s, "things", [square(1)])).start()
        s.start("reflex click like 70 70 fastest for 0.6s")
        assert s.running.wait(2)
        assert [int(x) for x, _ in s.hand.clicks] == [70, 330]


def test_a_frame_captured_before_the_last_click_starts_nothing():
    with Stage([square(0)], frames=False) as s:
        s.start("reflex click like 70 70 fastest for 5s")
        s.show()
        wait_for(lambda: s.hand.clicks, "never clicked")
        wait_for(lambda: s.hand.count("mouse_up") == 1, "never let go")
        s.things = [square(1)]
        s.show(captured=s.port.last_post_mono - 0.001)
        time.sleep(0.1)
        assert len(s.hand.clicks) == 1
        s.show()
        wait_for(lambda: len(s.hand.clicks) == 2, "the new target was not clicked")


def test_several_at_once_are_each_clicked_once():
    with Stage([square(i) for i in range(5)] + [(200, 350, 60, 40, RED), (500, 20, 60, 60, GREY)]) as s:
        s.start("reflex click like 70 70 fastest for 0.8s")
        assert s.running.wait(2)
        assert sorted(int(x) for x, _ in s.hand.clicks) == sorted(x + 30 for x, _ in PLACES)


def test_a_thing_that_never_goes_away_is_never_clicked_twice():
    with Stage([square(0)]) as s:
        s.start(f"reflex click like 70 70 fastest for {TUNING.retry_s + 0.6:.1f}s")
        assert s.running.wait(4)
        assert len(s.hand.clicks) == 1


def test_where_clicks_do_make_things_go_one_still_there_much_later_is_tried_again():
    """A lost click, or a target that came back in the same place between two frames."""
    with Stage([square(0)]) as s:
        clicks = []

        def click(x, y):
            clicks.append(time.monotonic())
            if len(clicks) == 1:
                s.things = [square(1)]
            elif len(clicks) == 3:
                s.things = []

        s.hand.on_click = click
        s.start("reflex click like 70 70 fastest for 2s")
        assert s.running.wait(4)
        assert len(clicks) == 3 and clicks[2] - clicks[1] >= TUNING.retry_s


def test_a_target_that_leaves_while_the_pointer_travels_is_not_clicked():
    with Stage([square(0)]) as s:
        s.hand.on_click = lambda x, y: setattr(s, "things", [square(1)])
        s.start("reflex click like 70 70 for 1s")
        wait_for(lambda: len(s.hand.clicks) == 1, "no first click")
        wait_for(lambda: s.port.glide.b[0] > 400, "no glide to the second target")
        s.things = []
        assert s.running.wait(3)
        assert len(s.hand.clicks) == 1


def test_the_drawn_cursor_glides_at_the_default_pace_and_hops_at_the_fastest_while_the_real_pointer_jumps():
    from do_it.act.glide import FAST_S

    for pace in ("", "fastest "):
        with Stage() as s:
            mole(s)
            aimed = []  # (when, how long the glide takes)
            aim = s.port.aim

            def timed(*a, **k):
                arrive = aim(*a, **k)
                aimed.append((s.port.glide.t0, s.port.glide.dur_s))
                return arrive

            s.port.aim = timed
            s.start(f"reflex click like 70 70 {pace}4 times for 5s")
            assert s.running.wait(6)
            moves = [t for e, t in s.hand.posted if e.kind == "mouse_move"]
            assert len(moves) == len(aimed) == 4, "one real move per click: only the drawn cursor glides"
            if pace:
                assert all(d <= FAST_S and t - t0 < FAST_S for (t0, d), t in zip(aimed, moves)), "it never waits"
            else:
                assert all(FAST_S < d <= TUNING.glide_s for t0, d in aimed[1:])
                assert all(t >= t0 + d for (t0, d), t in zip(aimed, moves)), "the click lands as the cursor arrives"


def test_it_stops_at_its_count_and_at_its_time():
    with Stage() as s:
        mole(s)
        s.start("reflex click like 70 70 fastest 3 times for 60s")
        assert s.running.wait(5)
        assert len(s.hand.clicks) == 3 and s.running.report()["ended"] == "it acted 3 times"
    with Stage() as s:
        mole(s)
        s.start("reflex click like 70 70 for 1s")
        assert s.running.wait(3)
        late = [e.kind for e, t in s.hand.posted if t > s.running.deadline + 0.01]
        assert late in ([], ["mouse_up"]), "nothing starts after the time; a release may let go of the press before it"
        assert s.hand.count("mouse_down") == s.hand.count("mouse_up")


def test_time_running_out_between_press_and_release_still_lets_go():
    with Stage([square(0)]) as s:
        s.hand.on_click = lambda x, y: time.sleep(0.4)
        s.start("reflex click like 70 70 fastest for 0.3s")
        assert s.running.wait(2)
        assert s.hand.count("mouse_down") == s.hand.count("mouse_up") == 1


def test_it_hands_back_when_nothing_like_the_example_shows_up(monkeypatch):
    import dataclasses

    monkeypatch.setattr("do_it.reflex.run.TUNING", dataclasses.replace(TUNING, idle_s=0.3))
    with Stage([square(0)]) as s:
        s.hand.on_click = lambda x, y: setattr(s, "things", [])
        s.start("reflex click like 70 70 for 60s")
        assert s.running.wait(3)
        assert "nothing new" in s.running.report()["ended"] and len(s.hand.clicks) == 1


def test_it_says_so_when_too_many_things_look_like_the_example(monkeypatch):
    import dataclasses

    monkeypatch.setattr("do_it.reflex.run.TUNING", dataclasses.replace(TUNING, idle_s=0.3))
    with Stage([square(0)]) as s:
        def crowd(x, y):
            s.things = [(x0, y0, 4, 4, BLUE) for x0 in range(0, 640, 6) for y0 in range(0, 150, 6)]

        s.hand.on_click = crowd
        s.start("reflex click like 70 70 for 60s")
        assert s.running.wait(3)
        assert "too many" in s.running.report()["ended"] and "in X Y W H" in s.running.report()["ended"]


def test_it_hands_back_when_most_of_the_screen_changes():
    with Stage([square(0)]) as s:
        s.hand.on_click = lambda x, y: setattr(s, "things", [(0, 0, 640, 300, GREY), square(1)])
        s.start("reflex click like 70 70 for 60s")
        assert s.running.wait(3)
        assert "screen changed" in s.running.report()["ended"] and len(s.hand.clicks) == 1


def test_the_lease_goes_back_when_it_ends():
    with Stage() as s:
        mole(s)
        s.start("reflex click like 70 70 fastest 1 times for 5s")
        assert s.running.wait(3)
        assert s.authority.state.phase is Phase.LISTENING and not s.lease.alive


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("breaks", ["the release", "the log"])
def test_it_ends_even_when_giving_back_the_lease_or_logging_fails(breaks, monkeypatch):
    with Stage() as s:
        mole(s)
        if breaks == "the release":
            post, failed = s.authority.post, []

            def once(event):
                if isinstance(event, Release) and not failed:
                    failed.append(event)
                    raise OSError("no")
                return post(event)

            monkeypatch.setattr(s.authority, "post", once)
        else:
            monkeypatch.setattr("do_it.reflex.run.stamp", lambda kind, **_: 1 / 0 if kind == "reflex_done" else None)
        s.start("reflex click like 70 70 fastest 1 times for 5s")
        assert s.running.wait(3), "the session would stay busy"
        assert s.running.ended == "it acted 1 times" and s.running.report()["state"] == "ended"
        for t in threading.enumerate():
            if t.name == "do-it-reflex":
                t.join(1)


INTERRUPTS = [Cause(Interrupt.STOP, Source.ESC_TWICE), Cause(Interrupt.STOP, Source.STOP_BUTTON),
              Cause(Interrupt.TAKEOVER, Source.MOUSE), Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD)]


@pytest.mark.parametrize("pace", ["", "fastest"])
def test_no_event_follows_an_interrupt_wherever_it_lands(pace):
    for i in range(40):
        with Stage() as s:
            mole(s)
            s.start(f"reflex click like 70 70 {pace} for 30s")
            wait_for(lambda: len(s.hand.posted) > 3 + i % 7, "nothing posted")
            time.sleep((i % 13) * 0.002)
            s.authority.interrupt(INTERRUPTS[i % len(INTERRUPTS)])
            seen = len(s.hand.posted)
            assert s.running.wait(0.5), "it did not notice the interrupt"
            time.sleep(2 * STEP_S)
            assert len(s.hand.posted) == seen, f"iteration {i}: {len(s.hand.posted) - seen} events after the interrupt"
            assert s.port.held.button is None and s.hand.count("mouse_down") == s.hand.count("mouse_up")


def test_it_says_who_ended_it():
    for cause, words in ((INTERRUPTS[0], "Esc twice"), (INTERRUPTS[2], "took over")):
        with Stage() as s:
            mole(s)
            s.start("reflex click like 70 70 for 30s")
            wait_for(lambda: s.hand.clicks, "no click")
            s.authority.interrupt(cause)
            assert s.running.wait(1) and words in s.running.report()["ended"]


def test_new_words_from_the_user_end_it():
    with Stage() as s:
        mole(s)
        s.start("reflex click like 70 70 for 30s")
        wait_for(lambda: s.hand.clicks, "no click")
        s.authority.post(Asked(time.monotonic()))
        assert s.running.wait(1)


def test_new_words_between_press_and_release_still_let_go():
    with Stage([square(0)]) as s:
        s.hand.on_click = lambda x, y: s.authority.post(Asked(time.monotonic()))
        s.start("reflex click like 70 70 fastest for 5s")
        assert s.running.wait(2)
        assert s.hand.count("mouse_down") == s.hand.count("mouse_up") == 1 and s.port.held.button is None


def test_keys_take_turns_once_the_place_settles():
    with Stage([square(0)]) as s:
        keys = []

        def key(k):
            keys.append((k, time.monotonic()))
            s.things = [square(len(keys))]

        s.hand.on_key = key
        s.start("reflex press up,right when settles in 0 0 640 400 6 times for 10s")
        assert s.running.wait(5)
        assert [k for k, _ in keys] == ["up", "right"] * 3
        assert all(b - a >= TUNING.settle_s for (_, a), (_, b) in zip(keys, keys[1:]))


def test_it_hands_back_when_no_key_changes_anything():
    with Stage([square(0)]) as s:
        s.start("reflex press up,right,down when settles in 0 0 640 400 for 30s")
        assert s.running.wait(5)
        assert "no key changes anything" in s.running.report()["ended"] and s.hand.count("key_down") == 3


def test_a_place_that_keeps_moving_gets_no_keys():
    with Stage([square(0)]) as s:
        stop = threading.Event()

        def spin():
            i = 0
            while not stop.wait(0.05):
                i += 1
                s.things = [square(i)]

        threading.Thread(target=spin, daemon=True).start()
        s.start("reflex press up when settles in 0 0 640 400 for 1s")
        assert s.running.wait(3)
        stop.set()
        assert s.hand.count("key_down") == 0


def test_fastest_presses_again_at_the_first_change_not_when_the_place_has_settled():
    gaps = {}
    for pace in ("", "fastest"):
        with Stage([square(0)]) as s:
            keys = []

            def key(k):
                keys.append(time.monotonic())
                s.things = [square(len(keys))]

            s.hand.on_key = key
            s.start(f"reflex press up,right when settles in 0 0 640 400 {pace} 8 times for 10s")
            assert s.running.wait(5)
            assert len(keys) == s.hand.count("key_down") == 8, "a press was lost"
            gaps[pace] = [b - a for a, b in zip(keys, keys[1:])]
    assert all(g >= TUNING.settle_s for g in gaps[""])
    assert max(gaps["fastest"]) < TUNING.settle_s, gaps


def test_fastest_still_waits_after_a_key_that_changed_nothing_and_ends_when_none_does():
    with Stage([square(0)]) as s:
        s.start("reflex press up,right when settles in 0 0 640 400 fastest for 30s")
        assert s.running.wait(5)
        assert "no key changes anything" in s.running.ended and s.hand.count("key_down") == 2
        keys = [t for e, t in s.hand.posted if e.kind == "key_down"]
        assert keys[1] - keys[0] >= TUNING.unmoved_s


def test_fastest_does_not_press_on_a_change_in_a_frame_captured_before_its_own_key():
    with Stage([square(0)], frames=False) as s:
        s.hand.on_key = lambda k: None
        s.start("reflex press up,right when settles in 0 0 640 400 fastest for 10s")
        wait_for(lambda: s.hand.count("key_down") == 1, "first key")
        pressed = s.hand.posted[0][1]
        s.things = [square(3)]
        s.show(captured=pressed - 0.05)
        time.sleep(TUNING.unmoved_s * 0.6)
        assert s.hand.count("key_down") == 1, "pressed again on a change the key did not cause"
