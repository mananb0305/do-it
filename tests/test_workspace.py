"""Do It's own workspace on Hyprland: what it opens goes to the first empty workspace on the focused monitor, and the view
goes with it, so a new window never lands behind the user's app or beside a protected one. The workspace is kept while it
holds only what Do It opened there. While the phone mirror (a pinned floating window at the right edge) is shown, the
tiled area of that workspace stops short of it. Everything is faked: Hyprland is a dict of windows and workspaces that
puts a new window on the workspace in view, as Hyprland does."""
import asyncio
import re
import time

from test_launch import entries  # noqa: F401  (a fixture)

from do_it.linux.hyprland import Space
from do_it.linux.launch import Apps

URL = "https://drive.google.com/"
MIRROR_X = 1562  # 350 px wide, 8 px off the right edge of a 1920 px monitor


def client(cls, ws, address, title="", focus=5, pinned=False, floating=False, at=(0, 30), size=(1920, 1050)):
    return {"class": cls, "initialClass": cls, "title": title, "workspace": {"id": ws, "name": str(ws)}, "address": address,
            "focusHistoryID": focus, "mapped": True, "pinned": pinned, "floating": floating, "at": list(at),
            "size": list(size), "stableId": address[2:]}


def mirror(x=MIRROR_X):
    return client("scrcpy", 0, "0x5c", "Do It phone", pinned=True, floating=True, at=(x, 38), size=(1920 - 8 - x, 760))


TEAMS, ORCA = client("teams-for-linux", 1, "0x7e", "Chat"), client("orca-ide", 3, "0x0c", "Orca", focus=0)


class Hypr:
    """Hyprland, faked: one 1920x1080 monitor (and `elsewhere`: workspace id -> another monitor), persistent workspaces
    1-6, the windows, and what was sent. A new window lands on the workspace in view and takes the focus."""

    def __init__(self, clients=(), active=3, gaps="0 0 0 0", elsewhere=None, strip=None):
        self.clients, self.active, self.gaps = [dict(c) for c in clients], active, gaps
        self.elsewhere = elsewhere or {}
        self.special = ""  # the special workspace open over the view: a new window would land in it
        self.strip = strip  # (workspace id, (top, right, bottom, left)): the gaps Do It's rule keeps, None without one
        self.sent, self.spawned, self.started, self.tab_in = [], [], [], None
        self.focused = next((c["address"] for c in self.clients if c["focusHistoryID"] == 0), None)
        self.single = set()  # apps that raise the window they have open instead of opening one
        self.activates = False  # Hyprland's misc:focus_on_activate: a raise takes the focus, else it only marks urgent

    def workspaces(self):
        ids = set(range(1, 7)) | {self.active} | {c["workspace"]["id"] for c in self.clients if c["workspace"]["id"] > 0}
        return [{"id": i, "name": str(i), "monitor": self.elsewhere.get(i, "eDP-1")} for i in sorted(ids)]

    def monitors(self):
        return [{"name": "eDP-1", "focused": True, "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0,
                 "transform": 0, "reserved": [0, 30, 0, 0], "activeWorkspace": {"id": self.active, "name": str(self.active)},
                 "specialWorkspace": {"id": -98 if self.special else 0, "name": self.special}}]

    def list_clients(self):
        here = {"id": self.active, "name": str(self.active)}
        return [{**c, "workspace": here} if c["pinned"] else dict(c) for c in self.clients]

    def ask(self, command):
        return {"j/monitors": self.monitors, "j/workspaces": self.workspaces, "j/clients": self.list_clients,
                "j/getoption general:gaps_out": lambda: {"option": "general:gaps_out", "css": self.gaps, "set": True}}[command]()

    def window(self, address):
        return next(c for c in self.clients if c["address"] == address)

    def focus(self, address):
        for c in self.clients:
            c["focusHistoryID"] += 1
        w = self.window(address)
        w["focusHistoryID"] = 0
        self.focused = address
        if not w["pinned"]:
            self.active = w["workspace"]["id"]

    def order(self, command):
        self.sent.append(command)
        if m := re.fullmatch(r"/dispatch hl\.dsp\.focus\(\{ workspace = (\d+) \}\)", command):
            self.active = int(m[1])
            there = [c for c in self.clients if c["workspace"]["id"] == self.active and not c["pinned"]]
            self.focused = min(there, key=lambda c: c["focusHistoryID"])["address"] if there else None
        elif m := re.fullmatch(r'/dispatch hl\.dsp\.window\.move\(\{ workspace = (\d+), follow = true, '
                               r'window = "address:(0x[0-9a-f]+)" \}\)', command):
            self.window(m[2])["workspace"] = {"id": int(m[1]), "name": m[1]}
            self.focus(m[2])
        elif m := re.fullmatch(r'/dispatch hl\.dsp\.workspace\.toggle_special\("(\w+)"\)', command):
            self.special = "" if self.special == f"special:{m[1]}" else f"special:{m[1]}"
        elif m := re.search(r'hl\.workspace_rule\(\{ workspace = "r\[(\d+)-\1\]", gaps_out = \{ top = (\d+), right = (\d+), '
                            r"bottom = (\d+), left = (\d+) \} \}\)", command):
            self.strip = (int(m[1]), tuple(int(v) for v in m.groups()[1:]))
        elif "do_it_strip:set_enabled(false)" in command:
            self.strip = None
        else:
            return f"error: the fake does not know {command!r}"
        return "ok"

    def appear(self, cls):
        address = f"0x{len(self.clients) + 0xa0:x}"
        self.clients.append(client(cls, self.active, address, "new"))
        self.focus(address)

    # what Apps is given
    def spawn(self, argv):
        self.spawned.append(argv)
        cls = argv[1].rsplit(".", 1)[-1] if argv[0] == "gtk-launch" else ""
        had = [c for c in self.clients if c["class"] == cls]
        if cls in self.single and had:
            if self.activates:
                self.focus(had[0]["address"])
        elif cls:
            self.appear(cls)
        return 0, ""

    def start(self, argv):
        self.started.append(argv)
        if "--new-window" in argv:
            self.appear("chromium")
        else:
            self.tab_in = min((c for c in self.clients if c["class"] == "chromium"), key=lambda c: c["focusHistoryID"])["address"]
        return 0, ""

    def dispatch(self, argv):
        self.sent.append(argv[2])
        if m := re.fullmatch(r'hl\.dsp\.focus\(\{ window = "address:(0x[0-9a-f]+)" \}\)', argv[2]):
            self.focus(m[1])
            return 0, "ok"
        return 1, "unknown dispatch"

    def active_window(self):
        return next((c for c in self.list_clients() if c["address"] == self.focused), {})

    def on(self, ws):
        return sorted(c["class"] for c in self.clients if c["workspace"]["id"] == ws and not c["pinned"])


def space(hypr):
    return Space(hypr.ask, hypr.order)


# ---------------------------------------------------------------------------------------------------- which workspace


def test_do_its_workspace_is_the_first_empty_one_and_the_view_goes_there():
    hypr = Hypr([TEAMS, ORCA])
    assert space(hypr).show() == 2 and hypr.active == 2


def test_a_pinned_window_and_do_its_own_windows_do_not_make_a_workspace_taken():
    hypr = Hypr([client("teams-for-linux", 2, "0x7e"), client("do-it-panel", 1, "0xd0"), ORCA, mirror()])
    assert space(hypr).show() == 1


def test_with_every_workspace_in_use_a_new_one_is_made():
    hypr = Hypr([client("kwrite", ws, f"0x{ws}0") for ws in range(1, 7)])
    assert space(hypr).show() == 7 and hypr.active == 7


def test_a_workspace_on_another_monitor_is_never_chosen():
    hypr = Hypr([TEAMS, ORCA], elsewhere={2: "HDMI-A-1"})
    assert space(hypr).show() == 4


def test_a_special_workspace_open_over_the_view_is_closed_so_the_window_does_not_land_in_it():
    hypr = Hypr([TEAMS, ORCA])
    hypr.special = "special:comms"
    space(hypr).show()
    assert hypr.special == "" and hypr.active == 2


def test_already_there_the_view_is_not_moved():
    hypr = Hypr([TEAMS, ORCA], active=2)
    assert space(hypr).show() == 2 and not any("hl.dsp.focus" in c for c in hypr.sent)


def test_the_workspace_is_kept_while_it_holds_only_what_do_it_opened_there():
    hypr = Hypr([TEAMS, ORCA])
    s = space(hypr)
    s.show()
    hypr.appear("kwrite")
    s.adopt(hypr.clients[-1])
    hypr.active = 3  # the user goes back to Orca
    assert s.show() == 2 and hypr.on(2) == ["kwrite"]


def test_a_window_of_the_users_on_it_makes_do_it_take_another():
    hypr = Hypr([TEAMS, ORCA])
    s = space(hypr)
    s.show()
    hypr.clients.append(client("kwrite", 2, "0x99"))  # the user's own, moved there
    hypr.active = 3
    assert s.show() == 4


def test_a_workspace_that_is_gone_is_chosen_afresh():
    hypr = Hypr([client("kwrite", ws, f"0x{ws}0") for ws in range(1, 7)])
    s = space(hypr)
    assert s.show() == 7
    hypr.active = 3  # empty and out of view, 7 is gone
    hypr.clients = [c for c in hypr.clients if c["workspace"]["id"] != 5]
    assert s.show() == 5


# ---------------------------------------------------------------------------------------------------- the mirror's strip


def test_with_the_mirror_shown_the_tiled_area_of_do_its_workspace_stops_at_the_mirror():
    hypr = Hypr([TEAMS, ORCA, mirror()])
    space(hypr).show()
    assert hypr.strip == (2, (0, 1920 - MIRROR_X, 0, 0))


def test_the_users_own_gaps_are_kept_and_the_strip_adds_to_the_right_one():
    hypr = Hypr([TEAMS, ORCA, mirror()], gaps="5 10 5 10")
    space(hypr).show()
    assert hypr.strip == (2, (5, 1920 - MIRROR_X + 10, 5, 10))


def test_a_mirror_at_the_left_keeps_a_strip_on_the_left_and_one_in_the_middle_keeps_none():
    def mirror_at(x):
        return {**mirror(), "at": [x, 38], "size": [350, 760]}

    hypr = Hypr([TEAMS, ORCA, mirror_at(8)], gaps="5 10 5 10")
    s = space(hypr)
    s.show()
    assert hypr.strip == (2, (5, 10, 5, 8 + 350 + 10))
    hypr.clients[-1] = mirror_at(785)
    s.sync()
    assert hypr.strip is None


def test_without_the_mirror_a_strip_left_from_before_is_cleared():
    hypr = Hypr([TEAMS, ORCA], strip=(4, (0, 358, 0, 0)))  # an earlier Do It's, which ended without clearing it
    space(hypr).show()
    assert hypr.strip is None


def test_the_strip_follows_the_mirror_and_goes_when_it_does():
    hypr = Hypr([TEAMS, ORCA, mirror()])
    s = space(hypr)
    s.show()
    hypr.clients.pop()
    s.show()
    assert hypr.strip is None
    hypr.clients.append(mirror(x=1500))
    s.show()
    assert hypr.strip == (2, (0, 420, 0, 0))


def test_an_unchanged_strip_is_not_sent_again():
    hypr = Hypr([TEAMS, ORCA, mirror()])
    s = space(hypr)
    s.show()
    s.show()
    assert sum("hl.workspace_rule" in c for c in hypr.sent) == 1  # each rule stays in Hyprland's list once replaced


def test_closing_clears_the_strip():
    hypr = Hypr([TEAMS, ORCA, mirror()])
    s = space(hypr)
    s.show()
    s.close()
    assert hypr.strip is None


def test_a_workspace_never_used_sends_nothing_when_closed():
    hypr = Hypr([TEAMS, ORCA, mirror()], strip=(4, (0, 358, 0, 0)))  # another Do It's, still running
    space(hypr).close()
    assert hypr.sent == [] and hypr.strip == (4, (0, 358, 0, 0))


def test_before_do_it_has_a_workspace_the_mirror_changes_nothing():
    hypr = Hypr([TEAMS, ORCA, mirror()])
    space(hypr).sync()
    assert hypr.sent == []


def test_the_strip_follows_the_mirror_without_moving_the_view():
    hypr = Hypr([TEAMS, ORCA])
    s = space(hypr)
    s.show()
    hypr.active = 3  # the user goes back to Orca
    hypr.clients.append(mirror())
    s.sync()
    assert hypr.strip == (2, (0, 1920 - MIRROR_X, 0, 0)) and hypr.active == 3
    hypr.clients.pop()
    s.sync()
    assert hypr.strip is None and hypr.active == 3


def test_a_window_brought_over_moves_to_do_its_workspace_with_the_view_and_counts_as_its_own():
    hypr = Hypr([TEAMS, ORCA, client("chromium", 3, "0xc1")])
    s = space(hypr)
    assert s.bring("0xc1") == 2 and hypr.on(2) == ["chromium"] and hypr.active == 2
    hypr.active = 3
    assert s.show() == 2


# ---------------------------------------------------------------------------------------------------- open and focus


def apps(entries, hypr, protected=("orca-ide", "scrcpy"), wait_s=1.0):  # noqa: F811
    return Apps(protected, dirs=[(d, False) for d in entries], clients=hypr.list_clients, monitors=hypr.monitors,
                active=hypr.active_window, spawn=hypr.spawn, dispatch=hypr.dispatch, start=hypr.start,
                space=space(hypr), wait_s=wait_s, poll_s=0.01)


def test_an_app_opens_on_do_its_workspace_not_beside_the_protected_app_in_view(entries):  # noqa: F811
    hypr = Hypr([TEAMS, ORCA])
    out = asyncio.run(apps(entries, hypr).open("kwrite"))
    assert out.error is None and hypr.on(2) == ["kwrite"] and hypr.on(3) == ["orca-ide"] and hypr.active == 2
    assert "kwrite" in out.note and "on 2" in out.note


def test_an_app_that_only_raises_the_window_it_has_open_takes_the_view_to_that_window(entries):  # noqa: F811
    hypr = Hypr([TEAMS, ORCA, client("kwrite", 4, "0x44", "notes")])
    hypr.single = {"kwrite"}
    out = asyncio.run(apps(entries, hypr, wait_s=0.3).open("kwrite"))
    assert out.error is None and hypr.on(4) == ["kwrite"] and hypr.on(2) == []
    assert hypr.active == 4 and hypr.active_window()["address"] == "0x44" and '"notes" on 4' in out.note


def test_a_window_it_raises_beside_a_protected_app_comes_to_do_its_workspace(entries):  # noqa: F811
    hypr = Hypr([TEAMS, ORCA, client("kwrite", 3, "0x44", "notes")])
    hypr.single = {"kwrite"}
    out = asyncio.run(apps(entries, hypr, wait_s=0.3).open("kwrite"))
    assert out.error is None and hypr.on(2) == ["kwrite"] and hypr.on(3) == ["orca-ide"] and hypr.active == 2
    assert hypr.active_window()["address"] == "0x44"


def test_a_raise_that_takes_the_focus_is_followed_without_waiting_for_a_new_window(entries):  # noqa: F811
    hypr = Hypr([TEAMS, ORCA, client("kwrite", 4, "0x44", "notes")])
    hypr.single, hypr.activates = {"kwrite"}, True
    t0 = time.monotonic()
    out = asyncio.run(apps(entries, hypr, wait_s=3).open("kwrite"))
    assert time.monotonic() - t0 < 1 and out.error is None and hypr.active == 4


def test_a_page_opens_in_a_new_window_on_do_its_workspace_and_the_users_browser_stays_put(entries):  # noqa: F811
    hypr = Hypr([TEAMS, client("chromium", 1, "0xc1", "Mail", focus=1), ORCA])
    out = asyncio.run(apps(entries, hypr).open_url(URL))
    assert out.error is None and hypr.started == [["chromium", "--new-window", URL]]
    assert hypr.on(2) == ["chromium"] and hypr.window("0xc1")["workspace"]["id"] == 1 and hypr.active == 2
    assert not any("0xc1" in c for c in hypr.sent)


def test_the_next_page_goes_into_a_new_tab_of_do_its_browser_window(entries):  # noqa: F811
    hypr = Hypr([TEAMS, client("chromium", 1, "0xc1", "Mail", focus=1), ORCA])
    a = apps(entries, hypr)
    asyncio.run(a.open_url(URL))
    mine = hypr.clients[-1]["address"]
    hypr.focus("0xc1")  # the user reads their mail, in their own window
    out = asyncio.run(a.open_url("https://example.com/"))
    assert out.error is None and hypr.started[-1] == ["chromium", "https://example.com/"]
    assert hypr.tab_in == mine and hypr.active == 2 and hypr.on(2) == ["chromium"]


def test_focus_moves_a_window_that_shares_the_view_with_a_protected_app_to_do_its_workspace(entries):  # noqa: F811
    hypr = Hypr([TEAMS, ORCA, client("chromium", 3, "0xc1", focus=1)])
    out = asyncio.run(apps(entries, hypr).focus("chromium"))
    assert out.error is None and hypr.on(2) == ["chromium"] and hypr.on(3) == ["orca-ide"] and hypr.active == 2
    assert hypr.active_window()["address"] == "0xc1"


def test_focus_leaves_a_window_on_another_workspace_where_it_is(entries):  # noqa: F811
    hypr = Hypr([TEAMS, ORCA, client("chromium", 4, "0xc1", focus=1)])
    out = asyncio.run(apps(entries, hypr).focus("chromium"))
    assert out.error is None and hypr.on(4) == ["chromium"] and hypr.active == 4


def test_the_pinned_mirror_alone_does_not_make_focus_move_a_window(entries):  # noqa: F811
    hypr = Hypr([TEAMS, client("chromium", 3, "0xc1", focus=1), client("kwrite", 3, "0x99", focus=0), mirror()])
    out = asyncio.run(apps(entries, hypr).focus("chromium"))  # scrcpy is protected
    assert out.error is None and hypr.on(3) == ["chromium", "kwrite"] and hypr.active == 3


# ---------------------------------------------------------------------------------------------------- the phone's mirror


class Joined(Hypr):
    """One desktop for the phone's fake desk and Do It's workspace: the mirror is up while Do It's scrcpy child runs."""

    def __init__(self, desk):
        super().__init__([TEAMS, ORCA])
        self.desk = desk

    def list_clients(self):
        up = any(c.poll() is None for c in self.desk.children)
        return super().list_clients() + ([{**mirror(), "workspace": {"id": self.active, "name": str(self.active)}}] if up else [])


def test_the_strip_comes_and_goes_with_the_phone_mirror_and_the_view_stays(monkeypatch, tmp_path):
    from test_phone_session import act, phoned

    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            hypr = Joined(d.desk)
            d.s.space = space(hypr)
            d.s.space.show()  # Do It opened something: workspace 2 is its own
            hypr.active = 3  # the user goes back to Orca
            assert hypr.strip == (2, (0, 1920 - MIRROR_X, 0, 0))
            await act(d, "mirror off")
            assert hypr.strip is None
            await act(d, "mirror on")
            assert hypr.strip == (2, (0, 1920 - MIRROR_X, 0, 0))
            d.desk.children[-1].kill()  # the user quit scrcpy
            d.s.phone.mirror_label()  # the name pill's poll sees it gone
            assert hypr.strip is None and hypr.active == 3
        assert hypr.strip is None, "gone with the session"
    asyncio.run(run())


def test_the_mirror_shown_when_the_phone_links_is_told_to_the_session(monkeypatch, tmp_path):
    from test_phone_session import phoned

    from do_it.server.session import Session

    told = []
    monkeypatch.setattr(Session, "on_mirror", lambda self: told.append(self.phone.mirror_label() is not None), raising=False)

    async def run():
        async with phoned(monkeypatch, tmp_path):
            assert told[:1] == [True]
    asyncio.run(run())
