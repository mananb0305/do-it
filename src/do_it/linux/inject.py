"""Live input injection on Linux. Only used with --live.

- X11: the XTEST extension (python-xlib).
- Wayland: the RemoteDesktop portal (see portal.py).

Both take the planned OSEvents from act/events.py. Modifier `flags` on
events are ignored: modifiers are real key presses here, and the planner
already emits key_down/key_up for every modifier it holds.

Neither path goes through a kernel input device, so the evdev user-input
monitor never sees our own events. The X11 XRecord fallback does; it skips
events shortly after `last_injection` instead.
"""
from __future__ import annotations

import time

from ..act.events import MOD_HOLD_MS, OSEvent
from .keysyms import NAMED_KEYSYMS, char_keysym, keysym_for

# monotonic time of the last event we posted, and of the last Esc we posted
last_injection = 0.0
last_escape_injection = 0.0


def _mark(escape: bool = False) -> None:
    global last_injection, last_escape_injection
    last_injection = time.monotonic()
    if escape:
        last_escape_injection = last_injection


def _scroll_steps(e: OSEvent) -> tuple[int, int]:
    """CGEvent line units (negative dy = down, negative dx = right, see
    act/events.py) -> Linux steps (positive = down / right)."""
    return -int(e.dy), -int(e.dx)


class XTestBackend:
    name = "xtest"
    mod_hold_ms = 0

    def __init__(self) -> None:
        from Xlib import X, display
        from Xlib.ext import xtest

        self.X = X
        self.xtest = xtest
        self.d = display.Display()
        if not self.d.has_extension("XTEST"):
            raise RuntimeError("the X server has no XTEST extension")
        self.down_codes: dict[str, int] = {}
        self._spare: int | None = None
        self._spare_sym: int | None = None
        self._shift = self.d.keysym_to_keycode(NAMED_KEYSYMS["shift"])

    def _fake(self, kind, detail: int, **kw) -> None:
        self.xtest.fake_input(self.d, kind, detail, **kw)
        _mark()  # per event: XRecord must not take slow typing for the user

    def _find_spare(self) -> int:
        if self._spare is None:
            lo, hi = self.d.display.info.min_keycode, self.d.display.info.max_keycode
            mapping = self.d.get_keyboard_mapping(lo, hi - lo + 1)
            for i in range(len(mapping) - 1, -1, -1):  # unused codes sit near the top
                if not any(mapping[i]):
                    self._spare = lo + i
                    break
            else:
                raise RuntimeError("no free keycode to type characters missing from the keyboard layout")
        return self._spare

    def _code_for(self, keysym: int) -> tuple[int, bool]:
        """(keycode, needs shift). Remaps a spare keycode for keysyms the
        layout cannot produce, like xdotool does."""
        for code, index in self.d.keysym_to_keycodes(keysym):
            if index in (0, 1):
                return code, index == 1
        spare = self._find_spare()
        if self._spare_sym != keysym:
            self.d.change_keyboard_mapping(spare, [(keysym, keysym)])
            self.d.sync()
            time.sleep(0.02)  # let clients see the MappingNotify first
            self._spare_sym = keysym
        return spare, False

    def close(self) -> None:
        if self._spare is not None and self._spare_sym is not None:
            self.d.change_keyboard_mapping(self._spare, [(0, 0)])
            self.d.sync()
            self._spare_sym = None

    def _tap(self, keysym: int, typing: OSEvent | None = None) -> None:
        code, shift = self._code_for(keysym)
        if shift:
            self._fake(self.X.KeyPress, self._shift)
        self._fake(self.X.KeyPress, code)
        if typing:
            typing.typed += 1  # on screen once the key is down
        self._fake(self.X.KeyRelease, code)
        if shift:
            self._fake(self.X.KeyRelease, self._shift)
        self.d.sync()

    def ensure_open(self) -> None:
        pass

    def release_all(self) -> None:
        pass

    def post(self, e: OSEvent) -> None:
        X = self.X
        _mark(escape=e.kind == "key_down" and e.key == "escape")
        if e.kind in {"mouse_move", "mouse_down", "mouse_up", "mouse_drag"}:
            if e.x is not None:
                self._fake(X.MotionNotify, 0, x=round(e.x), y=round(e.y))
            if e.kind in {"mouse_down", "mouse_up"}:
                button = {"left": 1, "middle": 2, "right": 3}[e.button]
                self._fake(X.ButtonPress if e.kind == "mouse_down" else X.ButtonRelease, button)
            self.d.sync()
            return
        if e.kind in {"key_down", "key_up"}:
            down = e.kind == "key_down"
            code = self.down_codes.get(e.key)
            if code is None:
                sym = keysym_for(e.key)
                if sym is None:
                    return
                code, _ = self._code_for(sym)
            self._fake(X.KeyPress if down else X.KeyRelease, code)
            self.d.sync()
            _mark(escape=down and e.key == "escape")
            if down:
                self.down_codes[e.key] = code
            else:
                self.down_codes.pop(e.key, None)
            return
        if e.kind == "unicode":
            for ch in e.text or "":
                self._tap(char_keysym(ch), e)
            return
        if e.kind == "scroll":
            dy, dx = _scroll_steps(e)
            for steps, neg, pos in ((dy, 4, 5), (dx, 6, 7)):
                button = pos if steps > 0 else neg
                for _ in range(abs(steps)):
                    self._fake(X.ButtonPress, button)
                    self._fake(X.ButtonRelease, button)
            self.d.sync()
            return
        raise ValueError(f"unknown event kind {e.kind}")


class PortalBackend:
    name = "portal"

    def __init__(self, session=None, mod_hold_ms: int = 0) -> None:
        from .portal import shared

        self.s = session or shared(input=True)
        self.mod_hold_ms = mod_hold_ms

    def ensure_open(self) -> None:
        if self.s.closed:
            from .portal import shared

            self.s = shared(input=True)  # usually no dialog: the saved grant is restored

    def post(self, e: OSEvent) -> None:
        s = self.s
        s.gate = self.gate
        _mark(escape=e.kind == "key_down" and e.key == "escape")
        if e.kind in {"mouse_move", "mouse_down", "mouse_up", "mouse_drag"}:
            if e.x is not None:
                s.pointer_to(e.x, e.y)
            if e.kind in {"mouse_down", "mouse_up"}:
                s.button(e.button, e.kind == "mouse_down")
            return
        if e.kind in {"key_down", "key_up"}:
            sym = keysym_for(e.key)
            if sym is not None:
                s.keysym(sym, e.kind == "key_down")
            return
        if e.kind == "unicode":
            text = e.text or ""
            if not text:
                return
            if hasattr(s, "keysyms"):
                syms = [char_keysym(ch) for ch in text]
                s.keysyms([(sym, down) for sym in syms for down in (True, False)])
                e.typed += len(text)
            else:
                for ch in text:
                    sym = char_keysym(ch)
                    s.keysym(sym, True)
                    e.typed += 1  # on screen once the key is down
                    s.keysym(sym, False)
            return
        if e.kind == "scroll":
            dy, dx = _scroll_steps(e)
            if dy:
                s.scroll(0, dy)
            if dx:
                s.scroll(1, dx)
            return
        raise ValueError(f"unknown event kind {e.kind}")

    def release_all(self) -> None:
        if hasattr(self.s, "release_all"):
            self.s.release_all()

    def sync(self) -> None:
        """Return once the compositor has handled what was posted (Hyprland's virtual input); at once elsewhere."""
        if hasattr(self.s, "sync"):
            self.s.sync()


def make_live_backend():
    from . import desktop, session_type

    kind, desk = session_type(), desktop()
    if kind == "x11":
        backend = XTestBackend()
    elif kind == "wayland" and desk == "hyprland":
        from .hyprland import ask, key_plan, layout
        from .wlvirtual import VirtualInput

        backend = PortalBackend(VirtualInput(layout(ask("j/monitors")), plan=key_plan()), MOD_HOLD_MS)
    elif kind == "wayland":
        backend = PortalBackend()
    else:
        raise RuntimeError("no graphical session (neither WAYLAND_DISPLAY nor DISPLAY is set)")
    return backend


def make_guard(protected=None, rules=None):
    """`rules`: () -> the user's own rules (safety/user_rules.py), read for every event."""
    from . import desktop

    desk = desktop()
    if protected is None:
        from ..config import DEFAULT_PROTECTED_APPS as protected
    if not (protected and desk in ("kde", "hyprland")):
        return None
    from .guard import Guard, KWinDesk
    from .hyprland import HyprDesk

    return Guard(protected, desk=HyprDesk() if desk == "hyprland" else KWinDesk(), rules=rules)
