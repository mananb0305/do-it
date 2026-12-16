"""The panel: a chat where the work is a path. Each step is a stop on a dotted line that ends at the pointer; a
correction forks the path, with what was cut left beside it, struck. An entry and a mic under it."""
from __future__ import annotations

import logging
import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from . import theme  # noqa: E402
from .conversation import Conversation, Outcome, Redirect, Said, Status, Steps, Turn, You, status_of  # noqa: E402
from ...island.model import HIDDEN, Look  # noqa: E402
from .state import APP_NAME, CHECKS_OFF, MODES, PANEL_CLASS, STOP_ICON  # noqa: E402
from .widgets import Level, motion_ms, named, set_window_class  # noqa: E402

log = logging.getLogger(__name__)

# What to say, by what it does: one of each, the last one the one nobody thinks of. The first fills the entry in a test.
EXAMPLES = (("Do something", "Open the downloads folder"), ("Show me", "Circle the Wi-Fi icon on my screen"),
            ("Keep doing it", "Click Accept every time it shows up"), ("Change your mind", "No, open Chromium instead"))
MARIGOLD = "#ffc23d"
PATH_X, PATH_TEXT = 9, 30  # where the dots sit and where the words start, in the path
SHOWN_STEPS = 500  # a label of every step of a very long task costs megabytes of text layout, and nobody reads them
GUTTER = 16  # the icon column that every row of Do It's side starts with
GAP = 10
MIC, MIC_MUTED = "audio-input-microphone-symbolic", "microphone-disabled-symbolic"
# One colour for each meaning, wherever it shows: the state line and the row that says how a request ended.
TONES = ("accent", "dim-label", "success", "error", "warning")
STATUS_ICON = {"listening": ("media-record-symbolic", "accent"), "asking": ("dialog-question-symbolic", "accent"), "idle": ("media-record-symbolic", "dim-label"),
               "done": ("media-record-symbolic", "success"), "error": ("media-record-symbolic", "error"),
               "stopped": ("media-record-symbolic", "warning")}
OUTCOME_ICON = {"done": ("object-select-symbolic", "success"), "error": ("dialog-warning-symbolic", "error"),
                "stopped": (STOP_ICON, "warning")}
CSS = """
window { --dim-opacity: 72%; }
"""


def words(text: str, *classes: str) -> Gtk.Label:
    """A paragraph that wraps even a word with no break in it, and cannot be tabbed into."""
    right_to_left = Pango.find_base_dir(text, -1) == Pango.Direction.RTL  # GTK places a label by the window's direction, not the text's
    label = Gtk.Label(label=text, xalign=1 if right_to_left else 0, hexpand=True, wrap=True,
                      wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
    label.set_focusable(False)
    for name in classes:
        label.add_css_class(name)
    return label


def beside_gutter(child: Gtk.Widget, icon: tuple[str, str] | None = None) -> Gtk.Box:
    """A row on Do It's side: an icon (or nothing) in a fixed column, then the content, so every row's text lines up."""
    row = Gtk.Box(spacing=GAP)
    column = Gtk.Image(icon_name=icon[0] if icon else None, pixel_size=GUTTER, valign=Gtk.Align.START)
    column.set_size_request(GUTTER, GUTTER)
    if icon:
        column.add_css_class(icon[1])
    row.append(column)
    row.append(child)
    return row


class PathRail(Gtk.DrawingArea):
    """The dots and the dotted line beside a label of steps: one dot at the first line of each step, a marigold one
    with a ring for the step being taken now, hollow ones for steps that were cut. It only reads where the label put
    its lines, so it follows the wrapping and the font size without knowing either."""

    def __init__(self, label: Gtk.Label, cut: bool = False) -> None:
        super().__init__(can_target=False, hexpand=True, vexpand=True)
        self.label, self.cut, self.live = label, cut, False
        self.set_draw_func(self._draw)

    def _stops(self) -> list[float]:
        """The middle of the first line of each step, in this widget's own space."""
        layout = self.label.get_layout()
        _, oy = self.label.get_layout_offsets()
        stops, it = [], layout.get_iter()
        while True:
            line = it.get_line_readonly()
            if line.is_paragraph_start:
                _, logical = it.get_line_extents()
                stops.append(oy + (logical.y + logical.height / 2) / Pango.SCALE)
            if not it.next_line():
                return stops

    def _draw(self, _area, cr, width: int, height: int) -> None:
        stops = self._stops() if self.label.get_label() else []
        if not stops:
            return
        fg = self.get_color()
        x = PATH_X + 0.5
        cr.set_line_width(1.5)
        cr.set_dash([1.5, 4.0], 0)
        cr.set_line_cap(1)  # round, so the dashes are dots
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.30 if not self.cut else 0.18)
        cr.move_to(x, stops[0])
        cr.line_to(x, stops[-1])
        cr.stroke()
        cr.set_dash([], 0)
        for i, y in enumerate(stops):
            now = self.live and i == len(stops) - 1 and not self.cut
            if now:
                cr.set_source_rgba(1.0, 0.76, 0.24, 0.28)
                cr.arc(x, y, 6, 0, 2 * math.pi)
                cr.fill()
                cr.set_source_rgba(1.0, 0.76, 0.24, 1)
                cr.arc(x, y, 3.5, 0, 2 * math.pi)
                cr.fill()
            elif self.cut:
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.4)
                cr.set_line_width(1.2)
                cr.arc(x, y, 3, 0, 2 * math.pi)
                cr.stroke()
            else:
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.55)
                cr.arc(x, y, 3, 0, 2 * math.pi)
                cr.fill()


def struck(label: Gtk.Label) -> None:
    attrs = Pango.AttrList()
    attrs.insert(Pango.attr_strikethrough_new(True))
    label.set_attributes(attrs)


class StepsRow(Gtk.Box):
    """The steps between two things the app said, as a path behind one quiet line that opens it. All of them are one
    label, built only while they are open: a long task or a long day costs a list of strings, not a widget per step.
    When the user's words cut a batch short, what was cut stays below the path, struck and hollow."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.touched = False
        self.dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self.dot.add_css_class("ff-sum-dot")
        self.count = Gtk.Label(xalign=0)
        self.count.add_css_class("count")
        self.chevron = Gtk.Image(pixel_size=12)
        header = Gtk.Box(spacing=8)
        for child in (self.dot, self.count, self.chevron):
            header.append(child)
        self.opened = True
        self.toggle = Gtk.Button(child=header, halign=Gtk.Align.START)
        self.toggle.add_css_class("flat")
        self.toggle.add_css_class("ff-sum")
        self.toggle.connect("clicked", self._clicked)
        self.body = words("", "ff-path")
        self.body.set_margin_start(PATH_TEXT)
        self.cut_body = words("", "ff-path", "cut")
        self.cut_body.set_margin_start(PATH_TEXT)
        self.cut_body.set_margin_top(6)
        struck(self.cut_body)
        rail, cut_rail = PathRail(self.body), PathRail(self.cut_body, cut=True)
        self.rail = rail
        path = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for label, drawn in ((self.body, rail), (self.cut_body, cut_rail)):
            layer = Gtk.Overlay(child=label)
            layer.add_overlay(drawn)
            layer.set_visible(True)
            path.append(layer)
        self.cut_layer = path.get_last_child()
        self.cut_layer.set_visible(False)
        self.revealer = Gtk.Revealer(child=path, reveal_child=True,
                                     transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.append(self.toggle)
        self.append(self.revealer)
        self.steps: list[str] = []
        self.cut: list[str] = []
        self._building = False
        self._look()

    def set_lines(self, lines: list[str], cut: list[str] | None = None) -> None:
        self.steps, self.cut = lines, cut or []
        self.count.set_label("1 step" if len(lines) == 1 else f"{len(lines):,} steps")
        self.toggle.update_property([Gtk.AccessibleProperty.LABEL], [self.count.get_label()])
        self._build_soon()

    def rest(self) -> None:
        """Nothing is being taken here any more: the marigold dot goes out."""
        self.rail.live = False
        self.dot.set_visible(False)
        self.rail.queue_draw()

    def collapse(self) -> None:
        """The turn ended: tuck the steps away, unless the user already chose."""
        self.rest()
        if not self.touched and self.opened:
            self.opened = False
            self._look()

    def _clicked(self, _button: Gtk.Button) -> None:
        self.touched = True
        self.opened = not self.opened
        self._look()

    def _look(self) -> None:
        self.chevron.set_from_icon_name("pan-down-symbolic" if self.opened else "pan-end-symbolic")
        self.revealer.set_transition_duration(motion_ms(self, 150))
        self.revealer.set_reveal_child(self.opened)
        self.toggle.update_state([Gtk.AccessibleState.EXPANDED], [1 if self.opened else 0])
        if self.opened:
            self._build_soon()
        else:
            self.body.set_label("")
            self.cut_body.set_label("")

    def _build_soon(self) -> None:
        """Once per burst of steps, not once per step."""
        if self.opened and not self._building:
            self._building = True
            GLib.idle_add(self._build)

    def _build(self) -> bool:
        self._building = False
        if self.opened:
            recent = self.steps[-SHOWN_STEPS:]
            earlier = len(self.steps) - len(recent)
            self.body.set_label("\n".join(([f"{earlier:,} earlier steps are not shown"] if earlier else []) + recent))
            self.cut_body.set_label("\n".join(self.cut))
            self.cut_layer.set_visible(bool(self.cut))
            self.rail.live = self.dot.get_visible()
            self.rail.queue_draw()
            self.cut_layer.get_last_child().queue_draw()
        return GLib.SOURCE_REMOVE


class OutcomeRow(Gtk.Box):
    def __init__(self, outcome: Outcome, open_settings) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.append(words(outcome.text))
        if outcome.next_step:
            self.append(words(outcome.next_step, "caption", "dim-label"))
        if outcome.opens_settings:
            button = Gtk.Button(label="Open settings", halign=Gtk.Align.START, margin_top=6)
            button.connect("clicked", lambda _b: open_settings())
            self.append(button)


class TurnView(Gtk.Box):
    """One request and what came of it. sync() brings it up to date with the model, adding only what is new."""

    def __init__(self, open_settings, turn: Turn) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.open_settings = open_settings
        self.turn = turn
        self.rows: list[Gtk.Widget] = []
        self.has_outcome = False
        self.note: Gtk.Widget | None = None

    def sync(self, turn: Turn) -> None:
        for block in turn.blocks[len(self.rows):]:
            self.rows.append(self._row(block))
            self.append(self.rows[-1])
        steps = [(row, block) for row, block in zip(self.rows, turn.blocks) if isinstance(block, Steps)]
        for row, _ in steps[:-1]:
            row.rest()
        for i, (row, block) in enumerate(steps[-2:]):  # steps grow at the end of a turn; a cut changes the one before
            if i == len(steps[-2:]) - 1 or block.cut != row.cut:
                row.set_lines(block.lines, block.cut)
        if turn.outcome and not self.has_outcome:
            self.has_outcome = True
            self.append(beside_gutter(OutcomeRow(turn.outcome, self.open_settings), OUTCOME_ICON[turn.outcome.kind]))
        if turn.note and self.note is None:
            self.note = beside_gutter(words(turn.note, "caption", "dim-label"))
            self.append(self.note)
        if turn.ended:
            for row in self.rows:
                if isinstance(row, StepsRow):
                    row.collapse()

    def _row(self, block: You | Said | Steps | Redirect) -> Gtk.Widget:
        match block:
            case You(text, fix):
                bubble = Gtk.Box(halign=Gtk.Align.END)
                bubble.add_css_class("ff-you")
                if fix:
                    bubble.add_css_class("fix")
                bubble.append(words(text))
                return bubble
            case Said(text):
                bubble = Gtk.Box(halign=Gtk.Align.START)
                bubble.add_css_class("ff-said")
                bubble.append(words(text))
                return bubble
            case Redirect(after, cut):
                note = words(f"Redirected: {after} ran, {cut} cut. {APP_NAME} was told what ran.", "ff-note")
                return note
            case Steps():
                return StepsRow()


class Following:
    """Keeps the newest row in view, until the user scrolls up to read; then it leaves the view alone and says
    there is more below."""

    def __init__(self, scroll: Gtk.ScrolledWindow, changed) -> None:
        self.adjustment = scroll.get_vadjustment()
        self.following = True
        self.unseen = False
        self._upper = 0.0
        self._pending = False
        self._changed = changed
        self.adjustment.connect("value-changed", self._moved)
        self.adjustment.connect("changed", self._resized)

    def _at_bottom(self) -> bool:
        a = self.adjustment
        return a.get_value() >= a.get_upper() - a.get_page_size() - 2

    def _moved(self, _adjustment) -> None:
        self.following = self._at_bottom()
        if self.following:
            self.unseen = False
        self._changed()

    def _resized(self, _adjustment) -> None:
        grew = self.adjustment.get_upper() > self._upper
        self._upper = self.adjustment.get_upper()
        if self.following:
            self._later()
        elif grew:
            self.unseen = True
            self._changed()

    def _later(self) -> None:
        """Not while GTK is still laying out: a value set then is applied to the view a frame late."""
        if not self._pending:
            self._pending = True
            GLib.idle_add(self._arrive)

    def _arrive(self) -> bool:
        self._pending = False
        if self.following:
            self.to_bottom()
        return GLib.SOURCE_REMOVE

    def to_bottom(self) -> None:
        a = self.adjustment
        a.set_value(max(0.0, a.get_upper() - a.get_page_size()))

    def jump(self) -> None:
        self.following, self.unseen = True, False
        self.to_bottom()
        self._changed()


class PanelWindow(Adw.ApplicationWindow):
    def __init__(self, app: "DoItApp") -> None:
        super().__init__(application=app, title=APP_NAME, default_width=460, default_height=640)
        set_window_class(self, PANEL_CLASS)
        self.set_size_request(360, 360)
        self.app = app
        self.conversation = Conversation()
        self.views: list[TurnView] = []
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        theme.install(self.get_display())

        self.brain = Gtk.MenuButton(always_show_arrow=True, menu_model=self._brain_menu())
        self.brain.update_property([Gtk.AccessibleProperty.LABEL], ["Brain"])
        self.brain.set_tooltip_text("Which brain does the thinking")
        self.brain.add_css_class("ff-chip")
        settings = Gtk.Button(icon_name="emblem-system-symbolic", action_name="app.settings")
        named(settings, "Settings")
        header = Adw.HeaderBar()
        header.pack_start(self.brain)
        header.pack_end(settings)
        mark = Gtk.Box(valign=Gtk.Align.CENTER)
        mark.add_css_class("ff-mark")
        wordmark = Gtk.Label(label=APP_NAME)
        wordmark.add_css_class("ff-wm")
        title = Gtk.Box(spacing=8)
        title.append(mark)
        title.append(wordmark)
        header.set_title_widget(title)

        self.status = StatusBar(app)
        self.entry = Gtk.Entry(placeholder_text="Type a request", hexpand=True, has_frame=False)
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["Request"])
        self.entry.connect("activate", self._submit)
        self.mic = Gtk.Button(icon_name=MIC, valign=Gtk.Align.CENTER)
        self.mic.add_css_class("ff-mic")
        hold = Gtk.GestureClick()
        hold.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        hold.connect("pressed", self._mic_pressed)
        hold.connect("released", self._mic_released)
        hold.connect("cancel", self._mic_cancelled)
        self.mic.add_controller(hold)
        self.mic.connect("activate", self._mic_activated)  # the keyboard's way in
        self.level = Level(hidden=True)
        field = Gtk.Box(spacing=8)
        field.add_css_class("ff-input")
        field.append(self.entry)
        field.append(self.level)
        field.append(self.mic)
        entry_row = Gtk.Box(margin_top=8, margin_bottom=14, margin_start=16, margin_end=16)
        entry_row.append(field)
        field.set_hexpand(True)

        self.log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, margin_top=16, margin_bottom=16,
                           margin_start=16, margin_end=16)
        self.stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self.stack.add_named(self._empty(), "empty")
        self.stack.add_named(self.log, "log")
        clamp = Adw.Clamp(maximum_size=720, tightening_threshold=560, child=self.stack)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp)
        self.follow = Following(self.scroll, self._follow_changed)
        self.latest = Gtk.Button(child=Adw.ButtonContent(icon_name="go-down-symbolic", label="Latest"),
                                 halign=Gtk.Align.CENTER, valign=Gtk.Align.END, margin_bottom=12)
        self.latest.add_css_class("pill")
        self.latest.connect("clicked", lambda _b: self.follow.jump())
        self.latest_revealer = Gtk.Revealer(child=self.latest, halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
                                            transition_type=Gtk.RevealerTransitionType.CROSSFADE)
        overlay = Gtk.Overlay(child=self.scroll, vexpand=True)
        overlay.add_overlay(self.latest_revealer)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for child in (self.status, Gtk.Separator(), overlay, entry_row):
            body.append(child)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        self.set_content(view)
        self.set_focus(self.entry)
        self.connect("close-request", lambda w: w.set_visible(False) or True)  # the tray keeps the app alive
        self.show_mode(app.settings.mode)
        self.show(HIDDEN)

    # ---- what the app tells it
    def record(self, kind: str, text: str) -> None:
        turn = self.conversation.record(kind, text)
        if turn is None:
            return
        if not self.views or self.views[-1].turn is not turn:
            view = TurnView(lambda: self.app.open_settings(key=True), turn)
            self.views.append(view)
            self.log.append(view)
            self.stack.set_visible_child_name("log")
            while len(self.views) > len(self.conversation.turns):
                self.log.remove(self.views.pop(0))
        self.views[-1].sync(turn)

    def show(self, look: Look) -> None:
        status = status_of(look, self.conversation, self.app.always_listening)
        self.status.show(status)
        self.status.checks.set_visible(look.checks_off)
        self.status.phone.set_label(look.phone)
        self.status.phone.set_visible(bool(look.phone))
        self._show_mic(look.level is not None)
        self.level.set_active(look.level is not None)

    def set_level(self, level: float) -> None:
        """The voice's level while the mic is open."""
        self.level.set_level(level)

    def show_mode(self, mode: str) -> None:
        self.brain.set_label(MODES[mode])
        self.brain_action.set_state(GLib.Variant.new_string(mode))

    # ---- parts
    def _brain_menu(self) -> Gio.Menu:
        self.brain_action = Gio.SimpleAction.new_stateful("brain", GLib.VariantType.new("s"),
                                                          GLib.Variant.new_string(self.app.settings.mode))
        self.brain_action.connect("activate", lambda _a, value: self.app.set_mode(value.get_string()))
        actions = Gio.SimpleActionGroup()
        actions.add_action(self.brain_action)
        self.insert_action_group("panel", actions)
        menu = Gio.Menu()
        for mode, title in MODES.items():
            menu.append(title, f"panel.brain::{mode}")
        return menu

    def _empty(self) -> Gtk.Widget:
        """What to say, taught by example: one line for each kind of thing it can do, in the user's own words."""
        examples = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        examples.add_css_class("ff-eglist")
        for kind, text in EXAMPLES:
            row = Adw.ActionRow(title=kind, subtitle=text, activatable=True)
            row.add_css_class("ff-eg")
            row.set_title_lines(0)
            row.set_subtitle_lines(0)
            row.sentence = text
            row.connect("activated", lambda r: self.fill(r.sentence))
            examples.append(row)
        title = Gtk.Label(label="What should I do?", wrap=True, xalign=0)
        title.add_css_class("ff-empty-title")
        hint = Gtk.Label(label="Type a request, or use the mic and say it.", wrap=True, xalign=0)
        hint.add_css_class("ff-empty-sub")
        try_one = Gtk.Label(label="Try one of these", xalign=0)
        try_one.add_css_class("ff-section")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, margin_top=24,
                      margin_bottom=24, margin_start=20, margin_end=20)
        box.append(title)
        box.append(hint)
        spacer = Gtk.Box(margin_top=14)
        for child in (spacer, try_one, examples):
            box.append(child)
        return box

    def fill(self, text: str) -> None:
        self.entry.set_text(text)
        self.entry.grab_focus()
        self.entry.set_position(-1)

    def _submit(self, entry: Gtk.Entry) -> None:
        text = entry.get_text()
        entry.set_text("")
        self.app.submit(text)

    def _mic_pressed(self, *_) -> None:
        """Push to talk: hold to talk. With the mic always open it is a switch instead, and a click does only that."""
        if not self.app.always_listening:
            self.app.activate_action("talk-start", None)

    def _mic_released(self, *_) -> None:
        if self.app.always_listening:
            self.app.toggle_mic()
        else:
            self.app.activate_action("talk-stop", None)

    def _mic_cancelled(self, *_) -> None:
        if not self.app.always_listening:
            self.app.activate_action("talk-stop", None)

    def _mic_activated(self, _button: Gtk.Button) -> None:
        if self.app.always_listening:
            self.app.toggle_mic()
        else:
            self.app.activate_action("talk-toggle", None)

    def _show_mic(self, on: bool) -> None:
        always = self.app.always_listening
        if always:
            icon, name = (MIC, "Mute the mic") if on else (MIC_MUTED, "Unmute the mic")
        else:
            icon, name = MIC, "Hold to talk"
        self.mic.set_icon_name(icon)
        named(self.mic, name)
        if on:
            self.mic.add_css_class("suggested-action")
            self.mic.add_css_class("on")
        else:
            self.mic.remove_css_class("suggested-action")
            self.mic.remove_css_class("on")
        self.mic.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                                 ["Press Enter to switch it, or hold the mouse button."] if not always else [""])

    def _follow_changed(self) -> None:
        self.latest_revealer.set_transition_duration(motion_ms(self, 150))
        self.latest_revealer.set_reveal_child(not self.follow.following and self.follow.unseen)

    @property
    def stop_shown(self) -> bool:
        return self.status.stop_revealer.get_reveal_child()


class StatusBar(Gtk.Box):
    """One line of words for the state, with Stop beside it only while there is something to stop."""

    def __init__(self, app: "DoItApp") -> None:
        super().__init__(spacing=12, margin_bottom=10)
        self.add_css_class("ff-status")
        self.icon = Gtk.Image(pixel_size=GUTTER, valign=Gtk.Align.CENTER)
        self.spinner = Adw.Spinner(valign=Gtk.Align.CENTER)
        self.spinner.set_size_request(GUTTER, GUTTER)
        mark = Gtk.Stack()
        mark.add_named(self.icon, "icon")
        mark.add_named(self.spinner, "spinner")
        self.mark = mark
        self.word = Gtk.Label(xalign=0)
        self.word.add_css_class("heading")
        self.detail = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        for name in ("caption", "dim-label"):
            self.detail.add_css_class(name)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        text.append(self.word)
        text.append(self.detail)
        self.checks = Gtk.Label(label=CHECKS_OFF, visible=False, valign=Gtk.Align.CENTER)
        self.checks.add_css_class("ff-checks")
        stop = Gtk.Button(label="Stop", action_name="app.stop", valign=Gtk.Align.CENTER)
        stop.add_css_class("ff-stopbtn")
        self.stop = stop
        self.stop_revealer = Gtk.Revealer(child=stop, transition_type=Gtk.RevealerTransitionType.CROSSFADE)
        self.phone = Gtk.Label(visible=False, valign=Gtk.Align.CENTER)
        self.phone.add_css_class("dim-label")
        for child in (mark, text, self.phone, self.checks, self.stop_revealer):
            self.append(child)

    def show(self, status: Status) -> None:
        self.word.set_label(status.word)
        self.detail.set_label(status.detail)
        self.detail.set_visible(bool(status.detail))
        if status.kind == "working":
            self.mark.set_visible_child_name("spinner")
        else:
            icon, tone = STATUS_ICON[status.kind]
            self.icon.set_from_icon_name(icon)
            for name in TONES:
                self.icon.remove_css_class(name)
            self.icon.add_css_class(tone)
            self.mark.set_visible_child_name("icon")
        self.stop_revealer.set_transition_duration(motion_ms(self, 150))
        self.stop_revealer.set_reveal_child(status.stoppable)
