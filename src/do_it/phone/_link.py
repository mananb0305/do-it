"""Our own scrcpy server on the phone: ONE process that gives both the eyes (an H.264 video stream, turned into JPEG
pictures by ffmpeg) and the hands (the control socket). Private to do_it.phone.

The user's mirror window (_mirror.py) is a separate client of a separate server with its own scid: they never share
a socket, and closing either leaves the other running. Do It never sees or touches the phone through the mirror.

`Link` is the seam between the channel and everything above it: _eyes reads `pictures()`, _hands calls `send()`.
ScrcpyLink is the real one; fakes.FakeLink is a scripted phone. Nothing above this module knows about sockets,
the jar or ffmpeg.

Threads: `pictures()` is read by exactly one thread (the eyes' reader). `send()` may be called from any thread and
writes whole messages under a lock. `close()` is idempotent, any thread, and ends `pictures()`.
"""
from __future__ import annotations

import logging
import random
import socket
import struct
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol

from ._adb import STATE_TIMEOUT_S, WIFI_BIT_RATE, Adb, AdbError, Child, reap
from ._wire import PROTOCOL, Message, Size, ack_sequence, device_message_length, encode, server_args

log = logging.getLogger(__name__)

JAR = "/usr/share/scrcpy/scrcpy-server"  # the installed scrcpy's own jar: its version is _wire.PROTOCOL
REMOTE_JAR = "/data/local/tmp/do-it-scrcpy-server.jar"  # pushed under our own name: the user's scrcpy keeps its own
SOCKET = "scrcpy_{scid:08x}"  # the localabstract socket our server listens on
SERVER = "com.genymobile.scrcpy.Server"
# Measured with ffmpeg 9.1 on a raw H.264 pipe: `-fflags nobuffer` decodes nothing at all, the default probe holds
# every picture until seconds of stream have passed, and frame threads on either side add a picture of delay each. As
# below, a picture leaves about one stream frame after it arrived (the parser waits for the next frame's start). The
# encoder refuses limited-range YUV, which is what Android's encoder sends: yuvj420p converts it to full range.
FFMPEG = ("ffmpeg", "-hide_banner", "-loglevel", "error", "-flags", "low_delay", "-threads", "1",
          "-probesize", "32", "-analyzeduration", "0", "-f", "h264", "-i", "pipe:0",
          "-threads", "1", "-pix_fmt", "yuvj420p", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "pipe:1")
OPEN_TIMEOUT_S = 5.0
SEND_TIMEOUT_S = 1.0  # a control message the phone has not taken by then ends the link: a stop never waits longer
RETRY_S = 0.1  # between connection attempts while our server starts (scrcpy's client: 100 ms)
KEEP = 4  # pictures waiting for a slow reader; older ones are dropped
READ = 1 << 16


class LinkFailed(Exception):
    """Our server could not start or speak (a scrcpy that is not PROTOCOL, a jar push that failed, no first picture in
    OPEN_TIMEOUT_S, ffmpeg missing). Phone.link falls back to the degraded channel (screencap + adb input)."""


@dataclass(frozen=True)
class Picture:
    """One decoded picture of the phone's screen, in stream pixels (long edge at most cfg.phone_max_size)."""
    jpeg: bytes
    size: Size
    mono: float  # time.monotonic() when ffmpeg finished it


class Link(Protocol):
    @property
    def size(self) -> Size | None:
        """The size of the newest picture, None before the first. The hands send it with every touch, as scrcpy's own
        client does: the server drops a touch made for another size (a rotation)."""
        ...

    @property
    def alive(self) -> bool: ...

    def pictures(self) -> Iterator[Picture]:
        """Pictures in order, about 10 a second even when the screen is still (the encoder repeats the last picture;
        _eyes decides what counts as change). Blocks between pictures; ends when the link dies or closes."""
        ...

    def send(self, m: Message) -> None:
        """Write one control message now. Raises LinkFailed when the link is down."""
        ...

    def close(self) -> None: ...


class ScrcpyLink:
    """The real Link. Owns, by tracked handle: the server child, the adb forward, both sockets, ffmpeg and the two
    pump threads (video socket -> ffmpeg stdin; ffmpeg stdout -> pictures, split at JPEG SOI/EOI markers). A third
    thread drains the control socket's device messages and records ACK_CLIPBOARD sequences, and a fourth logs what
    the server prints (an unread pipe would stall it)."""

    def __init__(self, adb: Adb) -> None:
        """Holds nothing yet: `open` fills it, and `close` ends whatever got filled."""
        self.adb = adb
        self._server: Child | None = None
        self._port: int | None = None
        self._video: socket.socket | None = None
        self._control: socket.socket | None = None
        self._ffmpeg: subprocess.Popen | None = None
        self._send = threading.Lock()
        self._new = threading.Condition()
        self._pictures: deque[Picture] = deque(maxlen=KEEP)
        self._size: Size | None = None
        self._ended = False  # no picture will come again: ffmpeg's output ended, or close()
        self._closed = False
        self._acks: set[int] = set()

    @classmethod
    def open(cls, adb: Adb, max_size: int, jar: str = JAR) -> "ScrcpyLink":
        """Blocking, about 1-2 s. In order:
        1. `scrcpy --version` must print _wire.PROTOCOL, else LinkFailed.
        2. push `jar` to REMOTE_JAR (skipped when the size already matches).
        3. a random 31-bit scid; adb.forward(SOCKET) -> a local port.
        4. adb.spawn_shell("CLASSPATH=REMOTE_JAR app_process / com.genymobile.scrcpy.Server " + server_args).
        5. connect the video socket, then the control socket (scrcpy's order, app/src/server.c). The video socket is
           live once it yields the dummy byte (server_args); adb's tunnel accepts and then drops a connection made
           before our server listens, and that is retried. No metadata follows: the stream is raw H.264.
        6. start ffmpeg (FFMPEG) and the pumps; wait for the first picture (OPEN_TIMEOUT_S), whose size is `size`.
        Any failure closes what was opened and raises LinkFailed."""
        link = cls(adb)
        try:
            link._open(max_size, Path(jar))
        except Exception as exc:
            link.close()
            if isinstance(exc, LinkFailed):
                raise
            raise LinkFailed(f"the phone link did not start: {exc}") from exc
        return link

    def _open(self, max_size: int, jar: Path) -> None:
        adb = self.adb
        version = adb._run([adb.scrcpy, "--version"], STATE_TIMEOUT_S).text.split()
        if version[:2] != ["scrcpy", PROTOCOL]:
            found = " ".join(version[:2]) or "no scrcpy"
            raise LinkFailed(f"{found} is installed and Do It speaks scrcpy {PROTOCOL}")
        if not jar.is_file():
            raise LinkFailed(f"scrcpy's server is not at {jar}")
        try:
            pushed = int(adb.sh(f"stat -c %s {REMOTE_JAR}").strip())
        except (AdbError, ValueError):
            pushed = -1
        if pushed != jar.stat().st_size:
            adb.push(jar, REMOTE_JAR)
        scid = random.getrandbits(31)
        wifi = {"bit_rate": WIFI_BIT_RATE} if adb.wifi else {}  # over USB, server_args' own rate
        self._port = adb.forward(SOCKET.format(scid=scid))
        self._server = adb.spawn_shell(f"CLASSPATH={REMOTE_JAR} app_process / {SERVER} "
                                       + " ".join(server_args(scid, max_size, **wifi)))
        self._pump(self._log_server)
        deadline = time.monotonic() + OPEN_TIMEOUT_S
        self._video = self._connect(deadline)
        self._control = socket.create_connection(("127.0.0.1", self._port), timeout=OPEN_TIMEOUT_S)
        self._control.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._control.settimeout(None)
        seconds = int(SEND_TIMEOUT_S)  # a send-only timeout: the control reader keeps blocking on recv
        self._control.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                                 struct.pack("ll", seconds, int((SEND_TIMEOUT_S - seconds) * 1e6)))
        try:
            self._ffmpeg = subprocess.Popen(FFMPEG, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        except FileNotFoundError:
            raise LinkFailed("ffmpeg is not installed") from None
        self._pump(self._decode)
        self._pump(self._split)
        self._pump(self._read_control)
        with self._new:
            if not self._new.wait_for(lambda: self._pictures or self._ended, max(0.0, deadline - time.monotonic())) \
                    or not self._pictures:
                raise LinkFailed(f"no picture from the phone in {OPEN_TIMEOUT_S:.0f} s")

    def _connect(self, deadline: float) -> socket.socket:
        while True:
            if self._server is not None and self._server.poll() is not None:
                raise LinkFailed("the scrcpy server on the phone exited")
            left = deadline - time.monotonic()
            if left <= 0:
                raise LinkFailed(f"the scrcpy server did not answer in {OPEN_TIMEOUT_S:.0f} s")
            s = None
            try:
                s = socket.create_connection(("127.0.0.1", self._port), timeout=left)
                if s.recv(1) == b"\x00":
                    s.settimeout(None)
                    return s
            except OSError:
                pass
            if s is not None:
                s.close()
            time.sleep(min(RETRY_S, max(0.0, deadline - time.monotonic())))

    def _pump(self, target) -> None:
        threading.Thread(target=target, name=f"phone-link-{target.__name__.strip('_')}", daemon=True).start()

    def _log_server(self) -> None:
        stdout = self._server.stdout
        if stdout is not None:
            for line in iter(stdout.readline, b""):
                log.info("phone server: %s", line.decode("utf-8", "replace").rstrip())

    def _decode(self) -> None:
        """Video socket -> ffmpeg. Its end (a dead phone, a closed link) ends ffmpeg's input, and so the pictures."""
        video, stdin = self._video, self._ffmpeg.stdin
        try:
            while chunk := video.recv(READ):
                view = memoryview(chunk)
                while view:
                    view = view[stdin.write(view):]
        except (OSError, ValueError):
            pass
        finally:
            try:
                stdin.close()
            except OSError:
                pass

    def _split(self) -> None:
        stdout, buf = self._ffmpeg.stdout, bytearray()
        try:
            while chunk := stdout.read(READ):
                buf += chunk
                for jpeg in split_jpegs(buf):
                    p = Picture(jpeg, jpeg_size(jpeg), time.monotonic())
                    with self._new:
                        if not self._closed:
                            self._pictures.append(p)
                            self._size = p.size
                            self._new.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            with self._new:
                self._ended = True
                self._new.notify_all()

    def _read_control(self) -> None:
        control, buf = self._control, bytearray()
        try:
            while chunk := control.recv(READ):
                buf += chunk
                while (n := device_message_length(buf)) is not None:
                    if (seq := ack_sequence(bytes(buf[:n]))) is not None:
                        with self._new:
                            self._acks.add(seq)
                    del buf[:n]
        except (OSError, ValueError):
            pass

    @property
    def size(self) -> Size | None:
        return self._size

    @property
    def alive(self) -> bool:
        return not self._ended and self._server is not None and self._server.poll() is None

    def pictures(self) -> Iterator[Picture]:
        while True:
            with self._new:
                self._new.wait_for(lambda: self._pictures or self._ended)
                if not self._pictures:
                    return
                p = self._pictures.popleft()
            yield p

    def send(self, m: Message) -> None:
        data = encode(m)
        with self._send:
            if self._closed or self._ended or self._control is None:
                raise LinkFailed("the phone link is down")
            try:
                self._control.sendall(data)
            except OSError as exc:  # a timeout may have cut a message in two: nothing more goes on this link
                with self._new:
                    self._ended = True
                    self._new.notify_all()
                raise LinkFailed(f"the phone link is down: {exc}") from exc

    def acked(self, sequence: int) -> bool:
        """The server has acknowledged the Paste with this sequence (the text is in the phone's clipboard)."""
        with self._new:
            return sequence in self._acks

    def close(self) -> None:
        """Close the sockets, remove the forward, kill the server child and ffmpeg. Idempotent, any thread."""
        with self._new:
            if self._closed:
                return
            self._closed = self._ended = True
            self._pictures.clear()
            self._new.notify_all()
        for s in (self._video, self._control):
            if s is not None:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                s.close()
        if self._ffmpeg is not None:
            self._ffmpeg.kill()
            try:
                self._ffmpeg.wait(1.0)
            except subprocess.TimeoutExpired:
                pass
        if self._server is not None:
            reap(self._server)
        if self._port is not None:
            try:
                self.adb.unforward(self._port)
            except Exception as exc:
                log.warning("could not remove the phone's adb forward: %s", exc)


SOF = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
SOS, EOI = 0xDA, 0xD9


def _segments(b: bytes | bytearray, i: int) -> Iterator[tuple[int, int]]:
    """(marker, offset) of each marker of the JPEG whose SOI is at `i`, in order, up to and including EOI. Inside a
    scan, ff 00 is a data byte and ff d0-d7 a restart, so only a real marker ends it. Stops early at the end of `b`."""
    i += 2
    scan = False
    while True:
        if scan:
            i = b.find(b"\xff", i)
            if i < 0:
                return
        if i + 2 > len(b):
            return
        if b[i] != 0xFF:
            raise ValueError(f"no JPEG marker at {i}")
        m = b[i + 1]
        if m == 0xFF:  # fill byte
            i += 1
            continue
        if m == 0x00 or 0xD0 <= m <= 0xD7 or m == 0x01:
            i += 2
            continue
        yield m, i
        if m == EOI:
            return
        if i + 4 > len(b):
            return
        i += 2 + ((b[i + 2] << 8) | b[i + 3])
        scan = m == SOS


def jpeg_size(jpeg: bytes) -> Size:
    """The width and height in a JPEG's SOF marker. Pure; ValueError when there is none."""
    if jpeg[:2] == b"\xff\xd8":
        for m, i in _segments(jpeg, 0):
            if m in SOF and i + 9 <= len(jpeg):
                return Size(int.from_bytes(jpeg[i + 7:i + 9], "big"), int.from_bytes(jpeg[i + 5:i + 7], "big"))
    raise ValueError("no JPEG frame header")


def split_jpegs(buffer: bytearray) -> list[bytes]:
    """Cut whole JPEGs (SOI ff d8 ... EOI ff d9) off the front of `buffer`, leaving any partial tail in it. The end is
    found by walking the marker segments, so ff d9 inside a header or a comment is not mistaken for it. Bytes before an
    SOI, and a picture whose markers make no sense, are dropped."""
    out = []
    while (start := buffer.find(b"\xff\xd8")) >= 0:
        try:
            end = next((i + 2 for m, i in _segments(buffer, start) if m == EOI), None)
        except ValueError:
            del buffer[:start + 2]
            continue
        if end is None:
            del buffer[:start]
            return out
        out.append(bytes(buffer[start:end]))
        del buffer[:end]
    del buffer[:max(0, len(buffer) - 1)]  # a last ff may begin the next SOI
    return out
