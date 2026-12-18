"""The panel, settings and the island, each on its own Broadway display: nothing opens on the real one."""
import textwrap


import pytest
from test_ink_gtk import LAYER_SHELL, _users_gtk_css, broadway, needs_gtk  # noqa: F401
from do_it.linux.app.state import APP_NAME

_RESULTS: dict[str, dict] = {}


def once(broadway, script):
    """A script's result, run on Broadway the first time a test asks and shared with the ones that follow: each
    one starts a display and an app, which takes seconds."""
    if script not in _RESULTS:
        _RESULTS[script] = broadway(script)
    return _RESULTS[script]


PAINTED = "* { background: linear-gradient(red, red); box-shadow: inset 0 0 0 999px blue; border: 9px solid lime; " \
          "outline: 9px solid lime; outline-offset: -9px; padding: 9px; margin: 9px; min-height: 40px; color: red; }"

APP = LAYER_SHELL + textwrap.dedent("""
    import json, sys, time
    from pathlib import Path
    from types import SimpleNamespace
    import cairo
    from gi.repository import GLib, Gtk
    from do_it.linux.app import ui

    class Quiet:  # the brains and the mic, with nothing in them: no task runs and no mic opens
        name, busy, continuous = "claude", False, True

        def __getattr__(self, name):
            return lambda *a, **k: None

    def backends(settings, on_event, on_audio, ink):
        quiet = Quiet()
        return SimpleNamespace(runner=lambda mode: quiet, voice=lambda mode: quiet, speaker=quiet, say=quiet.say, speaking=lambda: False, close=lambda: None,
                               consequences=lambda value: None, answer=lambda *a: None,
                               interrupt=lambda cause: None)

    ui.layer_shell = LayerShell
    app = ui.DoItApp(backends=backends, make_tray=None, path=Path(sys.argv[1]) / "app.json")
    out = {}

    def pump(seconds=0.3):
        end = time.monotonic() + seconds
        ctx = GLib.MainContext.default()
        while time.monotonic() < end:
            while ctx.iteration(False):
                pass
            time.sleep(0.005)

    def rgba_at(widget, x, y):
        paintable = Gtk.WidgetPaintable.new(widget)
        widget.queue_draw()
        pump(0.3)
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, paintable.get_intrinsic_width(), paintable.get_intrinsic_height())
        node = snapshot.to_node()
        px = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
        cr = cairo.Context(px)
        cr.translate(-x, -y)
        node.draw(cr)
        px.flush()
        b = bytes(px.get_data())
        return [b[2], b[1], b[0], b[3]]
""")

PREFIX = textwrap.dedent("""
    def wait(cond, seconds=8.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not cond():
            pump(0.05)
        return cond()

    def walk(widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from walk(child)
            child = child.get_next_sibling()

    def texts(widget):
        found = []
        for w in walk(widget):
            for getter in ("get_label", "get_title", "get_subtitle", "get_text", "get_tooltip_text"):
                value = getattr(w, getter, lambda: None)()
                if isinstance(value, str):
                    found.append(value)
        return found

    def event_loop(go):
        def guarded():
            try:
                go()
            except Exception:
                import traceback
                traceback.print_exc()
            app.quit()
            return False

        app.connect("activate", lambda a: GLib.timeout_add(300, guarded))
        app.run([])
        print(json.dumps(out))

    from do_it import news
    from do_it.island import IslandModel, look as look_of, reduce as fold_in

    def show(*items):
        # What the panel and the tray are handed for these news, folded from nothing: no island timing involved.
        m = IslandModel()
        for n in items:
            m = fold_in(m, n, 0.0)
        app.looked(look_of(m, 0.0))

    def tell(*items):
        # News through the app's own inbox, to the real island.
        for n in items:
            app.tell(n)
        app._drain()
        pump(0.3)

    def island():
        # What the island shows: its face, its words, and whether it offers Stop.
        face = app.island._view.new if app.island._view else None
        words = [w.get_label() for w in walk(face) if isinstance(w, Gtk.Label)] if face else []
        return [app.island.look.face.value, words, bool(face and face.stop_button)]
""")

ISLAND_SPEAKING = APP + PREFIX + textwrap.dedent("""
    def go():
        playing = [True]
        app.backends()
        app._backends.speaking = lambda: playing[0]
        app.press = ui.Press()
        tell()
        out["listening"] = island()
        tell(news.Speaking(True))
        out["speaking"] = island()
        playing[0] = False
        pump(1.0)
        out["after"] = island()

    event_loop(go)
""")


@needs_gtk
def test_broadway_the_island_says_speaking_with_how_to_quiet_it_and_goes_back(broadway):
    r = once(broadway, ISLAND_SPEAKING)
    assert r["speaking"] == ["speaking", ["Speaking", "Esc twice or Stop to quiet it"], True]
    assert r["after"] == r["listening"] == ["listening", ["Listening"], False], "a quiet Listening, no words yet"


ISLAND_STOPPED = APP + PREFIX + textwrap.dedent("""
    from do_it.island.model import STOP_HOLD_S

    def go():
        tell(news.Requested("search"), news.Planned(("Clicked Search",)))
        out["working"] = island()
        app.halt(ui.Cause(ui.Interrupt.STOP, ui.Source.STOP_BUTTON))
        tell(news.Halted(True, "the Stop button"))  # what Authority tells, through Host
        out["stopped"] = island()
        tell(news.Idle())
        out["idle within the hold"] = island()[0]
        pump(STOP_HOLD_S + 0.3)
        out["settled"] = island()[0]

    event_loop(go)
""")


@needs_gtk
def test_broadway_after_a_stop_the_island_says_stopped_for_a_moment_then_hides_not_its_old_working_words(broadway):
    r = once(broadway, ISLAND_STOPPED)
    assert r["working"] == ["acting", ["Clicking Search", "", "1/1"], True]
    assert r["stopped"] == ["stopped", ["Stopped", "Nothing is held down"], False], "the island says so for a moment"
    assert r["idle within the hold"] == "stopped"
    assert r["settled"] == "hidden"

PANEL = APP + PREFIX + textwrap.dedent("""
    def go():
        panel = app.panel
        out["first page"] = panel.stack.get_visible_child_name()
        shown = {}
        for status, items in (("Thinking", (news.Requested("x"),)),
                              ("Acting", (news.Requested("x"), news.Planned(("Clicked Search",)))),
                              ("Listening", (news.Requested("", steering=True),)),
                              ("Done", (news.Requested("x"), news.Finished("ok"))),
                              ("Error", (news.Requested("x"), news.Failed("boom"))), ("Idle", ())):
            show(*items)
            shown[status] = [panel.stop_shown, panel.status.word.get_label()]
        out["stop"] = shown

        app.record("you", "Open downloads")
        app.record("step", "Opened Files")
        app.record("step", "Went to Downloads")
        app.record("done", "Opened Downloads.")
        out["after the first request"] = [panel.stack.get_visible_child_name(), len(panel.views),
                                          [type(r).__name__ for r in panel.views[0].rows], panel.views[0].has_outcome]
        out["steps"] = [panel.views[0].rows[1].count.get_label(), panel.views[0].rows[1].revealer.get_reveal_child()]
        app.record("note", "Could not read this answer aloud: Deepgram did not answer within 10 s")
        app.record("note", "Could not read this answer aloud: again")
        out["note"] = sorted({t for t in texts(panel.views[0]) if "aloud" in t})

        # worst-case text goes in without trouble and without widening the window
        for text in ("x" * 300, "डाउनलोड फ़ोल्डर खोलो", "ડાઉનલોડ્સ ફોલ્ડર ખોલો", ""):
            app.record("you", text)
            app.record("say", text)
            app.record("done", text)
        out["narrowest"] = panel.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
    
    event_loop(go)
""")


@needs_gtk
def test_broadway_the_panel_shows_stop_only_while_there_is_something_to_stop(broadway):
    r = once(broadway, PANEL)
    assert r["first page"] == "empty"
    assert r["stop"] == {"Thinking": [True, "Thinking"], "Acting": [True, "Working"], "Listening": [True, "Listening"],
                         "Done": [False, "Done"], "Error": [False, "Something went wrong"], "Idle": [False, "Ready"]}


@needs_gtk
def test_broadway_a_note_about_speech_shows_once_under_the_answer(broadway):
    r = once(broadway, PANEL)
    assert r["note"] == ["Could not read this answer aloud: Deepgram did not answer within 10 s"]


@needs_gtk
def test_broadway_a_step_lands_under_its_request_and_the_list_of_steps_folds_when_the_task_ends(broadway):
    r = once(broadway, PANEL)
    assert r["after the first request"] == ["log", 1, ["Box", "StepsRow"], True]
    assert r["steps"] == ["2 steps", False], "folded: the turn ended"


@needs_gtk
def test_broadway_the_panel_takes_any_text_and_is_never_wider_than_the_smallest_window(broadway):
    assert once(broadway, PANEL)["narrowest"] <= 360


FOLLOW = APP + PREFIX + textwrap.dedent("""
    def turn(i):
        app.record("you", f"Request {i}")
        app.record("step", "Opened Files")
        app.record("done", f"Done {i}.")

    def go():
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)  # a fold in progress changes the height
        panel = app.panel
        adj = panel.follow.adjustment
        for i in range(20):
            turn(i)
        at_bottom = lambda: adj.get_upper() > adj.get_page_size() and adj.get_value() >= adj.get_upper() - adj.get_page_size() - 1
        out["follows"] = wait(at_bottom)
        out["no button while following"] = panel.latest_revealer.get_reveal_child()

        adj.set_value(0)  # the user scrolls up to read
        upper = adj.get_upper()
        turn(99)
        wait(lambda: adj.get_upper() > upper)
        pump(1.5)
        out["stayed"] = adj.get_value()
        out["offers the way back"] = panel.latest_revealer.get_reveal_child()

        panel.follow.jump()
        out["jumped"] = adj.get_value() >= adj.get_upper() - adj.get_page_size() - 1
        out["button gone"] = panel.latest_revealer.get_reveal_child()
        turn(100)
        out["follows again"] = wait(lambda: adj.get_value() >= adj.get_upper() - adj.get_page_size() - 1 and
                                    adj.get_upper() > upper + 100)
    
    event_loop(go)
""")


@needs_gtk
def test_broadway_the_log_follows_new_rows_but_does_not_jump_when_scrolled_up(broadway):
    r = once(broadway, FOLLOW)
    assert r["follows"] and r["no button while following"] is False
    assert r["stayed"] == 0 and r["offers the way back"] is True
    assert r["jumped"] and r["button gone"] is False and r["follows again"]


CONTROLS = APP + PREFIX + textwrap.dedent("""
    def go():
        panel = app.panel
        sent = []
        app.submit = lambda text, started=None: sent.append(text)
        activated, toggled = [], []
        app.activate_action = lambda name, param=None: activated.append(name)
        app.toggle_mic = lambda: toggled.append(1)
        labels = []  # what a screen reader is told, by the widgets that say it
        real = Gtk.Button.update_property

        def spy(self, props, values):
            if Gtk.AccessibleProperty.LABEL in props:
                labels.append((self, values[props.index(Gtk.AccessibleProperty.LABEL)]))
            return real(self, props, values)

        Gtk.Button.update_property = spy

        examples = [r for r in walk(panel.stack.get_child_by_name("empty")) if type(r).__name__ == "ActionRow"]
        out["examples"] = len(examples)
        examples[0].emit("activated")
        out["filled"] = [panel.entry.get_text(), list(sent)]
        panel.entry.emit("activate")
        out["sent"] = [list(sent), panel.entry.get_text()]

        app.settings.live_listen = False
        activated.clear()
        panel.mic.emit("activate")
        panel._mic_pressed()
        panel._mic_released()
        out["push to talk"] = list(activated)
        app.settings.live_listen = True
        activated.clear()
        panel.mic.emit("activate")
        panel._mic_pressed()
        panel._mic_released()
        panel._mic_cancelled()
        out["always listening"] = [list(activated), len(toggled)]

        names = {}
        for on in (False, True):
            for always in (False, True):
                app.settings.live_listen = always
                app.press = ui.Press() if on else None
                labels.clear()
                show(*((news.Voice(True),) if on else ()))
                names[f"{'always' if always else 'push'}, {'on' if on else 'off'}"] = [
                    panel.mic.get_tooltip_text(), panel.mic.get_icon_name(),
                    panel.mic.has_css_class("suggested-action"),
                    [text for widget, text in labels if widget is panel.mic][-1:]]
        out["mic"] = names
        out["placeholder"] = [panel.entry.get_placeholder_text(), [l.get_label() for l in
                              walk(panel.stack.get_child_by_name("empty")) if isinstance(l, Gtk.Label)]]

        out["brain label"] = panel.brain.get_label()
        panel.brain_action.activate(GLib.Variant.new_string("live"))
        out["brain after"] = [app.settings.mode, panel.brain.get_label(), panel.brain_action.get_state().get_string()]

        icon_only = [w for w in walk(panel) if isinstance(w, (Gtk.Button, Gtk.MenuButton)) and w.get_icon_name()]
        out["icon buttons"] = [[w.get_icon_name(), w.get_tooltip_text(), w.get_parent().__class__.__name__,
                                w.get_parent().get_parent().__class__.__name__] for w in icon_only]
        app.record("you", "Open downloads")
        app.record("say", "On it.")
        app.record("step", "Opened Files")
        app.record("error", "Claude Code is not installed. Install it and log in, then try again.")
        out["tab stops that are labels"] = [w.get_focusable() for w in walk(panel) if isinstance(w, Gtk.Label)
                                            and w.get_selectable()]
        steps = panel.views[0].rows[2]
        labels.clear()
        steps.set_lines(["Opened Files", "Went to Downloads"])
        out["steps toggle name"] = [text for widget, text in labels if widget is steps.toggle]

        def tone(widget):
            return [c for c in ("accent", "dim-label", "success", "error", "warning") if widget.has_css_class(c)]

        def mark(view):
            return tone(view.get_last_child().get_first_child())

        app.press = None
        show(news.Requested("x"), news.Failed("boom"))
        error = [tone(panel.status.icon), mark(panel.views[-1])]
        app.record("you", "Again")
        app.record("status", "Stopped")
        show()
        out["tones"] = {"error": error, "stopped": [tone(panel.status.icon), mark(panel.views[-1])]}

        opened = []
        app.open_settings = lambda key=False: opened.append(key)
        app.record("you", "Talk to Gemini")
        app.record("error", "Live mode needs a Gemini API key. Add one in settings, then start again.")
        button = next(b for b in walk(panel.views[-1]) if isinstance(b, Gtk.Button) and b.get_label() == "Open settings")
        button.emit("clicked")
        out["open settings"] = opened
    
    event_loop(go)
""")


@needs_gtk
def test_broadway_an_example_fills_the_entry_without_sending_and_enter_sends(broadway):
    r = once(broadway, CONTROLS)
    assert r["examples"] == 4
    assert r["filled"] == ["Open the downloads folder", []]
    assert r["sent"] == [["Open the downloads folder"], ""]


@needs_gtk
def test_broadway_the_mic_says_whether_it_is_on_or_muted_and_the_keyboard_can_toggle_it(broadway):
    r = once(broadway, CONTROLS)
    assert r["mic"]["push, off"][0] == "Hold to talk" and not r["mic"]["push, off"][2]
    assert r["mic"]["push, on"][2], "a held mic is lit"
    assert r["mic"]["always, on"][:2] == ["Mute the mic", "audio-input-microphone-symbolic"]
    assert r["mic"]["always, off"][:2] == ["Unmute the mic", "microphone-disabled-symbolic"]
    assert r["push to talk"] == ["talk-toggle", "talk-start", "talk-stop"]
    assert r["always listening"] == [[], 2], "a click or the keyboard mutes and unmutes; the talk key is not involved"
    assert [r["mic"][k][3] for k in r["mic"]] == [[r["mic"][k][0]] for k in r["mic"]], \
        "a screen reader is told what the tooltip says"


@needs_gtk
def test_broadway_every_icon_only_button_has_a_name_and_the_log_is_not_a_run_of_tab_stops(broadway):
    r = once(broadway, CONTROLS)
    ours = [b for b in r["icon buttons"] if b[2] != "AdwBackButton"]  # libadwaita's own, shown only in a navigation view
    assert len(ours) == 2 and all(b[1] for b in ours), ours
    assert len(r["tab stops that are labels"]) >= 4 and not any(r["tab stops that are labels"])
    assert r["steps toggle name"] == ["2 steps"], "the steps toggle says how many, to a screen reader"


@needs_gtk
def test_broadway_the_heading_and_the_entry_say_different_things(broadway):
    placeholder, labels = once(broadway, CONTROLS)["placeholder"]
    assert placeholder and placeholder not in labels


@needs_gtk
def test_broadway_an_error_and_a_stop_are_one_colour_in_the_state_and_in_the_row(broadway):
    tones = once(broadway, CONTROLS)["tones"]
    assert tones["error"] == [["error"], ["error"]] and tones["stopped"] == [["warning"], ["warning"]]


@needs_gtk
def test_broadway_open_settings_for_a_missing_key_asks_for_the_key(broadway):
    assert once(broadway, CONTROLS)["open settings"] == [True]


@needs_gtk
def test_broadway_the_brain_can_be_switched_from_the_header(broadway):
    r = once(broadway, CONTROLS)
    assert r["brain label"] == "Claude"
    assert r["brain after"] == ["live", "Gemini Live", "live"]


MOTION = APP + PREFIX + textwrap.dedent("""
    def go():
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        app.record("you", "x")
        app.record("step", "a")
        app.record("done", "ok")
        show(news.Requested("x"))
        steps = app.panel.views[0].rows[1]
        out["durations"] = [steps.revealer.get_transition_duration(),
                            app.panel.status.stop_revealer.get_transition_duration()]
        Gtk.Settings.get_default().set_property("gtk-enable-animations", True)
        show()
        show(news.Requested("x"))
        out["with motion"] = app.panel.status.stop_revealer.get_transition_duration()
    
    event_loop(go)
""")


@needs_gtk
def test_broadway_nothing_moves_when_the_desktop_asks_for_no_animations(broadway):
    r = once(broadway, MOTION)
    assert r["durations"] == [0, 0] and 0 < r["with motion"] <= 200


SETTINGS = APP + PREFIX + textwrap.dedent("""
    import os
    import shutil
    from gi.repository import Pango
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        os.environ.pop(name, None)
    real_which = shutil.which
    with_player = lambda tool, *a, **k: f"/usr/bin/{tool}" if tool in ("pw-play", "pacat") else real_which(tool, *a, **k)
    shutil.which = with_player  # as on a desktop, whatever this machine has: a CI runner has no audio player
    SECRET = "AIza-secret-key-0123456789"  # gitleaks:allow (fake key)

    def go():
        app.on_settings()
        win = app.prefs
        pump(0.5)
        out["window titles"] = [app.panel.get_title(), win.get_title()]
        out["groups"] = [g.get_title() for g in walk(win) if type(g).__name__ == "PreferencesGroup" and g.get_title()]
        rows = [w for w in walk(win) if type(w).__name__ in ("ActionRow", "ComboRow", "SwitchRow",
                                                              "PasswordEntryRow") and w.get_mapped()]
        out["titles"] = [r.get_title() for r in rows]
        out["engine"] = win.engine.get_subtitle()
        out["local row"] = win.local.get_visible()
        out["wake while not always listening"] = win.wake.get_visible()
        out["speak row"] = [win.speak.get_title(), win.speak.get_subtitle(), win.speak.get_active(),
                            win.speak.get_visible()]
        win.speak.set_active(True)
        pump(0.2)
        out["speak on"] = [app.settings.speak_answers, json.loads((Path(sys.argv[1]) / "app.json").read_text())["speak_answers"]]

        out["key at first"] = [win.key_row.get_subtitle(), win.key_add.get_label(), win.key_remove.get_visible(),
                               win.key_entry.get_visible()]
        out["key entry"] = [type(win.key_entry).__name__, Gtk.Editable.get_delegate(win.key_entry).get_visibility()]
        keys = next(g for g in walk(win) if type(g).__name__ == "PreferencesGroup" and g.get_title() == "Keys")
        out["keys text"] = keys.get_description()
        win.ask_for_key()
        pump(0.2)
        out["asked"] = [win.key_entry.get_visible(), win.get_focus() is not None and
                        win.get_focus().is_ancestor(win.key_entry)]
        win.key_entry.set_text(SECRET)
        win.key_entry.emit("apply")
        pump(0.3)
        out["saved"] = app.settings.gemini_api_key == SECRET
        out["row after"] = [win.key_entry.get_text(), win.key_entry.get_visible()]
        out["key state"] = win.key_row.get_subtitle()
        out["key buttons after"] = [win.key_add.get_label(), win.key_remove.get_visible()]
        out["anywhere"] = any(SECRET in t for t in texts(win)) or any(SECRET in t for t in texts(app.panel))
        out["on disk private"] = (Path(sys.argv[1]) / "app.json").stat().st_mode & 0o777
        win.key_remove.emit("clicked")
        pump(0.2)
        out["removed"] = [app.settings.gemini_api_key, win.key_row.get_subtitle(), win.key_remove.get_visible()]

        win.ask_for_key()
        win.key_entry.set_text("typed but never applied")
        win.close()
        pump(0.2)
        win.present()
        pump(0.2)
        out["half typed key after closing"] = [win.key_entry.get_text(), win.key_entry.get_visible(), app.settings.gemini_api_key]

        app.settings.speech_model = "my&model<b>"
        win._refresh()
        ok, _attrs, plain, _accel = Pango.parse_markup(win.engine.get_subtitle(), -1, "\\x01")
        out["engine text"] = [ok, plain]
        app.settings.speech_model = "base.en"
        win._refresh()

        app.set_mode("live")
        pump(0.2)
        out["live"] = [win.language.get_visible(), win.local.get_visible(), win.model.get_visible(),
                       win.engine.get_subtitle()]
        out["speak in live"] = win.speak.get_visible()
        app.set_mode("claude")
        win.listen.set_active(True)
        win.language.set_selected(list(ui.LANGUAGES).index("hi-IN"))
        pump(0.2)
        out["hindi"] = [win.local.get_visible(), win.engine.get_subtitle()]
        out["wake row"] = [win.wake.get_mapped(), win.wake.get_title(), win.wake.get_subtitle(), win.wake.get_active()]
        out["titles always listening"] = [w.get_title() for w in walk(win) if type(w).__name__ in (
            "ActionRow", "ComboRow", "SwitchRow", "PasswordEntryRow") and w.get_mapped()]
        win.wake.set_active(True)
        pump(0.2)
        out["wake on"] = [app.settings.wake_word, json.loads((Path(sys.argv[1]) / "app.json").read_text())["wake_word"]]
        out["speak hindi"] = [win.speak.get_visible(), win.speak.get_subtitle()]
        os.environ["SARVAM_API_KEY"] = "not-a-key"
        win._refresh()
        out["speak hindi keyed"] = win.speak.get_subtitle()
        shutil.which = lambda tool, *a, **k: None if tool in ("pw-play", "pacat") else real_which(tool, *a, **k)
        win._refresh()
        out["speak no player"] = win.speak.get_subtitle()
        shutil.which = with_player
        os.environ.pop("SARVAM_API_KEY")

        out["name row"] = [win.your_name.get_title(), win.your_name.get_subtitle(), win.name_entry.get_text()]
        win.name_entry.set_text("  Aesha ")
        win.name_entry.emit("activate")
        pump(0.2)
        out["name saved"] = [app.settings.name, json.loads((Path(sys.argv[1]) / "app.json").read_text())["name"]]
        from types import SimpleNamespace
        told = []
        app._backends = SimpleNamespace(consequences=told.append, close=lambda: told.append("closed"))
        careful = next(g for g in walk(win) if type(g).__name__ == "PreferencesGroup" and g.get_title() == "Before it acts")
        out["risk row"] = [win.risk.get_title(), win.risk.get_subtitle(), win.risk.get_selected(),
                           [win.risk.get_model().get_string(i) for i in range(win.risk.get_model().get_n_items())],
                           careful.get_description()]
        win.risk.set_selected(1)
        pump(0.2)
        out["risk chosen"] = [app.settings.consequences, list(told), app._backends is not None]
        win.risk.set_selected(0)
        out["risk back"] = [app.settings.consequences, list(told)]

        told_rules = []
        app._backends = SimpleNamespace(rules=told_rules.append, close=lambda: None)
        app.known = []
        yours = next(g for g in walk(win) if type(g).__name__ == "PreferencesGroup" and g.get_title() == "Your rules")
        out["rules group"] = [yours.get_description(), win.rule_entry.get_title(), win.rule_rows]
        for text in ("Never open my WhatsApp", "  do not open any env file from any notepad or anything ",
                     "don't open too many tabs", "   "):
            win.rule_entry.set_text(text)
            win.rule_entry.emit("apply")
            pump(0.1)
        out["rule rows"] = [[r.get_title(), r.get_subtitle()] for r in win.rule_rows]
        out["rule entry after"] = win.rule_entry.get_text()
        out["rules saved"] = json.loads((Path(sys.argv[1]) / "app.json").read_text())["rules"]
        out["rules told"] = [[r.text for r in u.rules if r.blocks] for u in told_rules]
        next(w for w in walk(win.rule_rows[0]) if isinstance(w, Gtk.Switch)).set_active(False)
        pump(0.1)
        out["rule off"] = [win.rule_rows[0].get_subtitle(), app.settings.rules[0]["on"],
                           [r.text for r in told_rules[-1].rules if r.blocks]]
        next(w for w in walk(win.rule_rows[2]) if isinstance(w, Gtk.Button)
             and w.get_icon_name() == "user-trash-symbolic").emit("clicked")
        pump(0.1)
        out["rules after delete"] = [[r.get_title() for r in win.rule_rows], len(told_rules),
                                     [r["text"] for r in json.loads((Path(sys.argv[1]) / "app.json").read_text())["rules"]]]

        win.set_default_size(360, 700)
        pump(0.6)
        out["ellipsized at 360"] = [l.get_label() for l in walk(win) if isinstance(l, Gtk.Label) and l.get_mapped()
                                    and l.get_layout().is_ellipsized()]

        shortcuts = [s for c in win.observe_controllers() if isinstance(c, Gtk.ShortcutController) for s in c]
        out["escape"] = [i for i, s in enumerate(shortcuts) if s.get_trigger().to_string() == "Escape"]
        out["escape actions"] = [type(shortcuts[i].get_action()).__name__ for i in out["escape"]]
        out["closed"] = []
        for i in out["escape"]:
            win.set_visible(True)
            shortcuts[i].get_action().activate(0, win, None)
            out["closed"].append(not win.get_visible())
    
    event_loop(go)
""")


@needs_gtk
def test_broadway_the_windows_are_titled_do_it(broadway):
    r = once(broadway, SETTINGS)
    assert r["window titles"] == [APP_NAME, f"{APP_NAME} settings"]


@needs_gtk
def test_broadway_settings_are_grouped_by_decision_with_short_titles(broadway):
    r = once(broadway, SETTINGS)
    assert r["groups"] == ["Before it acts", "Your rules", "Listening", "Thinking", "You", "Phone", "Keys", "Shortcuts"]
    assert all(len(t.split()) <= 3 and "(" not in t for t in r["titles"]), r["titles"]
    assert "Whisper (base.en)" in r["engine"] and "No Sarvam or Deepgram key is set" in r["engine"]
    assert r["local row"] is True


@needs_gtk
def test_broadway_the_gemini_key_goes_in_and_never_comes_back_out(broadway):
    r = once(broadway, SETTINGS)
    assert r["key at first"] == ["Not set", "Add", False, False]
    assert r["key entry"] == ["EntryRow", False], "dots, and no eye that shows what was typed"
    assert r["asked"] == [True, True]
    assert r["saved"] and r["row after"] == ["", False] and r["key state"] == "Set"
    assert r["key buttons after"] == ["Replace", True]
    assert r["anywhere"] is False
    assert r["on disk private"] == 0o600


@needs_gtk
def test_broadway_a_saved_gemini_key_can_be_removed_and_a_half_typed_one_is_not_kept(broadway):
    r = once(broadway, SETTINGS)
    assert r["removed"] == ["", "Not set", False]
    assert r["half typed key after closing"] == ["", False, ""]


@needs_gtk
def test_broadway_the_keys_text_is_true_for_each_key(broadway):
    text = once(broadway, SETTINGS)["keys text"]
    assert "Gemini" in text and "saved on this computer" in text and "never shown again" in text
    assert "Sarvam" in text and "Deepgram" in text and "environment" in text


@needs_gtk
def test_broadway_text_with_markup_characters_in_the_engine_row_is_shown_as_typed(broadway):
    ok, plain = once(broadway, SETTINGS)["engine text"]
    assert ok and "Whisper (my&model<b>)" in plain


@needs_gtk
def test_broadway_nothing_in_settings_is_cut_short_at_the_narrowest_width(broadway):
    assert once(broadway, SETTINGS)["ellipsized at 360"] == []


@needs_gtk
def test_broadway_settings_show_only_the_rows_that_apply_to_the_brain_and_engine_in_use(broadway):
    r = once(broadway, SETTINGS)
    assert r["live"][:3] == [False, False, False] and r["live"][3].startswith("Gemini Live.")
    assert r["hindi"][0] is True and "base.en hears English only" in r["hindi"][1]


@needs_gtk
def test_broadway_speak_answers_sits_by_always_listening_and_says_what_key_is_missing(broadway):
    r = once(broadway, SETTINGS)
    at = r["titles"].index("Always listening")
    assert r["titles"][at:at + 2] == ["Always listening", "Speak answers"]
    assert r["speak row"] == ["Speak answers", f"{APP_NAME} reads its answers aloud. Add a Deepgram key to hear answers "
                              "in English.", False, True]
    assert r["speak on"] == [True, True], "saved, and the switch applied at once"
    assert r["speak hindi"] == [True, f"{APP_NAME} reads its answers aloud. Add a Sarvam key to hear answers in Hindi."]
    assert r["speak hindi keyed"] == f"{APP_NAME} reads its answers aloud"
    assert r["speak no player"] == f"{APP_NAME} reads its answers aloud. Install pipewire (pw-play) or pulseaudio-utils " \
                                   "(pacat) to hear answers."
    assert r["speak in live"] is False, "Gemini Live already talks"


@needs_gtk
def test_broadway_the_wake_word_row_sits_under_always_listening_only_while_it_is_on(broadway):
    r = once(broadway, SETTINGS)
    assert r["wake while not always listening"] is False
    assert r["wake row"] == [True, "Wake word", f"Only act when I start with \u201c{APP_NAME}\u201d", False]
    titles = r["titles always listening"]
    assert titles[titles.index("Always listening") + 1] == "Wake word"
    assert all(len(t.split()) <= 3 and "(" not in t for t in titles), titles
    assert r["wake on"] == [True, True], "saved, and the switch applied at once"
    assert r["ellipsized at 360"] == [], "the row is still shown at the narrowest width"


@needs_gtk
def test_broadway_escape_closes_settings(broadway):
    r = once(broadway, SETTINGS)
    assert r["escape"] and all(r["closed"]), r


@needs_gtk
def test_broadway_your_name_is_saved_with_a_plain_line_under_it(broadway):
    r = once(broadway, SETTINGS)
    assert r["name row"] == ["Your name", "Messages are signed with it", ""]
    assert r["name saved"] == ["Aesha", "Aesha"]


@needs_gtk
def test_broadway_the_choice_for_risky_acts_defaults_to_never_applies_at_once_and_says_so(broadway):
    r = once(broadway, SETTINGS)
    title, value, selected, options, description = r["risk row"]
    assert (title, selected, options) == ("Risky acts", 0, ["Never do it (test mode)", "Ask me first", "Do it when I ask"])
    assert value == "Never do it (test mode)" and "applies at once" in description
    assert r["risk chosen"] == ["ask", ["ask"], True], "told to the running session; nothing was rebuilt"
    assert r["risk back"] == ["never", ["ask", "never"]]


@needs_gtk
def test_broadway_your_rules_are_added_switched_and_deleted_with_how_each_was_understood(broadway):
    r = once(broadway, SETTINGS)
    about, entry, rows = r["rules group"]
    assert "Never open my WhatsApp" in about and entry == "Add a rule" and rows == []
    assert r["rule rows"] == [
        ["Never open my WhatsApp", "Blocks the app: WhatsApp"],
        ["do not open any env file from any notepad or anything", "Blocks files matching: .env, .env.*, *.env"],
        ["don't open too many tabs", "Told to the assistant and the checker"]]
    assert r["rule entry after"] == ""
    assert r["rules saved"] == [{"text": "Never open my WhatsApp", "on": True},
                                {"text": "do not open any env file from any notepad or anything", "on": True},
                                {"text": "don't open too many tabs", "on": True}]
    assert r["rules told"][-1] == ["Never open my WhatsApp", "do not open any env file from any notepad or anything"], \
        "told to the running session at once"
    assert r["rule off"] == ["Off. Blocks the app: WhatsApp", False,
                             ["do not open any env file from any notepad or anything"]]
    assert r["rules after delete"] == [["Never open my WhatsApp", "do not open any env file from any notepad or anything"],
                                       5, ["Never open my WhatsApp", "do not open any env file from any notepad or anything"]]


QUESTION = APP + PREFIX + textwrap.dedent("""
    def go():
        panel = app.panel
        app.record("you", "Send the mail")
        tell(news.Requested("Send the mail"), news.Planned(("Clicked Compose", "Clicked Send")))
        out["working"] = [panel.status.word.get_label(), panel.stop_shown]
        stopped = []
        app.lookup_action("stop").connect("activate", lambda *a: stopped.append(1))
        app.questioned(SimpleNamespace(text="Send this?\\nClick Send in Compose", answerable=True, ticket=3,
                                       deadline=time.monotonic() + 30, total_s=30))
        app._drain()
        pump(0.4)
        out["panel"] = [panel.status.word.get_label(), panel.status.detail.get_label(), panel.stop_shown,
                        panel.status.mark.get_visible_child_name(), panel.status.icon.get_icon_name()]
        out["island"] = island()
        app.emit("step", "Clicked Compose again")
        tell(news.IslandFacts(("Clicked Compose", "Clicked Send"), 1))
        out["after a step"] = [panel.status.word.get_label()] + island()[:2]
        panel.status.stop.emit("clicked")
        app.island._view.new.stop_button.emit("clicked")
        out["stop pressed in both"] = len(stopped)
        app.questioned(None)
        tell(news.Halted(True, "the Stop button"))  # what Authority tells, through Host
        out["after"] = [panel.status.word.get_label()] + island()[:2]

    event_loop(go)
""")


@needs_gtk
def test_broadway_while_a_question_is_up_the_panel_and_the_island_say_so_and_both_stops_work(broadway):
    r = once(broadway, QUESTION)
    assert r["working"] == ["Working", True]
    assert r["panel"] == ["Waiting for you", "Send this?", True, "icon", "dialog-question-symbolic"]
    assert r["island"] == ["asking", ["Waiting for you", "Send this?", "No", "Yes"], True]
    assert r["after a step"] == ["Waiting for you", "asking", ["Waiting for you", "Send this?", "No", "Yes"]]
    assert r["stop pressed in both"] == 2
    assert r["after"] == ["Stopped", "stopped", ["Stopped", "Nothing is held down"]], \
        "Stop ended the task; the card is gone and the island says so"


ONBOARDING = APP + PREFIX + textwrap.dedent("""
    def go():
        path = Path(sys.argv[1]) / "app.json"
        out["a test does not open it"] = [app.onboarding is None, app.settings.onboarded]
        app.first_run()
        out["off unless main() asks"] = app.onboarding is None
        app.onboard_on_start = True
        app.first_run()
        pump(0.4)
        win = app.onboarding
        out["shown"] = [win is not None, win.get_title(), win.count.get_label(), win.next.get_label(),
                        win.skip.get_label(), app.settings.onboarded]
        pages = [win.stack.get_visible_child_name()]
        win.next.emit("clicked")
        pages.append(win.stack.get_visible_child_name())
        win.next.emit("clicked")
        pages.append(win.stack.get_visible_child_name())
        out["pages"] = pages
        out["last"] = [win.count.get_label(), win.next.get_label(), win.skip.get_label(),
                       [b.get_label() for b in win.examples]]
        win.examples[0].emit("clicked")
        pump(0.3)
        out["after the example"] = [app.panel.entry.get_text(), app.onboarding is None, app.settings.onboarded,
                                    json.loads(path.read_text())["onboarded"]]
        app.first_run()
        pump(0.2)
        out["not again"] = app.onboarding is None
        app.settings.onboarded = False
        app.first_run()
        pump(0.3)
        app.onboarding.skip.emit("clicked")
        pump(0.3)
        out["skipped"] = [app.onboarding is None, json.loads(path.read_text())["onboarded"]]

    event_loop(go)
""")


@needs_gtk
def test_broadway_the_first_run_is_three_skippable_screens_shown_once(broadway):
    r = once(broadway, ONBOARDING)
    assert r["a test does not open it"] == [True, False]
    assert r["off unless main() asks"] is True
    assert r["shown"] == [True, f"Welcome to {APP_NAME}", "1 of 3", "Next", "Skip", False]
    assert r["pages"] == ["0", "1", "2"]
    assert r["last"][:3] == ["3 of 3", "Open the panel", "Not now"] and len(r["last"][3]) == 3
    assert r["after the example"] == ["Open the downloads folder", True, True, True], \
        "an example lands in the box, unsent, and the first run is remembered on disk"
    assert r["not again"] is True
    assert r["skipped"] == [True, True]


ONBOARDING_DESKTOPS = APP + PREFIX + textwrap.dedent("""
    from do_it import linux as do_it_linux
    from do_it.linux.app.onboarding import OnboardingWindow

    def go():
        for desk in ("kde", "hyprland", ""):
            do_it_linux.desktop = lambda d=desk: d
            win = OnboardingWindow(app)
            win.next.emit("clicked")
            out[desk or "unknown"] = "\\n".join(texts(win.stack.get_child_by_name("1")))
            win.destroy()

    event_loop(go)
""")


@needs_gtk
def test_broadway_onboarding_key_screen_matches_desktop(broadway):
    r = once(broadway, ONBOARDING_DESKTOPS)
    assert "System Settings → Keyboard → Shortcuts → Add New → Command" in r["kde"]
    assert "do-it app --talk-start" in r["kde"] and "do-it app --talk-stop" in r["kde"]
    assert "--talk-toggle" in r["kde"]
    assert "hyprland.lua" in r["hyprland"] and "hyprland.conf" in r["hyprland"]
    assert "do-it app --talk-start" in r["hyprland"] and "do-it app --talk-stop" in r["hyprland"]
    assert "System Settings" in r["unknown"] and "hyprland.lua" in r["unknown"]
