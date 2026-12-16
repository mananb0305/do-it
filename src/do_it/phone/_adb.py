"""adb, the transport. Private to do_it.phone: nothing outside the package imports it (tests/test_phone_scaffold.py
walks src/ for that).

Everything that is an adb (or scrcpy binary) command line lives here and nowhere else; the rest of the package asks in
domain words. All I/O goes through two seams, so FakeAdb (fakes.py) can stand in for a phone and every helper and
parser below still runs for real in tests:

    _run(argv, timeout, stdin)   a command run to completion (a push, a dumpsys, `scrcpy --list-apps`)
    _spawn(argv)                 a long-lived child (getevent, the scrcpy server's app_process)

Contracts:
- Threads: every method is blocking and safe from any thread. Callers on the event loop use asyncio.to_thread.
- Shell commands go as ONE argv element: [exe, "-s", serial, "shell", script]. No host shell, so nothing is
  re-quoted; paths inside a script are shlex-quoted ("Movies/Do It" has a space). FakeAdb keys on the script text.
- Every child is a tracked handle. `cancel()` (Stop) kills exactly the `_run`s in flight; `close()` kills every
  tracked child. Never by name (a pattern match finds the shell that is asking).
- Nothing here ever answers a prompt. An `unauthorized` phone is reported (Unavailable with the fix), never typed at.
"""
from __future__ import annotations

import enum
import re
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Iterator, Protocol, Sequence

from ._wire import Size
from .apps import Foreground, PhoneApp

STATE_TIMEOUT_S = 5.0
PUSH_TIMEOUT_S = 600.0  # a 2 GB video over USB 2

# The one shell call a foreground read makes: the resumed activity and the window manager's keyguard flag
# (KeyguardController's mKeyguardShowing, in the same dumpsys), then the policy's keyguard line as a fallback, split by
# a marker line so the parser reads one instant. Android 11+ prints topResumedActivity (mResumedActivity before).
# Unverified on One UI 8: record it on the S26 and pin parse_foreground to what it prints.
MARK = "@@"
FOREGROUND_SCRIPT = (f"dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity|mKeyguardShowing'; "
                     f"echo {MARK}; "
                     "dumpsys window | grep -m1 -E 'mDreamingLockscreen|mShowingLockscreen|isKeyguardShowing'")
# The rotation: "SurfaceOrientation: N" (Android 13 and older), or the first input viewport's "orientation=" (an int,
# or ROTATION_90 from Android 14). Unverified on One UI 8.
SIZE_SCRIPT = f"wm size; echo {MARK}; dumpsys input | grep -m1 -E 'SurfaceOrientation|orientation='"
LIST_APPS_TIMEOUT_S = 30.0
SCREENCAP_TIMEOUT_S = 10.0
PHONE_KEYS = {"home": "KEYCODE_HOME", "back": "KEYCODE_BACK", "recents": "KEYCODE_APP_SWITCH"}
LAUNCHER = "android.intent.category.LAUNCHER"


class Unavailable(Exception):
    """The phone cannot be used now. `reason` is one line for the model; `fix` is what the user does with their hands
    (both are shown, and the model is told to say the fix, not to retry)."""

    def __init__(self, reason: str, fix: str = "") -> None:
        super().__init__(reason)
        self.reason, self.fix = reason, fix


class AdbError(Exception):
    """One adb call failed (non-zero exit, timeout). The message is adb's own last line."""


class Cancelled(AdbError):
    """The call was killed by `cancel()` (a stop mid-push)."""


NO_ADB = Unavailable("adb is not installed", "install android-tools")
NO_PHONE = Unavailable("no phone is connected",
                       "plug the phone in by USB and turn on USB debugging in Developer options; if it is greyed out, "
                       "turn off Auto Blocker (Settings > Security and privacy)")
UNAUTHORIZED = Unavailable("the phone has not allowed this laptop",
                           'unlock the phone and tap Allow on "Allow USB debugging?" (tick Always allow)')
OFFLINE = Unavailable("the phone is connected but not answering", "unplug the phone and plug it in again")
SEVERAL = Unavailable("more than one phone is connected", "unplug the ones Do It should not use")
NO_SCRCPY = Unavailable("scrcpy is not installed", "install scrcpy")


class DeviceState(enum.Enum):
    READY = "device"
    UNAUTHORIZED = "unauthorized"
    OFFLINE = "offline"


@dataclass(frozen=True)
class Device:
    """One line of `adb devices -l`."""
    serial: str
    state: DeviceState
    model: str = ""  # SM-S948B (adb prints SM_S948B; underscores become dashes)


@dataclass(frozen=True)
class Ran:
    """A finished command. `out` is bytes (screencap is a JPEG); `text` decodes it."""
    code: int
    out: bytes
    err: str

    @property
    def text(self) -> str:
        return self.out.decode("utf-8", "replace")


class Child(Protocol):
    """A spawned process: its stdout, and a way to end it. subprocess.Popen satisfies it."""
    pid: int
    stdout: IO[bytes] | None

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int | None: ...

    def kill(self) -> None: ...


def reap(child: Child, timeout: float = 1.0) -> None:
    """Kill a child by its handle and wait for it, so no zombie is left. Any thread; waits at most `timeout`."""
    if child.poll() is None:
        child.kill()
    try:
        child.wait(timeout)
    except subprocess.TimeoutExpired:
        pass


class Adb:
    """One phone's adb. Built with no serial; `attach(serial)` picks the phone once, at link time, before any device
    call (a device call with no serial raises AdbError)."""

    def __init__(self, exe: str = "adb", scrcpy: str = "scrcpy") -> None:
        self.exe, self.scrcpy = exe, scrcpy
        self.serial = ""
        self._lock = threading.Lock()
        self._runs: dict[int, subprocess.Popen] = {}  # in flight, by pid: what cancel() kills
        self._children: dict[int, subprocess.Popen] = {}  # long-lived, by pid: what close() kills
        self._cancelled: set[int] = set()  # runs cancel() killed, so _run raises Cancelled, not AdbError

    # ---- the two I/O seams (FakeAdb overrides exactly these) ---------------------------------------------------------
    def _run(self, argv: Sequence[str], timeout: float, stdin: bytes | None = None) -> Ran:
        """Run to completion as a tracked child. Timeout: the child is killed and AdbError raised. Killed by
        `cancel()`: Cancelled. A missing executable: NO_ADB."""
        with self._lock:  # held across the start, so a cancel() racing it cannot miss the child
            proc = self._popen(argv, subprocess.PIPE if stdin is not None else subprocess.DEVNULL, subprocess.PIPE)
            self._runs[proc.pid] = proc
        try:
            out, err = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise AdbError(f"{_name(argv)} timed out after {timeout:g} s") from None
        finally:
            with self._lock:
                self._runs.pop(proc.pid, None)
                cancelled = proc.pid in self._cancelled
                self._cancelled.discard(proc.pid)
        if cancelled:
            raise Cancelled(f"{_name(argv)} was stopped")
        return Ran(proc.returncode, out, err.decode("utf-8", "replace"))

    def _spawn(self, argv: Sequence[str]) -> Child:
        """Start a long-lived tracked child with stdout piped. Ended by `close()` or by the caller's `kill()`."""
        with self._lock:
            for pid in [pid for pid, c in self._children.items() if c.poll() is not None]:
                del self._children[pid]
            proc = self._popen(argv, subprocess.DEVNULL, subprocess.DEVNULL)
            self._children[proc.pid] = proc
        return proc

    def _popen(self, argv: Sequence[str], stdin: int, stderr: int) -> subprocess.Popen:
        try:
            return subprocess.Popen(list(argv), stdin=stdin, stdout=subprocess.PIPE, stderr=stderr)
        except FileNotFoundError:
            raise (NO_SCRCPY if argv[0] == self.scrcpy else NO_ADB) from None

    def cancel(self) -> None:
        """Any thread, idempotent: kill the `_run`s in flight (a push, a scan). Long-lived children stay. Stop."""
        with self._lock:
            for pid, proc in self._runs.items():
                self._cancelled.add(pid)
                proc.kill()

    def close(self) -> None:
        """Any thread, idempotent: kill every tracked child, long-lived ones too."""
        self.cancel()
        with self._lock:
            children, self._children = list(self._children.values()), {}
        for child in children:
            child.kill()
            try:
                child.wait(1)
            except subprocess.TimeoutExpired:
                pass

    # ---- argv --------------------------------------------------------------------------------------------------------
    def argv(self, *args: str) -> list[str]:
        """`adb -s SERIAL args...`."""
        if not self.serial:
            raise AdbError("no phone attached")
        return [self.exe, "-s", self.serial, *args]

    def sh(self, script: str, timeout: float = STATE_TIMEOUT_S) -> str:
        """`adb shell SCRIPT` -> its stdout. Non-zero exit: AdbError."""
        return _ok(self._run(self.argv("shell", script), timeout)).text

    # ---- the phone ---------------------------------------------------------------------------------------------------
    def devices(self) -> list[Device]:
        """`adb devices -l` (no serial), parsed. Starting the adb server is its only side effect."""
        return parse_devices(_ok(self._run([self.exe, "devices", "-l"], STATE_TIMEOUT_S)).text)

    def attach(self, serial: str) -> None:
        """Pick the phone every later call talks to. Idempotent for the same serial."""
        self.serial = serial

    def foreground(self) -> Foreground:
        """FOREGROUND_SCRIPT, parsed: the app in front (no label yet) and whether the lock screen is up."""
        # The exit code is not checked: a grep that matches nothing exits 1 and the other half still holds.
        ran = self._run(self.argv("shell", FOREGROUND_SCRIPT), STATE_TIMEOUT_S)
        return parse_foreground(ran.text, time.monotonic())

    def screen_size(self) -> Size:
        """SIZE_SCRIPT, parsed: the device's pixel size in its current rotation (degraded hands scale to it)."""
        ran = self._run(self.argv("shell", SIZE_SCRIPT), STATE_TIMEOUT_S)
        try:
            return parse_size(ran.text)
        except ValueError:
            raise AdbError(_last(ran) or "wm size printed no size") from None

    def list_apps(self) -> tuple[PhoneApp, ...]:
        """`scrcpy --serial=S --list-apps` (takes seconds; read once per link), parsed. The one source of labels."""
        if not self.serial:
            raise AdbError("no phone attached")
        ran = _ok(self._run([self.scrcpy, f"--serial={self.serial}", "--list-apps"], LIST_APPS_TIMEOUT_S))
        return parse_list_apps(f"{ran.text}\n{ran.err}")

    def launcher(self, package: str) -> str:
        """`cmd package resolve-activity --brief -c LAUNCHER PKG` -> the component "pkg/.Activity"."""
        component = parse_launcher(self.sh(launcher_script(package)))
        if component is None:
            raise AdbError(f"{package} has nothing to open")
        return component

    def start(self, component: str) -> None:
        """`am start -n COMPONENT`."""
        out = self.sh(start_script(component))
        error = next((line for line in out.splitlines() if line.startswith("Error")), None)
        if error is not None:  # am exits 0 on a missing activity
            raise AdbError(out.strip().splitlines()[-1])

    def key(self, name: str) -> None:
        """`input keyevent` for a PHONE_KEYS name: home, back, recents."""
        self.sh(key_script(name))

    def push(self, local: Path, remote: str, timeout: float = PUSH_TIMEOUT_S) -> None:
        """`adb push LOCAL REMOTE` (not a shell command). Cancelled when a stop kills it; the partial file stays and
        the caller removes it."""
        _ok(self._run(self.argv("push", str(local), remote), timeout))

    def screencap(self) -> bytes:
        """`adb exec-out screencap -j`: a JPEG of the screen (0.6-0.9 s). The degraded eyes."""
        ran = _ok(self._run(self.argv("exec-out", "screencap", "-j"), SCREENCAP_TIMEOUT_S))
        if not ran.out.startswith(b"\xff\xd8"):
            raise AdbError("screencap gave no JPEG")
        return ran.out

    def tap(self, x: int, y: int) -> None:
        """`input tap X Y` in device pixels. The degraded hands."""
        self.sh(f"input tap {int(x)} {int(y)}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int) -> None:
        """`input swipe X1 Y1 X2 Y2 MS` in device pixels: a drag, or a long press when both points are one."""
        self.sh(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")

    def text(self, ascii_text: str) -> None:
        """`input text` for ASCII only (adb maps nothing else). Spaces are sent as %s."""
        if not ascii_text.isascii():
            raise ValueError("input text takes ASCII only")
        self.sh(f"input text {shlex.quote(ascii_text.replace(' ', '%s'))}")

    def forward(self, socket_name: str) -> int:
        """`adb forward tcp:0 localabstract:NAME` -> the local port adb chose."""
        out = _ok(self._run(self.argv("forward", "tcp:0", f"localabstract:{socket_name}"), STATE_TIMEOUT_S)).text
        try:
            return int(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise AdbError(f"adb forward printed no port: {out.strip()!r}") from None

    def unforward(self, port: int) -> None:
        """`adb forward --remove tcp:PORT`. Idempotent: a forward already gone is not an error."""
        self._run(self.argv("forward", "--remove", f"tcp:{port}"), STATE_TIMEOUT_S)

    def spawn_shell(self, script: str) -> Child:
        """`adb shell SCRIPT` as a long-lived child (the scrcpy server, getevent)."""
        return self._spawn(self.argv("shell", script))

    def touch_node(self) -> str | None:
        """`getevent -pl`, parsed: the touchscreen's /dev/input/eventN, or None when the shell user cannot read it."""
        return parse_touch_node(self._run(self.argv("shell", "getevent -pl"), STATE_TIMEOUT_S).text)


def _name(argv: Sequence[str]) -> str:
    return " ".join(a for a in argv[:5] if a != "-s")


def _last(ran: Ran) -> str:
    """adb's own last line: stderr's, else stdout's."""
    for text in (ran.err, ran.text):
        rows = [r for r in text.strip().splitlines() if r.strip()]
        if rows:
            return rows[-1].strip()
    return ""


def _ok(ran: Ran) -> Ran:
    if ran.code != 0:
        raise AdbError(_last(ran) or f"exit {ran.code}")
    return ran


def start_script(component: str) -> str:
    return f"am start -n {shlex.quote(component)}"


def key_script(name: str) -> str:
    return f"input keyevent {PHONE_KEYS[name]}"


def launcher_script(package: str) -> str:
    return f"cmd package resolve-activity --brief -c {LAUNCHER} {shlex.quote(package)}"


# ---- parsers (pure, fixture-tested against fakes.py's frozen outputs) ------------------------------------------------
def parse_devices(text: str) -> list[Device]:
    """`adb devices -l` -> one Device per phone line; the banner and blank lines are skipped. A state other than
    device/unauthorized/offline is skipped too."""
    states = {s.value: s for s in DeviceState}
    found = []
    for line in text.splitlines():
        words = line.split()
        if len(words) < 2 or line.startswith(("List of devices", "*")) or words[1] not in states:
            continue
        model = next((w.removeprefix("model:") for w in words[2:] if w.startswith("model:")), "")
        found.append(Device(words[0], states[words[1]], model.replace("_", "-")))
    return found


_RESUMED = re.compile(r"\b(?:topResumedActivity|mResumedActivity|ResumedActivity)\s*[=:]\s*"
                      r"ActivityRecord\{\S+ u\d+ ([\w.]+)/([\w.$]+)")
_KEYGUARD = re.compile(r"\b(mKeyguardShowing|mDreamingLockscreen|mShowingLockscreen|isKeyguardShowing)=(true|false)\b")


def parse_foreground(text: str, mono: float) -> Foreground:
    """FOREGROUND_SCRIPT's output -> the topResumedActivity's package and activity (app None when the line is missing:
    screen off, a call failed) and `locked` from the keyguard line. The window manager's mKeyguardShowing decides
    when it is there; the policy's flags are the fallback (mDreamingLockscreen can stay true after an unlock)."""
    found = _RESUMED.search(text)
    app = PhoneApp(found[1], activity=found[2]) if found else None
    flags = {key: value == "true" for key, value in _KEYGUARD.findall(text)}
    locked = flags.pop("mKeyguardShowing") if "mKeyguardShowing" in flags else any(flags.values())
    return Foreground(app, locked, mono)


_SIZE = re.compile(r"(Physical|Override) size:\s*(\d+)x(\d+)")
_ROTATION = re.compile(r"SurfaceOrientation:\s*(\d)|orientation=(?:ROTATION_)?(\d+)")


def parse_size(text: str) -> Size:
    """SIZE_SCRIPT's output -> the device size in its current rotation. "Override size" wins over "Physical size";
    SurfaceOrientation 1 or 3 (or a viewport's orientation=1/3, ROTATION_90/270) swaps width and height."""
    sizes = {kind: Size(int(w), int(h)) for kind, w, h in _SIZE.findall(text)}
    size = sizes.get("Override") or sizes.get("Physical")
    if size is None:
        raise ValueError("no size in wm size's output")
    turn = _ROTATION.search(text)
    quarter = int(turn[1] or turn[2]) if turn else 0
    if quarter in (90, 270):
        quarter //= 90
    return Size(size.height, size.width) if quarter in (1, 3) else size


_APP = re.compile(r"^ [*-] (.*?\S) {2,}([A-Za-z][\w.]*)$")
_LONG_APP = re.compile(r"^ [*-] (.*\S)$")
_PACKAGE_ONLY = re.compile(r"^ {20,}([A-Za-z][\w.]*)$")


def parse_list_apps(text: str) -> tuple[PhoneApp, ...]:
    """`scrcpy --list-apps` output -> apps. Lines are " * Label<pad>package" (system) or " - Label<pad>package"; a
    label of 30 or more characters puts the package on the next line, indented. scrcpy's own log lines are skipped."""
    rows = text.splitlines()
    apps = []
    for i, row in enumerate(rows):
        after = _PACKAGE_ONLY.match(rows[i + 1]) if i + 1 < len(rows) else None
        if after and (long := _LONG_APP.match(row)):
            apps.append(PhoneApp(after[1], long[1]))
        elif found := _APP.match(row):
            apps.append(PhoneApp(found[2], found[1]))
    return tuple(apps)


_COMPONENT = re.compile(r"[A-Za-z][\w.]*/[\w.$]+")


def parse_launcher(text: str) -> str | None:
    """`cmd package resolve-activity --brief` output -> its last line when it is a component ("pkg/.Activity")."""
    rows = text.strip().splitlines()
    last = rows[-1].strip() if rows else ""
    return last if _COMPONENT.fullmatch(last) else None


def parse_touch_node(text: str) -> str | None:
    """`getevent -pl` -> the /dev/input/eventN that reports ABS_MT_POSITION_X and has INPUT_PROP_DIRECT."""
    for block in re.split(r"^add device \d+: ", text, flags=re.M)[1:]:
        node = block.split("\n", 1)[0].strip()
        if "ABS_MT_POSITION_X" in block and "INPUT_PROP_DIRECT" in block:
            return node
    return None


def finger_down(line: str) -> bool:
    """One `getevent -lq NODE` line is a finger touching down: `EV_KEY BTN_TOUCH DOWN`, or an ABS_MT_TRACKING_ID that is
    not ffffffff. Moves and lifts are not a takeover (as mouse motion is not on the laptop)."""
    words = line.split()[-3:]  # without a node, getevent puts "/dev/input/eventN:" first
    if len(words) != 3:
        return False
    kind, code, value = words
    return (kind == "EV_KEY" and code == "BTN_TOUCH" and value == "DOWN") or \
        (kind == "EV_ABS" and code == "ABS_MT_TRACKING_ID" and value != "ffffffff")


def lines(child: Child) -> Iterator[str]:
    """A child's stdout as text lines until it ends."""
    if child.stdout is None:
        return
    for raw in iter(child.stdout.readline, b""):
        yield raw.decode("utf-8", "replace").rstrip("\r\n")
