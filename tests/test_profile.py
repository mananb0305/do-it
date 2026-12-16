import dataclasses
import json
from pathlib import Path

from do_it import cli
from do_it.linux import profile as P

BIND_SECRET = "sk-FAKE-BIND-SECRET-0001"
LUCID_SECRET = "FAKE-LUCID-CMD-SECRET-0002"
EXEC_SECRET = "FAKE-EXEC-TOKEN-0003"


def bind(modmask, key, desc, **extra):
    return {"modmask": modmask, "key": key, "description": desc, "dispatcher": "HL.Dispatcher(exec_cmd)",
            "arg": "", "mouse": False, "non_consuming": False, **extra}


BINDS = [
    bind(64, "Super_L", "App launcher (tap Super)"),
    bind(64, "Return", "Open terminal", arg=f"kitty --token {BIND_SECRET}"),
    bind(8, "Tab", "Window switcher, every workspace"),
    bind(64, "C", "Close window"),
    *[bind(64, str(n % 10), f"Workspace {n}") for n in range(1, 11)],
    bind(0, "XF86AudioMute", "Mute"),
    bind(0, "F1", "Mute"),
    bind(68, "S", "Scratchpad, or put away the open special workspace"),
    bind(0, "mouse:272", "Find the pointer", non_consuming=True),
    bind(64, "Escape", "", submap="capture"),
]

HYPR = {
    "j/version": {"version": "0.57.2"},
    "j/monitors": [{"name": "eDP-1", "width": 1920, "height": 1080, "refreshRate": 144.005, "scale": 1.25,
                    "x": 0, "y": 0, "transform": 0, "focused": True, "disabled": False}],
    "j/workspaces": [{"name": "1", "tiledLayout": "dwindle"}, {"name": "special:comms", "tiledLayout": "dwindle"}],
    "j/workspacerules": [{"workspaceString": "1", "persistent": True, "onCreatedEmpty": f"run {BIND_SECRET}"}],
    "j/layers": {"eDP-1": {"levels": {"0": [{"namespace": "awww-daemon"}], "2": [{"namespace": "quickshell"}]}}},
    "j/getoption input:kb_layout": {"str": "us"},
    "j/getoption input:kb_variant": {"str": ""},
    "j/getoption input:kb_options": {"str": "grp:alt_shift_toggle"},
    "j/binds": BINDS,
}


def fake_hypr(table):
    def hypr(command):
        if command not in table:
            raise RuntimeError("Hyprland is not running")
        return table[command]
    return hypr


def no_hypr(command):
    raise RuntimeError("Hyprland is not running")


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def machine_root(tmp: Path) -> Path:
    root = tmp / "root"
    write(root / "etc/os-release", 'NAME="Arch Linux"\nPRETTY_NAME="Arch Linux"\nID=arch\n')
    write(root / "proc/sys/kernel/osrelease", "7.3.8-arch1-1\n")
    write(root / "proc/cpuinfo", "".join(f"processor\t: {i}\nmodel name\t: AMD Ryzen 7 5800H\ncpu cores\t: 8\n\n"
                                         for i in range(16)))
    write(root / "proc/meminfo", "MemTotal:       23911868 kB\nMemFree: 1 kB\n")
    write(root / "sys/class/power_supply/ACAD/type", "Mains\n")
    write(root / "sys/class/power_supply/BAT0/type", "Battery\n")
    for slot, cls, vendor, device in (("0000:01:00.0", "0x030000", "0x10de", "0x25a0"),
                                      ("0000:02:00.0", "0x020000", "0x8086", "0x1234")):
        for name, value in (("class", cls), ("vendor", vendor), ("device", device)):
            write(root / f"sys/bus/pci/devices/{slot}/{name}", value + "\n")
    write(root / "usr/share/hwdata/pci.ids",
          "# comment\n10de  NVIDIA Corporation\n\t1234  Other\n\t25a0  GA107M [GeForce RTX 3050 Ti Mobile]\n"
          "8086  Intel Corporation\n")
    return root


def keybinds_json(tmp: Path) -> Path:
    binds = [
        {"keys": "SUPER + Super_L", "desc": "App launcher (tap Super)", "category": "Lucid", "cmd": "launcher"},
        {"keys": "SUPER + Return", "desc": "Open terminal", "category": "Apps", "cmd": f"kitty {LUCID_SECRET}"},
        {"keys": "F1", "desc": "Mute", "category": "Function keys", "lua": f"os.execute('{LUCID_SECRET}')"},
        {"keys": "SUPER + {key}", "desc": "Workspace {n}", "category": "Workspaces", "each": []},
    ]
    return write(tmp / "keybinds.json", json.dumps({"version": 1, "binds": binds}))


def app_dirs(tmp: Path):
    system, user, flatpak = tmp / "usr", tmp / "home", tmp / "flatpak"
    entry = "[Desktop Entry]\nType=Application\n"
    write(system / "firefox.desktop", entry + f"Name=Firefox\nStartupWMClass=firefox\nExec=firefox {EXEC_SECRET}\n"
          "Categories=Network;WebBrowser;\n[Desktop Action new]\nName=New Window\n")
    write(system / "kitty.desktop", entry + "Name=kitty\nCategories=System;TerminalEmulator;\n")
    write(system / "helper.desktop", entry + "Name=Hidden Helper\nNoDisplay=true\n")
    write(system / "gone.desktop", entry + "Name=Removed By User\n")
    write(user / "gone.desktop", entry + "Name=Removed By User\nHidden=true\n")
    write(system / "kde/org.kde.dolphin.desktop", entry + "Name=Dolphin\nCategories=System;FileManager;\n")
    write(flatpak / "org.videolan.VLC.desktop", entry + "Name=VLC media player\nCategories=AudioVideo;\n")
    (flatpak / "dangling.desktop").symlink_to(tmp / "nowhere.desktop")
    return ((system, False), (flatpak, True), (user, False))


def full_profile(tmp: Path) -> P.DeskProfile:
    return P.read_profile(root=machine_root(tmp), hypr=fake_hypr(HYPR), keybinds=keybinds_json(tmp),
                          app_dirs=app_dirs(tmp), xdg_defaults=lambda: ("firefox.desktop", "kde-org.kde.dolphin.desktop"))


def test_machine_reads_os_cpu_memory_gpu_and_battery(tmp_path):
    m = P.read_machine(machine_root(tmp_path))
    assert m == P.Machine("Arch Linux", "7.3.8-arch1-1", "AMD Ryzen 7 5800H", 8, 16, 22.8,
                          ("NVIDIA Corporation GA107M [GeForce RTX 3050 Ti Mobile]",), True)


def test_desktop_reads_hyprland_keyboard_shell_and_workspaces(tmp_path):
    d = P.read_desktop(fake_hypr(HYPR), "wayland", lucid=True)
    assert d == P.Desktop("Hyprland 0.57.2", "wayland", "Lucid (quickshell)", "us, options grp:alt_shift_toggle",
                          "dwindle", ("1 persistent",), ("special:comms",))


def test_keys_are_descriptions_never_commands(tmp_path):
    profile = full_profile(tmp_path)
    text = P.render(profile)
    dump = json.dumps(dataclasses.asdict(profile))
    for secret in (BIND_SECRET, LUCID_SECRET, EXEC_SECRET):
        assert secret not in text and secret not in dump
    assert "- Open terminal: super+return" in text


def test_keys_put_essentials_first_and_use_lucid_categories(tmp_path):
    keys = P.read_keys(fake_hypr(HYPR), keybinds_json(tmp_path))
    by_desc = {k.desc: k for k in keys}
    assert [k.desc for k in keys[:5]] == ["App launcher (tap Super)", "Window switcher, every workspace",
                                         "Workspace 1-10", "Close window",
                                         "Scratchpad, or put away the open special workspace"]
    assert by_desc["App launcher (tap Super)"].combos == ("super",)
    assert by_desc["Workspace 1-10"].combos == ("super+1 to super+0",)
    assert by_desc["Mute"] == P.Key("Mute", ("xf86audiomute", "f1"), "Function keys")
    assert by_desc["Open terminal"].category == "Apps"
    assert "Find the pointer" not in by_desc and "" not in by_desc


def test_keys_without_lucid_file_fall_in_one_group(tmp_path):
    keys = P.read_keys(fake_hypr(HYPR), tmp_path / "missing.json")
    assert {k.category for k in keys} == {"Essentials", "Keys"}


def test_apps_list_classes_skip_hidden_and_resolve_defaults(tmp_path):
    apps = P.read_apps(app_dirs(tmp_path), "firefox.desktop", "kde-org.kde.dolphin.desktop")
    classes = {a.name: a.wm_class for a in apps.installed}
    assert classes == {"Firefox": "firefox", "kitty": "kitty", "Dolphin": "kde-org.kde.dolphin",
                       "VLC media player": "org.videolan.VLC"}
    assert apps.browser.name == "Firefox" and apps.file_manager.name == "Dolphin"
    assert [t.name for t in apps.terminals] == ["kitty"]


def test_render_trims_the_longest_list_to_the_budget(tmp_path):
    profile = full_profile(tmp_path)
    many = tuple(P.App(f"App number {i}", f"org.example.app{i}", ("Utility",)) for i in range(400))
    profile = dataclasses.replace(profile, apps=dataclasses.replace(profile.apps, installed=many))
    text = P.render(profile, budget=3000)
    assert len(text) <= 3000
    assert "more apps not listed)" in text and "App number 0" in text and "App number 399" not in text
    assert "- App launcher (tap Super): super" in text
    assert "## Protected apps: never type into or click these" in text


def test_missing_sources_drop_only_their_section(tmp_path):
    def broken():
        raise FileNotFoundError("xdg-mime")

    profile = P.read_profile(root=tmp_path / "empty", hypr=no_hypr, keybinds=tmp_path / "none.json",
                             app_dirs=app_dirs(tmp_path), xdg_defaults=broken)
    assert profile.machine is profile.displays is profile.keys is profile.window_rules is None
    assert profile.desktop.name != "" and profile.apps.browser is None and profile.apps.installed
    assert profile.protected
    text = P.render(profile)
    assert "## Apps" in text and "## Keys" not in text and "Machine:" not in text


def test_profile_command_prints_text_and_json(tmp_path, monkeypatch, capsys):
    profile = full_profile(tmp_path)
    monkeypatch.setattr(P, "read_profile", lambda: profile)
    assert cli.main(["profile"]) == 0
    assert capsys.readouterr().out.strip() == P.render(profile)
    assert cli.main(["profile", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["machine"]["cpu"] == "AMD Ryzen 7 5800H"
