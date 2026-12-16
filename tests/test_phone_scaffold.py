"""The phone package's frozen scaffold: its public surface, the private-module fence, the core seams it added (all
neutral with no phone), and the fakes every phone test shares."""
import ast
import asyncio
import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from do_it.act.events import OSEvent, plan_events
from do_it.act.port import InputPort
from do_it.commands import Command
from do_it.config import DEFAULT_PROTECTED_APPS, PHONE_PROTECTED_APPS, Config
from do_it.control import Source
from do_it.phone import Phone, PhoneApp, PhoneNow, Unavailable, refusal
from do_it.phone._adb import FOREGROUND_SCRIPT, SIZE_SCRIPT, Adb, Ran
from do_it.phone._link import LinkFailed, Picture
from do_it.phone._mirror import content_rect
from do_it.phone._transfer import scan_script, storage_path
from do_it.phone._wire import DOWN, MOVE, UP, Paste, Size, Touch
from do_it.phone.apps import Foreground
from do_it.phone.fakes import (FINGER_LINES, SIZE, FakeAdb, FakeLink, FakePhone, devices_text, list_apps_text)
from do_it.phone.phone import Caps
from do_it.safety.consequence import Where

SRC = Path(__file__).resolve().parents[1] / "src" / "do_it"
PHONE = SRC / "phone"


def _imports(source: str, package: str) -> set[str]:
    """Every module `source` imports, as absolute dotted names (relative imports resolved against `package`)."""
    out = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - node.level + 1] + ([base] if base else []))
            out |= {base} | {f"{base}.{a.name}" for a in node.names}
    return out


def _private(module: str) -> bool:
    parts = module.split(".")
    return parts[:2] == ["do_it", "phone"] and any(p.startswith("_") for p in parts[2:])


def test_the_public_surface_imports():
    assert {Phone, PhoneNow, PhoneApp, Unavailable, refusal}
    import do_it.phone as phone

    assert sorted(phone.__all__) == ["Phone", "PhoneApp", "PhoneNow", "Unavailable", "refusal"]


def test_nothing_outside_the_phone_package_imports_its_private_modules():
    found = [f"{p.relative_to(SRC.parent)} imports {m}" for p in SRC.rglob("*.py") if PHONE not in p.parents
             for m in sorted(_imports(p.read_text(), ".".join(p.relative_to(SRC.parent).parts[:-1])))
             if _private(m)]
    assert not found, found


def test_the_fence_sees_relative_and_absolute_imports_of_private_modules():
    source = ("from ..phone import _adb, apps\nfrom ..phone._wire import Size\nimport do_it.phone._eyes\n"
              "from do_it.phone import Phone\nfrom .phone import x\n")
    assert {m for m in _imports(source, "do_it.server") if _private(m)} == {
        "do_it.phone._adb", "do_it.phone._wire", "do_it.phone._wire.Size", "do_it.phone._eyes"}


def test_the_laptop_path_does_not_import_the_phone():
    code = "import sys, do_it.server.session, do_it.mcp; print(any(m.startswith('do_it.phone') for m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         env={"PYTHONPATH": str(SRC.parent), "PATH": "/usr/bin:/bin"})
    assert out.stdout.strip() == "False", out.stderr


# ---- the core seams, neutral with no phone ----------------------------------------------------------------------------
class Recording:
    name, mod_hold_ms = "rec", 0

    def __init__(self):
        self.posted = []
        self.gate = lambda: None

    def ensure_open(self):
        pass

    def post(self, e):
        self.posted.append(e)

    def release_all(self):
        pass


def test_the_port_plans_with_plan_events_unless_given_a_planner():
    assert InputPort(Recording()).planner is plan_events
    seen = []

    def planner(cmd, mapping, held, mod_hold_ms):
        seen.append(cmd.verb)
        return [OSEvent("mouse_down", 1, 2)]

    port = InputPort(Recording(), planner=planner)
    res = asyncio.run(port.execute(None, Command("click", {"x": 1, "y": 2, "button": "left"}, "click 1 2"), None))
    assert seen == ["click"] and [e.kind for e in res.events] == ["mouse_down"]
    assert res.error == "refused: nothing cleared this act for a lease"


def test_a_where_with_no_device_is_the_laptop_window_it_always_was():
    assert Where().device == ""
    assert Where("firefox", "Inbox", "0x1") == Where("firefox", "Inbox", "0x1", "")
    assert Where("firefox", "Inbox", "0x1") != Where("firefox", "Inbox", "0x1", "phone")


def test_the_phone_is_off_by_default_and_so_its_mirror_is_not_protected():
    cfg = Config()
    assert cfg.phone_enabled is False and cfg.phone_max_size == 1600
    assert "scrcpy" not in DEFAULT_PROTECTED_APPS and "scrcpy" not in cfg.protected_apps
    assert "scrcpy" in PHONE_PROTECTED_APPS
    assert Source.PHONE_TOUCH.value == "your finger on the phone"


def test_the_laptop_guard_refuses_input_on_the_mirror():
    from do_it.linux.guard import Guard, parse_report

    def desk(cls):
        return parse_report(json.dumps({"active": [cls, ""], "wins": [[cls, cls, 0, 0, 400, 900]]}))

    on_mirror = Guard((*DEFAULT_PROTECTED_APPS, *PHONE_PROTECTED_APPS), desk=lambda: desk("scrcpy"))
    assert "protected" in on_mirror(OSEvent("mouse_down", 100, 100), (100, 100), [])
    assert "protected" in on_mirror(OSEvent("unicode", text="hi"), None, [])
    elsewhere = Guard((*DEFAULT_PROTECTED_APPS, *PHONE_PROTECTED_APPS), desk=lambda: desk("firefox"))
    assert elsewhere(OSEvent("mouse_down", 100, 100), (100, 100), []) is None


# ---- small pure helpers the scaffold already implements -----------------------------------------------------------------
def test_the_phone_is_a_window_named_by_its_app_for_the_safeguard():
    caps = Caps(video=True, gestures=True, unicode=True, touches=True)
    ig = PhoneApp("com.instagram.android", "Instagram", ".activity.MainTabActivity")
    now = PhoneNow("R5CX00FAKE", "SM-S948B", SIZE, Foreground(ig, False, 1.0), None, caps)
    w = now.where()
    assert (w.app, w.device, w.named()) == ("com.instagram.android", "phone", " in Instagram on the phone")
    blind = PhoneNow("R5CX00FAKE", "SM-S948B", SIZE, Foreground(None, False, 1.0), None, caps).where()
    assert blind.device == "phone" and blind.app == ""


def test_letterbox_and_storage_paths():
    assert content_rect((1000.0, 0.0, 400.0, 1000.0), Size(720, 1560)) == pytest.approx((1000.0, 66.67, 400.0, 866.67), abs=0.01)
    assert content_rect((0.0, 0.0, 400.0, 400.0), Size(720, 1560)) == pytest.approx((107.69, 0.0, 184.62, 400.0), abs=0.01)
    assert storage_path("/sdcard/Movies/Do It/goa.mp4") == "/storage/emulated/0/Movies/Do It/goa.mp4"
    assert scan_script("/sdcard/Movies/Do It/goa.mp4").endswith("'/storage/emulated/0/Movies/Do It/goa.mp4'")


# ---- the fakes ----------------------------------------------------------------------------------------------------------
def tap(link: FakeLink, x: int, y: int, moved: int = 0) -> None:
    link.send(Touch(DOWN, x, y, SIZE))
    if moved:
        link.send(Touch(MOVE, x + moved, y, SIZE))
    link.send(Touch(UP, x + moved, y, SIZE, pressure=0.0))


def test_a_tap_on_a_button_follows_it_and_a_tap_on_nothing_stays():
    phone = FakePhone()
    assert phone.current == "home"
    assert phone.tap(5, 5) is None and phone.current == "home"
    assert phone.tap(*phone.button("Instagram").center).label == "Instagram"
    assert phone.current == "instagram" and phone.taps == ["Instagram"]


def test_the_reel_flow_walks_from_home_to_posted_over_the_link():
    phone = FakePhone()
    link = FakeLink(phone)
    for label in ("Instagram", "Create", "Reel", "Gallery", "Edit", "Next"):
        tap(link, *phone.button(label).center)
    assert phone.current == "share" and not phone.posted
    tap(link, *phone.button("Write a caption").center)
    link.send(Paste("Goa diaries 🌊 गोवा", sequence=1))
    assert phone.current == "share" and phone.pastes == ["Goa diaries 🌊 गोवा"]
    tap(link, *phone.button("Share").center)
    assert phone.posted
    assert phone.taps == ["Instagram", "Create", "Reel", "Gallery", "Edit", "Next", "Write a caption", "Share"]
    assert [m.action for m in link.sent if isinstance(m, Touch)][:2] == [DOWN, UP]


def test_a_finger_that_moves_is_a_swipe_not_a_tap():
    phone = FakePhone()
    link = FakeLink(phone)
    x, y = phone.button("Instagram").center
    tap(link, x, y, moved=200)
    assert phone.current == "home" and phone.swipes == [((x, y), (x + 200, y))]


def test_the_link_shows_each_new_screen_and_ends_when_closed():
    phone = FakePhone()
    link = FakeLink(phone)
    got = []

    def read():
        for p in link.pictures():
            got.append(p)

    reader = threading.Thread(target=read)
    reader.start()
    try:
        _wait(lambda: len(got) == 1)
        assert got[0].size == SIZE and link.size == SIZE
        assert Image.open(io.BytesIO(got[0].jpeg)).size == (SIZE.width, SIZE.height)
        tap(link, *phone.button("Instagram").center)
        _wait(lambda: len(got) == 2)
        phone.go("edit")
        phone.tick()
        _wait(lambda: len(got) >= 3)
    finally:
        link.close()
        reader.join(2)
    assert not reader.is_alive() and not link.alive
    with pytest.raises(LinkFailed):
        link.send(Touch(DOWN, 1, 1, SIZE))


def test_a_scripted_link_plays_its_pictures_then_ends():
    pictures = [Picture(b"\xff\xd8a\xff\xd9", Size(10, 20), 1.0), Picture(b"\xff\xd8b\xff\xd9", Size(20, 10), 2.0)]
    link = FakeLink(script=pictures)
    assert list(link.pictures()) == pictures and link.size == Size(20, 10)


def test_fake_adb_answers_from_its_table_and_records_every_call():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    assert isinstance(adb, Adb)
    assert adb._run([adb.exe, "devices", "-l"], 5).text == devices_text(phone.serial, "device")
    assert "topResumedActivity" in adb._run(adb.argv("shell", FOREGROUND_SCRIPT), 5).text
    assert "Physical size: 1440x3120" in adb._run(adb.argv("shell", SIZE_SCRIPT), 5).text
    adb._run(adb.argv("shell", "am start -n com.instagram.android/.activity.MainTabActivity"), 5)
    assert phone.current == "instagram"
    assert "com.instagram.android/.activity.MainTabActivity" in phone.foreground()
    adb._run(adb.argv("shell", "input keyevent KEYCODE_BACK"), 5)
    assert phone.current == "home" and phone.pressed == ["back"]
    assert adb.calls[0] == "devices -l" and adb.calls[-1] == "shell input keyevent KEYCODE_BACK"
    with pytest.raises(AssertionError, match="unscripted adb call"):
        adb._run(adb.argv("shell", "reboot"), 5)
    phone.state = "unauthorized"
    assert "unauthorized" in adb._run([adb.exe, "devices", "-l"], 5).text


def test_fake_adb_moves_files_like_a_phone(tmp_path):
    video = tmp_path / "goa.mp4"
    video.write_bytes(b"x" * 1234)
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    partial, remote = "/sdcard/Movies/Do It/.goa.mp4.do-it-partial", "/sdcard/Movies/Do It/goa.mp4"
    assert adb._run(adb.argv("shell", f"stat -c %s '{remote}'"), 5).code == 1
    adb._run(adb.argv("push", str(video), partial), 5)
    adb._run(adb.argv("shell", f"mv -f '{partial}' '{remote}'"), 5)
    assert phone.files == {remote: 1234}
    assert adb._run(adb.argv("shell", f"stat -c %s '{remote}'"), 5).text == "1234\n"
    assert "content://media/" in adb._run(adb.argv("shell", scan_script(remote)), 5).text
    assert phone.scanned == ["/storage/emulated/0/Movies/Do It/goa.mp4"]


def test_a_table_entry_overrides_the_phone():
    adb = FakeAdb(FakePhone(), table={"shell wm size": Ran(1, b"", "error: closed")})
    adb.attach("R5CX00FAKE")
    assert adb._run(adb.argv("shell", "wm size"), 5).err == "error: closed"


def test_the_users_finger_reaches_the_touch_watch_stream():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    child = adb._spawn(adb.argv("shell", "getevent -lq /dev/input/event4"))
    phone.finger()
    lines = [child.stdout.readline().decode().rstrip("\n") for _ in FINGER_LINES]
    assert tuple(lines) == FINGER_LINES
    adb.close()
    assert child.poll() is not None and child.stdout.read() == b""


def test_list_apps_prints_as_scrcpy_does():
    text = list_apps_text({"com.android.settings": ("Settings", True), "com.instagram.android": ("Instagram", False),
                           "com.example.long": ("A label that is thirty chars!!", False)})
    rows = text.splitlines()
    assert rows[rows.index("[server] INFO: List of apps:") + 1] == " * Settings" + " " * 22 + " com.android.settings"
    assert " - Instagram" + " " * 21 + " com.instagram.android" in rows
    assert " - A label that is thirty chars!!" in rows and "   " + " " * 30 + " com.example.long" in rows


def _wait(cond, timeout: float = 2.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        threading.Event().wait(0.005)
