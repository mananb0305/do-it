"""The place a standing order may act in. The model is not there to look again before each event, so every event is
held to the window the order was pointed at."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..act.events import OSEvent
from ..commands import Command
from .consequence import Held, Where, judge


def _place_to_write(window) -> str | None:
    if window is not None and Where(" ".join(window.names), window.title).kinds:
        return f"{window.title!r} looks like a place to write something or pay"


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return a.id == b.id and a.names == b.names


@dataclass(frozen=True)
class OrderScope:
    window: object | None
    rules: Callable[[Command], str | None]
    strict: bool = True  # False (checks off): no rule about what the keys or the window are for, only which window

    def __call__(self, e: OSEvent, at: tuple[float, float] | None, mods: list[str], desk) -> str | None:
        """The guard asks only about events that reach an app."""
        if e.kind == "key_down":
            keys = [*mods, e.key]
            if self.strict and (why := self.rules(Command("press", {"keys": keys}, "+".join(keys)))):
                return why
        if desk is None:
            return None
        if e.kind != "key_down":
            top = desk.top_at(*at)
            if not _same(top, self.window):
                return f"another window is on top at {at[0]:.0f},{at[1]:.0f}"
            return _place_to_write(top) if self.strict else None
        if desk.keys_to_layer:
            return "a menu or prompt has the keyboard"
        if desk.focus is None or not _same(desk.focus, self.window):
            return "another window has focus"
        return _place_to_write(desk.focus) if self.strict else None


def pointed_at(desk, at: tuple[float, float], keys: bool, rules, seen, acts=(), strict: bool = True) -> OrderScope:
    """The scope of an order whose example or place is at `at` (screen px) on this desk (None: no guard here).
    `seen` is the desk when the model was shown the frame (None: not recorded). `acts`: what the order will do each
    time (a click with its label, or its keys), judged here once: a repeated send, delete, pay or post is never
    wanted, so it is refused rather than asked about. Not `strict` (checks off): that and the places to write are
    not looked at."""
    window = desk.top_at(*at) if desk else None
    if desk and (seen is None or not _same(seen.top_at(*at), window)):
        raise ValueError("the window there is not the one you saw on that frame: look at the screen again")
    if strict and (why := _place_to_write(window)):
        raise ValueError(f"{why}: a reflex does not act there, so act step by step instead")
    if desk and keys and (window is None or not _same(desk.focus, window)):
        raise ValueError("the window you pointed at does not have focus: click it first")
    where = Where(" ".join(window.names), window.title, window.id) if window else Where()
    for act in acts if strict else ():
        if isinstance(held := judge(act, where), Held):
            raise ValueError(f"{held.question.splitlines()[0]} A reflex never repeats that: act step by step instead")
    return OrderScope(window, rules, strict)
