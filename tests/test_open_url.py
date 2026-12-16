"""`open "https://..."`: a page in a new tab of the browser in use, through that browser's own command line. Only http
and https; a file, a script or another app's scheme is refused by the grammar. Nothing starts here: the launcher, the
desk and the dispatcher are faked."""
import asyncio

import pytest
from test_launch import Desk, entries, window  # noqa: F401  (entries is a fixture)

from do_it.commands import Command, Rejected, parse_line
from do_it.linux.launch import Apps, browser_kind, browser_window

URL = "https://example.com/a?b=c#d"


def apps(entries, desk, protected=()):  # noqa: F811
    started = []
    a = Apps(protected, dirs=[(d, False) for d in entries], clients=desk.list_clients, monitors=desk.monitors,
             active=desk.active, spawn=desk.spawn, dispatch=desk.dispatch,
             start=lambda argv: started.append(argv) or (0, ""))
    return a, started


def opened(a, url=URL, live=True):
    return asyncio.run(a.open_url(url, live=live))


@pytest.mark.parametrize("line,url", [
    ('open "https://example.com"', "https://example.com"),
    ("open 'http://localhost:8080/x'", "http://localhost:8080/x"),
    (f'open "{URL}"', URL),
])
def test_an_http_address_is_a_page_to_open(line, url):
    assert parse_line(line) == Command("open", {"url": url}, line)


@pytest.mark.parametrize("line", ['open "file:///etc/passwd"', 'open "javascript:alert(1)"', 'open "data:text/html,hi"',
                                  'open "ftp://example.com"', 'open "mailto:a@b.c"', 'open "steam://run/1"',
                                  'open "https://"', 'open "https://exa mple.com"', 'open "view-source:https://x.org"'])
def test_any_other_scheme_or_a_broken_address_is_refused(line):
    assert isinstance(parse_line(line), Rejected)


def test_an_app_name_still_opens_the_app():
    assert parse_line('open "firefox"').args == {"app": "firefox"}


@pytest.mark.parametrize("cls,kind", [("chromium", "chromium"), ("google-chrome", "chromium"), ("brave-browser", "chromium"),
                                      ("firefox", "firefox"), ("org.mozilla.firefox", "firefox"), ("kwrite", ""),
                                      ("orca-ide", "")])
def test_browsers_are_told_by_their_window_class(cls, kind):
    assert browser_kind({"class": cls}) == kind


def test_the_browser_in_front_wins_else_the_one_used_last():
    old, new, editor = window("firefox", focus=3, address="0xa"), window("chromium", focus=1, address="0xb"), window("kwrite", focus=0)
    assert browser_window([old, new, editor])["address"] == "0xb"
    assert browser_window([old, editor]) is old
    assert browser_window([editor]) is None


def test_chromium_gets_the_address_on_its_own_command_line_and_is_raised(entries):  # noqa: F811
    desk = Desk([window("chromium", "New Tab", address="0xeee", focus=2), window("kwrite", address="0xccc", focus=0)])
    a, started = apps(entries, desk)
    out = opened(a)
    assert out.error is None and "new tab" in out.note
    assert started == [["chromium", URL]]
    assert desk.dispatched == [["hyprctl", "dispatch", "focuswindow", "address:0xeee"]]
    assert desk.spawned == []  # no gtk-launch, no hyprctl exec: nothing typed or run through a shell


def test_flatpak_firefox_in_front_gets_a_new_tab_and_is_not_raised_again(entries):  # noqa: F811
    desk = Desk([window("firefox", "Docs", address="0xaaa", focus=0)])
    a, started = apps(entries, desk)
    assert opened(a).error is None
    assert started == [["/usr/bin/flatpak", "run", "--branch=stable", "--arch=x86_64", "--command=firefox",
                        "--file-forwarding", "org.mozilla.firefox", "--new-tab", URL]]
    assert desk.dispatched == []


def test_no_browser_window_opens_nothing_and_says_so(entries):  # noqa: F811
    desk = Desk([window("kwrite", address="0xccc", focus=0)])
    a, started = apps(entries, desk)
    out = opened(a)
    assert out.error and "no browser window" in out.error and started == []


def test_a_protected_browser_is_refused(entries):  # noqa: F811
    desk = Desk([window("chromium", address="0xeee", focus=0)])
    a, started = apps(entries, desk, protected={"chromium"})
    assert "protected" in opened(a).error and started == []


def test_a_dry_run_names_the_page_and_the_window_and_starts_nothing(entries):  # noqa: F811
    desk = Desk([window("chromium", "New Tab", address="0xeee", focus=0)])
    a, started = apps(entries, desk)
    out = opened(a, live=False)
    assert out.note.startswith("dry run: would open https://example.com") and started == []


def test_a_browser_that_refuses_is_an_error(entries):  # noqa: F811
    desk = Desk([window("chromium", address="0xeee", focus=0)])
    a = Apps(dirs=[(d, False) for d in entries], clients=desk.list_clients, monitors=desk.monitors, active=desk.active,
             spawn=desk.spawn, dispatch=desk.dispatch, start=lambda argv: (1, ""))
    assert "would not open the page" in opened(a).error
