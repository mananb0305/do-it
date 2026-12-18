"""Unit tests for KDE Plasma detection, KWin Wayland backend, and guard integration."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from do_it.act.events import OSEvent
from do_it.linux import desktop, kwin
from do_it.linux.app.fastpath import bind as fastpath_bind
from do_it.linux.guard import Desk, Guard, KWinDesk, parse_report
from do_it.linux.hyprland import layout as hypr_layout
from do_it.phone._mirror import work_area


RAW_DESK = {
    "cursor": [450, 320],
    "activeOutput": "eDP-1",
    "screens": [
        {
            "name": "eDP-1",
            "geo": [0, 0, 1920, 1080],
            "scale": 1.5,
            "workArea": [0, 32, 1920, 980],
        },
        {
            "name": "HDMI-A-1",
            "geo": [1920, 0, 2560, 1440],
            "scale": 1,
            "workArea": [1920, 0, 2560, 1440],
        },
    ],
    "desktop": {"id": "d1", "name": "Desktop 1", "number": 1},
    "desktops": [
        {"id": "d1", "name": "Desktop 1", "number": 1},
        {"id": "d2", "name": "Desktop 2", "number": 2},
    ],
    "activeId": "{win-2}",
    "wins": [
        {
            "id": "{shell-bg}",
            "pid": 800,
            "cls": "plasmashell",
            "desktopFile": "",
            "caption": "",
            "geo": [0, 0, 1920, 1080],
            "minimized": False,
            "hidden": False,
            "fullScreen": False,
            "keepAbove": False,
            "onAllDesktops": True,
            "dock": False,
            "normal": False,
            "special": True,
            "desktopNumbers": [],
        },
        {
            "id": "{win-1}",
            "pid": 1001,
            "cls": "firefox",
            "desktopFile": "org.mozilla.firefox",
            "caption": "Mozilla Firefox",
            "geo": [0, 32, 1200, 900],
            "minimized": False,
            "hidden": False,
            "fullScreen": False,
            "keepAbove": False,
            "onAllDesktops": False,
            "dock": False,
            "normal": True,
            "special": False,
            "desktopNumbers": [1],
        },
        {
            "id": "{win-3}",
            "pid": 1003,
            "cls": "code",
            "desktopFile": "",
            "caption": "notes.md",
            "geo": [100, 100, 800, 600],
            "minimized": False,
            "hidden": False,
            "fullScreen": False,
            "keepAbove": False,
            "onAllDesktops": False,
            "dock": False,
            "normal": True,
            "special": False,
            "desktopNumbers": [2],
        },
        {
            "id": "{win-2}",
            "pid": 1002,
            "cls": "orca-ide",
            "desktopFile": "orca-ide",
            "caption": "Orca IDE with a very long window title that gets truncated",
            "geo": [200, 100, 1000, 800],
            "minimized": False,
            "hidden": False,
            "fullScreen": False,
            "keepAbove": False,
            "onAllDesktops": False,
            "dock": False,
            "normal": True,
            "special": False,
            "desktopNumbers": [1, 2],
        },
        {
            "id": "{win-pin}",
            "pid": 1004,
            "cls": "scrcpy",
            "desktopFile": "",
            "caption": "Pixel",
            "geo": [1500, 40, 380, 780],
            "minimized": False,
            "hidden": False,
            "fullScreen": False,
            "keepAbove": True,
            "onAllDesktops": True,
            "dock": False,
            "normal": True,
            "special": False,
            "desktopNumbers": [],
        },
        {
            "id": "{shell-dock}",
            "pid": 800,
            "cls": "plasmashell",
            "desktopFile": "",
            "caption": "",
            "geo": [0, 0, 1920, 32],
            "minimized": False,
            "hidden": False,
            "fullScreen": False,
            "keepAbove": True,
            "onAllDesktops": True,
            "dock": True,
            "normal": False,
            "special": True,
            "desktopNumbers": [],
        },
    ],
    "docks": [
        {"cls": "plasmashell", "caption": "", "geo": [0, 0, 1920, 32], "output": "eDP-1"},
    ],
}


# ----------------------------------------------------------- desktop() detection
def test_desktop_normalizes_plasma_and_falls_back(monkeypatch):
    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: None)
    for var in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        monkeypatch.delenv(var, raising=False)
    assert desktop() == ""

    monkeypatch.setenv("DESKTOP_SESSION", "/usr/share/wayland-sessions/plasmawayland")
    assert desktop() == "kde"

    monkeypatch.setenv("XDG_SESSION_DESKTOP", "plasma")
    assert desktop() == "kde"

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert desktop() == "kde"

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "plasma")
    assert desktop() == "kde"

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    assert desktop() == "ubuntu"

    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: "/run/hypr/x/.socket.sock")
    assert desktop() == "hyprland"


# ----------------------------------------------------------- normalizers
def test_normalize_monitors_matches_hyprland_and_work_area():
    mons = kwin.normalize_monitors(RAW_DESK)
    assert len(mons) == 2
    primary, external = mons
    assert primary == {
        "name": "eDP-1",
        "x": 0,
        "y": 0,
        "width": 2880,
        "height": 1620,
        "scale": 1.5,
        "transform": 0,
        "focused": True,
        "reserved": [0, 32, 0, 68],
        "activeWorkspace": {"id": 1, "name": "1"},
        "specialWorkspace": {"name": ""},
    }
    assert external["focused"] is False
    assert external["reserved"] == [0, 0, 0, 0]
    assert hypr_layout(mons) == (0, 0, 4480, 1440)
    assert work_area(mons) == (0, 32, 1920, 980)


def test_normalize_clients_skips_shell_and_computes_focus_history():
    clients = kwin.normalize_clients(RAW_DESK)
    assert [c["address"] for c in clients] == ["{win-1}", "{win-3}", "{win-2}", "{win-pin}"]
    by_id = {c["address"]: c for c in clients}

    assert by_id["{win-1}"]["class"] == "firefox"
    assert by_id["{win-1}"]["initialClass"] == "org.mozilla.firefox"
    assert by_id["{win-1}"]["workspace"] == {"id": 1, "name": "1"}
    assert by_id["{win-3}"]["initialClass"] == "code"
    assert by_id["{win-3}"]["workspace"] == {"id": 2, "name": "2"}
    assert by_id["{win-2}"]["workspace"] == {"id": 1, "name": "1"}  # current desktop in desktopNumbers
    assert by_id["{win-pin}"]["pinned"] is True
    assert by_id["{win-pin}"]["keepAbove"] is True
    assert by_id["{win-pin}"]["floating"] is True
    assert by_id["{win-pin}"]["workspace"] == {"id": 1, "name": "1"}

    # Active window gets focusHistoryID == 0; others ordered top-down from stackingOrder
    assert by_id["{win-2}"]["focusHistoryID"] == 0
    assert by_id["{win-pin}"]["focusHistoryID"] == 1
    assert by_id["{win-3}"]["focusHistoryID"] == 2
    assert by_id["{win-1}"]["focusHistoryID"] == 3


def test_normalize_clients_without_active_gives_no_zero_focus_history():
    raw = {**RAW_DESK, "activeId": ""}
    clients = kwin.normalize_clients(raw)
    assert all(c["focusHistoryID"] >= 1 for c in clients)


# ----------------------------------------------------------- window_at & summary
def test_window_at_excludes_do_it_and_returns_topmost(monkeypatch):
    ours = {
        "id": "{do-it}",
        "pid": 2000,
        "cls": "do-it-overlay",
        "desktopFile": "do-it-overlay",
        "caption": "overlay",
        "geo": [0, 0, 1920, 1080],
        "minimized": False,
        "hidden": False,
        "fullScreen": False,
        "keepAbove": True,
        "onAllDesktops": True,
        "dock": False,
        "normal": True,
        "special": False,
        "desktopNumbers": [],
    }
    raw = {**RAW_DESK, "wins": [*RAW_DESK["wins"], ours]}
    monkeypatch.setattr(kwin, "query_desk", lambda: raw)

    assert kwin.window_at(None)["address"] == "{win-2}"
    assert kwin.window_at((100, 50))["address"] == "{win-1}"  # under win-2 and win-pin
    assert kwin.window_at((500, 500))["address"] == "{win-2}"  # win-2 above win-1; win-3 is on desktop 2
    assert kwin.window_at((1600, 200))["address"] == "{win-pin}"  # pinned on top
    assert kwin.window_at((3000, 500)) is None
    monkeypatch.setattr(kwin, "_run_script", lambda js, wait_reply=True: "[450, 320]")
    assert kwin.cursor_at() == (450.0, 320.0)


def test_summary_matches_hyprland_shape(monkeypatch):
    binds = [
        {"description": "Switch to Desktop 1", "modmask": 64, "key": "f1", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
        {"description": "Move Window to Next Screen", "modmask": 65, "key": "right", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
        {"description": "Walk Through Windows", "modmask": 8, "key": "tab", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
        {"description": "Close Window", "modmask": 8, "key": "f4", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
    ]
    monkeypatch.setattr(kwin, "query_desk", lambda: RAW_DESK)
    monkeypatch.setattr(kwin, "keybinds", lambda: binds)

    s = kwin.summary(keys=True)
    assert s["on_screen"] == "workspace 1, workspace 1"
    assert s["windows"] == [
        'orca-ide "Orca IDE with a very long window title t…" on 1 (focused, on screen)',
        'scrcpy "Pixel" on 1 (newest, on screen)',
        'code "notes.md" on 2',
        'firefox "Mozilla Firefox" on 1 (on screen)',
    ]
    assert s["keys"] == ["super+f1: Switch to Desktop 1", "alt+tab: Walk Through Windows"]

    s_no_keys = kwin.summary(keys=False)
    assert "keys" not in s_no_keys


# ----------------------------------------------------------- qt keys & keybinds
@pytest.mark.parametrize("code, expected", [
    (0x11000030, (64, "f1")),
    (0x05000036, (4, "f7")),
    (0x09000033, (8, "f4")),
    (0x0B000001, (9, "tab")),
    (0x0B000002, (9, "tab")),
    (0x10000057, (64, "w")),
    (0x13000000, (65, "escape")),
    (0x17000012, (69, "left")),
    (0x04000020, (4, "space")),
    (0x08000060, (8, "`")),
    (0x01000003, (0, "delete")),
    (0x01000004, (0, "return")),
    (0x01000007, (0, "forwarddelete")),
    (0, None),
    (-1, None),
    (0x010000AE, None),  # unmapped Launch/media Qt key
])
def test_decode_qt_key(code, expected):
    assert kwin.decode_qt_key(code) == expected


def test_parse_shortcut_infos_and_fastpath_compat():
    infos = [
        ("Overview", "Toggle Overview", "kwin", "KWin", "default", "Default Context", [0x10000057], [0x10000057]),
        ("Walk Through Windows", "", "kwin", "KWin", "default", "Default Context", [0x09000001, 0x010000AE], []),
    ]
    parsed = kwin.parse_shortcut_infos(infos)
    assert parsed == [
        {"description": "Toggle Overview", "modmask": 64, "key": "w", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
        {"description": "Walk Through Windows", "modmask": 8, "key": "tab", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
    ]
    assert fastpath_bind(parsed, re.compile("toggle overview")) == "super+w"
    assert fastpath_bind(parsed, re.compile("walk through windows")) == "alt+tab"


# ----------------------------------------------------------- keyboard_layout
def test_keyboard_layout_parsing_and_fallback(monkeypatch, tmp_path):
    rc = "[Layout]\nLayoutList=us,de\nVariantList=,nodeadkeys\nOptions=grp:alt_shift_toggle\n"
    assert kwin.parse_kxkbrc(rc, index=1) == ("de", "nodeadkeys", "grp:alt_shift_toggle")
    assert kwin.parse_keyboard_layout([("", "", "English (US)"), ("de", "nodeadkeys", "German")], 1, rc) == (
        "de", "nodeadkeys", "grp:alt_shift_toggle"
    )
    assert kwin.parse_keyboard_layout([("", "", "English (US)")], 0, rc) == (
        "us", "", "grp:alt_shift_toggle"
    )
    assert kwin.parse_keyboard_layout(None, 1, rc) == ("de", "nodeadkeys", "grp:alt_shift_toggle")
    assert kwin.parse_keyboard_layout(None, 0, "") == ("", "", "")

    # Live keyboard_layout() fallback when D-Bus is unavailable
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "kxkbrc").write_text(rc, encoding="utf-8")
    monkeypatch.setattr("jeepney.io.blocking.open_dbus_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("no dbus")))
    assert kwin.keyboard_layout() == ("us", "", "grp:alt_shift_toggle")


# ----------------------------------------------------------- guard / KWinDesk
def test_parse_report_and_kwindesk_combos(monkeypatch):
    report = json.dumps({"active": ["konsole", "org.kde.konsole", "{1}", "zsh"],
                         "wins": [["konsole", "org.kde.konsole", 0, 0, 800, 600, "{1}", "zsh"]]})
    d = parse_report(report)
    assert d.active == ("konsole", "org.kde.konsole") and d.combos == frozenset()

    # KWinDesk enriches Desk.combos with cached kwin.keybinds(), failing soft when kglobalaccel is down
    monkeypatch.setattr(kwin, "keybinds", lambda: (_ for _ in ()).throw(RuntimeError("no kglobalaccel")))
    fake_conn = SimpleNamespace(unique_name=":1.42", close=lambda: None)
    kd = object.__new__(KWinDesk)
    kd.conn = fake_conn
    from do_it.linux import guard as lguard

    assert lguard._load_combos() == frozenset()

    monkeypatch.setattr(kwin, "keybinds", lambda: [
        {"description": "Switch to Desktop 1", "modmask": 64, "key": "f1", "component": "kwin",
         "non_consuming": False, "mouse": False, "submap": ""},
    ])
    combos = lguard._load_combos()
    assert (64, "f1") in combos

    # Guard allows compositor shortcuts through even when Konsole has focus
    g = Guard({"konsole"}, desk=lambda: Desk(("konsole",), d.windows, combos=combos, focus=d.focus))
    assert g(OSEvent("key_down", key="f1"), None, ["cmd"]) is None
    assert "protected" in g(OSEvent("key_down", key="c"), None, ["control"])


def test_kwin_cached_stack_cursor_at_and_focus_raise_window(monkeypatch):
    from do_it.linux import kwin

    kwin._invalidate_cache()
    calls = []

    def fake_run(js_body, wait_reply=True):
        calls.append(js_body)
        if "workspace.cursorPos" in js_body and "stackingOrder" not in js_body:
            return "[321, 654]"
        if "workspace.raiseWindow" in js_body:
            return "true"
        return json.dumps({
            "desktop": {"id": "d1", "name": "Desktop 1", "number": 1},
            "activeId": "{a}",
            "wins": [{"id": "{a}", "pid": 10, "cls": "chromium", "desktopFile": "chromium",
                      "caption": "Tab", "geo": [0, 0, 1200, 800], "minimized": False, "hidden": False,
                      "fullScreen": False, "keepAbove": False, "onAllDesktops": False,
                      "dock": False, "special": False, "desktopNumbers": [1]}],
        })

    monkeypatch.setattr(kwin, "_run_script", fake_run)
    assert kwin.cursor_at() == (321.0, 654.0)
    assert len(kwin.cached_stack(0.5)) == 1
    assert len(kwin.cached_stack(0.5)) == 1
    assert sum(1 for c in calls if "stackingOrder" in c and "raiseWindow" not in c) == 1
    assert kwin.focus_window("{a}") is True
    assert len(kwin.cached_stack(0.5)) == 1
    assert sum(1 for c in calls if "stackingOrder" in c and "raiseWindow" not in c) == 2

