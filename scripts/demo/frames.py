#!/usr/bin/env python3
"""Privacy pass: dump one frame every 2 s and flag text that looks personal.

    scripts/demo/frames.py VIDEO [--every 2] [--out DIR]

Frames go to DIR (default: VIDEO's folder/frames) as t0012.0.png, named by their time.
Look through them all. If tesseract is installed, each frame is also read and any line
with an @, a long run of digits, or a file path is printed with its time, so blur boxes
can be set with compose.py --blur x,y,w,h@t0-t1.
"""
import argparse
import re
import shutil
import subprocess
from pathlib import Path

PATH = re.compile(r"(?:~|\.{1,2}|/(?:home|root|tmp|mnt|media|run|etc|var|usr|opt))(?:/[\w.@+-]+)+|/[\w.-]+/[\w.-]+/[\w.-]+")


def reasons(line):
    why = []
    if "@" in line:
        why.append("@")
    digits = sum(c.isdigit() for c in line)
    chars = sum(not c.isspace() for c in line)
    if re.search(r"\d[\d -]{5,}\d", line) or (digits >= 4 and digits / max(chars, 1) >= 0.4):
        why.append("digits")
    if PATH.search(line):
        why.append("path")
    return why


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", type=Path)
    ap.add_argument("--every", type=float, default=2.0, help="seconds between frames")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    out = args.out or args.video.parent / "frames"
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(args.video),
                    "-vf", f"fps=1/{args.every}", "-start_number", "0", str(out / "f%05d.png")], check=True)
    frames = sorted(out.glob("f*.png"))
    named = []
    for f in frames:
        t = int(f.stem[1:]) * args.every
        dest = f.with_name(f"t{t:06.1f}.png")
        f.rename(dest)
        named.append((t, dest))
    print(f"{len(named)} frames in {out}")

    if not shutil.which("tesseract"):
        print("tesseract is not installed: no OCR, check the frames by eye")
        return
    flagged = 0
    for t, f in named:
        text = subprocess.run(["tesseract", str(f), "stdout", "--psm", "11"],
                              capture_output=True, text=True).stdout
        for line in text.splitlines():
            line = line.strip()
            why = reasons(line) if line else []
            if why:
                flagged += 1
                print(f"t={t:6.1f}s  {f.name}  [{','.join(why)}]  {line}")
    print(f"{flagged} line(s) flagged; OCR misses things, so look at every frame too")


if __name__ == "__main__":
    main()
