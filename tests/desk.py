"""A desk for tests: an InputPort on a fake backend, its Authority, and a request the user has opened."""
import time

from do_it.act.port import INPUT_VERBS, ExecResult, Granted, InputPort
from do_it.control import Asked, Authority


class Cleared(Granted):
    """Granted for tests that run a command straight on the port: what the real path does, the safeguard's tier 1
    clears it first and refuses what it would refuse."""

    async def execute(self, cmd, frame, allowed=None):
        if allowed is None and cmd.verb in INPUT_VERBS:
            g = gate()
            v = await g.finalize(cmd, await g.assess(cmd, frame))
            if v.action == "deny":
                return ExecResult(cmd, error=f"refused: {v.reason}")
            allowed = v.allowed
        return await super().execute(cmd, frame, allowed)


def granted(backend, clock=None, guard=None, live=False) -> Granted:
    port = InputPort(backend, guard, clock, live=live)
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    return Cleared(port, authority)


def gate(live=False, actor="claude", windows=None, answer=None):
    """A Gate over this session's fakes. `windows`: where every act lands (a Where). `answer`: what the user says to a
    card (True or False); without it the card is refused."""
    from do_it.config import Config
    from do_it.safety.consequence import Where
    from do_it.safety.safeguard import Gate, Safeguard

    class TestGate(Gate):
        def read_where(self, cmd, frame):
            return windows or Where()

        async def ask(self, cmd, v, review):
            self.asked_about = (cmd, v)
            return "" if answer else "nobody to ask" if answer is None else "the user said no"

    return TestGate(Safeguard(Config()), actor, live=live)
