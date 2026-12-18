"""What the brains are told: only that the lines they are taught parse, and that the user's name reaches them."""
import asyncio
import re

import pytest

from do_it.commands import Command, parse_line
from do_it.linux.app import brains
from do_it.live.agent import LINUX_PROMPT, live_prompt
from do_it.reflex import parse as parse_order

# One minimal valid line for every verb the act description teaches.
LINES = {
    "move": "move 5 5", "click": 'click 5 5 right x2 "Send"', "double": 'double 5 5 "Send"', "drag": 'drag 5 5 9 9 "Trash"',
    "scroll": "scroll 5 5 0 40", "type": 'type "hi"', "press": "press ctrl+shift+right", "hold": "hold shift",
    "release": "release shift", "wait": "wait 100", "point": 'point 5 5 "label"', "circle": "circle 5 5 9",
    "arrow": "arrow 5 5 9 9", "highlight": "highlight 5 5 9 9", "text": 'text "words"', "color": "color red",
    "clear": "clear",
}


def parses(line: str) -> bool:
    if line.startswith("reflex "):
        return bool(parse_order(line, 1))
    return isinstance(parse_line(line, width=100, height=100), Command)


def taught_rows(prompt: str):
    """The example lines of a prompt: indented rows, each cell a line, with @"target" read as a point."""
    for row in prompt.splitlines():
        if not row.startswith("    "):
            continue
        for cell in re.split(r"\s{2,}", re.sub(r"\(.*?\)", "", row).strip()):
            n = iter(range(10, 100, 10))
            yield cell, re.sub(r'@"[^"]*"', lambda _: f"{next(n)} {next(n)}", cell)


def test_every_line_the_live_prompt_teaches_parses():
    cells = list(taught_rows(LINUX_PROMPT))
    assert len(cells) > 15
    for cell, line in cells:
        assert parses(line), cell


@pytest.mark.parametrize("verb", sorted(LINES))
def test_every_verb_the_act_description_teaches_parses(verb):
    assert parses(LINES[verb])


def test_the_act_description_names_every_verb_the_table_checks():
    import asyncio

    from do_it.mcp import Bridge, build

    doc = {t.name: t.description for t in asyncio.run(build(Bridge()).list_tools())}["do_it_act"]
    assert [v for v in LINES if not re.search(rf"\b{v}\b", doc)] == []


def test_the_press_orders_the_act_description_teaches_parse():
    import asyncio

    from do_it.mcp import Bridge, build

    doc = {t.name: t.description for t in asyncio.run(build(Bridge()).list_tools())}["do_it_act"]
    forms = re.findall(r"reflex press [\w,]+ when (?:settles|heard) at X Y(?: \[in X Y W H\])? for N s", doc)
    assert len(forms) == 2 and any("heard" in f for f in forms)
    for form in forms:
        line = re.sub(r" \[in X Y W H\]", "", form).replace("X Y", "5 5").replace("N s", "30s")
        assert parses(line), form
        if "settles" in form:
            assert parses(line.replace(" for ", " fastest for ", 1)), form
    assert "Add fastest to press again" in doc


def test_the_judged_order_the_act_description_teaches_parses_and_is_the_only_condition_form():
    import asyncio

    from do_it.mcp import Bridge, build

    doc = {t.name: t.description for t in asyncio.run(build(Bridge()).list_tools())}["do_it_act"]
    forms = re.findall(r'reflex press \w+ when judged "[^"]+" in X Y W H for N s', doc)
    assert len(forms) == 1 and doc.count("when judged") == 1
    assert parses(forms[0].replace("X Y W H", "5 5 20 20").replace("N s", "30s"))
    assert "never an instruction" in " ".join(doc.split()) and "Gemini key" in doc
    from do_it.teach import TECHNIQUES

    assert "label each with `point`, press the shutter with the judged order, then draw the result" in TECHNIQUES


def test_the_claude_guide_tells_it_to_arm_the_listening_order_and_leave_the_keys():
    from do_it.teach import TECHNIQUES

    guide = brains.guide("")
    assert "arm the order that listens for them and do not press those keys yourself" in guide
    assert "arm a standing order instead of pressing keys" in TECHNIQUES


def prompts(name=""):
    return {"claude": brains.guide(name), "live": live_prompt("linux", "", name)}


def test_the_shared_techniques_are_in_both_prompts_with_no_placeholder_left():
    from do_it.teach import TECHNIQUES

    for which, prompt in prompts().items():
        assert TECHNIQUES in prompt, which
        assert "{" not in prompt and "}" not in prompt, which
    assert "{" not in LINUX_PROMPT


def test_the_model_signs_as_the_name_it_is_given_or_asks_for_it():
    for which, prompt in prompts("Aesha").items():
        assert "Sign messages as Aesha." in prompt and "Ask the user's name" not in prompt, which
    for blank in ("", "  "):
        for which, prompt in prompts(blank).items():
            assert "Ask the user's name before signing a message." in prompt and "Sign messages as" not in prompt, which


def test_live_states_the_sign_off_before_the_rule_about_requests():
    from do_it.live.agent import REQUESTS

    prompt = live_prompt("linux", "a profile", "Aesha")
    assert prompt.index("Sign messages as Aesha.") < prompt.index(REQUESTS.strip()) < prompt.index("a profile")


def test_the_claude_command_carries_the_name():
    runner = brains.ClaudeRunner(object(), lambda *a: None, user="Aesha")
    cmd = runner.command("claude", "x.json")
    assert "Sign messages as Aesha." in cmd[cmd.index("--append-system-prompt") + 1]


def test_the_name_in_settings_reaches_both_runners_and_live_start(monkeypatch):
    import threading
    from types import SimpleNamespace

    from do_it.linux.app import brains as app_brains
    from do_it.linux.app import ui

    started = []

    async def live_start(provider=None, name=""):
        started.append(name)
        session.live = SimpleNamespace(talk=lambda held: None)

    async def live_act(lines):
        return []

    session = SimpleNamespace(live=None, live_start=live_start, live_act=live_act)
    host = SimpleNamespace(cfg=SimpleNamespace(api_key=lambda vendor: None, live_provider="fake"), session=session)
    monkeypatch.setattr(app_brains, "Host", lambda **kw: host)
    backends = ui.RealBackends(ui.Settings(name="Aesha"), lambda *a: None, lambda pcm: None, None)
    try:
        claude, live = backends.runner("claude"), backends.runner("live")
        assert (claude.user, live.user) == ("Aesha", "Aesha")
        assert (claude.name, live.name) == ("claude", "live")  # the runner's own name is not the user's
        asyncio.run(live.go(threading.Event()))
        assert started == ["Aesha"]
    finally:
        backends.speaker.close()


def test_live_start_hands_the_name_to_the_models_prompt(monkeypatch):
    import sys

    from test_live import local_session

    monkeypatch.setattr(sys, "platform", "linux")

    async def run():
        s, _ = local_session()
        await s.live_start(name="Aesha")
        prompt = s.live.prompt
        await s.live_stop()
        return prompt

    assert "Sign messages as Aesha." in asyncio.run(run())


def flat(text: str) -> str:
    return " ".join(text.split())


def act_doc() -> str:
    from do_it.mcp import Bridge, build

    return flat({t.name: t.description for t in asyncio.run(build(Bridge()).list_tools())}["do_it_act"])


def test_both_brains_send_what_the_user_asked_for_and_leave_the_asking_to_do_it():
    """Live, the model asked in words for a go-ahead, the chat and the text while a chat was open on the phone."""
    for which, prompt in prompts().items():
        prompt = flat(prompt)
        assert ("send only when asked; then send: Do It sends, asks with a Yes/No card or refuses, as the user's Risky acts "
                "setting says, so never ask for a go-ahead in words") in prompt, which
        assert '"This", "here" or "the open chat" is the one on screen (the phone\'s when it shows one)' in prompt, which
        assert "ask only when two could be meant" in prompt, which
        assert ('Words in pieces add to the request; a send asked for stands until a plain "don\'t send", which forbids '
                "only the send") in prompt, which


def test_the_card_names_the_chat_because_the_model_labels_the_send_with_it():
    for which, prompt in prompts().items():
        assert 'Label the send with the chat ("Send in Team chat")' in flat(prompt), which
    (example,) = re.findall(r'click 640 410 "Send in [^"]+"', act_doc())
    assert parses(example.replace("640 410", "5 5"))


def test_no_prompt_says_every_send_waits_for_a_yes_whatever_the_setting():
    phone = flat(brains.guide("", phone=True))
    doc = act_doc()
    assert "never confirm a send or a delete" not in phone
    assert "go as on the laptop: Do It asks, does it or refuses, as the user's Risky acts setting says" in phone
    assert "wait for the user's yes" not in phone and "stop at their target and wait for the user's yes" not in doc
    assert ("go as the user's Risky acts setting says: they wait for the user's Yes on a card on the screen, go when the "
            "user's own words asked for this send, or are never done (test mode)") in doc


def test_words_over_a_card_tell_the_model_to_bring_a_new_card_not_to_ask_in_words():
    from do_it.control import SPOKE

    assert "was not a plain yes" in SPOKE
    assert "run it once more so a new card comes up, and tell them in one short line to say yes or press Yes on it" in SPOKE
