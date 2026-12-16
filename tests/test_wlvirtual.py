"""wlvirtual against a fake compositor that decodes the client's requests the way a real one would."""
from __future__ import annotations

import array
import ctypes
import os
import socket
import struct
import time
import threading

import pytest

from do_it.linux.wlvirtual import VirtualInput, available_globals
from permit import allowed

ALL_GLOBALS = ("wl_compositor", "wl_seat", "zwlr_virtual_pointer_manager_v1", "zwp_virtual_keyboard_manager_v1")

REQUESTS = {
    "wl_display": [("sync", "n"), ("get_registry", "n")],
    "wl_registry": [("bind", "usun")],
    "zwlr_virtual_pointer_manager_v1": [("create_virtual_pointer", "on"), ("destroy", "")],
    "zwlr_virtual_pointer_v1": [
        ("motion", "uff"),
        ("motion_absolute", "uuuuu"),
        ("button", "uuu"),
        ("axis", "uuf"),
        ("frame", ""),
        ("axis_source", "u"),
        ("axis_stop", "uu"),
        ("axis_discrete", "uufi"),
        ("destroy", ""),
    ],
    "zwp_virtual_keyboard_manager_v1": [("create_virtual_keyboard", "on")],
    "zwp_virtual_keyboard_v1": [("keymap", "uhu"), ("key", "uuu"), ("modifiers", "uuuu"), ("destroy", "")],
}
CREATES = {
    "sync": "wl_callback",
    "get_registry": "wl_registry",
    "create_virtual_pointer": "zwlr_virtual_pointer_v1",
    "create_virtual_keyboard": "zwp_virtual_keyboard_v1",
}


def _event(obj: int, op: int, body: bytes = b"") -> bytes:
    return struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body


def _wl_string(text: str) -> bytes:
    raw = text.encode() + b"\0"
    return struct.pack("<I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


class FakeCompositor:
    def __init__(self, path: str, globals_=ALL_GLOBALS, refuse: str | None = None) -> None:
        self.path = path
        self.globals = list(globals_)
        self.refuse = refuse
        self.requests: list[tuple[str, str, tuple]] = []
        self.bound: dict[str, int] = {}
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(1)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def of(self, interface: str) -> list[tuple[str, tuple]]:
        return [(name, args) for iface, name, args in self.requests if iface == interface]

    def join(self) -> None:
        self.thread.join(timeout=5)
        assert not self.thread.is_alive(), "client never hung up"
        self.server.close()

    def _serve(self) -> None:
        conn, _ = self.server.accept()
        objects = {1: "wl_display"}
        buf, fds = b"", []
        with conn:
            while True:
                data, anc, _, _ = conn.recvmsg(4096, socket.CMSG_SPACE(16 * 4))
                for _, _, payload in anc:
                    fds.extend(array.array("i", payload))
                if not data:
                    return
                buf += data
                while len(buf) >= 8:
                    obj, word = struct.unpack_from("<II", buf)
                    size, op = word >> 16, word & 0xFFFF
                    if len(buf) < size:
                        break
                    body, buf = buf[8:size], buf[size:]
                    interface = objects[obj]
                    name, sig = REQUESTS[interface][op]
                    args = self._decode(sig, body, fds)
                    if name == self.refuse:
                        conn.sendall(_event(1, 0, struct.pack("<II", obj, 0) + _wl_string("not authorized")))
                        return
                    self.requests.append((interface, name, args))
                    if name == "bind":
                        objects[args[3]] = args[1]
                        self.bound[args[1]] = args[3]
                    elif name in CREATES:
                        objects[args[-1]] = CREATES[name]
                    if name == "get_registry":
                        for i, iface in enumerate(self.globals):
                            conn.sendall(_event(args[0], 0, struct.pack("<I", i + 1) + _wl_string(iface) + struct.pack("<I", 1)))
                    elif name == "sync":
                        conn.sendall(_event(args[0], 0, struct.pack("<I", 7)) + _event(1, 1, struct.pack("<I", args[0])))

    @staticmethod
    def _decode(sig: str, body: bytes, fds: list[int]) -> tuple:
        out, at = [], 0
        for kind in sig:
            if kind == "h":
                out.append(fds.pop(0))
                continue
            if kind == "s":
                (n,) = struct.unpack_from("<I", body, at)
                out.append(body[at + 4 : at + 3 + n].decode())
                at += 4 + n + (-n % 4)
                continue
            (raw,) = struct.unpack_from("<i" if kind in "if" else "<I", body, at)
            out.append(raw / 256 if kind == "f" else raw)
            at += 4
        if sig == "uhu":
            fd = out[1]
            out[1] = os.pread(fd, out[2], 0)
            os.close(fd)
        return tuple(out)


@pytest.fixture
def make(tmp_path):
    fakes = []

    def _make(**kw) -> FakeCompositor:
        fake = FakeCompositor(str(tmp_path / f"wayland-{len(fakes)}"), **kw)
        fakes.append(fake)
        return fake

    return _make


def _keysym_at(keymap: bytes, evdev_code: int) -> int | None:
    """What the compositor's xkbcommon makes of the uploaded keymap for this key."""
    try:
        xkb = ctypes.CDLL("libxkbcommon.so.0")
    except OSError:
        pytest.skip("libxkbcommon not installed")
    xkb.xkb_context_new.restype = ctypes.c_void_p
    xkb.xkb_keymap_new_from_string.restype = ctypes.c_void_p
    xkb.xkb_keymap_new_from_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    xkb.xkb_keymap_key_get_syms_by_level.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.POINTER(ctypes.c_uint32))
    ]
    xkb.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
    xkb.xkb_context_unref.argtypes = [ctypes.c_void_p]
    ctx = xkb.xkb_context_new(0)
    keymap_ptr = xkb.xkb_keymap_new_from_string(ctx, keymap.rstrip(b"\0"), 1, 0)
    assert keymap_ptr, "xkbcommon rejected the keymap"
    syms = ctypes.POINTER(ctypes.c_uint32)()
    n = xkb.xkb_keymap_key_get_syms_by_level(keymap_ptr, evdev_code + 8, 0, 0, ctypes.byref(syms))
    sym = syms[0] if n == 1 else None
    xkb.xkb_keymap_unref(keymap_ptr)
    xkb.xkb_context_unref(ctx)
    return sym


def test_click_moves_to_the_layout_relative_point_and_presses_left(make):
    fake = make()
    vi = VirtualInput((-1920, 0, 4480, 1440), fake.path)
    vi.pointer_to(100, 200)
    vi.button("left", True)
    vi.button("left", False)
    vi.close()
    fake.join()

    (create,) = fake.of("zwlr_virtual_pointer_manager_v1")[:1]
    assert create[0] == "create_virtual_pointer" and create[1][0] == fake.bound["wl_seat"]
    sent = [(name, args[1:]) for name, args in fake.of("zwlr_virtual_pointer_v1")]
    assert sent == [
        ("motion_absolute", (2020, 200, 4480, 1440)),
        ("frame", ()),
        ("button", (0x110, 1)),
        ("frame", ()),
        ("button", (0x110, 0)),
        ("frame", ()),
        ("destroy", ()),
    ]


def test_right_and_middle_buttons_use_their_evdev_codes(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    vi.button("right", True)
    vi.button("middle", True)
    vi.close()
    fake.join()
    buttons = [args[1] for name, args in fake.of("zwlr_virtual_pointer_v1") if name == "button"]
    assert buttons == [0x111, 0x112]


def test_latin1_needs_no_new_keymap_and_euro_adds_one(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    for sym in (0xFC, 0x20AC, 0x61):  # ü (preloaded, X11 apps drop keys sent after a switch), €, a
        vi.keysym(sym, True)
        vi.keysym(sym, False)
    vi.close()
    fake.join()

    sent = fake.of("zwp_virtual_keyboard_v1")
    assert [name for name, _ in sent] == ["keymap", "key", "key", "keymap", "key", "key", "key", "key", "destroy"]
    base, grown = sent[0][1], sent[3][1]
    for keymap in (base, grown):
        assert keymap[0] == 1 and keymap[2] == len(keymap[1]) and keymap[1].endswith(b"\0")
    u_down, euro_down, a_down = sent[1][1], sent[4][1], sent[6][1]
    assert _keysym_at(base[1], u_down[1]) == 0xFC
    assert _keysym_at(grown[1], euro_down[1]) == 0x20AC
    assert _keysym_at(grown[1], a_down[1]) == 0x61 == _keysym_at(base[1], a_down[1])


def test_a_repeated_keysym_reuses_its_key_without_a_new_keymap(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    for _ in range(3):
        vi.keysym(0x61, True)
        vi.keysym(0x61, False)
    vi.close()
    fake.join()
    names = [name for name, _ in fake.of("zwp_virtual_keyboard_v1")]
    assert names.count("keymap") == 1 and names.count("key") == 6


def test_unicode_keysym_compiles_and_maps(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    vi.keysym(0x01000000 | 0x20AC, True)
    vi.close()
    fake.join()
    _base, keymap, key = fake.of("zwp_virtual_keyboard_v1")[:3]
    assert _keysym_at(keymap[1][1], key[1][1]) == 0x010020AC


def test_ctrl_a_reports_the_control_modifier_before_the_a_key(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    vi.keysym(0xFFE3, True)
    vi.keysym(0x61, True)
    vi.keysym(0x61, False)
    vi.keysym(0xFFE3, False)
    vi.close()
    fake.join()

    sent = fake.of("zwp_virtual_keyboard_v1")
    keymaps = [args[1] for name, args in sent if name == "keymap"]
    a_code = next(args[1] for name, args in sent if name == "key" and _keysym_at(keymaps[-1], args[1]) == 0x61)
    a_down = next(i for i, (name, args) in enumerate(sent) if name == "key" and args[1] == a_code and args[2] == 1)
    mods_before = [args for name, args in sent[:a_down] if name == "modifiers"]
    assert mods_before and mods_before[-1] == (4, 0, 0, 0)
    assert [args for name, args in sent if name == "modifiers"][-1] == (0, 0, 0, 0)


@pytest.mark.parametrize(
    "sym, mask", [(0xFFE1, 1), (0xFFE2, 1), (0xFFE4, 4), (0xFFE9, 8), (0xFFEA, 8), (0xFFEB, 64), (0xFFEC, 64)]
)
def test_each_modifier_keysym_sets_its_mask(make, sym, mask):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    vi.keysym(sym, True)
    vi.close()
    fake.join()
    assert [args for name, args in fake.of("zwp_virtual_keyboard_v1") if name == "modifiers"][-1] == (mask, 0, 0, 0)


def test_scroll_three_notches_down_then_two_left(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    vi.scroll(0, 3)
    vi.scroll(1, -2)
    vi.close()
    fake.join()
    sent = [(name, args[1:] if name == "axis_discrete" else args) for name, args in fake.of("zwlr_virtual_pointer_v1")]
    assert sent[:6] == [
        ("axis_source", (0,)),
        ("axis_discrete", (0, 45.0, 3)),
        ("frame", ()),
        ("axis_source", (0,)),
        ("axis_discrete", (1, -30.0, -2)),
        ("frame", ()),
    ]


@pytest.mark.parametrize("missing", ["zwlr_virtual_pointer_manager_v1", "zwp_virtual_keyboard_manager_v1"])
def test_missing_manager_raises_naming_it(make, missing):
    fake = make(globals_=[g for g in ALL_GLOBALS if g != missing])
    with pytest.raises(RuntimeError, match=missing):
        VirtualInput((0, 0, 1920, 1080), fake.path)
    fake.join()
    assert not [r for r in fake.requests if r[1].startswith("create_virtual")]


def test_protocol_error_from_the_compositor_raises(make):
    fake = make(refuse="create_virtual_keyboard")
    with pytest.raises(RuntimeError, match="not authorized"):
        VirtualInput((0, 0, 1920, 1080), fake.path)
    fake.join()


def test_close_is_idempotent(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path)
    vi.close()
    vi.close()
    fake.join()
    assert vi.closed
    destroys = [(iface, name) for iface, name, _ in fake.requests if name == "destroy"]
    assert destroys == [("zwlr_virtual_pointer_v1", "destroy"), ("zwp_virtual_keyboard_v1", "destroy"), ("zwlr_virtual_pointer_manager_v1", "destroy")]


def test_available_globals_lists_the_registry(make):
    fake = make()
    assert available_globals(fake.path) == set(ALL_GLOBALS)
    fake.join()
    assert not [r for r in fake.requests if r[1] in {"bind", "create_virtual_pointer", "create_virtual_keyboard"}]


def test_default_socket_comes_from_the_environment(make, monkeypatch, tmp_path):
    fake = make()
    monkeypatch.setenv("WAYLAND_DISPLAY", fake.path)
    assert "wl_seat" in available_globals()
    fake.join()

    other = make()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", os.path.basename(other.path))
    assert "wl_seat" in available_globals()
    other.join()


def _xkb():
    try:
        xkb = ctypes.CDLL("libxkbcommon.so.0")
    except OSError:
        pytest.skip("libxkbcommon not installed")
    return xkb


def _us_plan(**avoid):
    _xkb()
    from do_it.linux.wlvirtual import KeyPlan
    from do_it.linux.xkb import layout_keys

    return KeyPlan(layout_keys({"layout": "us"}), **avoid)


def test_modifier_keys_set_their_modifiers_in_the_keymap():
    """Hyprland's "SUPER + Super_L" launcher tap needs Super_L to set Mod4."""
    xkb = _xkb()
    from do_it.linux.wlvirtual import keymap_text

    plan = _us_plan()
    xkb.xkb_context_new.restype = ctypes.c_void_p
    xkb.xkb_keymap_new_from_string.restype = ctypes.c_void_p
    xkb.xkb_keymap_new_from_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    xkb.xkb_state_new.restype = ctypes.c_void_p
    xkb.xkb_state_new.argtypes = [ctypes.c_void_p]
    xkb.xkb_state_update_key.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]
    xkb.xkb_state_serialize_mods.argtypes = [ctypes.c_void_p, ctypes.c_int]
    xkb.xkb_state_unref.argtypes = [ctypes.c_void_p]
    xkb.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
    xkb.xkb_context_unref.argtypes = [ctypes.c_void_p]
    ctx = xkb.xkb_context_new(0)
    keymap = xkb.xkb_keymap_new_from_string(ctx, keymap_text(plan.keys).encode(), 1, 0)
    assert keymap
    for sym, mask in ((0xFFEB, 64), (0xFFE1, 1), (0xFFE3, 4), (0xFFE9, 8)):
        state = xkb.xkb_state_new(keymap)
        xkb.xkb_state_update_key(state, plan.where[sym][0], 1)  # XKB_KEY_DOWN
        assert xkb.xkb_state_serialize_mods(state, 8) == mask  # XKB_STATE_MODS_EFFECTIVE
        xkb.xkb_state_unref(state)
    xkb.xkb_keymap_unref(keymap)
    xkb.xkb_context_unref(ctx)


def test_layout_keys_keep_the_codes_the_compositor_reads_binds_with(make):
    """Hyprland resolves binds through its configured layout: Super_L and p must
    arrive on the codes that layout gives them, or Super+P is some other key."""
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path, plan=_us_plan())
    for sym in (0xFFEB, 0x70, 0x62):  # Super_L, p, b
        vi.keysym(sym, True)
        vi.keysym(sym, False)
    vi.close()
    fake.join()
    downs = [args[1] for name, args in fake.of("zwp_virtual_keyboard_v1") if name == "key" and args[2] == 1]
    assert downs == [125, 25, 48]  # KEY_LEFTMETA, KEY_P, KEY_B (not F9's code, a Terminal bind here)


def test_capitals_are_typed_with_shift_like_a_real_keyboard(make):
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path, plan=_us_plan())
    vi.keysym(0x41, True)  # A
    vi.keysym(0x41, False)
    vi.close()
    fake.join()
    sent = [(name, args) for name, args in fake.of("zwp_virtual_keyboard_v1") if name in ("key", "modifiers")]
    assert sent == [("key", sent[0][1][:1] + (42, 1)), ("modifiers", (1, 0, 0, 0)), ("key", sent[2][1][:1] + (30, 1)),
                    ("key", sent[3][1][:1] + (30, 0)), ("key", sent[4][1][:1] + (42, 0)), ("modifiers", (0, 0, 0, 0))]


def test_extra_characters_never_land_on_a_bound_key():
    from do_it.linux.xkb import keysym_from_name

    mute, play = keysym_from_name("XF86AudioMute"), keysym_from_name("XF86AudioPlay")
    plan = _us_plan(avoid_syms=frozenset({mute}), avoid_codes=frozenset({172}))  # 172: XF86AudioPlay
    assert plan.keys[plan.where[mute][0]] == [mute] and plan.where[play][0] == 172
    assert 0xFC in plan.where and plan.where[0xFC][0] in plan.extra
    assert all(plan.keys[code][0] not in (mute, play) for code in plan.extra)


def test_spare_codes_are_reused_oldest_first_when_full():
    from do_it.linux.wlvirtual import KeyPlan

    plan = KeyPlan({9: (0xFF1B, 0), 10: (0x31, 0x21)})  # Escape, 1/!; 244 codes stay spare
    plan.spare = plan.spare[:0]
    first, second = plan.extra[0], plan.extra[1]
    plan.place(0x20AC)
    assert plan.where[0x20AC] == (first, 0) and plan.keys[first] == [0x20AC]
    assert 0xA0 not in plan.where and plan.extra[-1] == first and plan.extra[0] == second


def test_the_backend_never_sleeps_while_it_writes(make):
    """The modifier hold is a planned sleep (act/events.py), outside the port's lock; the backend writes at once."""
    fake = make()
    vi = VirtualInput((0, 0, 1920, 1080), fake.path, plan=_us_plan())
    t0 = time.monotonic()
    vi.keysym(0xFFEB, True)
    vi.keysym(0xFFEB, False)
    vi.keysym(0x41, True)  # "A": an added Shift, released at once too
    vi.keysym(0x41, False)
    took = time.monotonic() - t0
    vi.close()
    fake.join()
    assert took < 0.02
    downs_ups = [args[1:] for name, args in fake.of("zwp_virtual_keyboard_v1") if name == "key"]
    assert downs_ups == [(125, 1), (125, 0), (42, 1), (30, 1), (30, 0), (42, 0)]


def test_nothing_types_after_the_stop_signal_and_the_stop_waits_for_no_lock(make, monkeypatch, tmp_path):
    """A 1000-character `type` through the real PortalBackend and VirtualInput, stopped a few ms in from another
    thread: the epoch moves within 2 ms of the signal and at most the one key press already past its check lands."""
    import asyncio
    import json

    from do_it.act.port import InputPort
    from do_it.commands import parse_line
    from do_it.control import Asked, Authority, Cause, Grant, Interrupt, Source
    from do_it.linux.inject import PortalBackend
    from do_it.types import DisplayGeometry, Frame

    timing = tmp_path / "timing.jsonl"
    monkeypatch.setenv("DO_IT_TIMING", str(timing))
    text = ("the quick brown fox jumps over the lazy dog " * 30)[:1000]
    frame = Frame(b"", 1920, 1080, 0.0, display=DisplayGeometry(1, 0, 0, 1920, 1080))
    for trial in range(5):
        fake = make()
        vi = VirtualInput((0, 0, 1920, 1080), fake.path, plan=_us_plan())
        presses = []
        send = vi.conn.send

        def recording(obj, op, sig, *args, fd=None):
            send(obj, op, sig, *args, fd=fd)
            if obj == vi.keyboard and op == 1 and args[2] == 1:
                presses.append(time.monotonic())

        vi.conn.send = recording
        port = InputPort(PortalBackend(session=vi))
        authority = Authority(port)
        authority.post(Asked(time.monotonic()))
        lease = authority.post(Grant()).lease
        out = {}
        typing = threading.Thread(target=lambda: out.update(
            r=asyncio.run(port.execute(allowed(lease), parse_line(f'type "{text}"', width=1920, height=1080), frame))))
        typing.start()
        while len(presses) < 20 + 7 * trial:
            time.sleep(0.0002)
        signal = time.monotonic()
        authority.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE, kernel_mono=signal))
        returned = time.monotonic()
        typing.join(5)
        vi.close()
        fake.join()
        stamp = json.loads(timing.read_text().splitlines()[-1])
        after = sum(t > stamp["bumped_mono"] for t in presses)
        assert stamp["bumped_mono"] - signal < 0.002, f"trial {trial}: the epoch moved {stamp['bumped_mono'] - signal:.4f} s late"
        assert after <= 1, f"trial {trial}: {after} keys pressed after the stop"
        assert returned - signal < 0.02, f"trial {trial}: interrupt() took {returned - signal:.4f} s"
        assert out["r"].error.startswith("stopped with Esc twice; ") and len(presses) < len(text)
        ups = [args[1] for name, args in fake.of("zwp_virtual_keyboard_v1") if name == "key" and args[2] == 0]
        downs = [args[1] for name, args in fake.of("zwp_virtual_keyboard_v1") if name == "key" and args[2] == 1]
        assert sorted(ups) == sorted(downs), f"trial {trial}: a key stayed down after the stop"
