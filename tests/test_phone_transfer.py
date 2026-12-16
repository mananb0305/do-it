"""`transfer "path"` over FakeAdb: the plan's refusals and names, push to a partial then rename then scan, idempotence,
the broadcast fallback, and a stop mid-push leaving no file in the gallery."""
import pytest

from do_it.phone._adb import Cancelled, Ran
from do_it.phone._transfer import (APK, DEST_DIR, NOT_MEDIA, Transferred, TransferPlan, broadcast_script, candidates,
                                   parse_scan, plan, run, sizes)
from do_it.phone.fakes import SCAN_TEXT, FakeAdb, FakePhone

REMOTE = f"{DEST_DIR}/goa.mp4"
PARTIAL = f"{DEST_DIR}/.goa.mp4.do-it-partial"


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "Videos").mkdir(parents=True)
    (h / "Videos" / "goa.mp4").write_bytes(b"v" * 1234)
    return h


def _adb(table=None) -> FakeAdb:
    adb = FakeAdb(FakePhone(), table=table)
    adb.attach(adb.phone.serial)
    return adb


# ---- plan ------------------------------------------------------------------------------------------------------------
def test_a_video_in_home_plans_into_movies_do_it(home):
    p = plan("~/Videos/goa.mp4", home, {})
    assert p == TransferPlan((home / "Videos" / "goa.mp4").resolve(), 1234, REMOTE, PARTIAL, False)
    assert plan(str(home / "Videos" / "goa.mp4"), home, {}) == p


def test_the_same_name_and_size_there_is_scan_only(home):
    assert plan("~/Videos/goa.mp4", home, {"goa.mp4": 1234}).skip_push


def test_a_different_file_of_that_name_gets_a_number(home):
    p = plan("~/Videos/goa.mp4", home, {"goa.mp4": 99})
    assert (p.remote, p.partial, p.skip_push) == (f"{DEST_DIR}/goa (2).mp4", f"{DEST_DIR}/.goa (2).mp4.do-it-partial",
                                                  False)
    assert plan("~/Videos/goa.mp4", home, {"goa.mp4": 99, "goa (2).mp4": 1234}).skip_push


@pytest.mark.parametrize("said, why", [
    ("~/Videos/none.mp4", "no such file"),
    ("~/Videos", "not a file"),
    ("~/Videos/*.mp4", "glob"),
    ("/etc/hostname", "home"),
    ("~/../outside.mp4", "home"),
])
def test_a_path_that_cannot_go_says_why(home, said, why):
    (home.parent / "outside.mp4").write_bytes(b"x")
    got = plan(said, home, {})
    assert isinstance(got, str) and why in got


def test_only_media_goes_and_never_an_apk(home):
    (home / "notes.txt").write_text("x")
    (home / ".env").write_text("x")
    (home / "app.APK").write_bytes(b"x")
    assert plan("~/notes.txt", home, {}) == NOT_MEDIA
    assert plan("~/.env", home, {}) == NOT_MEDIA
    assert plan("~/app.APK", home, {}) == APK


def test_a_link_out_of_home_is_refused(home):
    outside = home.parent / "secret.mp4"
    outside.write_bytes(b"x")
    (home / "Videos" / "link.mp4").symlink_to(outside)
    assert "home" in plan("~/Videos/link.mp4", home, {})


def test_candidates_number_before_the_extension():
    assert candidates("goa.mp4")[:3] == ["goa.mp4", "goa (2).mp4", "goa (3).mp4"]
    assert candidates("clip")[1] == "clip (2)"


# ---- sizes -----------------------------------------------------------------------------------------------------------
def test_sizes_reads_the_names_that_are_there():
    adb = _adb()
    adb.phone.files[REMOTE] = 99
    assert sizes(adb, candidates("goa.mp4")) == {"goa.mp4": 99}
    assert sizes(adb, ["nope.mp4"]) == {}


# ---- run -------------------------------------------------------------------------------------------------------------
def test_run_pushes_to_a_partial_renames_and_scans(home):
    adb = _adb()
    p = plan("~/Videos/goa.mp4", home, sizes(adb, candidates("goa.mp4")))
    done = run(adb, p, alive=lambda: True)
    assert done == Transferred(REMOTE, "content://media/external_primary/video/media/1000000042", 1234, True)
    assert adb.phone.files == {REMOTE: 1234}
    assert adb.phone.scanned == ["/storage/emulated/0/Movies/Do It/goa.mp4"]
    pushed = [c for c in adb.calls if c.startswith("push ")]
    assert pushed == [f"push {p.local} {PARTIAL}"]
    assert adb.calls.index(pushed[0]) < next(i for i, c in enumerate(adb.calls) if c.startswith("shell mv -f"))


def test_sending_the_same_file_twice_only_scans_again(home):
    adb = _adb()
    run(adb, plan("~/Videos/goa.mp4", home, sizes(adb, candidates("goa.mp4"))), alive=lambda: True)
    again = run(adb, plan("~/Videos/goa.mp4", home, sizes(adb, candidates("goa.mp4"))), alive=lambda: True)
    assert again.pushed is False and again.remote == REMOTE
    assert sum(c.startswith("push ") for c in adb.calls) == 1 and len(adb.phone.scanned) == 2
    assert adb.phone.files == {REMOTE: 1234}


def test_a_stale_partial_is_removed_before_the_push(home):
    adb = _adb()
    adb.phone.files[PARTIAL] = 7
    run(adb, plan("~/Videos/goa.mp4", home, {}), alive=lambda: True)
    assert adb.phone.files == {REMOTE: 1234}


def test_a_stop_mid_push_leaves_no_file_in_the_gallery(home):
    phone = FakePhone()

    def killed(args):
        phone.files[args[-1]] = 500  # half the bytes landed under the partial name
        raise Cancelled("killed")

    adb = FakeAdb(phone, table={"push": killed})
    adb.attach(phone.serial)
    with pytest.raises(Cancelled):
        run(adb, plan("~/Videos/goa.mp4", home, {}), alive=lambda: True)
    assert REMOTE not in phone.files and PARTIAL not in phone.files and phone.scanned == []


def test_a_stop_that_lands_as_the_push_ends_renames_nothing(home):
    phone = FakePhone()
    stopped = []

    def push_then_stop(args):
        phone.files[args[-1]] = 1234
        stopped.append(True)
        return "1 file pushed\n"

    adb = FakeAdb(phone, table={"push": push_then_stop})
    adb.attach(phone.serial)
    with pytest.raises(Cancelled):
        run(adb, plan("~/Videos/goa.mp4", home, {}), alive=lambda: not stopped)
    assert REMOTE not in phone.files and phone.scanned == []


def test_a_stop_before_anything_touches_nothing(home):
    adb = _adb()
    with pytest.raises(Cancelled):
        run(adb, plan("~/Videos/goa.mp4", home, {}), alive=lambda: False)
    assert adb.calls == []


def test_the_broadcast_runs_when_scan_file_gives_no_uri(home):
    adb = _adb({"shell content call --uri content://media --method scan_file":
                Ran(1, b"", "java.lang.SecurityException: nope"),
                "shell am broadcast": "Broadcasting: Intent { act=android.intent.action.MEDIA_SCANNER_SCAN_FILE }\n"
                                      "Broadcast completed: result=0\n"})
    done = run(adb, plan("~/Videos/goa.mp4", home, {}), alive=lambda: True)
    assert done.uri is None and adb.phone.files == {REMOTE: 1234}
    assert adb.calls[-1] == f"shell {broadcast_script(REMOTE)}"


def test_the_broadcast_names_the_file_as_a_percent_encoded_file_uri():
    script = broadcast_script(REMOTE)
    assert "android.intent.action.MEDIA_SCANNER_SCAN_FILE" in script
    assert "file:///storage/emulated/0/Movies/Do%20It/goa.mp4" in script


@pytest.mark.parametrize("text, uri", [
    (SCAN_TEXT, "content://media/external_primary/video/media/1000000042"),
    ("Result: Bundle[{android.intent.extra.STREAM=content://media/external_primary/video/media/42}]\n",
     "content://media/external_primary/video/media/42"),
    ("Result: Bundle[{uri=content://media/external_primary/images/media/7, other=1}]\n",
     "content://media/external_primary/images/media/7"),
    ("Result: null\n", None),
    ("", None),
])
def test_scan_output_gives_the_content_uri(text, uri):
    assert parse_scan(text) == uri

