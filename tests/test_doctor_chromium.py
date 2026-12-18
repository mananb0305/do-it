"""`do-it doctor` says whether Chromium or Chrome publishes its web pages over AT-SPI and how to opt in. Read-only: the
check reads window classes, /proc and the accessibility tree, and never restarts or flags a browser."""
import os
import sys

import pytest

from do_it.linux import doctor

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux doctor")
FLAG = "--force-renderer-accessibility"


def chromium(pid=None, cls="chromium"):
    return {"class": cls, "pid": pid or os.getpid(), "mapped": True}


def row(clients, pages=lambda pid: 0, enabled=lambda: True):
    return doctor._chromium_row(clients, pages=pages, enabled=enabled)


def test_no_chromium_running_says_how_to_start_it():
    assert row([{"class": "kwrite", "pid": 1}]) == ("Chromium a11y", "not running",
                                                    f"start it with {FLAG} for named web controls")


def test_a_chromium_that_publishes_a_page_is_ok():
    assert row([chromium(11), chromium(12, cls="google-chrome"), chromium(12)], pages=lambda pid: 2)[1:] == (
        "ok", "web pages are published (4 page(s))")


def test_a_chromium_without_the_flag_is_off_and_the_note_gives_the_flag_and_the_bus_switch():
    got = row([chromium()], enabled=lambda: False)
    assert got[1] == "off" and f"running without {FLAG}" in got[2] and "IsEnabled false" in got[2]
    (note,) = [n for n in doctor.notes([got]) if FLAG in n]
    assert "IsEnabled b true" in note and "restart the browser yourself" in note and "never restarts" in note
    assert doctor.fix_for("Chromium a11y") is None  # a note, not a problem: doctor does not fail for it


def test_the_flag_is_read_from_the_browsers_command_line(monkeypatch):
    monkeypatch.setattr(doctor, "_flagged", lambda pid: True)
    assert f"running with {FLAG}" in row([chromium()])[2]


def test_an_ok_row_and_a_bus_that_cannot_be_read_add_no_note():
    assert not [n for n in doctor.notes([row([chromium()], pages=lambda pid: 1)]) if FLAG in n]
    assert "IsEnabled" not in row([chromium()], enabled=lambda: None)[2]


def test_doctor_lists_the_row():
    assert "Chromium a11y" in [name for name, _, _ in doctor.checks()]


def test_chromium_pids_uses_kwin_on_kde_and_falls_back_to_proc(monkeypatch):
    monkeypatch.setattr(doctor, "desktop", lambda: "kde")
    monkeypatch.setattr("do_it.linux.kwin.clients", lambda: [{"class": "chromium", "pid": 4242}, {"class": "kate", "pid": 99}])
    assert doctor._chromium_pids(None) == [4242]

    def fail():
        raise RuntimeError("kwin down")

    monkeypatch.setattr("do_it.linux.kwin.clients", fail)
    pids = doctor._chromium_pids(None)
    assert isinstance(pids, list) and 4242 not in pids
