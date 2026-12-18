"""The app's brains with fakes only: a fake `claude` on PATH, a fake desktop
(no capture, no input, no portal dialog) and a scripted Live backend."""

import asyncio
import concurrent.futures
import json
import logging
import os
import signal
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from do_it.config import Config
from do_it.linux.app.brains import Host, LiveRunner, ClaudeRunner, steps, words
from do_it.live.base import LiveEvent
from do_it.live.fake import FakeLiveBackend
from do_it.server.session import HEADER, Session
from test_live import silence, tone
from test_server import QuietUser, Recorder, frame, timing_records

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the app is Linux only")

FAKE_CLAUDE = """#!{python}
import json, os, queue, subprocess, sys, threading, time
argv = sys.argv[1:]
config = argv[argv.index("--mcp-config") + 1]
LOG = os.environ["FAKE_CLAUDE_LOG"]


def log(**kw):
    kw["t"] = time.monotonic()
    with open(LOG, "a") as f:
        f.write(json.dumps(kw) + "\\n")


def out(e):
    sys.stdout.write(json.dumps(e) + "\\n")
    sys.stdout.flush()


log(kind="start", argv=argv, config=json.load(open(config)), mode=os.stat(config).st_mode & 0o777,
    api_key="ANTHROPIC_API_KEY" in os.environ,
    other_logins=[k for k in ("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX") if k in os.environ],
    lean={{k: os.environ.get(k) for k in ("CLAUDE_CODE_DISABLE_CLAUDE_MDS", "CLAUDE_CODE_DISABLE_AUTO_MEMORY")}})
if "--resume" in argv and os.environ.get("FAKE_CLAUDE_NO_SESSION"):
    print("No conversation found with session ID: " + argv[argv.index("--resume") + 1], flush=True)
    out({{"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 0, "result": ""}})
    sys.exit(1)
inbox, interrupted = queue.Queue(), threading.Event()


def read():
    for line in sys.stdin:
        m = json.loads(line)
        log(kind="in", msg=m)
        if m.get("type") == "control_request":
            if os.environ.get("FAKE_CLAUDE_IGNORE_INTERRUPT"):
                continue
            queued = [x["message"]["content"] for x in list(inbox.queue)]
            out({{"type": "control_response", "response": {{"subtype": "success", "request_id": m["request_id"],
                  "response": {{"still_queued": queued}}}}}})
            interrupted.set()
        else:
            inbox.put(m)
    inbox.put(None)


threading.Thread(target=read, daemon=True).start()
states = os.environ.get("CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS") == "1"  # Claude Code emits them only when asked


def state(value):
    if states:
        out({{"type": "system", "subtype": "session_state_changed", "state": value}})


def sleep(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not interrupted.is_set():
        time.sleep(0.005)


def absorb():
    while not inbox.empty():
        m = inbox.get_nowait()
        if m is None:
            inbox.put(None)
            return
        log(kind="absorbed", text=m["message"]["content"])


def turn():
    for e in json.load(open(os.environ["FAKE_CLAUDE_OUT"])):
        if interrupted.is_set():
            break
        if "pause" in e:
            sleep(e["pause"])
        elif "hang" in e:
            child = subprocess.Popen(["sleep", "60"])
            open(os.environ["FAKE_CLAUDE_HANG"], "w").write(str(child.pid))
            sleep(60)
        else:
            out(e)
            if e.get("type") == "user":
                absorb()
    if interrupted.is_set():
        interrupted.clear()
        out({{"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "", "session_id": "sess-1"}})
        return
    while not inbox.empty() and (m := inbox.get_nowait()) is not None:
        log(kind="absorbed", text=m["message"]["content"])
        out({{"type": "result", "subtype": "success", "is_error": False,
              "result": "Handled: " + m["message"]["content"], "session_id": "sess-1"}})


while (m := inbox.get()) is not None:
    if os.environ.get("FAKE_CLAUDE_EXIT"):
        sys.exit(int(os.environ["FAKE_CLAUDE_EXIT"]))
    state("running")
    turn()
    state("idle")
"""


def message(*blocks):
    return {"type": "assistant", "message": {"content": list(blocks)}}


def text(value):
    return {"type": "text", "text": value}


def tool(name, **input):
    return {"type": "tool_use", "id": "t", "name": "mcp__do-it__do_it_" + name, "input": input}


RESULT = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}


def result(answer="Firefox is open.", session="sess-1", **extra):
    return {"type": "result", "subtype": "success", "is_error": False, "result": answer, "session_id": session, **extra}


TASK = [
    {"type": "system", "subtype": "init", "session_id": "sess-1"},
    message(text("Opening Firefox.")),
    message(tool("observe")),
    RESULT,
    message(tool("act", lines=["press super", 'type "firefox"', "press enter", "wait 1500", "click 400 300 right"])),
    RESULT,
    message(text("Firefox is open.")),
    result(),
]


class Events(list):
    def __call__(self, kind, text):
        self.append((kind, text))

    def wait(self, kind, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(k == kind for k, _ in self):
                return
            time.sleep(0.01)
        raise AssertionError(f"no {kind} event in {list(self)}")


class StubHost:
    cfg = Config()

    def __init__(self, screen=None):
        self.calls, self.tasks, self.steered, self.reviewers_warmed = [], [], [], 0
        self.screen = screen  # what an observe returns; None: the capture is not running yet
        self.observing = concurrent.futures.Future()  # what post("observe") returns
        if screen is not None:
            self.observing.set_result(screen)

    def token_free(self):
        return "t" * 48

    def mcp_config(self):
        return {"mcpServers": {"do-it": {"headers": {"Authorization": "Bearer " + self.token_free()}}}}

    def screen_ready(self):
        return self.screen is not None

    def post(self, op, **args):
        self.calls.append(op)
        return self.observing if op == "observe" else concurrent.futures.Future()

    def new_task(self, started=None, text=""):
        self.tasks.append("new")

    def warm_reviewer(self):
        self.reviewers_warmed += 1

    screens_warmed = 0

    def warm_screen(self):
        self.screens_warmed += 1

    cut = ""  # what the session says of a batch the words cut

    def steer(self, started, text=""):
        self.steered.append(started)
        return self.cut

    def end_task(self):
        self.tasks.append("end")


class FakeClaude:
    """A `claude` on PATH that stays up between messages, like `claude -p --input-format stream-json`."""

    def __init__(self, tmp_path, monkeypatch):
        bin = tmp_path / "bin"
        bin.mkdir()
        exe = bin / "claude"
        exe.write_text(FAKE_CLAUDE.format(python=sys.executable))
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        self.out, self.log, self.pid, self.tmp = tmp_path / "out", tmp_path / "log", tmp_path / "pid", tmp_path / "tmp"
        self.tmp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(self.tmp))
        monkeypatch.setenv("PATH", f"{bin}:{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_CLAUDE_OUT", str(self.out))
        monkeypatch.setenv("FAKE_CLAUDE_LOG", str(self.log))
        for name in ("HANG", "EXIT", "IGNORE_INTERRUPT", "NO_SESSION"):
            monkeypatch.delenv("FAKE_CLAUDE_" + name, raising=False)
        monkeypatch.delenv("CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS", raising=False)  # as when started from a launcher
        self.say(TASK)

    def say(self, events):
        self.out.write_text(json.dumps(events))

    def entries(self, kind):
        if not self.log.exists():
            return []
        return [e for e in map(json.loads, self.log.read_text().splitlines()) if e["kind"] == kind]

    def runs(self):
        return self.entries("start")

    def inputs(self):
        return [e["msg"] for e in self.entries("in")]

    def contents(self):
        """What each user message holds: plain words, or blocks when the first screen went with the request."""
        return [m["message"]["content"] for m in self.inputs() if m["type"] == "user"]

    def requests(self):
        """The user's words in each message, whether or not a screen went with it."""
        return [c if isinstance(c, str) else c[-1]["text"] for c in self.contents()]

    def absorbed(self):
        return [e["text"] for e in self.entries("absorbed")]


@pytest.fixture
def claude(tmp_path, monkeypatch):
    return FakeClaude(tmp_path, monkeypatch)


def finished(runner, events):
    wait_for(lambda: not runner.busy and any(k in ("done", "error") for k, _ in events), f"still busy: {list(events)}")


def kinds(events, kind):
    return [t for k, t in events if k == kind]


def test_act_lines_are_put_in_plain_words():
    assert words('type "firefox"') == 'Typed "firefox"'
    assert words("press ctrl+l") == "Pressed ctrl+l"
    assert words("click 4 5 right") == "Right-clicked"
    assert words("reflex click like 4 5 for 60s") == "Repeating by itself: click like 4 5 for 60s"
    assert words("wait 1500") is None and words("say \"hi\"") is None
    assert steps(["press super", "wait 200", "double 4 5"]) == "Pressed super, Double-clicked"


def test_claude_stays_up_listening_on_stdin_with_only_do_it_tools_on_the_users_login(claude, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-reach-claude")
    host, events = StubHost(), Events()
    runner = ClaudeRunner(host, events, model="sonnet")
    runner.start("open firefox")
    finished(runner, events)
    (run,) = claude.runs()
    argv = run["argv"]
    assert argv[0] == "-p" and "--" not in argv and "open firefox" not in argv  # the task goes down stdin
    assert argv[argv.index("--input-format") + 1] == "stream-json"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"  # only the allowed tools, whatever the user's default
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv
    assert "--strict-mcp-config" in argv and argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--tools") + 1] == ""  # no Bash, no file tools
    assert argv[argv.index("--allowedTools") + 1] == (
        "mcp__do-it__do_it_observe,mcp__do-it__do_it_act,mcp__do-it__do_it_stop"
    )
    guide = argv[argv.index("--append-system-prompt") + 1].lower()
    assert "never type passwords or other credentials" in guide and "tell the user" in guide
    assert "--resume" not in argv
    assert run["config"] == host.mcp_config() and run["mode"] == 0o600
    assert not run["api_key"]
    # None of the user's settings, hooks, plugins, skills, CLAUDE.md or memory: GUIDE is the whole brief.
    assert argv[argv.index("--setting-sources") + 1] == "" and "--disable-slash-commands" in argv
    assert run["lean"] == {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    assert host.token_free() not in " ".join(argv)  # the token is in the 0600 file, not in argv
    assert claude.requests() == ["open firefox"]
    runner.close()


def test_claude_is_asked_for_its_idle_events_and_cannot_run_on_anything_but_the_subscription_login(claude, monkeypatch):
    for name in ("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.setenv(name, "1")
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    wait_for(lambda: not runner.busy, "never went idle: the idle event is opt-in")
    assert claude.runs()[0]["other_logins"] == []
    runner.close()


def test_the_model_is_not_shown_the_do_it_tools_it_may_not_call(claude):
    """--allowedTools only skips the permission prompt: every tool the server lists still costs prompt tokens each turn."""
    from do_it.linux.app.brains import UNUSED_TOOLS, TOOLS
    from do_it.mcp import Bridge, build

    served = {"mcp__do-it__" + t.name for t in asyncio.run(build(Bridge(drive=True, session=None), "127.0.0.1", 0, http=True).list_tools())}
    allowed = set(TOOLS.split(","))
    assert allowed | set(UNUSED_TOOLS.split(",")) == served and not allowed & set(UNUSED_TOOLS.split(","))
    runner = ClaudeRunner(StubHost(), Events())
    runner.start("x")
    wait_for(lambda: claude.runs(), "claude never started")
    argv = claude.runs()[0]["argv"]
    assert argv[argv.index("--disallowedTools") + 1] == UNUSED_TOOLS
    runner.close()


def test_the_stable_part_of_the_prompt_comes_first_so_it_stays_cached():
    from do_it.linux.app import brains

    prompt = brains.guide()
    assert prompt.startswith(brains.GUIDE)  # the desk profile, which varies by machine, only follows


def test_with_a_phone_the_model_is_told_it_may_close_the_mirror_with_its_own_line():
    from do_it.linux.app import brains

    assert 'mirror off' in brains.guide(phone=True) and 'mirror off' not in brains.guide()


def test_do_it_timing_stamps_the_request_the_spawn_and_each_event_of_the_stream(claude, monkeypatch, tmp_path):
    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox", started=time.monotonic() - 1)
    finished(runner, events)
    runner.close()
    records = timing_records(log)
    request = next(r for r in records if r["kind"] == "claude_request")
    assert request["steering"] is False and request["started_mono"] < request["mono"]
    assert sum(r["kind"] == "claude_spawn" for r in records) == 1
    stream = [r for r in records if r["kind"] == "claude"]
    assert [r["ev"] for r in stream if r["ev"] != "system"][:3] == ["assistant", "assistant", "user"]
    assert [r["tools"] for r in stream if r["tools"]] == [["observe"], ["act"]]
    assert [r["mono"] for r in stream] == sorted(r["mono"] for r in stream)
    assert "result" in [r["ev"] for r in stream]


def used(context, **message):
    """An assistant message whose model call read `context` tokens, most of them from the cache."""
    usage = {"input_tokens": 3, "cache_read_input_tokens": context - 1003, "cache_creation_input_tokens": 1000,
             "output_tokens": 40}
    return {"type": "assistant", "message": {**message, "usage": usage}}


def test_each_requests_tokens_and_tool_calls_go_to_the_app_log_and_the_timing_file(claude, monkeypatch, tmp_path, caplog):
    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))
    total = {"input_tokens": 9, "output_tokens": 120, "cache_read_input_tokens": 52000, "cache_creation_input_tokens": 2400}
    claude.say([used(20000, content=[tool("observe")]), RESULT, used(31000, content=[tool("act", lines=["press enter"])]),
                RESULT, used(32000, content=[text("Done.")]), result("Done.", usage=total)])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    with caplog.at_level(logging.INFO, logger="do_it"):
        runner.start("press enter")
        finished(runner, events)
    runner.close()
    (record,) = [r for r in timing_records(log) if r["kind"] == "claude_usage"]
    assert (record["input"], record["output"], record["cache_read_input"], record["cache_creation_input"]) == (9, 120, 52000, 2400)
    assert record["tools"] == 2 and record["context"] == 32000  # the last call read the whole conversation once
    assert "9 input, 120 output, 52000 cache read and 2400 cache written tokens and 2 tool calls" in caplog.text


def test_without_do_it_timing_the_stream_leaves_no_file(claude, monkeypatch, tmp_path):
    monkeypatch.delenv("DO_IT_TIMING", raising=False)
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    runner.close()
    assert not list(tmp_path.glob("*.jsonl"))


def test_claude_stream_becomes_status_step_say_and_done_events(claude):
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    assert events == [
        ("status", "Thinking"),
        ("say", "Opening Firefox."),
        ("status", "Thinking"),
        ("status", "Acting"),
        ("step", 'Pressed super, Typed "firefox", Pressed enter, Right-clicked'),
        ("status", "Thinking"),
        ("done", "Firefox is open."),  # the final answer is not also said
    ]
    assert not runner.busy
    runner.close()
    assert not list(claude.tmp.iterdir())  # the config file goes with the process


def test_claude_real_stream_json_output_becomes_done(claude):
    """tests/fixtures/claude_stream_ok.jsonl: a real `claude -p --output-format stream-json --verbose` run, ids blanked."""
    real = [json.loads(line) for line in (Path(__file__).parent / "fixtures" / "claude_stream_ok.jsonl").read_text().splitlines()]
    claude.say([e for e in real if e.get("subtype") != "session_state_changed"])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("Reply with the word ok")
    finished(runner, events)
    assert events == [("status", "Thinking"), ("done", "ok")]
    assert runner.session_id == "00000000-0000-4000-8000-000000000000"
    runner.close()


def test_claude_long_answer_is_shown_once_and_whole(claude):
    answer = "The forecast says " + "sunny and warm " * 30
    claude.say([message(text(answer)), result(answer)])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("weather?")
    finished(runner, events)
    assert kinds(events, "say") == [] and kinds(events, "done") == [answer.strip()]
    runner.close()


def test_claude_output_of_an_unknown_shape_ends_the_task_instead_of_hanging(claude):
    claude.say([{"type": "assistant", "message": {"content": ["not a block"]}}, result()])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("x")
    finished(runner, events)
    assert events[-1][0] == "error" and not runner.busy
    runner.close()


def test_warm_starts_claude_before_any_request_and_the_requests_share_the_process(claude):
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.warm()
    wait_for(lambda: claude.runs(), "warm() never started claude")
    assert claude.requests() == [] and not runner.busy and events == []
    runner.start("open firefox")
    finished(runner, events)
    claude.say([result("Searched.", session="sess-2")])
    runner.start("now search for weather")
    wait_for(lambda: ("done", "Searched.") in events, f"{list(events)}")
    assert len(claude.runs()) == 1  # no start-up between requests
    assert claude.requests() == ["open firefox", "now search for weather"]
    assert runner.session_id == "sess-2"
    runner.close()


def earlier(request):
    """The two lines a fresh conversation's first request opens with, and the request after them."""
    lines, _, rest = request.partition("\n\n")
    head, items = lines.split("\n")
    assert head == "This is a new conversation. The last requests before it, and how they ended:"
    return items, rest


def test_a_conversation_whose_last_request_read_too_much_is_replaced_by_a_fresh_one_before_the_next_request(claude, monkeypatch):
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "CONTEXT_MAX", 50000)
    claude.say([used(30000, content=[tool("observe")]), RESULT, used(60000, content=[text("Open.")]),
                result("Firefox is open.\nIt shows the start page.")])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    wait_for(lambda: len(claude.runs()) == 2, "no fresh process was started")  # ready before the next request
    claude.say([result("Searched.")])
    runner.start("now search for weather")
    wait_for(lambda: ("done", "Searched.") in events, f"{list(events)}")
    assert len(claude.runs()) == 2 and "--resume" not in claude.runs()[1]["argv"]
    items, rest = earlier(claude.requests()[-1])
    assert items == '"open firefox": Firefox is open. It shows the start page.' and rest == "now search for weather"
    runner.close()


def test_a_conversation_under_the_limit_carries_on(claude, monkeypatch):
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "CONTEXT_MAX", 50000)
    claude.say([used(40000, content=[text("Open.")]), result("Firefox is open.")])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    runner.start("now search for weather")
    wait_for(lambda: len(kinds(events, "done")) == 2, f"{list(events)}")
    assert len(claude.runs()) == 1 and claude.requests() == ["open firefox", "now search for weather"]
    runner.close()


def test_a_conversation_left_idle_is_replaced_by_a_fresh_one_told_how_the_last_requests_ended(claude, monkeypatch):
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "IDLE_S", 0.5)
    claude.say([result("Credit balance is too low", subtype="error_during_execution", is_error=True)])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    claude.say([result("Firefox is open.")])
    runner.start("try again")
    wait_for(lambda: ("done", "Firefox is open.") in events, f"{list(events)}")
    assert len(claude.runs()) == 1  # used again within IDLE_S
    wait_for(lambda: len(claude.runs()) == 2, "the idle conversation was kept")
    runner.start("now search for weather")
    wait_for(lambda: len(claude.requests()) == 3, f"{claude.requests()}")
    assert "--resume" not in claude.runs()[1]["argv"]
    items, rest = earlier(claude.requests()[-1])
    assert items == '"open firefox": failed: Credit balance is too low; "try again": Firefox is open.'
    assert rest == "now search for weather"
    runner.close()


def test_a_conversation_idle_past_the_limit_while_the_computer_slept_is_replaced_at_the_next_request(claude, monkeypatch):
    from do_it.linux.app import brains

    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    finished(runner, events)
    monkeypatch.setattr(brains, "IDLE_S", 0.2)  # the timer set for the old limit has not fired: as after a suspend
    time.sleep(0.3)
    claude.say([result("Searched.")])
    runner.start("now search for weather")
    wait_for(lambda: ("done", "Searched.") in events, f"{list(events)}")
    assert len(claude.runs()) == 2 and "--resume" not in claude.runs()[1]["argv"]
    assert earlier(claude.requests()[-1]) == ('"open firefox": Firefox is open.', "now search for weather")
    runner.close()


def test_a_conversation_saved_by_the_last_start_is_resumed_only_if_it_ended_under_half_an_hour_ago(claude, monkeypatch):
    recent = ClaudeRunner(StubHost(), Events(), kept=("sess-recent", time.time() - 29 * 60))
    recent.warm()
    old = ClaudeRunner(StubHost(), Events(), kept=("sess-old", time.time() - 31 * 60))
    old.warm()
    wait_for(lambda: len(claude.runs()) == 2, "never started")
    resumed = [r["argv"][r["argv"].index("--resume") + 1] for r in claude.runs() if "--resume" in r["argv"]]
    assert resumed == ["sess-recent"]
    recent.close()
    old.close()


def test_a_resumed_conversation_left_idle_after_the_start_is_replaced_by_a_fresh_one(claude, monkeypatch):
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "IDLE_S", 0.5)
    kept = []
    runner = ClaudeRunner(StubHost(), Events(), kept=("sess-recent", time.time() - 60), keep=lambda *k: kept.append(k))
    runner.warm()
    wait_for(lambda: len(claude.runs()) == 2, "the resumed conversation was kept idle")
    assert "--resume" in claude.runs()[0]["argv"] and "--resume" not in claude.runs()[1]["argv"]
    assert kept == [("", 0.0)]
    runner.close()


def test_each_finished_request_saves_the_conversation_for_the_next_start_and_a_stop_forgets_it(claude):
    kept, events = [], Events()
    runner = ClaudeRunner(StubHost(), events, keep=lambda *k: kept.append(k))
    before = time.time()
    runner.start("open firefox")
    finished(runner, events)
    wait_for(lambda: kept, "nothing was saved")
    (session, at), = kept
    assert session == "sess-1" and before <= at <= time.time()
    claude.say([message(tool("observe")), {"pause": 30}, result()])
    runner.start("now search for weather")
    wait_for(lambda: len(claude.requests()) == 2, "never asked")
    runner.stop()
    wait_for(lambda: events[-1] == ("status", "Idle") and not runner.busy, f"never stopped: {list(events)}")
    assert kept[1:] == [("", 0.0)]  # and the stopped request's end does not save it again
    runner.close()


def test_a_fresh_conversation_forgets_the_one_saved_for_the_next_start(claude, monkeypatch):
    from do_it.linux.app import brains

    monkeypatch.setattr(brains, "CONTEXT_MAX", 50000)
    claude.say([used(60000, content=[text("Open.")]), result("Firefox is open.")])
    kept, events = [], Events()
    runner = ClaudeRunner(StubHost(), events, keep=lambda *k: kept.append(k))
    runner.start("open firefox")
    finished(runner, events)
    wait_for(lambda: len(claude.runs()) == 2, "no fresh process was started")
    assert kept == [("", 0.0)]
    runner.close()


def test_warming_claude_warms_the_second_look_too_so_the_first_standing_order_is_not_the_reviewers_first_request(claude):
    host = StubHost()
    runner = ClaudeRunner(host, Events())
    runner.warm()
    wait_for(lambda: claude.runs(), "warm() never started claude")
    assert host.reviewers_warmed == 1
    runner.close()


@linux_only
def test_the_host_warms_the_reviewer_of_claudes_acts_in_the_background(host, monkeypatch):
    warmed = []

    async def warm(actor):
        warmed.append(actor)

    monkeypatch.setattr(host.session.safeguard, "warm", warm)
    host.warm_reviewer()
    wait_for(lambda: warmed, "the reviewer was never warmed")
    assert warmed == ["claude"]
    host.new_task()  # a request warms it too, as before
    wait_for(lambda: len(warmed) == 2, "a request no longer warms it")


SCREEN = {"jpeg": "SU1BR0U=", "seq": 7, "label": "Listening", "mode": "drive", "tasks": [],
          "desk": {"on_screen": "workspace 1", "windows": ['firefox "Home" on 1 (focused, on screen)']}}


def test_the_first_screen_goes_with_the_request_so_the_model_needs_no_turn_to_look(claude):
    host, events = StubHost(SCREEN), Events()
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    finished(runner, events)
    (content,) = claude.contents()
    image, meta, request = content
    assert image == {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": SCREEN["jpeg"]}}
    assert json.loads(meta["text"][meta["text"].index("{"):]) == {k: v for k, v in SCREEN.items() if k != "jpeg"}
    assert "do_it_observe" in meta["text"]
    assert request == {"type": "text", "text": "open firefox"}, "the user's words stay whole, and last"
    assert host.calls.count("observe") == 1
    runner.close()


def test_the_request_stamp_says_whether_a_screen_went_with_it_and_what_the_wait_cost(claude, monkeypatch, tmp_path):
    log = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(log))
    for host, screen in ((StubHost(SCREEN), True), (StubHost(), False)):
        runner = ClaudeRunner(host, Events())
        runner.start("open firefox", started=time.monotonic())
        wait_for(lambda: claude.requests(), "no request")
        runner.close()
        claude.log.unlink()
    first, second = [r for r in timing_records(log) if r["kind"] == "claude_request"]
    assert first["screen"] is True and 0 <= first["screen_ms"] < 1000 and second["screen"] is False


@pytest.mark.parametrize("desk, screen, warmed", [("hyprland", False, 1), ("kde", True, 1), ("kde", False, 0)])
def test_warming_claude_starts_the_screen_capture_on_hyprland_or_when_always_listening_but_not_elsewhere(
        claude, monkeypatch, tmp_path, desk, screen, warmed):
    """Hyprland shows no share dialog, and an always-listening mic means a request is likely: the first request gets its
    screen. Elsewhere the first request starts the capture, because that may open a dialog."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("do_it.linux.desktop", lambda: desk)
    host = StubHost()
    runner = ClaudeRunner(host, Events())
    runner.warm(screen=screen)
    wait_for(lambda: claude.runs(), "warm() never started claude")
    assert host.screens_warmed == warmed
    runner.close()


@pytest.mark.parametrize("token_kind", ["remote_desktop", "screencast"])
def test_warming_claude_on_wayland_with_saved_portal_token_warms_screen(claude, monkeypatch, tmp_path, token_kind):
    from do_it.linux import portal

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.session_type", lambda: "wayland")
    portal._save_token(token_kind, "saved-token")
    host = StubHost()
    runner = ClaudeRunner(host, Events())
    runner.warm(screen=False)
    wait_for(lambda: claude.runs(), "warm() never started claude")
    assert host.screens_warmed == 1
    runner.close()

    monkeypatch.setattr("do_it.linux.session_type", lambda: "x11")
    host2 = StubHost()
    runner2 = ClaudeRunner(host2, Events())
    runner2.warm(screen=False)
    wait_for(lambda: len(claude.runs()) == 2, "warm() never started claude")
    assert host2.screens_warmed == 0
    runner2.close()


@linux_only
def test_the_host_starts_the_capture_before_any_request_and_a_first_call_does_not_start_it_twice(host, desktop):
    starts, hand, user = desktop
    assert host.screen_ready() is False
    host.warm_screen()
    wait_for(host.screen_ready, "the capture never started")
    host.call("observe")
    assert starts == [1]


@linux_only
def test_the_first_request_after_a_warm_start_carries_its_screen(claude, host, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    events = Events()
    runner = ClaudeRunner(host, events)
    runner.warm()
    wait_for(host.screen_ready, "the capture never started")
    runner.start("open firefox", time.monotonic())
    wait_for(lambda: claude.contents(), "claude never got the request")
    first = claude.contents()[0]
    assert isinstance(first, list) and first[0]["type"] == "image" and first[-1]["text"] == "open firefox"
    runner.close()


@linux_only
def test_the_host_has_a_screen_for_the_request_only_once_the_capture_runs(host):
    assert host.screen_ready() is False  # nothing has asked for the screen yet: the first request starts the capture
    host.call("observe")
    assert host.screen_ready() is True


def test_without_a_running_capture_the_request_is_plain_words_and_the_model_looks_itself(claude):
    host, events = StubHost(), Events()  # the first request of a session starts the capture, maybe with a dialog
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    finished(runner, events)
    assert claude.requests() == ["open firefox"] and "observe" not in host.calls
    runner.close()


def test_a_screen_that_cannot_be_had_leaves_the_request_as_plain_words(claude):
    host, events = StubHost(SCREEN), Events()
    host.observing = concurrent.futures.Future()
    host.observing.set_exception(ValueError("no screen frame"))
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    finished(runner, events)
    assert claude.requests() == ["open firefox"]
    runner.close()


def test_a_slow_screen_is_not_waited_for_and_never_sent_late(claude, monkeypatch):
    monkeypatch.setattr("do_it.linux.app.brains.SCREEN_WAIT_S", 0.15)
    host, events = StubHost(SCREEN), Events()
    host.observing = concurrent.futures.Future()  # the loop is busy: it answers after the wait
    runner = ClaudeRunner(host, events)
    t0 = time.monotonic()
    runner.start("open firefox")
    finished(runner, events)
    assert claude.requests() == ["open firefox"] and time.monotonic() - t0 < 3
    host.observing.set_result(SCREEN)  # too late: the request went on its own
    time.sleep(0.2)
    assert claude.requests() == ["open firefox"]
    runner.close()


def test_words_said_while_the_request_waits_for_its_screen_follow_it_in_order(claude):
    claude.say([TASK[0], message(tool("observe")), {"pause": 0.3}, RESULT, message(text("Done.")), result("Done.")])
    host, events = StubHost(SCREEN), Events()
    host.observing = concurrent.futures.Future()
    runner = ClaudeRunner(host, events)
    runner.start("open firefox", started=1.0)
    runner.start("make that chrome", started=2.0)
    assert claude.requests() == [] and runner.busy and host.steered == [2.0]
    host.observing.set_result(SCREEN)
    wait_for(lambda: len(claude.requests()) == 2, f"{claude.requests()}")
    first, second = claude.contents()
    assert first[-1]["text"] == "open firefox" and second == "The user said this while you were working on the task: make that chrome"
    finished(runner, events)
    runner.close()


def test_a_stop_while_the_request_waits_for_its_screen_means_it_is_never_written(claude):
    host, events = StubHost(SCREEN), Events()
    host.observing = concurrent.futures.Future()
    runner = ClaudeRunner(host, events)
    runner.start("delete everything", started=1.0)
    assert runner.busy
    runner.stop()
    assert not runner.busy and ("status", "Idle") in events and host.tasks[-1] == "end"
    host.observing.set_result(SCREEN)
    time.sleep(0.3)
    assert claude.requests() == [] and not claude.entries("in")
    runner.start("open firefox", started=time.monotonic())  # the next request is a new one
    finished(runner, events)
    assert claude.requests() == ["open firefox"] and isinstance(claude.contents()[0], list)
    runner.close()


def test_the_guide_says_the_first_screen_comes_with_the_request_and_what_to_do_when_it_does_not():
    from do_it.linux.app import brains

    guide = brains.GUIDE
    assert "first screen comes with the request" in guide and "does not, call do_it_observe once" in guide


def test_the_guide_prefers_open_and_focus_to_typing_into_a_launcher_and_the_mouse_to_shortcuts_in_chat_and_mail():
    from do_it.linux.app import brains

    guide = brains.GUIDE
    assert 'open "' in guide and 'focus "' in guide and "launcher" in guide and "workspace key" in guide
    assert "mouse" in guide and "chat or mail" in guide and "shortcut" in guide
    # read on every turn: the new lines replace the old advice, they do not pile on (3700: how sends go, from a live
    # session that asked for a go-ahead in words over and over)
    assert len(guide) < 3700


def test_the_act_tool_lists_open_and_focus_and_says_what_each_does():
    from do_it.mcp import Bridge, build

    (tool,) = [t for t in asyncio.run(build(Bridge(drive=True, session=None), "127.0.0.1", 0, http=True).list_tools())
               if t.name == "do_it_act"]
    text = tool.description
    assert 'open "app"' in text and 'focus "app or window title"' in text
    assert "never typing" in text or "no typing" in text
    assert "protected" in text and "terminal" in text


def test_a_request_while_busy_steers_the_same_session_at_its_next_step(claude):
    claude.say([TASK[0], message(tool("observe")), {"pause": 0.6}, RESULT, message(text("Done.")), result("Done.")])
    host, events = StubHost(), Events()
    runner = ClaudeRunner(host, events)
    runner.start("write to Jev")
    wait_for(lambda: ("status", "Thinking") in events and claude.requests(), "never started")
    runner.start("no, the other Jev", 0.0)
    assert runner.busy and not any(k == "error" for k, _ in events)  # not refused
    finished(runner, events)
    assert len(claude.runs()) == 1 and host.tasks == ["new", "end"]  # one task, one process
    assert len(host.steered) == 1  # the session was told the user spoke, not asked anew
    (steer,) = claude.absorbed()
    assert "no, the other Jev" in steer and "user" in steer.lower()  # said to be the user's, not tool output
    assert claude.requests()[0] == "write to Jev"
    assert kinds(events, "done") == ["Done."]  # picked up inside the running turn: one answer
    runner.close()


def test_words_that_cut_a_batch_reach_claude_at_once_with_which_lines_ran_and_which_were_cut(claude):
    claude.say([TASK[0], message(tool("observe")), {"pause": 0.6}, RESULT, message(text("Done.")), result("Done.")])
    host, events = StubHost(), Events()
    host.cut = "Ran: press super (ok); type \"firefox\" (ok). Cut: press enter."
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    wait_for(lambda: ("status", "Thinking") in events and claude.requests(), "never started")
    runner.start("no, chromium instead", time.monotonic())
    finished(runner, events)
    (steer,) = claude.absorbed()
    assert "no, chromium instead" in steer and "cut" in steer.lower()
    assert 'Ran: press super (ok); type "firefox" (ok). Cut: press enter.' in steer
    runner.close()


def test_words_that_cut_nothing_carry_no_note_of_a_cut(claude):
    claude.say([TASK[0], message(tool("observe")), {"pause": 0.6}, RESULT, message(text("Done.")), result("Done.")])
    host, events = StubHost(), Events()
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    wait_for(lambda: ("status", "Thinking") in events and claude.requests(), "never started")
    runner.start("and then mail", time.monotonic())
    finished(runner, events)
    (steer,) = claude.absorbed()
    assert "cut" not in steer.lower() and "Ran:" not in steer
    runner.close()


def test_words_that_arrive_after_the_last_step_run_as_the_next_turn_and_the_runner_stays_busy_until_then(claude):
    claude.say([message(text("ok")), {"pause": 0.4}, result("ok")])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("first")
    wait_for(lambda: claude.requests(), "never started")
    runner.start("also this")
    finished(runner, events)
    wait_for(lambda: len(kinds(events, "done")) == 2 and not runner.busy, f"{list(events)}")
    assert kinds(events, "done")[-1].startswith("Handled:")
    runner.close()


def test_claude_reports_why_a_task_failed(claude):
    claude.say([result("Credit balance is too low", subtype="error_during_execution", is_error=True)])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("x")
    finished(runner, events)
    assert events[-1] == ("error", "Credit balance is too low")
    runner.close()


def test_claude_dying_mid_task_is_an_error_forgets_the_session_and_the_next_request_restarts_it(claude, monkeypatch):
    runner = ClaudeRunner(StubHost(), Events())
    runner.session_id = "stale"
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "1")
    events = Events()
    runner.emit = events
    runner.start("x")
    finished(runner, events)
    assert events[-1][0] == "error" and "exit 1" in events[-1][1]
    assert runner.session_id is None
    monkeypatch.delenv("FAKE_CLAUDE_EXIT")
    claude.say([result("Back.")])
    runner.start("y")
    wait_for(lambda: ("done", "Back.") in events, f"{list(events)}")
    assert len(claude.runs()) == 3  # the stale session, once more without it, then the next request
    runner.close()


def test_a_claude_that_dies_while_idle_comes_back_up_but_one_that_cannot_start_does_not_loop(claude, monkeypatch):
    monkeypatch.setattr(ClaudeRunner, "STABLE_S", 0.0)
    runner = ClaudeRunner(StubHost(), Events())
    runner.warm()
    wait_for(lambda: claude.runs(), "never started")
    os.kill(runner.proc.pid, signal.SIGKILL)
    wait_for(lambda: len(claude.runs()) == 2, "never came back")
    runner.close()

    monkeypatch.setattr(ClaudeRunner, "STABLE_S", 60.0)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(claude.log.with_name("log2")))
    again = ClaudeRunner(StubHost(), Events())
    again.warm()
    wait_for(lambda: again.proc is not None, "never started")
    os.kill(again.proc.pid, signal.SIGKILL)
    wait_for(lambda: again.proc is None, "the dead process was kept")
    time.sleep(0.3)
    assert again.proc is None  # it died young: left for the next request, not respawned in a loop
    again.close()


def test_a_claude_that_keeps_dying_while_idle_is_brought_back_a_few_times_and_then_left_for_the_next_request(claude, monkeypatch):
    monkeypatch.setattr(ClaudeRunner, "STABLE_S", 0.0)
    monkeypatch.setattr(ClaudeRunner, "RESTARTS", 2)
    runner = ClaudeRunner(StubHost(), Events())
    runner.warm()
    for n in (1, 2, 3):
        wait_for(lambda: len(claude.runs()) == n and runner.proc is not None, f"run {n} never started")
        os.kill(runner.proc.pid, signal.SIGKILL)
    wait_for(lambda: runner.proc is None, "the dead process was kept")
    time.sleep(0.3)
    assert runner.proc is None and len(claude.runs()) == 3  # the first, and two restarts
    events = Events()
    runner.emit = events
    claude.say([result("Back.")])
    runner.start("open firefox")  # a request starts it again, and counts afresh
    wait_for(lambda: ("done", "Back.") in events, f"{list(events)}")
    runner.close()


def test_a_session_that_no_longer_exists_does_not_lose_the_request(claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_NO_SESSION", "1")
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.session_id = "gone"
    claude.say([result("Opened.")])
    runner.start("open firefox")
    wait_for(lambda: ("done", "Opened.") in events, f"{list(events)}")
    first, second = claude.runs()
    assert "--resume" in first["argv"] and "--resume" not in second["argv"]
    assert claude.requests() == ["open firefox"] and not any(k == "error" for k, _ in events)
    runner.close()


def test_a_second_failure_without_a_session_to_resume_is_an_error_not_another_retry(claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "1")
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.session_id = "gone"
    runner.start("open firefox")
    wait_for(lambda: any(k == "error" for k, _ in events), f"{list(events)}")
    assert len(claude.runs()) == 2  # once with the session, once without
    runner.close()


def test_claude_that_is_not_installed_says_so_on_a_request_but_not_when_warming(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setenv("HOME", str(tmp_path))  # no ~/.local/bin/claude either
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.warm()
    assert events == []
    runner.start("x")
    assert events[0][0] == "error" and "not installed" in events[0][1]


def test_stop_interrupts_the_turn_and_leaves_the_process_warm_for_the_next_request(claude):
    claude.say([message(tool("observe")), {"pause": 30}, result()])
    host, events = StubHost(), Events()
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    wait_for(lambda: claude.requests(), "never started")
    t0 = time.monotonic()
    runner.stop()
    wait_for(lambda: events[-1] == ("status", "Idle") and not runner.busy, f"never stopped: {list(events)}")
    assert time.monotonic() - t0 < 1.0
    assert [m["request"]["subtype"] for m in claude.inputs() if m["type"] == "control_request"] == ["interrupt"]
    assert host.calls == ["stop"] and host.tasks == ["new", "end"]
    assert not any(k in ("done", "error") for k, _ in events)
    claude.say([result("Again.")])
    runner.start("again")
    wait_for(lambda: ("done", "Again.") in events, f"{list(events)}")
    assert len(claude.runs()) == 1  # still the same process
    runner.close()


def test_a_request_made_while_a_stop_is_settling_runs_after_it(claude):
    claude.say([message(tool("observe")), {"pause": 30}, result()])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("first")
    wait_for(lambda: claude.requests(), "never started")
    claude.say([result("Second.")])
    runner.stop()
    runner.start("second")
    wait_for(lambda: ("done", "Second.") in events, f"{list(events)}")
    assert claude.requests() == ["first", "second"] and len(claude.runs()) == 1
    runner.close()


def test_stop_ends_a_claude_that_still_has_words_queued_instead_of_running_them(claude):
    """An interrupt leaves messages still queued to run as the next turn: after a stop nothing may act."""
    claude.say([TASK[0], message(tool("observe")), {"pause": 30}, result()])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("first")
    wait_for(lambda: claude.requests(), "never started")
    runner.start("and this")
    wait_for(lambda: len(claude.requests()) == 2, "the steer never arrived")
    pid = runner.proc.pid
    runner.stop()
    wait_for(lambda: events[-1] == ("status", "Idle") and not runner.busy, f"{list(events)}")

    def gone():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True

    wait_for(gone, "claude kept running with the user's words queued")
    claude.say([result("Fresh.")])
    runner.start("next")
    wait_for(lambda: ("done", "Fresh.") in events, f"{list(events)}")
    assert runner.proc is None or runner.proc.pid != pid
    assert claude.runs()[-1]["argv"][claude.runs()[-1]["argv"].index("--resume") + 1] == "sess-1"
    runner.close()


def test_stop_kills_a_claude_that_does_not_answer_the_interrupt(claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_IGNORE_INTERRUPT", "1")
    monkeypatch.setattr(ClaudeRunner, "STOP_GRACE_S", 0.2)
    claude.say([{"hang": 1}])
    monkeypatch.setenv("FAKE_CLAUDE_HANG", str(claude.pid))
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    wait_for(lambda: claude.pid.exists() and claude.pid.read_text(), "claude never started")
    child = int(claude.pid.read_text())
    runner.stop()
    wait_for(lambda: events[-1] == ("status", "Idle") and not runner.busy, f"never stopped: {list(events)}")

    def gone():  # the sleep it started dies with the group
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True

    wait_for(gone, "the child process survived stop")
    assert not any(k == "done" for k, _ in events)
    runner.close()


def test_close_ends_the_process_group_and_removes_the_config(claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_HANG", str(claude.pid))
    claude.say([{"hang": 1}])
    runner = ClaudeRunner(StubHost(), Events())
    runner.start("open firefox")
    wait_for(lambda: claude.pid.exists() and claude.pid.read_text(), "claude never started")
    child = int(claude.pid.read_text())
    runner.close()

    def gone():
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True

    wait_for(gone, "the child process survived close")
    assert not list(claude.tmp.iterdir())


# ----------------------------------------------------------------------- host


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    """A desktop that captures a fixed frame and records input instead of sending it."""
    from do_it.capture.capturer import Capturer
    from do_it.server.session import Session
    from do_it.types import DisplayGeometry, Frame

    monkeypatch.chdir(tmp_path)
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    starts, hand, user = [], Recorder(), QuietUser()
    monkeypatch.setattr("do_it.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("do_it.capture.backends.make_backend", lambda *_: None)
    monkeypatch.setattr("do_it.linux.portal.close_shared", lambda: None)

    def start(self):
        starts.append(1)
        self.ring.push(Frame(frame()[13:], 128, 96, 0, display=display))
        return self

    async def start_drive(self):
        self.monitor, self.input = user, hand
        self.port.use(hand)

    monkeypatch.setattr(Capturer, "start", start)
    monkeypatch.setattr(Capturer, "stop", lambda self: None)
    monkeypatch.setattr(Session, "start_drive", start_drive)
    return starts, hand, user


@pytest.fixture
def host(desktop):
    h = Host(Config(provider="fake", decider="fake"))
    yield h
    h.close()


@linux_only
def test_host_serves_the_tools_on_loopback_behind_a_random_token(host):
    config = host.mcp_config()["mcpServers"]["do-it"]
    assert len(host.token) == 48 and config["headers"] == {"Authorization": "Bearer " + host.token}
    assert config["url"] == f"http://127.0.0.1:{host.port}/mcp"
    probe = dict(url=config["url"], json={}, headers={"Accept": "application/json, text/event-stream"})
    assert httpx.post(**probe).status_code == 401
    assert httpx.post(**{**probe, "headers": {**probe["headers"], "Authorization": "Bearer " + "x" * 48}}).status_code == 401
    assert "DO_IT_MCP_TOKEN" not in os.environ


@linux_only
def test_host_shares_one_session_between_mcp_tools_and_its_own_calls(host, desktop):
    starts, hand, user = desktop
    config = host.mcp_config()["mcpServers"]["do-it"]

    async def over_mcp():
        auth = httpx.AsyncClient(headers=config["headers"])
        async with auth, streamable_http_client(config["url"], http_client=auth) as (r, w, _):
            async with ClientSession(r, w) as client:
                await client.initialize()
                names = {t.name for t in (await client.list_tools()).tools}
                await client.call_tool("do_it_act", {"lines": ["click 2 3"]})
                return names

    assert (host.call("observe"))["mode"] == "drive"
    host.new_task()  # the user asked, as ClaudeRunner.start does before Claude can act
    names = asyncio.run(over_mcp())
    assert {"do_it_observe", "do_it_act", "do_it_stop"} <= names
    assert [e.kind for e in hand.posted if e.kind != "sleep"][-2:] == ["mouse_down", "mouse_up"]
    assert len(starts) == 1  # one capture, so one screen-share dialog, for every caller
    assert host.call("stop") == {"stopped": True}


@linux_only
def test_host_close_releases_everything(desktop):
    starts, hand, user = desktop
    host = Host(Config(provider="fake", decider="fake"))
    host.call("observe")
    host.close()
    assert user.stopped and not host.thread.is_alive()
    with pytest.raises(RuntimeError):
        host.call("observe")
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{host.port}/mcp")


class Watcher:
    """What the input watch reads from: the test feeds it the user's keys and mouse."""

    def __init__(self):
        self.feed = None
        self.fails = None

    def __call__(self, feed):
        if self.fails:
            raise RuntimeError(self.fails)
        self.feed = feed
        return self

    name = "fake"

    def run(self):
        pass

    def stop(self):
        pass


@pytest.fixture
def watcher(monkeypatch):
    w = Watcher()
    monkeypatch.setattr("do_it.linux.monitor.make_reader", w)
    return w


@linux_only
def test_host_watches_the_keyboard_before_any_screen_action(desktop, watcher):
    starts, hand, user = desktop
    stops = []
    host = Host(Config(provider="fake", decider="fake"), on_escape=stops.append)
    try:
        assert watcher.feed is not None and not starts and not hand.posted
        t = time.monotonic()
        watcher.feed("key_down", "escape", False, t)
        watcher.feed("key_down", "escape", False, t + 0.1)
        wait_for(lambda: stops, "Esc twice with no task running did not reach the app")
        assert [c.source.name for c in stops] == ["ESC_TWICE"] and not starts
    finally:
        host.close()


@linux_only
def test_with_no_task_running_our_own_keys_and_a_nudge_change_nothing(desktop, watcher):
    stops = []
    host = Host(Config(provider="fake", decider="fake"), on_escape=stops.append)
    try:
        before = host.session.authority.state
        t = time.monotonic()
        watcher.feed("key_down", "escape", True, t)  # Do It's own, as the reader tags them
        watcher.feed("key_down", "escape", True, t + 0.1)
        watcher.feed("mouse_move", None, False, t + 0.2)
        watcher.feed("key_down", "a", False, t + 0.3)
        host.call("tasks")  # whatever was queued on the host's loop has run
        assert host.session.authority.state == before and not stops
    finally:
        host.close()


@linux_only
def test_without_access_to_the_input_devices_the_first_screen_action_says_why_and_nothing_goes_live(monkeypatch, tmp_path, watcher):
    monkeypatch.chdir(tmp_path)
    watcher.fails = "evdev: no access to /dev/input"
    opened = []
    monkeypatch.setattr("do_it.linux.inject.make_live_backend", lambda: opened.append(1))
    host = Host(Config(provider="fake", decider="fake"))
    try:
        assert host.session.monitor is None
        with pytest.raises(ValueError, match=r"cannot watch the keyboard and mouse .*no access to /dev/input.*input group"):
            host.call("observe")
        assert not opened and host.session.input is None
    finally:
        host.close()


def wedge(host, seconds):
    """Keep the host's loop busy, as a slow portal call or a stuck act would."""
    busy = threading.Event()
    host.loop.call_soon_threadsafe(lambda: (busy.set(), time.sleep(seconds)))
    assert busy.wait(2)


@linux_only
def test_host_close_gives_up_on_a_stuck_loop_within_a_few_seconds(desktop):
    host = Host(Config(provider="fake", decider="fake"))
    wedge(host, 4.5)
    t0 = time.monotonic()
    host.close()
    took = time.monotonic() - t0
    host.thread.join(10)
    assert took < 4, f"close waited {took:.1f} s on a stuck loop"


@linux_only
def test_claude_stop_does_not_wait_on_a_busy_host(claude, host, monkeypatch):
    claude.say([message(tool("observe")), {"pause": 30}, result()])
    events = Events()
    runner = ClaudeRunner(host, events)
    runner.start("open firefox")
    wait_for(lambda: claude.requests(), "claude never started")
    wedge(host, 2)
    t0 = time.monotonic()
    runner.stop()
    assert time.monotonic() - t0 < 0.5
    wait_for(lambda: events[-1] == ("status", "Idle") and not runner.busy, f"never stopped: {list(events)}")
    runner.close()


# ------------------------------------------------------------------ live mode


def scripted_live(monkeypatch, script):
    backends = []

    def make(spec, cfg, **kw):
        backends.append(FakeLiveBackend(script=script, silence_ms=kw.get("silence_ms", 300)))
        backends[-1].name = "stand-in"  # a "fake:" backend counts as scripted and may not act outside dry-run
        return backends[-1]

    monkeypatch.setattr("do_it.live.make_backend", make)
    return backends


def speak(runner):
    for chunk in (tone(0.6), silence(0.5)):
        for i in range(0, len(chunk), 1920):
            runner.feed_audio(chunk[i : i + 1920])
            time.sleep(0.02)


def wait_for(cond, what, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(what)


@linux_only
def test_live_runner_listens_speaks_acts_and_stops(host, desktop, monkeypatch):
    starts, hand, user = desktop
    backends = scripted_live(monkeypatch, [[("say", {"text": "On it"})], [("act", {"lines": ["press enter"]})]])
    events, voice = Events(), []
    runner = LiveRunner(host, events, provider="fake:test", on_audio=voice.append)
    runner.start("")
    wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
    assert runner.busy and starts == [1]
    speak(runner)
    wait_for(lambda: ("say", "On it") in events, f"no say: {list(events)}")
    speak(runner)
    wait_for(lambda: ("step", "Pressed enter") in events, f"no step: {list(events)}")
    wait_for(lambda: ("status", "Acting") in events, f"never acting: {list(events)}")
    assert all(a != b for a, b in zip(events, events[1:]))  # no status is repeated
    wait_for(lambda: any(e.kind == "key_down" for e in hand.posted), "enter never pressed")
    host.loop.call_soon_threadsafe(host.listener, HEADER.pack(3, 0, 1) + b"\1\0")  # agent voice
    wait_for(lambda: voice == [b"\1\0"], "agent audio not forwarded")
    runner.stop()
    wait_for(lambda: events[-1] == ("status", "Idle"), f"stop never finished: {list(events)}")
    assert events[-2] == ("ended", "")
    assert not runner.busy and host.session.live is None and "live_act" not in vars(host.session)
    assert backends[0].results[0][0] == "say"


@linux_only
def test_live_runner_can_start_again_after_a_stop(host, desktop, monkeypatch):
    starts, _, _ = desktop
    scripted_live(monkeypatch, [])
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    for _ in range(2):
        events.clear()
        runner.start("")
        wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
        runner.stop()
    assert starts == [1]  # still the same screen share


@linux_only
def test_live_runner_never_makes_its_caller_wait_on_a_busy_host(host, desktop, monkeypatch):
    scripted_live(monkeypatch, [])
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    runner.start("")
    wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
    wedge(host, 2)
    t0 = time.monotonic()
    runner.start("what time is it")  # typed to the running session
    runner.stop()
    assert time.monotonic() - t0 < 0.5
    wait_for(lambda: events[-1] == ("status", "Idle"), f"stop never finished: {list(events)}")
    assert host.session.live is None and not runner.busy


@linux_only
def test_live_runner_started_again_right_after_a_stop_keeps_the_new_session(host, desktop, monkeypatch):
    scripted_live(monkeypatch, [])
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    runner.start("")
    wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
    events.clear()
    runner.stop()
    runner.start("")
    wait_for(lambda: ("status", "Listening") in events, f"never listening again: {list(events)}")
    time.sleep(0.5)
    assert runner.busy and host.session.live is not None
    assert events[-1] == ("status", "Listening"), list(events)


@linux_only
def test_live_started_with_no_words_opens_no_request(host, desktop, monkeypatch):
    from do_it.control import REFUSALS, Grant, Phase, Refused

    scripted_live(monkeypatch, [])
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    runner.start("")
    wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
    assert host.session.authority.post(Grant()).lease == Refused(REFUSALS[Phase.IDLE])
    runner.stop()


@linux_only
def test_live_runner_reports_a_session_that_cannot_start(host, desktop, monkeypatch):
    def broken(spec, cfg, **kw):
        raise ValueError("no way")

    monkeypatch.setattr("do_it.live.make_backend", broken)
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    runner.start("")
    events.wait("error")
    assert events[-1] == ("error", "no way") and not runner.busy


@linux_only
def test_live_runner_stopped_while_connecting_leaves_no_session_behind(host, desktop, monkeypatch):
    entered, release, backends = [], [], []

    class Slow(FakeLiveBackend):
        closed = False

        async def connect(self, system, tools):
            entered.append(1)
            while not release:
                await asyncio.sleep(0.01)
            await super().connect(system, tools)

        async def close(self):
            self.closed = True
            await super().close()

    def make(spec, cfg, **kw):
        backends.append(Slow(script=[]))
        backends[-1].name = "stand-in"
        return backends[-1]

    monkeypatch.setattr("do_it.live.make_backend", make)
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    runner.start("")
    wait_for(lambda: entered, "never connecting")
    runner.stop()
    release.append(1)
    wait_for(lambda: backends[0].closed and host.session.live is None, "the live session outlived stop")
    assert ("status", "Listening") not in events and not runner.busy


@linux_only
def test_live_runner_reports_and_cleans_up_a_session_that_ended_by_itself(host, desktop, monkeypatch):
    backends = scripted_live(monkeypatch, [])
    events = Events()
    runner = LiveRunner(host, events, provider="fake:test")
    runner.start("")
    wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
    host.loop.call_soon_threadsafe(backends[0].q.put_nowait, LiveEvent("closed"))
    events.wait("error")
    assert events[-2:] == [("ended", ""), ("error", "live session closed")] and not runner.busy
    wait_for(lambda: host.session.live is None and host.listener is None, "the dead session was left in place")


def test_live_runner_without_a_gemini_key_says_how_to_add_one(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    host, events = StubHost(), Events()
    runner = LiveRunner(host, events)
    runner.start("hello")
    assert events[0][0] == "error" and "GEMINI_API_KEY" in events[0][1]
    assert not runner.busy and host.calls == []  # nothing was captured


def test_live_runner_takes_a_key_without_touching_the_environment(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    host = StubHost()
    host.cfg = Config()
    LiveRunner(host, Events(), api_key="from-settings")
    assert host.cfg.api_key("gemini") == "from-settings" and host.cfg.api_key("openai") is None
    assert "GEMINI_API_KEY" not in os.environ


def wire_all(runner, *events):
    for kind, data in events:
        runner.wire(json.dumps({"type": kind, "data": data}))


def test_live_runner_shows_what_the_user_said_and_ends_a_turn_when_the_models_turn_ends():
    events = Events()
    runner = LiveRunner(StubHost(), events)
    wire_all(runner,
             ("live.activity", {"who": "user", "active": True}),
             ("live.transcript", {"role": "user", "text": "open the", "final": False}),
             ("live.transcript", {"role": "user", "text": "open the downloads folder", "final": False}),
             ("live.activity", {"who": "user", "active": False}),
             ("live.transcript", {"role": "agent", "text": "Opening it.", "final": True}),
             ("live.activity", {"who": "agent", "active": False}))
    assert list(events) == [("status", "Listening"), ("status", "Thinking"), ("you", "open the downloads folder"),
                            ("say", "Opening it."), ("turn_end", "")]


def test_live_runner_says_what_was_heard_even_when_the_service_never_marks_it_final():
    """Gemini sends the user's words in pieces and does not always say the last one is final: the first thing the
    model does with them is the sign they are complete."""
    events = Events()
    runner = LiveRunner(StubHost(), events)
    wire_all(runner,
             ("live.transcript", {"role": "user", "text": "what is the weather", "final": False}),
             ("live.transcript", {"role": "agent", "text": "Sunny.", "final": False}),
             ("live.transcript", {"role": "agent", "text": "Sunny.", "final": True}))
    assert kinds(events, "you") == ["what is the weather"] and kinds(events, "say") == ["Sunny."]
    assert [k for k, _ in events].index("you") < [k for k, _ in events].index("say")


def test_live_runner_puts_what_was_heard_before_the_steps_it_led_to_and_says_each_utterance_once():
    events = Events()
    runner = LiveRunner(StubHost(), events)
    wire_all(runner,
             ("live.transcript", {"role": "user", "text": "open", "final": False}),
             ("live.transcript", {"role": "user", "text": "open it", "final": True}),
             ("live.transcript", {"role": "agent", "text": "Opening.", "final": False}),
             ("live.activity", {"who": "agent", "active": False, "interrupted": True}),
             ("live.activity", {"who": "user", "active": True}),
             ("live.transcript", {"role": "user", "text": "no, mail", "final": False}),
             ("live.activity", {"who": "user", "active": True}))
    assert kinds(events, "you") == ["open it", "no, mail"]
    assert [k for k, _ in events if k in ("you", "turn_end")] == ["you", "turn_end", "you"]


def test_live_runner_tells_the_speaker_when_a_reply_ends_or_a_session_starts():
    ended = []
    runner = LiveRunner(StubHost(), Events(), on_reply_end=lambda: ended.append(1))
    for kind, data in (("live.activity", {"who": "user", "active": True}),
                       ("live.activity", {"who": "agent", "active": False, "interrupted": True}),
                       ("live.activity", {"who": "agent", "active": False}),
                       ("live.state", {"on": True})):
        runner.wire(json.dumps({"type": kind, "data": data}))
    assert len(ended) == 3


def test_what_live_find_points_at_is_ringed_on_the_overlay_for_its_own_short_time():
    from types import SimpleNamespace

    from do_it.ink import Ink, Ring
    from do_it.types import DisplayGeometry, Frame

    shown = []

    class Canvas:
        def show(self, scene, views):
            shown.append(scene)

    clock = [100.0]
    host = StubHost()
    host.ink = Ink(Canvas(), clock=lambda: clock[0])
    frame = Frame(b"", 1280, 800, 0.0, display=DisplayGeometry(1, 0, 0, 1280, 800))
    host.session = SimpleNamespace(ring=SimpleNamespace(newest=lambda: frame))
    runner = LiveRunner(host, Events())
    data = {"shape": "circle", "params": {"x": 386, "y": 286, "w": 28, "h": 28}, "color": "#4285ff", "ttl_ms": 900}
    runner.wire(json.dumps({"type": "ink.draw", "data": data}))
    ring = shown[-1].items[0]
    assert ring.mark == Ring((400.5, 300.5), 14) and abs(ring.until - 100.9) < 1e-9
    assert not shown[-1].alive(101.0).items


# -------------------------------------------------------------------- the question


class Overlay:
    answers = True

    def __init__(self):
        self.bubble = None

    def show(self, scene, views):
        self.bubble = views.bubble


@linux_only
@pytest.mark.parametrize("yes", [True, False])
def test_the_apps_answer_reaches_the_act_that_asked(desktop, monkeypatch, yes):
    from do_it.control import Phase
    from do_it.ink import Ink
    from do_it.safety.consequence import Where

    starts, hand, user = desktop
    monkeypatch.setattr(Session, "where", lambda self, point: Where("slack", "general - Slack"))
    overlay = Overlay()
    host = Host(Config(provider="fake", decider="fake", consequences="ask"), ink=Ink(overlay))
    try:
        host.call("observe")
        host.new_task()
        work = host.post("act", lines=['click 2 3 "Send"'])
        wait_for(lambda: overlay.bubble is not None and overlay.bubble.answerable and host.session.authority.state.phase is Phase.CONFIRMING,
                 "no question")
        host.answer(yes, overlay.bubble.ticket)

        async def look():
            from dataclasses import replace

            s = host.session
            s.ring.push(replace(s.ring.newest(), t=s.clock.now()))

        while not work.done():
            host.run(look)  # the capture feed: the same screen again
            time.sleep(0.03)
        out = work.result()
        assert (out == ['click 2 3 "Send" (ok)']) is yes and any(e.kind == "mouse_down" for e in hand.posted) is yes
    finally:
        host.close()


@linux_only
@pytest.mark.parametrize("answer", ["yes", "no", "none"])
def test_a_long_request_waits_for_the_users_yes_to_go_on_and_otherwise_stops(desktop, monkeypatch, answer):
    from do_it.control import Phase, Source
    from do_it.ink import Ink

    starts, hand, user = desktop
    monkeypatch.setattr("do_it.server.session.CHECKPOINT_ACTS", 2)
    overlay, stops = Overlay(), []
    host = Host(Config(provider="fake", decider="fake", confirm_timeout_s=0.5 if answer == "none" else 30),
                ink=Ink(overlay), on_escape=stops.append)
    try:
        host.call("observe")
        host.new_task()
        host.call("act", lines=["click 2 3"])
        host.call("act", lines=["click 4 5"])
        assert overlay.bubble is None  # the first CHECKPOINT_ACTS acts ask nothing
        clicks = len([e for e in hand.posted if e.kind == "mouse_down"])
        work = host.post("act", lines=["click 6 7"])
        wait_for(lambda: overlay.bubble is not None and overlay.bubble.answerable, "no question")
        assert overlay.bubble.text == "2 steps so far. Keep going?"
        assert len([e for e in hand.posted if e.kind == "mouse_down"]) == clicks  # nothing acts while it asks
        if answer != "none":
            host.answer(answer == "yes", overlay.bubble.ticket)
        if answer == "yes":
            assert work.result(5) == ["click 6 7 (ok)"] and not stops
            assert len([e for e in hand.posted if e.kind == "mouse_down"]) == clicks + 1
        else:
            with pytest.raises(ValueError, match="did not go on after 2 steps"):
                work.result(5)
            assert [c.source for c in stops] == [Source.CHECKPOINT]  # the app stops the brain, as for Stop
            assert host.session.authority.state.phase is Phase.STOPPED
            assert len([e for e in hand.posted if e.kind == "mouse_down"]) == clicks
    finally:
        host.close()


# ------------------------------------------------------------------ Esc twice


def new_frame(host):
    from do_it.types import DisplayGeometry, Frame

    async def push():
        s = host.session
        s.ring.push(Frame(frame(color="black")[13:], 128, 96, s.clock.now(), display=DisplayGeometry(1, 0, 0, 128, 96, 1)))

    host.run(push)


def escape_twice(host, source=None):
    """What the keyboard watcher does when the user presses Esc twice (or when it dies), from its own thread."""
    from do_it.control import Cause, Interrupt, Source

    host.session.on_input(Cause(Interrupt.STOP, source or Source.ESC_TWICE, time.monotonic()))


@linux_only
def test_esc_twice_in_the_app_ends_the_task_and_the_next_task_drives_again(claude, desktop):
    starts, hand, user = desktop
    escaped = threading.Event()
    host = Host(Config(provider="fake", decider="fake"), on_escape=lambda cause: escaped.set())
    try:
        host.call("observe")
        escape_twice(host)
        assert escaped.wait(2), "the app was not told"
        with pytest.raises(ValueError, match="Esc twice") as refused:
            host.call("act", lines=["click 2 3"])
        assert "/mcp" not in str(refused.value)  # the app has no MCP server to reconnect
        runner = ClaudeRunner(host, Events())
        runner.start("open firefox")  # the next task, without restarting the app
        new_frame(host)  # a stop waits for a frame taken after it; the real capture keeps sending them
        host.call("act", lines=["click 2 3"])
        assert any(e.kind == "mouse_down" for e in hand.posted)
        finished(runner, runner.emit)
        runner.close()
    finally:
        host.close()


@linux_only
def test_once_the_users_task_ends_no_brain_takes_the_hands(claude, desktop):
    from do_it.control import REFUSALS, Grant, Phase, Refused

    host = Host(Config(provider="fake", decider="fake"))
    try:
        host.call("observe")
        runner = ClaudeRunner(host, Events())
        runner.start("open firefox")
        finished(runner, runner.emit)
        assert host.session.authority.post(Grant()).lease == Refused(REFUSALS[Phase.IDLE])
        runner.close()
    finally:
        host.close()


@linux_only
def test_a_keyboard_watcher_that_died_keeps_the_app_from_driving(claude, desktop):
    starts, hand, user = desktop
    host = Host(Config(provider="fake", decider="fake"))
    try:
        host.call("observe")
        from do_it.control import Source

        escape_twice(host, Source.WATCHER_DIED)  # Esc twice is deaf now
        runner = ClaudeRunner(host, Events())
        runner.start("open firefox")
        finished(runner, runner.emit)
        runner.close()
        with pytest.raises(ValueError, match="dead keyboard watcher"):
            host.call("act", lines=["click 2 3"])
        assert hand.posted == []
    finally:
        host.close()


@linux_only
def test_esc_twice_stops_the_running_claude_task(claude, desktop, monkeypatch):
    from do_it.linux.app.ui import RealBackends, Settings

    monkeypatch.setenv("FAKE_CLAUDE_HANG", str(claude.pid))
    claude.say([{"hang": 1}])
    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    monkeypatch.setattr("do_it.linux.app.voice.make_transcriber", lambda *a, **k: lambda pcm: "")
    events = Events()
    backends = RealBackends(Settings(), events, lambda pcm: None, None)
    try:
        runner = backends.runner("claude")
        runner.start("open firefox")
        wait_for(lambda: claude.pid.exists() and claude.pid.read_text(), "claude never started")
        backends.host.call("observe")
        escape_twice(backends.host)
        wait_for(lambda: not runner.busy and events[-1] == ("status", "Idle"), f"still running: {list(events)}")
    finally:
        backends.close()


def stop_button(backends):
    """DoItApp.on_stop."""
    from do_it.control import Cause, Interrupt, Source

    backends.interrupt(Cause(Interrupt.STOP, Source.STOP_BUTTON))
    backends.runner("claude").stop()


@linux_only
@pytest.mark.parametrize("stop", [lambda backends: escape_twice(backends.host), stop_button], ids=["esc twice", "stop button"])
def test_a_stop_ends_claude_once_and_then_stays_quiet(claude, desktop, monkeypatch, tmp_path, stop):
    from do_it.linux.app.ui import RealBackends, Settings

    timing, escapes, kills = tmp_path / "timing.jsonl", [], []
    escaped, kill = RealBackends.escaped, ClaudeRunner.kill
    monkeypatch.setenv("DO_IT_TIMING", str(timing))
    monkeypatch.setenv("FAKE_CLAUDE_HANG", str(claude.pid))
    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    monkeypatch.setattr(RealBackends, "escaped", lambda self, cause: (escapes.append(1), escaped(self, cause)))
    monkeypatch.setattr(ClaudeRunner, "kill", staticmethod(lambda proc, sig: (kills.append(sig), kill(proc, sig))))
    claude.say([{"hang": 1}])
    events = Events()
    backends = RealBackends(Settings(), events, lambda pcm: None, None)
    try:
        runner = backends.runner("claude")
        runner.start("open firefox")
        wait_for(lambda: claude.pid.exists() and claude.pid.read_text(), "claude never started")
        backends.host.call("observe")
        stop(backends)
        wait_for(lambda: not runner.busy and events[-1] == ("status", "Idle"), f"still running: {list(events)}")
        time.sleep(1)
        interrupts = sum(r["kind"] == "interrupt" for r in timing_records(timing))
        seen = dict(interrupts=interrupts, escapes=len(escapes), sigterms=kills.count(signal.SIGTERM),
                    log_bytes=timing.stat().st_size)
        assert seen["interrupts"] <= 3 and seen["escapes"] <= 3 and seen["log_bytes"] < 10_000, seen
        asked = [m for m in claude.inputs() if m["type"] == "control_request"]
        assert len(asked) == 1 and not kills, (seen, kills)
    finally:
        backends.close()


FIREFOX = [
    [("act", {"lines": ["press super", 'type "firefox"', "press enter", "wait 100"]}),
     ("act", {"lines": ["press super+4"]}),
     ("act", {"lines": ["press ctrl+l", 'type "weather in Dubai"', "press enter"]})],
]
DESK = {"desk": {"on_screen": "workspace 4", "windows": ['firefox "Mozilla Firefox" on 4 (focused, newest, on screen)']}}


def hold_and_speak(runner):
    runner.talk(True)
    speak(runner)
    runner.talk(False)


@linux_only
def test_live_runner_opens_firefox_and_searches_the_weather(host, desktop, monkeypatch, tmp_path):
    from do_it.linux.app import open_log
    from do_it.server.session import Session

    starts, hand, user = desktop
    monkeypatch.setattr(Session, "desk", lambda self, keys: DESK)
    log = tmp_path / "home" / ".do-it" / "app.log"
    handler = open_log(log)
    try:
        backends = scripted_live(monkeypatch, FIREFOX)
        events = Events()
        runner = LiveRunner(host, events, provider="fake:test", api_key="AIza-not-a-real-key")
        runner.start("")
        wait_for(lambda: ("status", "Listening") in events, f"never listening: {list(events)}")
        hold_and_speak(runner)
        wait_for(lambda: len(backends[0].results) == 3, f"not every act answered: {backends[0].results}")
        runner.start("thanks")  # typed in the panel: the fake model answers "ok"
        wait_for(lambda: ("say", "ok") in events, f"no reply: {list(events)}")
        runner.stop()
        wait_for(lambda: events[-1] == ("status", "Idle"), f"stop never finished: {list(events)}")
    finally:
        logging.getLogger("do_it").removeHandler(handler)
        handler.close()
    results = [r for _, r in backends[0].results]
    assert all(r["ok"] for r in results), results
    assert all(r["desk"] == DESK["desk"] for r in results)
    assert [t for k, t in events if k == "step"] == [
        "Pressed super", 'Typed "firefox"', "Pressed enter", "Pressed super+4",
        "Pressed ctrl+l", 'Typed "weather in Dubai"', "Pressed enter",
    ]
    typed = [e.text for e in hand.posted if e.kind == "unicode"]
    assert "".join(typed) == "firefoxweather in Dubai", typed
    assert sum(e.kind == "key_down" for e in hand.posted) == 7  # super, enter, super+4, ctrl+l, enter
    text = log.read_text()
    assert "live on" in text and "live off" in text
    assert 'press ctrl+l' in text and "weather in Dubai" in text and '"ok": true' in text
    assert "agent: ok" in text
    assert "AIza-not-a-real-key" not in text
    assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700 and stat.S_IMODE(log.stat().st_mode) == 0o600


def test_claude_guide_carries_what_do_it_knows_about_the_desk(claude, monkeypatch):
    monkeypatch.setattr("do_it.linux.profile.desk_profile", lambda: "Launcher: super. Browser: firefox.")
    runner = ClaudeRunner(StubHost(), Events())
    runner.start("open firefox")
    finished(runner, runner.emit)
    argv = claude.runs()[0]["argv"]
    guide = argv[argv.index("--append-system-prompt") + 1]
    assert guide.startswith("You drive the user's Linux desktop") and "Launcher: super. Browser: firefox." in guide
    runner.close()


@linux_only
def test_when_claude_ends_its_task_its_standing_order_ends_too(host):
    from do_it.control import Phase

    why = []

    class Reflex:
        ended = None

        def cancel(self, reason):
            why.append(reason)

    host.new_task()
    host.session.reflex = Reflex()
    host.end_task()
    assert why and host.session.authority.state.phase is Phase.IDLE
    host.session.reflex = None


# ------------------------------------------------------------ do-it app --confirm needs the user's own key press
class Keys:
    """The keyboard watcher: when it last saw a physical key press."""
    error = None

    def __init__(self):
        self.last = None

    def stop(self):
        pass

    def pressed_within(self, seconds):
        return self.last is not None and time.monotonic() - self.last <= seconds


@linux_only
def test_the_confirm_command_is_a_yes_only_after_a_physical_key_press_and_only_for_the_question_up(desktop, monkeypatch):
    from do_it.control import Phase
    from do_it.ink import Ink
    from do_it.safety.consequence import Where

    starts, hand, user = desktop
    keys = Keys()
    monkeypatch.setattr(Session, "where", lambda self, point: Where("slack", "general - Slack"))
    overlay = Overlay()
    host = Host(Config(provider="fake", decider="fake", consequences="ask"), ink=Ink(overlay))
    try:
        host.call("observe")
        host.session.monitor = keys
        host.new_task()
        host.answer(True)
        assert host.session.authority.state.ticket is None, "no question is up: nothing to say yes to"

        def ask():
            work = host.post("act", lines=['click 2 3 "Send"'])
            wait_for(lambda: overlay.bubble is not None and overlay.bubble.answerable and host.session.authority.state.phase is Phase.CONFIRMING,
                     "no question")
            return work

        def feed():
            from dataclasses import replace

            async def look():
                s = host.session
                s.ring.push(replace(s.ring.newest(), t=s.clock.now()))

            host.run(look)

        work = ask()
        host.answer(True)
        keys.last = time.monotonic() - 2
        host.answer(True)
        assert host.session.authority.state.phase is Phase.CONFIRMING, "a model's typed command has no key press behind it"
        keys.last = time.monotonic()
        host.answer(True)
        while not work.done():
            feed()
            time.sleep(0.03)
        assert work.result() == ['click 2 3 "Send" (ok)'] and any(e.kind == "mouse_down" for e in hand.posted)
        hand.posted.clear()
        host.answer(True)
        work = ask()
        assert host.session.authority.state.phase is Phase.CONFIRMING, "a yes that came before the question is spent"
        host.answer(False, overlay.bubble.ticket)
        while not work.done():
            feed()
            time.sleep(0.03)
        assert not any(e.kind == "mouse_down" for e in hand.posted)
    finally:
        host.close()


# ------------------------------------------------------------------ stop, steering and close


class Pipe:
    def __init__(self):
        self.sent = []

    def write(self, line):
        self.sent.append(json.loads(line))

    def flush(self):
        pass

    def close(self):
        pass


class Idle:
    """A claude process that answers nothing, so a test decides when the stop it is waiting on ends."""

    pid = 999999999

    def __init__(self):
        self.stdin = Pipe()

    def wait(self, timeout=None):
        return 0


def user_lines(proc):
    return [m["message"]["content"] for m in proc.stdin.sent if m["type"] == "user"]


def test_a_second_stop_drops_the_requests_made_before_it():
    runner = ClaudeRunner(StubHost(), Events())
    runner.proc = Idle()
    runner.start("one")
    runner.stop()
    runner.start("two")
    runner.stop()
    runner.idle(runner.proc)
    runner.start("three")  # said after the stop: it counts
    wait_for(lambda: len(user_lines(runner.proc)) == 2, f"{runner.proc.stdin.sent}")  # the lines go in order
    assert user_lines(runner.proc) == ["one", "three"]
    runner.close()


def test_words_said_before_a_stop_are_never_sent_however_late_they_arrive():
    runner = ClaudeRunner(StubHost(), Events())
    runner.proc = Idle()
    before = time.monotonic()
    runner.stop()
    runner.start("said before the stop", before)
    runner.start("said after the stop", time.monotonic())
    wait_for(lambda: user_lines(runner.proc), "the request after the stop was never sent")
    assert user_lines(runner.proc) == ["said after the stop"]
    runner.close()


def test_a_claude_that_stopped_reading_blocks_neither_a_request_nor_stop_and_is_ended_by_the_stop(tmp_path, monkeypatch):
    bin = tmp_path / "bin"
    bin.mkdir()
    (bin / "claude").write_text("#!/bin/sh\nexec sleep 120\n")
    (bin / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin}:{os.environ['PATH']}")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(ClaudeRunner, "STOP_GRACE_S", 0.3)
    runner = ClaudeRunner(StubHost(), Events())
    runner.start("first")
    flooded = threading.Event()

    def flood():
        for _ in range(60):  # about 240 KB, far past what a pipe holds
            runner.start("x" * 4000)
        flooded.set()

    threading.Thread(target=flood, daemon=True).start()
    try:
        assert flooded.wait(5), "a request waited on claude's full stdin pipe"
        stopped = threading.Event()
        threading.Thread(target=lambda: (runner.stop(), stopped.set()), daemon=True).start()
        assert stopped.wait(2), "stop waited on claude's full stdin pipe"
        wait_for(lambda: runner.proc is None and not runner.busy, "the stop never ended the wedged claude")
    finally:
        if runner.proc:
            os.killpg(runner.proc.pid, signal.SIGKILL)
    runner.close()


def test_stop_then_close_at_once_leaves_no_process_timer_or_config(claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_HANG", str(claude.pid))
    claude.say([{"hang": 1}])
    runner = ClaudeRunner(StubHost(), Events())
    runner.start("open firefox")
    wait_for(lambda: claude.pid.exists() and claude.pid.read_text(), "claude never started")
    child, pid = int(claude.pid.read_text()), runner.proc.pid
    runner.stop()
    runner.close()
    assert not list(claude.tmp.iterdir())
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer)]

    def gone(n):
        try:
            os.kill(n, 0)
        except ProcessLookupError:
            return True

    wait_for(lambda: gone(child) and gone(pid), "claude or its child outlived close")


def test_a_stop_that_was_answered_leaves_no_timer_behind(claude):
    claude.say([message(tool("observe")), {"pause": 30}, result()])
    events = Events()
    runner = ClaudeRunner(StubHost(), events)
    runner.start("open firefox")
    wait_for(lambda: claude.requests(), "never started")
    runner.stop()
    wait_for(lambda: events[-1] == ("status", "Idle") and not runner.busy, f"never stopped: {list(events)}")
    # the conversation's idle timer is the one meant to stay
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t is not runner.expiry]
    runner.close()


@linux_only
def test_a_stop_and_close_from_the_app_leave_no_claude_config_or_thread_behind(claude, desktop, monkeypatch):
    """What changing a setting does to the backends: stop, then close at once."""
    from do_it.control import Cause, Interrupt, Source
    from do_it.linux.app.ui import RealBackends, Settings

    monkeypatch.setenv("FAKE_CLAUDE_HANG", str(claude.pid))
    claude.say([{"hang": 1}])
    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    backends = RealBackends(Settings(), Events(), lambda pcm: None, None)
    runner = backends.runner("claude")
    runner.start("open firefox")
    wait_for(lambda: claude.pid.exists() and claude.pid.read_text(), "claude never started")
    child, host = int(claude.pid.read_text()), backends.host
    backends.interrupt(Cause(Interrupt.STOP, Source.STOP_BUTTON))
    runner.stop()
    backends.close()
    assert not host.thread.is_alive() and not list(claude.tmp.iterdir())
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer)]

    def gone():
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True

    wait_for(gone, "the child process survived")


@linux_only
def test_speaking_to_a_running_claude_after_taking_the_mouse_lets_it_act_again(claude, host, desktop):
    from do_it.control import Cause, Interrupt, Source

    starts, hand, user = desktop
    claude.say([message(tool("observe")), {"pause": 2}, result()])
    runner = ClaudeRunner(host, Events())
    runner.start("write to Jev")
    wait_for(lambda: claude.requests(), "never started")
    host.call("observe")
    host.session.authority.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
    with pytest.raises(ValueError, match="took over"):
        host.call("act", lines=["click 2 3"])
    runner.start("go on", time.monotonic())
    host.call("act", lines=["click 2 3"])
    assert any(e.kind == "mouse_down" for e in hand.posted)
    runner.close()


@linux_only
def test_a_stop_claude_asks_for_ends_all_acting_but_lets_it_say_why(claude, desktop, monkeypatch):
    """do_it_stop is a tool call: interrupting claude for it would cut off the explanation it was told to give."""
    from do_it.linux.app.ui import RealBackends, Settings

    claude.say([message(tool("observe")), {"pause": 1.0}, message(text("I stopped because a password was asked for.")),
                result("I stopped because a password was asked for.")])
    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    events = Events()
    backends = RealBackends(Settings(), events, lambda pcm: None, None)
    try:
        runner = backends.runner("claude")
        runner.start("open firefox")
        wait_for(lambda: claude.requests(), "claude never started")
        backends.host.call("observe")
        assert backends.host.call("stop") == {"stopped": True}  # what the do_it_stop tool does
        with pytest.raises(ValueError, match="stopped"):
            backends.host.call("act", lines=["click 2 3"])
        wait_for(lambda: ("done", "I stopped because a password was asked for.") in events, f"{list(events)}")
        assert not [m for m in claude.inputs() if m["type"] == "control_request"]
        assert not any(k == "error" for k, _ in events)
        wait_for(lambda: not runner.busy, "never went idle")
    finally:
        backends.close()


def test_a_request_made_as_the_last_one_ends_is_not_closed_by_the_end_of_the_last():
    """end_task closes the open request: if it ran after the next request opened, the new one would be refused."""
    class Slow(StubHost):
        def end_task(self):
            self.ending.set()
            time.sleep(0.3)
            super().end_task()

    host = Slow()
    host.ending = threading.Event()
    runner = ClaudeRunner(host, Events())
    runner.proc = Idle()
    runner.start("one")
    threading.Thread(target=runner.idle, args=(runner.proc,)).start()
    host.ending.wait(2)
    runner.start("two")
    assert host.tasks == ["new", "end", "new"]
    runner.close()


@linux_only
def test_a_session_built_while_the_hands_free_mic_is_open_is_told_so(desktop, monkeypatch):
    from do_it.linux.app.ui import RealBackends, Settings

    monkeypatch.setattr("do_it.linux.app.brains.load_config", lambda: Config(provider="fake", decider="fake"))
    backends = RealBackends(Settings(live_listen=True), Events(), lambda pcm: None, None)
    try:
        backends.mic(True)
        backends.runner("claude")
        assert backends.host.session.hands_free is True
        backends.mic(False)
        assert backends.host.session.hands_free is False
    finally:
        backends.close()


def test_a_cut_batch_is_told_to_the_panel_in_plain_words_and_only_the_lines_worth_showing():
    from do_it.linux.app.brains import panel_cut
    note = "Ran: click 10 20 (cut: the user said something); type \"hi there\". Cut: press Enter; wait 2; click 5 5."
    assert panel_cut(note) == "Ran: Clicked; Typed \"hi there\". Cut: Pressed Enter; Clicked."
    assert panel_cut("Ran: nothing. Cut: nothing.") == "Ran: nothing. Cut: nothing."
    assert panel_cut("") == ""
