"""Settings: what the user is deciding, in the order they decide it, what it may do without asking first. Changes apply as they are made; the API key
row is write-only."""
from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ...config import Config, load_config  # noqa: E402
from ...safety.user_rules import MAX_CHARS  # noqa: E402
from .engines import LOCAL_MODELS, speech_engine  # noqa: E402
from .speech import NO_PLAYER, SPEAK_ABOUT, has_player, problem, vendor_for  # noqa: E402
from . import theme  # noqa: E402
from .state import APP_NAME, CONSEQUENCES, LANGUAGES, MODES, PANEL_CLASS  # noqa: E402
from .widgets import set_window_class  # noqa: E402

log = logging.getLogger(__name__)

TALK_START, TALK_STOP = "do-it app --talk-start", "do-it app --talk-stop"
SERVICES = (("sarvam", "Sarvam key", "Speech in Indian languages"), ("deepgram", "Deepgram key", "Fast live speech"))


RULES_ABOUT = (f"What {APP_NAME} must never do, in your own words, like \u201cNever open my WhatsApp\u201d or \u201cDon't open "
               "any .env file\u201d. It obeys them every time, from its next step. Under each is how it understood it.")
RULE_PROMPT = "Add a rule"


KEYS_ABOUT = ("The Gemini key you add here is saved on this computer and never shown again. The Sarvam and Deepgram "
              f"keys are read from the environment when {APP_NAME} starts.")


def state_label(is_set: bool) -> Gtk.Label:
    label = Gtk.Label(label="Set" if is_set else "Not set", valign=Gtk.Align.CENTER)
    label.add_css_class("dim-label")
    return label


def set_state(label: Gtk.Label, is_set: bool) -> None:
    label.set_label("Set" if is_set else "Not set")


class SettingsWindow(Adw.PreferencesWindow):
    def __init__(self, app: "DoItApp", cfg: Config | None = None) -> None:
        super().__init__(application=app, title=f"{APP_NAME} settings", default_width=560, default_height=720,
                         search_enabled=False)
        set_window_class(self, PANEL_CLASS)
        theme.install(self.get_display())
        self.add_css_class("ff-prefs")
        self.app = app
        self.cfg = cfg or load_config()
        s = app.settings

        self.listen = Adw.SwitchRow(title="Always listening", active=s.live_listen,
                                    subtitle=f"Keep the mic open so you can speak any time, even while {APP_NAME} "
                                              "works. Tap the talk key to mute.")
        self.listen.connect("notify::active", lambda row, _: self._change(live_listen=row.get_active()))
        self.wake = Adw.SwitchRow(title="Wake word", active=s.wake_word,
                                  subtitle=f"Only act when I start with \u201c{APP_NAME}\u201d")
        self.wake.connect("notify::active", lambda row, _: self._change(wake_word=row.get_active()))
        self.speak = Adw.SwitchRow(title="Speak answers", active=s.speak_answers, subtitle=SPEAK_ABOUT)
        self.speak.connect("notify::active", lambda row, _: app.set_speak(row.get_active()))
        self.sounds = Adw.SwitchRow(title="Sounds", active=s.sounds,
                                    subtitle="A soft sound when it starts listening, hears you, finishes or stops")
        self.sounds.connect("notify::active", lambda row, _: app.set_sounds(row.get_active()))
        self.language = Adw.ComboRow(title="Language", subtitle=f"What you speak to {APP_NAME}",
                                     model=Gtk.StringList.new(list(LANGUAGES.values())))
        self.language.set_selected(list(LANGUAGES).index(s.speech_language))
        self.language.connect("notify::selected", lambda row, _: self._change(
            speech_language=list(LANGUAGES)[row.get_selected()]))
        self.engine = Adw.ActionRow(title="Speech engine")
        self.local_models = list(LOCAL_MODELS) + ([s.speech_model] if s.speech_model not in LOCAL_MODELS else [])
        self.local = Adw.ComboRow(title="Local model", model=Gtk.StringList.new(self.local_models))
        self.local.set_selected(self.local_models.index(s.speech_model))
        self.local.connect("notify::selected", lambda row, _: self._change(
            speech_model=self.local_models[row.get_selected()]))
        listening = Adw.PreferencesGroup(title="Listening")
        for row in (self.listen, self.wake, self.speak, self.sounds, self.language, self.engine, self.local):
            listening.add(row)

        self.mode = Adw.ComboRow(title="Brain", model=Gtk.StringList.new(list(MODES.values())))
        self.mode.set_selected(list(MODES).index(s.mode))
        self.mode.connect("notify::selected", lambda row, _: app.set_mode(list(MODES)[row.get_selected()]))
        self.model_entry = Gtk.Entry(text=s.claude_model, placeholder_text="Default", width_chars=14,
                                     valign=Gtk.Align.CENTER)
        self.model_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Claude model"])
        self.model_entry.connect("activate", self._model_committed)
        leave = Gtk.EventControllerFocus()
        leave.connect("leave", lambda _c: self._model_committed(self.model_entry))
        self.model_entry.add_controller(leave)
        self.model = Adw.ActionRow(title="Claude model", subtitle="Leave it empty to use Claude Code's default")
        self.model.add_suffix(self.model_entry)
        self.model.set_activatable_widget(self.model_entry)
        thinking = Adw.PreferencesGroup(title="Thinking", description="Claude uses your Claude Code login. Gemini Live "
                                                                     "talks back and needs a Gemini API key.")
        for row in (self.mode, self.model):
            thinking.add(row)

        self.name_entry = Gtk.Entry(text=s.name, placeholder_text="Your name", width_chars=14, valign=Gtk.Align.CENTER)
        self.name_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Your name"])
        self.name_entry.connect("activate", self._name_committed)
        leave_name = Gtk.EventControllerFocus()
        leave_name.connect("leave", lambda _c: self._name_committed(self.name_entry))
        self.name_entry.add_controller(leave_name)
        self.your_name = Adw.ActionRow(title="Your name", subtitle="Messages are signed with it")
        self.your_name.add_suffix(self.name_entry)
        self.your_name.set_activatable_widget(self.name_entry)
        you = Adw.PreferencesGroup(title="You")
        you.add(self.your_name)

        self.risk = Adw.ComboRow(title="Risky acts", use_subtitle=True,
                                         model=Gtk.StringList.new(list(CONSEQUENCES.values())))
        effective = s.consequences or self.cfg.consequences
        self.risk.set_selected(list(CONSEQUENCES).index(effective) if effective in CONSEQUENCES else 0)
        self.risk.connect("notify::selected", lambda row, _: app.set_consequences(
            list(CONSEQUENCES)[row.get_selected()]))
        self.checks = Adw.SwitchRow(title="Checks", active=not app.checks_off,
                                    subtitle=f"Off: no questions and no second look. For testing. Resets when {APP_NAME} "
                                              "restarts.")
        self.checks.connect("notify::active", lambda row, _: self._checks_changed(row.get_active()))
        self.risk.set_sensitive(not app.checks_off)
        careful = Adw.PreferencesGroup(title="Before it acts", description=f"What {APP_NAME} does when an act would send, "
                                                                          "delete, pay or post. Do it when I ask sends or posts only when "
                                                                          "your own words say to; the rest still asks. "
                                                                          "A change applies at once.")
        careful.add(self.checks)
        careful.add(self.risk)

        self.yours = Adw.PreferencesGroup(title="Your rules", description=RULES_ABOUT)
        self.rule_entry = Adw.EntryRow(title=RULE_PROMPT, show_apply_button=True)
        self.rule_entry.set_max_length(MAX_CHARS)
        self.rule_entry.connect("apply", self._rule_added)
        self.rule_entry.connect("entry-activated", self._rule_added)
        self.rule_rows: list[Adw.ActionRow] = []
        self._show_rules()

        self.phone = Adw.SwitchRow(title="Phone", active=s.phone,
                                   subtitle=f"{APP_NAME} may see and use your Android phone, plugged in by USB with USB "
                                            "debugging on or over Wi-Fi with Wireless debugging, from its next start. Banking, payments and passwords stay off limits.")
        self.phone.connect("notify::active", lambda row, _: self._change(phone=row.get_active()))
        devices = Adw.PreferencesGroup(title="Phone")
        devices.add(self.phone)

        self.key_add = Gtk.Button(valign=Gtk.Align.CENTER)
        self.key_remove = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER)
        self.key_row = Adw.ActionRow(title="Gemini API key")
        for widget in (self.key_add, self.key_remove):
            self.key_row.add_suffix(widget)  # the state is the subtitle: beside the title it would crowd it at 360
        self.key_add.connect("clicked", lambda _b: self.ask_for_key())
        self.key_remove.connect("clicked", lambda _b: self._change(gemini_api_key=""))
        # Dots, and no eye to uncover them: the key is typed once and nothing shows it again.
        self.key_entry = Adw.EntryRow(title="Paste the key", show_apply_button=True, visible=False)
        Gtk.Editable.get_delegate(self.key_entry).set_visibility(False)
        self.key_entry.connect("apply", self._key_applied)
        keys = Adw.PreferencesGroup(title="Keys", description=KEYS_ABOUT)
        keys.add(self.key_row)
        keys.add(self.key_entry)
        self.services: dict[str, Gtk.Label] = {}
        for vendor, title, use in SERVICES:
            env = self.cfg.key_envs[vendor][0]
            row = Adw.ActionRow(title=title, subtitle=f"{use}. Read from {env} when {APP_NAME} starts.")
            self.services[vendor] = state_label(False)
            row.add_suffix(self.services[vendor])
            keys.add(row)

        shortcuts = Adw.PreferencesGroup(title="Shortcuts")
        talk = Adw.ActionRow(title="Talk", subtitle=f"Bind a key to run <tt>{TALK_START}</tt> when it goes down and "
                                                     f"<tt>{TALK_STOP}</tt> when it comes up.",
                             subtitle_selectable=True)
        stop = Adw.ActionRow(title="Stop", subtitle="Press Esc twice")
        for row in (talk, stop):
            shortcuts.add(row)

        page = Adw.PreferencesPage()
        for group in (careful, self.yours, listening, thinking, you, devices, keys, shortcuts):  # what it may do comes first
            page.add(group)
        self.add(page)
        self._refresh()

        self.connect("close-request", self._closing)

    def _show_rules(self) -> None:
        """A row per rule, with how it was understood under it, then the place to add one."""
        for row in [*self.rule_rows, *([self.rule_entry] if self.rule_entry.get_parent() else [])]:
            self.yours.remove(row)
        rules, understood = self.app.settings.rules, self.app.understood().rules
        self.rule_rows = []
        for i, (saved, rule) in enumerate(zip(rules, understood)):
            row = Adw.ActionRow(title=saved["text"], use_markup=False, title_lines=0, subtitle_lines=0,
                                subtitle=rule.caption if saved["on"] else f"Off. {rule.caption}")
            row.add_css_class("ff-rule")
            switch = Gtk.Switch(active=saved["on"], valign=Gtk.Align.CENTER)
            switch.update_property([Gtk.AccessibleProperty.LABEL], [f"Use this rule: {saved['text']}"])
            switch.connect("notify::active", lambda sw, _, i=i: self._rule_switched(i, sw.get_active()))
            delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Delete this rule")
            delete.add_css_class("flat")
            delete.update_property([Gtk.AccessibleProperty.LABEL], [f"Delete this rule: {saved['text']}"])
            delete.connect("clicked", lambda _b, i=i: self._rule_deleted(i))
            row.add_suffix(switch)
            row.add_suffix(delete)
            self.yours.add(row)
            self.rule_rows.append(row)
        self.yours.add(self.rule_entry)

    def _rules_changed(self, rules: list[dict]) -> None:
        self.app.set_rules(rules)
        self._show_rules()

    def _rule_added(self, row: Adw.EntryRow) -> None:
        text = " ".join(row.get_text().split())[:MAX_CHARS]
        row.set_text("")
        if text:
            self._rules_changed([*self.app.settings.rules, {"text": text, "on": True}])

    def _rule_switched(self, i: int, on: bool) -> None:
        rules = [dict(r) for r in self.app.settings.rules]
        if i < len(rules) and rules[i]["on"] != on:
            rules[i]["on"] = on
            self._rules_changed(rules)

    def _rule_deleted(self, i: int) -> None:
        self._rules_changed([r for n, r in enumerate(self.app.settings.rules) if n != i])

    def show_mode(self, mode: str) -> None:
        self.mode.set_selected(list(MODES).index(mode))
        self._refresh()

    def _checks_changed(self, on: bool) -> None:
        self.app.set_checks_off(not on)
        self.risk.set_sensitive(on)  # with checks off nothing is asked, so there is nothing to choose

    def _change(self, **values) -> None:
        self.app.change(**values)
        self._refresh()

    def _refresh(self) -> None:
        """What depends on more than one setting: the engine in use, and which rows apply to it."""
        s = self.app.settings
        engine = speech_engine(s.mode, s.speech_language, s.speech_model, s.live_listen,
                               lambda vendor: bool(self.cfg.api_key_source(vendor)))
        self.engine.set_subtitle(GLib.markup_escape_text(f"{engine.name}. {engine.why}"))
        self.language.set_visible(s.mode == "claude")
        self.local.set_visible(engine.local)
        self.model.set_visible(s.mode == "claude")
        self.speak.set_visible(s.mode == "claude")
        self.sounds.set_visible(s.mode == "claude")
        self.wake.set_visible(s.mode == "claude" and s.live_listen)
        why = problem(s.speech_language, bool(self.cfg.api_key_source(vendor_for(s.speech_language))))
        why = why or ("" if has_player() else NO_PLAYER)
        self.speak.set_subtitle(f"{SPEAK_ABOUT}. {why}" if why else SPEAK_ABOUT)
        env = self.cfg.api_key_source("gemini")
        self.key_row.set_subtitle("Set" if s.gemini_api_key else
                                  f"Set. Read from {env} when {APP_NAME} starts." if env else "Not set")
        self.key_add.set_label("Replace" if s.gemini_api_key else "Add")
        self.key_remove.set_visible(bool(s.gemini_api_key))
        for vendor, label in self.services.items():
            set_state(label, bool(self.cfg.api_key_source(vendor)))

    def _model_committed(self, entry: Gtk.Entry) -> None:
        text = entry.get_text().strip()
        if text != self.app.settings.claude_model:
            self._change(claude_model=text)

    def _name_committed(self, entry: Gtk.Entry) -> None:
        text = entry.get_text().strip()
        if text != self.app.settings.name:
            self._change(name=text)

    def ask_for_key(self) -> None:
        """Show the place to paste a key, with the cursor in it."""
        self.key_entry.set_visible(True)
        self.key_entry.grab_focus()

    def _key_applied(self, row: Adw.EntryRow) -> None:
        key = row.get_text().strip()
        self._put_key_away()
        if key:
            self._change(gemini_api_key=key)

    def _put_key_away(self) -> None:
        self.key_entry.set_text("")  # nothing shows the key again, and a half-typed one is not kept
        self.key_entry.set_visible(False)

    def _closing(self, window: Adw.PreferencesWindow) -> bool:
        self._put_key_away()
        window.set_visible(False)
        return True  # the tray keeps the app alive
