"""libxkbcommon through ctypes: read a keyboard layout the way a compositor
compiles it, so virtual key codes mean the same keys to it as to apps."""
from __future__ import annotations

import ctypes
from functools import lru_cache

NAME_FIELDS = ("rules", "model", "layout", "variant", "options")


class _Names(ctypes.Structure):
    _fields_ = [(n, ctypes.c_char_p) for n in NAME_FIELDS]


@lru_cache(maxsize=1)
def _lib():
    lib = ctypes.CDLL("libxkbcommon.so.0")
    lib.xkb_context_new.restype = ctypes.c_void_p
    lib.xkb_context_unref.argtypes = [ctypes.c_void_p]
    lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Names), ctypes.c_int]
    lib.xkb_keymap_new_from_string.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    lib.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
    lib.xkb_keymap_num_levels_for_key.restype = ctypes.c_uint32
    lib.xkb_keymap_num_levels_for_key.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    lib.xkb_keymap_key_get_syms_by_level.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.POINTER(ctypes.c_uint32))]
    lib.xkb_keysym_from_name.restype = ctypes.c_uint32
    lib.xkb_keysym_from_name.argtypes = [ctypes.c_char_p, ctypes.c_int]
    return lib


def layout_keys(names: dict[str, str] | None = None, text: str | None = None) -> dict[int, tuple[int, int]]:
    """xkb keycode (8-255) -> (level 1, level 2) keysyms of the first layout,
    0 where empty. `names` are rules/model/layout/variant/options ("" = default);
    `text` is a whole keymap instead."""
    lib = _lib()
    ctx = lib.xkb_context_new(0)
    if not ctx:
        raise RuntimeError("xkbcommon could not start")
    try:
        if text is not None:
            keymap = lib.xkb_keymap_new_from_string(ctx, text.encode(), 1, 0)
        else:
            n = names or {}
            keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(_Names(*(n.get(f, "").encode() for f in NAME_FIELDS))), 0)
        if not keymap:
            raise RuntimeError(f"xkbcommon rejected the keyboard layout {names or 'from text'}")
        try:
            out = {}
            syms = ctypes.POINTER(ctypes.c_uint32)()
            for code in range(8, 256):
                levels = []
                for level in range(min(lib.xkb_keymap_num_levels_for_key(keymap, code, 0), 2)):
                    count = lib.xkb_keymap_key_get_syms_by_level(keymap, code, 0, level, ctypes.byref(syms))
                    levels.append(syms[0] if count == 1 else 0)
                if any(levels):
                    out[code] = tuple((levels + [0, 0])[:2])
            return out
        finally:
            lib.xkb_keymap_unref(keymap)
    finally:
        lib.xkb_context_unref(ctx)


def keysym_from_name(name: str) -> int:
    """Keysym for a name like "Super_L" or "P" (case-insensitive, lowercase
    preferred, as compositors read bind keys); 0 if unknown."""
    return _lib().xkb_keysym_from_name(name.encode(), 1)
