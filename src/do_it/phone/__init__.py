"""The user's Android phone, as a second device of the one Do It session.

    from do_it.phone import Phone, PhoneNow, PhoneApp, Unavailable, refusal

Eyes: Do It's own scrcpy server streams the screen (H.264 -> ffmpeg -> JPEG) into a phone-only frame ring, long edge
at most cfg.phone_max_size, with no screen-share prompt and no window needed. Hands: real touches over that server's
control socket, through core InputPort(planner=plan_phone) under the one Authority and lease; text goes as a paste,
so any language and emoji work. adb does what is not a touch: transfer a file into the gallery, open an app by name,
home / back / recents, which app is in front, and the finger on the glass that is a takeover. The mirror window is for
the user to watch and for Do It's ink; the laptop never acts on it.

The model names the device per call: do_it_observe(on="phone"), do_it_act(on="phone", lines=[...]), with the laptop's
verbs in phone-frame pixels plus home, back, recents, transfer "path", transfer clipboard, open "App" and
mirror on|off|left|center|right (Do It's own mirror window shown, closed or moved).

Modules starting with "_" are private to this package: tests/test_phone_scaffold.py fails if anything else in
src/do_it imports them. Nothing here is imported unless cfg.phone_enabled.
"""
from ._adb import Unavailable
from .apps import PhoneApp, refusal
from .phone import Phone, PhoneNow

__all__ = ["Phone", "PhoneNow", "PhoneApp", "Unavailable", "refusal"]
