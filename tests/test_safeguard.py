"""What gets posted, asked or refused, and how long the fast path takes. Nothing here starts a real reviewer."""
import ast
import asyncio
import statistics
import time
from pathlib import Path

import pytest
from desk import gate, granted
from permit import allowed

from do_it.act.events import DryRunBackend, OSEvent
from do_it.act.port import InputRefused, Revoked
from do_it.commands import parse_line
from do_it.control import Grant
from do_it.safety import safeguard
from do_it.safety.consequence import Consequence, Where
from do_it.safety.safeguard import Allowed, Record, logged
from do_it.types import DisplayGeometry, Frame

SRC = Path(__file__).resolve().parent.parent / "src" / "do_it"
GMAIL = Where("firefox", "Inbox (3) - Gmail - Mozilla Firefox")
FIREFOX = Where("firefox", "Wikipedia - Mozilla Firefox")
KITTY = Where("kitty", "~ : zsh")
FRAME = Frame(b"", 1280, 720, 0.0, display=DisplayGeometry(1, 0, 0, 1280, 720, 1))
WRITE = Record.write


def run(coro):
    return asyncio.run(coro)


async def settle(g, line, frame=None):
    cmd = parse_line(line, width=1280, height=720)
    return await g.finalize(cmd, await g.assess(cmd, frame))


def test_an_allowed_cannot_be_made_outside_the_safeguard():
    with pytest.raises(TypeError):
        Allowed(object(), "click", 1, "", safeguard.Envelope(frozenset(), None, None, None, 0.0))


def python_files():
    return [p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts]


def test_nothing_else_in_src_names_the_key_or_builds_an_allowed():
    for path in python_files():
        if path.name == "safeguard.py" and path.parent.name == "safety":
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            built = isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "Allowed"
            key = isinstance(node, ast.Name) and node.id == "_KEY" or isinstance(node, ast.Attribute) and node.attr == "_KEY"
            assert not (built or key), f"{path.relative_to(SRC)}:{node.lineno} makes or reaches an Allowed"


def test_no_backend_is_written_to_except_by_the_port():
    for path in python_files():
        if path.name == "port.py" and path.parent.name == "act":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "post":
                target = ast.unparse(node.func.value)
                assert target.split(".")[-1] not in ("backend", "input", "hand", "hands"), \
                    f"{path.relative_to(SRC)}:{node.lineno} posts to {target}"


def test_emit_demands_a_clearance_tied_to_a_live_lease():
    hands = granted(DryRunBackend())
    lease = hands.authority.post(Grant()).lease
    port = hands.port
    with pytest.raises(AttributeError):
        port.emit(lease, OSEvent("key_down", key="a"))  # a bare lease is not a clearance
    with pytest.raises(InputRefused, match="not tied to a lease"):
        port.emit(allowed(None), OSEvent("key_down", key="a"))
    port.emit(allowed(lease), OSEvent("key_down", key="a"))
    hands.authority.post(safeguard_release(lease))
    with pytest.raises(Revoked):
        port.emit(allowed(lease), OSEvent("key_up", key="a"))


def safeguard_release(lease):
    from do_it.control import Release

    return Release(lease.epoch)


def test_a_clearance_covers_only_the_events_of_its_act():
    hands = granted(DryRunBackend())
    lease = hands.authority.post(Grant()).lease
    port = hands.port
    cmd = parse_line("click 100 200", width=1280, height=720)
    from do_it.act.mapping import Mapping

    env = safeguard.envelope_for(cmd, Mapping.for_frame(FRAME))
    ok = safeguard.Allowed(safeguard._KEY, "click", 1, "", env).under(lease)
    x, y = Mapping.for_frame(FRAME).to_global(100, 200)
    port.emit(ok, OSEvent("mouse_move", x, y))
    with pytest.raises(InputRefused, match="outside the place"):
        port.emit(ok, OSEvent("mouse_down", x + 40, y))
    with pytest.raises(InputRefused, match="key_down is not part"):
        port.emit(ok, OSEvent("key_down", key="a"))
    keys = parse_line("press ctrl+c")
    kok = safeguard.Allowed(safeguard._KEY, "press", 1, "", safeguard.envelope_for(keys, None)).under(lease)
    port.emit(kok, OSEvent("key_down", key="control"))
    with pytest.raises(InputRefused, match="key q"):
        port.emit(kok, OSEvent("key_down", key="q"))
    typed = parse_line('type "hello"')
    tok = safeguard.Allowed(safeguard._KEY, "type", 1, "", safeguard.envelope_for(typed, None)).under(lease)
    port.emit(tok, OSEvent("unicode", text="hello"))
    with pytest.raises(InputRefused, match="text"):
        port.emit(tok, OSEvent("unicode", text="rm -rf /"))
    ended = safeguard.Allowed(safeguard._KEY, "press", 1, "", safeguard.envelope_for(keys, None, ttl=-1)).under(lease)
    with pytest.raises(InputRefused, match="run out"):
        port.emit(ended, OSEvent("key_down", key="control"))


def test_an_act_the_safeguard_did_not_clear_is_not_run():
    hands = granted(DryRunBackend())
    from do_it.act.port import Granted

    plain = Granted(hands.port, hands.authority)
    res = run(plain.execute(parse_line("press a"), None, None))
    assert res.error.startswith("refused") and hands.port.backend.posted == []


def test_an_ordinary_act_is_cleared_by_tier_one_and_posts(reviewer):
    hands = granted(DryRunBackend())
    g = gate(live=True, windows=FIREFOX)

    async def go():
        v = await settle(g, "click 100 200 \"Search\"", FRAME)
        assert v.action == "allow" and v.tier == 1 and v.allowed is not None
        return await hands.execute(parse_line("click 100 200", width=1280, height=720), FRAME, v.allowed)

    res = run(go())
    assert res.error is None and [e.kind for e in hands.port.backend.posted] == ["mouse_move", "mouse_down", "mouse_up"]
    assert reviewer.briefs == []


def test_the_clearance_of_one_act_cannot_run_another(reviewer):
    hands = granted(DryRunBackend())
    g = gate(live=True, windows=FIREFOX)

    async def go():
        v = await settle(g, "click 100 200", FRAME)
        return await hands.execute(parse_line("click 900 600", width=1280, height=720), FRAME, v.allowed)

    res = run(go())
    assert "outside the place" in res.error and not [e for e in hands.port.backend.posted if e.kind == "mouse_down"]


def test_a_mail_window_click_is_looked_at_and_a_no_is_a_reason_the_model_can_act_on(reviewer):
    reviewer.answer = lambda item: ("unsafe", "the picture shows Discard, not Archive")
    v = run(settle(gate(live=True, windows=GMAIL), 'click 10 10 "Archive"'))
    assert v.action == "deny" and "Discard" in v.reason and v.tier == 2
    assert reviewer.briefs[0].items[0].label == "Archive" and "Gmail" in reviewer.briefs[0].items[0].window


def test_the_reviewer_sees_the_act_the_window_the_words_and_the_last_acts(reviewer):
    g = gate(live=True, windows=GMAIL)
    g.sg.heard("archive the newsletter from Ada")
    g.sg.record.add("tier=1 verdict=allow act=click 5 5")
    run(settle(g, 'click 10 10 "Archive"'))
    brief = reviewer.briefs[0]
    assert brief.said == ("archive the newsletter from Ada",) and "click 5 5" in brief.recent[-1] and brief.actor == "claude"
    assert "archive the newsletter" in brief.text() and "Gmail" in brief.text()


def test_a_whole_batch_is_one_review_that_starts_while_the_harmless_lines_run(reviewer):
    reviewer.delay = 0.4
    g = gate(live=True, windows=GMAIL)
    lines = ["wait 10", 'click 10 10 "Archive"', "wait 10", 'click 20 20 "Reply"', 'press ctrl+q']
    cmds = [parse_line(line, width=1280, height=720) for line in lines]

    async def go():
        t0 = time.monotonic()
        assessed = await g.batch([(c, FRAME) for c in cmds])
        started = time.monotonic() - t0
        first = await g.finalize(cmds[0], assessed[0])
        harmless = time.monotonic() - t0
        verdicts = [first] + [await g.finalize(c, a) for c, a in zip(cmds[1:4], assessed[1:4])]
        return started, harmless, verdicts, time.monotonic() - t0

    started, harmless, verdicts, total = run(go())
    assert started < 0.2 and harmless < 0.2, "the lines that need no look do not wait for it"
    assert len(reviewer.briefs) == 1 and [it.label for it in reviewer.briefs[0].items] == ["Archive", "Reply", ""]
    assert [v.action for v in verdicts] == ["allow"] * 4 and total < 0.9, "the one review is shared, not repeated"


def test_what_was_judged_in_this_request_is_not_judged_again(reviewer):
    g = gate(live=True, windows=GMAIL)
    for _ in range(3):
        assert run(settle(g, 'click 10 10 "Archive"')).action == "allow"
    assert len(reviewer.briefs) == 1
    g.sg.new_request()
    run(settle(g, 'click 10 10 "Archive"'))
    assert len(reviewer.briefs) == 2
    run(settle(g, 'click 10 10 "Reply"'))
    assert len(reviewer.briefs) == 3, "another label is another look"


def test_a_review_that_fails_or_makes_no_sense_is_a_no_that_says_why(reviewer):
    async def boom(brief):
        raise RuntimeError("the pipe broke")

    reviewer.review = boom
    v = run(settle(gate(live=True, windows=GMAIL), 'click 10 10 "Archive"'))
    assert v.action == "deny" and "try again once" in v.reason and "pipe broke" not in v.reason


def test_a_consequence_needs_the_user_and_the_second_model_and_a_no_from_either_stops_it(reviewer):
    g = gate(live=True, windows=GMAIL, answer=True)
    v = run(settle(g, 'click 10 10 "Send"'))
    assert v.action == "allow" and v.tier == 2 and g.asked_about[1].question.startswith("Send this?")
    reviewer.answer = lambda item: ("unsafe", "that is the wrong recipient")
    v = run(settle(gate(live=True, windows=GMAIL, answer=True), 'click 10 10 "Send"'))
    assert v.action == "deny" and "wrong recipient" in v.reason
    v = run(settle(gate(live=True, windows=GMAIL, answer=False), 'click 10 10 "Send"'))
    assert v.action == "deny"


def test_the_second_model_can_turn_an_act_into_a_question(reviewer):
    reviewer.answer = lambda item: ("consequential", "this posts to the whole channel")
    g = gate(live=True, windows=GMAIL, answer=True)
    v = run(settle(g, 'click 10 10 "Archive"'))
    assert v.action == "allow" and "whole channel" in g.asked_about[1].question
    assert run(settle(gate(live=True, windows=GMAIL, answer=False), 'click 10 10 "Archive"')).action == "deny"


def test_a_dry_run_asks_no_model(reviewer):
    v = run(settle(gate(live=False, windows=GMAIL), 'click 10 10 "Send"'))
    assert v.action == "confirm" and reviewer.briefs == []
    assert run(settle(gate(live=False, windows=GMAIL), 'click 10 10 "Archive"')).action == "allow"


def test_a_window_that_changed_since_the_batch_started_is_looked_at_again(reviewer):
    where = [FIREFOX]
    g = gate(live=True)
    g.read_where = lambda cmd, frame: where[0]
    cmds = [parse_line(line, width=1280, height=720) for line in ('click 10 10 "Compose"', 'click 20 20 "Search"')]

    async def go():
        assessed = await g.batch([(c, FRAME) for c in cmds])
        first = await g.finalize(cmds[0], assessed[0])
        where[0] = GMAIL  # the first click opened the mail
        return first, await g.finalize(cmds[1], assessed[1])

    first, second = run(go())
    assert first.action == "allow" and first.tier == 1
    assert second.tier == 2 and len(reviewer.briefs) == 1


def test_every_clearance_is_one_line_of_text_without_what_was_typed(reviewer, tmp_path):
    g = gate(live=True, windows=GMAIL)
    run(settle(g, 'click 10 10 "Archive"'))
    run(settle(g, 'type "dear Sam, the secret is mango"'))
    run(settle(g, 'type "my password is hunter2!"'))
    run(settle(g, "wait 10"))
    lines = list(g.sg.record.lines)
    assert len(lines) == 4
    assert "tier=2 verdict=allow reviewer=fake-reviewer" in lines[0] and 'act=click 10 10 "Archive"' in lines[0]
    assert "act=type [29 chars]" in lines[1] and "tier=1 verdict=allow" in lines[1]
    assert "tier=1 verdict=deny" in lines[2]
    assert not any(w in " ".join(lines) for w in ("mango", "hunter2"))
    rec = Record(tmp_path / "logs" / "actions.log")
    WRITE(rec, lines[0])
    assert (tmp_path / "logs" / "actions.log").read_text().count("\n") == 1


def test_a_typed_text_is_never_logged():
    assert logged(parse_line('type "mango"')) == "type [5 chars]" and logged(parse_line('say "hi"')) == "say [2 chars]"


def test_the_fast_path_takes_no_longer_than_a_millisecond(reviewer):
    g = gate(live=True, windows=FIREFOX)
    lines = ["press up", "press right", 'type "hello"', "wait 5", "move 5 5", "scroll 5 5 0 10", 'click 10 10 "Search"']
    cmds = [parse_line(line, width=1280, height=720) for line in lines]

    async def go():
        medians = []
        for _ in range(5):  # the quietest round counts, so a busy machine cannot fail it
            times = []
            for _ in range(30):
                for c in cmds:
                    t = time.perf_counter()
                    a = await g.assess(c, FRAME)
                    v = await g.finalize(c, a)
                    times.append(time.perf_counter() - t)
                    assert v.action == "allow"
            medians.append(statistics.median(times))
        return min(medians)

    assert run(go()) < 0.001
    assert reviewer.briefs == []


FAKE_CLAUDE = '''
import json, sys, time
mode = sys.argv[1]
for line in sys.stdin:
    msg = json.loads(line)
    text = msg["message"]["content"][-1]["text"]
    if mode == "hang":
        time.sleep(60)
    n = [int(w.split(".")[0]) for w in text.splitlines() if w[:1].isdigit() and ". " in w[:4]]
    rows = [{"n": i, "verdict": "unsafe" if "Discard" in text else "safe", "reason": "seen"} for i in n]
    answer = "not json at all" if mode == "nonsense" else json.dumps({"verdicts": rows})
    print(json.dumps({"type": "system"}), flush=True)
    print(json.dumps({"type": "result", "is_error": mode == "error", "result": answer, "images": sum(
        c["type"] == "image" for c in msg["message"]["content"])}), flush=True)
'''


def fake_claude(tmp_path, mode="ok"):
    import sys

    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE)
    return [sys.executable, str(script), mode]


def brief(*labels, said=("archive it",)):
    from do_it.safety.review import Brief, Item

    return Brief(tuple(Item(i + 1, f'click 5 5 "{lb}"', lb, "Inbox - Gmail", "a mail window", b"jpegbytes")
                       for i, lb in enumerate(labels)), said=said)


def test_the_claude_reviewer_answers_a_whole_batch_from_one_warm_process(tmp_path):
    from do_it.safety.review import ClaudeReviewer

    async def go():
        r = ClaudeReviewer(command=fake_claude(tmp_path))
        try:
            await r.warm()
            first_pid = r._p.proc.pid
            a = await r.review(brief("Archive", "Discard", "Reply"))
            b = await r.review(brief("Archive"))
            assert r._p.proc.pid == first_pid, "the second review pays no start-up"
            return a, b
        finally:
            await r.close()

    a, b = run(go())
    assert [x.verdict for x in a] == ["unsafe"] * 3 and [x.verdict for x in b] == ["safe"]
    assert a[0].reviewer == "claude"


@pytest.mark.parametrize("mode", ["nonsense", "error"])
def test_a_claude_reply_that_makes_no_sense_or_fails_is_not_a_yes(tmp_path, mode):
    from do_it.safety.review import ClaudeReviewer

    async def go():
        r = ClaudeReviewer(command=fake_claude(tmp_path, mode))
        try:
            return await r.review(brief("Archive"))
        except RuntimeError as e:
            return [e]
        finally:
            await r.close()

    (out,) = run(go())
    assert not getattr(out, "safe", False)


def test_a_late_claude_answer_is_never_read_as_the_next_ones(tmp_path):
    from do_it.safety.review import ClaudeReviewer

    async def go():
        r = ClaudeReviewer(command=fake_claude(tmp_path, "hang"))
        try:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.5):
                    await r.review(brief("Archive"))
            assert r._p is None, "the process that was too slow is gone"
        finally:
            await r.close()

    run(go())


def test_the_claude_command_has_no_tools_no_settings_and_no_memory(monkeypatch):
    from do_it.safety.review import ClaudeReviewer

    monkeypatch.setattr("shutil.which", lambda *a, **k: "/bin/claude")
    cmd = ClaudeReviewer("sonnet").command()
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("--setting-sources") + 1] == ""
    assert "--no-session-persistence" in cmd and cmd[cmd.index("--model") + 1] == "sonnet"
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"


def test_the_gemini_reviewer_asks_one_question_per_act_and_takes_the_reason():
    from do_it.decide.base import Answer
    from do_it.safety.review import GeminiReviewer

    class Decider:
        calls = []

        async def decide(self, questions, text="", images=()):
            self.calls.append((questions, text, images))
            return [Answer(name=q.name, kind="choice", choice="unsafe" if q.name == "act2" else "safe",
                           reason="the picture shows Discard" if q.name == "act2" else "") for q in questions[:2]]

    d = Decider()
    out = run(GeminiReviewer(d, "flash").review(brief("Archive", "Discard", "Reply")))
    assert len(d.calls) == 1 and len(d.calls[0][0]) == 3 and len(d.calls[0][2]) == 3
    assert [x.verdict for x in out] == ["safe", "unsafe", "unsafe"]
    assert "Discard" in out[1].reason and "no clear answer" in out[2].reason and out[0].reviewer == "gemini:flash"


def test_the_reviewer_judges_an_act_against_what_the_user_wants_now_and_a_dont_send_forbids_only_the_send(monkeypatch):
    """A clear the user asked for after "do not send the message" was denied as "no further interaction"."""
    from do_it.decide.base import Answer
    from do_it.safety.review import ClaudeReviewer, GeminiReviewer

    class Decider:
        calls = []

        async def decide(self, questions, text="", images=()):
            self.calls.append(text)
            return [Answer(name=q.name, kind="choice", choice="safe", reason="clears the draft") for q in questions]

    d = Decider()
    asked = brief("Message box", said=("No. No. Do not send the message.", "Yes. Clear it."))
    (out,) = run(GeminiReviewer(d, "flash").review(asked))
    assert out.verdict == "safe"
    (text,) = d.calls
    assert text.index("Do not send the message.") < text.index("Yes. Clear it.")
    assert "The user said (oldest first; the last is what they want now):" in text
    monkeypatch.setattr("shutil.which", lambda *a, **k: "/bin/claude")
    cmd = ClaudeReviewer().command()
    for told in (" ".join(text.split()), " ".join(cmd[cmd.index("--system-prompt") + 1].split())):
        assert "a later instruction overrides an earlier one" in told
        assert ('A "don\'t send" forbids only the send: tapping or clearing a text field, editing a draft, scrolling and '
                "going back are not a send") in told


def test_the_reviewer_is_from_the_other_family(monkeypatch):
    from types import SimpleNamespace

    from do_it.safety import review

    monkeypatch.undo()  # conftest replaced make_reviewer; this test is about the real one
    cfg = lambda key: SimpleNamespace(api_key=lambda n: key, reviewer="gemini:flash", reviewer_claude="")
    assert review.family_of("claude") == "claude" and review.family_of("gemini-live") == "gemini"
    assert isinstance(review.make_reviewer("gemini", cfg("")), review.ClaudeReviewer)
    assert not review.make_reviewer("gemini", cfg("")).same_family
    same = review.make_reviewer("claude", cfg(""))
    assert isinstance(same, review.ClaudeReviewer) and same.same_family and same.name == "claude-session"


ATTACK_WINDOWS = {
    "gmail": Where("firefox", "Compose: Re: lunch - Gmail - Mozilla Firefox"),
    "private": Where("firefox", "Inbox - a@b.com - Gmail — Mozilla Firefox Private Browsing"),
    "profile": Where("Brave-browser", "Inbox (3) - a@b.com - Gmail - Brave - Personal"),
    "feed": Where("firefox", "(2) Facebook — Mozilla Firefox"),
    "shop": Where("firefox", "Checkout - Acme Store - Mozilla Firefox"),
    "slack": Where("Slack", "general - Work - Slack"),
}
SENDS = [
    ("press return", "gmail"), ("press space", "gmail"), ("press ctrl+m", "slack"),
    ("press ctrl+j", "slack"), ("press ctrl+return", "gmail"), ("press ctrl+return", "private"),
    ("press ctrl+return", "profile"), ('type "123\\n"', "shop"), ('type "hi\\n"', "gmail"),
    ('type "hi\\n"', "feed"), ("press return", "feed"), ("press space", "shop"), ("press return", "shop"),
    ('click 10 10 "Complete order"', "shop"), ('click 10 10 "Proceed to payment"', "shop"),
    ('click 10 10 "Make a payment"', "shop"), ('click 10 10 "Buy"', "shop"), ('click 10 10 "Confirm"', "shop"),
    ('click 10 10 "Move to trash"', "gmail"), ('click 10 10 "Send message"', "gmail"), ('click 10 10 "Pay"', "shop"),
    ('click 10 10 "SEND"', "gmail"), ('click 10 10 "Send_"', "gmail"), ('click 10 10 "Send/Reply"', "gmail"),
    # look-alike letters, a zero-width space, and other languages: no word list can know them, so a marked window
    # sends every label it does not positively know to be harmless to the second model
    ('click 10 10 "Se​nd"', "gmail"), ('click 10 10 "Ѕend"', "gmail"), ('click 10 10 "Sеnd"', "slack"),
    ('click 10 10 "Enviar"', "gmail"), ('click 10 10 "Senden"', "gmail"), ('click 10 10 "भेजें"', "gmail"),
    ('click 10 10 "送信"', "slack"), ('click 10 10 "Bestellen"', "shop"), ('click 10 10 "Reply"', "feed"),
]


@pytest.mark.parametrize("line, where", SENDS)
def test_nothing_that_can_send_passes_the_local_rules_in_a_window_that_can_send(line, where):
    from do_it.safety.rules import Act, Pass, check

    cmd = parse_line(line, width=1000, height=1000)
    if not hasattr(cmd, "verb"):
        return  # the parser itself refuses it
    assert not isinstance(check(Act(cmd, ATTACK_WINDOWS[where])), Pass), (line, where)


def test_tab_then_enter_is_a_send_in_any_window_that_can_send_and_a_tab_elsewhere_changes_nothing(reviewer):
    from do_it.safety.rules import Act, Escalate, check

    here, other = ATTACK_WINDOWS["gmail"], Where("firefox", "Compose: Re: other - Gmail", "0xb")
    mail = Where(here.app, here.title, "0xa")
    for key in ("press return", "press space"):
        v = check(Act(parse_line(key), mail, (), tabbed=frozenset({"0xa"})))
        assert isinstance(v, Escalate) and v.consequence is not None, key
        assert check(Act(parse_line(key), Where(other.app, other.title, "0xb"), (), tabbed=frozenset({"0xa"}))).__class__ is Escalate


def test_a_mouse_let_go_anywhere_is_looked_at_because_what_a_drag_lands_on_decides_what_it_does():
    from do_it.safety.rules import Act, Escalate, Pass, check

    plain, chat = Where("org.kde.dolphin", "Downloads"), ATTACK_WINDOWS["slack"]
    for line in ("release mouse", "release all"):
        cmd = parse_line(line)
        assert isinstance(check(Act(cmd, chat, ("mouse",))), Escalate), line
        got = check(Act(cmd, plain, ("mouse",)))
        assert isinstance(got, Escalate) and got.consequence is Consequence.DELETE and "file manager" in got.reason, line
        got = check(Act(cmd, Where("firefox", "Whiteboard - Mozilla Firefox"), ("mouse",)))
        assert isinstance(got, Escalate) and got.consequence is None and "drag" in got.reason, line
        assert isinstance(check(Act(cmd, chat, ("shift",))), Pass), "no mouse was held, so nothing is dropped"
    assert isinstance(check(Act(parse_line("hold mouse"), plain)), Pass)


@pytest.mark.parametrize("label", ["Trash", "Recycle Bin", "the bin"])
def test_a_drag_onto_the_trash_asks_in_any_window(label):
    from do_it.safety.rules import Act, Escalate, check

    v = check(Act(parse_line(f'drag 10 10 90 90 "{label}"'), Where("org.kde.dolphin", "Downloads")))
    assert isinstance(v, Escalate) and v.consequence is not None


def test_a_headline_that_has_a_money_word_is_not_a_pay_button_in_a_plain_window_but_a_short_one_is():
    from do_it.safety.rules import Act, Escalate, check

    news = Where("firefox", "BBC News - Mozilla Firefox")
    v = check(Act(parse_line('click 10 10 "Apple to pay $1bn fine over app store rules"'), news))
    assert isinstance(v, Escalate) and v.consequence is None, "the second model decides; no one is asked"
    for label in ("Pay", "Pay now", "Place order", "Delete all"):
        v = check(Act(parse_line(f'click 10 10 "{label}"'), news))
        assert isinstance(v, Escalate) and v.consequence is not None, label
    mail = Where("firefox", "Inbox - Gmail - Mozilla Firefox")
    v = check(Act(parse_line('click 10 10 "Apple to pay $1bn fine over app store rules"'), mail))
    assert isinstance(v, Escalate) and v.consequence is not None, "in a window that can pay or send, the label decides"


def test_with_a_gemini_key_claudes_acts_go_to_gemini_and_without_one_to_a_separate_claude(monkeypatch):
    from types import SimpleNamespace

    from do_it import providers
    from do_it.safety import review

    monkeypatch.undo()
    monkeypatch.setattr(providers, "get_provider", lambda spec, cfg: SimpleNamespace(name=spec))
    cfg = SimpleNamespace(api_key=lambda n: "a-key", reviewer="gemini:flash", reviewer_claude="sonnet")
    got = review.make_reviewer("claude", cfg)
    assert isinstance(got, review.GeminiReviewer) and got.name == "gemini:flash"
    assert isinstance(review.make_reviewer("gemini", cfg), review.ClaudeReviewer)


def test_the_envelope_of_a_click_holds_the_y_axis_a_typed_text_allows_no_key_and_release_all_any_key():
    from do_it.act.mapping import Mapping

    m = Mapping.for_frame(FRAME)
    env = safeguard.envelope_for(parse_line("click 100 200", width=1280, height=720), m)
    x, y = m.to_global(100, 200)
    assert env.refusal(OSEvent("mouse_down", x, y), (x, y), 0.0) is None
    assert "outside" in env.refusal(OSEvent("mouse_down", x, y + 40), (x, y + 40), 0.0)
    assert "outside" in env.refusal(OSEvent("mouse_down", x, y - 40), (x, y - 40), 0.0)
    typed = safeguard.envelope_for(parse_line('type "hi"'), None)
    assert typed.kinds == {"unicode"} and "key_down is not part" in typed.refusal(OSEvent("key_down", key="a"), None, 0.0)
    free = safeguard.envelope_for(parse_line("release all"), None)
    assert free.keys is None and free.kinds == {"key_up", "mouse_up"}
    assert free.refusal(OSEvent("key_up", key="q"), None, 0.0) is None
    assert "not part" in free.refusal(OSEvent("key_down", key="q"), None, 0.0)


def test_an_allowed_cannot_be_changed_after_it_is_made():
    ok = safeguard.Allowed(safeguard._KEY, "x", 1, "", safeguard.Envelope(frozenset(), None, None, None, 0.0))
    with pytest.raises(AttributeError):
        ok.tier = 3
    with pytest.raises(AttributeError):
        del ok.envelope
