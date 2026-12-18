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
import logging
import re
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Callable, Iterator, Protocol, Sequence

from ._wire import Size
from .apps import Foreground, PhoneApp

log = logging.getLogger(__name__)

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
# The phone's name as the user set it (Settings > About phone), then its Bluetooth name, then its model. `settings get`
# prints "null" for a name never set.
NAME_SCRIPT = (f"settings get global device_name; echo {MARK}; settings get secure bluetooth_name; echo {MARK}; "
               "getprop ro.product.model")
# The screen's rounded corners as the window manager's insets hold them, in its current rotation (InsetsState.dump, in
# `dumpsys window displays`): "mRoundedCorners=RoundedCorners{[RoundedCorner{position=TopLeft, radius=108,
# center=Point(108, 108)}, ...]}" (RoundedCorner#toString, Point#toString). Each centre lies the radius in from the
# edges its corner meets, so the corners also give the screen's size. A phone that declares none prints radius=0 at
# Point(0, 0). Unverified on One UI 8.
CORNER_SCRIPT = "dumpsys window displays | grep -m1 mRoundedCorners="
LIST_APPS_TIMEOUT_S = 30.0
CONNECT_TIMEOUT_S = 5.0  # `adb connect` to an address nobody answers at waits on TCP; the phone call waits no longer
TLS = "_adb-tls-connect._tcp"  # the mDNS service a phone's Wireless debugging advertises, its connect port in it
# Over Wi-Fi both video streams (our server's and the mirror's) are lighter than over USB, where they stay at scrcpy's
# defaults (8 Mbps, our server at cfg.phone_max_size). scrcpy's own docs (doc/connection.md, TCP/IP) suggest lowering
# both on a wireless link and give 2 Mbps at 800 px as the example for a poor one; Do It keeps more, because the model
# reads small text in the picture: half the USB rate each, so the two streams together carry what one does over USB,
# and a long edge of 1280 (591x1280 on a 20:9 phone).
WIFI_BIT_RATE = 4_000_000
WIFI_MAX_SIZE = 1280
REJOIN_FIRST_S, REJOIN_MAX_S = 2.0, 30.0  # between `adb connect` tries to a phone that dropped off: doubling, capped
SCREENCAP_TIMEOUT_S = 10.0
UI_DUMP_TIMEOUT_S = 1.0
UI_LOOK_TIMEOUT_S = 0.45
UI_DUMP_SCRIPT = "uiautomator dump /data/local/tmp/do-it-ui.xml >/dev/null 2>&1 && cat /data/local/tmp/do-it-ui.xml"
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
                       "plug the phone in by USB and turn on USB debugging in Developer options (if it is greyed out, "
                       "turn off Auto Blocker in Settings > Security and privacy), or pair it once over Wi-Fi and turn "
                       "on Wireless debugging, with the phone and the laptop on the same Wi-Fi")
NO_WIFI = Unavailable("the phone dropped off Wi-Fi",
                      "turn on Wireless debugging on the phone (Developer options), with the phone and the laptop on the "
                      "same Wi-Fi, or plug it in by USB")
UNAUTHORIZED = Unavailable("the phone has not allowed this laptop",
                           'unlock the phone and tap Allow on "Allow USB debugging?" (tick Always allow)')
OFFLINE = Unavailable("the phone is connected but not answering", "unplug the phone and plug it in again")
OFFLINE_WIFI = Unavailable("the phone is on Wi-Fi but not answering",
                           "turn Wireless debugging off and on again on the phone, with the phone and the laptop on the "
                           "same Wi-Fi")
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

    @property
    def wifi(self) -> bool:
        return on_wifi(self.serial)


def on_wifi(serial: str) -> bool:
    """A network serial: IP:PORT (`adb connect`), or the mDNS service name adb's auto-connect gives a paired phone
    ("adb-<serial>-<random>._adb-tls-connect._tcp"). A USB serial, or an emulator's "emulator-5554", has neither."""
    return ":" in serial or TLS in serial


def mdns_serialno(name: str) -> str:
    """The phone's own serial (ro.serialno) in its Wireless debugging service name "adb-R5CX...-AbCdEf", with or
    without the service type after it; "" for any other name."""
    found = re.fullmatch(r"adb-(.+)-[^-.]+", name.split(".", 1)[0])
    return found[1] if found else ""


def choose(devices: list[Device], serialno: Callable[[str], str], wifi_last: bool) -> Device:
    """The one phone to link among `adb devices -l`. Several ready serials that are one phone (its USB serial, an
    IP:PORT, an mDNS name: `serialno` tells) are that phone, over USB when it is plugged in (faster). With none ready,
    the reason and the fix for the states there are; `wifi_last`: the last link was over Wi-Fi, so NO_WIFI's fix."""
    ready = [d for d in devices if d.state is DeviceState.READY]
    if len(ready) > 1 and len({serialno(d.serial) for d in ready}) > 1:
        raise SEVERAL
    if ready:
        return min(ready, key=lambda d: d.wifi)
    states = {d.state for d in devices}
    if DeviceState.UNAUTHORIZED in states:
        raise UNAUTHORIZED
    if DeviceState.OFFLINE in states:
        raise OFFLINE_WIFI if all(d.wifi for d in devices if d.state is DeviceState.OFFLINE) else OFFLINE
    raise NO_WIFI if wifi_last else NO_PHONE


@dataclass
class Rejoin:
    """The phone Do It linked last, so when it drops off Wi-Fi it is asked back with `adb connect`: at the address its
    Wireless debugging advertises now (`adb mdns services`: the TLS service named after its serial; the port changes
    each time Wireless debugging is turned on), else at the IP:PORT it last had. Only that phone, and only as a
    transport the phone already trusts: Wireless debugging refuses a laptop it never paired with (its key fails the TLS
    handshake), so this never pairs and never answers a prompt.
    adb 37 auto-connects a paired phone it sees on mDNS (ADB_MDNS_AUTO_CONNECT, default adb-tls-connect); this covers
    a phone adb gave up on while it was away. At most one try per `wait`, doubling to REJOIN_MAX_S; a link resets it."""
    serialno: str = ""
    address: str = ""  # its last IP:PORT; "" when it was on USB or named by mDNS
    wifi: bool = False  # the last link was over Wi-Fi
    wait: float = 0.0  # 0: the next try is now
    at: float = 0.0  # time.monotonic() before which no try is made

    def linked(self, device: Device, serialno: str) -> None:
        self.serialno, self.wifi, self.wait, self.at = serialno, device.wifi, 0.0, 0.0
        self.address = device.serial if device.wifi and TLS not in device.serial else ""

    def attempt(self, adb: Adb, now: float) -> bool:
        """`adb connect` the last phone where it may be now. True when adb says it is connected. Blocking."""
        if not self.serialno or now < self.at:
            return False
        self.wait = min(self.wait * 2, REJOIN_MAX_S) if self.wait else REJOIN_FIRST_S
        self.at = now + self.wait
        try:
            services = adb.services()
        except AdbError as exc:
            log.info("adb lists no mDNS services: %s", exc)
            services = []
        here = [address for name, kind, address in services if kind == TLS and mdns_serialno(name) == self.serialno]
        return any(adb.connect(a) for a in dict.fromkeys([*here, self.address]) if a)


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

    @property
    def wifi(self) -> bool:
        """The attached phone is reached over the network, so the video streams are the lighter ones."""
        return on_wifi(self.serial)

    def serialno(self, serial: str) -> str:
        """The phone's own serial behind an adb serial, which tells one phone on two transports: a USB serial is it, an
        mDNS name carries it, an IP:PORT is asked (`getprop ro.serialno`). The adb serial itself when that fails."""
        if not on_wifi(serial):
            return serial
        if found := mdns_serialno(serial):
            return found
        ran = self._run([self.exe, "-s", serial, "shell", "getprop ro.serialno"], STATE_TIMEOUT_S)
        return ran.text.strip() if ran.code == 0 and ran.text.strip() else serial

    def services(self) -> list[tuple[str, str, str]]:
        """`adb mdns services` (no serial), parsed: (name, service type, IP:PORT) per service adb sees on the LAN."""
        return parse_mdns_services(_ok(self._run([self.exe, "mdns", "services"], STATE_TIMEOUT_S)).text)

    def connect(self, address: str) -> bool:
        """`adb connect ADDRESS` (no serial): adb's own reply says whether it is connected now. Never pairs: a phone
        that has not paired with this laptop refuses, and that is False."""
        try:
            ran = self._run([self.exe, "connect", address], CONNECT_TIMEOUT_S)
        except AdbError as exc:
            log.info("adb connect %s: %s", address, exc)
            return False
        return re.search(r"^(already )?connected to ", ran.text, re.M) is not None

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

    def name(self) -> str:
        """NAME_SCRIPT, parsed: "Ravi's S26 Ultra", or "" when the phone names itself nothing."""
        # The exit code is not checked: one `settings` that fails leaves the others' lines.
        return parse_name(self._run(self.argv("shell", NAME_SCRIPT), STATE_TIMEOUT_S).text)

    def corner(self) -> float | None:
        """CORNER_SCRIPT, parsed: the screen's corner radius as a share of its shorter side, or None when it declares
        none."""
        return parse_corner(self._run(self.argv("shell", CORNER_SCRIPT), STATE_TIMEOUT_S).text)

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

    def ui_dump(self, timeout: float = UI_DUMP_TIMEOUT_S) -> str | None:
        """`uiautomator dump` XML of the screen in front; "" on non-zero exit, None on timeout/failure."""
        try:
            return self.sh(UI_DUMP_SCRIPT, timeout=timeout)
        except AdbError:
            return None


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
def parse_mdns_services(text: str) -> list[tuple[str, str, str]]:
    """`adb mdns services` -> (name, service type without a trailing dot, IP:PORT) per line of three words; its banner
    is skipped."""
    rows = [line.split() for line in text.splitlines()]
    return [(name, kind.rstrip("."), address) for name, kind, address in (r for r in rows if len(r) == 3)
            if ":" in address]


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


def parse_name(text: str) -> str:
    """NAME_SCRIPT's output -> its first part that is set ("null" is not), or ""."""
    return next((n for part in text.split(f"\n{MARK}\n") if (n := part.strip()) and n != "null"), "")


_CORNER = re.compile(r"RoundedCorner\{position=\w+, radius=(\d+), center=Point\((\d+), (\d+)\)\}")


def parse_corner(text: str) -> float | None:
    """CORNER_SCRIPT's output -> the largest corner radius as a share of the screen's shorter side (the same share in
    either rotation), or None when no corner is rounded."""
    corners = [(int(r), int(x), int(y)) for r, x, y in _CORNER.findall(text) if int(r) > 0]
    if not corners:
        return None
    radius = max(r for r, _, _ in corners)
    short = min(max(x + r for r, x, _ in corners), max(y + r for r, _, y in corners))
    return radius / short if short > 2 * radius else None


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
