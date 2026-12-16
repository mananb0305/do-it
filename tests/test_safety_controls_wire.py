"""Through the session: before typing, the safeguard asks the desk's accessibility (linux/atspi.py on Hyprland) whether
the keyboard is in a password field, and before a click it judges for consequence, the name of the button there. With
no accessibility (any desk but Hyprland) nothing is asked and nothing changes."""
from test_atspi_wire import looked
from test_reflex_session import rig, run
from test_server import linux_only

from do_it.act.mapping import Mapping

pytestmark = linux_only


class Ax:
    """linux/atspi.py's stand-in: answers as told and records what it was asked."""

    def __init__(self, password=False, name=""):
        self.password, self.name, self.asked = password, name, []

    def password_field(self, at):
        self.asked.append(("password", at))
        return self.password

    def button_name(self, x, y):
        self.asked.append(("name", (x, y)))
        return self.name


def test_nothing_is_typed_into_a_password_field():
    async def go():
        async with rig(app=True) as (r, s):
            s.atspi = Ax(password=True)
            await looked(s)
            out = await s.call("act", lines=['type "hunter2"', "press a"])
            assert all("password field" in o for o in out), out
            assert r.hand.count("unicode") == 0 and r.hand.count("key_down") == 0
    run(go)


def test_with_no_focus_known_the_field_at_the_last_click_is_asked_about():
    async def go():
        async with rig(app=True) as (r, s):
            s.atspi = ax = Ax()
            await looked(s)
            out = await s.call("act", lines=["click 70 70", 'type "weather"'])
            assert out == ["click 70 70 (ok)", 'type "weather" (ok)'], out
            target = Mapping.for_frame(s.ring.newest()).to_global(70, 70)
            assert ("password", target) in ax.asked
    run(go)


def test_a_click_on_a_button_named_otherwise_is_refused_before_anything_moves():
    async def go():
        async with rig(app=True) as (r, s):
            s.atspi = ax = Ax(name="Send")
            await looked(s)
            (out,) = await s.call("act", lines=['click 70 70 "Delete"'])
            assert "the control here is 'Send', not 'Delete'" in out, out
            assert r.hand.count("mouse_down") == 0 and r.hits == 0
            assert ax.asked == [("name", Mapping.for_frame(s.ring.newest()).to_global(70, 70))] * len(ax.asked)
    run(go)


def test_without_accessibility_typing_and_clicking_are_as_before():
    async def go():
        async with rig(app=True) as (r, s):
            assert s.atspi is None
            await looked(s)
            out = await s.call("act", lines=["click 70 70", 'type "hunter2"'])
            assert out == ["click 70 70 (ok)", 'type "hunter2" (ok)'], out
            assert r.hand.count("unicode") > 0
    run(go)
