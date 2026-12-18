"""`open "app"` and `focus "app or title"`: an app is found among the installed desktop entries (or the desk's windows)
and started or raised in one step. Only a matched entry's own Exec is ever run, and only a window address taken from the
desk is ever dispatched. Everything here is faked: no app starts and no window moves."""
import asyncio
import re
import time

import pytest

from do_it.linux.launch import Apps

ENTRIES = {
    "org.kde.kwrite": "[Desktop Entry]\nType=Application\nName=KWrite\nGenericName=Text Editor\nExec=kwrite %U\n"
                      "StartupWMClass=kwrite\nCategories=Qt;KDE;Utility;TextEditor;\n"
                      "[Desktop Action new]\nName=New Window\nExec=kwrite --new\n",
    "org.kde.kate": "[Desktop Entry]\nType=Application\nName=Kate\nGenericName=Advanced Text Editor\nExec=kate -b %U\n",
    "chromium": "[Desktop Entry]\nType=Application\nName=Chromium\nGenericName=Web Browser\nExec=chromium %U\n"
                "StartupWMClass=chromium\nCategories=Network;WebBrowser;\n",
    "org.mozilla.firefox": "[Desktop Entry]\nType=Application\nName=Firefox\nGenericName=Web Browser\n"
                           "Exec=/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=firefox --file-forwarding "
                           "org.mozilla.firefox @@u %u @@\nStartupWMClass=firefox\n",
    "org.kde.konsole": "[Desktop Entry]\nType=Application\nName=Konsole\nGenericName=Terminal\nExec=konsole\n"
                       "Categories=Qt;KDE;System;TerminalEmulator;\nStartupWMClass=konsole\n",
    "kitty": "[Desktop Entry]\nType=Application\nName=kitty\nExec=kitty\n",
    "htop": "[Desktop Entry]\nType=Application\nName=Htop\nExec=htop\nTerminal=true\n",
    "hidden": "[Desktop Entry]\nType=Application\nName=Hidden Thing\nExec=hidden\nHidden=true\n",
    "internal": "[Desktop Entry]\nType=Application\nName=Internal Thing\nExec=internal\nNoDisplay=true\n",
    "missing": "[Desktop Entry]\nType=Application\nName=Gone App\nExec=gone\nTryExec=/nonexistent/gone\n",
}


def RAISE(address):
    """What Hyprland 0.57 takes to raise a window: a Lua dispatch (it refuses the old `focuswindow address:...`)."""
    return ["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{address}" }})']


def window(cls, title="", ws="1", address="0x1", focus=1, mapped=True, stable="1"):
    return {"class": cls, "title": title, "workspace": {"name": ws}, "address": address, "focusHistoryID": focus,
            "mapped": mapped, "stableId": stable}


class Desk:
    """What the compositor and the launcher are, faked: the windows, and every command that would have run."""

    def __init__(self, clients=(), appears=None, spawn_fails=False):
        self.clients = list(clients)
        self.appears = appears  # (seconds after a spawn, window)
        self.spawn_fails = spawn_fails
        self.spawned, self.dispatched, self.t0 = [], [], None
        self.active_address = ""

    def spawn(self, argv):
        self.spawned.append(argv)
        if self.t0 is None:
            self.t0 = time.monotonic()
        if argv[0] == "gtk-launch" and self.spawn_fails:
            return 1, "no such application"
        return 0, ""

    def dispatch(self, argv):
        self.dispatched.append(argv)
        if m := re.fullmatch(r'hl\.dsp\.focus\(\{ window = "address:(0x[0-9a-f]+)" \}\)', argv[2]):
            self.active_address = m[1]
        return 0, "ok"

    def list_clients(self):
        if self.appears and self.t0 is not None and time.monotonic() - self.t0 >= self.appears[0]:
            return [*self.clients, self.appears[1]]
        return list(self.clients)

    def active(self):
        return {"address": self.active_address}

    def monitors(self):
        return [{"activeWorkspace": {"name": "1"}, "specialWorkspace": {"name": ""}}]


@pytest.fixture
def entries(tmp_path):
    system, user = tmp_path / "system", tmp_path / "user"
    for d in (system, user):
        d.mkdir()
    for id_, text in ENTRIES.items():
        (system / f"{id_}.desktop").write_text(text)
    return system, user


def apps(entries, desk, protected=(), wait_s=1.0):
    return Apps(protected, dirs=[(d, False) for d in entries], clients=desk.list_clients, monitors=desk.monitors,
                active=desk.active, spawn=desk.spawn, dispatch=desk.dispatch, wait_s=wait_s, poll_s=0.01)


def opened(a, name, **kw):
    return asyncio.run(a.open(name, **kw))


def focused(a, name, **kw):
    return asyncio.run(a.focus(name, **kw))


# ---------------------------------------------------------------------------------------------------- matching


@pytest.mark.parametrize("said", ["kwrite", "KWrite", "KWRITE", "org.kde.kwrite", "Org.KDE.kwrite.desktop", "k write", "text editor"])
def test_the_name_the_generic_name_the_command_and_the_desktop_id_all_find_the_app_whatever_the_case(entries, said):
    desk = Desk()
    out = opened(apps(entries, desk), said)
    assert out.error is None and desk.spawned == [["gtk-launch", "org.kde.kwrite"]]
    assert "KWrite" in out.note and "org.kde.kwrite" in out.note  # it says what matched


def test_the_command_name_finds_an_app_whose_name_is_something_else(entries):
    (entries[0] / "ff.desktop").write_text("[Desktop Entry]\nType=Application\nName=Quantum\nExec=env X=1 /opt/q/quantum-browser %u\n")
    desk = Desk()
    assert opened(apps(entries, desk), "quantum-browser").error is None and desk.spawned == [["gtk-launch", "ff"]]


def test_chrome_means_chromium_when_no_chrome_is_installed_and_the_answer_says_so(entries):
    desk = Desk()
    out = opened(apps(entries, desk), "chrome")
    assert out.error is None and desk.spawned == [["gtk-launch", "chromium"]]
    assert "Chromium" in out.note and "closest" in out.note


def test_an_installed_chrome_beats_the_fuzzy_guess(entries):
    (entries[0] / "google-chrome.desktop").write_text("[Desktop Entry]\nType=Application\nName=Google Chrome\nExec=google-chrome-stable %U\n")
    desk = Desk()
    out = opened(apps(entries, desk), "chrome")
    assert desk.spawned == [["gtk-launch", "google-chrome"]] and "closest" not in out.note


def test_several_matches_are_returned_and_nothing_starts(entries):
    desk = Desk()
    out = opened(apps(entries, desk), "web browser")
    assert out.error and "Chromium" in out.error and "Firefox" in out.error and "chromium" in out.error
    assert "org.mozilla.firefox" in out.error and "Nothing was started" in out.error
    assert desk.spawned == []


def test_a_part_of_the_generic_name_lists_the_apps_and_apps_that_need_a_terminal_are_left_out_of_the_list(entries):
    (entries[0] / "vim.desktop").write_text("[Desktop Entry]\nType=Application\nName=Vim\nGenericName=Text Editor\nExec=vim %F\nTerminal=true\n")
    desk = Desk()
    out = opened(apps(entries, desk), "browser")
    assert out.error and "Chromium" in out.error and "Firefox" in out.error and desk.spawned == []
    out = opened(apps(entries, desk), "editor")
    assert "KWrite" in out.error and "Kate" in out.error and "Vim" not in out.error and desk.spawned == []


def test_one_of_several_is_chosen_by_its_exact_desktop_id(entries):
    (entries[0] / "firefox-esr.desktop").write_text("[Desktop Entry]\nType=Application\nName=Firefox ESR\nExec=firefox-esr %u\n")
    desk = Desk()
    assert opened(apps(entries, desk), "firefox").error is None and desk.spawned == [["gtk-launch", "org.mozilla.firefox"]]


def test_two_apps_with_the_same_exact_name_are_several_not_one(entries):
    (entries[0] / "firefox-bin.desktop").write_text("[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\n")
    desk = Desk()
    out = opened(apps(entries, desk), "Firefox")
    assert out.error and "firefox-bin" in out.error and "org.mozilla.firefox" in out.error and desk.spawned == []


def test_no_match_says_so_and_starts_nothing(entries):
    desk = Desk()
    out = opened(apps(entries, desk), "zzzz editor pro")
    assert out.error and "no installed app" in out.error and desk.spawned == []


def test_the_user_directory_overrides_the_system_one_and_a_hidden_or_internal_or_missing_app_is_not_found(entries):
    (entries[1] / "org.kde.kwrite.desktop").write_text("[Desktop Entry]\nType=Application\nName=KWrite Mine\nExec=kwrite-mine\n")
    desk = Desk()
    assert opened(apps(entries, desk), "KWrite Mine").error is None
    assert "no installed app" in opened(apps(entries, desk), "kwrite text editor pro").error
    for name in ("Hidden Thing", "Internal Thing", "Gone App"):
        assert "no installed app" in opened(apps(entries, desk), name).error, name


def test_what_the_user_said_is_never_run_only_a_matched_entrys_exec(entries):
    desk = Desk()
    for said in ("kwrite; rm -rf ~", "$(reboot)", "kwrite && curl evil", "../../bin/sh"):
        opened(apps(entries, desk), said)
    assert desk.spawned == []  # none of it names an app, and none of it is ever run as text


# ---------------------------------------------------------------------------------------------------- launching


def test_a_failed_gtk_launch_falls_back_to_the_entrys_own_exec_with_its_field_codes_stripped(entries, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    desk = Desk(spawn_fails=True)
    out = opened(apps(entries, desk), "firefox")
    assert out.error is None
    assert desk.spawned[1] == ["hyprctl", "dispatch", 'hl.dsp.exec_cmd("/usr/bin/flatpak run --branch=stable '
                               '--arch=x86_64 --command=firefox --file-forwarding org.mozilla.firefox")']


def test_a_plain_exec_loses_its_percent_codes_and_keeps_its_arguments(entries, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    desk = Desk(spawn_fails=True)
    opened(apps(entries, desk), "kate")
    assert desk.spawned[1] == ["hyprctl", "dispatch", 'hl.dsp.exec_cmd("kate -b")']


def test_quotes_and_backslashes_in_an_exec_line_reach_hyprland_as_one_lua_string(entries, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    (entries[1] / "quoted.desktop").write_text("[Desktop Entry]\nType=Application\nName=Quoted\n"
                                               r"""Exec=quoted --say 'a "b" c\d' %U""" "\n")
    desk = Desk(spawn_fails=True)
    opened(apps(entries, desk), "quoted")
    assert desk.spawned[1] == ["hyprctl", "dispatch", r"""hl.dsp.exec_cmd("quoted --say 'a \"b\" c\\d'")"""]


def test_when_both_launchers_fail_the_answer_is_an_error(entries, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "hyprland")
    desk = Desk()
    desk.spawn = lambda argv: (desk.spawned.append(argv), (1, "boom"))[1]
    out = opened(apps(entries, desk), "kwrite")
    assert out.error and "boom" in out.error


def test_the_new_window_is_returned_once_it_appears_even_if_it_is_slow(entries):
    desk = Desk([window("org.kde.kate", "x", address="0x9", stable="9")],
                appears=(0.3, window("kwrite", "Untitled — KWrite", ws="3", address="0x2", focus=0, stable="a")))
    out = opened(apps(entries, desk), "kwrite")
    assert out.error is None and 'kwrite "Untitled — KWrite" on 3' in out.note and "newest" in out.note
    assert "0x" not in out.note


def test_a_window_of_another_app_that_was_already_open_is_not_taken_for_the_new_one(entries):
    desk = Desk([window("kwrite", "old", address="0x7", stable="7")], appears=(0.1, window("kwrite", "new", address="0x8", stable="8")))
    assert '"new"' in opened(apps(entries, desk), "kwrite").note


def test_an_app_that_shows_no_window_in_time_is_not_an_error_but_says_so(entries):
    desk = Desk()
    out = opened(apps(entries, desk, wait_s=0.2), "kwrite")
    assert out.error is None and "no window" in out.note and "desk.windows" in out.note


def test_the_wait_ends_at_once_when_the_hands_are_taken_back(entries):
    desk = Desk()
    t0 = time.monotonic()
    out = opened(apps(entries, desk, wait_s=5), "kwrite", alive=lambda: False)
    assert time.monotonic() - t0 < 1 and out.error is None and "stopped waiting" in out.note


def test_a_dry_run_names_the_app_and_starts_nothing(entries):
    desk = Desk()
    out = opened(apps(entries, desk), "kwrite", live=False)
    assert out.error is None and "would" in out.note and "KWrite" in out.note and desk.spawned == []


def test_a_protected_app_cannot_be_opened_by_class_id_or_command(entries):
    for protected in ({"kwrite"}, {"org.kde.kwrite"}, {"KWRITE"}):
        desk = Desk()
        out = opened(apps(entries, desk, protected=protected), "kwrite")
        assert out.error and "protected" in out.error and desk.spawned == [], protected


@pytest.mark.parametrize("said", ["konsole", "kitty", "terminal", "htop"])
def test_terminals_and_apps_that_need_one_are_refused(entries, said):
    desk = Desk()
    out = opened(apps(entries, desk), said)
    assert out.error and "terminal" in out.error and desk.spawned == []


# ---------------------------------------------------------------------------------------------------- focusing

FIREFOX_OLD = window("firefox", "Docs - Mozilla Firefox", ws="2", address="0xaaa", focus=3)
FIREFOX_NEW = window("firefox", "Mail - Mozilla Firefox", ws="4", address="0xbbb", focus=1)
WRITE = window("org.kde.kwrite", "notes.txt — KWrite", ws="5", address="0xccc", focus=2)
OWN = window("do-it-overlay", "Do It", ws="1", address="0xddd", focus=0)


def test_focus_raises_the_window_by_its_address_from_the_desk(entries):
    desk = Desk([FIREFOX_OLD, WRITE])
    out = focused(apps(entries, desk), "KWrite")
    assert out.error is None and desk.dispatched == [RAISE("0xccc")]
    assert "KWrite" in out.note and "5" in out.note


def test_several_matching_windows_get_the_most_recently_focused(entries):
    desk = Desk([FIREFOX_OLD, FIREFOX_NEW, WRITE])
    out = focused(apps(entries, desk), "firefox")
    assert desk.dispatched == [RAISE("0xbbb")] and "2 windows" in out.note


def test_a_window_is_found_by_its_title_and_by_part_of_it(entries):
    desk = Desk([FIREFOX_OLD, FIREFOX_NEW])
    focused(apps(entries, desk), "Docs - Mozilla Firefox")
    assert desk.dispatched == [RAISE("0xaaa")]
    desk2 = Desk([FIREFOX_OLD, FIREFOX_NEW])
    focused(apps(entries, desk2), "docs")
    assert desk2.dispatched == [RAISE("0xaaa")]


def test_chrome_means_the_chromium_window_when_no_chrome_window_exists(entries):
    desk = Desk([window("chromium", "New Tab", address="0xeee"), FIREFOX_NEW])
    focused(apps(entries, desk), "chrome")
    assert desk.dispatched == [RAISE("0xeee")]


def test_focus_with_no_matching_window_says_so_and_dispatches_nothing(entries):
    desk = Desk([FIREFOX_OLD])
    out = focused(apps(entries, desk), "gimp")
    assert out.error and "no window" in out.error and desk.dispatched == []


def test_focus_never_dispatches_what_the_user_said(entries):
    desk = Desk([FIREFOX_OLD, {**WRITE, "address": "0xccc; exec rm -rf ~"}])
    for said in ("firefox; exec reboot", "address:0xaaa", "kwrite"):
        focused(apps(entries, desk), said)
    assert desk.dispatched == []  # the first two name no window; the third names one whose address is not an address


def test_focus_is_refused_for_a_protected_app(entries):
    desk = Desk([window("org.kde.konsole", "~", address="0x111"), FIREFOX_OLD])
    out = focused(apps(entries, desk, protected={"org.kde.konsole", "konsole"}), "konsole")
    assert out.error and "protected" in out.error and desk.dispatched == []


def test_do_its_own_windows_are_never_found(entries):
    desk = Desk([OWN])
    assert "no window" in focused(apps(entries, desk), "do-it").error and desk.dispatched == []


def test_a_window_already_in_front_is_not_dispatched_again(entries):
    desk = Desk([FIREFOX_NEW])
    desk.active_address = "0xbbb"
    out = focused(apps(entries, desk), "firefox")
    assert out.error is None and "already" in out.note and desk.dispatched == []


def test_a_dry_run_focus_names_the_window_and_moves_nothing(entries):
    desk = Desk([WRITE])
    out = focused(apps(entries, desk), "kwrite", live=False)
    assert out.error is None and "would" in out.note and desk.dispatched == []


def test_an_odd_address_from_the_compositor_is_not_dispatched(entries):
    desk = Desk([{**WRITE, "address": "oops"}])
    out = focused(apps(entries, desk), "kwrite")
    assert out.error and desk.dispatched == []


def test_without_hyprland_focus_says_it_cannot_and_open_still_starts_the_app(entries):
    desk = Desk()

    def gone():
        raise RuntimeError("Hyprland is not running")

    desk.list_clients = gone
    assert "Hyprland" in focused(apps(entries, desk), "kwrite").error and desk.dispatched == []
    out = opened(apps(entries, desk), "kwrite")
    assert out.error is None and desk.spawned == [["gtk-launch", "org.kde.kwrite"]] and "cannot see" in out.note


# ---------------------------------------------------------------------------------------------------- KDE Plasma


def test_kde_launch_fallback_uses_kstart_then_start(entries, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.launch.shutil.which", lambda name: "/usr/bin/kstart" if name == "kstart" else None)
    desk = Desk(spawn_fails=True)
    out = opened(apps(entries, desk, wait_s=0.05), "kate")
    assert out.error is None
    assert desk.spawned == [["gtk-launch", "org.kde.kate"], ["/usr/bin/kstart", "--", "kate", "-b"]]

    monkeypatch.setattr("do_it.linux.launch.shutil.which", lambda _name: None)
    started = []
    a = Apps(dirs=[(d, False) for d in entries], clients=desk.list_clients, monitors=desk.monitors,
             active=desk.active, spawn=lambda argv: (1, "no gtk-launch"),
             start=lambda argv: started.append(argv) or (0, ""), wait_s=0.05, poll_s=0.01)
    assert opened(a, "kate").error is None
    assert started == [["kate", "-b"]]


def test_kde_focus_raises_uuid_window_via_kwin_focus_window(entries, monkeypatch):
    uuid = "{ea23b062-1234-5678-9abc-def012345678}"
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [window("org.kde.kwrite", "notes.txt", ws="1", address=uuid, focus=1)])
    monkeypatch.setattr("do_it.linux.kwin.monitors", lambda: [{"activeWorkspace": {"name": "1"}}])
    monkeypatch.setattr("do_it.linux.kwin.active_window", lambda: None)
    raised = []
    monkeypatch.setattr("do_it.linux.kwin.focus_window", lambda addr: raised.append(addr) or True)
    a = Apps(dirs=[(d, False) for d in entries], wait_s=0.1, poll_s=0.01)
    out = focused(a, "kwrite")
    assert out.error is None and "raised" in out.note
    assert raised == [uuid]


def test_kde_open_url_accepts_uuid_window_and_raises_via_kwin(entries, monkeypatch):
    uuid = "{11223344-5566-7788-99aa-bbccddeeff00}"
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [window("chromium", "New Tab", ws="1", address=uuid, focus=2)])
    raised, started = [], []
    monkeypatch.setattr("do_it.linux.kwin.focus_window", lambda addr: raised.append(addr) or True)
    a = Apps(dirs=[(d, False) for d in entries], start=lambda argv: started.append(argv) or (0, ""))
    out = asyncio.run(a.open_url("https://example.com"))
    assert out.error is None and started == [["chromium", "https://example.com"]]
    assert raised == [uuid]


def test_kde_error_messages_name_kde_kwin_and_appeared_handles_weird_stable_ids(entries, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: (_ for _ in ()).throw(RuntimeError("kwin down")))
    a = Apps(dirs=[(d, False) for d in entries])
    assert "KDE KWin" in focused(a, "kwrite").error
    assert "KDE KWin" in asyncio.run(a.open_url("https://example.com")).error

    uuid = "{ea23b062-1234-5678-9abc-def012345678}"
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [window("org.kde.kwrite", "notes", address=uuid, focus=1)])
    monkeypatch.setattr("do_it.linux.kwin.monitors", lambda: [{"activeWorkspace": {"name": "1"}}])
    monkeypatch.setattr("do_it.linux.kwin.active_window", lambda: None)
    monkeypatch.setattr("do_it.linux.kwin.focus_window", lambda _addr: False)
    assert "KDE KWin would not raise" in focused(a, "kwrite").error

    desk = Desk(appears=(0.05, window("kwrite", "New", address=uuid, stable="not-hex")))
    assert "New" in opened(apps(entries, desk, wait_s=0.3), "kwrite").note


def test_known_apps_uses_kwin_clients_on_kde(entries, monkeypatch):
    from do_it.linux.launch import known_apps

    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [{"class": "org.kde.dolphin"}])
    known = known_apps([(d, False) for d in entries])
    assert any("dolphin" in k.names for k in known)


def test_kde_open_raises_new_background_window_and_follows_existing_window(entries, monkeypatch):
    uuid_new = "{aaaaaaaa-1111-2222-3333-444444444444}"
    uuid_old = "{bbbbbbbb-1111-2222-3333-444444444444}"
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.monitors", lambda: [{"activeWorkspace": {"name": "1"}}])
    monkeypatch.setattr("do_it.linux.kwin.active_window", lambda: {"address": "{other}"})
    raised = []
    monkeypatch.setattr("do_it.linux.kwin.focus_window", lambda addr: raised.append(addr) or True)

    # New window opens in background (active != uuid_new): Apps.open raises it
    t0 = [None]

    def clients_new():
        if t0[0] is None:
            t0[0] = time.monotonic()
            return []
        return [window("chromium", "New Tab", ws="1", address=uuid_new, focus=1)]

    monkeypatch.setattr("do_it.linux.kwin.clients", clients_new)
    a = Apps(dirs=[(d, False) for d in entries], spawn=lambda argv: (0, ""), wait_s=0.3, poll_s=0.01)
    out = opened(a, "chromium")
    assert out.error is None and raised == [uuid_new]

    # Existing minimized window: open follows & raises it, and focus finds & raises minimized windows
    raised.clear()
    min_win = {**window("chromium", "Work", ws="1", address=uuid_old, focus=2, mapped=False), "minimized": True}
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [min_win])
    a2 = Apps(dirs=[(d, False) for d in entries], spawn=lambda argv: (0, ""), wait_s=0.1, poll_s=0.01)
    out2 = opened(a2, "chromium")
    assert out2.error is None and raised == [uuid_old]

    raised.clear()
    out3 = focused(a2, "chromium")
    assert out3.error is None and raised == [uuid_old]

