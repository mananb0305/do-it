"""The phone channel: scrcpy's control protocol, our server link, the eyes and the hands. No phone, no adb: FakeLink,
FakeAdb, a local socket standing in for the adb tunnel, and real ffmpeg on H.264 made here."""
import asyncio
import inspect
import io
import shlex
import shutil
import socket
import subprocess
import threading
import time

import pytest
from PIL import Image

from do_it.act.events import HeldState, OSEvent
from do_it.act.mapping import Mapping
from do_it.act.port import InputPort, Revoked
from do_it.clock import SessionClock
from do_it.commands import parse_line
from do_it.control import Asked, Authority, Cause, Grant, Interrupt, Release, Source
from do_it.phone import Unavailable
from do_it.phone import _link
from do_it.phone._adb import Adb, AdbError, Ran
from do_it.phone._eyes import CAP_S, GREY, SnapEyes, StreamEyes, busy_tiles, grey, phone_display
from do_it.phone._hands import LONG_PRESS_MS, AdbHands, PhoneBackend, plan_phone
from do_it.phone._link import REMOTE_JAR, LinkFailed, ScrcpyLink, jpeg_size, split_jpegs
from do_it.phone._wire import (CLIPBOARD_MAX, DOWN, FINGER, INJECT_TEXT_MAX, KEY_DOWN, KEY_UP, MOVE, UP, Key, Paste,
                               Scroll, Size, Text, Touch, ack_sequence, decode, encode, server_args)
from do_it.phone.fakes import SIZE, FakeAdb, FakeLink, FakePhone
from do_it.types import Frame
from permit import allowed

STOP = Cause(Interrupt.STOP, Source.ESC_TWICE)


# ---- _wire: scrcpy 5.1's own golden bytes (app/tests/test_control_msg_serialize.c) ---------------------------------
def test_inject_keycode_is_scrcpys_bytes():
    assert encode(Key(KEY_UP, 66, repeat=5, meta=0x41)) == bytes([
        0x00, 0x01, 0x00, 0x00, 0x00, 0x42, 0x00, 0x00, 0x00, 0x05, 0x00, 0x00, 0x00, 0x41])


def test_inject_text_is_scrcpys_bytes_and_refuses_more_than_one_message_carries():
    assert encode(Text("hello, world!")) == bytes([0x01, 0x00, 0x00, 0x00, 0x0d]) + b"hello, world!"
    longest = encode(Text("a" * INJECT_TEXT_MAX))
    assert longest[:5] == bytes([0x01, 0x00, 0x00, 0x01, 0x2c]) and longest[5:] == b"a" * 300
    with pytest.raises(ValueError):
        encode(Text("a" * (INJECT_TEXT_MAX + 1)))


def test_inject_touch_event_is_scrcpys_bytes():
    m = Touch(DOWN, 100, 200, Size(1080, 1920), pressure=1.0, pointer=0x1234567887654321, action_button=1, buttons=1)
    assert encode(m) == bytes([
        0x02, 0x00, 0x12, 0x34, 0x56, 0x78, 0x87, 0x65, 0x43, 0x21, 0x00, 0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0xc8,
        0x04, 0x38, 0x07, 0x80, 0xff, 0xff, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01])


def test_inject_scroll_event_is_scrcpys_bytes():
    assert encode(Scroll(260, 1026, Size(1080, 1920), h=16, v=-16, buttons=1)) == bytes([
        0x03, 0x00, 0x00, 0x01, 0x04, 0x00, 0x00, 0x04, 0x02, 0x04, 0x38, 0x07, 0x80, 0x7f, 0xff, 0x80, 0x00,
        0x00, 0x00, 0x00, 0x01])


def test_set_clipboard_with_paste_is_scrcpys_bytes():
    assert encode(Paste("hello, world!", sequence=0x0102030405060708)) == bytes([
        0x09, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x01, 0x00, 0x00, 0x00, 0x0d]) + b"hello, world!"
    longest = encode(Paste("a" * CLIPBOARD_MAX, sequence=0x0102030405060708))
    assert len(longest) == 1 << 18 and longest[10:14] == CLIPBOARD_MAX.to_bytes(4, "big")
    with pytest.raises(ValueError):
        encode(Paste("a" * (CLIPBOARD_MAX + 1)))


def test_a_finger_touch_from_the_hands_is_a_generic_finger_with_no_buttons():
    b = encode(Touch(UP, 5, 6, SIZE, pressure=0.0))
    assert b[2:10] == FINGER.to_bytes(8, "big") and b[22:24] == b"\x00\x00" and b[24:] == bytes(8)


@pytest.mark.parametrize("m", [
    Touch(MOVE, 359, 1200, SIZE, pressure=0.5), Touch(UP, 0, 0, SIZE, pressure=0.0), Scroll(1, 2, SIZE, h=-3.0, v=16.0),
    Key(KEY_DOWN, 29, meta=0x3000), Text("plain"), Paste("Goa diaries 🌊 गोवा", sequence=7)])
def test_decode_reads_back_what_encode_wrote(m):
    assert decode(encode(m)) == m


def test_decode_refuses_what_the_hands_never_send():
    with pytest.raises(ValueError):
        decode(bytes([4, 1]))  # BACK_OR_SCREEN_ON
    with pytest.raises(ValueError):
        decode(bytes([9]) + bytes(8) + b"\x00" + bytes(4))  # SET_CLIPBOARD without paste


def test_ack_sequence_reads_scrcpys_ack_and_nothing_else():
    assert ack_sequence(bytes([0x01, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08])) == 0x0102030405060708
    assert ack_sequence(bytes([0x00, 0x00, 0x00, 0x00, 0x03]) + b"ABC") is None


def test_server_args_start_our_own_server_with_its_scid():
    assert server_args(0x2a, 1600) == [
        "5.1", "scid=0000002a", "log_level=info", "video=true", "audio=false", "control=true", "raw_stream=true",
        "send_dummy_byte=true", "tunnel_forward=true", "max_size=1600", "max_fps=15", "video_bit_rate=8000000",
        "video_codec=h264", "capture_orientation=@0", "clipboard_autosync=false", "stay_awake=true",
        "show_touches=false", "cleanup=true", "power_on=true"]
    assert server_args(0x7fffffff, 800)[1] == "scid=7fffffff"


# ---- _link: JPEGs out of ffmpeg's pipe ------------------------------------------------------------------------------
def jpeg(size=(40, 30), color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def test_split_jpegs_cuts_whole_pictures_and_keeps_the_partial_tail():
    a, b, c = jpeg((40, 30)), jpeg((30, 40), (0, 0, 255)), jpeg((8, 8))
    buf = bytearray(b"junk" + a + b + c[:50])
    assert split_jpegs(buf) == [a, b] and buf == c[:50]
    buf += c[50:]
    assert split_jpegs(buf) == [c] and buf == b""


def test_split_jpegs_finds_one_picture_however_the_pipe_cuts_it():
    a = jpeg()
    for cut in range(1, len(a)):
        buf, got = bytearray(), []
        for chunk in (a[:cut], a[cut:]):
            buf += chunk
            got += split_jpegs(buf)
        assert got == [a], cut


def test_split_jpegs_is_not_fooled_by_an_end_marker_inside_a_header():
    a = jpeg()
    comment = b"\xff\xfe" + (2 + 4).to_bytes(2, "big") + b"\xff\xd9\xff\xd9"
    tricky = a[:2] + comment + a[2:]
    assert Image.open(io.BytesIO(tricky)).size == (40, 30)
    assert split_jpegs(bytearray(tricky + a)) == [tricky, a]


def test_jpeg_size_reads_the_frame_header():
    assert jpeg_size(jpeg((720, 1560))) == Size(720, 1560)
    with pytest.raises(ValueError):
        jpeg_size(b"\xff\xd8\xff\xd9")


# ---- _link: the whole link against a stand-in server and real ffmpeg --------------------------------------------------
def _stub(fn) -> bool:
    return inspect.getsource(fn).rstrip().endswith("raise NotImplementedError")


class DeclaredAdb(FakeAdb):
    """FakeAdb with the declared Adb helpers that the channel calls. The adb agent's own ones run once they exist;
    until then these stand in, on the same FakeAdb table and calls."""

    def __init__(self, phone=None, table=None):
        super().__init__(phone, table)
        self.attach(self.phone.serial)


def _out(ran: Ran) -> bytes:
    if ran.code:
        raise AdbError(ran.err)
    return ran.out


STAND_INS = {
    "sh": lambda self, script, timeout=5.0: _out(self._run(self.argv("shell", script), timeout)).decode(),
    "push": lambda self, local, remote, timeout=600.0: self._run(self.argv("push", str(local), remote), timeout),
    "screencap": lambda self: _out(self._run(self.argv("exec-out", "screencap", "-j"), 5)),
    "tap": lambda self, x, y: self.sh(f"input tap {x} {y}"),
    "swipe": lambda self, x1, y1, x2, y2, ms: self.sh(f"input swipe {x1} {y1} {x2} {y2} {ms}"),
    "text": lambda self, t: self.sh(f"input text {shlex.quote(t.replace(' ', '%s'))}"),
    "forward": lambda self, name: int(self._run(self.argv("forward", "tcp:0", f"localabstract:{name}"), 5).text),
    "unforward": lambda self, port: self._run(self.argv("forward", "--remove", f"tcp:{port}"), 5),
    "spawn_shell": lambda self, script: self._spawn(self.argv("shell", script)),
}
for _name, _fn in STAND_INS.items():
    if _stub(getattr(Adb, _name)):
        setattr(DeclaredAdb, _name, _fn)


@pytest.fixture(scope="module")
def h264(tmp_path_factory) -> bytes:
    """Two seconds of a 360x780 test pattern as raw Annex B H.264, as an Android encoder streams it."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    out = tmp_path_factory.mktemp("h264") / "pattern.h264"
    made = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                           "testsrc=size=360x780:rate=10", "-t", "2", "-c:v", "libx264", "-profile:v", "baseline",
                           "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-f", "h264", str(out)], capture_output=True)
    if made.returncode:
        pytest.skip(f"ffmpeg cannot encode H.264 here: {made.stderr[-200:]!r}")
    return out.read_bytes()


class Tunnel:
    """What adb's forward reaches on the phone: our server's socket. Accepts the video socket (one dummy byte, then the
    stream) and the control socket (records what arrives). `stream` False: it never sends a picture."""

    def __init__(self, video: bytes, stream: bool = True, read: bool = True) -> None:
        self.video, self.stream, self.read = video, stream, read
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.control: socket.socket | None = None
        self.received = bytearray()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        video, _ = self.listener.accept()
        video.sendall(b"\x00")
        self.control, _ = self.listener.accept()
        if self.read:
            threading.Thread(target=self.read_control, daemon=True).start()
        try:
            while self.stream:
                for i in range(0, len(self.video), 4096):
                    video.sendall(self.video[i:i + 4096])
                    time.sleep(0.005)
        except OSError:
            pass

    def read_control(self) -> None:
        while chunk := self.control.recv(4096):
            self.received += chunk

    def close(self) -> None:
        self.stream = False
        self.listener.close()


def test_the_link_starts_our_server_and_turns_its_stream_into_pictures(h264, tmp_path):
    jar = tmp_path / "scrcpy-server"
    jar.write_bytes(b"jar" * 100)
    tunnel = Tunnel(h264)
    adb = DeclaredAdb(table={"forward tcp:0": f"{tunnel.port}\n"})
    link = ScrcpyLink.open(adb, 800, jar=str(jar))
    try:
        assert link.alive and link.size == Size(360, 780)
        assert adb.phone.files == {REMOTE_JAR: 300}
        server = next(c for c in adb.children if "app_process" in c.cmd)
        script = server.cmd.removeprefix("shell ")
        scid = int(script.split("scid=")[1][:8], 16)
        assert script == ("CLASSPATH=/data/local/tmp/do-it-scrcpy-server.jar app_process / "
                          "com.genymobile.scrcpy.Server " + " ".join(server_args(scid, 800)))
        assert f"forward tcp:0 localabstract:scrcpy_{scid:08x}" in adb.calls
        pictures = []
        for p in link.pictures():
            pictures.append(p)
            if len(pictures) == 5:
                break
        assert all(Image.open(io.BytesIO(p.jpeg)).size == (360, 780) and p.size == Size(360, 780) for p in pictures)
        assert [p.mono for p in pictures] == sorted(p.mono for p in pictures)
        tap = [Touch(DOWN, 10, 20, link.size), Touch(UP, 10, 20, link.size, pressure=0.0), Paste("नमस्ते", 3)]
        for m in tap:
            link.send(m)
        _wait(lambda: len(tunnel.received) == sum(len(encode(m)) for m in tap))
        assert bytes(tunnel.received) == b"".join(encode(m) for m in tap)
        assert not link.acked(3)
        tunnel.control.sendall(bytes([1]) + (3).to_bytes(8, "big"))
        _wait(lambda: link.acked(3))
    finally:
        link.close()
        tunnel.close()
    assert not link.alive and server.poll() is not None and server.waited
    assert f"forward --remove tcp:{tunnel.port}" in adb.calls
    assert list(link.pictures()) == []
    with pytest.raises(LinkFailed):
        link.send(Touch(DOWN, 1, 1, Size(360, 780)))
    link.close()


def test_a_phone_that_stops_reading_ends_the_link_instead_of_hanging_a_send(h264, tmp_path, monkeypatch):
    monkeypatch.setattr(_link, "SEND_TIMEOUT_S", 0.2)
    jar = tmp_path / "scrcpy-server"
    jar.write_bytes(b"x")
    tunnel = Tunnel(h264, read=False)
    link = ScrcpyLink.open(DeclaredAdb(table={"forward tcp:0": f"{tunnel.port}\n"}), 800, jar=str(jar))
    failed, done = [], threading.Event()

    def flood():
        try:
            for n in range(1, 4000):
                link.send(Paste("x" * CLIPBOARD_MAX, n))
        except LinkFailed as exc:
            failed.append(exc)
        done.set()
    threading.Thread(target=flood, daemon=True).start()
    try:
        assert done.wait(10), "a send waited on a phone that reads nothing"
        assert failed and not link.alive
    finally:
        link.close()
        tunnel.close()


def test_the_link_skips_the_push_when_the_phone_has_the_jar(h264, tmp_path):
    jar = tmp_path / "scrcpy-server"
    jar.write_bytes(b"x" * 64)
    tunnel = Tunnel(h264)
    phone = FakePhone()
    phone.files[REMOTE_JAR] = 64
    adb = DeclaredAdb(phone, table={"forward tcp:0": f"{tunnel.port}\n"})
    link = ScrcpyLink.open(adb, 800, jar=str(jar))
    link.close()
    tunnel.close()
    assert not any(c.startswith("push") for c in adb.calls)


def test_a_scrcpy_of_another_version_fails_before_anything_starts(tmp_path):
    adb = DeclaredAdb(table={"scrcpy --version": "scrcpy 4.0 <https://github.com/Genymobile/scrcpy>\n"})
    with pytest.raises(LinkFailed, match="4.0"):
        ScrcpyLink.open(adb, 800, jar=str(tmp_path / "jar"))
    assert adb.calls == ["scrcpy --version"] and adb.children == []


def test_no_picture_in_time_fails_and_closes_what_it_opened(h264, tmp_path, monkeypatch):
    monkeypatch.setattr(_link, "OPEN_TIMEOUT_S", 0.5)
    jar = tmp_path / "scrcpy-server"
    jar.write_bytes(b"x")
    tunnel = Tunnel(h264, stream=False)
    adb = DeclaredAdb(table={"forward tcp:0": f"{tunnel.port}\n"})
    with pytest.raises(LinkFailed, match="picture"):
        ScrcpyLink.open(adb, 800, jar=str(jar))
    tunnel.close()
    assert all(c.poll() is not None for c in adb.children)
    assert f"forward --remove tcp:{tunnel.port}" in adb.calls


# ---- _hands: plan_phone ----------------------------------------------------------------------------------------------
PHONE_FRAME = Frame(b"", SIZE.width, SIZE.height, 0.0, display=phone_display(SIZE))
MAP = Mapping.for_frame(PHONE_FRAME)


def plan(line: str, held: HeldState | None = None) -> list[OSEvent]:
    return plan_phone(parse_line(line), MAP, held if held is not None else HeldState())


def kinds(evs):
    return [e.kind for e in evs]


def test_a_click_is_a_tap_with_no_hover():
    evs = plan("click 100 200")
    assert [(e.kind, e.x, e.y) for e in evs] == [("mouse_down", 100.5, 200.5), ("mouse_up", 100.5, 200.5)]
    assert kinds(plan("click 100 200 x2")) == ["mouse_down", "mouse_up", "sleep", "mouse_down", "mouse_up"]
    assert plan("click 100 200 x2")[2].ms == 80


def test_a_finger_has_no_right_or_middle_button():
    for line in ("rightclick 100 200", "click 100 200 middle", "hold mouse right"):
        with pytest.raises(ValueError):
            plan(line)


def test_a_drag_moves_the_finger_every_frame_from_start_to_end():
    evs = plan("drag 100 1000 600 1000")
    assert (evs[0].kind, evs[0].x, evs[0].y) == ("mouse_down", 100.5, 1000.5)
    assert (evs[-1].kind, evs[-1].x, evs[-1].y) == ("mouse_up", 600.5, 1000.5)
    moves = [e for e in evs if e.kind == "mouse_drag"]
    assert len(moves) >= 300 // 16 - 1 and (moves[-1].x, moves[-1].y) == (600.5, 1000.5)
    assert [m.x for m in moves] == sorted(m.x for m in moves) and {m.y for m in moves} == {1000.5}
    assert 250 <= sum(e.ms for e in evs if e.kind == "sleep") <= 300
    assert kinds(evs[:2]) == ["mouse_down", "mouse_drag"]  # the finger moves at once: no still press to mistake


def test_scroll_down_swipes_the_finger_up_against_the_content():
    evs = plan("scroll 360 1200 0 400")
    down, up = evs[0], evs[-1]
    assert (down.kind, down.x, down.y) == ("mouse_down", 360.5, 1200.5)
    assert (up.kind, up.x, up.y) == ("mouse_up", 360.5, 800.5)
    assert 200 <= sum(e.ms for e in evs if e.kind == "sleep") <= 250
    left = plan("scroll 360 800 -80 0")
    assert (left[0].x, left[-1].x) == (360.5, 440.5)
    near_top = plan("scroll 360 100 0 -400")
    assert near_top[-1].y == 500.5 and plan("scroll 360 1500 0 400")[-1].y == 1100.5


def test_type_is_one_text_event_whatever_the_script():
    evs = plan('type "Goa diaries 🌊 गोवा"')
    assert [(e.kind, e.text) for e in evs] == [("unicode", "Goa diaries 🌊 गोवा")]


def test_keys_are_pressed_by_name_and_a_key_the_phone_lacks_is_refused():
    evs = plan("press control+a")
    assert [(e.kind, e.key) for e in evs] == [("key_down", "control"), ("key_down", "a"), ("key_up", "a"),
                                              ("key_up", "control")]
    for line in ("press f5", "hold capslock"):
        with pytest.raises(ValueError, match="phone"):
            plan(line)


def test_hold_move_release_is_a_long_press_or_a_slow_drag():
    held = HeldState()
    assert kinds(plan("move 300 400")) == ["mouse_move"]
    down = plan("hold mouse", held)
    assert kinds(down) == ["mouse_down"] and down[0].x is None and held.button == "left"
    assert [(e.kind, e.x) for e in plan("move 320 400", held)] == [("mouse_drag", 320.5)]
    assert kinds(plan("release mouse", held)) == ["mouse_up"] and held.button is None
    assert [(e.kind, e.ms) for e in plan("wait 600")] == [("sleep", 600)]


# ---- _hands: PhoneBackend under InputPort and the lease ---------------------------------------------------------------
def linked(phone: FakePhone | None = None) -> FakeLink:
    link = FakeLink(phone or FakePhone())
    next(link.pictures())  # the first picture: the link knows the frame's size
    return link


def port_on(backend):
    port = InputPort(backend, planner=plan_phone)
    authority = Authority(port)
    authority.post(Asked(time.monotonic()))
    return port, authority, authority.post(Grant()).lease


def run(port, lease, line):
    return asyncio.run(port.execute(allowed(lease), parse_line(line), PHONE_FRAME))


def test_a_click_is_one_finger_down_and_up_where_the_model_pointed():
    phone = FakePhone()
    link = linked(phone)
    port, _, lease = port_on(PhoneBackend(link))
    x, y = phone.button("Instagram").center
    res = run(port, lease, f"click {x} {y}")
    assert res.error is None
    assert link.sent == [Touch(DOWN, x, y, SIZE), Touch(UP, x, y, SIZE, pressure=0.0)]
    assert phone.taps == ["Instagram"] and phone.current == "instagram"


def test_each_text_goes_as_one_paste_whatever_its_language_and_length():
    link = linked()
    port, _, lease = port_on(PhoneBackend(link))
    assert run(port, lease, 'type "hello"').error is None
    assert run(port, lease, 'type "Goa 🌊 गोवा"').error is None
    assert run(port, lease, 'type "x"').error is None
    assert link.sent == [Paste("hello", sequence=1), Paste("Goa 🌊 गोवा", sequence=2), Paste("x", sequence=3)]
    backend = PhoneBackend(link)
    e = OSEvent("unicode", text="a" * 700)
    backend.post(e)
    assert link.sent[3:] == [Paste("a" * 700, sequence=1)] and e.typed == 700


def test_keys_carry_the_meta_state_of_the_modifiers_held():
    link = linked()
    port, _, lease = port_on(PhoneBackend(link))
    assert run(port, lease, "press control+c").error is None
    assert link.sent == [Key(KEY_DOWN, 113, meta=0x3000), Key(KEY_DOWN, 31, meta=0x3000), Key(KEY_UP, 31, meta=0x3000),
                         Key(KEY_UP, 113, meta=0)]


def test_select_all_goes_to_the_end_of_the_text_and_selects_back_to_its_start():
    """Ctrl+A is a shortcut some phone apps ignore (live, a chat app's message box did); Ctrl+End then Ctrl+Shift+Home
    move and select through the text field itself, the way it already takes Backspace."""
    link = linked()
    port, _, lease = port_on(PhoneBackend(link))
    assert run(port, lease, "press ctrl+a").error is None
    end, home, shift, ctrl = 123, 122, 59, 113
    assert link.sent == [Key(KEY_DOWN, ctrl, meta=0x3000),
                         Key(KEY_DOWN, end, meta=0x3000), Key(KEY_UP, end, meta=0x3000),
                         Key(KEY_DOWN, shift, meta=0x3041), Key(KEY_DOWN, home, meta=0x3041),
                         Key(KEY_UP, home, meta=0x3041), Key(KEY_UP, shift, meta=0x3000),
                         Key(KEY_UP, ctrl, meta=0)]
    assert run(port, lease, "press backspace").error is None
    assert link.sent[-2:] == [Key(KEY_DOWN, 67), Key(KEY_UP, 67)]


def test_a_swipe_reaches_the_phone_as_a_swipe():
    phone = FakePhone()
    link = linked(phone)
    port, _, lease = port_on(PhoneBackend(link))
    assert run(port, lease, "scroll 360 1200 0 400").error is None
    moves = [m for m in link.sent if m.action == MOVE]
    assert link.sent[0] == Touch(DOWN, 360, 1200, SIZE) and link.sent[-1] == Touch(UP, 360, 800, SIZE, pressure=0.0)
    assert len(moves) >= 10 and phone.swipes == [((360, 1200), (360, 800))]


def test_a_stop_mid_drag_writes_nothing_more_and_lifts_the_finger_where_it_is():
    phone = FakePhone()
    link = linked(phone)
    port, authority, lease = port_on(PhoneBackend(link))
    stopped = []

    def stop():
        _wait(lambda: sum(m.action == MOVE for m in list(link.sent)) >= 3)
        authority.interrupt(STOP)
        stopped.append(len(link.sent))

    stopper = threading.Thread(target=stop)
    stopper.start()
    res = run(port, lease, "drag 100 1000 600 1000")
    stopper.join(2)
    assert res.error and "stopped" in res.error
    assert all(m.action != MOVE for m in link.sent[stopped[0]:])
    last_move = [m for m in link.sent if m.action == MOVE][-1]
    assert link.sent[-1] == Touch(UP, last_move.x, last_move.y, SIZE, pressure=0.0)
    assert [m.action for m in link.sent].count(UP) == 1 and last_move.x < 600 and phone.taps == []


def test_a_revoked_lease_stops_the_next_message_not_the_next_act():
    link = linked()
    backend = PhoneBackend(link)
    calls = []

    def gate():
        calls.append(1)
        if len(calls) > 1:
            raise Revoked("stopped with the test")

    backend.gate = gate
    backend.post(OSEvent("mouse_down", 100.5, 1000.5))
    with pytest.raises(Revoked):
        backend.post(OSEvent("mouse_drag", 150.5, 1000.5))
    assert link.sent == [Touch(DOWN, 100, 1000, SIZE)]


def test_release_lifts_a_held_finger_and_held_keys_once():
    phone = FakePhone()
    link = linked(phone)
    backend = PhoneBackend(link)
    port, _, lease = port_on(backend)
    assert run(port, lease, "move 300 400").error is None
    assert run(port, lease, "hold mouse").error is None
    assert run(port, lease, "hold shift").error is None
    assert run(port, lease, "move 300 700").error is None
    assert link.sent == [Touch(DOWN, 300, 400, SIZE), Key(KEY_DOWN, 59, meta=0x41), Touch(MOVE, 300, 700, SIZE)]
    port.release_held()
    assert link.sent[3:] == [Touch(UP, 300, 700, SIZE, pressure=0.0), Key(KEY_UP, 59, meta=0)]
    backend.release_all()
    port.release_held()
    assert len(link.sent) == 5


def test_a_dead_link_is_unavailable_and_its_release_is_quiet():
    link = linked()
    backend = PhoneBackend(link)
    backend.post(OSEvent("mouse_down", 10.5, 10.5))
    link.close()
    with pytest.raises(Unavailable):
        backend.ensure_open()
    backend.release_all()
    backend.release_all()


# ---- _hands: AdbHands, the degraded channel ---------------------------------------------------------------------------
def adb_hands(phone: FakePhone):
    adb = DeclaredAdb(phone, table={"shell input keyevent": "", "shell input keycombination": ""})
    hands = AdbHands(adb, lambda x, y: (int(x) * 2, int(y) * 2))
    return adb, hands


def test_degraded_hands_tap_and_swipe_with_adb_input():
    phone = FakePhone()
    adb, hands = adb_hands(phone)
    port, _, lease = port_on(hands)
    x, y = phone.button("Instagram").center
    assert run(port, lease, f"click {x} {y}").error is None and hands.wait() == ""
    assert phone.taps == ["Instagram"] and f"shell input tap {x * 2} {y * 2}" in adb.calls
    assert run(port, lease, "drag 100 1000 600 1000").error is None and hands.wait() == ""
    swipe = next(c for c in adb.calls if c.startswith("shell input swipe"))
    assert swipe.split()[3:7] == ["200", "2000", "1200", "2000"] and int(swipe.split()[7]) >= 250
    assert phone.swipes == [((100, 1000), (600, 1000))]


def test_degraded_hands_type_plain_text_and_refuse_any_other():
    phone = FakePhone()
    adb, hands = adb_hands(phone)
    port, _, lease = port_on(hands)
    assert run(port, lease, 'type "hello world"').error is None and hands.wait() == ""
    assert phone.texts == ["hello world"]
    res = run(port, lease, 'type "Goa 🌊"')
    assert res.error.startswith("refused:") and "plain" in res.error
    assert phone.texts == ["hello world"] and sum(c.startswith("shell input text") for c in adb.calls) == 1


def test_degraded_hands_press_keys_and_combinations():
    adb, hands = adb_hands(FakePhone())
    port, _, lease = port_on(hands)
    assert run(port, lease, "press return").error is None
    assert run(port, lease, "press control+c").error is None and hands.wait() == ""
    assert adb.calls[-2:] == ["shell input keyevent 66", "shell input keycombination 113 31"]
    assert run(port, lease, "press control+a").error is None and hands.wait() == ""
    assert adb.calls[-2:] == ["shell input keycombination 113 123", "shell input keycombination 113 59 122"], \
        "select all: to the end of the text, then select back to its start"


def test_degraded_hands_cannot_hold_a_finger_down():
    adb, hands = adb_hands(FakePhone())
    port, _, lease = port_on(hands)
    run(port, lease, "move 300 400")
    res = run(port, lease, "hold mouse")
    assert res.error.startswith("refused:") and "hold" in res.error
    assert not any("input" in c for c in adb.calls)


def test_a_still_press_held_long_is_a_long_press():
    adb, hands = adb_hands(FakePhone())
    hands.post(OSEvent("mouse_down", 150.5, 300.5))
    time.sleep(LONG_PRESS_MS / 1000 + 0.02)
    hands.post(OSEvent("mouse_up", 150.5, 300.5))
    assert hands.wait() == ""
    x1, y1, x2, y2, ms = adb.calls[-1].split()[3:]
    assert (x1, y1, x2, y2) == ("300", "600", "300", "600") and int(ms) >= LONG_PRESS_MS


def test_a_stop_before_the_lift_sends_nothing():
    phone = FakePhone()
    adb, hands = adb_hands(phone)
    port, authority, lease = port_on(hands)

    def stop():
        _wait(lambda: port.held.button is not None)
        python_sleep(0.05)
        authority.interrupt(STOP)

    stopper = threading.Thread(target=stop)
    stopper.start()
    res = run(port, lease, "drag 100 1000 600 1000")
    stopper.join(2)
    assert res.error and "stopped" in res.error
    assert not any("input" in c for c in adb.calls) and phone.swipes == [] and phone.taps == []
    hands.post(OSEvent("mouse_down", 10.5, 10.5))
    hands.release_all()
    hands.post(OSEvent("mouse_up", 10.5, 10.5))
    assert not any("input" in c for c in adb.calls)


def held_taps(adb):
    """`input tap` held until `go` is set; `started` is set when the first one begins."""
    started, go, tap = threading.Event(), threading.Event(), adb.table["shell input tap"]

    def held(args):
        started.set()
        go.wait(2)
        return tap(args)
    adb.table["shell input tap"] = held
    return started, go


def test_degraded_hands_run_adb_off_the_callers_thread_and_a_release_drops_what_is_queued():
    phone = FakePhone()
    adb, hands = adb_hands(phone)
    started, go = held_taps(adb)
    port, _, lease = port_on(hands)
    x, y = phone.button("Instagram").center
    t0 = time.monotonic()
    assert run(port, lease, f"double {x} {y}").error is None
    assert time.monotonic() - t0 < 0.5, "the caller never waits on adb"
    assert started.wait(2)
    t0 = time.monotonic()
    hands.release_all()
    assert time.monotonic() - t0 < 0.1, "a release waits for nothing"
    go.set()
    assert "stopped" in hands.wait()
    assert sum(c.startswith("shell input tap") for c in adb.calls) == 1, "the second tap was dropped"


def test_degraded_hands_send_nothing_queued_under_a_lease_that_ended():
    phone = FakePhone()
    adb, hands = adb_hands(phone)
    started, go = held_taps(adb)
    port, authority, lease = port_on(hands)
    x, y = phone.button("Instagram").center
    assert run(port, lease, f"double {x} {y}").error is None
    assert started.wait(2)
    authority.post(Release(lease.epoch))
    go.set()
    assert "taken back" in hands.wait()
    assert sum(c.startswith("shell input tap") for c in adb.calls) == 1


# ---- _eyes ------------------------------------------------------------------------------------------------------------
def pixel(frame: Frame, x: int, y: int):
    return Image.open(io.BytesIO(frame.jpeg)).convert("RGB").getpixel((x, y))


def test_busy_tiles_are_the_ones_that_changed_in_most_pairs():
    a, b = (1, 1), (2, 3)
    changes = [frozenset({a, b}), frozenset({a}), frozenset({a, (5, 5)}), frozenset()]
    assert busy_tiles(changes) == frozenset({a})
    assert busy_tiles([]) == frozenset()


def test_grey_is_a_uniform_grey_picture_of_the_size():
    img = Image.open(io.BytesIO(grey(Size(72, 156))))
    assert img.size == (72, 156) and all(abs(c - g) <= 2 for c, g in zip(img.convert("RGB").getpixel((30, 90)), GREY))


@pytest.fixture
def eyes_on():
    made = []

    def make(phone: FakePhone, withhold=lambda: "") -> tuple[FakeLink, StreamEyes]:
        link = FakeLink(phone)
        eyes = StreamEyes(link, 8, SessionClock(), withhold)
        eyes.start()
        made.append((link, eyes))
        return link, eyes

    yield make
    for link, eyes in made:
        eyes.stop()
        link.close()


def test_stream_eyes_fill_a_phone_ring_in_phone_pixels(eyes_on):
    phone = FakePhone()
    _, eyes = eyes_on(phone)
    eyes.start()
    _wait(lambda: eyes.newest() is not None)
    f = eyes.newest()
    assert (f.width, f.height) == SIZE and f.display == phone_display(SIZE)
    assert Image.open(io.BytesIO(f.jpeg)).size == SIZE
    assert Mapping.for_frame(f).to_global(100, 200) == (100.5, 200.5)
    assert not f.meta.get("withheld")


def test_a_withheld_app_reaches_the_ring_as_grey(eyes_on):
    phone = FakePhone(start="phonepe")
    _, eyes = eyes_on(phone, withhold=lambda: "PhonePe is off limits")
    _wait(lambda: eyes.newest() is not None)
    f = eyes.newest()
    assert f.meta["withheld"] == "PhonePe is off limits"
    assert all(abs(c - g) <= 2 for c, g in zip(pixel(f, 360, 1300), GREY))


def test_snap_returns_a_frame_captured_after_it_was_asked(eyes_on):
    phone = FakePhone()
    _, eyes = eyes_on(phone)
    _wait(lambda: eyes.newest() is not None)
    first = eyes.newest()
    asked = time.monotonic()
    threading.Timer(0.05, phone.tick).start()
    f = eyes.snap()
    assert f.seq > first.seq and eyes.newest() is f
    assert eyes.clock.to_mono(f.t) > asked


def test_a_picture_from_before_the_snap_does_not_answer_it():
    """The first picture is taken, the snap is asked, then that picture is kept: the snap still waits for a later one."""
    phone = FakePhone()
    link = FakeLink(phone)
    taken = threading.Event()
    asked = threading.Event()
    pictures = link.pictures

    def late():
        for p in pictures():
            taken.set()
            asked.wait(1)
            yield p

    link.pictures = late
    eyes = StreamEyes(link, 8, SessionClock(), lambda: "")
    eyes.start()
    try:
        taken.wait(1)
        threading.Timer(0.05, asked.set).start()
        threading.Timer(0.15, phone.tick).start()
        before = time.monotonic()
        f = eyes.snap(timeout=1.0)
        assert eyes.clock.to_mono(f.t) > before
    finally:
        eyes.stop()
        link.close()


def test_settle_sees_the_effect_of_a_tap_and_the_quiet_after_it(eyes_on):
    phone = FakePhone()
    link, eyes = eyes_on(phone)
    _wait(lambda: eyes.newest() is not None)
    since = time.monotonic()
    threading.Timer(0.03, lambda: phone.tap(*phone.button("Instagram").center)).start()
    r = eyes.settle(since)
    assert r.first_change_ms is not None and r.first_change_ms < 200
    assert r.settled_ms < CAP_S * 1000 and phone.current == "instagram"
    del link


def test_a_playing_preview_is_busy_and_does_not_hold_settle_to_the_cap(eyes_on):
    phone = FakePhone(start="edit")
    _, eyes = eyes_on(phone)
    playing = threading.Event()

    def play():
        while not playing.is_set():
            phone.tick()
            python_sleep(0.03)

    player = threading.Thread(target=play)
    player.start()
    try:
        python_sleep(1.3)
        busy = eyes.busy()
        assert busy, "the preview was never seen as busy"
        px, py, pw, ph = 60, 200, 600, 1000
        inside = [(x, y, w, h) for x, y, w, h in busy if px - w < x < px + pw and py - h < y < py + ph]
        assert len(inside) == len(busy) and len(busy) >= 50
        nx, ny = phone.button("Next").center
        assert not any(x <= nx < x + w and y <= ny < y + h for x, y, w, h in busy)
        since = time.monotonic()
        r = eyes.settle(since)
        assert r.first_change_ms is None and r.settled_ms < CAP_S * 1000 * 0.6
    finally:
        playing.set()
        player.join(2)


def test_stream_eyes_stop_with_the_link(eyes_on):
    phone = FakePhone()
    link, eyes = eyes_on(phone)
    _wait(lambda: eyes.newest() is not None)
    link.close()
    with pytest.raises(TimeoutError):
        eyes.snap(timeout=0.3)


def test_stream_eyes_falls_back_to_screencap_when_link_is_alive_and_screen_is_idle():
    phone = FakePhone()
    link = FakeLink(phone)
    adb = DeclaredAdb(phone)
    eyes = StreamEyes(link, 8, SessionClock(), lambda: "", adb=adb, max_size=800)
    eyes.start()
    try:
        _wait(lambda: eyes.newest() is not None)
        f = eyes.snap(timeout=0.1)
        assert f.width == 369 and f.height == 800 and adb.calls.count("exec-out screencap -j") == 1
    finally:
        eyes.stop()
        link.close()


def test_stream_eyes_decode_a_real_stream(h264, tmp_path):
    jar = tmp_path / "scrcpy-server"
    jar.write_bytes(b"x")
    tunnel = Tunnel(h264)
    link = ScrcpyLink.open(DeclaredAdb(table={"forward tcp:0": f"{tunnel.port}\n"}), 800, jar=str(jar))
    eyes = StreamEyes(link, 8, SessionClock(), lambda: "")
    eyes.start()
    try:
        f = eyes.snap()
        assert (f.width, f.height) == (360, 780) and Image.open(io.BytesIO(f.jpeg)).size == (360, 780)
        assert f.display == phone_display(Size(360, 780))
    finally:
        eyes.stop()
        link.close()
        tunnel.close()


def test_snap_eyes_take_one_screencap_per_look_scaled_to_the_cap():
    phone = FakePhone()
    adb = DeclaredAdb(phone)
    eyes = SnapEyes(adb, 8, SessionClock(), lambda: "", max_size=800)
    eyes.start()
    assert eyes.newest() is None and eyes.busy() == ()
    f = eyes.snap()
    assert (f.width, f.height) == (369, 800) and Image.open(io.BytesIO(f.jpeg)).size == (369, 800)
    assert f.display == phone_display(Size(369, 800)) and eyes.newest() is f
    assert adb.calls.count("exec-out screencap -j") == 1
    since = time.monotonic()
    phone.go("instagram")
    r = eyes.settle(since)
    assert r.settled_ms >= 250 and r.first_change_ms is not None and adb.calls.count("exec-out screencap -j") == 2


def test_snap_eyes_grey_a_withheld_app():
    phone = FakePhone(start="phonepe")
    eyes = SnapEyes(DeclaredAdb(phone), 8, SessionClock(), lambda: "PhonePe is off limits", max_size=800)
    f = eyes.snap()
    assert f.meta["withheld"] == "PhonePe is off limits" and all(
        abs(c - g) <= 2 for c, g in zip(pixel(f, 100, 100), GREY))


def test_snap_eyes_report_a_failed_screencap_as_no_picture():
    adb = DeclaredAdb(table={"exec-out screencap -j": Ran(1, b"", "error: closed")})
    eyes = SnapEyes(adb, 8, SessionClock(), lambda: "", max_size=800)
    with pytest.raises(TimeoutError):
        eyes.snap()


def python_sleep(s: float) -> None:
    threading.Event().wait(s)


def _wait(cond, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        threading.Event().wait(0.005)

