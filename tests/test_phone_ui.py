"""Android UI hierarchy (`uiautomator dump`) controls, `click @"Name"` on the phone, and password-field detection."""
import asyncio

from do_it.phone._adb import UI_DUMP_SCRIPT, Ran
from do_it.phone._ui import parse_ui, password_focused, pick
from do_it.phone._wire import Size
from test_phone_session import act, look, phoned, until


SAMPLE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" bounds="[0,0][1440,3120]">
    <node class="android.widget.EditText" text="hello" content-desc="Message box" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" password="false" checked="false" bounds="[40,2600][1100,2800]" />
    <node class="android.widget.Button" text="Send" content-desc="" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" password="false" checked="false" bounds="[1140,2600][1400,2800]" />
    <node class="android.widget.EditText" text="supersecret" content-desc="PIN" clickable="true" enabled="true" focusable="true" focused="true" scrollable="false" password="true" checked="false" bounds="[100,1000][1340,1200]" />
    <node class="android.widget.TextView" text="918273645" content-desc="" clickable="true" enabled="true" focusable="false" focused="false" scrollable="false" password="false" checked="false" bounds="[100,400][600,500]" />
  </node>
</hierarchy>"""


def test_parse_ui_scales_to_frame_hides_password_and_secrets():
    items = parse_ui(SAMPLE_XML, Size(720, 1560))
    names = [(c.role, c.name, c.middle, c.password) for c in items]
    assert names == [
        ("field", "Message box", (285, 1350), False),
        ("button", "Send", (635, 1350), False),
        ("field", "PIN", (360, 550), True),
    ]
    assert password_focused(items)
    hit, err = pick(items, "send")
    assert err == "" and hit is not None and hit.middle == (635, 1350)


def test_observe_phone_lists_controls_and_click_by_name_taps_them(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            seen = await look(d)
            assert any('button "Instagram"' in c for c in seen["controls"])
            out = await act(d, 'click @"Instagram"')
            assert out == ['click @"Instagram" (ok)'], out
            assert d.fp.taps == ["Instagram"] and d.fp.current == "instagram"

    asyncio.run(run())


def test_phone_hides_controls_when_app_is_withheld(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.fp.go("phonepe")
            seen = await look(d)
            assert seen["phone"]["withheld"] and "controls" not in seen

    asyncio.run(run())


def test_phone_password_field_is_detected_from_ui_dump(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.adb.table[f"shell {UI_DUMP_SCRIPT}"] = SAMPLE_XML
            d.fp.go("share")
            await until(lambda: d.s.phone._eyes.newest().changed)
            await look(d)
            assert d.s.phone.password_focused()

    asyncio.run(run())


def test_slow_ui_dump_backs_off_so_observe_stays_fast(monkeypatch, tmp_path):
    async def run():
        async with phoned(monkeypatch, tmp_path) as d:
            d.s.phone.cfg.heartbeat_s = 0.0
            calls_before = d.adb.calls.count(f"shell {UI_DUMP_SCRIPT}")
            d.adb.table[f"shell {UI_DUMP_SCRIPT}"] = Ran(1, b"", "timeout")
            d.fp.go("instagram")
            await until(lambda: d.s.phone._eyes.newest().changed)
            await look(d)
            after_fail = d.adb.calls.count(f"shell {UI_DUMP_SCRIPT}")
            assert after_fail == calls_before + 1
            d.fp.go("create")
            await look(d)
            assert d.adb.calls.count(f"shell {UI_DUMP_SCRIPT}") == after_fail

    asyncio.run(run())
