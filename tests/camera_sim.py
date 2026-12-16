"""The camera demo run off-screen and simulated: the booth's drawn picture, a decider that says no, no, yes, and the
standing order pressing Space on a fake port. Nothing here is a camera, a model or a real key.

    PYTHONPATH=src python tests/camera_sim.py [RUNS] [DECIDER_MS]
"""
import asyncio
import json
import statistics
import sys
import threading
import time
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from camera_booth import Booth, DrawnPicture  # noqa: E402
from stage import H, W, Stage  # noqa: E402

from do_it.config import Config  # noqa: E402
from do_it.decide.base import Answer  # noqa: E402
from do_it.reflex import TUNING, judged, parse  # noqa: E402
from do_it.safety.safeguard import Record, Safeguard  # noqa: E402
from do_it.types import Frame  # noqa: E402

LINE = f'reflex press space when judged "both people are smiling" in 0 0 {W} {H} for 60s'


class Says:
    """A decider with a fixed answer for each question and a made-up time to answer."""

    name = "scripted"

    def __init__(self, ps, latency_s):
        self.ps, self.latency_s, self.asked, self.yes_mono = list(ps), latency_s, [], None

    async def decide(self, questions, *, text="", images=(), state=None):
        self.asked.append(time.monotonic())
        await asyncio.sleep(self.latency_s)
        p = self.ps[len(self.asked) - 1]
        if p >= TUNING.judge_yes:
            self.yes_mono = time.monotonic()
        return [Answer(questions[0].name, "predicate", probability=p)]


class BoothStage(Stage):
    """The screen is the booth's picture, and a Space that reaches the fake keyboard is a press on its shutter."""

    def __init__(self, folder):
        self.booth = Booth(DrawnPicture((W, H)), folder)
        super().__init__()
        self.hand.on_key = lambda key: key == "space" and self.booth.shoot()

    def image(self):
        return self.booth.source.frame()


def arm(s, loop):
    """The real safeguard looks at the order, as it does for Claude or Live, with whatever stands in for the reviewer."""
    shot = BytesIO()
    s.image().convert("RGB").save(shot, "JPEG")
    example = Frame(shot.getvalue(), W, H, 0.0, seq=7, display=s.frame().display)
    sg = Safeguard(Config())
    return asyncio.run_coroutine_threadsafe(
        sg.arm("claude", parse(LINE, 7), example, None, s.lease, True), loop).result(10)


def simulate(folder, ps=(0.1, 0.2, 0.95), latency_s=0.4) -> dict:
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    says = Says(ps, latency_s)
    try:
        with BoothStage(folder) as s:
            armed = time.monotonic()
            allowed = arm(s, loop)
            s.start(LINE, judge=judged.asker(says, loop), allowed=allowed)
            assert s.running.wait(30), "the order never ended"
            at_end = len(says.asked)
            time.sleep(2 / TUNING.judge_hz)
            [photo] = [json.loads(line) for line in s.booth.log.read_text().splitlines()]
            [press] = [t for e, t in s.hand.posted if e.kind == "key_down"]
            return {"simulated": True, "reviewed_tier": allowed.tier, "questions": len(says.asked), "ended": s.running.ended,
                    "calls_after_the_end": len(says.asked) - at_end,
                    "ask_gaps_ms": [round((b - a) * 1000) for a, b in zip(says.asked, says.asked[1:])],
                    "armed_to_photo_ms": round((photo["mono"] - armed) * 1000),
                    "yes_to_key_ms": round((press - says.yes_mono) * 1000, 1),
                    "yes_to_photo_ms": round((photo["mono"] - says.yes_mono) * 1000, 1), "file": photo["file"]}
    finally:
        loop.call_soon_threadsafe(loop.stop)


if __name__ == "__main__":
    runs, latency = int(sys.argv[1]) if len(sys.argv) > 1 else 1, float(sys.argv[2]) if len(sys.argv) > 2 else 400.0
    out = []
    from conftest import Reviewer  # the reviewer is a stand-in that says safe, and the action log is not written

    fake = Reviewer()
    with TemporaryDirectory() as tmp, mock.patch("do_it.safety.review.make_reviewer", lambda actor, cfg: fake), \
            mock.patch.object(Record, "write", lambda self, line: None):
        for i in range(runs):
            out.append(simulate(Path(tmp) / str(i), latency_s=latency / 1000))
    keys = [r["yes_to_key_ms"] for r in out]
    print(json.dumps({"simulated": True, "runs": runs, "decider_ms_made_up": latency,
                      "yes_to_key_ms": {"median": statistics.median(keys), "min": min(keys), "max": max(keys)},
                      "questions": sorted({r["questions"] for r in out}),
                      "armed_to_photo_ms_median": statistics.median(r["armed_to_photo_ms"] for r in out),
                      "calls_after_the_end": sum(r["calls_after_the_end"] for r in out),
                      "first_run": out[0]}, indent=1))
