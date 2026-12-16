import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("gi")
pytest.importorskip("cairo")
if not sys.platform.startswith("linux"):
    pytest.skip("the capture pipeline is Linux only", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import clickgrid_report  # noqa: E402
import reflex_bench  # noqa: E402

from do_it.linux.capture import _gst  # noqa: E402

if not all(_gst().ElementFactory.find(name) for name in ("appsrc", "videorate", "videoscale")):
    pytest.skip("GStreamer's base plugins are not installed", allow_module_level=True)


@pytest.mark.parametrize("fixture", reflex_bench.APPS)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_reflex_plays_both_fixtures_and_never_misses(fixture, seed, monkeypatch, tmp_path):
    monkeypatch.setenv("DO_IT_TIMING", "")
    a = SimpleNamespace(seed=seed, guard_ms=1.0, no_pointer=False, keepalive_ms=reflex_bench.KEEPALIVE_MS, rate="144/1")
    app = reflex_bench.APPS[fixture](seed, 3.0)
    r = asyncio.run(reflex_bench.play(app, "fastest", 3.0, a, tmp_path / "log", tmp_path / "timing"))
    assert r["hits"] >= 5 and r["misses"] == r["stale_hits"] == r["unexplained_hits"] == 0, r
    fx, st = clickgrid_report.load(tmp_path / "log"), clickgrid_report.load(tmp_path / "timing")
    end = clickgrid_report.window(fx)[1]
    late = [end - c["last_event_mono"] for _, c, k in clickgrid_report.claims(fx, st) if k is None and c["last_event_mono"] <= end]
    assert r["lost_clicks"] == len(late) <= 1 and all(g < 0.05 for g in late), (r, late)


def test_the_bench_will_not_run_where_it_could_reach_the_real_screen(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    with pytest.raises(SystemExit, match="unset"):
        reflex_bench.main(["--runs", "1"])
