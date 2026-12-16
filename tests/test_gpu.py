"""Do It's GTK windows stay off a second NVIDIA GPU. No display and no GPU is opened here."""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from do_it.linux.gpu import use_display_gpu

ROOT = Path(__file__).resolve().parents[1]
AMD, NVIDIA = "0x1002", "0x10de"
STOP_AT_GTK = textwrap.dedent("""
    import json, os, sys

    class StopAtGtk:
        def find_spec(self, name, path=None, target=None):
            if name == "gi.repository.Gtk":
                print(json.dumps({k: os.environ.get(k) for k in (
                    "GDK_DISABLE", "GSK_RENDERER", "__EGL_VENDOR_LIBRARY_FILENAMES")}), flush=True)
                os._exit(0)

    sys.meta_path.insert(0, StopAtGtk())
""")


@pytest.mark.parametrize("opens_gtk", [
    "import do_it.linux.app.ui",
    "import ink_demo",
    "import speedtest_ui",
], ids=["app", "ink_demo", "speedtest_ui"])
@pytest.mark.parametrize("user, seen", [
    ({}, {"GDK_DISABLE": "vulkan", "GSK_RENDERER": None}),
    ({"GDK_DISABLE": "offload"}, {"GDK_DISABLE": "offload,vulkan", "GSK_RENDERER": None}),
    ({"GSK_RENDERER": "Vulkan"}, {"GDK_DISABLE": None, "GSK_RENDERER": "Vulkan"}),
    ({"GSK_RENDERER": "cairo"}, {"GDK_DISABLE": "vulkan", "GSK_RENDERER": "cairo"}),
], ids=["default", "own GDK_DISABLE", "own vulkan", "own cairo"])
def test_vulkan_is_off_before_gtk_loads_unless_the_user_chose(opens_gtk, user, seen):
    pytest.importorskip("gi")
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": f"{ROOT / 'src'}:{ROOT / 'scripts'}", **user}
    out = subprocess.run([sys.executable, "-c", STOP_AT_GTK + opens_gtk], env=env, capture_output=True, text=True,
                         timeout=60)
    assert out.stdout, out.stderr[-2000:]
    here = {}
    use_display_gpu(here)
    assert json.loads(out.stdout.splitlines()[-1]) == {
        **seen, "__EGL_VENDOR_LIBRARY_FILENAMES": here.get("__EGL_VENDOR_LIBRARY_FILENAMES")}


@pytest.mark.parametrize("own, used", [
    ("offload:gl", "offload:gl,vulkan"), ("", "vulkan"), ("gl VULKAN", "gl VULKAN"), ("all", "all"),
    ("ALL:gl", "ALL:gl"),
])
def test_vulkan_joins_what_the_user_disabled_unless_all_would_turn_it_back_on(tmp_path, own, used):
    """GTK takes the values listed beside "all" out of it, so "all,vulkan" would turn Vulkan on."""
    env = {"GDK_DISABLE": own}
    use_display_gpu(env, tmp_path, tmp_path / "missing.json")
    assert env["GDK_DISABLE"] == used


def _gpus(tmp_path, *gpus):
    for n, (vendor, boot_vga) in enumerate(gpus):
        device = tmp_path / "drm" / f"card{n}" / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
        (device / "boot_vga").write_text(boot_vga + "\n")
    mesa = tmp_path / "50_mesa.json"
    mesa.write_text("{}")
    return tmp_path / "drm", mesa


def _connector(drm, name, status):
    (drm / name).mkdir()
    (drm / name / "status").write_text(status + "\n")


def _egl(env, drm, mesa):
    use_display_gpu(env, drm, mesa)
    return env.get("__EGL_VENDOR_LIBRARY_FILENAMES")


def test_opengl_uses_mesa_when_the_screen_is_not_on_the_nvidia_gpu(tmp_path):
    drm, mesa = _gpus(tmp_path, (NVIDIA, "0"), (AMD, "1"))
    assert _egl({}, drm, mesa) == str(mesa)


def test_opengl_is_left_alone_when_nvidia_drives_the_screen(tmp_path):
    drm, mesa = _gpus(tmp_path, (NVIDIA, "1"), (AMD, "0"))
    assert _egl({}, drm, mesa) is None


@pytest.mark.parametrize("status, offered", [("connected", False), ("disconnected", True)])
def test_opengl_is_left_alone_when_a_monitor_is_plugged_into_the_nvidia_gpu(tmp_path, status, offered):
    drm, mesa = _gpus(tmp_path, (NVIDIA, "0"), (AMD, "1"))
    _connector(drm, "card0-HDMI-A-1", status)
    _connector(drm, "card1-eDP-1", "connected")
    _connector(drm, "card2-DVI-I-1", "connected")  # a DisplayLink dock: no PCI device, so no vendor
    assert _egl({}, drm, mesa) == (str(mesa) if offered else None)


def test_opengl_is_left_alone_without_mesa_or_a_known_screen_gpu(tmp_path):
    drm, mesa = _gpus(tmp_path, (AMD, "1"))
    assert _egl({}, drm, tmp_path / "missing.json") is None
    assert _egl({}, tmp_path / "no-drm", mesa) is None


def test_the_users_own_egl_vendor_wins(tmp_path):
    drm, mesa = _gpus(tmp_path, (NVIDIA, "0"), (AMD, "1"))
    assert _egl({"__EGL_VENDOR_LIBRARY_FILENAMES": "/mine.json"}, drm, mesa) == "/mine.json"
    assert _egl({"__EGL_VENDOR_LIBRARY_DIRS": "/mine"}, drm, mesa) is None
    assert _egl({"__NV_PRIME_RENDER_OFFLOAD": "1"}, drm, mesa) is None
