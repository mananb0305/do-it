"""A clearance for tests that drive InputPort directly. The real way to get one is Gate.finalize."""
import time

from do_it.safety import safeguard

KINDS = frozenset({"mouse_move", "mouse_down", "mouse_up", "mouse_drag", "key_down", "key_up", "scroll", "unicode"})


def allowed(lease, kinds=KINDS, keys=None, region=None, text=None, seconds=60.0):
    env = safeguard.Envelope(frozenset(kinds), keys, region, text, time.monotonic() + seconds)
    return safeguard.Allowed(safeguard._KEY, "test", 1, "", env, lease)
