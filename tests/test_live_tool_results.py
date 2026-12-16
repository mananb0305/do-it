"""Live mode tool results: the settled frame inside an act's result, answered calls by id, the done note (no network)."""
import asyncio
from io import BytesIO

from PIL import Image

from do_it.capture.feed import Reaction
from do_it.config import Config
from do_it.live.base import LiveEvent
from do_it.live.gemini import GeminiLiveBackend
from do_it.server.session import Session
from do_it.types import Frame


def jpeg(color="black", w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), color).save(b, "JPEG")
    return b.getvalue()


def session(capture=True, first_change_ms=120.0, act_frames=False):
    """A local session whose acts run nothing and whose screen, after each act, shows a new frame that settles."""
    s = Session(Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture"))
    s.ring.push(Frame(jpeg("black"), 1280, 831, s.clock.now()))
    s.ran = []
    s.capture = object() if capture else None

    async def live_act(lines):
        s.ran.append(lines[0])
        await s.gate.wait()
        return [f"{lines[0]} (ok)"]

    async def settled(since, near=None):
        s.ring.push(Frame(jpeg("white"), 1280, 831, s.clock.now()))
        return Reaction(first_change_ms, 250.0)

    s.gate = asyncio.Event()
    s.gate.set()
    s.live_act = live_act
    s.settled = settled
    s.act_frames = act_frames
    return s


async def start(s):
    await s.live_start()
    s.live.backend.act_frames = s.act_frames
    s.media(bytes([2]) + b"\0" * 12 + b"\x40\x1f" * 7200)  # the user speaks: a request is open
    await asyncio.sleep(0.05)


async def call(s, name, call_id, **args):
    await s.live.backend.q.put(LiveEvent("tool_call", call_id=call_id, name=name, args=args))


async def replies(s, n, timeout=3.0):
    b = s.live.backend
    for _ in range(int(timeout / 0.02)):
        if len(b.replied) >= n:
            break
        await asyncio.sleep(0.02)
    return list(b.replied)


# ------------------------------------------------------------ the settled frame
def test_with_act_frames_an_act_is_answered_with_the_frame_its_act_produced():
    async def run():
        s = session(act_frames=True)
        await start(s)
        before = s.ring.newest()
        await call(s, "act", "c1", lines=["press enter"])
        got = await replies(s, 1)
        newest = s.ring.newest()
        await s.live_stop()
        return got, before, newest

    got, before, newest = asyncio.run(run())
    (call_id, result, frame), = got
    assert call_id == "c1" and result["ok"]
    assert frame is newest and frame is not before, "the frame after the act settled, the one the video channel sends"
    assert result["reaction"] == {"first_change_ms": 120.0, "settled_ms": 250.0}


def test_without_act_frames_the_result_is_json_only_and_does_not_wait_to_settle():
    async def run():
        s = session(act_frames=False)
        await start(s)
        await call(s, "act", "c1", lines=["press enter"])
        got = await replies(s, 1)
        await s.live_stop()
        return got

    (_, result, frame), = asyncio.run(run())
    assert result["ok"] and frame is None and "reaction" not in result


def test_a_session_with_no_local_capture_sends_no_frame_it_cannot_settle():
    async def run():
        s = session(capture=False, act_frames=True)
        await start(s)
        await call(s, "act", "c1", lines=["press enter"])
        got = await replies(s, 1)
        await s.live_stop()
        return got

    (_, result, frame), = asyncio.run(run())
    assert result["ok"] and frame is None


def test_find_and_drawing_never_carry_a_frame():
    async def run():
        s = session(act_frames=True)
        await start(s)
        await call(s, "act", "c1", lines=['text "hello"'])
        await call(s, "say", "c2", text="hi")
        got = await replies(s, 2)
        await s.live_stop()
        return got

    assert [frame for _, _, frame in asyncio.run(run())] == [None, None]


class Wire:
    def __init__(self):
        self.sent = []

    async def send_tool_response(self, responses):
        self.sent.extend(responses)


def test_gemini_sends_the_frame_as_an_inline_part_of_the_function_response():
    b = GeminiLiveBackend(api_key="k")
    b.session = Wire()
    f = Frame(jpeg("white"), 1280, 831, 0.0)
    asyncio.run(b.send_tool_result("c1", "act", {"ok": True}, frame=f))
    asyncio.run(b.send_tool_result("c2", "act", {"ok": True}))
    framed, plain = b.session.sent
    assert framed == {"id": "c1", "name": "act", "response": {"ok": True},
                      "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": f.b64()}}]}
    assert plain == {"id": "c2", "name": "act", "response": {"ok": True}}


# ------------------------------------------------------------ answered calls
def test_a_redelivered_act_is_answered_from_the_first_answer_and_never_clicks_twice():
    async def run():
        s = session()
        await start(s)
        await call(s, "act", "c1", lines=["press enter"])
        await replies(s, 1)
        await call(s, "act", "c1", lines=["press enter"])  # a resumed session hands the same call back
        got = await replies(s, 2)
        await s.live_stop()
        return s.ran, got

    ran, got = asyncio.run(run())
    assert ran == ["press enter"]
    assert [(c, r) for c, r, _ in got] == [("c1", got[0][1])] * 2


def test_a_duplicate_of_a_call_still_running_is_ignored():
    async def run():
        s = session()
        await start(s)
        s.gate.clear()
        await call(s, "act", "c1", lines=["press enter"])
        await asyncio.sleep(0.1)
        await call(s, "act", "c1", lines=["press enter"])
        await asyncio.sleep(0.1)
        s.gate.set()
        await asyncio.sleep(0.2)
        got = await replies(s, 1)
        await s.live_stop()
        return s.ran, got

    ran, got = asyncio.run(run())
    assert ran == ["press enter"]
    assert [c for c, _, _ in got] == ["c1"], "one answer for one call"


def test_calls_with_new_ids_all_run():
    async def run():
        s = session()
        await start(s)
        for i in range(3):
            await call(s, "act", f"c{i}", lines=["press enter"])
            await replies(s, i + 1)
        await s.live_stop()
        return s.ran

    assert asyncio.run(run()) == ["press enter"] * 3


def test_only_the_last_answers_are_kept():
    from do_it.live.agent import ANSWERED

    async def run():
        s = session()
        await start(s)
        for i in range(ANSWERED + 1):
            await call(s, "say", f"c{i}", text="hi")
        await replies(s, ANSWERED + 1)
        await call(s, "act", "c0", lines=["press enter"])  # forgotten: it runs as new
        await call(s, "act", f"c{ANSWERED}", lines=["press enter"])  # remembered: answered again, not run
        await replies(s, ANSWERED + 3)
        await s.live_stop()
        return s.ran

    assert asyncio.run(run()) == ["press enter"]


# ------------------------------------------------------------ the done note
DONE_NOTE = "changed nothing on screen"


async def model_says(s, text):
    await s.live.backend.q.put(LiveEvent("transcript_out", text=text))
    await s.live.backend.q.put(LiveEvent("turn_complete"))
    await asyncio.sleep(0.1)


async def act_then_say(s, call_id, text):
    await call(s, "act", call_id, lines=["click 10 10"])
    await replies(s, len(s.live.backend.replied) + 1)
    await asyncio.sleep(0.05)
    await model_says(s, text)


def notes(s):
    return [t for t in s.live.backend.texts if DONE_NOTE in t]


def gate(first_change_ms, script):
    async def run():
        s = session(first_change_ms=first_change_ms)
        await start(s)
        s.live.refs["t1"] = type("F", (), {"x": 10, "y": 10})()  # the model found what it clicks
        await script(s)
        got = notes(s)
        await s.live_stop()
        return got

    return asyncio.run(run())


def test_saying_done_after_an_act_that_changed_nothing_gets_a_note_to_check():
    got = gate(None, lambda s: act_then_say(s, "c1", "Done, Firefox is open."))
    assert len(got) == 1 and "check" in got[0]


def test_no_note_when_the_act_changed_the_screen_or_the_model_does_not_claim_done():
    assert gate(120.0, lambda s: act_then_say(s, "c1", "Done.")) == []
    assert gate(None, lambda s: act_then_say(s, "c1", "I could not find the button.")) == []


def test_a_check_after_the_act_answers_for_it():
    from types import SimpleNamespace

    async def script(s):
        async def decide(questions, images):
            return [SimpleNamespace(probability=0.9)]

        s.live.decider = SimpleNamespace(decide=decide)
        await call(s, "act", "c1", lines=["click 10 10"])
        await call(s, "check", "c2", question="Is Firefox open?")
        await replies(s, 2)
        await model_says(s, "Done.")

    assert gate(None, script) == []


def test_the_note_comes_once_a_turn_and_again_after_the_user_speaks():
    async def script(s):
        await act_then_say(s, "c1", "Done.")
        await act_then_say(s, "c2", "Done now.")
        assert len(notes(s)) == 1, "once in a turn: no loop of notes"
        await s.live.backend.q.put(LiveEvent("transcript_in", text="it did not open", final=True))
        await act_then_say(s, "c3", "Done.")

    assert len(gate(None, script)) == 2
