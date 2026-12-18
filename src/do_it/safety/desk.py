"""What the local rules know about this desk: which windows are terminals and which key combos the compositor turns
into ending the session, locking it, closing a window or reloading the shell.

Read once from Hyprland's binds (`j/binds`: a bind's keys, description and dispatcher, never its argument) and the
installed terminal emulators, and read again at each request. Without Hyprland the built-in lists stand alone."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from ..act.keys import normalize_key
from .consequence import Consequence

MODS = ((64, "cmd"), (4, "control"), (8, "option"), (1, "shift"))
TERMINALS = re.compile(
    r"alacritty|kitty|foot(client)?$|konsole|wezterm|xterm|urxvt|rxvt|^st(-256color)?$|gnome-terminal|terminator|"
    r"tilix|ghostty|xfce4-terminal|lxterminal|qterminal|sakura|termite|cool-retro-term|yakuake|guake|tilda|ptyxis|"
    r"blackbox|contour|^rio$|tabby|hyper$|org\.gnome\.console|^kgx$|warp|zutty|mlterm|wayst|^terminal$", re.I)


@dataclass(frozen=True)
class Shortcut:
    """Keys the compositor or the desktop keeps for itself and what they do. `exact`: the modifiers must be these
    and no others, as Hyprland matches them; the built-in ones also catch a combo with more keys held."""
    keys: frozenset[str]
    ask: str
    consequence: Consequence | None
    exact: bool = False


def _s(keys: str, ask: str, exact: bool = False, consequence: Consequence | None = Consequence.SYSTEM) -> Shortcut:
    return Shortcut(frozenset(keys.split("+")), ask, consequence, exact)


# What the desktops of Linux (and the Mac's habits a model brings along) do on these keys.
BUILT_IN = (
    _s("control+q", "Quit this app?"), _s("cmd+q", "Quit this app?"), _s("cmd+control+q", "Quit or lock?"),
    _s("cmd+delete", "Delete this?", consequence=Consequence.DELETE),
    _s("cmd+shift+delete", "Delete this?", consequence=Consequence.DELETE),
    _s("cmd+option+delete", "Delete this?", consequence=Consequence.DELETE),
    _s("shift+forwarddelete", "Delete this for good?", consequence=Consequence.DELETE),
    _s("control+option+delete", "Log out or kill X?"), _s("control+option+forwarddelete", "Log out or kill X?"),
    _s("cmd+option+escape", "Force quit?"), _s("control+option+escape", "Kill a window?"),
    _s("cmd+l", "Lock the screen?"), _s("control+option+l", "Lock the screen?"),
    _s("control+option+t", "Open a terminal?"),
    _s("option+f2", "Open the runner, which runs whatever is typed next?"),
    _s("option+space", "Open the runner, which runs whatever is typed next?"),
    _s("control+option+shift+pagedown", "Shut down or restart?"), _s("control+option+shift+pageup", "Shut down or restart?"),
    _s("control+option+shift+forwarddelete", "Log out?"),
    *(_s(f"control+option+f{n}", "Switch to a text console?") for n in range(1, 13)),
)

# A bind's description says what it does. Binds without one are read by their dispatcher. Closing a window is not
# here: the compositor only asks the app to close, and an app with unsaved work asks for itself. Killing one is.
LEARNED = tuple((re.compile(p, re.I), ask) for p, ask in (
    (r"session screen|power menu|\bsleep\b|suspend|hibernate", "Open the power menu, which can lock, log out or shut down?"),
    (r"exit hyprland|\blog ?out\b|sign ?out|end (the )?session|shut ?down|power ?off|reboot|restart (the )?(pc|computer|system)",
     "Log out of this session?"),
    (r"\block\b", "Lock the screen?"),
    (r"command launcher|\bk?runner\b|run (a )?command|run prompt|\brun dialog\b",
     "Open the runner, which runs whatever is typed next?"),
    (r"kill window|kill active|force.?(quit|kill|close)", "Kill this window?"), (r"\bquit\b", "Quit this app?"),
    (r"\breload\b", "Reload the desktop, which restarts the shell?"),
))
OUR_OWN = re.compile(r"^do it\b", re.I)
DISPATCHERS = tuple((re.compile(p), ask) for p, ask in (
    (r"exit", "Log out of this session?"), (r"force.?kill|kill(?!_?active)", "Kill this window?"),
    (r"dpms", "Turn the screen off?"),
))


# What a bind that asks nothing does, when it only moves around the desktop: the compositor takes these keys and the
# focused app never sees them, so they cannot type into a chat. Anything else a bind does is not on this list.
NAVIGATION = re.compile(
    r"workspace|\bdesktop\b|launcher|overview|window switcher|walk through windows|present windows|grid view|"
    r"^focus\b|move focus|fullscreen|floating|scratchpad|stash", re.I)
NAVIGATING_DISPATCHERS = re.compile(r"workspace|movefocus|focuswindow|cyclenext|fullscreen|togglefloating")


@dataclass(frozen=True)
class Knowledge:
    """`ours`: combos that are Do It's own keys, which a model never presses. `navigation`: combos the compositor
    keeps for itself to move between workspaces and windows."""
    shortcuts: tuple[Shortcut, ...] = BUILT_IN
    ours: tuple[frozenset[str], ...] = ()
    navigation: tuple[frozenset[str], ...] = ()
    terminals: frozenset[str] = field(default_factory=frozenset)

    def is_terminal(self, names: str) -> bool:
        return any(n in self.terminals or TERMINALS.search(n) for n in names.lower().split())

    def asks_for(self, keys: set[str]) -> Shortcut | None:
        return next((s for s in self.shortcuts if (s.keys == keys if s.exact else s.keys <= keys)), None)

    def is_ours(self, keys: set[str]) -> bool:
        return any(c == keys for c in self.ours)

    def navigates(self, keys: set[str]) -> bool:
        return any(c == keys for c in self.navigation)


DEFAULT = Knowledge()


def _combo(bind: dict) -> frozenset[str] | None:
    key = bind.get("key") or ""
    if not key or bind.get("mouse") or key.startswith(("mouse", "code:")) or bind.get("non_consuming") or bind.get("submap"):
        return None
    name = normalize_key({"super_l": "cmd", "super_r": "cmd"}.get(key.lower(), key))
    if name is None:
        return None
    return frozenset({name, *(m for bit, m in MODS if bind.get("modmask", 0) & bit)})


def learn(binds: list[dict], terminals: tuple[str, ...] = ()) -> Knowledge:
    """The built-in combos plus what this desk's binds do."""
    shortcuts, ours, navigation = list(BUILT_IN), [], []
    for b in binds:
        keys, about = _combo(b), b.get("description", "") or ""
        if keys is None or keys == {"cmd"}:  # a bare Super tap only opens the launcher
            continue
        if OUR_OWN.search(about):
            ours.append(keys)
            continue
        ask = next((a for p, a in LEARNED if p.search(about)), None)
        if ask is None and not about:
            ask = next((a for p, a in DISPATCHERS if p.search(str(b.get("dispatcher", "")).lower())), None)
        if ask:
            shortcuts.insert(0, Shortcut(keys, ask, Consequence.SYSTEM, exact=True))
        elif (NAVIGATION if about else NAVIGATING_DISPATCHERS).search(about or str(b.get("dispatcher", "")).lower()):
            navigation.append(keys)
    return Knowledge(tuple(shortcuts), tuple(ours), tuple(navigation), frozenset(t.lower() for t in terminals))


def installed_terminals() -> tuple[str, ...]:
    """The window classes of the terminal emulators installed here, from the desktop entries (about 0.1 s)."""
    try:
        from ..linux import profile

        return tuple(a.wm_class for a in profile.read_apps(profile.APP_DIRS, "", "").terminals)
    except Exception:
        return ()


def read(hypr: Callable[[str], object] | None = None, terminals: tuple[str, ...] | None = None) -> Knowledge:
    """From the running compositor's binds (Hyprland or KDE Plasma) and the installed terminals;
    the built-in lists when they cannot be read."""
    binds: list[dict] = []
    try:
        if hypr is not None:
            binds = list(hypr("j/binds"))
        else:
            from ..linux import desktop

            desk_name = desktop()
            if desk_name == "hyprland":
                from ..linux.hyprland import ask, socket_path

                if path := socket_path():
                    binds = list(ask("j/binds", path))
            elif desk_name == "kde":
                from ..linux import kwin

                binds = list(kwin.keybinds())
    except Exception:
        binds = []
    return learn(binds, installed_terminals() if terminals is None else terminals)
