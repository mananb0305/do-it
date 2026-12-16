"""Plays click_grid.py or dots_grid.py through their real window on a Broadway display, with a fixed script of clicks.

    python tests/fixture_driver.py SCRIPTS_DIR click_grid|dots_grid LOG SEED SECONDS HITS

It sends each click to the board's click gesture (what a button release does), so the hit test, the scoring and the
log are the window's own. After HITS scored hits it stops clicking and waits for the timer. The last stdout line is
JSON: the log with its clock-dependent fields dropped, and where the board really is in the window. The same script
runs against the fixture before and after a change of its look, and the two lines must be equal.
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = {
    "header": ("fixture", "version", "geometry", "seed", "seconds", "area_px"),
    "light": ("n", "cell", "dot", "rect", "scored"),
    "click": ("x", "y", "cell", "dot", "hit", "light", "scored"),
    "summary": ("seconds", "hits", "misses", "clicks_per_min"),
}


def normal(records):
    return [{"kind": r["kind"], **{k: r[k] for k in KEEP[r["kind"]] if k in r}} for r in records if r["kind"] in KEEP]


def points(rect, dots):
    """Where to click for light n: the centre, a corner of the cell (or the right edge of the disc), a miss first."""
    x, y, w, h = rect
    centre = (x + w / 2, y + h / 2)
    edge = (x + w / 2 + 0.9 * w / 2, y + h / 2) if dots else (x + 1, y + 1)
    miss = (3.0, 3.0) if dots else (x + w * 1.5, y + h / 2)
    return centre, edge, miss


def main(scripts, name, log, seed, seconds, hits):
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, scripts)
    import importlib

    module = importlib.import_module(name)
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Graphene", "1.0")
    from gi.repository import GLib, Graphene, Gtk

    log = Path(log)
    state = {"clicked": -1, "scored_hits": 0, "last": time.monotonic()}

    def read():
        out = []
        for line in log.read_text().splitlines() if log.exists() else []:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def board():
        tops = Gtk.Window.get_toplevels()
        for i in range(tops.get_n_items()):
            stack = [tops.get_item(i)]
            while stack:
                w = stack.pop()
                if isinstance(w, Gtk.DrawingArea) and w.get_mapped() and w.get_width() > 500:
                    return tops.get_item(i), w
                c = w.get_first_child()
                while c:
                    stack.append(c)
                    c = c.get_next_sibling()
        return None, None

    def finish(records, win, area):
        _, p = area.compute_point(win, Graphene.Point().init(0, 0))
        print(json.dumps({"records": normal(records), "origin": [p.x, p.y],
                          "logged_origin": next((r.get("grid_origin_window") for r in records if r["kind"] == "header"), None),
                          "rect_window": [r.get("rect_window") for r in records if r["kind"] == "light"][:3],
                          "rects": [r["rect"] for r in records if r["kind"] == "light"][:3]}), flush=True)
        os._exit(0)

    def step():
        win, area = board()
        if area is None:
            return True
        records = read()
        if any(r["kind"] == "summary" for r in records):
            finish(records, win, area)
        lights = [r for r in records if r["kind"] == "light"]
        if lights and lights[-1]["n"] > state["clicked"] and state["scored_hits"] < hits:
            light = lights[-1]
            n = light["n"]
            centre, edge, miss = points(light["rect"], name == "dots_grid")
            gesture = next(c for c in (area.observe_controllers().get_item(i)
                                       for i in range(area.observe_controllers().get_n_items()))
                           if isinstance(c, Gtk.GestureClick))
            plan = ([miss] if n % 6 == 2 else []) + [edge if n % 4 == 1 else centre]
            for x, y in plan:
                gesture.emit("released", 1, x, y)
            state["clicked"] = n
            state["scored_hits"] += light["scored"]
        return True

    GLib.timeout_add(15, step)
    module.main(["--seed", str(seed), "--seconds", str(seconds), "--log", str(log)])


if __name__ == "__main__":
    a = sys.argv
    main(a[1], a[2], a[3], int(a[4]), float(a[5]), int(a[6]))
