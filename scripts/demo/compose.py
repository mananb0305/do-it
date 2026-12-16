#!/usr/bin/env python3
"""Turn a record.sh run folder into the finished Do It demo video.

    scripts/demo/compose.py RUN_DIR [--stats ~/.do-it/bench/clickgrid-....jsonl]
        [--start S] [--end S] [--cam-offset S] [--blur x,y,w,h@t0-t1 ...]
        [--preview-start S] [--preview-format webp|gif] [--out DIR]

Writes into RUN_DIR/out (or --out):
  master.mp4         1920x1080 60 fps H.264 (CRF 18), AAC; the master
  do-it-demo.mp4     the repo copy, two-pass sized to stay under 8 MB (1080p, 30 fps)
  do-it-demo.webp    a 12 s preview at 960 px under 6 MB (or .gif with --preview-format gif)

The video is: a 2 s title card over a blurred freeze of the first frame, the recording with
the webcam as a mirrored rounded bubble in the bottom right, and a 4 s end card with the
click-grid stats, joined by short crossfades. The mic is cleaned gently (afftdn) and
loudness-normalised to -16 LUFS in two passes.

Times: --start/--end cut the recording (seconds into screen.mkv). --blur boxes are in
1920x1080 output pixels and their times are seconds into screen.mkv, like --start.
The webcam is placed by the manifest's clock times; if the lips look early or late, pass
--cam-offset (positive shows the webcam later).
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1920, 1080, 60
TITLE_S, END_S, FADE_S = 2.0, 4.0, 0.5
BUBBLE, RADIUS, MARGIN = 300, 28, 40   # bubble side, corner radius, gap to the screen edge
PAD = 48                               # room around the bubble for its shadow
# Do It's pill: bottom centre, ~520 px wide, ~90 px tall, above a ~70 px dock. The bubble must not cover it.
PILL = ((W - 520) // 2, H - 70 - 90, (W + 520) // 2, H - 70)
REPO_MAX_BYTES = 8_000_000
PREVIEW_MAX_BYTES = 6_000_000
URL = "github.com/mananb0305/do-it"
TITLE = "Do It"
TAGLINE = "Talk to your Linux desktop. It does it."


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd[:12]), "..." if len(cmd) > 12 else "", flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def ffmpeg(*args, graph=None, capture=False):
    """Run ffmpeg; a filter graph goes through a file (`-/filter_complex`), which this ffmpeg needs."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error" if not capture else "info"]
    if graph is not None:
        f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        f.write(graph)
        f.close()
        args = list(args)
        i = args.index("@GRAPH")
        args[i:i + 1] = ["-/filter_complex", f.name]
    try:
        if capture:
            return run(cmd + list(args), capture_output=True, text=True).stderr
        return run(cmd + list(args))
    finally:
        if graph is not None:
            Path(f.name).unlink()


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,start_time:stream=codec_type",
                          "-of", "json", str(path)], check=True, capture_output=True, text=True).stdout
    d = json.loads(out)
    fmt = d["format"]
    return {"duration": float(fmt["duration"]), "start": float(fmt.get("start_time", 0) or 0),
            "audio": any(s["codec_type"] == "audio" for s in d["streams"])}


def font(family_style, size):
    """A system font by fontconfig name, e.g. 'Inter Display:style=Bold'."""
    out = subprocess.run(["fc-match", "-f", "%{file}\n%{index}", family_style],
                         check=True, capture_output=True, text=True).stdout.split("\n")
    return ImageFont.truetype(out[0], size, index=int(out[1] or 0))


def load_stats(path):
    """The last {"kind": "summary"} line of a clickgrid-*.jsonl (or a JSON file holding one)."""
    summary = None
    text = Path(path).expanduser().read_text()
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("kind") == "summary":
                summary = obj
    if summary is None:
        obj = json.loads(text)
        summary = obj if "clicks_per_min" in obj else None
    if summary is None:
        sys.exit(f"compose.py: no summary line in {path}")
    return summary


def parse_blur(spec):
    m = re.fullmatch(r"(\d+),(\d+),(\d+),(\d+)@([\d.]+)-([\d.]+)", spec)
    if not m:
        raise argparse.ArgumentTypeError(f"--blur wants x,y,w,h@t0-t1, got {spec!r}")
    x, y, w, h = (int(v) for v in m.groups()[:4])
    t0, t1 = float(m[5]), float(m[6])
    if w < 2 or h < 2 or x + w > W or y + h > H or t1 <= t0:
        raise argparse.ArgumentTypeError(f"--blur box {spec!r} is empty or off the {W}x{H} frame")
    return x, y, w, h, t0, t1


# --- pictures --------------------------------------------------------------------------------

def squircle_mask(size, radius, inset=0.0, ss=4):
    """Anti-aliased rounded-square mask whose corners are superellipse (n=4) arcs, not circles."""
    n = size * ss
    r = radius * ss
    half = n / 2
    c = (np.arange(n) + 0.5 - half)
    ax = np.abs(c)[None, :]
    ay = np.abs(c)[:, None]
    lim = half - inset * ss
    dx = np.clip(ax - (lim - r), 0, None) / r
    dy = np.clip(ay - (lim - r), 0, None) / r
    inside = ((dx ** 4 + dy ** 4) <= 1.0) & (ax <= lim) & (ay <= lim)
    img = Image.fromarray((inside * 255).astype("uint8"), "L")
    return img.resize((size, size), Image.LANCZOS)


def bubble_layers(work):
    """alpha.png (bubble + its shadow, as one alpha plane) and border.png (the 1 px light edge)."""
    side = BUBBLE + 2 * PAD
    mask = squircle_mask(BUBBLE, RADIUS)
    shadow = Image.new("L", (side, side), 0)
    shadow.paste(mask, (PAD, PAD + 10))
    shadow = shadow.filter(ImageFilter.GaussianBlur(16)).point(lambda v: int(v * 0.42))
    full_mask = Image.new("L", (side, side), 0)
    full_mask.paste(mask, (PAD, PAD))
    Image.fromarray(np.maximum(np.asarray(shadow), np.asarray(full_mask))).save(work / "alpha.png")

    ring = np.asarray(mask).astype(float) - np.asarray(squircle_mask(BUBBLE, RADIUS - 1, inset=1)).astype(float)
    ring = np.clip(ring, 0, 255) * 0.40
    border = Image.new("RGBA", (side, side), (255, 255, 255, 0))
    edge = Image.new("RGBA", (BUBBLE, BUBBLE), (255, 255, 255, 0))
    edge.putalpha(Image.fromarray(ring.astype("uint8"), "L"))
    border.paste(edge, (PAD, PAD))
    border.save(work / "border.png")


def card(background, lines, out):
    """A 1920x1080 card: the frame blurred and dimmed, with centred lines of text.

    lines: (text, font, rgba, gap_before) tuples, laid out top to bottom as one block.
    """
    img = Image.open(background).convert("RGB").resize((W, H))
    img = img.filter(ImageFilter.GaussianBlur(36))
    img = Image.blend(img, Image.new("RGB", (W, H), (8, 10, 14)), 0.55)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    boxes = [d.textbbox((0, 0), t, font=f, anchor="ls") for t, f, _, _ in lines]
    heights = [f.getmetrics()[0] for _, f, _, _ in lines]   # ascent: baseline-to-top spacing
    total = sum(heights) + sum(g for *_, g in lines)
    y = (H - total) / 2
    for (text, f, rgba, gap), (x0, _, x1, _), asc in zip(lines, boxes, heights):
        y += gap + asc
        d.text(((W - (x1 - x0)) / 2 - x0, y), text, font=f, fill=rgba, anchor="ls")
    img = Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
    img.save(out)


def title_card(frame, out):
    card(frame, [(TITLE, font("Inter Display:style=Bold", 168), (255, 255, 255, 255), 0),
                 (TAGLINE, font("Inter:style=Medium", 46), (255, 255, 255, 215), 44)], out)


def end_card(frame, stats, out):
    big = font("Inter Display:style=Bold", 104)
    mid = font("Inter:style=Medium", 46)
    small = font("Inter:style=Medium", 34)
    lines = []
    if stats:
        lines.append((f"{round(stats['clicks_per_min'])} clicks a minute", big, (255, 255, 255, 255), 0))
        median = stats.get("reaction_ms", {}).get("median")
        if median is not None:
            lines.append((f"median reaction {round(median)} ms", mid, (255, 255, 255, 220), 40))
    lines.append(("No cuts. Real time.", mid, (255, 255, 255, 220), 28 if lines else 0))
    lines.append((URL, small, (255, 255, 255, 170), 64))
    card(frame, lines, out)


# --- the video -------------------------------------------------------------------------------

def cam_shift(run_dir, manifest, start, manual):
    """Seconds into the cut where webcam frame 0 belongs (negative: the webcam started first)."""
    cam = manifest["cam"]
    screen_first = manifest["screen"]["launch_mono"]
    cam_start = probe(run_dir / cam["file"])["start"]
    # record.sh keeps the camera's own CLOCK_MONOTONIC frame times (-copyts); use them when they
    # are plausible, else the launch time.
    if abs(cam_start - cam["launch_mono"]) < 30:
        cam_first, how = cam_start, "first webcam frame time"
    else:
        cam_first, how = cam["launch_mono"], "webcam launch time"
    offset = cam_first - screen_first + manual
    print(f"webcam offset {offset:+.3f} s (from the {how}{', plus --cam-offset' if manual else ''})")
    return offset - start


def body_graph(dur, shift, blurs, has_cam):
    """Filters for the recording: scale to 1080p60, privacy blurs, webcam bubble."""
    g = [f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
         f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},format=yuv420p,"
         f"tpad=stop_mode=clone:stop_duration=2,trim=duration={dur:.3f},setpts=PTS-STARTPTS[v0]"]
    cur = "v0"
    for i, (x, y, w, h, t0, t1) in enumerate(blurs):
        g.append(f"[{cur}]split[bb{i}][bs{i}]")
        g.append(f"[bs{i}]crop={w}:{h}:{x}:{y},gblur=sigma={max(12, min(w, h) // 8)}:steps=3[bk{i}]")
        g.append(f"[bb{i}][bk{i}]overlay={x}:{y}:enable='between(t,{t0:.3f},{t1:.3f})'[vb{i}]")
        cur = f"vb{i}"
    if has_cam:
        side = BUBBLE + 2 * PAD
        bx, by = W - MARGIN - BUBBLE - PAD, H - MARGIN - BUBBLE - PAD
        g.append(f"[1:v]setpts=PTS+{max(shift, 0):.3f}/TB,hflip,crop=ih:ih,scale={BUBBLE}:{BUBBLE}:flags=lanczos,"
                 f"setsar=1,format=rgba,pad={side}:{side}:{PAD}:{PAD}:color=black@1[cam]")
        g.append("[cam][3:v]overlay=format=auto,format=rgba[camb]")
        g.append("[camb][2:v]alphamerge[bub]")
        g.append(f"[{cur}][bub]overlay={bx}:{by}:eof_action=pass:format=auto,format=yuv420p[body]")
    else:
        g.append(f"[{cur}]null[body]")
    return g


def audio_chain(dur):
    # gentle mic clean-up: rumble off, light FFT denoise that follows the noise floor
    return (f"atrim=duration={dur:.3f},asetpts=PTS-STARTPTS,aresample=48000,"
            "highpass=f=70,afftdn=nr=10:nf=-45:tn=1")


def measure_loudness(screen, start, dur):
    err = ffmpeg("-ss", f"{start:.3f}", "-i", screen, "-t", f"{dur:.3f}", "-vn",
                 "-af", audio_chain(dur) + ",loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
                 "-f", "null", "-", capture=True)
    m = json.loads(err[err.rindex("{"):err.rindex("}") + 1])
    return m


def compose_master(run_dir, out, args, work):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    screen = run_dir / manifest["screen"]["file"]
    info = probe(screen)
    start = args.start
    end = min(args.end, info["duration"]) if args.end else info["duration"]
    dur = end - start
    if dur <= 1:
        sys.exit("compose.py: less than a second of recording left after --start/--end")

    has_cam = "cam" in manifest and (run_dir / manifest["cam"]["file"]).exists() and not args.no_cam
    bx0, by0 = W - MARGIN - BUBBLE, H - MARGIN - BUBBLE
    assert bx0 >= PILL[2] or by0 + BUBBLE <= PILL[1], "the webcam bubble would cover the pill"

    # freeze frames for the cards (blurred heavily, so nothing in them is readable)
    ffmpeg("-ss", f"{start:.3f}", "-i", screen, "-frames:v", "1", "-update", "1", work / "first.png")
    ffmpeg("-ss", f"{max(start, end - 0.3):.3f}", "-i", screen, "-frames:v", "1", "-update", "1", work / "last.png")
    stats = load_stats(args.stats) if args.stats else None
    title_card(work / "first.png", work / "title.png")
    end_card(work / "last.png", stats, work / "end.png")
    bubble_layers(work)

    inputs = ["-ss", f"{start:.3f}", "-t", f"{dur + 1:.3f}", "-i", screen]
    shift = 0.0
    if has_cam:
        shift = cam_shift(run_dir, manifest, start, args.cam_offset)
        cam = run_dir / manifest["cam"]["file"]
        inputs += (["-ss", f"{-shift:.3f}"] if shift < 0 else []) + ["-t", f"{dur + 1:.3f}", "-i", cam]
    else:
        inputs += ["-f", "lavfi", "-i", "color=black:size=16x16"]   # keeps input numbering
    inputs += ["-loop", "1", "-framerate", "30", "-t", f"{dur + 1:.3f}", "-i", work / "alpha.png"]
    inputs += ["-loop", "1", "-framerate", "30", "-t", f"{dur + 1:.3f}", "-i", work / "border.png"]
    inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{TITLE_S}", "-i", work / "title.png"]
    inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{END_S}", "-i", work / "end.png"]

    g = body_graph(dur, shift, args.blur, has_cam)
    g.append(f"[4:v]fps={FPS},format=yuv420p,setsar=1[title]")
    g.append(f"[5:v]fps={FPS},format=yuv420p,setsar=1[end]")
    g.append(f"[title][body]xfade=transition=fade:duration={FADE_S}:offset={TITLE_S - FADE_S}[tb]")
    end_at = TITLE_S - FADE_S + dur - FADE_S
    g.append(f"[tb][end]xfade=transition=fade:duration={FADE_S}:offset={end_at:.3f}[v]")
    total = end_at + END_S

    if info["audio"]:
        m = measure_loudness(screen, start, dur)
        print(f"loudness in: {m['input_i']} LUFS, true peak {m['input_tp']} dBTP")
        lead_ms = int((TITLE_S - FADE_S) * 1000)
        g.append(f"[0:a]{audio_chain(dur)},"
                 f"loudnorm=I=-16:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
                 f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:"
                 f"offset={m['target_offset']}:linear=true,aresample=48000,"
                 f"afade=t=in:d=0.15,afade=t=out:st={dur - 0.3:.3f}:d=0.3,"
                 f"adelay={lead_ms}:all=1,apad,atrim=duration={total:.3f}[a]")
        amap = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        amap = []
    ffmpeg(*inputs, "@GRAPH", "-map", "[v]", *amap,
           "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p",
           "-profile:v", "high", "-g", str(FPS * 2), "-r", str(FPS), "-t", f"{total:.3f}",
           "-movflags", "+faststart", out, graph=";\n".join(g) + "\n")
    return total


def repo_copy(master, out, total, work):
    """Two-pass to a size under 8 MB (at most 3 Mb/s for short cuts): 1080p at 30 fps, 96 kb/s audio."""
    budget = 0.93 * REPO_MAX_BYTES
    for attempt in range(3):
        v_kbps = min(3000, int((budget * 8 / total - 96_000) / 1000))
        log = work / "x264pass"
        common = ["-i", master, "-vf", "fps=30", "-c:v", "libx264", "-preset", "slow", "-b:v", f"{v_kbps}k",
                  "-maxrate", f"{v_kbps * 2}k", "-bufsize", f"{v_kbps * 4}k", "-pix_fmt", "yuv420p",
                  "-passlogfile", log]
        ffmpeg(*common, "-pass", "1", "-an", "-f", "mp4", "/dev/null")
        ffmpeg(*common, "-pass", "2", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out)
        size = out.stat().st_size
        if size <= REPO_MAX_BYTES:
            return size
        budget *= 0.9 * REPO_MAX_BYTES / size
    sys.exit(f"compose.py: repo copy still {size} bytes")


def preview(master, out_base, fmt, start, length):
    """A ~12 s loop at 960 px, stepped down in quality until it is under 6 MB."""
    out = out_base.with_suffix("." + fmt)
    steps = [(15, 70), (15, 55), (12, 45), (12, 35), (10, 30)]
    for fps, q in steps:
        src = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", master]
        if fmt == "webp":
            ffmpeg(*src, "-vf", f"fps={fps},scale=960:-2:flags=lanczos", "-an",
                   "-c:v", "libwebp_anim", "-q:v", str(q), "-compression_level", "6", "-loop", "0", out)
        else:
            colors = 64 + int(q * 2.7)
            ffmpeg(*src, "@GRAPH", "-map", "[g]", "-loop", "0", out,
                   graph=f"[0:v]fps={fps},scale=960:-2:flags=lanczos,split[a][b];"
                         f"[a]palettegen=max_colors={min(colors, 256)}:stats_mode=diff[p];"
                         f"[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle[g]\n")
        size = out.stat().st_size
        if size <= PREVIEW_MAX_BYTES:
            return out, size
        print(f"preview {size} bytes at {fps} fps / quality {q}; stepping down")
    sys.exit(f"compose.py: preview still {size} bytes")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--stats", help="clickgrid-*.jsonl (its summary line) for the end card")
    ap.add_argument("--start", type=float, default=0.0, help="seconds into screen.mkv to begin")
    ap.add_argument("--end", type=float, default=None, help="seconds into screen.mkv to end")
    ap.add_argument("--cam-offset", type=float, default=0.0, help="extra webcam delay in seconds (+ = later)")
    ap.add_argument("--no-cam", action="store_true", help="leave the webcam bubble out")
    ap.add_argument("--blur", type=parse_blur, action="append", default=[], metavar="x,y,w,h@t0-t1")
    ap.add_argument("--preview-start", type=float, default=0.0, help="seconds into the master")
    ap.add_argument("--preview-length", type=float, default=12.0)
    ap.add_argument("--preview-format", choices=["webp", "gif"], default="webp")
    ap.add_argument("--out", type=Path, help="output folder (default RUN_DIR/out)")
    args = ap.parse_args()

    run_dir = args.run_dir.expanduser().resolve()
    out_dir = (args.out or run_dir / "out").expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / "work"
    work.mkdir(exist_ok=True)

    master = out_dir / "master.mp4"
    total = compose_master(run_dir, master, args, work)
    repo = out_dir / "do-it-demo.mp4"
    repo_size = repo_copy(master, repo, total, work)
    prev, prev_size = preview(master, out_dir / "do-it-demo", args.preview_format,
                              args.preview_start, args.preview_length)
    shutil.rmtree(work)
    print(f"\nmaster   {master}  {master.stat().st_size / 1e6:.1f} MB, {total:.1f} s")
    print(f"repo     {repo}  {repo_size / 1e6:.2f} MB")
    print(f"preview  {prev}  {prev_size / 1e6:.2f} MB")
    print(f"privacy check: scripts/demo/frames.py {master}")


if __name__ == "__main__":
    main()
