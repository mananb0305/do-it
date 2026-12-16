"""The tray icon: a StatusNotifierItem with a dbusmenu menu, served with jeepney.

Bars and panels that show tray icons (quickshell, waybar, KDE, GNOME with the
AppIndicator extension) look for org.kde.StatusNotifierWatcher on the session
bus. We register an item with it, answer its property reads and menu calls on
a thread of our own, and tell the app what the user chose through on_action.
Nothing here touches GTK, so on_action runs on the tray thread.
"""
from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from queue import Queue
from typing import Callable

from .state import APP_NAME

log = logging.getLogger(__name__)

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_IFACE = "org.kde.StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
ICON = "audio-input-microphone"

# (id, label, app action). Item ids start at 1; 0 is the menu's root.
MENU = (
    (1, "Show panel", "toggle-panel"),
    (2, "Talk", "talk-toggle"),
    (3, "Stop", "stop"),
    (4, "Settings", "settings"),
    (5, None, None),  # separator
    (6, "Quit", "quit"),
)

# Types as in KDE's reference org.kde.StatusNotifierItem.xml.
INTROSPECT = {
    ITEM_PATH: f"""<node>
<interface name="{ITEM_IFACE}">
<property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
<property name="WindowId" type="i" access="read"/><property name="IconName" type="s" access="read"/>
<property name="IconThemePath" type="s" access="read"/>
<property name="IconPixmap" type="a(iiay)" access="read"/><property name="OverlayIconName" type="s" access="read"/>
<property name="OverlayIconPixmap" type="a(iiay)" access="read"/><property name="AttentionIconName" type="s" access="read"/>
<property name="AttentionIconPixmap" type="a(iiay)" access="read"/><property name="AttentionMovieName" type="s" access="read"/>
<property name="ToolTip" type="(sa(iiay)ss)" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
<property name="Menu" type="o" access="read"/>
<method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
<signal name="NewTitle"/><signal name="NewIcon"/><signal name="NewAttentionIcon"/><signal name="NewOverlayIcon"/>
<signal name="NewToolTip"/><signal name="NewStatus"><arg type="s"/></signal>
</interface></node>""",
    MENU_PATH: f"""<node>
<interface name="{MENU_IFACE}">
<property name="Version" type="u" access="read"/><property name="TextDirection" type="s" access="read"/>
<property name="Status" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
<method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
<arg type="u" direction="out"/><arg type="(ia{{sv}}av)" direction="out"/></method>
<method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/>
<arg type="a(ia{{sv}})" direction="out"/></method>
<method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
<method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/>
<arg type="u" direction="in"/></method>
<method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
<method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
<method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/>
<arg type="ai" direction="out"/></method>
<signal name="ItemsPropertiesUpdated"><arg type="a(ia{{sv}})"/><arg type="a(ias)"/></signal>
<signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
<signal name="ItemActivationRequested"><arg type="i"/><arg type="u"/></signal>
</interface></node>""",
}


@contextmanager
def session_router():
    from jeepney.io.threading import open_dbus_router

    with open_dbus_router("SESSION") as router:
        yield router


class Tray:
    """The app's StatusNotifierItem. `connect` gives a jeepney router and exists so tests can fake the bus."""

    def __init__(self, on_action: Callable[[str], None], icon: str = ICON, connect=session_router):
        self.on_action = on_action
        self.icon = icon
        self.status = "Idle"
        self._connect = connect
        self._router = None
        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._inbox: Queue = Queue(maxsize=64)
        self._thread: threading.Thread | None = None
        self.registered = threading.Event()  # set once a watcher has accepted the item

    # ---- what we publish
    def item_properties(self) -> dict[str, tuple[str, object]]:
        return {
            "Category": ("s", "ApplicationStatus"), "Id": ("s", "do-it"), "Title": ("s", APP_NAME),
            "Status": ("s", "Active"), "WindowId": ("i", 0), "IconName": ("s", self.icon), "IconThemePath": ("s", ""),
            "IconPixmap": ("a(iiay)", []), "OverlayIconName": ("s", ""), "OverlayIconPixmap": ("a(iiay)", []),
            "AttentionIconName": ("s", ""), "AttentionIconPixmap": ("a(iiay)", []), "AttentionMovieName": ("s", ""),
            "ToolTip": ("(sa(iiay)ss)", (self.icon, [], APP_NAME, self.status)),
            "ItemIsMenu": ("b", False), "Menu": ("o", MENU_PATH),
        }

    def menu_properties(self) -> dict[str, tuple[str, object]]:
        return {"Version": ("u", 3), "TextDirection": ("s", "ltr"), "Status": ("s", "normal"),
                "IconThemePath": ("as", [])}

    @staticmethod
    def entry_properties(entry) -> dict[str, tuple[str, object]]:
        _, label, _ = entry
        if label is None:
            return {"type": ("s", "separator")}
        return {"label": ("s", label), "enabled": ("b", True), "visible": ("b", True)}

    def layout(self, parent: int, depth: int, names) -> tuple:
        """(id, properties, children) for the dbusmenu tree: a root with the entries below it."""
        def pick(props):
            return {k: v for k, v in props.items() if not names or k in names}

        if parent != 0:
            entry = next((e for e in MENU if e[0] == parent), None)
            return (parent, pick(self.entry_properties(entry)) if entry else {}, [])
        children = [] if depth == 0 else [("(ia{sv}av)", (e[0], pick(self.entry_properties(e)), [])) for e in MENU]
        return (0, pick({"children-display": ("s", "submenu")}), children)

    # ---- the app tells us
    def set_status(self, status: str) -> None:
        """Show `status` in the tooltip."""
        if status == self.status:
            return
        self.status = status
        self._signal(ITEM_PATH, ITEM_IFACE, "NewToolTip")

    def _signal(self, path: str, iface: str, name: str, signature: str | None = None, body: tuple = ()) -> None:
        from jeepney import DBusAddress, new_signal

        router = self._router
        if router is None:
            return
        try:
            router.send(new_signal(DBusAddress(path, interface=iface), name, signature, body))
        except Exception:
            log.debug("could not send %s", name, exc_info=True)

    # ---- the bus asks
    def handle(self, msg):
        """The reply to one incoming method call (or None when it needs none)."""
        from jeepney import HeaderFields, MessageFlag, new_error, new_method_return

        fields = msg.header.fields
        path, iface, member = (fields.get(k, "") for k in
                               (HeaderFields.path, HeaderFields.interface, HeaderFields.member))
        if path not in (ITEM_PATH, MENU_PATH):
            result = ("error", "org.freedesktop.DBus.Error.UnknownObject")
        else:
            result = self._method(path, iface, member, msg.body)
        if msg.header.flags & MessageFlag.no_reply_expected:
            return None
        if result[0] == "error":
            return new_error(msg, result[1], "s", (f"{iface}.{member} is not available",))
        return new_method_return(msg, result[1], result[2])

    def _method(self, path: str, iface: str, member: str, body: tuple):
        ok = lambda sig="", out=(): ("ok", sig, out)  # noqa: E731
        props = self.item_properties() if path == ITEM_PATH else self.menu_properties()
        if iface == "org.freedesktop.DBus.Introspectable" and member == "Introspect":
            return ok("s", (INTROSPECT[path],))
        if iface == PROPS_IFACE:
            if member == "Get" and body[1] in props:
                return ok("v", (props[body[1]],))
            if member == "GetAll":
                return ok("a{sv}", (props,))
            return ("error", "org.freedesktop.DBus.Error.PropertyReadOnly" if member == "Set"
                    else "org.freedesktop.DBus.Error.UnknownProperty")
        if iface == ITEM_IFACE and path == ITEM_PATH:
            if member == "Activate":
                self._act("toggle-panel")
                return ok()
            if member in ("ContextMenu", "SecondaryActivate", "Scroll"):
                return ok()  # the host draws the menu itself from the Menu property
        if iface == MENU_IFACE and path == MENU_PATH:
            return self._menu_method(member, body, ok)
        return ("error", "org.freedesktop.DBus.Error.UnknownMethod")

    def _menu_method(self, member: str, body: tuple, ok):
        if member == "GetLayout":
            return ok("u(ia{sv}av)", (1, self.layout(*body)))
        if member == "GetGroupProperties":
            ids, names = body
            return ok("a(ia{sv})", ([(e[0], {k: v for k, v in self.entry_properties(e).items() if not names or k in names})
                                     for e in MENU if not ids or e[0] in ids],))
        if member == "GetProperty":
            entry = next((e for e in MENU if e[0] == body[0]), None)
            value = self.entry_properties(entry).get(body[1]) if entry else None
            return ok("v", (value,)) if value else ("error", "org.freedesktop.DBus.Error.InvalidArgs")
        if member == "Event":
            self._event(*body[:2])
            return ok()
        if member == "EventGroup":
            for item_id, event, _, _ in body[0]:
                self._event(item_id, event)
            return ok("ai", ([],))
        if member == "AboutToShow":
            return ok("b", (False,))
        if member == "AboutToShowGroup":
            return ok("aiai", ([], []))
        return ("error", "org.freedesktop.DBus.Error.UnknownMethod")

    def _event(self, item_id: int, event: str) -> None:
        entry = next((e for e in MENU if e[0] == item_id), None)
        if event == "clicked" and entry and entry[2]:
            self._act(entry[2])

    def _act(self, action: str) -> None:
        try:
            self.on_action(action)
        except Exception:
            log.exception("tray action %s failed", action)

    # ---- the thread
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="do-it-tray", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Leave the bus (the host drops the icon when our name goes away)."""
        self._inbox.put(None)
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self) -> None:
        try:
            with self._connect() as router:
                self._router = router
                self._serve(router)
        except Exception:
            log.warning("tray unavailable: no session bus or no tray host", exc_info=True)
        finally:
            self._router = None

    def _serve(self, router) -> None:
        from jeepney import MatchRule, MessageType
        from jeepney.bus_messages import message_bus

        from ..dbus import call

        owner = MatchRule(type="signal", interface="org.freedesktop.DBus", member="NameOwnerChanged",
                          path="/org/freedesktop/DBus")
        owner.add_arg_condition(0, WATCHER)
        with router.filter(MatchRule(type="method_call"), queue=self._inbox), router.filter(owner, queue=self._inbox):
            call(router, message_bus.AddMatch(owner))
            call(router, message_bus.RequestName(self.name))
            self._register(router)
            while (msg := self._inbox.get()) is not None:
                if msg.header.message_type is MessageType.signal:
                    if msg.body[2]:  # the watcher (re)started, for instance with a bar restart
                        self._register(router)
                elif (reply := self.handle(msg)) is not None:
                    router.send(reply)

    def _register(self, router) -> None:
        from jeepney import DBusAddress, new_method_call

        from ..dbus import call

        watcher = DBusAddress("/StatusNotifierWatcher", bus_name=WATCHER, interface=WATCHER)
        try:
            call(router, new_method_call(watcher, "RegisterStatusNotifierItem", "s", (self.name,)))
            self.registered.set()
        except Exception:
            log.info("no tray host yet; waiting for %s", WATCHER)
