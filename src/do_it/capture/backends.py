"""Screen grab backends. Each returns a PIL image already at the target size.

- mss: X11. Scales on CPU.
- Wayland: a PipeWire ScreenCast stream or a screenshot tool, see
  linux/capture.py.
"""
from __future__ import annotations

from PIL import Image

from ..types import DisplayGeometry
from .gate import downscale


class CaptureError(RuntimeError):
    pass


class MSSBackend:
    name = "mss"

    def __init__(self) -> None:
        import mss

        self._mss = mss.mss()

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        region = {
            "left": int(display.x),
            "top": int(display.y),
            "width": int(display.width_pt),
            "height": int(display.height_pt),
        }
        shot = self._mss.grab(region)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return downscale(img, max_edge)


LINUX_BACKENDS = ("pipewire", "spectacle", "grim", "gnome-screenshot", "portal")


def make_backend(prefer: str = "auto", exclude_bundle_ids: list[str] | None = None):
    from ..linux import session_type
    from ..linux.capture import wayland_backends

    if exclude_bundle_ids:
        # Never capture an app the user asked to hide.
        raise CaptureError("--exclude-app is not supported: Linux capture cannot hide single apps yet")
    kind = session_type()
    errors = []
    if prefer in ("auto", "mss") and kind == "x11":
        try:
            return MSSBackend()
        except Exception as exc:
            errors.append(f"mss: {exc}")
    if kind == "wayland" and (prefer == "auto" or prefer in LINUX_BACKENDS):
        backend, errs = wayland_backends(prefer)
        if backend is not None:
            return backend
        errors += errs
    elif prefer in LINUX_BACKENDS and kind == "x11":
        from ..linux.capture import ToolBackend

        try:
            return ToolBackend(prefer)
        except Exception as exc:
            errors.append(f"{prefer}: {exc}")
    if kind == "unknown":
        errors.append("no graphical session (neither WAYLAND_DISPLAY nor DISPLAY is set)")
    raise CaptureError("; ".join(errors) or f"capture backend {prefer} is not available on {kind}")
