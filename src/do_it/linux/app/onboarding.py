"""The first run: three screens on one path, shown once and skippable. The mic first, because nothing else works
without it; then how to talk; then a first thing to say. Whatever way it ends, it is not shown again."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from . import theme  # noqa: E402
from .panel import EXAMPLES  # noqa: E402
from .preferences import TALK_START, TALK_STOP  # noqa: E402
from .state import APP_NAME, PANEL_CLASS  # noqa: E402
from .widgets import Level, motion_ms, named, set_window_class  # noqa: E402

PAGES = 3


def text(label: str, *classes: str, **props) -> Gtk.Label:
    out = Gtk.Label(label=label, wrap=True, xalign=0, **props)
    for name in classes:
        out.add_css_class(name)
    return out


class OnboardingWindow(Adw.Window):
    def __init__(self, app: "DoItApp") -> None:
        super().__init__(application=app, title=f"Welcome to {APP_NAME}", default_width=480, default_height=560)
        set_window_class(self, PANEL_CLASS)  # a protected app, like the panel: it never clicks its own windows
        theme.install(self.get_display())
        self.app = app
        self.page = 0
        self.level = Level(bars=15, width=150, height=64)
        self.try_mic = Gtk.Button(label="Try the mic", halign=Gtk.Align.CENTER)
        self.try_mic.add_css_class("ff-val")
        self.try_mic.connect("clicked", lambda _b: app.activate_action("talk-toggle", None))

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        self.stack.add_named(self._mic(), "0")
        self.stack.add_named(self._key(), "1")
        self.stack.add_named(self._first(), "2")

        self.dots = [Gtk.Box(valign=Gtk.Align.CENTER) for _ in range(PAGES)]
        for dot in self.dots:
            dot.add_css_class("ff-stepdot")
        self.count = text("", "ff-hint", hexpand=True)
        stepper = Gtk.Box(spacing=8)
        for dot in self.dots:
            stepper.append(dot)
        stepper.append(self.count)

        self.next = Gtk.Button()
        self.next.add_css_class("ff-cta")
        self.next.connect("clicked", self._next)
        self.skip = Gtk.Button(label="Skip")
        self.skip.add_css_class("ff-link")
        self.skip.connect("clicked", lambda _b: self.close())
        actions = Gtk.Box(spacing=8)
        actions.append(self.next)
        actions.append(self.skip)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=28, margin_bottom=24,
                       margin_start=28, margin_end=28)
        for child in (stepper, self.stack, actions):
            body.append(child)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(Adw.HeaderBar(show_title=False))
        self.set_content(view)
        self.set_default_widget(self.next)
        self.connect("close-request", self._closing)
        self._show(0)

    # ---- the three screens
    def _mic(self) -> Gtk.Widget:
        art = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER, halign=Gtk.Align.FILL)
        art.add_css_class("ff-ob-art")
        art.set_vexpand(False)
        art.append(Gtk.Box(vexpand=True))
        art.append(self.level)
        art.append(self.try_mic)
        art.append(Gtk.Box(vexpand=True))
        return self._screen(art, "It has to hear you first",
                            f"{APP_NAME} listens while you hold the talk key, or all the time if you turn on Always "
                            "listening in settings. Say something to see the bars move.")

    def _key(self) -> Gtk.Widget:
        from .. import desktop

        caps = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        for word in ("Hold", "Tap"):
            cap = Gtk.Label(label=word)
            cap.add_css_class("ff-kbd")
            caps.append(cap)
        art = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        art.add_css_class("ff-ob-art")
        art.set_vexpand(False)
        art.append(Gtk.Box(vexpand=True))
        art.append(caps)
        art.append(Gtk.Box(vexpand=True))
        desk = desktop()
        if desk == "kde":
            hint = ("In KDE Plasma (System Settings → Keyboard → Shortcuts → Add New → Command), "
                    "bind a key to run:")
            cmds = f"{TALK_START}\n{TALK_STOP}\ndo-it app --talk-toggle"
        elif desk == "hyprland":
            hint = "In Hyprland (hyprland.lua or hyprland.conf), bind a key on press and release:"
            cmds = f"{TALK_START}\n{TALK_STOP}"
        else:
            hint = ("Bind a key on press and release (Hyprland: hyprland.lua / hyprland.conf; "
                    "KDE Plasma: System Settings → Keyboard → Shortcuts → Add New → Command):")
            cmds = f"{TALK_START}\n{TALK_STOP}\ndo-it app --talk-toggle"
        commands = text(cmds, "ff-hint", selectable=True)
        commands.set_focusable(False)
        extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        extra.append(text("Hold the key to talk until you let go. Tap it to mute or unmute when the mic is open.",
                          "ff-ob-body"))
        extra.append(text(hint, "ff-hint"))
        extra.append(commands)
        return self._screen(art, "Pick a key to talk", None, extra)

    def _first(self) -> Gtk.Widget:
        art = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
        art.add_css_class("ff-ob-art")
        art.set_vexpand(False)
        self.examples: list[Gtk.Button] = []
        for i, (_kind, sentence) in enumerate(EXAMPLES[:3]):
            button = Gtk.Button(label=sentence, halign=Gtk.Align.START, margin_start=14, margin_end=14,
                                margin_top=14 if i == 0 else 0, margin_bottom=14 if i == 2 else 0)
            button.add_css_class("ff-try")
            if i == 0:
                button.add_css_class("first")
            button.get_child().set_xalign(0)
            button.connect("clicked", lambda _b, said=sentence: self._say(said))
            self.examples.append(button)
            art.append(button)
        return self._screen(art, "Say your first thing",
                            "Pick one to put it in the box, or say your own. You can change your mind while it works.")

    def _screen(self, art: Gtk.Widget, title: str, body: str | None, extra: Gtk.Widget | None = None) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.append(art)
        box.append(text(title, "ff-ob-title"))
        if body:
            box.append(text(body, "ff-ob-body"))
        if extra:
            box.append(extra)
        return box

    # ---- moving
    def _show(self, page: int) -> None:
        self.page = page
        self.stack.set_transition_duration(motion_ms(self, 200))
        self.stack.set_visible_child_name(str(page))
        for i, dot in enumerate(self.dots):
            if i == page:
                dot.add_css_class("on")
            else:
                dot.remove_css_class("on")
        self.count.set_label(f"{page + 1} of {PAGES}")
        last = page == PAGES - 1
        self.next.set_label("Open the panel" if last else "Next")
        named(self.next, self.next.get_label())
        self.skip.set_label("Not now" if last else "Skip")
        self.next.grab_focus()

    def _next(self, _button=None) -> None:
        if self.page == PAGES - 1:
            self.close()
        else:
            self._show(self.page + 1)

    def _say(self, sentence: str) -> None:
        """Put it in the panel's box, ready to send: a first request is the user's to send."""
        self.close()
        self.app.panel.fill(sentence)

    def set_level(self, level: float) -> None:
        self.level.set_level(level)

    def _closing(self, _window) -> bool:
        self.app.onboarded()
        self.app.panel.present()
        return False
