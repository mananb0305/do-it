"""The phone over Wi-Fi (Wireless debugging): which device Do It links when adb lists USB and network serials, the
serial every adb and scrcpy call carries, the lighter streams over Wi-Fi, and asking a phone that dropped off back.
FakeAdb and FakeLink stand in for the phone; addresses are documentation ones (192.0.2.0/24)."""
import asyncio
from types import SimpleNamespace

import pytest

from do_it.clock import SessionClock
from do_it.config import Config
from do_it.phone import Unavailable
from do_it.phone import _adb
from do_it.phone._adb import SEVERAL, WIFI_BIT_RATE, WIFI_MAX_SIZE
from do_it.phone._link import ScrcpyLink
from do_it.phone._mirror import Mirror
from do_it.phone.fakes import SERIAL, FakeAdb, FakeLink, FakePhone
from do_it.phone.phone import Phone
from do_it.safety.user_rules import UserRules
from test_phone_channel import DeclaredAdb, Tunnel, h264  # noqa: F401 (h264 is a fixture)
from test_phone_mirror import Desk

IP = "192.0.2.10:40123"
MOVED = "192.0.2.10:41999"  # where its Wireless debugging listens after it came back
MDNS = f"adb-{SERIAL}-AbCdEf._adb-tls-connect._tcp"
USB_BIT_RATE = 8_000_000  # scrcpy's default, and our server's over USB


def line(serial: str, state: str = "device") -> str:
    usb = "usb:1-2 " if ":" not in serial and "._tcp" not in serial else ""
    return f"{serial}               {state} {usb}product:pa3qxxx model:SM_S948B device:pa3q transport_id:3"


class Recording(FakeAdb):
    """FakeAdb that also keeps each argv whole, -s and --serial included: what adb and scrcpy are really told."""

    def __init__(self, phone, table):
        super().__init__(phone, table)
        self.argvs: list[list[str]] = []

    def _run(self, argv, timeout, stdin=None):
        self.argvs.append(list(argv))
        return super()._run(argv, timeout, stdin)

    def _spawn(self, argv):
        self.argvs.append(list(argv))
        return super()._spawn(argv)


def rig(*present: str, table=None):
    """A Phone whose adb lists `present` (serials, all ready) until a test changes `r.present`."""
    fp, desk = FakePhone(), Desk()
    r = SimpleNamespace(fp=fp, desk=desk, present=list(present), opened=[], links=[])
    adb = Recording(fp, {"devices -l": lambda args: "List of devices attached\n"
                         + "".join(line(s) + "\n" for s in r.present) + "\n", **(table or {})})

    def link(a, size):
        r.opened.append((a.serial, size))
        r.links.append(FakeLink(fp))
        return r.links[-1]

    def mirror(serial, size, title, corner):
        return Mirror(serial, size, title=title, corner=corner, spawn=desk.spawn, clients=desk.clients,
                      dispatch=desk.dispatch, monitors=desk.monitors)

    r.adb = adb
    r.phone = Phone(Config(phone_enabled=True), rules=UserRules, on_touch=lambda mono: None, clock=SessionClock(),
                    adb=adb, link=link, mirror=mirror)
    return r


def linked(r):
    return asyncio.run(r.phone.link())


def drop(r, *present: str):
    """The phone leaves (or moves): adb lists `present` now, and the link over the old transport ends."""
    r.present = list(present)
    r.links[-1].close()


@pytest.fixture
def phones():
    made = []
    yield lambda *a, **kw: made.append(rig(*a, **kw)) or made[-1]
    for r in made:
        r.phone.close()


# ---- which device ----------------------------------------------------------------------------------------------------
def test_a_phone_on_wifi_alone_is_linked_and_every_call_names_its_address(phones):
    r = phones(IP)
    assert linked(r).serial == IP
    adb, scrcpy = r.adb.exe, r.adb.scrcpy
    for argv in r.adb.argvs:
        if argv[0] == adb and argv[1] != "devices":
            assert argv[1:3] == ["-s", IP], argv
        elif argv[0] == scrcpy and argv[1:] != ["--version"]:
            assert f"--serial={IP}" in argv, argv
    assert f"--serial={IP}" in r.desk.spawned[0]


@pytest.mark.parametrize("wifi", [IP, MDNS])
def test_usb_wins_when_the_same_phone_is_also_on_wifi(phones, wifi):
    r = phones(wifi, SERIAL, table={"shell getprop ro.serialno": f"{SERIAL}\n"})
    assert linked(r).serial == SERIAL


def test_the_same_phone_twice_over_wifi_is_one_phone(phones):
    r = phones(MDNS, IP, table={"shell getprop ro.serialno": f"{SERIAL}\n"})
    assert linked(r).serial in (MDNS, IP)


def test_two_phones_are_still_one_too_many(phones):
    r = phones(SERIAL, IP, table={"shell getprop ro.serialno": "R5CX00TWO\n"})
    with pytest.raises(Unavailable) as got:
        linked(r)
    assert got.value is SEVERAL


def test_unplugging_usb_moves_the_link_and_the_mirror_to_the_same_phone_on_wifi(phones):
    r = phones(SERIAL, IP, table={"shell getprop ro.serialno": f"{SERIAL}\n"})
    assert linked(r).serial == SERIAL
    drop(r, IP)
    assert linked(r).serial == IP
    assert r.opened[-1][0] == IP
    assert f"--serial={IP}" in r.desk.spawned[-1]
    assert r.desk.children[0].poll() is not None, "the USB mirror is left running"


# ---- lighter streams over Wi-Fi --------------------------------------------------------------------------------------
def test_over_wifi_the_link_and_the_mirror_stream_smaller_and_slower(phones):
    usb = Config().phone_max_size
    assert WIFI_MAX_SIZE < usb and WIFI_BIT_RATE < USB_BIT_RATE
    r = phones(IP)
    linked(r)
    assert r.opened == [(IP, WIFI_MAX_SIZE)]
    assert f"--max-size={WIFI_MAX_SIZE}" in r.desk.spawned[0]
    assert f"--video-bit-rate={WIFI_BIT_RATE}" in r.desk.spawned[0]


def test_over_usb_the_streams_are_as_before(phones):
    r = phones(SERIAL)
    linked(r)
    assert r.opened == [(SERIAL, Config().phone_max_size)]
    assert not any(a.startswith("--video-bit-rate") for a in r.desk.spawned[0])


def test_our_server_streams_at_the_wifi_bit_rate_over_wifi(h264, tmp_path):  # noqa: F811
    jar = tmp_path / "scrcpy-server"
    jar.write_bytes(b"x")
    rates = {}
    for serial in (IP, SERIAL):
        tunnel = Tunnel(h264)
        adb = DeclaredAdb(table={"forward tcp:0": f"{tunnel.port}\n"})
        adb.attach(serial)
        link = ScrcpyLink.open(adb, 800, jar=str(jar))
        link.close()
        tunnel.close()
        script = next(c for c in adb.children if "app_process" in c.cmd).cmd
        rates[serial] = int(script.split("video_bit_rate=")[1].split()[0])
    assert rates == {IP: WIFI_BIT_RATE, SERIAL: USB_BIT_RATE}


# ---- a phone that dropped off ----------------------------------------------------------------------------------------
SERVICES = ("List of discovered mdns services\n"
            f"adb-{SERIAL}-AbCdEf\t_adb-tls-connect._tcp\t{MOVED}\n"
            "adb-R5CX00TWO-XyZaBc\t_adb-tls-connect._tcp\t192.0.2.99:37000\n"
            f"adb-{SERIAL}-AbCdEf\t_adb-tls-pairing._tcp\t192.0.2.10:42111\n")


def test_a_phone_that_dropped_off_wifi_is_asked_back_where_it_listens_now(phones):
    r = phones(IP, table={"shell getprop ro.serialno": f"{SERIAL}\n", "mdns services": SERVICES})

    def connect(args):
        if args[-1] == MOVED:
            r.present = [MOVED]
            return f"connected to {MOVED}\n"
        return f"failed to connect to {args[-1]}\n"
    r.adb.table["connect"] = connect
    linked(r)
    drop(r)
    assert linked(r).serial == MOVED
    asked = [c for c in r.adb.calls if c.startswith("connect")]
    assert f"connect {MOVED}" in asked
    assert not any("192.0.2.99" in c or "42111" in c for c in asked), "only our own phone's connect service"


def test_a_phone_that_stays_away_says_how_to_bring_it_back_and_is_not_asked_again_at_once(phones, monkeypatch):
    monkeypatch.setattr(_adb, "REJOIN_FIRST_S", 0.2)
    r = phones(IP, table={"shell getprop ro.serialno": f"{SERIAL}\n", "mdns services": SERVICES,
                          "connect": lambda args: f"failed to connect to {args[-1]}\n"})
    linked(r)
    drop(r)
    for _ in range(2):
        with pytest.raises(Unavailable) as got:
            linked(r)
        assert "Wireless debugging" in got.value.fix and "same Wi-Fi" in got.value.fix
    tries = [c for c in r.adb.calls if c.startswith("connect")]
    assert tries and set(tries) == {f"connect {MOVED}", f"connect {IP}"}
    asyncio.run(asyncio.sleep(0.25))
    with pytest.raises(Unavailable):
        linked(r)
    assert len([c for c in r.adb.calls if c.startswith("connect")]) == 2 * len(tries)


def test_a_phone_never_linked_is_never_connected_to(phones):
    r = phones(table={"mdns services": SERVICES})
    with pytest.raises(Unavailable) as got:
        linked(r)
    assert not any(c.startswith(("connect", "mdns")) for c in r.adb.calls)
    assert "Wireless debugging" in got.value.fix
