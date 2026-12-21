"""`do-it doctor` checks for Linux. Nothing here opens a portal dialog,
captures the screen or posts input: it only looks at what is installed and
reachable."""
from __future__ import annotations

import shutil
from pathlib import Path

from . import desktop, session_type
from .app.state import APP_NAME

INPUT_GROUP_FIX = (
    "add yourself to the input group: sudo usermod -aG input $USER, then log out and back in. "
    "(Members of that group can read every keyboard and mouse, so this is a real trust decision.)"
)


def _capture_row(kind: str) -> tuple[str, str, str]:
    if kind == "x11":
        try:
            import mss  # noqa: F401

            return ("Screen capture", "ok", "mss (X11)")
        except Exception as exc:
            return ("Screen capture", "MISSING", f"mss: {exc}")
    if kind != "wayland":
        return ("Screen capture", "MISSING", "no graphical session")
    from .capture import pipewire_plugin_available
    from .portal import screencast_info

    if screencast_info() and pipewire_plugin_available():
        return ("Screen capture", "ok", "pipewire stream (ScreenCast portal)")
    for tool in ("spectacle", "grim", "gnome-screenshot"):
        if shutil.which(tool):
            return ("Screen capture", "ok", f"{tool} (one screenshot per frame)")
    return ("Screen capture", "MISSING", "no ScreenCast stream and no screenshot tool")


def _input_row(kind: str) -> tuple[str, str, str]:
    if kind == "x11":
        try:
            from Xlib import display

            d = display.Display()
            ok = d.has_extension("XTEST")
            d.close()
            return ("Input control", "ok" if ok else "MISSING", "XTEST" if ok else "X server lacks XTEST")
        except Exception as exc:
            return ("Input control", "MISSING", f"X11: {exc}")
    if kind != "wayland":
        return ("Input control", "MISSING", "no graphical session")
    if desktop() == "hyprland":
        from .wlvirtual import available_globals

        need = {"zwlr_virtual_pointer_manager_v1", "zwp_virtual_keyboard_manager_v1"}
        missing = need - available_globals()
        if missing:
            return ("Input control", "MISSING", "Hyprland lacks " + ", ".join(sorted(missing)))
        return ("Input control", "ok", "Hyprland virtual pointer and keyboard (no dialog)")
    from .portal import DEVICE_KEYBOARD, DEVICE_POINTER, remote_desktop_info

    info = remote_desktop_info()
    types = int(info.get("AvailableDeviceTypes", 0))
    if info and types & DEVICE_KEYBOARD and types & DEVICE_POINTER:
        once = "asks once" if int(info.get("version", 1)) >= 2 else "asks every run"
        return ("Input control", "ok", f"RemoteDesktop portal v{info.get('version', 1)} ({once})")
    return ("Input control", "MISSING", "no RemoteDesktop portal with keyboard and pointer")


def _monitor_row(kind: str) -> tuple[str, str, str]:
    from .monitor import input_devices

    readable, unreadable = input_devices()
    if readable:
        return ("Input monitor", "ok", f"evdev, {len(readable)} devices: Esc x2, a key or click takes over")
    if kind == "x11":
        return ("Input monitor", "ok", "XRecord (X11): Esc x2, a key or click takes over")
    why = f"{len(unreadable)} devices, none readable" if unreadable else "no input devices found"
    return ("Input monitor", "MISSING", why)


def _window_guard_row(kind: str) -> tuple[str, str, str] | None:
    if kind != "wayland":
        return None
    desk = desktop()
    if desk == "kde":
        from . import kwin

        if kwin.is_available():
            return ("Window guard", "ok", "KWin scripting (protected apps, windows)")
        return ("Window guard", "MISSING", "org.kde.KWin /Scripting not reachable")
    if desk == "hyprland":
        from . import hyprland

        if hyprland.socket_path():
            return ("Window guard", "ok", "Hyprland IPC")
        return ("Window guard", "MISSING", "Hyprland socket not reachable")
    return None


def _a11y_row() -> tuple[str, str, str]:
    from .atspi import status

    up, apps = status()
    if not up:
        return ("Accessibility", "MISSING", "AT-SPI bus not reachable")
    return ("Accessibility", "ok", f"AT-SPI, {apps} app(s) publish their controls")


CHROMIUM_FLAG = "--force-renderer-accessibility"


def _chromium_pids(clients: list[dict] | None) -> list[int]:
    """Processes of Chromium-family browsers: their windows on Hyprland/KDE, else their names in /proc."""
    from pathlib import Path

    from .launch import browser_kind

    if clients is None:
        desk = desktop()
        if desk == "hyprland":
            from . import hyprland

            path = hyprland.socket_path()
            clients = hyprland.ask("j/clients", path) if path else None
        elif desk == "kde":
            from . import kwin

            try:
                clients = kwin.clients()
            except Exception:
                clients = None
    if clients is not None:
        return list(dict.fromkeys(c["pid"] for c in clients if browser_kind(c) == "chromium" and c.get("pid")))
    pids = []
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() in ("chromium", "chrome", "brave", "vivaldi-bin", "msedge"):
                pids.append(int(comm.parent.name))
        except OSError:
            continue
    return pids


def _flagged(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return CHROMIUM_FLAG.encode() in f.read().split(b"\0")
    except OSError:
        return False


def _chromium_row(clients: list[dict] | None = None, pages=None, enabled=None) -> tuple[str, str, str]:
    """Whether a running Chromium or Chrome publishes its web pages over AT-SPI. Read-only: nothing is restarted."""
    from .atspi import bus_enabled, web_pages

    pages, enabled = pages or web_pages, enabled or bus_enabled
    bus = "" if enabled() is not False else "; the accessibility bus is off (IsEnabled false)"
    pids = _chromium_pids(clients)
    if not pids:
        return ("Chromium a11y", "not running", f"start it with {CHROMIUM_FLAG} for named web controls{bus}")
    found = [pages(pid) for pid in pids]
    if any(found):
        return ("Chromium a11y", "ok", f"web pages are published ({sum(n or 0 for n in found)} page(s))")
    flag = "with" if any(_flagged(p) for p in pids) else "without"
    return ("Chromium a11y", "off", f"running {flag} {CHROMIUM_FLAG}; its web pages are not published{bus}")


def _chromium_cdp_row(cdp_url: str | None = None) -> tuple[str, str, str]:
    """Read-only check whether Chromium CDP is configured or running on loopback."""
    from .cdp import CdpError, list_tabs_sync, resolve_cdp_url

    url = resolve_cdp_url(cdp_url)
    if url is None:
        for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                args = cmdline.read_bytes().split(b"\0")
            except OSError:
                continue
            for raw in args:
                if raw.startswith(b"--remote-debugging-port="):
                    try:
                        port = int(raw.split(b"=", 1)[1].decode())
                        if 1 <= port <= 65535:
                            url = f"http://127.0.0.1:{port}"
                            break
                    except ValueError:
                        continue
            if url:
                break
    if not url:
        return ("Chromium CDP", "optional", "unset (set DO_IT_CDP_URL or pass --remote-debugging-port=9222)")
    try:
        tabs = list_tabs_sync(url, timeout=0.4)
        return ("Chromium CDP", "ok", f"{len(tabs)} tab(s) at {url}")
    except (CdpError, ValueError) as exc:
        return ("Chromium CDP", "off", str(exc))


def _mic_row() -> tuple[str, str, str]:
    try:
        import sounddevice as sd

        sd.query_devices(kind="input")
        return ("Microphone", "ok", "--voice")
    except ImportError:
        return ("Microphone", "not installed", "--voice (pip install -e '.[voice]')")
    except Exception as exc:
        return ("Microphone", f"unknown ({type(exc).__name__})", "--voice")


def _phone_row() -> tuple[str, str, str]:
    adb = shutil.which("adb")
    scrcpy = shutil.which("scrcpy")
    if adb and scrcpy:
        detail = "adb + scrcpy ready"
        if not shutil.which("wl-paste"):
            detail += " (wl-paste missing: transfer clipboard disabled)"
        return ("Phone", "ok", detail)
    if adb and not scrcpy:
        return ("Phone", "optional", "scrcpy not installed (adb found)")
    if scrcpy and not adb:
        return ("Phone", "optional", "adb not installed (scrcpy found)")
    return ("Phone", "optional", "adb/scrcpy not installed")


def checks() -> list[tuple[str, str, str]]:
    kind = session_type()
    desk = desktop()
    rows = [("Session", kind, desk or "")]
    for fn in (_capture_row, _input_row, _monitor_row):
        try:
            rows.append(fn(kind))
        except Exception as exc:
            rows.append((fn.__name__.strip("_").replace("_row", "").title(), f"ERROR {exc}", ""))
    if kind == "wayland" and desk in ("kde", "hyprland"):
        try:
            if row := _window_guard_row(kind):
                rows.append(row)
        except Exception as exc:
            rows.append(("Window guard", f"ERROR {exc}", ""))
    rows.append(_a11y_row())
    try:
        rows.append(_chromium_row())
    except Exception as exc:
        rows.append(("Chromium a11y", f"ERROR {exc}", ""))
    try:
        rows.append(_chromium_cdp_row())
    except Exception as exc:
        rows.append(("Chromium CDP", f"ERROR {exc}", ""))
    rows.append(_mic_row())
    try:
        rows.append(_phone_row())
    except Exception as exc:
        rows.append(("Phone", f"ERROR {exc}", ""))
    return rows


def fix_for(name: str, kind: str | None = None) -> str | None:
    """Plain-word fix for a check that is not ok."""
    kind = kind or session_type()
    if name == "Screen capture":
        if kind == "unknown":
            return f"No graphical session: run {APP_NAME} from a terminal inside your desktop, not over ssh."
        return (f"{APP_NAME} cannot see the screen. For a fast stream install the PipeWire GStreamer plugin "
                "(Arch: sudo pacman -S gst-plugin-pipewire, Debian/Ubuntu: sudo apt install gstreamer1.0-pipewire, "
                "Fedora: sudo dnf install pipewire-gstreamer), or a screenshot tool: spectacle (KDE), "
                "grim (sway, Hyprland) or gnome-screenshot.")
    if name == "Input control":
        if kind == "wayland":
            return ("Live mode cannot click or type: your desktop has no RemoteDesktop portal. Install "
                    "xdg-desktop-portal and your desktop's backend (xdg-desktop-portal-kde or -gnome). "
                    "Hyprland works through its virtual pointer and keyboard; other wlroots compositors (sway) "
                    "do not offer a way in yet, so use an X11 session there.")
        return "Live mode cannot click or type: the X server has no XTEST extension."
    if name == "Input monitor":
        return f"Esc twice (the stop key) and stop-on-touch do not work, so --live refuses to start. To fix, {INPUT_GROUP_FIX}"
    if name == "Window guard":
        desk = desktop()
        if desk == "kde":
            return ("KWin scripting (org.kde.KWin /Scripting) is not reachable, so protected-app checks and window "
                    "lookup cannot run. Run inside a KDE Plasma Wayland session (kwin_wayland) with KWin scripting enabled.")
        if desk == "hyprland":
            return ("Hyprland's IPC socket is not reachable, so protected-app checks and window lookup cannot run. "
                    "Run inside a Hyprland session or check HYPRLAND_INSTANCE_SIGNATURE and XDG_RUNTIME_DIR.")
        return ("Desktop window guard IPC is not reachable. On KDE Plasma Wayland check kwin_wayland and KWin "
                "scripting (org.kde.KWin /Scripting); on Hyprland check the Hyprland IPC socket.")
    if name == "Accessibility":
        return (f"AT-SPI is not running, so {APP_NAME} only reads the screen from pixels. Install at-spi2-core "
                "and log in again.")
    return None


def notes(rows: list[tuple[str, str, str]]) -> list[str]:
    out = []
    by = {name: (status, why) for name, status, why in rows}
    cap = by.get("Screen capture", ("", ""))
    if cap[0] == "ok" and "one screenshot per frame" in cap[1]:
        out.append("Capture runs a screenshot tool per frame (about 0.5 s each). For a continuous stream "
                   "install the PipeWire GStreamer plugin (Arch: gst-plugin-pipewire, Debian/Ubuntu: "
                   "gstreamer1.0-pipewire, Fedora: pipewire-gstreamer).")
    a11y = by.get("Accessibility", ("", ""))
    if a11y[0] == "ok" and a11y[1].startswith("AT-SPI, 0 app"):
        out.append(f"No app publishes its controls over AT-SPI, so {APP_NAME} works from pixels only. To turn "
                   "accessibility on: busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status "
                   "IsEnabled b true, then restart your apps (GNOME: gsettings set "
                   "org.gnome.desktop.interface toolkit-accessibility true).")
    if by.get("Chromium a11y", ("", ""))[0] in ("off", "not running"):
        bus = ("busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true, and "
               if "IsEnabled false" in by["Chromium a11y"][1] else "")
        out.append(f"Chromium and Chrome publish their web pages to {APP_NAME} only when the accessibility bus is on "
                   f"and they are started with {CHROMIUM_FLAG}. To opt in: {bus}add {CHROMIUM_FLAG} to the browser's "
                   f"flags (on Arch, ~/.config/chromium-flags.conf), then restart the browser yourself; {APP_NAME} "
                   f"never restarts it. Without it, clicks on web pages work from pixels only.")
    if by.get("Input control", ("", ""))[1].startswith("RemoteDesktop"):
        out.append("The first --live run on Wayland shows your desktop's screen-sharing and remote-control "
                   "dialog. Allow it once; the grant is remembered until you revoke it.")
    wl_paste_noted = False
    if by.get("Session", ("", ""))[1] == "kde" or "KWin" in by.get("Window guard", ("", ""))[1]:
        if not shutil.which("kscreen-doctor"):
            out.append("kscreen-doctor is not installed, so KDE display layout detection falls back to XWayland. "
                       "Install kscreen (Arch: sudo pacman -S kscreen) or libkscreen for accurate multi-monitor layout.")
        if not shutil.which("wl-paste"):
            out.append("wl-paste is not installed, so phone clipboard image transfer (transfer clipboard) will not "
                       "work. Install wl-clipboard (Arch: sudo pacman -S wl-clipboard).")
            wl_paste_noted = True
        if by.get("Window guard", ("", ""))[0] == "MISSING":
            out.append("Plasma Global Shortcuts (System Settings -> Keyboard -> Shortcuts) and KWin window checks "
                       "require a running Plasma Wayland session.")
    if not wl_paste_noted and by.get("Phone", ("", ""))[0] == "ok" and not shutil.which("wl-paste"):
        out.append("wl-paste is not installed, so phone clipboard image transfer (transfer clipboard) will not "
                   "work. Install wl-clipboard (Arch: sudo pacman -S wl-clipboard).")
    return out
