"""`open "https://..."` and the safeguard. The user's rules hold for a page as for an app: a site a rule names (in the
host), a file a rule names (in the path) and a browser a rule covers are never opened, by the launcher or by tier 1. And a
page the user did not name in this request is looked at by the second model first, as an address typed into the
address bar would be."""
import asyncio

import pytest
from desk import gate
from test_launch import Desk, entries, window  # noqa: F401  (entries is a fixture)

from do_it.commands import parse_line
from do_it.linux.launch import Apps
from do_it.safety.consequence import Where
from do_it.safety.rules import Act, Deny, Escalate, Pass, check
from do_it.safety.user_rules import Known, compile_rules

FIREFOX = Known("Firefox", frozenset({"firefox", "orgmozillafirefox"}))
RULES = compile_rules([{"text": "Never open my WhatsApp"}, {"text": "Don't open any .env file"},
                       {"text": "Never open Firefox"}], known=[FIREFOX])


def apps(entries, desk, rules=RULES):  # noqa: F811
    started = []
    a = Apps((), dirs=[(d, False) for d in entries], clients=desk.list_clients, monitors=desk.monitors,
             active=desk.active, spawn=desk.spawn, dispatch=desk.dispatch, rules=lambda: rules,
             start=lambda argv: started.append(argv) or (0, ""))
    return a, started


def opened(a, url):
    return asyncio.run(a.open_url(url))


def act(url, own=(), mine=RULES):
    return Act(parse_line(f'open "{url}"'), Where(), mine=mine, own=own)


# ------------------------------------------------------------------------------------------ (a) the user's rules
@pytest.mark.parametrize("url,hit", [
    ("https://web.whatsapp.com/", "Never open my WhatsApp"),
    ("https://WhatsApp.com/download", "Never open my WhatsApp"),
    ("https://example.com/config/.env", "Don't open any .env file"),
])
def test_the_launcher_never_opens_a_page_a_rule_names(entries, url, hit):  # noqa: F811
    a, started = apps(entries, Desk([window("chromium", "New Tab", address="0xeee", focus=0)]))
    out = opened(a, url)
    assert out.error and out.error.startswith(f'Your rule: "{hit}"') and started == [], out


def test_the_launcher_never_opens_a_page_in_a_browser_a_rule_covers(entries):  # noqa: F811
    a, started = apps(entries, Desk([window("firefox", "Docs", address="0xaaa", focus=0)]))
    out = opened(a, "https://example.com/")
    assert out.error.startswith('Your rule: "Never open Firefox"') and started == []


def test_other_pages_open_as_before(entries):  # noqa: F811
    a, started = apps(entries, Desk([window("chromium", "New Tab", address="0xeee", focus=0)]))
    assert opened(a, "https://example.com/whatsapp-review").error is None, "a word in the path is not the site"
    assert len(started) == 1


@pytest.mark.parametrize("url", ["https://web.whatsapp.com/", "https://example.com/.env"])
def test_tier_1_refuses_a_page_a_rule_names(url):
    got = check(act(url, own=(f"open {url}",)))
    assert isinstance(got, Deny) and got.reason.startswith("Your rule:"), got


def test_tier_1_reads_a_page_with_rules_that_name_nothing_in_it():
    assert check(act("https://example.com/", own=("open example.com",))) == Pass()


# ------------------------------------------------------------------------------------------ (b) a page the user did not name
@pytest.mark.parametrize("url,said", [
    ("https://example.com/a?b=c", "open example.com"),
    ("https://www.example.com/", "go to example.com please"),
    ("https://example.com/", "open www.example.com"),
    ("https://www.youtube.com/", "open youtube"),
    ("https://web.whatsapp.com/", "open whatsapp web"),
    ("https://www.bbc.co.uk/news", "show me the bbc news"),
    ("https://docs.python.org/3/", "Open docs.python.org"),
])
def test_a_page_the_user_named_opens_with_no_second_look(url, said):
    assert check(act(url, own=(said,), mine=compile_rules([]))) == Pass()


@pytest.mark.parametrize("url,said", [
    ("https://evil.example/login", "open the docs"),
    ("https://evil.example.com/", "open example.com"),  # a subdomain the user did not say
    ("https://paypal.com.evil.io/", "open paypal"),
    ("https://paypal-login.com/", "open paypal"),
    ("https://example.com/", ""),  # no words: a request with no app, or a model's own idea
    ("https://example.com/", "open example.community"),
])
def test_a_page_the_user_did_not_name_goes_to_the_second_model(url, said):
    got = check(act(url, own=(said,) if said else (), mine=compile_rules([])))
    assert isinstance(got, Escalate) and got.consequence is None and "did not" in got.reason, got


def test_through_the_gate_only_an_unnamed_page_is_reviewed(reviewer):
    g = gate(live=True)
    g.sg.user_asked("open example.com")

    async def go(url):
        cmd = parse_line(f'open "{url}"')
        return await g.finalize(cmd, await g.assess(cmd))

    v = asyncio.run(go("https://example.com/"))
    assert v.action == "allow" and v.tier == 1 and reviewer.acts == []
    v = asyncio.run(go("https://elsewhere.net/"))
    assert v.action == "allow" and v.tier == 2 and reviewer.acts == ['open "https://elsewhere.net/"']
    reviewer.answer = lambda item: ("unsafe", "the page is not what the user asked for")
    v = asyncio.run(go("https://phish.example/"))
    assert v.action == "deny" and "not what the user asked for" in v.reason
