"""`transfer "~/Videos/goa.mp4"`: a laptop file onto the phone, into its gallery. Private to do_it.phone.

Idempotent and crash-safe: push under a partial name, rename in one `mv`, then scan so MediaStore (and Instagram's
picker) shows it. The same file sent twice (same name and size there) is only scanned again. A different file with the
same name gets " (2)" before the extension. A stop mid-push (Adb.cancel) leaves a partial, which the next transfer
of that name removes first; a partial name never shows in the gallery (it starts with a dot).

The user's file rules (UserRules.named / text) and the typed-secret checks are the caller's (Phone.op), before `plan`.
"""
from __future__ import annotations

import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import quote

from ._adb import Adb, AdbError, Cancelled

DEST_DIR = "/sdcard/Movies/Do It"
MEDIA = frozenset({".mp4", ".mov", ".mkv", ".webm", ".3gp", ".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif",
                   ".mp3", ".m4a", ".wav", ".aac", ".ogg"})
NOT_MEDIA = "Do It only moves photos, videos and music to the phone"
APK = "an .apk is never sent to the phone (it would install an app)"
NAMES = 20  # goa.mp4, goa (2).mp4 ... goa (20).mp4
CLIPBOARD_DIR = ("Pictures", "Do It")  # under the user's home: where `transfer clipboard` saves the copied picture
PASTE_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class TransferPlan:
    """Decided before any write, so the refusal, the island's step and the push come from one value."""
    local: Path  # resolved, absolute, a regular file under the user's home
    size: int  # bytes
    remote: str  # /sdcard/Movies/Do It/goa.mp4
    partial: str  # /sdcard/Movies/Do It/.goa.mp4.do-it-partial
    skip_push: bool  # the same name and size are there already


@dataclass(frozen=True)
class Transferred:
    remote: str
    uri: str | None  # content://media/... from scan_file; None when only the broadcast fallback ran
    size: int
    pushed: bool  # False: it was there already


def plan(said: str, home: Path, existing: Mapping[str, int]) -> TransferPlan | str:
    """`said` as the model wrote it (~ allowed, no globs) -> the plan, or why not (no such file, outside home, not
    media, an .apk). `existing`: file name -> size for the names `plan` may pick, read by `sizes` first (over
    `candidates` of the file's name). Pure but for reading the local file's metadata."""
    said = said.strip()
    if any(c in said for c in "*?["):
        return "transfer takes one file, not a glob"
    path = home / said[2:] if said.startswith("~/") else home if said == "~" else home / said
    try:
        local = path.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        return f"no such file: {said}"
    except (OSError, RuntimeError) as exc:
        return f"cannot read {said}: {exc}"
    if not local.is_relative_to(home.resolve()):
        return "only files in your home folder are sent to the phone"
    if not local.is_file():
        return f"not a file: {said}"
    suffix = local.suffix.lower()
    if suffix == ".apk":
        return APK
    if suffix not in MEDIA:
        return NOT_MEDIA
    size = local.stat().st_size
    for name in candidates(local.name):
        if existing.get(name, size) == size:
            return TransferPlan(local, size, f"{DEST_DIR}/{name}", f"{DEST_DIR}/.{name}.do-it-partial",
                                skip_push=name in existing)
    return f"there are already {NAMES} different files named like {local.name} in Movies/Do It on the phone"


def candidates(name: str) -> list[str]:
    """The names a file may get in DEST_DIR, in the order `plan` tries them: goa.mp4, goa (2).mp4, ... Pure."""
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    return [name] + [f"{stem} ({n}){dot}{ext}" for n in range(2, NAMES + 1)]


def sizes(adb: Adb, names: list[str]) -> dict[str, int]:
    """`stat -c %s` of each name in DEST_DIR that exists, in order, stopping at the first that does not (`plan`
    takes the first free name, so it never looks past it). Blocking."""
    found = {}
    for name in names:
        try:
            found[name] = int(adb.sh(f"stat -c %s {shlex.quote(f'{DEST_DIR}/{name}')}").strip())
        except Cancelled:
            raise
        except (AdbError, ValueError):
            break
    return found


def run(adb: Adb, p: TransferPlan, alive: Callable[[], bool]) -> Transferred:
    """`mkdir -p` DEST_DIR, `rm -f` a stale partial, push to `partial`, `mv -f` to `remote`, scan. Checks `alive()`
    between steps and stops (raising _adb.Cancelled) once it is False; a killed push raises Cancelled from adb, and
    the partial it left is removed (the next transfer of that name removes it too, if this cannot).
    Blocking: Phone.op runs it in a thread."""
    def step() -> None:
        if not alive():
            raise Cancelled("the transfer was stopped")

    step()
    adb.sh(f"mkdir -p {shlex.quote(DEST_DIR)}")
    if not p.skip_push:
        step()
        adb.sh(f"rm -f {shlex.quote(p.partial)}")
        step()
        try:
            adb.push(p.local, p.partial)
            step()
        except Cancelled:
            try:
                adb.sh(f"rm -f {shlex.quote(p.partial)}")
            except AdbError:
                pass
            raise
        adb.sh(f"mv -f {shlex.quote(p.partial)} {shlex.quote(p.remote)}")
    step()
    return Transferred(p.remote, scan(adb, p.remote), p.size, pushed=not p.skip_push)


def scan(adb: Adb, remote: str) -> str | None:
    """MediaProvider's scan_file, then the broadcast when it gives no URI. The URI, or None after the broadcast."""
    try:
        uri = parse_scan(adb.sh(scan_script(remote)))
    except AdbError:
        uri = None
    if uri is None:
        adb.sh(broadcast_script(remote))
    return uri


def storage_path(remote: str) -> str:
    """/sdcard/... -> /storage/emulated/0/... (MediaProvider's scan_file wants the canonical path)."""
    return "/storage/emulated/0/" + remote.removeprefix("/sdcard/") if remote.startswith("/sdcard/") else remote


def scan_script(remote: str) -> str:
    """MediaProvider's scan_file call, which prints the content URI; the caller falls back to the
    MEDIA_SCANNER_SCAN_FILE broadcast (what scrcpy 5.1 itself sends) when it prints none."""
    return f"content call --uri content://media --method scan_file --arg {shlex.quote(storage_path(remote))}"


def broadcast_script(remote: str) -> str:
    """The MEDIA_SCANNER_SCAN_FILE broadcast with a file:// URI of storage_path(remote), percent-encoded ("Do%20It")."""
    uri = "file://" + quote(storage_path(remote))
    return f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {shlex.quote(uri)}"


_URI = re.compile(r"content://[^\s,}\]]+")


def parse_scan(text: str) -> str | None:
    """scan_file's output ("Result: Bundle[{uri=content://media/external_primary/video/media/42}]") -> the URI."""
    found = _URI.search(text)
    return found[0] if found else None


def from_clipboard(home: Path) -> Path | str:
    """`transfer clipboard`: the picture copied on the laptop, saved as a dated PNG in ~/Pictures/Do It for `plan`, or
    why not."""
    got = paste_png()
    if isinstance(got, str):
        return got
    folder = home.joinpath(*CLIPBOARD_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / time.strftime("clipboard_%Y-%m-%d_%H-%M-%S.png")
    path.write_bytes(got)
    return path


def paste_png() -> bytes | str:
    """The laptop clipboard's picture as PNG bytes (`wl-paste --type image/png`), or why there is none."""
    try:
        ran = subprocess.run(["wl-paste", "--no-newline", "--type", "image/png"], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=PASTE_TIMEOUT_S)
    except FileNotFoundError:
        return "reading the clipboard needs wl-paste (the wl-clipboard package)"
    except subprocess.TimeoutExpired:
        return "the clipboard did not answer"
    return ran.stdout if ran.returncode == 0 and ran.stdout else "the clipboard holds no picture"
