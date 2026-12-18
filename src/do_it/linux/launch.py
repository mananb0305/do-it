"""`open "app"` and `focus "app or title"`: start an installed app, or raise a window, in one step. `open "https://..."`
opens a web page in a new tab of the browser in use.

An app is found among the installed desktop entries by its Name, GenericName, the command in its Exec line and its
desktop file id, ignoring case, with a close-spelling fallback ("chrome" finds Chromium when no Chrome is installed). It
is started through its own entry: `gtk-launch ID`, else Hyprland's `exec_cmd` with that entry's Exec line, its field codes
stripped. What the user or the model wrote is only ever compared with names; it is never run. A window is raised with
Hyprland's `hl.dsp.focus` and an address taken from the window list, never from the text.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..safety.user_rules import Known, UserRules, compile_rules, refusal as broken
from .app.state import APP_NAME
from .profile import APP_DIRS

log = logging.getLogger(__name__)

TERMINALS = frozenset({
    "alacritty", "kitty", "foot", "footclient", "wezterm", "konsole", "xterm", "urxvt", "rxvt", "gnome-terminal",
    "xfce4-terminal", "tilix", "terminator", "st", "ghostty", "lxterminal", "qterminal", "mate-terminal", "terminology",
    "sakura", "guake", "yakuake", "cool-retro-term", "ptyxis", "blackbox", "contour", "rio", "warp", "hyper", "tabby",
})
WRAPPERS = frozenset({"env", "flatpak", "snap", "sh", "bash", "zsh", "sudo", "nohup", "setsid"})
FIELD_CODE = re.compile(r"%[fFuUdDnNickvm]")
ADDRESS = re.compile(r"0x[0-9a-fA-F]+|\{[0-9a-fA-F][0-9a-fA-F-]{7,}\}|[0-9a-fA-F][0-9a-fA-F-]{7,}")
FUZZY = 0.7
GRACE_S = 0.6  # a new window of some other class is taken for the app's only after it has stood this long
ENTRY_KEYS = frozenset({"Type", "Name", "GenericName", "Exec", "TryExec", "Terminal", "StartupWMClass", "NoDisplay",
                        "Hidden", "Categories"})


@dataclass(frozen=True)
class Outcome:
    """`error` set: it did not happen, and says why. Else `note` says what did."""
    error: str | None = None
    note: str = ""


@dataclass(frozen=True)
class Entry:
    id: str  # the desktop file id, without ".desktop": what gtk-launch takes
    name: str
    generic: str
    exec: str
    wm_class: str
    categories: tuple[str, ...]
    terminal: bool  # the entry asks for a terminal to run in

    @property
    def command(self) -> str:
        """The program the Exec line runs, when that says something about the app."""
        try:
            words = shlex.split(self.exec)
        except ValueError:
            return ""
        i = 0
        while i < len(words) and (words[i] == "env" or re.fullmatch(r"[A-Za-z_]\w*=.*", words[i])):
            i += 1
        base = os.path.basename(words[i]) if i < len(words) else ""
        return "" if base in WRAPPERS else base

    @property
    def short(self) -> str:
        """The id without its vendor part: org.kde.kwrite -> kwrite."""
        return self.id.rsplit(".", 1)[-1] if "." in self.id else self.id

    @property
    def classes(self) -> set[str]:
        """What a window of this app may call itself."""
        return {c.lower() for c in (self.wm_class, self.id, self.short, self.command) if c}

    def label(self) -> str:
        return f"{self.name} ({self.id})"


def _group(path: Path) -> dict[str, str]:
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


def read_entries(dirs=APP_DIRS) -> list[Entry]:
    """The apps a user can start: later directories override earlier ones, as XDG gives the user's entries precedence."""
    found: dict[str, Entry | None] = {}
    for directory, _flatpak in dirs:
        if not Path(directory).is_dir():
            continue
        for path in sorted(Path(directory).rglob("*.desktop")):
            entry_id = str(path.relative_to(directory)).replace("/", "-").removesuffix(".desktop")
            try:
                e = _group(path)
            except OSError:  # a dangling export symlink
                continue
            try_exec = e.get("TryExec")
            usable = (e.get("Type") == "Application" and e.get("Name") and e.get("Exec") and e.get("Hidden") != "true"
                      and e.get("NoDisplay") != "true"
                      and (not try_exec or shutil.which(try_exec) or os.path.isfile(try_exec)))
            found[entry_id] = Entry(
                entry_id, e["Name"], e.get("GenericName", ""), e["Exec"], e.get("StartupWMClass", ""),
                tuple(c for c in e.get("Categories", "").split(";") if c), e.get("Terminal") == "true") if usable else None
    return [e for e in found.values() if e]


def tight(text: str) -> str:
    """Lower case, with everything but letters and digits gone: "Google-Chrome" and "google chrome" are one name."""
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def close(a: str, b: str) -> float:
    """How alike two tight names are, 0 when they differ too much in length or first letter to be one name."""
    if not a or not b or a[0] != b[0] or abs(len(a) - len(b)) > max(2, 0.4 * min(len(a), len(b))):
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def find(entries: list[Entry], said: str) -> tuple[list[Entry], str]:
    """The entries `said` names, from the first rule that finds any, and how: id, name, generic, part or close."""
    wanted = said.strip().lower()
    key = tight(said)
    if not key:
        return [], ""
    tiers = (
        ("id", lambda e: wanted in (e.id.lower(), e.id.lower() + ".desktop")),
        ("name", lambda e: key in {tight(e.name), tight(e.command), tight(e.short), tight(e.wm_class)} - {""}),
        ("generic", lambda e: key == tight(e.generic)),
        ("part", lambda e: len(key) >= 3 and any(key in tight(n) for n in (e.name, e.generic, e.command, e.short, e.wm_class))),
    )
    for how, test in tiers:
        if hits := [e for e in entries if test(e)]:
            return hits, how
    scored = [(max(close(key, tight(n)) for n in (e.name, e.command, e.short, e.wm_class)), e) for e in entries]
    scored = [(s, e) for s, e in scored if s >= FUZZY]
    if scored:
        best = max(s for s, _ in scored)
        return [e for s, e in scored if s >= best - 0.05], "close"
    return [], ""


def is_terminal(e: Entry) -> bool:
    return e.terminal or "TerminalEmulator" in e.categories or bool(e.classes & TERMINALS)


def exec_line(e: Entry) -> str | None:
    """The entry's own Exec line without field codes and flatpak's file-forwarding marks, as one shell line."""
    try:
        words = shlex.split(e.exec)
    except ValueError:
        return None
    words = [FIELD_CODE.sub("", w).replace("%%", "%") for w in words if w not in ("@@", "@@u")]
    words = [w for w in words if w]
    if not words or words[0].startswith("["):  # Hyprland would read a leading [..] as window rules
        return None
    return shlex.join(words)


# Browsers by the window class they show, and how each is told to open a page in a new tab of the running one.
FIREFOX_LIKE = ("firefox", "librewolf", "floorp", "waterfox", "zen")
CHROMIUM_LIKE = ("chromium", "chrome", "brave", "vivaldi", "microsoft-edge", "opera", "thorium")
STARTED_S = 1.0  # a browser handing a page to its running instance exits within this; one still running is fine


def browser_kind(c: dict) -> str:
    """ "firefox", "chromium" or "" for a window that is not a browser's."""
    names = " ".join({c.get("class", "").lower(), c.get("initialClass", "").lower()})
    return next((kind for kind, words in (("firefox", FIREFOX_LIKE), ("chromium", CHROMIUM_LIKE))
                 if any(w in names for w in words)), "")


def _usable_window(c: dict) -> bool:
    """Mapped or minimized windows (not hidden/Do It's own), so KDE minimized windows can still be raised."""
    return (c.get("mapped", True) or bool(c.get("minimized"))) and not c.get("hidden") and not c.get("class", "").startswith("do-it-")


def browser_window(clients: list[dict]) -> dict | None:
    """The browser window in front, else the one focused most recently."""
    found = [c for c in clients if _usable_window(c) and browser_kind(c)]
    return min(found, key=lambda c: c.get("focusHistoryID", 0), default=None)


def page_argv(e: Entry, kind: str, url: str, window: bool = False) -> list[str] | None:
    """The browser's own command line from its entry, opening `url` in a new tab (or with `window`, a new window): the
    Exec line without its field codes, then the address."""
    line = exec_line(e)
    if line is None:
        return None
    return [*shlex.split(line), *(["--new-window"] if window else ["--new-tab"] if kind == "firefox" else []), url]


def _start(argv: list[str]) -> tuple[int, str]:
    """Start a program detached and give it a moment: 0 when it handed off and exited, or is still running (it is
    then left to run, never stopped)."""
    try:  # no pipes: a browser that stays up would block on a full one
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except OSError as exc:
        return 127, f"{argv[0]}: {exc.strerror or exc}"
    try:
        return proc.wait(STARTED_S), ""
    except subprocess.TimeoutExpired:
        return 0, ""


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10, start_new_session=True,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, f"{argv[0]} is not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]} did not return"
    return done.returncode, (done.stderr or done.stdout).strip()


def _hypr(command: str):
    from . import hyprland

    return hyprland.ask(command)


def _desk_name() -> str:
    from . import desktop

    return {"kde": "KDE KWin", "hyprland": "Hyprland"}.get(desktop(), "this desktop")


def _default_clients() -> list[dict]:
    from . import desktop, kwin

    return kwin.clients() if desktop() == "kde" else _hypr("j/clients")


def _default_monitors() -> list[dict]:
    from . import desktop, kwin

    return kwin.monitors() if desktop() == "kde" else _hypr("j/monitors")


def _default_active() -> dict:
    from . import desktop, kwin

    return (kwin.active_window() or {}) if desktop() == "kde" else (_hypr("j/activewindow") or {})


def _stable_id(client: dict) -> int:
    raw = str(client.get("stableId") or "0").strip()
    try:
        return int(raw, 16)
    except ValueError:
        try:
            return int(raw)
        except ValueError:
            return 0


def raise_argv(address: str) -> list[str]:
    """Raise a window: Hyprland 0.57 takes a dispatch only as Lua."""
    return ["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{address}" }})']


def raise_window(address: str) -> tuple[int, str]:
    """Raise a window on the current desktop (KWin on KDE, hyprctl on Hyprland)."""
    from . import desktop, kwin

    if desktop() == "kde":
        try:
            ok = kwin.focus_window(address)
        except Exception as exc:
            return 1, str(exc)
        return (0, "ok") if ok else (1, "window not found")
    return _run(raise_argv(address))


def describe(c: dict, shown: set[str], newest: str = "") -> str:
    """One window as the desk lists it: class, title, workspace and where it is."""
    title = c.get("title", "")
    title = title[:40] + "…" if len(title) > 40 else title
    tags = [tag for tag, on in (("newest", newest and c.get("address") == newest), ("focused", c.get("focusHistoryID") == 0),
                                ("on screen", c["workspace"]["name"] in shown)) if on]
    return f'{c.get("class", "")} "{title}" on {c["workspace"]["name"]}' + (f" ({', '.join(tags)})" if tags else "")


class Apps:
    """Open and focus. Every outside effect is a parameter, so tests start nothing: `clients`, `monitors` and `active` read
    Hyprland, `spawn` and `dispatch` run a command (argv list, no shell) and return (exit code, message). `space` is Do
    It's own workspace (hyprland.Space), where what it opens goes; None (off Hyprland) leaves a window where it opens."""

    def __init__(self, protected=(), dirs=APP_DIRS, clients: Callable[[], list[dict]] | None = None,
                 monitors: Callable[[], list[dict]] | None = None, active: Callable[[], dict] | None = None,
                 spawn=_run, dispatch=_run, wait_s: float = 8.0, poll_s: float = 0.1,
                 rules: Callable[[], UserRules] = UserRules, start=_start, space=None):
        self.protected = {p.lower() for p in protected}
        self.rules = rules  # () -> the user's own rules now: what they cover is never opened or raised
        self.dirs = dirs
        self.clients = clients or _default_clients
        self.monitors = monitors or _default_monitors
        self.active = active or _default_active
        self.spawn, self.dispatch, self.start = spawn, dispatch, start
        self.wait_s, self.poll_s = wait_s, poll_s
        self.space = space

    def _raise(self, address: str) -> tuple[int, str]:
        from . import desktop

        if desktop() == "kde" and self.dispatch is _run:
            return raise_window(address)
        return self.dispatch(raise_argv(address))

    async def _in_space(self, step, *args) -> int | None:
        """A step of Do It's workspace; one Hyprland refuses is logged, and the window stays where it opens."""
        try:
            return await asyncio.to_thread(step, *args)
        except Exception:
            log.warning("Do It's workspace: %s failed", step.__name__, exc_info=True)
            return None

    # ---- open

    async def open(self, said: str, live: bool = True, alive: Callable[[], bool] = lambda: True) -> Outcome:
        entries = await asyncio.to_thread(read_entries, self.dirs)
        hits, how = find(entries, said)
        hits = [e for e in hits if not is_terminal(e)] or hits  # a list of choices leaves out what cannot be opened
        if not hits:
            return Outcome(f'no installed app matches "{said}": nothing was started')
        if len(hits) > 1:
            names = "; ".join(e.label() for e in hits)
            return Outcome(f'several apps match "{said}": {names}. Nothing was started: say open "<id>" for one of them')
        (e,) = hits
        if e.classes & self.protected:
            return Outcome(f"{e.label()} is a protected app: {APP_NAME} does not open it")
        if r := next((r for n in (e.name, *e.classes) if (r := self.rules().named(n))), None):
            return Outcome(broken(r, f"{e.label()} is an app it covers"))
        if is_terminal(e):
            return Outcome(f"{e.label()} is a terminal: {APP_NAME} does not open one, because whatever is typed next would run in it")
        matched = f"{e.label()}" + (f', the closest to "{said}"' if how == "close" else "")
        if not live:
            return Outcome(note=f"dry run: would start {matched}")
        try:
            seen = await asyncio.to_thread(self.clients)
            before = {c["address"] for c in seen}
        except Exception:
            seen, before = [], None  # no way to see windows here
        # the app's windows open now: an app that only raises its own is followed to it (even on KDE or when minimized)
        had = {c["address"] for c in seen if not c.get("class", "").startswith("do-it-")
               and c.get("class", "").lower() in e.classes}
        if self.space and before is not None:
            await self._in_space(self.space.show)
        failure = await self.launch(e)
        if failure:
            return Outcome(f"could not start {e.label()}: {failure}")
        if before is None:
            return Outcome(note=f"started {matched}; {APP_NAME} cannot see windows here, so look at the screen")
        found = await self.appeared(e, before, alive, had)
        if found is None:
            if not alive():
                return Outcome(note=f"started {matched}; stopped waiting for its window because the user spoke")
            return Outcome(note=f"started {matched}; no window yet after {self.wait_s:g} s: look in desk.windows")
        if found[0]["address"] in had:
            return await self.follow(found[0], matched)
        if self.space:
            self.space.adopt(found[0])
        elif ADDRESS.fullmatch(found[0].get("address", "")):
            try:
                front = (await asyncio.to_thread(self.active) or {}).get("address")
            except Exception:
                front = None
            if front != found[0]["address"]:
                await asyncio.to_thread(self._raise, found[0]["address"])
        return Outcome(note=f"started {matched}; its window: {describe(*found, found[0]['address'])}")

    async def follow(self, c: dict, matched: str) -> Outcome:
        """The app raised the window it had open instead of opening one: the view goes to it, or, with a protected app
        beside it, it comes to Do It's workspace (as focus does)."""
        where = describe(c, set())
        if not ADDRESS.fullmatch(c.get("address", "")):
            return Outcome(note=f"started {matched}; it has a window open already: {where}")
        try:
            clients = await asyncio.to_thread(self.clients)
        except Exception:
            clients = []
        if self.space and (beside := self.protected_beside(c, clients)):
            ws = await self._in_space(self.space.bring, c["address"])
            if ws is not None:
                return Outcome(note=f"started {matched}; it raised the window it had open, {where}, which was moved to "
                                    f"workspace {ws}, {APP_NAME}'s own, away from {beside} (a protected app)")
        try:
            front = (await asyncio.to_thread(self.active) or {}).get("address") == c["address"]
        except Exception:
            front = False
        if not front:
            await asyncio.to_thread(self._raise, c["address"])
        return Outcome(note=f"started {matched}; it raised the window it had open and the view went there: {where}")

    async def launch(self, e: Entry) -> str:
        """Start the app through its own entry. "" when it started, else why not."""
        argv = ["gtk-launch", e.id]
        code, said = await asyncio.to_thread(self.spawn, argv)
        if code == 0:
            return ""
        line = exec_line(e)
        if line is None:
            return said or f"{argv[0]} failed"
        from . import desktop

        kind = desktop()
        if kind == "hyprland":
            from .hyprland import lua_string

            code, said2 = await asyncio.to_thread(
                self.spawn, ["hyprctl", "dispatch", f"hl.dsp.exec_cmd({lua_string(line)})"]
            )
            return "" if code == 0 else (said2 or said or "the launcher failed")
        cmd = shlex.split(line)
        if kind == "kde" and self.start is _start and (kstart := shutil.which("kstart") or shutil.which("kstart5")):
            code, said2 = await asyncio.to_thread(self.spawn, [kstart, "--", *cmd])
            if code == 0:
                return ""
            said = said2 or said
        code, said2 = await asyncio.to_thread(self.start, cmd)
        return "" if code == 0 else (said2 or said or "the launcher failed")

    async def appeared(self, e: Entry, before: set[str], alive: Callable[[], bool],
                       had: set[str] = frozenset()) -> tuple[dict, set[str]] | None:
        """The window the app opened, once it is on the desk, with the workspaces on screen; None when none came in
        time. With `had` (the app's windows open before it was started), one of those once it takes the focus, or
        when no new one came in time: an app that only raises the window it has."""
        start = time.monotonic()
        stranger = None
        while True:
            try:
                clients = await asyncio.to_thread(self.clients)
                shown = {m["activeWorkspace"]["name"] for m in await asyncio.to_thread(self.monitors)}
            except Exception:
                return None
            new = [c for c in clients if c.get("mapped", True) and c.get("address") not in before
                   and not c.get("class", "").startswith("do-it-")]
            new.sort(key=_stable_id)
            ours = [c for c in new if c.get("class", "").lower() in e.classes]
            if ours:
                return ours[-1], shown
            if new:
                stranger = stranger or time.monotonic()
                if time.monotonic() - stranger >= GRACE_S:
                    return new[-1], shown
            old = [c for c in clients if c.get("address") in had and _usable_window(c)]
            if old:
                try:
                    front = (await asyncio.to_thread(self.active) or {}).get("address")
                except Exception:
                    front = None
                if raised := next((c for c in old if c.get("mapped", True) and c["address"] == front), None):
                    return raised, shown
            if not alive():
                return None
            wait_limit = min(self.wait_s, 2.0) if old and not self.space else self.wait_s
            if time.monotonic() - start >= wait_limit:
                return (min(old, key=lambda c: c.get("focusHistoryID", 0)), shown) if old else None
            await asyncio.sleep(self.poll_s)

    # ---- a web page

    async def open_url(self, url: str, live: bool = True, alive: Callable[[], bool] = lambda: True) -> Outcome:
        """`url` (http or https, checked by the grammar) in a new tab of the browser window in front, else of the one
        used last, through that browser's own command line; its window is then raised. Nothing is typed. With Do It's
        workspace, the page goes there instead: a new tab of Do It's window of that browser, else a new window."""
        try:
            clients = await asyncio.to_thread(self.clients)
        except Exception as exc:
            return Outcome(f"opening a page needs {_desk_name()}, which cannot be read here ({exc})")
        win = browser_window(clients)
        if win is None:
            return Outcome('no browser window is open: open one first (open "firefox" or open "chromium")')
        cls = win.get("class", "")
        if cls.lower() in self.protected or win.get("initialClass", "").lower() in self.protected:
            return Outcome(f"{cls} is a protected app: {APP_NAME} does not open pages in it")
        rules = self.rules()
        if r := rules.windows((cls, win.get("initialClass", "")), url) or rules.url(url):
            return Outcome(broken(r, f'The page "{url[:60]}" in {cls} is one it covers'))
        entries = await asyncio.to_thread(read_entries, self.dirs)
        mine = [e for e in entries if cls.lower() in e.classes] or find(entries, cls)[0]
        argv = page_argv(mine[0], browser_kind(win), url) if len(mine) == 1 else None
        if argv is None:
            return Outcome(f"cannot tell how to start {cls} to open a page in it: nothing was opened")
        where = describe(win, set())
        if not live:
            return Outcome(note=f"dry run: would open {url} in a new tab of {where}")
        if self.space:
            return await self.page_in_space(url, win, mine[0], clients, alive)
        code, said = await asyncio.to_thread(self.start, argv)
        if code != 0:
            return Outcome(f"{mine[0].label()} would not open the page: {said or f'exit code {code}'}")
        if (win.get("focusHistoryID") != 0 or win.get("minimized")) and ADDRESS.fullmatch(win.get("address", "")):
            await asyncio.to_thread(self._raise, win["address"])
        return Outcome(note=f"opened {url} in a new tab of {where}")

    async def page_in_space(self, url: str, win: dict, e: Entry, clients: list[dict], alive: Callable[[], bool]) -> Outcome:
        """`url` on Do It's workspace: in a new tab of its own window of the browser `win` is, raised first so the tab
        lands there; else in a new window, which the browser opens on the workspace in view."""
        kind, cls = browser_kind(win), win.get("class", "")
        own = min((c for c in self.space.mine(clients) if c.get("class") == cls and ADDRESS.fullmatch(c.get("address", ""))),
                  key=lambda c: c.get("focusHistoryID", 0), default=None)
        await self._in_space(self.space.show)
        if own is not None:
            if own.get("focusHistoryID") != 0:
                await asyncio.to_thread(self._raise, own["address"])
            code, said = await asyncio.to_thread(self.start, page_argv(e, kind, url))
            if code != 0:
                return Outcome(f"{e.label()} would not open the page: {said or f'exit code {code}'}")
            return Outcome(note=f"opened {url} in a new tab of {describe(own, set())}")
        code, said = await asyncio.to_thread(self.start, page_argv(e, kind, url, window=True))
        if code != 0:
            return Outcome(f"{e.label()} would not open the page: {said or f'exit code {code}'}")
        found = await self.appeared(e, {c["address"] for c in clients}, alive)
        if found is None:
            return Outcome(note=f"opened {url} in a new window of {cls}; no window yet: look in desk.windows")
        self.space.adopt(found[0])
        return Outcome(note=f"opened {url} in a new window: {describe(*found, found[0]['address'])}")

    # ---- focus

    async def focus(self, said: str, live: bool = True, alive: Callable[[], bool] = lambda: True) -> Outcome:
        try:
            clients, monitors = await asyncio.to_thread(lambda: (self.clients(), self.monitors()))
        except Exception as exc:
            return Outcome(f"focus needs {_desk_name()}, which cannot be read here ({exc})")
        windows = [c for c in clients if _usable_window(c)]
        entries = await asyncio.to_thread(read_entries, self.dirs)
        hits = self.windows_named(windows, entries, said)
        if not hits:
            return Outcome(f'no window matches "{said}": it may not be open (open "{said}" starts it)')
        hits.sort(key=lambda c: c.get("focusHistoryID", 0))
        top = hits[0]
        if top.get("class", "").lower() in self.protected:
            return Outcome(f'{top.get("class", "")} is a protected app: {APP_NAME} does not bring it forward')
        if r := self.rules().windows((top.get("class", ""), top.get("initialClass", "")), top.get("title", "")):
            return Outcome(broken(r, f'{top.get("class", "")} "{top.get("title", "")[:60]}" is a window it covers'))
        if not ADDRESS.fullmatch(top.get("address", "")):
            return Outcome(f'the desk gave {top.get("class", "")} an address {APP_NAME} will not use')
        shown = {m["activeWorkspace"]["name"] for m in monitors}
        where = describe(top, shown)
        also = f" ({len(hits)} windows match; the most recently focused)" if len(hits) > 1 else ""
        if not live:
            return Outcome(note=f"dry run: would raise {where}{also}")
        try:
            already = (await asyncio.to_thread(self.active) or {}).get("address") == top["address"]
        except Exception:
            already = False
        if already:
            return Outcome(note=f"{where} is already in front")
        if self.space:
            from .hyprland import focused_monitor

            shown_here = focused_monitor(monitors)["activeWorkspace"]["name"] if monitors else None
            if top["workspace"]["name"] == shown_here and (beside := self.protected_beside(top, clients)):
                ws = await self._in_space(self.space.bring, top["address"])
                if ws is not None:
                    return Outcome(note=f"moved {where} to workspace {ws}, {APP_NAME}'s own, away from {beside} (a protected app),"
                                        f" and raised it{also}")
        code, said_back = await asyncio.to_thread(self._raise, top["address"])
        if code != 0 or said_back.strip().lower() not in ("", "ok"):
            return Outcome(f"{_desk_name()} would not raise {where}: {said_back or 'no answer'}")
        return Outcome(note=f"raised {where}{also}")

    def protected_beside(self, top: dict, clients: list[dict]) -> str:
        """The protected app sharing `top`'s workspace, by its class; "" when there is none. A pinned window (the phone
        mirror) follows the view everywhere, so it does not count."""
        ws = top["workspace"]["name"]
        return next((c.get("class", "") for c in clients if c["workspace"]["name"] == ws and c is not top
                     and not c.get("pinned") and c.get("mapped", True)
                     and {c.get("class", "").lower(), c.get("initialClass", "").lower()} & self.protected), "")

    @staticmethod
    def windows_named(windows: list[dict], entries: list[Entry], said: str) -> list[dict]:
        """The windows `said` names, from the first rule that finds any: the class (or an app's class, by its name), the
        whole title, part of a class or title, then a close spelling of a class."""
        key = tight(said)
        if not key:
            return []
        apps, _ = find(entries, said)
        known = {c for e in apps for c in e.classes}
        classes = lambda c: {tight(c.get("class", "")), tight(c.get("class", "").rsplit(".", 1)[-1]), tight(c.get("initialClass", ""))} - {""}  # noqa: E731
        tiers = (
            lambda c: key in classes(c) or bool({k.lower() for k in known} & {c.get("class", "").lower(), c.get("initialClass", "").lower()}),
            lambda c: key == tight(c.get("title", "")),
            lambda c: len(key) >= 3 and (any(key in k for k in classes(c)) or key in tight(c.get("title", ""))),
            lambda c: any(close(key, k) >= FUZZY for k in classes(c)),
        )
        for test in tiers:
            if hits := [c for c in windows if test(c)]:
                return hits
        return []


GENERIC = re.compile(r"(?:python|electron|java|node|wine|mono|dotnet|appimage)\d*(?:\.\d+)*", re.I)


def known_apps(dirs=APP_DIRS, clients: Callable[[], list[dict]] | None = None) -> list[Known]:
    """The apps of this desk for the user's rules: every installed entry by its name, id and window class (and its
    command, unless that is a runtime many apps share), and the classes of the windows open now. Never raises."""
    try:
        entries = read_entries(dirs)
    except OSError:
        entries = []
    known = [Known(e.name, frozenset({tight(n) for n in (e.name, e.id, e.short, e.wm_class, *e.classes)
                                       if not GENERIC.fullmatch(n)} - {""})) for e in entries]
    try:
        windows = (clients or _default_clients)()
    except Exception:
        windows = []
    seen = {n for k in known for n in k.names}
    for c in windows:
        cls = c.get("class", "")
        if (key := tight(cls)) and key not in seen and not cls.startswith("do-it-"):
            seen.add(key)
            known.append(Known(cls, frozenset({key, tight(cls.rsplit(".", 1)[-1])})))
    return known


def user_rules(items, dirs=APP_DIRS, clients: Callable[[], list[dict]] | None = None) -> UserRules:
    """The rules Settings saved, understood against this desk. No I/O when there are none."""
    items = [i for i in items if i.get("text", "").strip()]
    return compile_rules(items, known_apps(dirs, clients)) if items else UserRules()
