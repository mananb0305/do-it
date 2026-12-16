"""Renders the app's windows to PNG without a real display: each theme gets its own Broadway server, a private
HOME and a private XDG_CONFIG_HOME, so nothing opens on the desktop and nothing under ~/.config changes.

    PYTHONPATH=src python scripts/app_shots.py OUTDIR [--tag after] [--themes user light dark heavy]
                                                       [--windows panel settings island onboarding tag] [--scratch DIR]

`user` is a copy of the gtk-4.0 folder of the account running this (gtk.css, settings.ini and the assets they name),
`light` and `dark` are plain libadwaita, `heavy` is a gtk.css that paints, outlines and pads every node. The backends
are never built: a task never starts, a mic never opens. `island` also writes a contact sheet of every face,
OUTDIR/TAG-island-sheet.png, and with --backdrops IMG... a sheet of the glass over those pictures and over white,
OUTDIR/TAG-island-glass-sheet.png: each face is shot twice, as with the compositor's blur behind it (the blur is
simulated here, on the picture under the capsule) and as with none (the frostier fill the view falls back to).
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THEMES = ("user", "light", "dark", "heavy")
WINDOWS = ("panel", "settings", "island", "onboarding", "tag")
HEAVY = ("* { background: linear-gradient(red, red); box-shadow: inset 0 0 0 999px blue; border: 9px solid lime; "
         "outline: 9px solid lime; outline-offset: -9px; padding: 9px; margin: 9px; min-height: 40px; color: red; }")
SCALE = 2
GLASS_SCALE = 2  # the island's stills: clear around the capsule, so they can be laid over a picture

LONG_WORD = "https://example.com/" + "report-final-v2-" * 14 + "end"
HINDI = "डाउनलोड फ़ोल्डर खोलो और सबसे बड़ी फ़ाइलें दिखाओ"
GUJARATI = "ડાઉનલોડ્સ ફોલ્ડર ખોલો અને સૌથી મોટી ફાઇલો બતાવો"
LONG_REQUEST = ("Open my downloads folder, sort everything by size, find the three biggest videos, rename them so "
                "they start with the year they were made, move them to the Videos folder, then open the "
                "newest one and tell me how long it is and whether it has subtitles. " * 3).strip()

SHORT = [("you", "Open the downloads folder"), ("status", "Thinking"), ("status", "Acting"),
         ("step", "Opened Files"), ("step", "Went to Downloads"), ("done", "Opened Downloads.")]
WORKING = [("you", "Find the three biggest videos in Downloads and move them to Videos"), ("status", "Thinking"),
           ("say", "I will start in the Downloads folder."), ("status", "Acting"), ("step", "Opened Files"),
           ("step", "Went to Downloads"), ("step", "Sorted by size"), ("step", "Selected holiday-2025.mp4, trip.mkv"),
           ("status", "Acting")]
FORTY = [e for i in range(20) for e in (
    ("you", f"Request number {i + 1}: open the {['downloads', 'documents', 'pictures', 'music'][i % 4]} folder"),
    ("status", "Acting"), ("step", "Opened Files"), ("step", f"Went to folder {i + 1}"),
    ("done", f"Opened folder {i + 1}."), ("status", "Idle"))]

ARABIC = "افتح مجلد التنزيلات واعرض أكبر الملفات الموجودة هناك من فضلك"
HEBREW = "פתח את תיקיית ההורדות והצג את הקבצים הגדולים"
LONG_REPLY = ("The three biggest videos are holiday-2025.mp4 at 4.2 GB, trip.mkv at 3.1 GB and wedding-raw.mov at "
              "2.8 GB. I moved all three to Videos and renamed them so they start with the year they were made. "
              "The newest is wedding-raw.mov, it is 1 hour 12 minutes long, and it has no subtitles. Tell me if you "
              "want me to look for a subtitle file online or leave them as they are.")

PANEL_STATES = {
    "empty": [],
    "listening": [("status", "Listening")],
    "working": WORKING,
    "finished": SHORT,
    "forked": [("you", "Open Firefox, then go to YouTube and search for lo-fi"), ("status", "Acting"),
               ("step", "Looked at the screen"),
               ("step", "Opened Firefox, Clicked the address bar, Typed youtube.com"),
               ("you", "No, Chromium instead"),
               ("cut", "Ran: Opened Firefox. Cut: Clicked the address bar; Typed youtube.com."),
               ("step", "Focused Chromium"), ("step", "Typed youtube.com"), ("status", "Acting")],
    "stopped": WORKING[:6] + [("stopped", "")],
    "error": [("you", "Send a message to Aesha"), ("status", "Thinking"),
              ("error", "Claude Code is not installed. Install it and log in, then try again.")],
    "key-error": [("you", "Open the downloads folder"),
                  ("error", "Live mode needs a Gemini API key. Set GEMINI_API_KEY (or GOOGLE_API_KEY) in the "
                            "environment the app starts from, or add one in settings, then start again.")],
    "long-request": [("you", LONG_REQUEST), ("status", "Thinking"), ("status", "Acting"), ("step", "Opened Files"),
                     ("done", LONG_REQUEST[:200])],
    "question": WORKING[:6] + [("question", "Send this?\nClick \"Send\" in Compose: Re: lunch - Gmail")],
    "forty-rows": FORTY,
    "right-to-left": [("you", ARABIC), ("status", "Acting"), ("say", HEBREW), ("step", "فتح مجلد Downloads"),
                      ("step", HEBREW), ("done", "تم فتح المجلد وعرض الملفات الأكبر."), ("status", "Idle"),
                      ("you", HEBREW), ("error", "Could not reach Sarvam: boom")],
    "long-reply": [("you", "What are my biggest videos?"), ("status", "Acting"), ("step", "Opened Files"),
                   ("done", LONG_REPLY)],
    "live-session": [("you", "what is on my screen"), ("say", "A terminal and a browser with the Do It docs."),
                     ("turn_end", ""), ("you", "open the downloads folder"), ("status", "Acting"),
                     ("step", "Opened Files"), ("step", "Went to Downloads"), ("say", "Done, it is open."),
                     ("status", "Listening"), ("turn_end", "")],
    "worst-case": [("you", LONG_WORD), ("status", "Acting"), ("step", LONG_WORD), ("step", HINDI),
                   ("say", GUJARATI), ("done", HINDI + " " + LONG_WORD), ("status", "Idle"),
                   ("you", GUJARATI), ("done", ""), ("status", "Idle"), ("you", HINDI), ("error", LONG_WORD)],
}
CARD = "Send this?\nClick \"Send\" in Compose: Re: lunch - Gmail"
DONE_LONG = ("The three biggest videos are holiday-2025.mp4 at 4.2 GB, trip.mkv at 3.1 GB and wedding-raw.mov at "
             "2.8 GB. I moved all three to Videos.")
HINDI_LONG = ("डाउनलोड फ़ोल्डर की तीन सबसे बड़ी वीडियो फ़ाइलें वीडियो फ़ोल्डर में चली गई हैं। सबसे नई फ़ाइल एक घंटा "
              "बारह मिनट लंबी है और उसमें उपशीर्षक नहीं हैं।")
ERROR_LONG = ("Claude Code stopped before it finished: the session hit its usage limit. Wait until the limit resets at "
              "5 pm, or switch Do It to the Gemini brain in Settings and ask again.")
QUESTION_LONG = ("Send this email to Asha, Jev and the whole design team with the March report and the three "
                 "screenshots attached?")
RULES = [{"text": "Never open my WhatsApp", "on": True},
         {"text": "do not open any env file from any notepad or anything", "on": True},
         {"text": "Never open my iMessages", "on": True}, {"text": "Don't open too many tabs", "on": True},
         {"text": "Stay out of my secrets folder", "on": False}]
# Every face of the island, as the news that make it; each folds into a fresh island.
ISLAND_STATES = {
    "dot": [("voice", True, True, 0.0)],
    "listening": [("voice", True, False, 0.6)],
    "listening-words": [("voice", True, True, 0.7, "hey open spotify and play kind of blue")],
    "listening-long": [("voice", True, True, 0.4, "open firefox and then search for the weather in Ahmedabad "
                                                  "tomorrow morning")],
    "listening-hindi": [("voice", True, True, 0.5, "spotify खोलो और kind of blue चलाओ")],
    "live": [("requested", "", True)],
    "thinking": [("requested", "find my videos", False), ("said", "Looking in Downloads")],
    "acting": [("requested", "x", False), ("planned", ("Clicked Search", 'Typed "lo-fi"', "Pressed Enter")),
               ("facts", 1, False)],
    "reviewing": [("requested", "x", False), ("planned", ("Clicked Send",)), ("facts", 0, True)],
    "acting-long": [("requested", "x", False), ("planned", ("Typed " + LONG_WORD,))],
    "acting-hindi": [("requested", "x", False), ("planned", ("Typed " + HINDI,))],
    "order": [("requested", "x", False), ("planned", ('Repeating by itself: click like 4 5 "Like"',)),
              ("order", 342)],
    "speaking": [("speaking",)],
    "asking": [("requested", "x", False), ("planned", ("Clicked Send",)), ("asking", False)],
    "asking-checking": [("requested", "x", False), ("planned", ("Clicked Send",)), ("asking", True)],
    "done": [("requested", "x", False), ("finished", "Opened Downloads.")],
    "done-speaking": [("requested", "x", False), ("finished", LONG_REPLY), ("speaking",)],
    "done-long": [("requested", "x", False), ("finished", DONE_LONG)],
    "done-hindi-long": [("requested", "x", False), ("finished", HINDI_LONG)],
    "done-url": [("requested", "x", False), ("finished", "Saved it as " + LONG_WORD)],
    "error": [("requested", "x", False), ("failed", "Claude Code is not installed. " * 3)],
    "error-long": [("requested", "x", False), ("failed", ERROR_LONG)],
    "asking-long": [("requested", "x", False), ("planned", ("Clicked Send",)), ("asking", False, QUESTION_LONG)],
    "stopped": [("requested", "x", False), ("planned", ("Clicked Search",)), ("halted", True)],
    "paused": [("requested", "x", False), ("halted", False)],
    "checks-off": [("checks",), ("requested", "x", False), ("planned", ("Clicked Search",))],
}


# --------------------------------------------------------------------------- parent
def free_display() -> int:
    for n in range(37, 90):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 8080 + n)) != 0:
                return n
    raise SystemExit("no free Broadway display")


def make_config(theme: str, cfg: Path) -> None:
    cfg.mkdir(parents=True, exist_ok=True)
    gtk = cfg / "gtk-4.0"
    gtk.mkdir(exist_ok=True)
    if theme == "user":
        src = Path.home() / ".config" / "gtk-4.0"
        for name in ("gtk.css", "settings.ini", "window_decorations.css"):
            if (src / name).exists():
                shutil.copy(src / name, gtk / name)
        if (src / "assets").is_dir() and not (gtk / "assets").exists():
            shutil.copytree(src / "assets", gtk / "assets")
    elif theme == "heavy":
        (gtk / "gtk.css").write_text(HEAVY)


def run_theme(theme: str, windows: list[str], args, scratch: Path) -> int:
    work = scratch / theme
    shutil.rmtree(work, ignore_errors=True)
    runtime, home = work / "run", work / "home"
    for d in (runtime, home):
        d.mkdir(parents=True)
    runtime.chmod(0o700)
    make_config(theme, work / "config")
    n = free_display()
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "SHOTS_ONLY") if k in os.environ}
    env = {**keep, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT / 'scripts'}", "HOME": str(home), "XDG_RUNTIME_DIR": str(runtime),
           "XDG_CONFIG_HOME": str(work / "config"), "GDK_BACKEND": "broadway", "GSK_RENDERER": "cairo",
           "BROADWAY_DISPLAY": f":{n}", "TMPDIR": str(work)}
    server = subprocess.Popen(["gtk4-broadwayd", "--address", "127.0.0.1", f":{n}"], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 5
        while not list(runtime.glob("broadway*.socket")) and time.monotonic() < deadline:
            time.sleep(0.05)
        out = subprocess.run([sys.executable, __file__, "--child", theme, args.outdir, args.tag, ",".join(windows)],
                             env=env, capture_output=True, text=True, timeout=900)
        sys.stdout.write(out.stdout)
        with open(Path(args.outdir) / f"{args.tag}-shots.jsonl", "a") as log:
            log.write(out.stdout)
        if out.returncode:
            sys.stderr.write(out.stderr[-3000:])
        return out.returncode
    finally:
        server.terminate()
        server.wait(5)


def themes_for(args) -> list[tuple[str, list[str]]]:
    """`heavy` is only about the island; the other themes get every window asked for."""
    return [(t, [w for w in args.windows if t != "heavy" or w == "island"]) for t in args.themes]


def contact_sheet(outdir: Path, tag: str, themes: list[str]) -> Path | None:
    """Every island still in one PNG: a row per face, a column per theme, each named."""
    from PIL import Image, ImageDraw

    cells = {(f, t): outdir / f"{tag}-island-{f}-{t}.png" for f in ISLAND_STATES for t in themes}
    cells = {k: Image.open(p) for k, p in cells.items() if p.exists()}
    if not cells:
        return None
    w = max(i.width for i in cells.values())
    h = max(i.height for i in cells.values())
    label, pad = 150, 8
    sheet = Image.new("RGB", (label + len(themes) * (w + pad), 24 + len(ISLAND_STATES) * (h + pad)), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    for c, t in enumerate(themes):
        draw.text((label + c * (w + pad), 6), t, fill=(230, 230, 230))
    for r, f in enumerate(ISLAND_STATES):
        y = 24 + r * (h + pad)
        draw.text((8, y + h // 2 - 6), f, fill=(230, 230, 230))
        for c, t in enumerate(themes):
            if (img := cells.get((f, t))) is not None:
                grey = Image.new("RGBA", img.size, (140, 140, 140, 255))
                sheet.paste(Image.alpha_composite(grey, img.convert("RGBA")).convert("RGB"), (label + c * (w + pad), y))
    path = outdir / f"{tag}-island-sheet.png"
    sheet.save(path)
    return path


BLUR_PX = 24  # logical px: about what Hyprland's blur (size 9-10, 3 passes) does to what is behind the glass


def _backdrop(path: str, size: tuple[int, int], scale: int):
    """A busy picture to lay the island over: the middle of `path` (a screenshot-like frame), cut to the island
    surface's aspect and sized to it at `scale`; or plain white for "white"."""
    from PIL import Image

    w, h = size[0] * scale, size[1] * scale
    if path == "white":
        return Image.new("RGBA", (w, h), (255, 255, 255, 255))
    img = Image.open(path).convert("RGBA")
    box_w = min(img.width, img.height * w / h) * 0.42  # a window-sized piece, so its detail reads at island scale
    box_h = box_w * h / w
    cx, cy = img.width * 0.5, img.height * 0.55
    crop = img.crop((round(cx - box_w / 2), round(cy - box_h / 2), round(cx + box_w / 2), round(cy + box_h / 2)))
    return crop.resize((w, h), Image.LANCZOS)


def _over(backdrop, shot, capsule, radius: float, scale: int, blurred: bool):
    """`shot` (clear around the capsule) over `backdrop`; with `blurred`, the backdrop under the capsule blurred first,
    as the compositor does for the glass."""
    from PIL import Image, ImageDraw, ImageFilter

    base = backdrop.copy()
    if blurred:
        mask = Image.new("L", base.size, 0)
        x, y, w, h = (round(v * scale) for v in capsule)
        ImageDraw.Draw(mask).rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=round(radius * scale), fill=255)
        base.paste(base.filter(ImageFilter.GaussianBlur(BLUR_PX * scale)), (0, 0), mask)
    return Image.alpha_composite(base, shot.convert("RGBA"))


def glass_sheet(outdir: Path, tag: str, themes: list[str], backdrops: list[str], metas: dict) -> Path | None:
    """Every face over each backdrop (and white), blurred as the compositor would, in the first theme; then the same
    over the first backdrop with no blur (the frostier fallback); then the first backdrop in each other theme. Each
    row is cut to its capsule with a margin, so the sheet is the glass and what is right around it."""
    from PIL import Image, ImageDraw

    first = themes[0]
    columns = [(first, b, True) for b in [*backdrops, "white"]] + [(first, backdrops[0], False)]
    columns += [(t, backdrops[0], True) for t in themes[1:]]
    margin, label, pad = 18, 150, 6
    rows = []
    for face in ISLAND_STATES:
        cells = []
        for theme, bd, blurred in columns:
            name = f"{tag}-island-{face}{'' if blurred else '-solo'}-{theme}"
            meta, path = metas.get(name), outdir / f"{name}.png"
            if meta is None or not path.exists():
                cells.append(None)
                continue
            scale = meta["scale"]
            shot = Image.open(path)
            img = _over(_backdrop(bd, tuple(meta["size"]), scale), shot, meta["capsule"], meta["radius"], scale, blurred)
            x, y, w, h = meta["capsule"]
            cells.append(img.crop((round((x - margin) * scale), round((y - margin) * scale),
                                   round((x + w + margin) * scale), round((y + h + margin) * scale))))
        rows.append((face, cells))
    cw = max((c.width for _, cells in rows for c in cells if c), default=0)
    if not cw:
        return None
    heights = [max((c.height for c in cells if c), default=0) for _, cells in rows]
    sheet = Image.new("RGB", (label + len(columns) * (cw + pad), 30 + sum(h + pad for h in heights)), (30, 30, 32))
    draw = ImageDraw.Draw(sheet)
    for i, (theme, bd, blurred) in enumerate(columns):
        name = "white" if bd == "white" else Path(bd).stem
        draw.text((label + i * (cw + pad), 8), f"{theme} / {name} / {'blur' if blurred else 'no blur'}",
                  fill=(230, 230, 230))
    y = 30
    for (face, cells), h in zip(rows, heights):
        draw.text((8, y + h // 2 - 6), face, fill=(230, 230, 230))
        for i, c in enumerate(cells):
            if c is not None:
                sheet.paste(c.convert("RGB"), (label + i * (cw + pad) + (cw - c.width) // 2, y))
        y += h + pad
    path = outdir / f"{tag}-island-glass-sheet.png"
    sheet.save(path)
    return path


def parent() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir")
    ap.add_argument("--tag", default="after")
    ap.add_argument("--themes", nargs="+", default=list(THEMES), choices=THEMES)
    ap.add_argument("--windows", nargs="+", default=list(WINDOWS), choices=WINDOWS)
    ap.add_argument("--scratch", default=None)
    ap.add_argument("--backdrops", nargs="*", default=[], help="busy pictures to lay the island's glass over")
    args = ap.parse_args()
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    scratch = Path(args.scratch) if args.scratch else Path(args.outdir) / ".scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    args.outdir = str(Path(args.outdir).resolve())
    (Path(args.outdir) / f"{args.tag}-shots.jsonl").unlink(missing_ok=True)
    code = 0
    for theme, windows in themes_for(args):
        if windows:
            code |= run_theme(theme, windows, args, scratch.resolve())
    if "island" in args.windows and (sheet := contact_sheet(Path(args.outdir), args.tag, args.themes)):
        print(f"contact sheet: {sheet}")
    if "island" in args.windows and args.backdrops:
        import json

        metas = {}
        for line in (Path(args.outdir) / f"{args.tag}-shots.jsonl").read_text().splitlines():
            if line.startswith("{") and "capsule" in line:
                m = json.loads(line)
                metas[m["shot"]] = m
        if sheet := glass_sheet(Path(args.outdir), args.tag, args.themes, args.backdrops, metas):
            print(f"glass sheet: {sheet}")
    return code


# ---------------------------------------------------------------------------- child
def child(theme: str, outdir: str, tag: str, windows: list[str]) -> int:
    import json
    from types import SimpleNamespace

    from do_it.linux.app import ui  # first: it loads gtk4-layer-shell before GTK

    import cairo
    import gi

    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    out = Path(outdir)
    ctx = GLib.MainContext.default()
    dark = theme in ("user", "dark", "heavy")

    class LayerShell:
        class Layer:
            OVERLAY = "overlay"

        class Edge:
            TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"

        class KeyboardMode:
            NONE = "none"

        def __getattr__(self, name):
            return lambda window, *a: None

    def no_backends(*_):
        raise RuntimeError("these pictures run no task and open no mic")

    ui.layer_shell = LayerShell
    app = ui.DoItApp(backends=no_backends, make_tray=None, path=Path(os.environ["HOME"]) / "app.json")
    app.settings.gemini_api_key = ""
    app.register(None)
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)  # a still shows where a transition ends
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)

    def pump(seconds=0.35):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while ctx.iteration(False):
                pass
            time.sleep(0.01)

    def shot(widget, name, scale=SCALE, clear=False, meta=None):
        paintable = Gtk.WidgetPaintable.new(widget)
        frames = []
        paintable.connect("invalidate-contents", lambda _p: frames.append(1))
        deadline = time.monotonic() + 10
        while len(frames) < 3 and time.monotonic() < deadline:  # Broadway paints one frame a second, and the
            widget.queue_draw()  # frame after a layout is the one that has the scroll position it set
            pump(0.1)
        w, h = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, w, h)
        node = snapshot.to_node()
        if node is None:
            print(f"no picture of {name}", flush=True)
            return
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * scale, h * scale)
        cr = cairo.Context(surface)
        if not clear:
            cr.set_source_rgb(0.55, 0.55, 0.55)
            cr.paint()
        cr.scale(scale, scale)
        node.draw(cr)
        surface.write_to_png(str(out / f"{tag}-{name}-{theme}.png"))
        print(json.dumps({"shot": f"{tag}-{name}-{theme}", "size": [w, h], "scale": scale, **(meta or {})}), flush=True)

    def find(widget, kind):
        if isinstance(widget, kind):
            return widget
        child = widget.get_first_child()
        while child:
            if found := find(child, kind):
                return found
            child = child.get_next_sibling()
        return None

    from do_it import news
    from do_it.island import Tick
    from do_it.linux.app.island import Intents, Island

    quiet = Intents(stop=lambda: None, answer=lambda yes: None, details=lambda: None)

    def fresh_island(screen=lambda: None):
        """An island with nothing folded in: with no screen it has no window and only tells the panel."""
        if app.island is not None:
            app.island.close()
        app.island = Island(LayerShell(), quiet, screen=screen)
        app.island.on_look = app.looked
        return app.island

    def settled():
        app.island.fold([(time.monotonic() + 3600, Tick())])  # as if the linger were over

    def play(events):
        for kind, text in events:
            if kind == "you":
                app.record("you", text)
            elif kind == "question":
                app.questioned(SimpleNamespace(text=text, answerable=True, ticket=1, deadline=time.monotonic() + 30,
                                               total_s=30))
            elif kind == "stopped":
                app.record("status", "Stopped")
                app.tell(news.Halted(True, "the Stop button"))
            elif kind == "status" and text == "Listening":
                app.press = ui.Press()
                app.emit(kind, text)
            else:
                app.emit(kind, text)
            app._drain()
            pump(0.01)

    def fresh_panel(size):
        old = app.panel
        app.panel = ui.PanelWindow(app)
        app.question = ""
        app.press = None
        fresh_island()
        app.panel.set_default_size(*size)
        app.panel.present()
        old.destroy()
        pump(0.4)
        return app.panel

    if "panel" in windows:
        for size_name, size in (("wide", (460, 640)), ("narrow", (1, 640))):
            for name, events in PANEL_STATES.items():
                if os.environ.get("SHOTS_ONLY") and name not in os.environ["SHOTS_ONLY"].split(","):
                    continue  # SHOTS_ONLY=forked,empty: just those, while iterating
                panel = fresh_panel(size)
                play(events)
                if name == "finished":
                    settled()
                pump(0.6)
                if name == "forty-rows":
                    pump(0.6)
                shot(panel, f"panel-{name}-{size_name}")

        for always in (True,):
            app.settings.live_listen = always
            panel = fresh_panel((460, 640))
            app.press = ui.Press(latched=True, continuous=True)
            app._voice_changed()
            pump(0.4)
            shot(panel, "panel-always-listening-wide")
            app.press = None
            app._voice_changed()
            pump(0.4)
            shot(panel, "panel-always-listening-muted-wide")
            app.settings.live_listen = False
        app.panel.destroy()

    if "settings" in windows:
        # (brain, a Gemini key saved, a speech key in the environment, always listening, language)
        for name, mode, saved, speech_key, always, language in (
                ("claude", "claude", False, False, False, "en"), ("live", "live", True, True, True, "hi-IN"),
                ("key", "claude", False, False, False, "en"), ("speaking", "claude", False, True, True, "en"),
                ("rules", "claude", False, False, False, "en")):
            app.settings.mode, app.settings.gemini_api_key = mode, "saved" if saved else ""
            app.settings.rules = RULES if name == "rules" else []
            app.known = []  # the same pictures on any desk: only the well-known apps
            app.settings.live_listen, app.settings.speech_language = always, language
            app.settings.speak_answers = name == "speaking"
            for var in ("SARVAM_API_KEY", "DEEPGRAM_API_KEY"):
                os.environ.pop(var, None)
            if speech_key:
                os.environ["DEEPGRAM_API_KEY"] = "not-a-key"
            for size_name, size in (("wide", (560, 640)), ("narrow", (1, 640))):
                if app.prefs:
                    app.prefs.destroy()
                app.prefs = ui.SettingsWindow(app)
                app.prefs.set_default_size(*size)
                app.prefs.present()
                if name == "key":
                    app.prefs.ask_for_key()
                pump(0.6)
                scroll = find(app.prefs, Gtk.ScrolledWindow)
                adjustment = scroll.get_vadjustment()
                bottom = max(0.0, adjustment.get_upper() - adjustment.get_page_size())
                step = adjustment.get_page_size() * 0.9
                stops = [min(bottom, i * step) for i in range(math.ceil(bottom / step) + 1)] if bottom else [0.0]
                for n, value in enumerate(stops):
                    adjustment.set_value(value)
                    shot(app.prefs, f"settings-{name}-{size_name}-{n + 1}")
        if app.prefs:
            app.prefs.destroy()

    if "onboarding" in windows:
        for size_name, size in (("wide", (480, 600)), ("narrow", (1, 600))):
            for page in range(3):
                if app.onboarding:
                    app.onboarding.destroy()
                app.onboarding = ui.OnboardingWindow(app)
                app.onboarding.set_default_size(*size)
                app.onboarding._show(page)
                if page == 0:
                    app.onboarding.level.heights = [0.2, 0.5, 0.9, 0.6, 0.8, 0.4, 0.7, 0.3, 0.6, 0.9, 0.5, 0.35, 0.6, 0.25, 0.15]
                app.onboarding.present()
                pump(0.6)
                shot(app.onboarding, f"onboarding-{page + 1}-{size_name}")
        app.onboarding.destroy()
        app.onboarding = None

    if "tag" in windows:
        # The name tag by the pointer, drawn the way the layer draws it, over a made-up desktop: the layer itself needs
        # a compositor with layer-shell, and Broadway has none.
        from do_it.ink import render, tag as name_tag

        def pointer(cr, x, y):
            cr.move_to(x, y)
            for dx, dy in ((0, 17), (4.3, 13.2), (7.2, 19.6), (9.6, 18.6), (6.8, 12.3), (12, 12.3)):
                cr.line_to(x + dx, y + dy)
            cr.close_path()
            cr.set_source_rgb(0.08, 0.08, 0.07)
            cr.set_line_width(3.2)
            cr.stroke_preserve()
            cr.set_source_rgb(1, 1, 1)
            cr.fill()

        for name, label, kind, count, at, size in (
                ("acting", "Clicking Send", "acting", None, (420, 200), (640, 360)),
                ("by-itself", "Clicking by itself", "order", 342, (300, 180), (640, 360)),
                ("stopped", "Stopped. It is yours.", "stopped", None, (420, 200), (640, 360)),
                ("flipped", "Typing", "acting", None, (618, 336), (640, 360))):
            w, h = size
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * SCALE, h * SCALE)
            cr = cairo.Context(surface)
            cr.scale(SCALE, SCALE)
            cr.set_source_rgb(0.07, 0.07, 0.06)
            cr.paint()
            cr.set_source_rgb(0.13, 0.12, 0.10)
            cr.rectangle(60, 50, 520, 260)
            cr.fill()
            cr.set_source_rgb(0.2, 0.18, 0.15)
            cr.rectangle(60, 50, 520, 26)
            cr.fill()
            cr.set_source_rgb(0.18, 0.4, 0.8)
            cr.rectangle(380, 180, 80, 36)
            cr.fill()
            pointer(cr, *at)
            tag_w, tag_h = render.tag_size(label, count)
            spot = name_tag.place(at, (tag_w, tag_h), (0, 0, w, h))
            render.draw_tag(cr, label, kind, spot.corner, (spot.x, spot.y), count)
            surface.write_to_png(str(out / f"{tag}-tag-{name}-{theme}.png"))
            print(json.dumps({"shot": f"{tag}-tag-{name}-{theme}", "size": [w, h]}), flush=True)

    if "island" in windows:
        from do_it.island import model as island_model
        from do_it.linux.app.desk import island_screen

        island_model.HOLD.update(dict.fromkeys(island_model.HOLD, 600))  # a still shows what stays up for seconds
        app.panel.set_visible(False)
        for name, steps, blurred in [(n, st, b) for n, st in ISLAND_STATES.items() for b in (True, False)]:
            island, now = fresh_island(lambda: island_screen(None)), time.monotonic()
            island._view.blur = blurred  # the tint the view picks with the compositor's blur behind it, or none
            island._view.apps = frozenset({"Spotify", "Firefox", "Files"})  # as if this desk's apps were read
            planned: tuple[str, ...] = ()
            for step in steps:
                match step:
                    case ("voice", on, hands_free, level, *heard):
                        items = [news.Voice(on, hands_free, level, partial=heard[0] if heard else "")]
                    case ("requested", text, steering):
                        items = [news.Requested(text, steering)]
                    case ("said", text):
                        items = [news.Said(text)]
                    case ("planned", lines):
                        planned, items = lines, [news.Planned(lines)]
                    case ("facts", ran, reviewing):
                        items = [news.IslandFacts(planned, ran, reviewing)]
                    case ("order", count):
                        ordered = news.plain('reflex click like 4 5 "Like" for 60s')
                        items = [news.IslandFacts(planned, 0, order=count, ordered=ordered)]
                    case ("speaking",):
                        items = [news.Speaking(True)]
                    case ("asking", checking, *question):
                        text = question[0] if question else CARD.partition("\n")[0]
                        items = [news.Asking(news.Card(text, 1, True, checking, now - 1, now + 20))]
                    case ("finished", text):
                        items = [news.Finished(text)]
                    case ("failed", text):
                        items = [news.Failed(text)]
                    case ("halted", stopped):
                        items = [news.Halted(stopped, "the Stop button" if stopped else "the mouse")]
                    case ("checks",):
                        items = [news.ChecksOff(True)]
                island.fold([(now, n) for n in items])
            pump(0.6)
            v = island._view
            c = v.local(v.drawn.rect)
            shot(island.window, f"island-{name}" + ("" if blurred else "-solo"), scale=GLASS_SCALE, clear=True,
                 meta={"capsule": [c.x, c.y, c.w, c.h], "radius": v.drawn.radius, "blurred": blurred})
        fresh_island()
    app.quit()
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        raise SystemExit(child(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5].split(",")))
    raise SystemExit(parent())
