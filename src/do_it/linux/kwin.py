"""KDE Plasma / KWin Wayland backend: D-Bus + one-shot KWin JS queries and
Hyprland-compatible normalization."""
from __future__ import annotations

import configparser
import json
import os
import tempfile
import threading
import time
from pathlib import Path

IFACE = "dev.doit.KWin"
MOD_NAMES = ((64, "super"), (4, "ctrl"), (8, "alt"), (1, "shift"))
_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_STACK_CACHE: tuple[float, list[dict]] | None = None

_CURSOR_SCRIPT = """
try {
  const cur = workspace.cursorPos;
  __reply(JSON.stringify([Number(cur.x), Number(cur.y)]));
} catch (e) {
  __reply({__error: String(e)});
}
"""

_STACK_SCRIPT = """
try {
  const cd = workspace.currentDesktop;
  const a = workspace.activeWindow;
  const wins = [];
  for (const w of workspace.stackingOrder) {
    if (w.dock || w.specialWindow) continue;
    const g = w.frameGeometry;
    wins.push({
      id: String(w.internalId),
      pid: Number(w.pid || 0),
      cls: String(w.resourceClass || ""),
      desktopFile: String(w.desktopFileName || ""),
      caption: String(w.caption || ""),
      geo: [Number(g.x), Number(g.y), Number(g.width), Number(g.height)],
      minimized: Boolean(w.minimized),
      hidden: Boolean(w.hidden),
      fullScreen: Boolean(w.fullScreen),
      keepAbove: Boolean(w.keepAbove),
      onAllDesktops: Boolean(w.onAllDesktops),
      dock: false,
      special: false,
      desktopNumbers: w.desktops ? w.desktops.map(d => Number(d.x11DesktopNumber)) : []
    });
  }
  __reply({
    desktop: cd ? {id: String(cd.id), name: String(cd.name), number: Number(cd.x11DesktopNumber)} : {id: "", name: "", number: 1},
    activeId: a ? String(a.internalId) : "",
    wins: wins
  });
} catch (e) {
  __reply({__error: String(e)});
}
"""

# Qt::KeyboardModifier bits -> Hyprland modmask bits (matches hyprland.MOD_NAMES & guard.MODMASK)
_QT_MODS = (
    (0x02000000, 1),   # Qt::ShiftModifier
    (0x04000000, 4),   # Qt::ControlModifier
    (0x08000000, 8),   # Qt::AltModifier
    (0x10000000, 64),  # Qt::MetaModifier
)
_QT_KEY_MASK = 0x01FFFFFF

# Qt::Key_* -> canonical Do It key names (act/keys.py)
_QT_SPECIAL_KEYS: dict[int, str] = {
    0x01000000: "escape",
    0x01000001: "tab",
    0x01000002: "tab",  # Key_Backtab
    0x01000003: "delete",  # Key_Backspace
    0x01000004: "return",
    0x01000005: "return",  # Key_Enter
    0x01000007: "forwarddelete",  # Key_Delete
    0x01000010: "home",
    0x01000011: "end",
    0x01000012: "left",
    0x01000013: "up",
    0x01000014: "right",
    0x01000015: "down",
    0x01000016: "pageup",
    0x01000017: "pagedown",
    0x01000024: "capslock",
    0x01000058: "help",
    0x01000070: "volumedown",
    0x01000071: "mute",
    0x01000072: "volumeup",
    **{0x01000030 + i: f"f{i + 1}" for i in range(24)},
}

_QUERY_SCRIPT = """
try {
  const cur = workspace.cursorPos;
  const ao = workspace.activeScreen ? String(workspace.activeScreen.name) : "";
  const cd = workspace.currentDesktop;
  const screens = [];
  for (const s of workspace.screens) {
    const g = s.geometry;
    const wa = cd ? workspace.clientArea(KWin.PlacementArea, s, cd) : g;
    screens.push({
      name: String(s.name),
      geo: [Number(g.x), Number(g.y), Number(g.width), Number(g.height)],
      scale: Number(s.devicePixelRatio || 1),
      workArea: [Number(wa.x), Number(wa.y), Number(wa.width), Number(wa.height)]
    });
  }
  const desktops = [];
  for (const d of workspace.desktops) {
    desktops.push({
      id: String(d.id),
      name: String(d.name),
      number: Number(d.x11DesktopNumber)
    });
  }
  const a = workspace.activeWindow;
  const wins = [];
  const docks = [];
  for (const w of workspace.stackingOrder) {
    const g = w.frameGeometry;
    const geo = [Number(g.x), Number(g.y), Number(g.width), Number(g.height)];
    const cls = String(w.resourceClass || "");
    const caption = String(w.caption || "");
    const hidden = Boolean(w.hidden);
    const minimized = Boolean(w.minimized);
    const dock = Boolean(w.dock);
    if (dock && !hidden && !minimized) {
      docks.push({
        cls: cls,
        caption: caption,
        geo: geo,
        output: w.output ? String(w.output.name) : ""
      });
    }
    wins.push({
      id: String(w.internalId),
      pid: Number(w.pid || 0),
      cls: cls,
      desktopFile: String(w.desktopFileName || ""),
      caption: caption,
      geo: geo,
      minimized: minimized,
      hidden: hidden,
      fullScreen: Boolean(w.fullScreen),
      keepAbove: Boolean(w.keepAbove),
      onAllDesktops: Boolean(w.onAllDesktops),
      dock: dock,
      normal: Boolean(w.normalWindow),
      special: Boolean(w.specialWindow),
      desktopNumbers: w.desktops ? w.desktops.map(d => Number(d.x11DesktopNumber)) : []
    });
  }
  __reply({
    cursor: [Number(cur.x), Number(cur.y)],
    activeOutput: ao,
    screens: screens,
    desktop: cd ? {id: String(cd.id), name: String(cd.name), number: Number(cd.x11DesktopNumber)} : {id: "", name: "", number: 1},
    desktops: desktops,
    activeId: a ? String(a.internalId) : "",
    wins: wins,
    docks: docks
  });
} catch (e) {
  __reply({__error: String(e)});
}
"""


def is_available() -> bool:
    """Whether KWin's Scripting D-Bus service is reachable on the session bus."""
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        from .dbus import call

        conn = open_dbus_connection("SESSION")
        try:
            scripting = DBusAddress("/Scripting", bus_name="org.kde.KWin", interface="org.kde.kwin.Scripting")
            call(conn, new_method_call(scripting, "isScriptLoaded", "s", ("do-it-probe",)), timeout=1.0)
            return True
        finally:
            conn.close()
    except Exception:
        return False


def _run_script(js_body: str, wait_reply: bool = True) -> str | None:
    """Run a temporary KWin JS script on the session D-Bus and always unload and unlink it."""
    from jeepney import DBusAddress, MatchRule, new_method_call, new_method_return
    from jeepney.io.blocking import open_dbus_connection

    from .dbus import call

    with _LOCK:
        conn = open_dbus_connection("SESSION")
        plugin = f"do-it-kwin-{conn.unique_name.lstrip(':').replace('.', '-')}"
        preamble = (
            f"const __bus = {json.dumps(conn.unique_name)};\n"
            f"const __iface = {json.dumps(IFACE)};\n"
            "function __reply(val) {\n"
            '  callDBus(__bus, "/do_it", __iface, "report", '
            'typeof val === "string" ? val : JSON.stringify(val));\n'
            "}\n"
        )
        fd, path = tempfile.mkstemp(prefix="do-it-kwin-", suffix=".js", dir=os.environ.get("XDG_RUNTIME_DIR"))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(preamble + js_body)
            scripting = DBusAddress("/Scripting", bus_name="org.kde.KWin", interface="org.kde.kwin.Scripting")
            call(conn, new_method_call(scripting, "unloadScript", "s", (plugin,)))
            (sid,) = call(conn, new_method_call(scripting, "loadScript", "ss", (path, plugin)))
            if sid < 0:
                raise RuntimeError(f"KWin refused to load script {plugin!r}")
            try:
                script = DBusAddress(f"/Scripting/Script{sid}", bus_name="org.kde.KWin",
                                     interface="org.kde.kwin.Script")
                if wait_reply:
                    with conn.filter(MatchRule(type="method_call", interface=IFACE)) as queue:
                        conn.send_message(new_method_call(script, "run"))
                        msg = conn.recv_until_filtered(queue, timeout=2.0)
                        conn.send_message(new_method_return(msg))
                    return str(msg.body[0])
                call(conn, new_method_call(script, "run"))
                return None
            finally:
                try:
                    call(conn, new_method_call(scripting, "unloadScript", "s", (plugin,)))
                except Exception:
                    pass
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
            conn.close()


def _check_reply_error(reply: str | None, op: str) -> str:
    if reply is None:
        raise RuntimeError(f"KWin {op} returned no reply")
    if reply.startswith("{"):
        data = json.loads(reply)
        if isinstance(data, dict) and "__error" in data:
            raise RuntimeError(f"KWin {op} failed: {data['__error']}")
    return reply


def query_desk() -> dict:
    """Query KWin's current screens, virtual desktops, cursor, and window stack."""
    reply = _check_reply_error(_run_script(_QUERY_SCRIPT, wait_reply=True), "query_desk")
    return json.loads(reply)


def normalize_monitors(raw: dict) -> list[dict]:
    """Convert raw KWin desk data into Hyprland-compatible monitor dicts."""
    desktop = raw.get("desktop") or {}
    ws_num = int(desktop.get("number") or 1)
    ws = {"id": ws_num, "name": str(ws_num)}
    active_output = raw.get("activeOutput", "")
    monitors = []
    for s in raw.get("screens") or ():
        gx, gy, gw, gh = s.get("geo") or (0, 0, 0, 0)
        ax, ay, aw, ah = s.get("workArea") or (gx, gy, gw, gh)
        scale = float(s.get("scale") or 1)
        monitors.append({
            "name": s.get("name", ""),
            "x": gx,
            "y": gy,
            "width": round(gw * scale),
            "height": round(gh * scale),
            "scale": scale,
            "transform": 0,
            "focused": bool(active_output and s.get("name") == active_output),
            "reserved": [
                max(0, round(ax - gx)),
                max(0, round(ay - gy)),
                max(0, round((gx + gw) - (ax + aw))),
                max(0, round((gy + gh) - (ay + ah))),
            ],
            "activeWorkspace": dict(ws),
            "specialWorkspace": {"name": ""},
        })
    return monitors


def normalize_clients(raw: dict) -> list[dict]:
    """Convert raw KWin desk data into Hyprland-compatible client dicts."""
    desktop = raw.get("desktop") or {}
    cur_ws = int(desktop.get("number") or 1)
    active_id = str(raw.get("activeId") or "")
    kept = [w for w in (raw.get("wins") or ()) if not w.get("dock") and not w.get("special")]

    focus_ids: dict[int, int] = {}
    rank = 1
    for i in range(len(kept) - 1, -1, -1):
        wid = str(kept[i].get("id") or "")
        if active_id and wid == active_id:
            focus_ids[i] = 0
        else:
            focus_ids[i] = rank
            rank += 1

    clients = []
    for idx, w in enumerate(kept):
        gx, gy, gw, gh = w.get("geo") or (0, 0, 0, 0)
        cls = str(w.get("cls") or "")
        desktop_file = str(w.get("desktopFile") or "")
        minimized = bool(w.get("minimized"))
        hidden = bool(w.get("hidden"))
        pinned = bool(w.get("onAllDesktops"))
        nums = [int(n) for n in (w.get("desktopNumbers") or ())]
        ws_num = cur_ws if (pinned or cur_ws in nums or not nums) else nums[0]
        clients.append({
            "address": str(w.get("id") or ""),
            "stableId": hex(idx)[2:],
            "class": cls,
            "initialClass": desktop_file or cls,
            "title": str(w.get("caption") or ""),
            "pid": int(w.get("pid") or 0),
            "at": [gx, gy],
            "size": [gw, gh],
            "mapped": not (minimized or hidden),
            "hidden": hidden,
            "minimized": minimized,
            "pinned": pinned,
            "fullscreen": bool(w.get("fullScreen")),
            "floating": True,
            "keepAbove": bool(w.get("keepAbove")),
            "focusHistoryID": focus_ids[idx],
            "workspace": {"id": ws_num, "name": str(ws_num)},
        })
    return clients


def clients() -> list[dict]:
    """Return normalized Hyprland-compatible client dicts from KWin."""
    return normalize_clients(query_desk())


def monitors() -> list[dict]:
    """Return normalized Hyprland-compatible monitor dicts from KWin."""
    return normalize_monitors(query_desk())


def active_window() -> dict | None:
    """Return the active normalized client dict, or None if none/shell."""
    raw = query_desk()
    active_id = str(raw.get("activeId") or "")
    if not active_id:
        return None
    return next((c for c in normalize_clients(raw) if c["address"] == active_id), None)


def docks() -> list[dict]:
    """Return visible KWin dock windows ({cls, caption, geo, output})."""
    return list(query_desk().get("docks") or ())


def stack(monitors_list: list[dict] | None = None, clients_list: list[dict] | None = None) -> list[dict]:
    """Visible windows on active desktops, ordered bottom to top."""
    if monitors_list is None or clients_list is None:
        raw = query_desk()
        monitors_list = normalize_monitors(raw)
        clients_list = normalize_clients(raw)
    visible = {m["activeWorkspace"]["name"] for m in monitors_list}
    shown = [c for c in clients_list if c.get("mapped", True) and not c.get("hidden")
             and c["workspace"]["name"] in visible]
    rank = lambda c: (bool(c.get("pinned")), bool(c.get("fullscreen")),  # noqa: E731
                      bool(c.get("keepAbove")), -c.get("focusHistoryID", 0))
    return sorted(shown, key=rank)


def _invalidate_cache() -> None:
    global _STACK_CACHE
    with _CACHE_LOCK:
        _STACK_CACHE = None


def cached_stack(max_age_s: float = 0.08) -> list[dict]:
    """Visible windows ordered bottom to top, cached briefly for high-rate frame masking."""
    global _STACK_CACHE
    now = time.monotonic()
    with _CACHE_LOCK:
        if _STACK_CACHE is not None and now - _STACK_CACHE[0] <= max_age_s:
            return _STACK_CACHE[1]
    reply = _check_reply_error(_run_script(_STACK_SCRIPT, wait_reply=True), "cached_stack")
    raw = json.loads(reply)
    ws_num = str(int((raw.get("desktop") or {}).get("number") or 1))
    stacked = stack([{"activeWorkspace": {"name": ws_num}}], normalize_clients(raw))
    with _CACHE_LOCK:
        _STACK_CACHE = (time.monotonic(), stacked)
    return stacked


def window_at(point: tuple[float, float] | None) -> dict | None:
    """Topmost window at `point` (logical px), or the active window when `point` is None.
    Do It's own windows (do-it-*) are excluded."""
    if point is None:
        return active_window()
    x, y = point
    raw = query_desk()
    stacked = stack(normalize_monitors(raw), normalize_clients(raw))
    return next(
        (c for c in reversed(stacked)
         if not c.get("class", "").startswith("do-it-")
         and c["at"][0] <= x < c["at"][0] + c["size"][0]
         and c["at"][1] <= y < c["at"][1] + c["size"][1]),
        None,
    )


def cursor_at() -> tuple[float, float]:
    """Real pointer position in screen logical pixels."""
    reply = _check_reply_error(_run_script(_CURSOR_SCRIPT, wait_reply=True), "cursor_at")
    cur = json.loads(reply)
    return float(cur[0]), float(cur[1])


def build_summary(raw: dict, binds: list[dict] | None = None, keys: bool = True) -> dict:
    """Build a Hyprland-compatible summary dict from raw KWin desk data and binds."""
    mons = normalize_monitors(raw)
    cls_list = normalize_clients(raw)
    shown = {m["activeWorkspace"]["name"] for m in mons}
    on_screen = ", ".join(f"workspace {m['activeWorkspace']['name']}" for m in mons)
    theirs = [c for c in cls_list if c.get("mapped", True) and not c.get("class", "").startswith("do-it-")]
    newest = max(theirs, key=lambda c: int(c.get("stableId", "0"), 16), default=None)
    windows = []
    for c in sorted(theirs, key=lambda c: c.get("focusHistoryID", 0)):
        title = c.get("title", "")
        title = title[:40] + "…" if len(title) > 40 else title
        tags = [tag for tag, on in (("focused", c.get("focusHistoryID") == 0), ("newest", c is newest),
                                    ("on screen", c["workspace"]["name"] in shown)) if on]
        where = f'{c.get("class", "")} "{title}" on {c["workspace"]["name"]}'
        windows.append(where + (f" ({', '.join(tags)})" if tags else ""))
    out: dict = {"on_screen": on_screen, "windows": windows}
    if keys:
        out["keys"] = []
        for b in binds or ():
            about = b.get("description", "")
            if b.get("mouse") or not b.get("key") or about.startswith("Move"):
                continue
            if any(w in about.lower() for w in ("workspace", "desktop", "window switcher", "walk through windows")):
                combo = "+".join([n for bit, n in MOD_NAMES if b["modmask"] & bit] + [b["key"].lower()])
                out["keys"].append(f"{combo}: {about}")
    return out


def summary(keys: bool = True) -> dict:
    """Where the windows are and (when `keys` is True) workspace/window-switcher binds."""
    raw = query_desk()
    binds: list[dict] = []
    if keys:
        try:
            binds = keybinds()
        except Exception:
            binds = []
    return build_summary(raw, binds, keys=keys)


def focus_window(address: str) -> bool:
    """Unminimize, switch desktop if needed, and activate the KWin window with `internalId == address`."""
    if not address:
        return False
    js = (
        f"const target = {json.dumps(str(address))};\n"
        "let found = false;\n"
        "try {\n"
        "  for (const w of workspace.stackingOrder) {\n"
        "    if (String(w.internalId) === target) {\n"
        "      w.minimized = false;\n"
        "      if (!w.onAllDesktops && w.desktops && w.desktops.length > 0 && "
        "!w.desktops.includes(workspace.currentDesktop)) {\n"
        "        workspace.currentDesktop = w.desktops[0];\n"
        "      }\n"
        "      if (typeof workspace.raiseWindow === 'function') workspace.raiseWindow(w);\n"
        "      workspace.activeWindow = w;\n"
        "      found = true;\n"
        "      break;\n"
        "    }\n"
        "  }\n"
        "  __reply(found ? 'true' : 'false');\n"
        "} catch (e) {\n"
        "  __reply(JSON.stringify({__error: String(e)}));\n"
        "}\n"
    )
    reply = _check_reply_error(_run_script(js, wait_reply=True), "focus_window")
    _invalidate_cache()
    return reply == "true"


def place_window(address_or_pid: str | int, x: float, y: float, w: float, h: float, *,
                 pin: bool = True, borderless: bool = True, keep_above: bool = True) -> bool:
    """Position and configure a KWin window matched by `internalId` or `pid`."""
    by_pid = isinstance(address_or_pid, int) and not isinstance(address_or_pid, bool)
    match_expr = (
        f"Number(w.pid) === {int(address_or_pid)} && !w.dock && !w.specialWindow"
        if by_pid
        else f"String(w.internalId) === {json.dumps(str(address_or_pid))}"
    )
    js = (
        f"const nx = {round(x)}, ny = {round(y)}, nw = {round(w)}, nh = {round(h)};\n"
        f"const pin = {'true' if pin else 'false'};\n"
        f"const borderless = {'true' if borderless else 'false'};\n"
        f"const keepAbove = {'true' if keep_above else 'false'};\n"
        "let found = false;\n"
        "try {\n"
        "  const order = workspace.stackingOrder;\n"
        "  for (let i = order.length - 1; i >= 0; i--) {\n"
        "    const w = order[i];\n"
        f"    if ({match_expr}) {{\n"
        "      w.onAllDesktops = pin;\n"
        "      w.keepAbove = keepAbove;\n"
        "      w.noBorder = borderless;\n"
        '      if (typeof Qt !== "undefined" && Qt.rect) {\n'
        "        w.frameGeometry = Qt.rect(nx, ny, nw, nh);\n"
        "      } else {\n"
        "        const g = w.frameGeometry;\n"
        "        g.x = nx; g.y = ny; g.width = nw; g.height = nh;\n"
        "        w.frameGeometry = g;\n"
        "      }\n"
        "      found = true;\n"
        "      break;\n"
        "    }\n"
        "  }\n"
        "  __reply(found ? 'true' : 'false');\n"
        "} catch (e) {\n"
        "  __reply(JSON.stringify({__error: String(e)}));\n"
        "}\n"
    )
    reply = _check_reply_error(_run_script(js, wait_reply=True), "place_window")
    _invalidate_cache()
    return reply == "true"


def switch_desktop(n: int) -> bool:
    """Switch KWin to 1-based virtual desktop `n`."""
    if n < 1:
        return False
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        from .dbus import call

        conn = open_dbus_connection("SESSION")
        try:
            kwin_obj = DBusAddress("/KWin", bus_name="org.kde.KWin", interface="org.kde.KWin")
            call(conn, new_method_call(kwin_obj, "setCurrentDesktop", "i", (int(n),)))
            _invalidate_cache()
            return True
        finally:
            conn.close()
    except Exception:
        return False


def decode_qt_key(code: int) -> tuple[int, str] | None:
    """Decode a Qt key+modifier bitmask into `(modmask, key_name)` matching
    `hyprland.MOD_NAMES` and `act.keys`, or None if unmapped."""
    if not isinstance(code, int) or isinstance(code, bool) or code <= 0:
        return None
    key = code & _QT_KEY_MASK
    if key == 0:
        return None
    modmask = sum(hbit for qbit, hbit in _QT_MODS if code & qbit)
    if key == 0x20:
        return modmask, "space"
    if 0x21 <= key <= 0x7E:
        return modmask, chr(key).lower()
    if name := _QT_SPECIAL_KEYS.get(key):
        return modmask, name
    return None


def parse_shortcut_infos(infos: list, component: str = "") -> list[dict]:
    """Parse `org.kde.kglobalaccel.Component.allShortcutInfos()` rows into normalized bind dicts."""
    binds: list[dict] = []
    for info in infos:
        unique_name, friendly_name, comp_unique = info[0], info[1], info[2]
        keys = info[6] if len(info) > 6 else ()
        desc = friendly_name or unique_name
        comp = comp_unique or component
        for code in keys or ():
            decoded = decode_qt_key(code)
            if decoded is None:
                continue
            modmask, key_name = decoded
            binds.append({
                "description": desc,
                "modmask": modmask,
                "key": key_name,
                "component": comp,
                "non_consuming": False,
                "mouse": False,
                "submap": "",
            })
    return binds


def keybinds() -> list[dict]:
    """Read global shortcuts from `org.kde.kglobalaccel` and normalize them."""
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import DBusErrorResponse

    from .dbus import call

    conn = open_dbus_connection("SESSION")
    try:
        accel = DBusAddress("/kglobalaccel", bus_name="org.kde.kglobalaccel", interface="org.kde.KGlobalAccel")
        (components,) = call(conn, new_method_call(accel, "allMainComponents"))
        binds: list[dict] = []
        for comp in components:
            comp_id = comp[0] if comp else ""
            if not comp_id:
                continue
            try:
                (comp_path,) = call(conn, new_method_call(accel, "getComponent", "s", (comp_id,)))
                comp_addr = DBusAddress(comp_path, bus_name="org.kde.kglobalaccel",
                                        interface="org.kde.kglobalaccel.Component")
                (infos,) = call(conn, new_method_call(comp_addr, "allShortcutInfos"))
            except DBusErrorResponse:
                continue
            binds.extend(parse_shortcut_infos(infos, component=comp_id))
        return binds
    finally:
        conn.close()


def parse_kxkbrc(text: str, index: int = 0) -> tuple[str, str, str]:
    """Parse KDE's kxkbrc INI text for `(layout, variant, options)` at layout `index`."""
    if not text.strip():
        return ("", "", "")
    cfg = configparser.RawConfigParser()
    cfg.optionxform = str  # preserve case of LayoutList / VariantList / Options
    cfg.read_string(text)
    if not cfg.has_section("Layout"):
        return ("", "", "")
    options = cfg.get("Layout", "Options", fallback="").strip()
    raw_layouts = cfg.get("Layout", "LayoutList", fallback="").strip()
    raw_variants = cfg.get("Layout", "VariantList", fallback="").strip()
    layouts = [x.strip() for x in raw_layouts.split(",")] if raw_layouts else []
    variants = [x.strip() for x in raw_variants.split(",")] if raw_variants else []
    idx = index if 0 <= index < len(layouts) else 0
    layout = layouts[idx] if idx < len(layouts) else ""
    variant = variants[idx] if idx < len(variants) else ""
    return (layout, variant, options)


def parse_keyboard_layout(layouts: list | None, index: int = 0, kxkbrc_text: str = "") -> tuple[str, str, str]:
    """Combine `org.kde.KeyboardLayouts.getLayoutsList` + `getLayout` with `kxkbrc` fallback."""
    rc_layout, rc_variant, options = parse_kxkbrc(kxkbrc_text, index=index)
    if layouts:
        idx = index if 0 <= index < len(layouts) else 0
        entry = layouts[idx]
        layout = (entry[0] or "").strip() if len(entry) > 0 else ""
        variant = (entry[1] or "").strip() if len(entry) > 1 else ""
        return (layout or rc_layout, variant or rc_variant, options)
    return (rc_layout, rc_variant, options)


def keyboard_layout() -> tuple[str, str, str]:
    """Read `(layout, variant, options)` from `org.kde.keyboard /Layouts`, falling back to kxkbrc."""
    layouts: list | None = None
    index = 0
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        from .dbus import call

        conn = open_dbus_connection("SESSION")
        try:
            kbd = DBusAddress("/Layouts", bus_name="org.kde.keyboard", interface="org.kde.KeyboardLayouts")
            (layouts,) = call(conn, new_method_call(kbd, "getLayoutsList"))
            (index,) = call(conn, new_method_call(kbd, "getLayout"))
        finally:
            conn.close()
    except Exception:
        layouts = None

    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    kxkbrc_path = Path(config_home) / "kxkbrc"
    try:
        kxkbrc_text = kxkbrc_path.read_text(encoding="utf-8")
    except OSError:
        kxkbrc_text = ""
    return parse_keyboard_layout(layouts, index=int(index), kxkbrc_text=kxkbrc_text)
