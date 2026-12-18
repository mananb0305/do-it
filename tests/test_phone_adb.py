"""The phone's adb transport: every parser over Android 14/15/16 samples, the helpers over FakeAdb, and the real
subprocess transport (tracked children, cancel, close, timeouts) over a stand-in executable, never a phone."""
import os
import subprocess
import threading
import time

import pytest

from do_it.phone._adb import (CORNER_SCRIPT, FOREGROUND_SCRIPT, MARK, NAME_SCRIPT, NO_ADB, SIZE_SCRIPT, Adb, AdbError,
                              Cancelled, Device, DeviceState, Ran, Unavailable, finger_down, lines, parse_devices,
                              parse_corner, parse_foreground, parse_launcher, parse_list_apps, parse_name,
                              parse_size, parse_touch_node)
from do_it.phone._wire import Size
from do_it.phone.apps import PhoneApp
from do_it.phone.fakes import (APPS, FINGER_LINES, FORWARD_PORT, GETEVENT_PL, TOUCH_NODE, FakeAdb, FakePhone,
                               corners_text, devices_text, foreground_text, list_apps_text, size_text)


# ---- adb devices -l --------------------------------------------------------------------------------------------------
def test_devices_reads_each_state_and_the_model():
    text = ("* daemon not running; starting now at tcp:5037\n* daemon started successfully\nList of devices attached\n"
            "R5CX00FAKE             device usb:1-2 product:pa3qxxx model:SM_S948B device:pa3q transport_id:3\n"
            "R5CX00TWO              unauthorized usb:1-3 transport_id:4\n"
            "emulator-5554          offline transport_id:5\n"
            "R5CX00REC              recovery usb:1-4 transport_id:6\n"
            "0123456789ABCDEF       no permissions (missing udev rules? user is in the plugdev group)\n\n")
    assert parse_devices(text) == [Device("R5CX00FAKE", DeviceState.READY, "SM-S948B"),
                                   Device("R5CX00TWO", DeviceState.UNAUTHORIZED),
                                   Device("emulator-5554", DeviceState.OFFLINE)]
    assert parse_devices(devices_text("X", "none")) == []


def test_devices_over_fake_adb_needs_no_serial():
    phone = FakePhone()
    adb = FakeAdb(phone)
    assert adb.devices() == [Device(phone.serial, DeviceState.READY, phone.model)]
    phone.state = "unauthorized"
    assert adb.devices()[0].state is DeviceState.UNAUTHORIZED


def test_a_device_call_before_attach_fails():
    with pytest.raises(AdbError):
        FakeAdb(FakePhone()).foreground()


# ---- the app in front and the lock screen ----------------------------------------------------------------------------
A14 = ("  topResumedActivity=ActivityRecord{c3e5b2a u0 com.instagram.android/com.instagram.mainactivity."
       "InstagramMainActivity t1234}\n    mKeyguardShowing=false\n"
       f"{MARK}\n    mShowingDream=false mDreamingLockscreen=false mDreamingSleepToken=null\n")
A15 = ("  topResumedActivity=ActivityRecord{1f3c2d0 u0 com.whatsapp/.Main t45}\n"
       "    mKeyguardShowing=false\n"
       f"{MARK}\n    mShowingDream=false mDreamingLockscreen=true mDreamingSleepToken=null\n")
A16 = ("  topResumedActivity=ActivityRecord{189794231 u0 com.sec.android.app.launcher/.activities.LauncherActivity t2 "
       "d0}\n    mKeyguardShowing=true\n"
       f"{MARK}\n    mShowingDream=false mDreamingLockscreen=false mDreamingSleepToken=null\n")


def test_foreground_reads_the_resumed_activity_on_android_14_15_16():
    fg = parse_foreground(A14, 5.0)
    assert fg.app == PhoneApp("com.instagram.android", "", "com.instagram.mainactivity.InstagramMainActivity")
    assert (fg.locked, fg.mono) == (False, 5.0)
    assert parse_foreground(A15, 1.0).app == PhoneApp("com.whatsapp", "", ".Main")
    assert parse_foreground(A16, 1.0).app.package == "com.sec.android.app.launcher"


def test_the_window_managers_keyguard_wins_over_the_policys_stale_dream_flag():
    assert parse_foreground(A15, 1.0).locked is False  # mDreamingLockscreen stays true after an unlock
    assert parse_foreground(A16, 1.0).locked is True


def test_without_the_window_managers_line_the_policy_line_decides():
    assert parse_foreground(foreground_text("com.whatsapp", ".Main", locked=True), 1.0).locked is True
    assert parse_foreground(foreground_text("com.whatsapp", ".Main", locked=False), 1.0).locked is False
    old = f"  mResumedActivity: ActivityRecord{{8c1f2a3 u0 com.whatsapp/.Main t4}}\n{MARK}\n  isKeyguardShowing=true\n"
    fg = parse_foreground(old, 1.0)
    assert fg.app.package == "com.whatsapp" and fg.locked is True


def test_the_last_resumed_activity_is_not_the_one_in_front():
    text = (f"  mLastResumedActivity: ActivityRecord{{a1 u0 com.phonepe.app/.Main t9}}\n"
            f"  topResumedActivity=ActivityRecord{{b2 u0 com.whatsapp/.Main t8}}\n{MARK}\n")
    assert parse_foreground(text, 1.0).app.package == "com.whatsapp"


def test_another_users_app_is_still_read():
    text = f"  topResumedActivity=ActivityRecord{{a1 u150 com.whatsapp/.Main t9}}\n{MARK}\n"
    assert parse_foreground(text, 1.0).app.package == "com.whatsapp"


@pytest.mark.parametrize("text", ["", f"{MARK}\n", f"  topResumedActivity=null\n{MARK}\n mDreamingLockscreen=false\n",
                                  "error: device offline\n"])
def test_no_resumed_activity_is_an_unknown_app(text):
    assert parse_foreground(text, 1.0).app is None


def test_foreground_over_fake_adb_follows_the_phone():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    before = time.monotonic()
    fg = adb.foreground()
    assert fg.app.package == "com.sec.android.app.launcher" and fg.mono >= before
    phone.launch("com.instagram.android")
    phone.locked = True
    fg = adb.foreground()
    assert fg.app.package == "com.instagram.android" and fg.locked


def test_a_missing_keyguard_line_does_not_lose_the_app():
    adb = FakeAdb(FakePhone(), table={f"shell {FOREGROUND_SCRIPT}": Ran(
        1, b"  topResumedActivity=ActivityRecord{1 u0 com.whatsapp/.Main t4}\n@@\n", "")})
    adb.attach("R5CX00FAKE")
    fg = adb.foreground()
    assert fg.app.package == "com.whatsapp" and fg.locked is False


# ---- size and rotation -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tail, rotated", [
    ("      SurfaceOrientation: 0\n", False),
    ("      SurfaceOrientation: 1\n", True),
    ("      SurfaceOrientation: 3\n", True),
    ("    Viewport INTERNAL: displayId=0, uniqueId=local:4630946, port=129, orientation=ROTATION_90, "
     "logicalFrame=[0, 0, 3120, 1440], physicalFrame=[0, 0, 3120, 1440], deviceSize=[1440, 3120], isActive=[true]\n",
     True),
    ("    Viewport INTERNAL: displayId=0, uniqueId=local:4630946, port=129, orientation=ROTATION_180, "
     "logicalFrame=[0, 0, 1440, 3120]\n", False),
    ("    Viewport INTERNAL: displayId=0, orientation=2, logicalFrame=[0, 0, 1440, 3120]\n", False),
    ("    Viewport INTERNAL: displayId=0, orientation=3, logicalFrame=[0, 0, 3120, 1440]\n", True),
    ("", False),
])
def test_size_follows_the_rotation_in_each_format(tail, rotated):
    text = f"Physical size: 1440x3120\n{MARK}\n{tail}"
    assert parse_size(text) == (Size(3120, 1440) if rotated else Size(1440, 3120))


def test_an_override_size_wins_over_the_physical_one():
    assert parse_size(f"Physical size: 1440x3120\nOverride size: 1080x2340\n{MARK}\n  SurfaceOrientation: 1\n") \
        == Size(2340, 1080)


def test_no_size_is_an_error():
    with pytest.raises(ValueError):
        parse_size(f"{MARK}\n")


def test_screen_size_over_fake_adb():
    adb = FakeAdb(FakePhone(), table={f"shell {SIZE_SCRIPT}": size_text(orientation=1)})
    adb.attach("R5CX00FAKE")
    assert adb.screen_size() == Size(3120, 1440)


# ---- the phone's name ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("device, bluetooth, model, name", [
    ("Ravi's S26 Ultra", "Galaxy S26 Ultra", "SM-S948B", "Ravi's S26 Ultra"),
    ("null", "Galaxy S26 Ultra", "SM-S948B", "Galaxy S26 Ultra"),
    ("null", "", "SM-S948B", "SM-S948B"),
    ("", "null", "", ""),
])
def test_the_name_is_the_users_device_name_else_bluetooth_name_else_model(device, bluetooth, model, name):
    assert parse_name(f"{device}\n{MARK}\n{bluetooth}\n{MARK}\n{model}\n") == name


def test_the_name_over_fake_adb_is_one_shell_call():
    adb = FakeAdb(FakePhone(name="Ravi's S26 Ultra"))
    adb.attach("R5CX00FAKE")
    assert adb.name() == "Ravi's S26 Ultra" and adb.calls == [f"shell {NAME_SCRIPT}"]


# ---- the screen's corners --------------------------------------------------------------------------------------------
# InsetsState.dump's line in `dumpsys window displays` (RoundedCorner#toString, Point#toString), for a 1440 x 3120 panel
AOSP_CORNERS = ("      mRoundedCorners=RoundedCorners{["
                "RoundedCorner{position=TopLeft, radius=108, center=Point(108, 108)}, "
                "RoundedCorner{position=TopRight, radius=108, center=Point(1332, 108)}, "
                "RoundedCorner{position=BottomRight, radius=108, center=Point(1332, 3012)}, "
                "RoundedCorner{position=BottomLeft, radius=108, center=Point(108, 3012)}]}\n")


@pytest.mark.parametrize("text, share", [
    (AOSP_CORNERS, 108 / 1440),
    (corners_text(108, 108, Size(3120, 1440)), 108 / 1440),  # turned: still a share of the shorter side
    (corners_text(96, 120, Size(1080, 2340)), 120 / 1080),  # top and bottom differ: the larger
])
def test_the_corner_is_the_largest_radius_as_a_share_of_the_screens_shorter_side(text, share):
    assert parse_corner(text) == pytest.approx(share)


@pytest.mark.parametrize("text", [
    corners_text(0),  # NO_ROUNDED_CORNERS: radius=0 at Point(0, 0)
    "      mRoundedCorners=null\n",
    "",
    "cmd: Can't find service: window\n",
])
def test_a_phone_that_declares_no_corner_has_none(text):
    assert parse_corner(text) is None


def test_the_corner_over_fake_adb_is_one_shell_call():
    adb = FakeAdb(FakePhone(), {f"shell {CORNER_SCRIPT}": corners_text(144)})
    adb.attach("R5CX00FAKE")
    assert adb.corner() == pytest.approx(144 / 1440) and adb.calls == [f"shell {CORNER_SCRIPT}"]


# ---- apps ------------------------------------------------------------------------------------------------------------
def test_list_apps_reads_labels_packages_and_long_labels():
    apps = {**APPS, "com.example.long": ("A label that is thirty chars!!", False),
            "com.example.longer": ("Samsung Internet Browser Beta Long", False), "com.sp.ace": ("Two  Words", False)}
    got = parse_list_apps(list_apps_text(apps))
    assert {(a.package, a.label) for a in got} == {(p, label) for p, (label, _) in apps.items()}
    assert all(a.activity == "" for a in got)


def test_list_apps_skips_scrcpys_own_lines():
    text = ("scrcpy 5.1 <https://github.com/Genymobile/scrcpy>\nINFO: ADB device found:\n"
            "INFO:     -->   (usb)  R5CX00FAKE                        device  SM-S948B\n"
            "/usr/share/scrcpy/scrcpy-server: 1 file pushed, 0 skipped. 95.2 MB/s (90980 bytes in 0.001s)\n"
            "[server] INFO: Device: [samsung] samsung SM-S948B (Android 16)\n[server] INFO: List of apps:\n"
            " - Instagram                      com.instagram.android\n")
    assert parse_list_apps(text) == (PhoneApp("com.instagram.android", "Instagram"),)


def test_list_apps_over_fake_adb_runs_scrcpy_for_this_phone():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    assert {a.package for a in adb.list_apps()} == set(APPS)
    assert adb.calls[-1] == "scrcpy --list-apps"


# ---- launching and keys ----------------------------------------------------------------------------------------------
def test_launcher_reads_the_component_and_none_when_there_is_none():
    text = ("priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\n"
            "com.instagram.android/com.instagram.mainactivity.LauncherActivity\n")
    assert parse_launcher(text) == "com.instagram.android/com.instagram.mainactivity.LauncherActivity"
    assert parse_launcher("No activity found\n") is None
    assert parse_launcher("") is None


def test_open_then_keys_over_fake_adb():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    component = adb.launcher("com.instagram.android")
    adb.start(component)
    assert phone.current == "instagram"
    adb.key("back")
    adb.key("home")
    assert phone.pressed == ["back", "home"] and phone.current == "home"
    with pytest.raises(AdbError):
        adb.launcher("com.not.there")


def test_a_start_the_activity_manager_refuses_is_an_error():
    refused = "Starting: Intent { cmp=a/.B }\nError type 3\nError: Activity class {a/a.B} does not exist.\n"
    adb = FakeAdb(FakePhone(), table={"shell am start -n": refused})
    adb.attach("R5CX00FAKE")
    with pytest.raises(AdbError, match="does not exist"):
        adb.start("a/.B")


def test_degraded_hands_reach_the_phone_in_device_pixels():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    x, y = phone.button("Instagram").center
    adb.tap(x * 2, y * 2)
    assert phone.current == "instagram"
    adb.swipe(100, 2000, 100, 600, 300)
    adb.text("goa trip")
    assert phone.swipes == [((50, 1000), (50, 300))] and phone.texts == ["goa trip"]
    with pytest.raises(ValueError):
        adb.text("गोवा 🌊")


def test_text_with_shell_characters_reaches_the_phone_whole():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    adb.text("it's $HOME; `rm` & \"x\"")
    assert phone.texts == ["it's $HOME; `rm` & \"x\""]


def test_forward_screencap_and_push():
    phone = FakePhone()
    adb = FakeAdb(phone, table={"forward --remove": Ran(
        1, b"", "adb: error: listener 'tcp:1' not found")})
    adb.attach(phone.serial)
    assert adb.forward("scrcpy_0000002a") == FORWARD_PORT
    adb.unforward(1)  # already gone: not an error
    assert adb.screencap()[:2] == b"\xff\xd8"


# ---- the touchscreen -------------------------------------------------------------------------------------------------
def test_the_touch_node_is_the_direct_multitouch_device():
    assert parse_touch_node(GETEVENT_PL) == TOUCH_NODE
    pen = GETEVENT_PL.replace('"sec_touchscreen"', '"sec_e-pen"').replace("    INPUT_PROP_DIRECT\n", "    <none>\n")
    assert parse_touch_node(pen) is None


def test_no_readable_input_device_is_no_node():
    denied = ("could not open /dev/input/event4, Permission denied\n"
              "could not open /dev/input/event2, Permission denied\n")
    assert parse_touch_node(denied) is None
    adb = FakeAdb(FakePhone(), table={"shell getevent -pl": denied})
    adb.attach("R5CX00FAKE")
    assert adb.touch_node() is None


def test_a_finger_down_is_the_down_lines_only():
    downs = [line for line in FINGER_LINES if finger_down(line)]
    assert downs == ["EV_ABS       ABS_MT_TRACKING_ID   00000a1b", "EV_KEY       BTN_TOUCH            DOWN"]
    assert finger_down("/dev/input/event4: EV_KEY       BTN_TOUCH            DOWN")
    assert not finger_down("/dev/input/event4: EV_ABS       ABS_MT_TRACKING_ID   ffffffff")
    assert not finger_down("")
    assert not finger_down("EV_KEY       KEY_VOLUMEDOWN       DOWN")


def test_lines_reads_a_child_until_it_ends():
    phone = FakePhone()
    adb = FakeAdb(phone)
    adb.attach(phone.serial)
    child = adb.spawn_shell(f"getevent -lq {TOUCH_NODE}")
    phone.finger()
    got = []
    reader = threading.Thread(target=lambda: got.extend(lines(child)))
    reader.start()
    _wait(lambda: len(got) == len(FINGER_LINES))
    child.kill()
    reader.join(2)
    assert not reader.is_alive() and tuple(got) == FINGER_LINES


# ---- the real transport over a stand-in executable -------------------------------------------------------------------
@pytest.fixture
def fake_exe(tmp_path):
    """An "adb" that sleeps for `shell sleep N`, prints its args otherwise, and exits 3 for `shell fail`."""
    exe = tmp_path / "adb"
    exe.write_text('#!/bin/sh\nshift 2\nif [ "$1 $2" = "shell fail" ]; then echo "error: closed" >&2; exit 3; fi\n'
                   'if [ "$1" = "shell" ]; then case "$2" in sleep*) exec $2;; esac; fi\n'
                   'if [ "$1" = "stdin" ]; then exec cat; fi\necho "$@"\n')
    exe.chmod(0o755)
    return str(exe)


def _adb(exe: str) -> Adb:
    adb = Adb(exe=exe)
    adb.attach("R5CX00FAKE")
    return adb


def test_sh_returns_stdout_and_raises_with_the_last_error_line(fake_exe):
    adb = _adb(fake_exe)
    assert adb.sh("echo hi") == "shell echo hi\n"
    with pytest.raises(AdbError, match="error: closed"):
        adb.sh("fail")
    assert adb._run(adb.argv("stdin"), 5, stdin=b"bytes in").out == b"bytes in"


def test_a_missing_adb_is_unavailable_with_the_fix(tmp_path):
    adb = _adb(str(tmp_path / "nope"))
    with pytest.raises(Unavailable) as e:
        adb.sh("true")
    assert e.value is NO_ADB


def test_a_timeout_kills_the_child_and_raises(fake_exe):
    adb = _adb(fake_exe)
    start = time.monotonic()
    with pytest.raises(AdbError) as e:
        adb._run(adb.argv("shell", "sleep 30"), timeout=0.3)
    assert not isinstance(e.value, Cancelled) and time.monotonic() - start < 5


def test_cancel_kills_only_the_runs_in_flight_that_adb_started(fake_exe):
    adb = _adb(fake_exe)
    stranger = subprocess.Popen(["sleep", "30"])
    watcher = adb.spawn_shell("sleep 30")
    errors = []

    def push():
        try:
            adb._run(adb.argv("shell", "sleep 30"), timeout=60)
        except Exception as exc:
            errors.append(exc)

    pusher = threading.Thread(target=push)
    pusher.start()
    try:
        _wait(lambda: _sleeping(watcher.pid, stranger.pid) >= 1)
        time.sleep(0.2)
        adb.cancel()
        pusher.join(5)
        assert not pusher.is_alive() and len(errors) == 1 and isinstance(errors[0], Cancelled)
        assert stranger.poll() is None and watcher.poll() is None
        adb.cancel()  # idempotent, nothing in flight
        assert adb.sh("echo after") == "shell echo after\n"  # a cancel does not poison the next call
        adb.close()
        _wait(lambda: watcher.poll() is not None)
        assert stranger.poll() is None
        adb.close()
    finally:
        stranger.kill()
        stranger.wait()


def _sleeping(*not_these: int) -> int:
    """Children of this test process running `sleep`, other than `not_these`."""
    me = os.getpid()
    n = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) in not_these:
            continue
        try:
            stat = open(f"/proc/{pid}/stat").read()
        except OSError:
            continue
        name, rest = stat[stat.index("(") + 1: stat.rindex(")")], stat[stat.rindex(")") + 2:].split()
        n += name == "sleep" and int(rest[1]) == me
    return n


def _wait(cond, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        threading.Event().wait(0.01)

