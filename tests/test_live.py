"""Live mode: offline tests (fake backend, local session, no network)."""
import array
import asyncio
import json
import math
from io import BytesIO

from PIL import Image

from do_it.config import Config
from do_it.control import REFUSALS, Grant, Phase, Refused
from do_it.live import make_backend, match_ax
from do_it.live.agent import voiced
from do_it.live.base import LiveEvent, Usage, resample_pcm16
from do_it.live.fake import FakeLiveBackend
from do_it.live.gemini import GeminiLiveBackend, usage_from
from do_it.server.session import Session
from do_it.types import Frame

FIXTURE = [
    dict(role="AXStaticText", value="Fixture", x=907, y=526, w=54, h=20),
    dict(role="AXTextField", placeholder="Search", id="search-field", x=907, y=558, w=259, h=20),
    dict(role="AXButton", label="Search", id="search-button", x=1172, y=558, w=57, h=20),
    dict(role="AXStaticText", id="result-label", value="Results for Jev", x=907, y=590, w=120, h=15),
    dict(role="AXButton", title="Jev result 1", id="result-1", x=907, y=612, w=90, h=16),
    dict(role="AXButton", title="Jev result 2", id="result-2", x=907, y=632, w=90, h=16),
    dict(role="AXButton", title="Jev result 3", id="result-3", x=907, y=652, w=90, h=16),
]


def tone(seconds, amp=0.3, rate=24000):
    a = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(seconds * rate))))
    return a.tobytes()


def silence(seconds, rate=24000):
    return b"\0" * (int(seconds * rate) * 2)


def jpeg(w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def test_the_prompt_teaches_orders_with_examples_that_are_not_our_fixtures():
    from do_it.live.agent import live_prompt

    examples = [line for line in live_prompt("linux").splitlines() if line.strip().startswith("reflex ")]
    assert len(examples) == 3
    for word in ("glowing", "tile", "board", "dot", "square", "grid", "up,right,down,left"):
        assert not any(word in line for line in examples), word


def test_match_ax_targets_and_ordinals():
    get = lambda t: (match_ax(t, FIXTURE) or ({},))[0].get("id")  # noqa: E731
    assert get("search field") == "search-field"
    assert get("the Search button") == "search-button"
    assert get("second result") == "result-2"
    assert get("the second result in the list") == "result-2"
    assert get("last result") == "result-3"
    assert get("send button") is None


def test_voiced_and_resample():
    assert voiced(tone(0.04)) and not voiced(silence(0.04))
    out = resample_pcm16(tone(0.1), 24000, 16000)
    assert abs(len(out) // 2 - 1600) <= 1


def test_usage_cost():
    u = usage_from({"promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 1000}, {"modality": "IMAGE", "tokenCount": 2000},
                                            {"modality": "TEXT", "tokenCount": 500}], "responseTokenCount": 30, "thoughtsTokenCount": 20})
    assert (u.in_audio, u.in_image, u.in_text, u.out_text) == (1000, 2000, 500, 50)
    assert abs(u.cost("gemini-4-live") - (1000 * 3 + 2000 * 1 + 500 * 0.75 + 50 * 4.5) / 1e6) < 1e-12
    assert Usage().cost("unknown-model") == 0.0


class StubGeminiSession:
    def __init__(self, msgs):
        self.msgs = list(msgs)

    async def recv_message(self):
        if not self.msgs:
            from do_it.providers.base import ProviderError

            raise ProviderError("closed")
        return self.msgs.pop(0)


def test_gemini_events_parsing():
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession([
        {"voiceActivity": {"type": "ACTIVITY_START"}},
        {"serverContent": {"inputTranscription": {"text": "search for Jev"}}},
        {"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"lines": ["press enter"]}}]}},
        {"serverContent": {"interrupted": True}},
        {"serverContent": {"outputTranscription": {"text": "Done."}, "turnComplete": True},
         "usageMetadata": {"promptTokenCount": 10, "responseTokenCount": 2}},
    ])

    async def run():
        return [e async for e in b.events()]

    kinds = [(e.kind, e.name or e.text) for e in asyncio.run(run())]
    assert ("activity", "") in kinds
    assert ("transcript_in", "search for Jev") in kinds
    assert ("tool_call", "act") in kinds
    assert ("interrupted", "") in kinds
    assert ("transcript_out", "Done.") in kinds and ("turn_complete", "") in kinds
    assert kinds[-1][0] == "closed"


def local_session():
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    s = Session(cfg)
    s.capabilities = {"ax.query"}
    s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
    seen = []

    async def ax_query():
        seen.append(1)
        return FIXTURE

    s.ax_query = ax_query
    return s, seen


def test_live_agent_end_to_end_with_fake_backend():
    async def run():
        s, seen = local_session()
        await s.live_start()
        assert isinstance(s.live.backend, FakeLiveBackend)
        # utterance 1, pause, utterance 2, pause: sent like a client mic
        for chunk in (tone(0.6), silence(0.5), tone(0.6), silence(0.5)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
            await asyncio.sleep(0.05)
        for _ in range(100):
            if len(s.live.backend.results) >= 3:
                break
            await asyncio.sleep(0.05)
        results = s.live.backend.results
        trace = s.live.trace
        await s.live_stop()
        return results, trace, seen

    results, trace, seen = asyncio.run(run())
    acts = [r for n, r in results if n == "act"]
    assert len(acts) == 2 and all(a["ok"] for a in acts), results
    assert acts[0]["done"][0].startswith("click 1036 568")  # search field center
    assert acts[1]["done"][0].startswith("click 952 640")  # second result center
    assert seen and any(t.get("vad") == "end" for t in trace)


def test_act_rejects_raw_coordinates_and_unknown_refs():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        user_speaks(s)
        await asyncio.sleep(0.05)
        raw = await a.tool_act(["click 100 100"])
        ref = await a.tool_act(["click @t9"])
        found = await a.tool_find("Search button")
        by_ref = await a.tool_act([f"click @{found['ref']}"])
        near = await a.tool_act(["click 1200 567"])  # within 16 px of a find result
        await s.live_stop()
        return raw, ref, found, by_ref, near

    raw, ref, found, by_ref, near = asyncio.run(run())
    assert not raw["ok"] and "raw coordinates" in raw["error"]
    assert not ref["ok"] and "unknown ref" in ref["error"]
    assert found["found"] and found["via"] == "ax"
    assert by_ref["ok"] and near["ok"]


def test_a_click_on_a_found_target_carries_the_targets_name_for_the_safety_gate():
    async def run():
        s, _ = local_session()
        await s.live_start()
        user_speaks(s)
        await asyncio.sleep(0.05)
        found = await s.live.tool_find("Search button")
        lines = [await s.live._resolve_line(f"click @{found['ref']}"), await s.live._resolve_line('double @"Search"'),
                 await s.live._resolve_line('move @"Search"'), await s.live._resolve_line("scroll @t1 0 300")]
        await s.live_stop()
        return found, lines

    found, ((click, _), (double, _), (move, _), (scroll, _)) = asyncio.run(run())
    assert f'"{found["label"]}"' in click and click.startswith("click ")
    assert "Search" in double and double.startswith("double ")
    assert '"' not in move and '"' not in scroll


def test_frame_pacing_fast_when_speaking_slow_when_idle():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        idle = a.frame_gap()
        a.last_voice_t = s.clock.now()
        talking = a.frame_gap()
        await s.live_stop()
        return idle, talking

    idle, talking = asyncio.run(run())
    assert idle == 3.0 and talking == 1.0


def test_live_protocol_events_route_audio_and_stop():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        await s.receive(json.dumps({"type": "live.start", "data": {}}))
        s.media(bytes([2]) + b"\0" * 12 + tone(0.04))
        await asyncio.sleep(0.05)
        heard = s.live.metrics.audio_s
        await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}))
        types = [json.loads(m)["type"] for m in s.ws.sent if isinstance(m, str)]
        return heard, s.live, types, len(s.audio)

    heard, live, types, buffered = asyncio.run(run())
    assert heard > 0 and buffered == 0  # live audio is not buffered for push-to-talk
    assert live is None  # Esc twice ends the live session
    assert types.count("live.state") == 2


def test_scripted_models_need_dry_run_or_a_declared_target_app():
    async def run():
        s, _ = local_session()
        s.local = False
        s.modes = {"dry-run", "background", "drive"}
        s.mode = "background"
        out = {"dry": s.scripted_ok("dry-run"), "bg_no_target": s.scripted_ok("background")}
        await s.live_start()
        out["live_act_no_target"] = await s.live_act(["press enter"])
        s.target_app = "FixtureApp"
        out["bg_target"] = s.scripted_ok("background")
        s.consent = True
        out["drive_target"] = s.scripted_ok("drive")
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert out["dry"] and not out["bg_no_target"] and out["bg_target"] and not out["drive_target"]
    assert out["live_act_no_target"][0].startswith("denied")


def test_grounder_follows_the_provider_coordinate_space():
    from do_it.live.resolve import ProviderGrounder

    class Stub:
        def __init__(self, space, reply):
            self.coordinate_space, self.reply, self.prompt = space, reply, ""

        async def stream(self, msgs, images=None, max_tokens=0):
            self.prompt = msgs[-1].content
            yield self.reply

    def grounder(provider):
        g = ProviderGrounder.__new__(ProviderGrounder)
        g.provider, g.calls, g.input_tokens, g.output_tokens = provider, 0, 0, 0
        return g

    frame = Frame(jpeg(1000, 800), 1000, 800, 0.0)
    grid = Stub("norm1000", "click 500 500")
    assert asyncio.run(grounder(grid).locate("Search", frame)) == (500, 400)
    assert "0-1000 grid" in grid.prompt
    px = Stub("pixels", "click 500 500")
    assert asyncio.run(grounder(px).locate("Search", frame)) == (500, 500)
    assert "1000x800" in px.prompt


def test_make_backend_specs():
    cfg = Config()
    assert make_backend("fake:fixture", cfg).name == "fake:fixture"
    try:
        make_backend("nope:x", cfg)
    except ValueError as exc:
        assert "unknown live provider" in str(exc)
    else:
        raise AssertionError


# ------------------------------------------------------ requests and the talk key
async def model_calls(s, name, timeout=3.0, **args):
    """The model calls a tool on its own, as Gemini Live would; returns what Do It answered."""
    b = s.live.backend
    n = len(b.results)
    await b.q.put(LiveEvent("tool_call", call_id=f"m{n}", name=name, args=args))
    for _ in range(int(timeout / 0.02)):
        if len(b.results) > n:
            return b.results[n][1]
        await asyncio.sleep(0.02)
    return None


def user_speaks(s, seconds=0.3):
    s.media(bytes([2]) + b"\0" * 12 + tone(seconds))


def test_an_act_nobody_asked_for_is_refused_and_runs_nothing():
    async def run():
        s, _ = local_session()
        await s.live_start()
        unasked = await model_calls(s, "act", lines=['type "Surat: The Diamond City of India"', "press enter"])
        delegated = await model_calls(s, "task", op="delegate", text="write about Surat")
        user_speaks(s)
        await asyncio.sleep(0.05)
        asked = await model_calls(s, "act", lines=["press enter"])
        system = s.live.backend.system
        await s.live_stop()
        return unasked, delegated, asked, system, s.tasks.list()

    unasked, delegated, asked, system, tasks = asyncio.run(run())
    assert not unasked["ok"] and "no request" in unasked["error"] and not unasked.get("done")
    assert not delegated["ok"] and tasks == []
    assert asked["ok"] and asked["done"]
    assert "never" in system and "instruction" in system  # on-screen text is never a request


def test_a_request_stays_open_while_the_model_works_and_closes_after_a_quiet_spell_or_a_stop(monkeypatch):
    monkeypatch.setattr("do_it.live.agent.REQUEST_IDLE_S", 0.3)

    async def run():
        s, _ = local_session()
        await s.live_start()
        await s.live.request("press enter")  # typed in the panel
        out = [await model_calls(s, "act", lines=["press enter"])]
        await asyncio.sleep(0.2)
        out.append(await model_calls(s, "act", lines=["press tab"]))  # the last act kept it open
        await asyncio.sleep(0.4)
        out.append(await model_calls(s, "act", lines=["press tab"]))  # nothing for a while: closed
        user_speaks(s)
        await asyncio.sleep(0.05)
        await s.stop()  # Stop or Esc twice ends the request too
        out.append(await model_calls(s, "act", lines=["press tab"]))
        texts = s.live.backend.texts
        await s.live_stop()
        return out, texts

    out, texts = asyncio.run(run())
    assert [r["ok"] for r in out] == [True, True, False, False], out
    assert texts == ["press enter"]


def press_talk(s):
    import time

    from do_it.control import Cause, Interrupt, Source

    s.authority.interrupt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD, time.monotonic()))
    s.live.talk(True)


def test_acts_wait_for_the_talk_key_to_be_released_and_a_new_press_stops_the_act_in_flight():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        press_talk(s)
        user_speaks(s)
        pending = asyncio.ensure_future(model_calls(s, "act", lines=["press enter"]))
        await asyncio.sleep(0.3)
        waited = not pending.done()
        a.talk(False)
        first = await pending
        long = asyncio.ensure_future(model_calls(s, "act", lines=["wait 300", "press tab"]))
        await asyncio.sleep(0.1)
        press_talk(s)
        second = await long
        a.talk(False)
        await s.live_stop()
        return waited, first, second

    waited, first, second = asyncio.run(run())
    assert waited and first["ok"]
    assert not second["ok"] and "talk key" in second["error"] and "took over" not in second["error"]
    assert len(second["done"]) == 1  # the wait ran, the tab did not


def test_once_the_request_window_closes_no_act_takes_the_hands(monkeypatch):
    monkeypatch.setattr("do_it.live.agent.REQUEST_IDLE_S", 0.2)

    async def run():
        s, _ = local_session()
        await s.live_start()
        user_speaks(s)
        await asyncio.sleep(0.05)
        during = s.authority.state.phase
        await asyncio.sleep(0.4)
        after = s.authority.state.phase
        refused = s.authority.post(Grant()).lease
        await s.live_stop()
        return during, after, refused

    during, after, refused = asyncio.run(run())
    assert during is Phase.LISTENING and after is Phase.IDLE
    assert refused == Refused(REFUSALS[Phase.IDLE])


def stream(s, pcm):
    for i in range(0, len(pcm), 2400):
        s.media(bytes([2]) + b"\0" * 12 + pcm[i : i + 2400])


def test_an_always_open_mic_lets_an_act_run_while_the_user_is_still_speaking():
    async def run():
        s, _ = local_session()
        await s.live_start()
        stream(s, tone(0.4))
        await asyncio.sleep(0.05)
        act = await model_calls(s, "act", lines=["press enter"])
        heard = [t["vad"] for t in s.live.trace if "vad" in t]
        stream(s, tone(0.4))
        await asyncio.sleep(0.05)
        await s.live_stop()
        return act, heard

    act, heard = asyncio.run(run())
    assert act["ok"] and act["done"], act
    assert heard == ["start"]


def test_silence_and_a_quiet_room_open_no_request():
    async def run():
        s, _ = local_session()
        await s.live_start()
        stream(s, silence(1.0) + tone(1.0, amp=0.003))
        await asyncio.sleep(0.05)
        act = await model_calls(s, "act", lines=["press enter"])
        await s.live_stop()
        return act

    act = asyncio.run(run())
    assert not act["ok"] and "no request" in act["error"] and not act.get("done")


def test_speech_gemini_reports_opens_a_request_even_when_the_mic_level_missed_it(monkeypatch):
    monkeypatch.setattr("do_it.live.agent.REQUEST_IDLE_S", 0.3)

    async def run():
        s, _ = local_session()
        await s.live_start()
        q, out = s.live.backend.q, []
        await q.put(LiveEvent("activity", active=False))
        out.append(await model_calls(s, "act", lines=["press tab"]))
        await q.put(LiveEvent("activity", active=True))
        out.append(await model_calls(s, "act", lines=["press tab"]))
        await asyncio.sleep(0.4)
        out.append(await model_calls(s, "act", lines=["press tab"]))
        await q.put(LiveEvent("transcript_in", text="open the", final=False))
        out.append(await model_calls(s, "act", lines=["press tab"]))
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert [r["ok"] for r in out] == [False, True, False, True], out


def test_words_to_live_mode_while_a_question_is_up_answer_it_as_no_typed_or_spoken(monkeypatch):
    import time

    from do_it.control import ConfirmTicket, Grant, Hold, Phase

    def question(s):
        s.asked(time.monotonic())
        held = s.authority.post(Grant()).lease
        s.authority.post(Hold(held.epoch, ConfirmTicket()))
        assert s.authority.state.phase is Phase.CONFIRMING

    async def run():
        s, _ = local_session()
        await s.live_start()
        question(s)
        await s.live.backend.q.put(LiveEvent("activity", active=True))  # a noise or a cough is not words
        await asyncio.sleep(0.05)
        still = s.authority.state.phase
        await s.live.backend.q.put(LiveEvent("transcript_in", text="no, the other", final=False))
        await asyncio.sleep(0.05)
        spoken = s.authority.state.phase
        question(s)
        await s.live.request("no, the other")
        typed = s.authority.state.phase
        await s.live_stop()
        return still, spoken, typed

    assert asyncio.run(run()) == (Phase.CONFIRMING, Phase.LISTENING, Phase.LISTENING)


def test_the_end_of_a_reply_is_reported_like_an_interruption():
    async def run():
        s, _ = local_session()
        await s.live_start()
        seen = []

        async def emit(kind, **data):
            seen.append((kind, data))

        s.emit = emit
        await s.live.backend.q.put(LiveEvent("turn_complete"))
        await asyncio.sleep(0.05)
        await s.live_stop()
        return seen

    assert ("live.activity", {"who": "agent", "active": False}) in asyncio.run(run())


def test_each_act_returns_the_window_list(monkeypatch):
    desk = {"desk": {"on_screen": "workspace 1", "windows": ['firefox "Mozilla Firefox" on 4 (newest)']}}
    monkeypatch.setattr(Session, "desk", lambda self, keys: desk)

    async def run():
        s, _ = local_session()
        await s.live_start()
        user_speaks(s)
        await asyncio.sleep(0.05)
        out = await model_calls(s, "act", lines=["press super", 'type "firefox"', "press enter"])
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert out["ok"] and out["desk"] == desk["desk"]


def test_the_prompt_fits_the_platform(monkeypatch):
    monkeypatch.setattr("do_it.linux.profile.desk_profile", lambda: "Apps: firefox (org.mozilla.firefox)")
    monkeypatch.setattr("do_it.server.session.sys.platform", "linux")

    async def system(local):
        s, _ = local_session()
        s.local = local
        await s.live_start()
        out = s.live.backend.system
        await s.live_stop()
        return out

    linux, mac = asyncio.run(system(True)), asyncio.run(system(False))
    assert "Mac" not in linux and "cmd+" not in linux and "press super" in linux and "workspace" in linux
    assert "Apps: firefox (org.mozilla.firefox)" in linux
    assert "Mac" in mac and "org.mozilla.firefox" not in mac


def test_do_it_timing_stamps_a_live_act_from_the_frame_sent_to_the_click(monkeypatch, tmp_path):
    import time

    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))

    async def run():
        s, _ = local_session()
        await s.live_start()
        before = time.monotonic()
        user_speaks(s)
        while not s.live.backend.frames_sent:
            await asyncio.sleep(0.02)
        out = await model_calls(s, "act", lines=['click @"search field"'])
        await s.live_stop()
        return out, before, time.monotonic(), s.ring.newest().seq

    out, before, after, seq = asyncio.run(run())
    assert out["ok"]
    recs = [json.loads(line) for line in log.read_text().splitlines()]
    sent, act, tool = (next(r for r in recs if r["kind"] == k) for k in ("live_frame", "act", "live_tool"))
    assert sent["seq"] == act["frame_seq"] == seq and sent["mono"] == act["frame_mono"] < before
    assert tool["name"] == "act" and tool["ok"] is True
    (c,) = act["commands"]
    assert (c["verb"], c["verdict"]) == ("click", "allow")
    assert before <= sent["sent_mono"] <= tool["received_mono"] <= act["received_mono"] <= c["gate_start_mono"]
    assert c["gate_start_mono"] <= c["gate_end_mono"] <= c["first_event_mono"] < c["last_event_mono"]
    assert c["last_event_mono"] <= tool["done_mono"] <= after


def test_a_click_carries_what_the_element_is_called_together_with_what_the_model_says_it_is():
    from do_it.commands import parse_line
    from do_it.reflex import parse
    from do_it.safety.consequence import Where, judge

    async def run():
        s, _ = local_session()
        await s.live_start()
        user_speaks(s)
        await asyncio.sleep(0.05)
        found = await s.live.tool_find("Search button")
        lines = [(await s.live._resolve_line(line))[0] for line in (
            f'click @{found["ref"]} "Archive"', f'click @"Search button" "Archive"', f'double @{found["ref"]}',
            f'click @{found["ref"]} right x2 "Archive"', f'reflex click like @"Search button" 5 times for 5s',
            f'reflex click like @{found["ref"]} "Archive" for 5s')]
        await s.live_stop()
        return found["label"], lines

    name, (by_ref, by_text, double, right, reflex, labelled_reflex) = asyncio.run(run())
    assert parse_line(by_ref, width=2000, height=2000).args["target"] == f"{name} Archive"
    assert parse_line(by_text, width=2000, height=2000).args["target"] == f"{name} Search button Archive"
    assert parse_line(double, width=2000, height=2000).args["target"] == name
    p = parse_line(right, width=2000, height=2000)
    assert (p.args["button"], p.args["count"], p.args["target"]) == ("right", 2, f"{name} Archive")
    assert parse(reflex, 1).label == f"{name} Search button" and parse(reflex, 1).times == 5
    assert parse(labelled_reflex, 1).label == f"{name} Archive"
    send = parse_line('click 5 5 "Send Archive"')
    assert judge(send, Where("firefox", "Inbox - Gmail")).consequence.value == "send"


def chunks(pattern):
    """V is 50 ms of voice, S is 50 ms of silence: the size LiveMic sends."""
    return [tone(0.05) if c == "V" else silence(0.05) for c in pattern]


def fire_at(pattern):
    """The 1-based chunk at which speech is established, and where its run began (in chunks), or None."""
    from do_it.live.agent import Speech

    speech = Speech()
    for i, pcm in enumerate(chunks(pattern), 1):
        began = speech.feed(pcm, now=i * 0.05)
        if began is not None:
            return i, round(began / 0.05) + 1
    return None


def test_short_bursts_with_gaps_do_not_add_up_but_a_word_does():
    for noise in ("VSSSS", "VSVSVSVSSS", "VSVSVSVSVSVS", "VSSVSSVSSVSS", "VV" + "S" * 4 + "VSVS", "VVSSSVVSSSVV"):
        assert fire_at(noise) is None, noise
    assert fire_at("VVV") == (3, 1)  # 150 ms of voice: as soon as it ever was
    assert fire_at("SSVVVSSS") == (5, 3)
    assert fire_at("VVSVVV") == (5, 1)  # a word with a closure in it
    assert fire_at("VVSSVVV") == (6, 1)  # a 0.1 s gap inside a run does not end the run or move its start
    assert fire_at("VSVVSVV") == (7, 3)  # a click before the word is not part of it


def test_a_click_or_a_cough_does_not_end_an_act_but_speech_does():
    import time

    async def run():
        s, _ = local_session()
        await s.live_start()

        async def deaf(pcm, rate):  # the model's own voice detector is not what is tested
            pass

        s.live.backend.send_audio = deaf
        s.asked(time.monotonic())
        lease = s.authority.post(Grant()).lease
        out = {}

        async def hear(pattern):
            for c in chunks(pattern):
                s.media(bytes([2]) + b"\0" * 12 + c)
                await asyncio.sleep(0.012)

        for name, pattern in (("clicks", "VSVSVSVSVS"), ("cough", "SSSVVSSSS"), ("typing", "VSVSVSVSVSVSVS")):
            await hear(pattern)
            out[name] = (lease.alive, s.authority.state.phase)
        await hear("SSSVVSVVV")
        out["words"] = (lease.alive, s.authority.state.phase)
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert [out[k] for k in ("clicks", "cough", "typing")] == [(True, Phase.ACTING)] * 3
    assert out["words"] == (False, Phase.LISTENING)


def test_asked_is_told_when_the_voice_began_even_across_a_gap():
    import time

    async def run():
        s, _ = local_session()
        await s.live_start()

        async def deaf(pcm, rate):
            pass

        s.live.backend.send_audio = deaf
        s.asked(time.monotonic())
        s.authority.post(Grant())
        told = []
        s.asked = told.append
        first = None
        for c in chunks("SSVVSSVVV"):
            if first is None and c == tone(0.05):
                first = time.monotonic()
            s.media(bytes([2]) + b"\0" * 12 + c)
            await asyncio.sleep(0.012)
        await s.live_stop()
        return told, first

    told, first = asyncio.run(run())
    assert told and all(abs(t - (first - 0.05)) < 0.02 for t in told), (told, first)


def test_a_voice_while_no_act_runs_lifts_a_pause_at_its_first_chunk():
    import time

    from do_it.control import Cause, Interrupt, Source

    async def run():
        s, _ = local_session()
        await s.live_start()

        async def deaf(pcm, rate):
            pass

        s.live.backend.send_audio = deaf
        s.asked(time.monotonic())
        s.on_input(Cause(Interrupt.TAKEOVER, Source.MOUSE))
        assert s.authority.state.phase is Phase.PAUSED
        s.media(bytes([2]) + b"\0" * 12 + tone(0.05))
        await asyncio.sleep(0.05)
        phase = s.authority.state.phase
        await s.live_stop()
        return phase

    assert asyncio.run(run()) is Phase.LISTENING


def test_typed_text_and_quoted_labels_are_never_searched_for_targets():
    async def run():
        s, _ = local_session()
        await s.live_start()
        user_speaks(s)
        await asyncio.sleep(0.05)
        out = []
        for line in ('type "mail me at jev@t1.com"', 'type "he said @\\"Search button\\" is blue"', "type 'ask @t1 first'",
                     'point @"Search button" "see @t1 and @\\"Search button\\""', 'text "click @\\"Search button\\""'):
            out.append((line, *await s.live._resolve_line(line)))
        await s.live_stop()
        return out

    for line, resolved, err in asyncio.run(run()):
        if line.startswith("point"):
            assert err is None and resolved.endswith(line[line.index('"see'):]) and resolved.startswith("point ")
        else:
            assert (resolved, err) == (line, None)


def test_every_target_in_a_line_is_found_and_a_drag_tells_the_gate_what_it_hit():
    from do_it.commands import parse_line
    from do_it.safety.consequence import Where, judge

    async def run():
        s, _ = local_session()
        await s.live_start()
        user_speaks(s)
        await asyncio.sleep(0.05)
        first = await s.live.tool_find("Jev result 1")
        lines = [(await s.live._resolve_line(line)) for line in (
            f'arrow @{first["ref"]} @"Search button"', 'drag @"Jev result 1" @"Search button"',
            'drag @"Jev result 1" @"Search button" "Send"', 'arrow @"Search button" @"nowhere to be seen"')]
        await s.live_stop()
        return lines

    (arrow, _), (drag, _), (labelled, _), (missing, err) = asyncio.run(run())
    a, d = parse_line(arrow, width=2000, height=2000), parse_line(drag, width=2000, height=2000)
    assert (a.verb, d.verb) == ("arrow", "drag") and "@" not in arrow + drag
    assert (a.args["x1"], a.args["y1"]) == (d.args["x1"], d.args["y1"]) and (a.args["x2"], a.args["y2"]) == (d.args["x2"], d.args["y2"])
    assert (d.args["x1"], d.args["y1"]) != (d.args["x2"], d.args["y2"])
    assert "result 1" in d.args["target"] and "Search" in d.args["target"]
    assert missing is None and "nowhere to be seen" in err
    held = judge(parse_line(labelled, width=2000, height=2000), Where("firefox", "Inbox - Gmail"))
    assert held is not None and held.consequence.value == "send"


def test_a_batch_stops_at_the_line_the_user_said_no_to():
    from types import SimpleNamespace

    from do_it.live.agent import LiveAgent

    ran = []

    async def live_act(lines):
        ran.append(lines[0])
        return [f"{lines[0]} (denied: the user said no)" if "Send" in lines[0] else f"{lines[0]} (ok)"]

    async def resolve(line):
        return line, None

    me = SimpleNamespace(s=SimpleNamespace(live_act=live_act, clock=SimpleNamespace(now=lambda: 1.0)),
                         _resolve_line=resolve, last_act_t=None)
    out = asyncio.run(LiveAgent._act(me, ['click 1 1 "Archive"', 'click 2 2 "Send"', 'click 3 3 "Archive"'], []))
    assert not out["ok"] and "the user said no" in out["error"]
    assert ran == ['click 1 1 "Archive"', 'click 2 2 "Send"'], "the line after the No never ran"


def test_one_decider_answers_questions_about_a_picture_for_a_judged_order_and_for_check(monkeypatch):
    from do_it.decide import judge_decider

    monkeypatch.setattr(Config, "api_key", lambda self, vendor: "k" if vendor == "gemini" else None)

    async def run():
        s, _ = local_session()
        await s.live_start()
        name = s.live.decider.name
        await s.live_stop()
        return name

    name = asyncio.run(run())
    assert name == judge_decider(Config()).name == "structured:gemini:gemini-3.1-flash-lite"


def test_check_says_it_needs_a_gemini_key_instead_of_failing_on_another_vendors_key(monkeypatch):
    from do_it.decide import judge_decider

    monkeypatch.setattr(Config, "api_key", lambda self, vendor: None)
    assert judge_decider(Config()) is None

    async def run():
        s, _ = local_session()
        await s.live_start()
        out = await s.live.tool_check("is the page open")
        await s.live_stop()
        return out

    assert asyncio.run(run()) == {"ok": False, "error": "check needs a Gemini API key"}
