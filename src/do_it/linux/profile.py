"""What Do It knows about this desk before it looks at the screen: the
machine, the desktop's own rules (Hyprland binds or KDE Plasma shortcuts,
workspaces) and the installed apps, as compact text for the brains' prompts.

Only read-only, non-secret sources: /etc, /proc, /sys, Hyprland's j/* queries,
KWin/kglobalaccel D-Bus queries, desktop entries, xdg-mime and
~/.config/lucid/keybinds.json. Never the environment, .env, other home files,
a bind's command or argument, an entry's Exec line, the hostname or the user name."""
from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

BUDGET = 6000
LUCID_KEYBINDS = Path.home() / ".config/lucid/keybinds.json"
# Later directories override earlier ones, as XDG gives the user's entries precedence.
APP_DIRS = (
    (Path("/usr/share/applications"), False),
    (Path("/var/lib/flatpak/exports/share/applications"), True),
    (Path.home() / ".local/share/flatpak/exports/share/applications", True),
    (Path.home() / ".local/share/applications", False),
)
BROWSER_MIME, FILES_MIME = "x-scheme-handler/https", "inode/directory"
USEFUL_CATEGORIES = frozenset({
    "WebBrowser", "Network", "Office", "Development", "TextEditor", "Graphics", "AudioVideo", "Audio",
    "Video", "Chat", "InstantMessaging", "Email", "FileManager", "TerminalEmulator", "Utility", "Game",
})
SHELLS = ("quickshell", "waybar", "hyprpanel", "ags", "eww", "ironbar", "nwg-panel")
# Bind descriptions an agent reaches for most, in the order they are listed.
ESSENTIALS = tuple(re.compile(p, re.I) for p in (
    r"app launcher", r"command launcher", r"window switcher", r"overview", r"^workspace \d+$",
    r"^move window to workspace \d+$", r"close window", r"fullscreen", r"floating", r"scratchpad|stash",
    r"screenshot", r"^terminal$", r"file manager", r"show keybinds",
))
KDE_ESSENTIALS = tuple(re.compile(p, re.I) for p in (
    r"application launcher|rofi launcher", r"\bkrunner\b", r"^walk through windows$",
    r"^switch to desktop \d+$", r"^window to desktop \d+$",
    r"spectacle|capture (rectangular|entire|active|current)",
    r"^konsole$", r"^dolphin$", r"^lock session$", r"^show desktop$",
))
_KDE_CATEGORIES = {
    "kwin": "KWin",
    "plasmashell": "Plasma",
    "ksmserver": "Session",
    "kmix": "Audio",
    "org_kde_powerdevil": "Power",
    "kde keyboard layout switcher": "Keyboard",
}
_KDE_CATEGORY_ORDER = ("Essentials", "KWin", "Plasma", "Session", "Apps", "Audio", "Power", "Keyboard")
MODS = ((64, "super"), (4, "ctrl"), (8, "alt"), (1, "shift"))

Hypr = Callable[[str], object]


@dataclass(frozen=True)
class Machine:
    os: str
    kernel: str
    cpu: str
    cores: int
    threads: int
    ram_gib: float
    gpus: tuple[str, ...]
    battery: bool


@dataclass(frozen=True)
class Display:
    name: str
    mode: str
    scale: float
    position: str
    transform: int
    focused: bool


@dataclass(frozen=True)
class Desktop:
    name: str
    session: str
    shell: str = ""
    keyboard: str = ""
    tiling: str = ""
    workspace_rules: tuple[str, ...] = ()
    specials: tuple[str, ...] = ()


@dataclass(frozen=True)
class Key:
    desc: str
    combos: tuple[str, ...]
    category: str


@dataclass(frozen=True)
class WindowRules:
    notes: tuple[str, ...]


@dataclass(frozen=True)
class App:
    name: str
    wm_class: str
    categories: tuple[str, ...]


@dataclass(frozen=True)
class Apps:
    browser: App | None
    file_manager: App | None
    terminals: tuple[App, ...]
    installed: tuple[App, ...]


@dataclass(frozen=True)
class DeskProfile:
    machine: Machine | None
    displays: tuple[Display, ...] | None
    desktop: Desktop | None
    keys: tuple[Key, ...] | None
    window_rules: WindowRules | None
    apps: Apps | None
    protected: tuple[str, ...] | None


# ---- readers: each raises on a missing source, and read_profile drops that section


def read_machine(root: Path) -> Machine:
    release = dict(line.split("=", 1) for line in (root / "etc/os-release").read_text().splitlines() if "=" in line)
    cpuinfo = (root / "proc/cpuinfo").read_text()
    model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
    threads = len(re.findall(r"^processor\s*:", cpuinfo, re.M))
    cores = re.search(r"^cpu cores\s*:\s*(\d+)", cpuinfo, re.M)
    mem_kib = int(re.search(r"^MemTotal:\s*(\d+)", (root / "proc/meminfo").read_text(), re.M).group(1))
    supplies = (root / "sys/class/power_supply").glob("*/type")
    return Machine(
        os=release.get("PRETTY_NAME", release.get("NAME", "Linux")).strip('"'),
        kernel=(root / "proc/sys/kernel/osrelease").read_text().strip(),
        cpu=model.group(1).strip() if model else "",
        cores=int(cores.group(1)) if cores else threads,
        threads=threads,
        ram_gib=round(mem_kib / 1024**2, 1),
        gpus=_gpus(root),
        battery=any(t.read_text().strip() == "Battery" for t in supplies),
    )


def _gpus(root: Path) -> tuple[str, ...]:
    """Display controllers from sysfs, named from pci.ids. Not lspci: its config-space
    reads wake a runtime-suspended discrete GPU, which takes over a second."""
    ids = next((p.read_text(errors="replace") for p in (root / "usr/share/hwdata/pci.ids",
                                                         root / "usr/share/misc/pci.ids") if p.is_file()), "")
    gpus = []
    for dev in sorted((root / "sys/bus/pci/devices").glob("*")):
        if not (dev / "class").read_text().startswith("0x03"):
            continue
        vendor, device = ((dev / f).read_text().strip().removeprefix("0x") for f in ("vendor", "device"))
        block = re.search(rf"^{vendor}  (.+)\n((?:[\t#].*\n)*)", ids, re.M)
        name = block and re.search(rf"^\t{device}  (.+)$", block.group(2), re.M)
        gpus.append(f"{block.group(1)} {name.group(1)}" if name else f"PCI {vendor}:{device}")
    return tuple(gpus)


def read_displays(hypr: Hypr) -> tuple[Display, ...]:
    return tuple(
        Display(m["name"], f"{m['width']}x{m['height']}@{round(m['refreshRate'])}Hz", m["scale"],
                f"{m['x']},{m['y']}", m.get("transform", 0), bool(m.get("focused")))
        for m in hypr("j/monitors") if not m.get("disabled"))


def read_desktop(hypr: Hypr, session: str, lucid: bool) -> Desktop:
    def option(name: str) -> str:
        value = hypr(f"j/getoption input:{name}").get("str", "")
        return "" if value == "[[EMPTY]]" else value

    layout, variant, options = option("kb_layout"), option("kb_variant"), option("kb_options")
    keyboard = layout + (f" ({variant})" if variant else "") + (f", options {options}" if options else "")
    workspaces = hypr("j/workspaces")
    namespaces = {layer["namespace"] for monitor in hypr("j/layers").values()
                  for level in monitor["levels"].values() for layer in level}
    shell = ", ".join(s for s in SHELLS if s in namespaces)
    if lucid:
        shell = f"Lucid ({shell})" if shell else "Lucid"
    rules = []
    for r in hypr("j/workspacerules"):
        flags = [f for f, on in (("persistent", r.get("persistent")), ("default", r.get("default"))) if on]
        if r.get("monitor"):
            flags.append(f"on {r['monitor']}")
        rules.append(f"{r['workspaceString']} {' '.join(flags)}".strip())
    return Desktop(
        name=f"Hyprland {hypr('j/version')['version']}", session=session, shell=shell, keyboard=keyboard,
        tiling=next((w["tiledLayout"] for w in workspaces if w.get("tiledLayout")), ""),
        workspace_rules=tuple(rules),
        specials=tuple(sorted(w["name"] for w in workspaces if w["name"].startswith("special:"))),
    )


def _collect_combos(binds: list[dict]) -> tuple[dict[str, list[str]], dict[str, str]]:
    combos: dict[str, list[str]] = {}
    components: dict[str, str] = {}
    for b in binds:
        desc, key = b.get("description", ""), b.get("key", "")
        if not desc or not key or b.get("non_consuming"):  # non-consuming binds only watch input
            continue
        mods = [name for bit, name in MODS if b["modmask"] & bit]
        key = key.lower()
        combo = "super" if mods == ["super"] and key in ("super_l", "super_r") else "+".join(mods + [key])
        combos.setdefault(desc, [])
        if combo not in combos[desc]:
            combos[desc].append(combo)
        if comp := b.get("component", ""):
            components.setdefault(desc, comp)
    return combos, components


def read_keys(hypr: Hypr, keybinds: Path) -> tuple[Key, ...]:
    """Binds by description, with the category Lucid's keybinds.json gives each. Only a bind's
    keys and description are read: its dispatcher argument can hold a command with secrets."""
    categories = []
    if keybinds.is_file():
        for b in json.loads(keybinds.read_text()).get("binds", []):
            pattern = re.sub(r"\\\{\w+\\\}", r".+?", re.escape(b.get("desc", "")))
            categories.append((re.compile(f"^{pattern}$"), b.get("category", "")))
    default = "Other" if categories else "Keys"

    combos, _ = _collect_combos(hypr("j/binds"))

    def category(desc: str) -> str:
        if any(p.search(desc) for p in ESSENTIALS):
            return "Essentials"
        return next((c for p, c in categories if c and p.match(desc)), default)

    keys = []
    for desc, cs in combos.items():
        cs.sort(key=lambda c: "mouse" in c)  # keyboard first
        keys.append(Key(desc, tuple(cs[:3]), category(desc)))
    rank = {c: i for i, c in enumerate(["Essentials"] + [c for _, c in categories])}
    essential = lambda k: next((i for i, p in enumerate(ESSENTIALS) if p.search(k.desc)), 0)  # noqa: E731
    keys.sort(key=lambda k: (rank.get(k.category, len(rank)), essential(k)))
    return _collapse_numbered(keys)


def _collapse_numbered(keys: list[Key]) -> tuple[Key, ...]:
    """"Workspace 1" .. "Workspace 10" become one "Workspace 1-10" line."""
    out: list[Key] = []
    for k in keys:
        m = re.fullmatch(r"(.*\D)(\d+)", k.desc)
        prev = out[-1] if out else None
        pm = prev and re.fullmatch(r"(.*?\D)(\d+)(?:-(\d+))?", prev.desc)
        if (m and pm and pm.group(1) == m.group(1) and int(pm.group(3) or pm.group(2)) + 1 == int(m.group(2))
                and prev.category == k.category and len(prev.combos) == len(k.combos) == 1):
            first = prev.combos[0].split(" to ")[0]
            out[-1] = Key(f"{m.group(1)}{pm.group(2)}-{m.group(2)}", (f"{first} to {k.combos[0]}",), k.category)
        else:
            out.append(k)
    return tuple(out)


def read_window_rules(lucid: bool) -> WindowRules:
    notes = [
        "Hyprland does not expose its window rules over IPC, so they are not listed here.",
        "A new window can open on a workspace that is not on screen: find it by class in the window list "
        "and switch to its workspace.",
        "Special workspaces (special:NAME) are scratchpads drawn over the current workspace; "
        "the same key opens and closes one.",
    ]
    if lucid:
        # The user's own account of their setup; Hyprland gives no way to check it.
        notes.insert(1, "Apps started from the Super launcher open on a new workspace of their own.")
    return WindowRules(tuple(notes))


def read_displays_kde() -> tuple[Display, ...]:
    """Read KDE Plasma displays from KWin, falling back to `displays.list_displays()`."""
    from . import kwin
    from .displays import list_displays

    try:
        mons = kwin.monitors()
    except Exception:
        mons = []
    if mons:
        return tuple(
            Display(
                m["name"],
                f"{m['width']}x{m['height']}@{round(m['refreshRate'])}Hz"
                if m.get("refreshRate") else f"{m['width']}x{m['height']}",
                m["scale"],
                f"{m['x']},{m['y']}",
                m.get("transform", 0),
                bool(m.get("focused")),
            )
            for m in mons
        )
    displays = list_displays()
    if not displays:
        raise RuntimeError("No KDE displays found")
    return tuple(
        Display(
            f"display-{d.display_id}",
            f"{round(d.width_pt * d.scale)}x{round(d.height_pt * d.scale)}",
            d.scale,
            f"{round(d.x)},{round(d.y)}",
            0,
            d.is_main,
        )
        for d in displays
    )


def _kde_version() -> str:
    if shutil.which("kwin_wayland"):
        try:
            done = subprocess.run(["kwin_wayland", "--version"], capture_output=True, text=True, timeout=1)
            if done.returncode == 0:
                if m := re.search(r"(\d+\.\d+(?:\.\d+)*)", done.stdout):
                    return f"KDE Plasma {m.group(1)}"
        except Exception:
            pass
    return "KDE Plasma"


def read_desktop_kde(session: str) -> Desktop:
    """Read KDE Plasma desktop metadata, keyboard layout, and virtual desktops from KWin."""
    from . import kwin

    raw = kwin.query_desk()
    try:
        layout, variant, options = kwin.keyboard_layout()
    except Exception:
        layout, variant, options = "", "", ""
    keyboard = ", ".join(p for p in (
        layout + (f" ({variant})" if variant else ""),
        f"options {options}" if options else "",
    ) if p)
    all_desktops = raw.get("desktops") or ()
    cur_num = (raw.get("desktop") or {}).get("number")
    desktops = []
    for d in all_desktops:
        num = d.get("number")
        name = (d.get("name") or "").strip()
        label = f"{num}: {name}" if num and name else name or (f"Desktop {num}" if num else "")
        if label:
            if cur_num and num == cur_num and len(all_desktops) > 1:
                label += " (current)"
            desktops.append(label)
    return Desktop(
        name=_kde_version(),
        session=session,
        shell="Plasma",
        keyboard=keyboard,
        workspace_rules=tuple(desktops),
    )


def read_keys_kde() -> tuple[Key, ...]:
    """Read KDE global shortcuts from `kwin.keybinds()` grouped into Essentials and components."""
    from . import kwin

    combos, components = _collect_combos(kwin.keybinds())
    all_essentials = ESSENTIALS + KDE_ESSENTIALS

    def category(desc: str) -> str:
        if any(p.search(desc) for p in all_essentials):
            return "Essentials"
        comp = components.get(desc, "")
        low = comp.lower()
        if low in _KDE_CATEGORIES:
            return _KDE_CATEGORIES[low]
        if low.endswith(".desktop"):
            return "Apps"
        return comp or "Keys"

    keys = []
    for desc, cs in combos.items():
        cs.sort(key=lambda c: "mouse" in c)
        keys.append(Key(desc, tuple(cs[:3]), category(desc)))
    rank = {c: i for i, c in enumerate(_KDE_CATEGORY_ORDER)}

    def essential_idx(k: Key) -> int:
        return next((i for i, p in enumerate(all_essentials) if p.search(k.desc)), len(all_essentials))

    def natural_key(desc: str) -> tuple:
        return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in re.split(r"(\d+)", desc))

    keys.sort(key=lambda k: (rank.get(k.category, len(rank)), k.category, essential_idx(k), natural_key(k.desc)))
    return _collapse_numbered(keys)


def read_window_rules_kde() -> WindowRules:
    return WindowRules((
        "KDE Plasma does not expose KWin window rules over D-Bus, so custom placement rules are not listed here.",
        "A window can live on another virtual desktop, be minimized, or be pinned across all desktops: "
        "use focus or switch desktops to reach it.",
        "Panels and docks (plasmashell) stay above normal windows; Do It's own windows are excluded from window lookup.",
    ))




ENTRY_KEYS = frozenset({"Type", "Name", "StartupWMClass", "NoDisplay", "Hidden", "Categories"})


def _desktop_entry(path: Path) -> dict[str, str]:
    """The [Desktop Entry] keys the profile uses. Exec is never kept: it can carry tokens."""
    entry: dict[str, str] = {}
    inside = False
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("["):
            if inside:
                break
            inside = line.strip() == "[Desktop Entry]"
        elif inside and "=" in line:
            key, value = (s.strip() for s in line.split("=", 1))
            if key in ENTRY_KEYS:
                entry.setdefault(key, value)
    return entry


def read_apps(dirs, browser_id: str, files_id: str) -> Apps:
    """Installed apps with the window class to expect: StartupWMClass, else the desktop
    file id, which is the flatpak app id and usually the Wayland app id."""
    found: dict[str, tuple[App, bool, int] | None] = {}
    for directory, flatpak in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.desktop")):
            entry_id = str(path.relative_to(directory)).replace("/", "-").removesuffix(".desktop")
            try:
                e = _desktop_entry(path)
            except OSError:  # a dangling export symlink
                continue
            if e.get("Type") != "Application" or e.get("Hidden") == "true" or not e.get("Name"):
                found[entry_id] = None
                continue
            categories = tuple(c for c in e.get("Categories", "").split(";") if c)
            useful = bool(e.get("StartupWMClass") or flatpak) + bool(USEFUL_CATEGORIES.intersection(categories))
            found[entry_id] = (App(e["Name"], e.get("StartupWMClass") or entry_id, categories),
                               e.get("NoDisplay") != "true", useful)
    listed = sorted((f for f in found.values() if f and f[1]), key=lambda f: (-f[2], f[0].name.lower()))
    installed = tuple(dict.fromkeys(f[0] for f in listed))

    def default(entry_id: str) -> App | None:
        f = found.get(entry_id.removesuffix(".desktop"))
        return f[0] if f else None

    return Apps(default(browser_id), default(files_id),
                tuple(a for a in installed if "TerminalEmulator" in a.categories), installed)


def _xdg_defaults() -> tuple[str, str]:
    """Desktop ids of the default browser and file manager (xdg-mime is a slow shell script: run both at once)."""
    procs = [subprocess.Popen(["xdg-mime", "query", "default", mime], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True) for mime in (BROWSER_MIME, FILES_MIME)]
    browser, files = (p.communicate(timeout=3)[0].strip() for p in procs)
    return browser, files


def _soft(read, *args):
    try:
        return read(*args)
    except Exception:  # any missing tool, file or field drops only its own section
        return None


def read_profile(root: Path = Path("/"), hypr: Hypr | None = None, keybinds: Path = LUCID_KEYBINDS,
                 app_dirs=APP_DIRS, xdg_defaults: Callable[[], tuple[str, str]] = _xdg_defaults) -> DeskProfile:
    from ..config import load_config
    from . import desktop, session_type
    from .hyprland import ask, socket_path

    session = session_type()
    desk_name = desktop()
    apps = _soft(read_apps, app_dirs, *(_soft(xdg_defaults) or ("", "")))
    protected = _soft(lambda: tuple(load_config().protected_apps))

    if hypr is None and desk_name == "kde":
        kde_desktop = _soft(read_desktop_kde, session)
        return DeskProfile(
            machine=_soft(read_machine, root),
            displays=_soft(read_displays_kde),
            desktop=kde_desktop or Desktop("kde", session),
            keys=_soft(read_keys_kde),
            window_rules=read_window_rules_kde() if kde_desktop else None,
            apps=apps,
            protected=protected,
        )

    if hypr is None:
        path = socket_path()
        hypr = lambda command: ask(command, path)  # noqa: E731
    lucid = keybinds.is_file()
    hyprland = _soft(read_desktop, hypr, session, lucid)
    return DeskProfile(
        machine=_soft(read_machine, root),
        displays=_soft(read_displays, hypr),
        desktop=hyprland or Desktop(desk_name or "unknown", session),
        keys=_soft(read_keys, hypr, keybinds),
        window_rules=read_window_rules(lucid) if hyprland else None,
        apps=apps,
        protected=protected,
    )


# ---- rendering


def _app(a: App) -> str:
    return a.name if a.wm_class.lower() == a.name.lower() else f"{a.name}: {a.wm_class}"


def _render(p: DeskProfile, keep: dict[str, int]) -> str:
    out = ["# This desk"]
    if m := p.machine:
        cpu = f"{m.cpu} ({m.cores} cores, {m.threads} threads)" if m.cpu else f"{m.threads} CPU threads"
        line = f"Machine: {m.os}, kernel {m.kernel}; {cpu}; {m.ram_gib:g} GiB RAM"
        line += f"; GPU: {', '.join(m.gpus)}" if m.gpus else ""
        out.append(line + ("; laptop (has a battery)." if m.battery else "."))
    if p.displays:
        out.append("Displays: " + "; ".join(
            f"{d.name} {d.mode}, scale {d.scale:g}, at {d.position}"
            + (f", transform {d.transform}" if d.transform else "")
            + (", focused" if d.focused and len(p.displays) > 1 else "") for d in p.displays) + ".")
    if d := p.desktop:
        parts = [f"{d.name} ({d.session})"] + [f"{label} {value}" for label, value in (
            ("shell", d.shell), ("keyboard", d.keyboard), ("tiling layout", d.tiling)) if value]
        out.append("Desktop: " + "; ".join(parts) + ".")
        if d.workspace_rules:
            out.append("Workspace rules: " + ", ".join(d.workspace_rules) + ".")
        if d.specials:
            out.append("Special workspaces that exist now: " + ", ".join(d.specials) + ".")
    if p.window_rules:
        out += ["", "## How windows open"] + [f"- {n}" for n in p.window_rules.notes]
    if p.keys:
        is_kde = bool(p.desktop and ("kde" in p.desktop.name.lower() or "plasma" in p.desktop.name.lower()))
        keys_label = "KDE Plasma shortcuts" if is_kde else "Hyprland binds"
        out += ["", f"## Keys ({keys_label}; super is the Windows key)"]
        category = None
        for k in p.keys[:keep["keys"]]:
            if k.category != category:
                out.append(f"{k.category}:")
                category = k.category
            out.append(f"- {k.desc}: {', '.join(k.combos)}")
        if hidden := len(p.keys) - keep["keys"]:
            out.append(f"({hidden} more binds not listed)")
    if a := p.apps:
        out += ["", "## Apps (name: window class; a guess from the file name when the app declares none)"]
        defaults = [f"{label}: {_app(x)}" for label, x in (("Browser", a.browser), ("File manager", a.file_manager)) if x]
        if a.terminals:
            defaults.append("Terminal: " + ", ".join(_app(t) for t in a.terminals))
        if defaults:
            out.append("; ".join(defaults) + ".")
        if a.installed:
            out.append("Installed: " + "; ".join(_app(x) for x in a.installed[:keep["apps"]]) + ".")
        if hidden := len(a.installed) - keep["apps"]:
            out.append(f"({hidden} more apps not listed)")
    if p.protected:
        out += ["", "## Protected apps: never type into or click these", ", ".join(p.protected)]
    return "\n".join(out)


def render(p: DeskProfile, budget: int = BUDGET) -> str:
    """Markdown under `budget` characters, cutting the longest list (apps or binds) one item at a time."""
    keep = {"keys": len(p.keys or ()), "apps": len(p.apps.installed) if p.apps else 0}
    while len(text := _render(p, keep)) > budget and any(keep.values()):
        longest = max(keep, key=keep.__getitem__)
        keep[longest] -= 1
    return text


@functools.cache
def desk_profile() -> str:
    """The profile as prompt text, or "" off Linux. Read once per process (about 0.1 s);
    desk_profile.cache_clear() reads the desk again."""
    from . import is_linux

    return render(read_profile()) if is_linux() else ""
