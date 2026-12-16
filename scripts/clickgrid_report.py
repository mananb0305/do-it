"""Join a click_grid or dots_grid run with Do It's DO_IT_TIMING log by CLOCK_MONOTONIC time.

    .venv/bin/python scripts/clickgrid_report.py FIXTURE.jsonl TIMING.jsonl

Each scored hit's reaction (light on -> fixture registered the click) is split
into the spans below, which add up to it. Each posted click is matched to the
first fixture click after it and before the next posted click. A hit no posted
click explains (a person clicked) gets no spans and is counted.

A reflex (one act line, then Do It clicks by itself) has spans of its own and no
model time. What the model did before it, the arming, is reported on its own line.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from click_grid import stats_ms  # noqa: E402

# (span, the six-clock name it belongs to, what it covers)
SPANS = [
    ("capture", "observation", "light on -> first frame Do It captured after it"),
    ("deliver", "observation", "that frame -> a frame handed to the model (MCP: observe returned; Live: frame sent)"),
    ("model", "transport+inference", "handed to the model -> act received (MCP and Live cannot split this)"),
    ("pre_gate", "dispatch", "act received -> gate start (MCP: user-idle wait; Live: talk key, @target lookup)"),
    ("gate", "dispatch", "the safeguard: local rules, and the second model where it was asked"),
    ("post", "dispatch", "gate done -> first OS event posted"),
    ("events", "dispatch", "first -> last OS event (hover pause, protected-app check)"),
    ("app", "app_response", "last OS event -> fixture registered the click (input delivery, not redraw)"),
]
REFLEX_SPANS = [
    ("capture", "light on -> the frame that showed it was captured"),
    ("deliver", "captured -> handed to Do It"),
    ("wait", "handed over -> the reflex thread picks it up"),
    ("see", "picked up -> target found"),
    ("glide", "found -> pointer on the target"),
    ("hover", "pointer there -> button down (hover pause, target checked again, protected-app check)"),
    ("press", "button down -> button up"),
    ("app", "button up -> fixture registered the click"),
]
FEEDBACK = ("feedback: not separable here; the frame showing hit k's effect is the next light's "
            "capture + deliver.")


def load(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def kinds(records, kind):
    return [r for r in records if r["kind"] == kind]


def ms(a, b):
    return None if a is None or b is None else round((b - a) * 1000, 1)


def last_before(records, key, t):
    return max((r for r in records if r[key] <= t), key=lambda r: r[key], default=None)


def window(fixture):
    """(start, end) of the scored run, CLOCK_MONOTONIC seconds."""
    if s := kinds(fixture, "summary"):
        return s[-1]["start_mono"], s[-1]["end_mono"]
    start = min(l["lit_mono"] for l in kinds(fixture, "light") if l["scored"])
    return start, start + kinds(fixture, "header")[0]["seconds"]


def claims(fixture, timing):
    """(act, command, fixture click or None) for every click Do It posted, in posting order."""
    clicks = sorted(kinds(fixture, "click"), key=lambda k: k["click_mono"])
    posted = sorted([(a, c) for a in kinds(timing, "act") for c in a["commands"]
                     if c["verb"] in ("click", "double") and c["last_event_mono"] is not None]
                    + [(r, r) for r in kinds(timing, "reflex") if r["verb"] == "click"],
                    key=lambda ac: ac[1]["last_event_mono"])
    out = []
    for i, (act, c) in enumerate(posted):
        until = posted[i + 1][1]["last_event_mono"] if i + 1 < len(posted) else float("inf")
        out.append((act, c, next((k for k in clicks if c["last_event_mono"] <= k["click_mono"] < until), None)))
    return out


def arming(timing):
    started = {r["order"]: r for r in kinds(timing, "reflex_armed")}
    done = {r["order"]: r for r in kinds(timing, "reflex_done")}
    actions = {}
    for r in sorted(kinds(timing, "reflex"), key=lambda r: r["n"]):
        actions.setdefault(r["order"], []).append(r)
    if lost := set(actions) - set(started):
        raise ValueError(f"no arming record for {sorted(lost)}: a reflex run without its arming time is not reported")
    return [{"line": r["line"], "ended": done.get(o, {}).get("ended"), "actions": len(actions.get(o, [])),
             "let_go": done.get(o, {}).get("let_go"), "armed_ms": ms(r["asked_mono"], r["armed_mono"]),
             "first_action_ms": ms(r["asked_mono"], actions[o][0]["last_event_mono"]) if o in actions else None}
            for o, r in started.items()]


def live_acts(timing):
    return [t for t in kinds(timing, "live_tool") if t["name"] == "act"]


def enclosing(tools, act):
    return next((t for t in tools if t["received_mono"] <= act["received_mono"] <= t["done_mono"]), None)


def hits(fixture, timing):
    """One row per scored hit: path (mcp, live or None), stale, reaction_ms and spans (ms)."""
    lights = {l["n"]: l for l in kinds(fixture, "light")}
    explained = {id(k): (a, c) for a, c, k in claims(fixture, timing) if k is not None}
    frames = sorted(f["mono"] for f in kinds(timing, "frame"))
    tools = live_acts(timing)
    rows = []
    for k in kinds(fixture, "click"):
        if not (k["hit"] and k["scored"]):
            continue
        lit = lights[k["light"]]["lit_mono"]
        row = {"n": k["light"], "path": None, "stale": False, "reaction_ms": ms(lit, k["click_mono"]), "spans": None}
        rows.append(row)
        if id(k) not in explained:
            continue
        act, c = explained[id(k)]
        if act["kind"] == "reflex":
            marks = [lit, *(c[m + "_mono"] for m in ("frame", "delivered", "start", "found", "first_event", "press",
                                                     "last_event")), k["click_mono"]]
            row.update(path="reflex", stale=c["frame_mono"] < lit,
                       spans={name: ms(a, b) for (name, _), a, b in zip(REFLEX_SPANS, marks, marks[1:])})
            continue
        if tool := enclosing(tools, act):
            path, came_in = "live", tool["received_mono"]
            shown = last_before(kinds(timing, "live_frame"), "sent_mono", came_in)
            handed, seen = (shown["sent_mono"], shown["mono"]) if shown else (None, None)
        else:
            path, came_in = "mcp", act["received_mono"]
            shown = last_before(kinds(timing, "observe"), "returned_mono", came_in)
            handed, seen = (shown["returned_mono"], shown["frame_mono"]) if shown else (None, None)
        first = next((f for f in frames if f >= lit), None)
        marks = [lit, first, handed, came_in, c["gate_start_mono"], c["gate_end_mono"], c["first_event_mono"],
                 c["last_event_mono"], k["click_mono"]]
        row.update(path=path, stale=seen is not None and seen < lit,
                   spans={name: ms(a, b) for (name, _, _), a, b in zip(SPANS, marks, marks[1:])})
    return rows


def errors(fixture, timing):
    start, end = window(fixture)
    inside = lambda t: t is not None and start <= t <= end  # noqa: E731
    tools = live_acts(timing)
    refused = sum(1 for t in tools if not t["ok"] and inside(t["received_mono"]))
    refused += sum(1 for a in kinds(timing, "act") if inside(a["received_mono"]) and not enclosing(tools, a)
                   and any(c["verdict"] == "deny" or c["error"] for c in a["commands"]))
    rows = hits(fixture, timing)
    return {
        "misses": sum(1 for k in kinds(fixture, "click") if k["scored"] and not k["hit"]),
        "refused": refused,
        "unexplained_hits": sum(1 for r in rows if r["path"] is None),
        "stale_hits": sum(1 for r in rows if r["stale"]),
        "lost_clicks": sum(1 for _, c, k in claims(fixture, timing) if k is None and inside(c["last_event_mono"])),
    }


def report(fixture, timing):
    head = kinds(fixture, "header")[0]
    g = head["geometry"]
    start, end = window(fixture)
    rows = hits(fixture, timing)
    print(f"{head.get('fixture', 'click_grid')} {g}, seed {head['seed']}, {head['seconds']:g} s; "
          f"drawing area {head['area_px']}, scale {head['gdk']['scale']}")
    if head["area_px"] != g["grid_px"]:
        print(f"  warning: the drawing area is not {g['grid_px']}: the window was resized or tiled")
    if s := kinds(fixture, "summary"):
        s, r = s[-1], s[-1]["reaction_ms"]
        print(f"Fixture: {s['hits']} hits, {s['misses']} misses in {s['seconds']:g} s = {s['clicks_per_min']} clicks/min; "
              f"reaction mean {r['mean']} ms, median {r['median']}, p90 {r['p90']}")
    acts = [a for a in kinds(timing, "act") if start <= a["received_mono"] <= end]
    alone = [r for r in kinds(timing, "reflex") if start <= r["press_mono"] <= end]
    modes = sorted({a["mode"] for a in acts + alone})
    paths = {p: sum(1 for r in rows if r["path"] == p) for p in ("mcp", "live", "reflex")}
    print(f"Do It: {len(acts)} acts and {len(alone)} reflex actions in the run, modes {modes}, hits by path {paths}")
    for a in arming(timing):
        print(f"Reflex arming, counted apart: {a['line']!r} running {a['armed_ms']} ms after the request, first action "
              f"{a['first_action_ms']} ms; {a['actions']} actions, {a['let_go']} let go, ended: {a['ended']}")
    if modes and modes != ["drive"]:
        print("  warning: acts outside drive mode post no real input")
    frames = [f for f in kinds(timing, "frame") if start <= f["mono"] <= end]
    print(f"Capture: {len(frames)} frames kept in the run ({len(frames) / max(end - start, 1e-9):.1f}/s; "
          "Do It grabs at most 4/s and keeps changed frames)")
    print("Errors: " + ", ".join(f"{k} {v}" for k, v in errors(fixture, timing).items()))
    timed = [r for r in rows if r["spans"] and not r["stale"]]
    tables = [("a model turn each", [r for r in timed if r["path"] != "reflex"], SPANS),
              ("a reflex, no model turn", [r for r in timed if r["path"] == "reflex"],
               [(name, "reflex", what) for name, what in REFLEX_SPANS])]
    for how, hit_rows, spans in tables:
        if not hit_rows:
            continue
        print(f"\nSpans over {len(hit_rows)} hits Do It explains and saw, {how} (ms):")
        print(f"  {'span':9} {'clock':20} {'n':>3} {'median':>8} {'p90':>8} {'min':>8} {'max':>8}  covers")
        for name, clock, what in spans:
            st = stats_ms([r["spans"][name] / 1000 for r in hit_rows if r["spans"][name] is not None])
            cells = " ".join(f"{'-' if st[k] is None else st[k]:>8}" for k in ("median", "p90", "min", "max"))
            print(f"  {name:9} {clock:20} {st['n']:>3} {cells}  {what}")
    st = stats_ms([r["reaction_ms"] / 1000 for r in rows])
    cells = " ".join(f"{'-' if st[k] is None else st[k]:>8}" for k in ("median", "p90", "min", "max"))
    print(f"  {'reaction':9} {'(all scored hits)':20} {st['n']:>3} {cells}  mean {st['mean']}")
    print("  " + FEEDBACK)
    print("\nPer hit (ms): n path, its path's spans in order, reaction")
    for r in rows:
        spans = " ".join("-" if v is None else f"{v:.0f}" for v in (r["spans"] or {}).values()) or "-"
        print(f"  {r['n']} {r['path'] or 'unexplained'} {spans} {r['reaction_ms']:.0f}{' stale' if r['stale'] else ''}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    report(load(sys.argv[1]), load(sys.argv[2]))
