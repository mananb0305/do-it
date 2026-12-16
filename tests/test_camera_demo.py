"""The simulated camera demo (tests/camera_sim.py): the order, the booth and a no, no, yes, with no display."""
from camera_sim import simulate

from do_it.reflex import TUNING


def test_no_no_yes_takes_one_photo_the_moment_of_the_yes_and_asks_nothing_more(tmp_path, reviewer):
    r = simulate(tmp_path, latency_s=0.05)
    assert r["reviewed_tier"] == 2, "the order went through the real safeguard and its reviewer"
    assert r["simulated"] and r["questions"] == 3 and r["calls_after_the_end"] == 0
    assert r["ended"] == "the condition held: it pressed space"
    assert all(g >= 1000 / TUNING.judge_hz - 20 for g in r["ask_gaps_ms"])
    assert 0 <= r["yes_to_key_ms"] < 100 and r["yes_to_photo_ms"] >= r["yes_to_key_ms"]
    assert [p.name for p in tmp_path.glob("*.jpg")] == [r["file"]]
    assert len(reviewer.briefs) == 1 and "vision model" in reviewer.briefs[0].items[0].why
