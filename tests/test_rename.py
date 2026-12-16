"""The name the user reads is APP_NAME; the ids, classes and namespaces other things look for are do-it ones. (The
tray's title and tooltip are pinned in test_app_ui, the window titles in test_app_windows.)"""
from __future__ import annotations

from do_it.config import DEFAULT_PROTECTED_APPS
from do_it.linux.app import speech, state


def test_the_name_the_user_reads_is_do_it_and_so_are_the_names_the_system_looks_for():
    assert state.APP_NAME == "Do It", "the final name; every window, the tray and the speed test read it from here"
    assert state.APP_ID == "dev.doit.app"
    assert (state.OVERLAY_CLASS, state.PANEL_CLASS) == ("do-it-overlay", "do-it-panel")
    assert {"do-it-overlay", "do-it-panel", "dev.doit.app"} <= set(DEFAULT_PROTECTED_APPS)


def test_the_spoken_answers_switch_says_do_it():
    assert speech.SPEAK_ABOUT.startswith(state.APP_NAME + " ")
