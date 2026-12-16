"""controls(): the named controls of the window in front, read from AT-SPI within a budget, for `click @"Name"` and
the exact-label fast path. On the fake GTK 4 bus of test_atspi."""
import pytest
from test_atspi import (CHECK, EDITABLE, FOCUSED, LABEL, LINK, LIVE, PANEL, PUSH, SENSITIVE, SHOWING, TEXT, Node,  # noqa: F401
                        bus, client, editor, states)

from do_it.linux import atspi
from do_it.linux.atspi import Control, Scan, listing, named, norm, pick

PASSWORD, SCROLL_PANE, LIST_ITEM = 40, 49, 32


def names(scan):
    return [c.name for c in scan.items]


def test_lists_the_showing_sensitive_named_controls_in_tree_order_in_global_pixels(bus):
    editor(bus)
    scan = atspi.scan()
    assert scan.complete and not scan.why
    assert names(scan) == ["Menu", "Save", "Docs"]  # Off is insensitive, the field has no name, labels are parts
    save = scan.items[1]
    assert save.role == "button" and save.box == (340.0, 322.0, 420.0, 34.0)  # window at (300, 236)
    assert save.middle == (550.0, 339.0)


def test_never_reads_a_fields_text_or_a_passwords_value(bus):
    win = editor(bus)
    b = ":1.7"
    box = win.children[0]
    field = Node(b, "/pw", PASSWORD, "Password", (40, 400, 420, 34), states(SHOWING, SENSITIVE, EDITABLE), ["Activate"])
    bus.register(field)
    box.add(field)
    scan = atspi.scan()
    assert ("password field", "Password") in [(c.role, c.name) for c in scan.items]
    assert not {"GetText", "GetCurrentValue", "GetValue"} & set(bus.calls)


def test_a_name_that_looks_like_a_code_or_a_key_is_left_out():
    assert atspi.clean_name("Code 12345678") == ""
    assert atspi.clean_name("sk-live-4f9a8b7c6d5e4f3a2b1c") == ""
    assert atspi.clean_name("  Save   as… ") == "Save as…"
    assert atspi.clean_name("Row 12") == "Row 12"
    assert len(atspi.clean_name("x " * 80)) == atspi.NAME_CHARS


def test_what_is_scrolled_out_of_sight_is_not_listed(bus):
    win = editor(bus)
    b = ":1.7"
    pane = Node(b, "/pane", SCROLL_PANE, "", (40, 400, 420, 100)).add(
        Node(b, "/in", PUSH, "Seen", (40, 420, 420, 34), actions=["Click"]),
        Node(b, "/out", PUSH, "Below", (40, 560, 420, 34), actions=["Click"]))
    gone = Node(b, "/gone", SCROLL_PANE, "", (40, 900, 420, 100)).add(
        Node(b, "/gone/x", PUSH, "Far", (40, 910, 420, 34), actions=["Click"]))
    win.children[0].add(pane, gone)
    bus.register(win)
    got = names(atspi.scan())
    assert "Seen" in got and "Below" not in got and "Far" not in got


def test_a_subtree_that_is_not_showing_is_skipped_whole(bus):
    win = editor(bus)
    b = ":1.7"
    hidden = Node(b, "/hidden", PANEL, "", (40, 400, 420, 100), states(SENSITIVE)).add(
        Node(b, "/hidden/x", PUSH, "Ghost", (40, 410, 420, 34), actions=["Click"]))
    win.children[0].add(hidden)
    bus.register(win)
    asked, m = [], bus.m
    bus.m = lambda ref, *a, **k: asked.append(ref) or m(ref, *a, **k)
    assert "Ghost" not in names(atspi.scan())
    assert (b, "/hidden") in asked and (b, "/hidden/x") not in asked  # nothing inside it was asked about


@pytest.mark.parametrize("cls", ["org.kde.konsole", "orca-ide", "do-it-overlay"])
def test_a_protected_window_lists_nothing_and_says_so(bus, cls):
    editor(bus)
    bus.desk = (bus.desk[0], [client(**{"class": cls, "initialClass": cls})])
    scan = atspi.scan(protected=("org.kde.konsole", "orca-ide"))
    assert scan.items == () and "protected" in scan.why


def test_no_window_in_front_or_an_unplaceable_one_says_why(bus):
    editor(bus)
    bus.desk = (bus.desk[0], [client(focusHistoryID=1)])
    assert atspi.scan().why == "no window is in front"
    bus.desk = (bus.desk[0], [client(size=[800, 600])])  # the accessible window is not the compositor's size
    assert "placed" in atspi.scan().why


def test_any_toolkit_is_listed_not_only_gtk4(bus):
    editor(bus, kit=("Qt", "6.10.1"))
    assert names(atspi.scan()) == ["Menu", "Save", "Docs"]


def test_a_walk_over_its_budget_is_marked_incomplete(bus):
    editor(bus)
    bus.delay = 0.004
    scan = atspi.scan(budget_s=0.03)
    assert not scan.complete
    _, why = pick(scan, "Save")
    assert why  # a name is never taken as unique from part of the window


def test_controls_caps_the_list():
    items = tuple(Control("button", f"B{i}", (0, 0, 10, 10)) for i in range(80))
    assert len(listing(items)) == atspi.CONTROLS_MAX


@pytest.mark.parametrize("a,b", [("Save As…", "save as"), ("  Send ", "send"), ("Add to Favorites!", "add to favorites"),
                                 ("＋", "+"), ("Wi-Fi", "wi fi")])
def test_names_compare_without_case_punctuation_or_spacing(a, b):
    assert norm(a) == norm(b)


SCAN = Scan(tuple(Control("button", n, (i * 50, 0, 40, 20)) for i, n in enumerate(["Save", "Close", "Close", "+"])), True)


def test_pick_unique_ambiguous_unknown_and_numbered():
    assert pick(SCAN, "save")[0].name == "Save"
    assert pick(SCAN, "+")[0].name == "+"
    c, why = pick(SCAN, "Close")
    assert c is None and "2 controls" in why and '@"Close"#1' in why
    assert pick(SCAN, "Close", 2)[0].box[0] == 100
    assert pick(SCAN, "Close", 3)[0] is None
    assert pick(SCAN, "Open")[1] == 'no control named "Open" in the window in front'
    assert pick(Scan(why="the window in front is a protected app"), "Save")[1] == "the window in front is a protected app"


def test_listing_numbers_only_duplicate_names():
    assert [(c.name, k) for c, k in listing(SCAN.items)] == [("Save", 0), ("Close", 1), ("Close", 2), ("+", 0)]
    assert [c.name for c in named(SCAN.items, "close")] == ["Close", "Close"]


def test_web_pages_counts_a_browsers_documents_with_something_in_them(bus):
    app = bus.app(":1.5", 777, ("Chromium", "159"))
    b = ":1.5"
    page = Node(b, "/doc", atspi.DOCUMENT_WEB, "Page").add(Node(b, "/doc/btn", PUSH, "Alpha", (0, 0, 10, 10)))
    blank = Node(b, "/blank", atspi.DOCUMENT_WEB, "")
    app.add(Node(b, "/frame", 23, "Chromium").add(Node(b, "/pane", PANEL).add(page, blank)))
    bus.register(app)
    assert atspi.web_pages(777) == 1
    assert atspi.web_pages(778) is None  # no tree at all for that process
