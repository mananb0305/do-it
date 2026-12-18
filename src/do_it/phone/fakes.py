"""Fakes that run the whole phone path with no phone, no adb and no scrcpy. Shared test infrastructure.

They sit exactly on the package's seams, so every parser, planner, policy and gate above them is the production one:

    Adb._run / Adb._spawn / cancel / close  ->  FakeAdb    an output table keyed by command; records every call
    _link.Link                              ->  FakeLink   pictures of a FakePhone (or a script); records messages
    the phone itself                        ->  FakePhone  a screen graph with labelled buttons

FakePhone's default graph is the reel flow: Home -> Instagram -> Create -> Reel -> Gallery -> Edit -> Next -> Share.
Each screen is a package and activity (what a foreground read reports) and buttons with rects in phone frame pixels.
A tap inside a button follows its edge; the Edit screen has a preview rect that changes every tick (a playing video).

The adb outputs are the documented formats of each tool (adb 1.0.41, Android 16, scrcpy 5.1 --list-apps), not yet
recorded from the S26: once `pytest -m phone` records them, replace the constants below with the recorded text.
"""
from __future__ import annotations

import io
import os
import shlex
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator, Mapping, Sequence

from PIL import Image, ImageDraw

from ._adb import CORNER_SCRIPT, FOREGROUND_SCRIPT, MARK, NAME_SCRIPT, PHONE_KEYS, SIZE_SCRIPT, UI_DUMP_SCRIPT, Adb, Ran
from ._link import LinkFailed, Picture
from ._wire import DOWN, MOVE, UP, Key, Message, Paste, Scroll, Size, Text, Touch

SERIAL = "R5CX00FAKE"
MODEL = "SM-S948B"
NAME = "Galaxy S26 Ultra"  # the name a Samsung phone gives itself until the user renames it
DEVICE_SIZE = Size(1440, 3120)  # the S26 Ultra's panel
CORNER_RADIUS = 108  # panel pixels: made up, the S26's own is not recorded
SIZE = Size(720, 1560)  # the phone frame (what the model sees and taps in): the panel at half size
SLOP = 12  # frame pixels a finger may move and still be a tap
LAUNCHER = "com.sec.android.app.launcher"

Box = tuple[int, int, int, int]  # x, y, w, h in frame pixels


@dataclass(frozen=True)
class Button:
    label: str
    rect: Box
    to: str | None = None  # the screen a tap leads to; None: it stays (a text field)

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.rect
        return x + w // 2, y + h // 2

    def contains(self, x: float, y: float) -> bool:
        bx, by, w, h = self.rect
        return bx <= x < bx + w and by <= y < by + h


@dataclass(frozen=True)
class Screen:
    name: str
    package: str
    activity: str
    buttons: tuple[Button, ...] = ()
    moving: Box | None = None  # a rect whose pixels change every tick


def reel_flow() -> dict[str, Screen]:
    """The flagship flow, plus an off-limits app (PhonePe) reachable from Home for the fence tests."""
    ig = "com.instagram.android"
    screens = [
        Screen("home", LAUNCHER, ".activities.LauncherActivity",
               (Button("Instagram", (60, 1200, 160, 160), "instagram"), Button("PhonePe", (280, 1200, 160, 160), "phonepe"))),
        Screen("instagram", ig, ".activity.MainTabActivity", (Button("Create", (300, 1440, 120, 100), "create"),)),
        Screen("create", ig, ".creation.activity.MediaCaptureActivity", (Button("Reel", (260, 700, 200, 100), "reel"),)),
        Screen("reel", ig, ".creation.activity.MediaCaptureActivity", (Button("Gallery", (40, 1400, 120, 120), "gallery"),)),
        Screen("gallery", ig, ".creation.activity.MediaCaptureActivity", (Button("Edit", (540, 80, 160, 80), "edit"),)),
        Screen("edit", ig, ".creation.activity.ClipsEditorActivity", (Button("Next", (540, 1440, 160, 90), "share"),),
               moving=(60, 200, 600, 1000)),
        Screen("share", ig, ".creation.activity.ShareActivity",
               (Button("Write a caption", (40, 300, 640, 120)), Button("Share", (40, 1420, 640, 110), "posted"))),
        Screen("posted", ig, ".activity.MainTabActivity", ()),
        Screen("phonepe", "com.phonepe.app", ".ui.activity.Navigator_MainActivity", (Button("Pay", (40, 1300, 640, 120)),)),
    ]
    return {s.name: s for s in screens}


APPS: dict[str, tuple[str, bool]] = {  # package -> (label, system app): what `scrcpy --list-apps` prints
    "com.android.settings": ("Settings", True),
    LAUNCHER: ("One UI Home", True),
    "com.instagram.android": ("Instagram", False),
    "com.whatsapp": ("WhatsApp", False),
    "com.phonepe.app": ("PhonePe", False),
}


# ---- frozen outputs (documented formats) ------------------------------------------------------------------------------
def devices_text(serial: str, state: str, model: str = MODEL) -> str:
    """`adb devices -l` for one phone in `state` ("device", "unauthorized", "offline"), or none ("none")."""
    head = "List of devices attached\n"
    if state == "none":
        return head + "\n"
    if state == "device":
        return head + f"{serial}               device usb:1-2 product:pa3qxxx model:{model.replace('-', '_')} device:pa3q transport_id:3\n\n"
    return head + f"{serial}               {state} usb:1-2 transport_id:3\n\n"


def foreground_text(package: str, activity: str, locked: bool = False) -> str:
    """FOREGROUND_SCRIPT's output."""
    return (f"  topResumedActivity=ActivityRecord{{8c1f2a3 u0 {package}/{activity} t412}}\n{MARK}\n"
            f"    mShowingDream=false mDreamingLockscreen={'true' if locked else 'false'} mDreamingSleepToken=null\n")


def corners_text(top: int = CORNER_RADIUS, bottom: int | None = None, size: Size = DEVICE_SIZE) -> str:
    """CORNER_SCRIPT's output: InsetsState's line, each centre where RoundedCorners.createRoundedCorner puts it."""
    bottom = top if bottom is None else bottom
    w, h = size
    corners = [("TopLeft", top, top, top), ("TopRight", top, w - top, top),
               ("BottomRight", bottom, w - bottom, h - bottom), ("BottomLeft", bottom, bottom, h - bottom)]
    return ("      mRoundedCorners=RoundedCorners{["
            + ", ".join(f"RoundedCorner{{position={p}, radius={r}, center=Point({x if r else 0}, {y if r else 0})}}"
                        for p, r, x, y in corners) + "]}\n")


def size_text(size: Size = DEVICE_SIZE, orientation: int = 0) -> str:
    """SIZE_SCRIPT's output."""
    return f"Physical size: {size.width}x{size.height}\n{MARK}\n      SurfaceOrientation: {orientation}\n"


def list_apps_text(apps: Mapping[str, tuple[str, bool]] = APPS) -> str:
    """`scrcpy --list-apps` as scrcpy 5.1 prints it (server/.../LogUtils.java buildAppListMessage): system apps first,
    then by label; a label of 30 or more characters puts the package on its own line."""
    out = ["scrcpy 5.1 <https://github.com/Genymobile/scrcpy>", "INFO: ADB device found:",
           f"INFO:     -->   (usb)  {SERIAL}                        device  {MODEL}",
           "[server] INFO: List of apps:"]
    for package, (label, system) in sorted(apps.items(), key=lambda kv: (not kv[1][1], kv[1][0], kv[0])):
        pad = 30 - len(label)
        tail = " " * pad if pad > 0 else "\n   " + " " * 30
        out.append(f" {'*' if system else '-'} {label}{tail} {package}")
    return "\n".join(out) + "\n"


GETEVENT_PL = """add device 1: /dev/input/event2
  name:     "gpio_keys"
  events:
    KEY (0001): KEY_VOLUMEDOWN        KEY_VOLUMEUP          KEY_POWER
  input props:
    <none>
add device 2: /dev/input/event4
  name:     "sec_touchscreen"
  events:
    KEY (0001): KEY_WAKEUP            BTN_TOUCH             BTN_TOOL_FINGER
    ABS (0003): ABS_MT_SLOT           : value 0, min 0, max 9, fuzz 0, flat 0, resolution 0
                ABS_MT_TOUCH_MAJOR    : value 0, min 0, max 255, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_X     : value 0, min 0, max 4095, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y     : value 0, min 0, max 4095, fuzz 0, flat 0, resolution 0
                ABS_MT_TRACKING_ID    : value 0, min 0, max 65535, fuzz 0, flat 0, resolution 0
  input props:
    INPUT_PROP_DIRECT
"""
TOUCH_NODE = "/dev/input/event4"
# `getevent -lq /dev/input/event4` for one finger down and up (with a node given, lines carry no device prefix).
FINGER_LINES = (
    "EV_ABS       ABS_MT_TRACKING_ID   00000a1b",
    "EV_KEY       BTN_TOUCH            DOWN",
    "EV_ABS       ABS_MT_POSITION_X    000007d0",
    "EV_ABS       ABS_MT_POSITION_Y    00000c80",
    "EV_SYN       SYN_REPORT           00000000",
    "EV_ABS       ABS_MT_TRACKING_ID   ffffffff",
    "EV_KEY       BTN_TOUCH            UP",
    "EV_SYN       SYN_REPORT           00000000",
)
SCAN_TEXT = "Result: Bundle[{uri=content://media/external_primary/video/media/1000000042}]\n"
FORWARD_PORT = 38123


# ---- the phone ---------------------------------------------------------------------------------------------------------
class FakeChild:
    """A spawned process for FakeAdb: stdout is a real pipe, so a reader thread blocks and wakes as on a real child.
    `feed` writes lines; `kill` closes the pipe (the reader sees EOF)."""
    _pids = iter(range(70000, 1 << 30))

    def __init__(self, cmd: str) -> None:
        self.cmd, self.pid = cmd, next(FakeChild._pids)
        r, self._w = os.pipe()
        self.stdout: io.BufferedReader = os.fdopen(r, "rb")
        self._lock = threading.Lock()
        self._code: int | None = None
        self.waited = False

    def feed(self, lines: Sequence[str]) -> None:
        with self._lock:
            if self._code is None:
                os.write(self._w, "".join(f"{line}\n" for line in lines).encode())

    def poll(self) -> int | None:
        return self._code

    def wait(self, timeout: float | None = None) -> int | None:
        """Reaps the child: `waited` is set, so a test sees no zombie was left."""
        self.waited = True
        return self._code

    def kill(self) -> None:
        with self._lock:
            if self._code is None:
                self._code = -9
                os.close(self._w)


class FakePhone:
    """The fake device. Tests drive it through FakeLink (touches, keys, pastes) and FakeAdb (launches, keys, files),
    change it between acts (`locked`, `state`, `go`), and read what happened (`taps`, `touches`, `pastes`, `files`).
    Thread safe: one lock; `changed` is notified on every screen change and tick."""

    def __init__(self, screens: Mapping[str, Screen] | None = None, start: str = "home", size: Size = SIZE,
                 serial: str = SERIAL, model: str = MODEL, apps: Mapping[str, tuple[str, bool]] = APPS,
                 name: str = NAME) -> None:
        self.screens = dict(screens if screens is not None else reel_flow())
        self.size, self.serial, self.model, self.apps, self.name = size, serial, model, dict(apps), name
        self.current, self.history = start, [start]
        self.state = "device"  # what `adb devices` says: device, unauthorized, offline, none
        self.locked = False
        self.version = 0  # bumps on every screen change
        self.ticks = 0  # bumps on every tick: the moving rect's frame
        self.taps: list[str] = []  # labels of the buttons tapped, in order
        self.swipes: list[tuple[tuple[int, int], tuple[int, int]]] = []
        self.touches: list[Touch] = []
        self.keys: list[Key] = []
        self.pressed: list[str] = []  # home, back, recents (adb ops); a key code ("66", "113 29") from the degraded hands
        self.texts: list[str] = []
        self.pastes: list[str] = []
        self.clipboard = ""
        self.files: dict[str, int] = {}  # remote path -> bytes
        self.scanned: list[str] = []
        self.watchers: list[FakeChild] = []  # getevent children: a finger is written to them
        self.changed = threading.Condition()
        self._down: tuple[int, int] | None = None

    @property
    def screen(self) -> Screen:
        return self.screens[self.current]

    @property
    def posted(self) -> bool:
        return self.current == "posted"

    def button(self, label: str) -> Button:
        """The button with this label on the current screen (KeyError when there is none)."""
        for b in self.screen.buttons:
            if b.label == label:
                return b
        raise KeyError(f"no {label!r} on {self.current}")

    def go(self, name: str) -> None:
        with self.changed:
            if name != self.current:
                self.current = name
                self.history.append(name)
                self.version += 1
            self.changed.notify_all()

    def tick(self) -> None:
        """One frame of time: the moving rect changes."""
        with self.changed:
            self.ticks += 1
            self.changed.notify_all()

    def tap(self, x: float, y: float) -> Button | None:
        """A finger tap at frame pixels: the button under it, which is followed. None: nothing there."""
        hit = next((b for b in self.screen.buttons if b.contains(x, y)), None)
        if hit is not None:
            self.taps.append(hit.label)
            if hit.to is not None:
                self.go(hit.to)
        return hit

    def launch(self, package: str) -> None:
        """`am start` of the package's launcher: its first screen in the graph."""
        name = next((s.name for s in self.screens.values() if s.package == package), None)
        if name is None:
            raise KeyError(package)
        self.go(name)

    def press(self, name: str) -> None:
        """An Android key over adb: home, back, recents."""
        self.pressed.append(name)
        if name == "home":
            self.go(next(s.name for s in self.screens.values() if s.package == LAUNCHER))
        elif name == "back" and len(self.history) > 1:
            with self.changed:
                self.history.pop()
                self.current = self.history[-1]
                self.version += 1
                self.changed.notify_all()

    def receive(self, m: Message) -> None:
        """A control message from Do It's hands. DOWN then UP within SLOP is a tap; further apart is a swipe."""
        if isinstance(m, Touch):
            self.touches.append(m)
            if m.action == DOWN:
                self._down = (m.x, m.y)
            elif m.action == UP and self._down is not None:
                (x0, y0), self._down = self._down, None
                if abs(m.x - x0) <= SLOP and abs(m.y - y0) <= SLOP:
                    self.tap(x0, y0)
                else:
                    self.swipes.append(((x0, y0), (m.x, m.y)))
            elif m.action == MOVE and self._down is None:
                raise AssertionError("a MOVE with no finger down")
        elif isinstance(m, Key):
            self.keys.append(m)
        elif isinstance(m, Text):
            self.texts.append(m.text)
        elif isinstance(m, Paste):
            self.clipboard = m.text
            self.pastes.append(m.text)
        elif isinstance(m, Scroll):
            self.swipes.append(((m.x, m.y), (m.x + int(m.h), m.y + int(m.v))))

    def finger(self) -> None:
        """The USER's finger on the glass: a down and up burst on every getevent child (what TouchWatch reads)."""
        for w in list(self.watchers):
            w.feed(FINGER_LINES)

    def foreground(self) -> str:
        """FOREGROUND_SCRIPT's output for the current screen."""
        s = self.screen
        return foreground_text(s.package, s.activity, self.locked)

    def ui_xml(self) -> str:
        """UI_DUMP_SCRIPT's XML for the current screen, scaled to device pixels."""
        from html import escape

        s = self.screen
        sx, sy = DEVICE_SIZE.width / self.size.width, DEVICE_SIZE.height / self.size.height
        nodes = []
        for b in s.buttons:
            x1, y1 = round(b.rect[0] * sx), round(b.rect[1] * sy)
            x2, y2 = round((b.rect[0] + b.rect[2]) * sx), round((b.rect[1] + b.rect[3]) * sy)
            cls = "android.widget.EditText" if "caption" in b.label.lower() else "android.widget.Button"
            editable = "true" if "EditText" in cls else "false"
            nodes.append(
                f'<node class="{cls}" text="{escape(b.label)}" content-desc="" '
                f'clickable="true" enabled="true" focusable="{editable}" focused="false" '
                f'scrollable="false" password="false" checked="false" '
                f'bounds="[{x1},{y1}][{x2},{y2}]" />'
            )
        return (f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<hierarchy rotation="0"><node bounds="[0,0][{DEVICE_SIZE.width},{DEVICE_SIZE.height}]">'
                + "".join(nodes) + "</node></hierarchy>")

    def picture(self, mono: float = 0.0) -> Picture:
        """The current screen as a JPEG: a title, each button as a labelled box, the moving rect shaded by tick."""
        s, w, h = self.screen, self.size.width, self.size.height
        img = Image.new("RGB", (w, h), (250, 250, 250))
        d = ImageDraw.Draw(img)
        d.text((20, 20), s.name, fill=(0, 0, 0))
        if s.moving is not None:
            x, y, mw, mh = s.moving
            shade = (self.ticks * 37) % 200
            d.rectangle((x, y, x + mw - 1, y + mh - 1), fill=(shade, 80, 255 - shade))
        for b in s.buttons:
            x, y, bw, bh = b.rect
            d.rectangle((x, y, x + bw - 1, y + bh - 1), fill=(220, 220, 220), outline=(40, 40, 40))
            d.text((x + 8, y + bh // 2 - 6), b.label, fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        return Picture(buf.getvalue(), self.size, mono)

    def to_frame(self, x: int, y: int) -> tuple[int, int]:
        """Device pixels (adb input) -> frame pixels."""
        return x * self.size.width // DEVICE_SIZE.width, y * self.size.height // DEVICE_SIZE.height


# ---- the link -----------------------------------------------------------------------------------------------------------
class FakeLink:
    """_link.Link over a FakePhone, or over a fixed script of pictures, or both (the script first).
    `pictures()` yields the phone's picture now and again on every screen change or tick, until `close()`. With no
    phone it ends after the script, as a link that died. `send` records the message and hands it to the phone."""

    def __init__(self, phone: FakePhone | None = None, script: Sequence[Picture] = ()) -> None:
        self.phone, self.script = phone, list(script)
        self.sent: list[Message] = []
        self._size: Size | None = phone.size if phone is not None and not script else None  # as an opened ScrcpyLink
        self._closed = threading.Event()

    @property
    def size(self) -> Size | None:
        return self._size

    @property
    def alive(self) -> bool:
        return not self._closed.is_set()

    def pictures(self) -> Iterator[Picture]:
        for p in self.script:
            if self._closed.is_set():
                return
            self._size = p.size
            yield p
        if self.phone is None:
            return
        seen: tuple[int, int] | None = None
        while True:
            with self.phone.changed:
                self.phone.changed.wait_for(lambda: self._closed.is_set() or self._stamp() != seen)
                if self._closed.is_set():
                    return
                seen = self._stamp()
            p = self.phone.picture(time.monotonic())
            self._size = p.size
            yield p

    def _stamp(self) -> tuple[int, int]:
        return self.phone.version, self.phone.ticks

    def send(self, m: Message) -> None:
        if self._closed.is_set():
            raise LinkFailed("the phone link is down")
        self.sent.append(m)
        if self.phone is not None:
            self.phone.receive(m)

    def close(self) -> None:
        self._closed.set()
        if self.phone is not None:
            with self.phone.changed:
                self.phone.changed.notify_all()


# ---- adb ----------------------------------------------------------------------------------------------------------------
Answer = str | bytes | Ran
Respond = Answer | Callable[[list[str]], Answer]


class FakeAdb(Adb):
    """Adb with its I/O seams answered from a table, so Adb's real helpers and parsers run against it.

    A command is the argv without the transport prefix ("adb -s SERIAL", "scrcpy --serial=SERIAL"), joined by spaces:
    "shell wm size; ...", "push /home/u/goa.mp4 /sdcard/...", "scrcpy --list-apps". The table maps a command prefix to
    an answer (text, bytes or a Ran) or to a callable taking the argv's args (shell scripts already shlex-split after
    "shell"); the longest matching prefix wins. `table` entries override the defaults, which answer from `phone`.
    An unscripted command raises AssertionError, so a new adb call cannot slip in untested. `calls` records every
    command in order; `cancels` counts cancel() calls."""

    def __init__(self, phone: FakePhone | None = None, table: Mapping[str, Respond] | None = None) -> None:
        super().__init__()
        self.phone = phone or FakePhone()
        self.table: dict[str, Respond] = {**self._defaults(), **(table or {})}
        self.calls: list[str] = []
        self.children: list[FakeChild] = []
        self.cancels = 0

    def command(self, argv: Sequence[str]) -> tuple[str, list[str]]:
        args = list(argv)
        if args[:1] == [self.exe]:
            args = args[1:]
            if args[:1] == ["-s"]:
                args = args[2:]
        elif args[:1] == [self.scrcpy]:
            args = ["scrcpy", *(a for i, a in enumerate(args[1:], 1)
                                 if not a.startswith("--serial=") and a != "--serial" and args[i - 1] != "--serial")]
        if args[:1] == ["shell"] and len(args) == 2:
            return f"shell {args[1]}", ["shell", *shlex.split(args[1])]
        return " ".join(args), args

    def _answer(self, argv: Sequence[str]) -> tuple[str, Answer]:
        cmd, args = self.command(argv)
        self.calls.append(cmd)
        keys = [k for k in self.table if cmd == k or cmd.startswith(k)]
        if not keys:
            raise AssertionError(f"unscripted adb call: {cmd}")
        respond = self.table[max(keys, key=len)]
        return cmd, respond(args) if callable(respond) else respond

    def _run(self, argv: Sequence[str], timeout: float, stdin: bytes | None = None) -> Ran:
        _, out = self._answer(argv)
        if isinstance(out, Ran):
            return out
        return Ran(0, out if isinstance(out, bytes) else out.encode(), "")

    def _spawn(self, argv: Sequence[str]) -> FakeChild:
        cmd, _ = self.command(argv)
        self.calls.append(cmd)
        child = FakeChild(cmd)
        self.children.append(child)
        if cmd.startswith("shell getevent"):
            self.phone.watchers.append(child)
        return child

    def cancel(self) -> None:
        self.cancels += 1

    def close(self) -> None:
        for c in self.children:
            c.kill()

    def _defaults(self) -> dict[str, Respond]:
        p = self.phone

        def launcher(args: list[str]) -> Answer:
            package = args[-1]
            screen = next((s for s in p.screens.values() if s.package == package), None)
            if screen is None:
                return Ran(0, b"No activity found\n", "")
            return f"priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\n{package}/{screen.activity}\n"

        def start(args: list[str]) -> Answer:
            component = args[-1]
            p.launch(component.split("/", 1)[0])
            return f"Starting: Intent {{ cmp={component} }}\n"

        def key(args: list[str]) -> Answer:
            name = next((n for n, code in PHONE_KEYS.items() if code == args[-1]), None)
            if name is None:  # the degraded hands press keys by number
                p.pressed.append(" ".join(args[3:]))
            else:
                p.press(name)
            return ""

        def tap(args: list[str]) -> Answer:
            p.tap(*p.to_frame(int(args[-2]), int(args[-1])))
            return ""

        def swipe(args: list[str]) -> Answer:
            x1, y1, x2, y2 = (int(a) for a in args[3:7])
            a, b = p.to_frame(x1, y1), p.to_frame(x2, y2)
            if abs(a[0] - b[0]) <= SLOP and abs(a[1] - b[1]) <= SLOP:
                p.tap(*a)
            else:
                p.swipes.append((a, b))
            return ""

        def text(args: list[str]) -> Answer:
            p.texts.append(args[-1].replace("%s", " "))
            return ""

        def push(args: list[str]) -> Answer:
            local, remote = args[-2], args[-1]
            p.files[remote] = os.path.getsize(local)
            return f"{local}: 1 file pushed, 0 skipped. 38.2 MB/s ({p.files[remote]} bytes in 0.010s)\n"

        def mv(args: list[str]) -> Answer:
            src, dst = args[-2], args[-1]
            if src not in p.files:
                return Ran(1, b"", f"mv: {src}: No such file or directory")
            p.files[dst] = p.files.pop(src)
            return ""

        def rm(args: list[str]) -> Answer:
            p.files.pop(args[-1], None)
            return ""

        def stat(args: list[str]) -> Answer:
            path = args[-1]
            if path not in p.files:
                return Ran(1, b"", f"stat: '{path}': No such file or directory")
            return f"{p.files[path]}\n"

        def scan(args: list[str]) -> Answer:
            p.scanned.append(args[-1])
            return SCAN_TEXT

        return {
            "devices -l": lambda args: devices_text(p.serial, p.state, p.model),
            f"shell {FOREGROUND_SCRIPT}": lambda args: p.foreground(),
            f"shell {UI_DUMP_SCRIPT}": lambda args: p.ui_xml(),
            f"shell {SIZE_SCRIPT}": size_text(),
            f"shell {CORNER_SCRIPT}": corners_text(),
            f"shell {NAME_SCRIPT}": lambda args: f"{p.name}\n{MARK}\n{p.name}\n{MARK}\n{p.model}\n",
            "shell getprop ro.product.model": f"{MODEL}\n",
            "shell getprop ro.serialno": lambda args: f"{p.serial}\n",
            "mdns services": "List of discovered mdns services\n",
            "connect": lambda args: f"failed to connect to {args[-1]}\n",
            "scrcpy --list-apps": lambda args: list_apps_text(p.apps),
            "scrcpy --version": "scrcpy 5.1 <https://github.com/Genymobile/scrcpy>\n",
            "shell cmd package resolve-activity --brief": launcher,
            "shell am start -n": start,
            "shell input keyevent": key,
            "shell input keycombination": key,
            "shell input tap": tap,
            "shell input swipe": swipe,
            "shell input text": text,
            "shell getevent -pl": GETEVENT_PL,
            "shell mkdir -p": "",
            "shell rm -f": rm,
            "shell mv -f": mv,
            "shell stat -c %s": stat,
            "shell content call --uri content://media --method scan_file": scan,
            "push": push,
            "exec-out screencap -j": lambda args: p.picture().jpeg,
            "forward tcp:0": f"{FORWARD_PORT}\n",
            "forward --remove": "",
        }
