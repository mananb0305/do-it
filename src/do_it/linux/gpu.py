"""Which GPU Do It's GTK windows draw on.

GTK 4.24 prefers Vulkan on Wayland and takes whatever GPU has a Vulkan driver. On a laptop whose only Vulkan
driver is NVIDIA's, that is not the GPU that drives the screen. With Vulkan off GTK uses OpenGL, where Mesa takes
the GPU the compositor names. NVIDIA's EGL library is loaded and asked before Mesa's, though it declines a
compositor on another GPU, so only Mesa's is offered unless NVIDIA's GPU drives a screen.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import MutableMapping

NVIDIA = "0x10de"


def _boot_gpu_vendor(drm: Path) -> str | None:
    """PCI vendor of the GPU the firmware booted the screen on. sysfs keeps it cached: reading wakes no GPU."""
    for boot_vga in drm.glob("card*/device/boot_vga"):
        if boot_vga.read_text().strip() == "1":
            return boot_vga.with_name("vendor").read_text().strip()
    return None


def _nvidia_has_a_monitor(drm: Path) -> bool:
    """sysfs caches a connector's status: reading wakes no GPU."""
    return any(status.read_text().strip() == "connected"
               for vendor in drm.glob("card*/device/vendor") if vendor.read_text().strip() == NVIDIA
               for status in drm.glob(f"{vendor.parts[-3]}-*/status"))


def use_display_gpu(env: MutableMapping[str, str] = os.environ, drm: Path = Path("/sys/class/drm"),
                    mesa: Path = Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json")) -> None:
    """Call before anything imports Gtk: GTK and libEGL read these once. What the user set stays."""
    if env.get("GSK_RENDERER", "").lower() != "vulkan":
        disabled = env.get("GDK_DISABLE", "")
        if not {"vulkan", "all"} & set(re.split("[:;, \t]", disabled.lower())):
            env["GDK_DISABLE"] = f"{disabled},vulkan" if disabled else "vulkan"
    if "__EGL_VENDOR_LIBRARY_DIRS" not in env and env.get("__NV_PRIME_RENDER_OFFLOAD") != "1" and mesa.exists() \
            and _boot_gpu_vendor(drm) not in (None, NVIDIA) and not _nvidia_has_a_monitor(drm):
        env.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", str(mesa))
