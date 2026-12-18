"""KDE Plasma and Hyprland support in `linux/doctor.py`, `linux/profile.py`, and `safety/desk.py`."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from do_it.linux import doctor
from do_it.linux import profile as P
from do_it.safety import desk
from do_it.safety.consequence import Consequence
from do_it.types import DisplayGeometry

LINUX = sys.platform.startswith("linux")

KDE_RAW_DESK = {
    "activeOutput": "eDP-1",
    "screens": [
        {"name": "eDP-1", "geo": [0, 0, 1920, 1080], "scale": 1.5, "workArea": [0, 32, 1920, 1048]},
    ],
    "desktop": {"id": "d1", "name": "Desktop 1", "number": 1},
    "desktops": [
        {"id": "d1", "name": "Desktop 1", "number": 1},
        {"id": "d2", "name": "Work", "number": 2},
    ],
    "activeId": "{win-1}",
    "wins": [],
    "docks": [],
}

KDE_BINDS = [
    {"description": "Switch to Desktop 3", "modmask": 64, "key": "f3", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Switch to Desktop 1", "modmask": 64, "key": "f1", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Switch to Desktop 2", "modmask": 64, "key": "f2", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Switch to Desktop 4", "modmask": 64, "key": "f4", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Close Window", "modmask": 8, "key": "f4", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Toggle Overview", "modmask": 64, "key": "w", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Toggle Fullscreen", "modmask": 64, "key": "f", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Walk Through Windows", "modmask": 8, "key": "tab", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Kill Window", "modmask": 68, "key": "escape", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Quick Tile Window to the Left", "modmask": 64, "key": "left", "component": "kwin", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Activate Task Manager Entry 2", "modmask": 64, "key": "2", "component": "plasmashell", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Activate Task Manager Entry 1", "modmask": 64, "key": "1", "component": "plasmashell", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Lock Session", "modmask": 64, "key": "l", "component": "ksmserver", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "KRunner", "modmask": 8, "key": "f2", "component": "org.kde.krunner.desktop", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Launch Spectacle", "modmask": 65, "key": "s", "component": "org.kde.spectacle.desktop", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Emoji Selector", "modmask": 64, "key": ".", "component": "org.kde.plasma.emojier.desktop", "non_consuming": False, "mouse": False, "submap": ""},
    {"description": "Ignored Watch", "modmask": 0, "key": "a", "component": "kwin", "non_consuming": True, "mouse": False, "submap": ""},
]


def _stub_doctor_env(monkeypatch, kind: str, desk_name: str):
    monkeypatch.setattr(doctor, "session_type", lambda: kind)
    monkeypatch.setattr(doctor, "desktop", lambda: desk_name)
    monkeypatch.setattr(doctor, "_capture_row", lambda k: ("Screen capture", "ok", "stub"))
    monkeypatch.setattr(doctor, "_input_row", lambda k: ("Input control", "ok", "stub"))
    monkeypatch.setattr(doctor, "_monitor_row", lambda k: ("Input monitor", "ok", "stub"))
    monkeypatch.setattr(doctor, "_a11y_row", lambda: ("Accessibility", "ok", "AT-SPI, 1 app(s) publish their controls"))
    monkeypatch.setattr(doctor, "_chromium_row", lambda: ("Chromium a11y", "not running", "stub"))
    monkeypatch.setattr(doctor, "_mic_row", lambda: ("Microphone", "ok", "--voice"))


def test_doctor_checks_window_guard_for_kde_and_hyprland(monkeypatch):
    _stub_doctor_env(monkeypatch, "wayland", "kde")
    monkeypatch.setattr("do_it.linux.kwin.is_available", lambda: True)
    rows = dict((name, (status, why)) for name, status, why in doctor.checks())
    assert rows["Window guard"] == ("ok", "KWin scripting (protected apps, windows)")

    monkeypatch.setattr("do_it.linux.kwin.is_available", lambda: False)
    rows = dict((name, (status, why)) for name, status, why in doctor.checks())
    assert rows["Window guard"] == ("MISSING", "org.kde.KWin /Scripting not reachable")

    _stub_doctor_env(monkeypatch, "wayland", "hyprland")
    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: "/run/hypr/x/.socket.sock")
    rows = dict((name, (status, why)) for name, status, why in doctor.checks())
    assert rows["Window guard"] == ("ok", "Hyprland IPC")

    monkeypatch.setattr("do_it.linux.hyprland.socket_path", lambda: None)
    rows = dict((name, (status, why)) for name, status, why in doctor.checks())
    assert rows["Window guard"] == ("MISSING", "Hyprland socket not reachable")

    _stub_doctor_env(monkeypatch, "x11", "kde")
    assert "Window guard" not in [name for name, _, _ in doctor.checks()]


def test_doctor_window_guard_fix_and_kde_notes(monkeypatch):
    monkeypatch.setattr(doctor, "desktop", lambda: "kde")
    fix = doctor.fix_for("Window guard", "wayland")
    assert "KWin" in fix and "kwin_wayland" in fix

    monkeypatch.setattr(doctor, "desktop", lambda: "hyprland")
    fix = doctor.fix_for("Window guard", "wayland")
    assert "Hyprland" in fix and "socket" in fix

    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: None)
    out = doctor.notes([
        ("Session", "wayland", "kde"),
        ("Window guard", "MISSING", "org.kde.KWin /Scripting not reachable"),
    ])
    joined = "\n".join(out)
    assert "kscreen-doctor" in joined and "sudo pacman -S kscreen" in joined
    assert "wl-paste" in joined and "wl-clipboard" in joined and "transfer clipboard" in joined
    assert "Plasma Global Shortcuts" in joined


def _fake_machine(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "proc/sys/kernel").mkdir(parents=True)
    (root / "sys/class/power_supply").mkdir(parents=True)
    (root / "sys/bus/pci/devices").mkdir(parents=True)
    (root / "etc/os-release").write_text('PRETTY_NAME="Arch Linux"\n')
    (root / "proc/sys/kernel/osrelease").write_text("7.3.8-arch1-1\n")
    (root / "proc/cpuinfo").write_text("processor\t: 0\nmodel name\t: Test CPU\ncpu cores\t: 1\n")
    (root / "proc/meminfo").write_text("MemTotal:       1048576 kB\n")
    return root


def test_kde_profile_reads_kwin_and_renders_kde_shortcuts(tmp_path, monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.session_type", lambda: "wayland")
    monkeypatch.setattr("do_it.linux.kwin.query_desk", lambda: KDE_RAW_DESK)
    monkeypatch.setattr("do_it.linux.kwin.monitors", lambda: [
        {"name": "eDP-1", "x": 0, "y": 0, "width": 2880, "height": 1620, "scale": 1.5, "transform": 0, "focused": True}
    ])
    monkeypatch.setattr("do_it.linux.kwin.keyboard_layout", lambda: ("us", "intl", "ctrl:nocaps"))
    monkeypatch.setattr("do_it.linux.kwin.keybinds", lambda: KDE_BINDS)
    monkeypatch.setattr(P, "_kde_version", lambda: "KDE Plasma 6.8.4")

    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    (app_dir / "firefox.desktop").write_text("[Desktop Entry]\nType=Application\nName=Firefox\nStartupWMClass=firefox\n")

    prof = P.read_profile(
        root=_fake_machine(tmp_path),
        keybinds=tmp_path / "missing.json",
        app_dirs=((app_dir, False),),
        xdg_defaults=lambda: ("firefox.desktop", ""),
    )
    assert prof.displays == (P.Display("eDP-1", "2880x1620", 1.5, "0,0", 0, True),)
    assert prof.desktop == P.Desktop(
        name="KDE Plasma 6.8.4",
        session="wayland",
        shell="Plasma",
        keyboard="us (intl), options ctrl:nocaps",
        workspace_rules=("1: Desktop 1 (current)", "2: Work"),
    )
    assert prof.window_rules is not None
    by_desc = {k.desc: k for k in prof.keys}
    assert by_desc["Switch to Desktop 1-4"] == P.Key("Switch to Desktop 1-4", ("super+f1 to super+f4",), "Essentials")
    assert by_desc["Activate Task Manager Entry 1-2"] == P.Key("Activate Task Manager Entry 1-2", ("super+1 to super+2",), "Plasma")
    assert by_desc["Close Window"].category == "Essentials"
    assert by_desc["Toggle Overview"].category == "Essentials"
    assert by_desc["Toggle Fullscreen"].category == "Essentials"
    assert by_desc["Launch Spectacle"].category == "Essentials"
    assert by_desc["KRunner"].category == "Essentials"
    assert by_desc["Quick Tile Window to the Left"].category == "KWin"
    assert by_desc["Emoji Selector"].category == "Apps"
    assert "Ignored Watch" not in by_desc

    text = P.render(prof)
    assert "## Keys (KDE Plasma shortcuts; super is the Windows key)" in text
    assert "## Keys (Hyprland binds" not in text
    assert "Desktop: KDE Plasma 6.8.4 (wayland); shell Plasma; keyboard us (intl), options ctrl:nocaps." in text
    assert "Workspace rules: 1: Desktop 1 (current), 2: Work." in text
    assert "KDE Plasma does not expose KWin window rules over D-Bus" in text
    # JSON serializable
    json.dumps(prof.__dict__, default=lambda o: o.__dict__)


def test_kde_displays_fall_back_to_list_displays_and_missing_kwin_drops_sections(tmp_path, monkeypatch):
    monkeypatch.setattr("do_it.linux.kwin.monitors", lambda: (_ for _ in ()).throw(RuntimeError("no kwin")))
    monkeypatch.setattr("do_it.linux.displays.list_displays", lambda: [
        DisplayGeometry(1, 0, 0, 1920, 1080, 1.0, True),
    ])
    assert P.read_displays_kde() == (P.Display("display-1", "1920x1080", 1.0, "0,0", 0, True),)

    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.session_type", lambda: "wayland")
    monkeypatch.setattr("do_it.linux.displays.list_displays", lambda: [])
    monkeypatch.setattr("do_it.linux.kwin.query_desk", lambda: (_ for _ in ()).throw(RuntimeError("no kwin")))
    monkeypatch.setattr("do_it.linux.kwin.keybinds", lambda: (_ for _ in ()).throw(RuntimeError("no accel")))

    prof = P.read_profile(root=tmp_path / "empty", keybinds=tmp_path / "none.json", app_dirs=(), xdg_defaults=lambda: ("", ""))
    assert prof.displays is prof.keys is prof.window_rules is None
    assert prof.desktop == P.Desktop("kde", "wayland")


def test_safety_desk_reads_kde_binds_and_falls_back_on_error(monkeypatch):
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.keybinds", lambda: KDE_BINDS)
    know = desk.read(terminals=("org.kde.konsole",))
    assert know.asks_for({"cmd", "l"}).ask == "Lock the screen?"
    assert know.asks_for({"option", "f2"}).ask.startswith("Open the runner")
    assert know.asks_for({"cmd", "control", "escape"}).ask == "Kill this window?"
    assert know.navigates({"cmd", "w"})
    assert know.navigates({"cmd", "f1"})
    assert know.navigates({"option", "tab"})
    assert know.is_terminal("org.kde.konsole")

    monkeypatch.setattr("do_it.linux.kwin.keybinds", lambda: (_ for _ in ()).throw(RuntimeError("dbus down")))
    fallback = desk.read(terminals=("org.kde.konsole",))
    assert fallback.asks_for({"cmd", "l"}).consequence is Consequence.SYSTEM
    assert not fallback.navigates({"cmd", "w"})


def test_doctor_phone_row_reports_ok_or_optional_never_missing(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("adb", "scrcpy", "wl-paste") else None)
    assert doctor._phone_row() == ("Phone", "ok", "adb + scrcpy ready")

    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("adb", "scrcpy") else None)
    name, status, detail = doctor._phone_row()
    assert (name, status) == ("Phone", "ok") and "wl-paste" in detail
    assert any("wl-paste" in n for n in doctor.notes([("Session", "wayland", "hyprland"), (name, status, detail)]))

    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: "/usr/bin/adb" if cmd == "adb" else None)
    assert doctor._phone_row() == ("Phone", "optional", "scrcpy not installed (adb found)")

    monkeypatch.setattr(doctor.shutil, "which", lambda cmd: None)
    assert doctor._phone_row() == ("Phone", "optional", "adb/scrcpy not installed")
    assert doctor.fix_for("Phone") is None


def test_doctor_json_outputs_structured_diagnostics(monkeypatch, capsys):
    from do_it import cli

    monkeypatch.setattr(cli, "_perm_checks", lambda: [
        ("Session", "wayland", "kde"),
        ("Screen capture", "ok", "pipewire"),
        ("Phone", "optional", "adb/scrcpy not installed"),
    ])

    async def fake_local(_cfg):
        return [("ollama", "not running (http://127.0.0.1:11434/v1)")]

    monkeypatch.setattr(cli, "_local_servers", fake_local)
    monkeypatch.setattr(cli, "_port_open", lambda _h, _p: False)
    monkeypatch.setattr("do_it.linux.session_type", lambda: "wayland")
    monkeypatch.setattr("do_it.linux.desktop", lambda: "kde")
    monkeypatch.setattr("do_it.capture.displays.list_displays", lambda: [
        DisplayGeometry(1, 0, 0, 1920, 1080, 1.5, True),
    ])
    monkeypatch.setattr("do_it.capture.displays.cursor_position", lambda: (100.0, 200.0))

    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) >= {
        "version", "session", "desktop", "checks", "displays",
        "keys", "local_servers", "configured", "brain_running", "notes", "fixes",
    }
    assert data["session"] == "wayland" and data["desktop"] == "kde"
    assert data["checks"][0] == {"name": "Session", "status": "wayland", "detail": "kde"}
    assert data["checks"][2] == {"name": "Phone", "status": "optional", "detail": "adb/scrcpy not installed"}
    assert data["displays"][0]["width_pt"] == 1920
    assert data["brain_running"] is False
    assert isinstance(data["keys"], dict) and "openai" in data["keys"]
