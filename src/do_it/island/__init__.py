"""The Dynamic Island's pure half: what it means (model), how it moves (motion), where it is (board).

No GTK anywhere in it; the GTK view is linux/app/island.py. Import from here, not from the submodules.

    reduce(model, news, at) -> model      fold one item
    look(model, now) -> Look              what to show (face, words, buttons, shape)
    next_wake(model, now) -> float|None   when `look` changes by time alone
    IslandBoard                           where it physically is: refusal / masked / user_on_island
"""
from .board import NOTHING, BoardPen, Footprint, IslandBoard
from .model import Button, Dismiss, Face, Hover, IslandModel, Look, Shape, Tick, look, next_wake, reduce
from .motion import Capsule, Morph, Rect, Screen, capsule_for, fades, surface_size

__all__ = ["reduce", "look", "next_wake", "IslandModel", "Look", "Face", "Shape", "Button", "Tick", "Hover", "Dismiss",
           "IslandBoard", "BoardPen", "Footprint", "NOTHING",
           "Rect", "Screen", "Capsule", "Morph", "capsule_for", "surface_size", "fades"]
