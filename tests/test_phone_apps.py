"""The phone's one policy (apps.refusal) and its place in the laptop's safety gate: the off-limits defaults, fail closed
on an unknown or locked phone, the user's rules matched on package and label, the phone's window kinds and its words
for acts with consequences, which leave the laptop's own wording alone."""
import pytest

from do_it.commands import parse_line
from do_it.phone.apps import (PHONE_KINDS, Fence, PhoneApp, Refusal, known, labelled, off_limits, refusal, resolve)
from do_it.safety.consequence import Consequence, Held, NeedsTarget, Where, judge
from do_it.safety.rules import Act, Deny, yours
from do_it.safety.user_rules import UserRules, compile_rules

NONE = UserRules()
INSTAGRAM = PhoneApp("com.instagram.android", "Instagram", ".activity.MainTabActivity")
SETTINGS = "com.android.settings"


def rules(*texts, apps=()):
    return compile_rules([{"text": t} for t in texts], known(apps))


@pytest.mark.parametrize("package, label", [
    ("com.google.android.apps.nbu.paisa.user", "Google Pay"), ("com.google.android.apps.walletnfcrel", "Google Wallet"),
    ("com.phonepe.app", "PhonePe"), ("net.one97.paytm", "Paytm"), ("in.org.npci.upiapp", "BHIM"),
    ("com.samsung.android.spay", "Samsung Wallet"), ("com.samsung.android.samsungpass", "Samsung Pass"),
    ("com.paypal.android.p2pmobile", "PayPal"), ("com.dreamplug.androidapp", "CRED"),
    ("com.sbi.lotusintouch", "YONO SBI"), ("com.snapwork.hdfc", "HDFC Bank"), ("com.csam.icici.bank.imobile", "iMobile"),
    ("com.axis.mobile", "Axis Mobile"), ("com.msf.kbank.mobile", "Kotak811"),
    ("com.google.android.apps.authenticator2", "Authenticator"), ("com.azure.authenticator", "Authenticator"),
    ("com.authy.authy", "Twilio Authy"), ("com.x8bit.bitwarden", "Bitwarden"), ("com.onepassword.android", "1Password"),
    ("com.kunzisoft.keepass.free", "KeePassDX"), ("com.lastpass.lpandroid", "LastPass"),
    ("proton.android.pass", "Proton Pass"), ("com.samsung.knox.securefolder", "Secure Folder"),
    ("com.samsung.android.biometrics.app.setting", ""),
])
def test_every_default_category_is_refused_and_hidden_by_package_alone_and_with_its_label(package, label):
    for app in (PhoneApp(package), PhoneApp(package, label)):
        got = refusal(app, NONE)
        assert isinstance(got, Refusal) and got.fence is Fence.OFF_LIMITS and got.hides, app
        assert app.named() in got.why


@pytest.mark.parametrize("app", [
    PhoneApp("com.phonepe.app.business"),  # a listed app's own family
    PhoneApp("com.example.newbank", "Example Bank"), PhoneApp("com.example.x", "Crypto Wallet"),
    PhoneApp("com.example.upi"),  # a word that is a whole segment of the package
    PhoneApp(SETTINGS, "Settings", ".Settings$SecurityDashboardActivity"),
    PhoneApp(SETTINGS, "Settings", "com.android.settings.Settings$BiometricsAndSecuritySettingsActivity"),
    PhoneApp(SETTINGS, "Settings", ".Settings$LockScreenSettingsActivity"),
])
def test_off_limits_reaches_families_words_and_the_security_pages_of_settings(app):
    assert off_limits(app) and refusal(app, NONE).fence is Fence.OFF_LIMITS


@pytest.mark.parametrize("app", [
    INSTAGRAM, PhoneApp("com.whatsapp", "WhatsApp"), PhoneApp("com.paypalx.notes", "Notes"),
    PhoneApp(SETTINGS, "Settings", ".Settings$WifiSettingsActivity"), PhoneApp(SETTINGS, "Settings", ".Settings"),
    PhoneApp("com.sec.android.app.clockpackage", "Clock"), PhoneApp("com.example.interface", "Surface"),
])
def test_ordinary_apps_and_pages_are_not_off_limits(app):
    assert off_limits(app) is None and refusal(app, NONE) is None


def test_an_unknown_or_locked_phone_fails_closed_without_greying_the_picture():
    for app in (None, PhoneApp("")):
        got = refusal(app, NONE)
        assert got.fence is Fence.UNKNOWN and not got.hides
    for app in (INSTAGRAM, PhoneApp("com.phonepe.app"), None):
        got = refusal(app, NONE, locked=True)
        assert got.fence is Fence.LOCKED and not got.hides and "unlock" in got.why


WA = PhoneApp("com.whatsapp", "WhatsApp")
W4B = PhoneApp("com.whatsapp.w4b", "WhatsApp Business")
PHONE_APPS = (WA, W4B, INSTAGRAM, PhoneApp("com.instagram.barcelona", "Threads"),
              PhoneApp("org.telegram.messenger", "Telegram"), PhoneApp("com.google.android.gm", "Gmail"),
              PhoneApp("com.google.android.youtube", "YouTube"), PhoneApp("com.facebook.katana", "Facebook"),
              PhoneApp("com.facebook.orca", "Messenger"))


@pytest.mark.parametrize("apps", [(), PHONE_APPS], ids=["before the phone links", "with the phone's apps"])
def test_a_rule_on_whatsapp_blocks_both_whatsapp_apps_labelled_or_not_and_hides_them(apps):
    mine = rules("Never open my WhatsApp", apps=apps)
    for app in (WA, W4B, PhoneApp("com.whatsapp"), PhoneApp("com.whatsapp.w4b")):
        got = refusal(app, mine)
        assert got.fence is Fence.RULE and got.hides and got.why.startswith('Your rule: "Never open my WhatsApp"'), app
    # WhatsApp's own namespace is WhatsApp's; an app that only mentions it, or whose name merely holds it, is not
    assert refusal(PhoneApp("com.whatsapp.helper"), mine).fence is Fence.RULE
    for app in (PhoneApp("com.gbwhatsapp", "GBWhatsApp"), PhoneApp("com.status.saver.whatsapp", "Status Saver"), INSTAGRAM):
        assert refusal(app, mine) is None, app


def test_a_rule_naming_a_phone_only_app_is_understood_once_the_phone_links():
    assert refusal(PhoneApp("com.dualspace.app", "Dual Space"), rules("Don't use Dual Space")) is None
    mine = rules("Don't use Dual Space", apps=(PhoneApp("com.dualspace.app", "Dual Space"),))
    assert refusal(PhoneApp("com.dualspace.app"), mine).fence is Fence.RULE


@pytest.mark.parametrize("rule, blocked, spared", [
    ("Never open Threads", "com.instagram.barcelona", "com.instagram.android"),
    ("Never open Instagram", "com.instagram.android", "com.google.android.youtube"),
    ("Never open Messenger", "com.facebook.orca", "org.telegram.messenger"),
    ("Never open Facebook", "com.facebook.katana", "com.facebook.orca"),
    ("Never open Gmail", "com.google.android.gm", "com.google.android.youtube"),
])
def test_a_rule_blocks_the_app_it_names_and_not_its_neighbours(rule, blocked, spared):
    mine = rules(rule, apps=PHONE_APPS)
    by = {a.package: a for a in PHONE_APPS}
    for app in (by[blocked], PhoneApp(blocked)):
        assert refusal(app, mine).fence is Fence.RULE, app
    for app in (by[spared], PhoneApp(spared)):
        assert refusal(app, mine) is None, app


def test_tier_1_applies_the_same_rule_match_to_the_phone():
    mine = rules("Never open my WhatsApp", "Never open Messenger", apps=PHONE_APPS)
    tap = parse_line('click 10 10 "Chats"', width=720, height=1560)

    def phone(app):
        return Where(app.package, f"{app.named()} on the phone", f"phone:R5CX/{app.package}", "phone")

    assert isinstance(yours(Act(tap, phone(W4B), mine=mine)), Deny)
    assert yours(Act(tap, phone(PhoneApp("org.telegram.messenger", "Telegram")), mine=mine)) is None


def test_the_off_limits_and_rule_fences_hide_the_picture_and_the_others_do_not():
    assert {f for f in Fence if f.hides} == {Fence.OFF_LIMITS, Fence.RULE}


# ---- the phone in the laptop's gate ----------------------------------------------------------------------------------
def phone_where(package):
    return Where(package, "X on the phone", f"phone:R5CX/{package}", "phone")


def test_the_phone_apps_have_the_laptops_kinds():
    assert phone_where("com.instagram.android").kinds == {"feed"}
    assert phone_where("com.zhiliaoapp.musically").kinds == {"feed"}
    assert phone_where("com.snapchat.android").kinds == {"feed"}
    assert phone_where("com.whatsapp").kinds == {"chat"}
    assert phone_where("org.thoughtcrime.securesms").kinds == {"chat"}
    assert phone_where("com.samsung.android.email.provider").kinds == {"mail"}
    assert phone_where("com.samsung.android.calendar").kinds == frozenset()
    assert phone_where("").kinds == frozenset()
    # a laptop window keeps reading its class and title
    assert Where("com.instagram.android", "Notes").kinds == frozenset()
    assert Where("firefox", "Instagram — Mozilla Firefox").kinds == {"feed"}


@pytest.mark.parametrize("package", [
    "com.android.chrome", "com.sec.android.app.sbrowser", "org.mozilla.firefox",  # browsers
    "com.google.android.apps.photos", "com.sec.android.gallery3d",  # galleries
    "com.lemon.lvoverseas", "com.instagram.basel",  # CapCut, Edits
])
def test_browsers_galleries_and_video_editors_get_the_second_look_a_feed_gets(package):
    assert phone_where(package).kinds == {"feed"}
    got = judge(parse_line("click 360 1475", width=720, height=1560), phone_where(package))
    assert isinstance(got, NeedsTarget) and "feed" in got.reason


def test_phone_kinds_are_only_kinds_the_laptop_gate_understands():
    assert set(PHONE_KINDS.values()) <= {"feed", "chat", "mail"}


@pytest.mark.parametrize("label, consequence", [
    ("Share", Consequence.POST), ("Share to", Consequence.POST), ("Post", Consequence.POST),
    ("Publish", Consequence.POST), ("Upload", Consequence.POST), ("Add to story", Consequence.POST),
    ("Send", Consequence.SEND), ("Delete", Consequence.DELETE), ("Discard", Consequence.DELETE),
    ("Remove", Consequence.DELETE), ("Pay", Consequence.PAY), ("Boost", Consequence.PAY), ("Promote", Consequence.PAY),
])
def test_the_phones_words_for_consequences_ask_first(label, consequence):
    got = judge(parse_line(f'click 360 1475 "{label}"', width=720, height=1560), phone_where("com.sec.android.gallery3d"))
    assert isinstance(got, Held) and got.consequence is consequence


def test_share_on_instagram_asks_on_the_phone_and_keeps_todays_answer_on_the_laptop():
    share = parse_line('click 360 1475 "Share"', width=720, height=1560)
    on_phone = judge(share, Where("com.instagram.android", "Instagram on the phone", "phone:R5CX", "phone"))
    assert isinstance(on_phone, Held) and on_phone.consequence is Consequence.POST
    assert "Instagram on the phone" in on_phone.question
    for laptop in (Where("firefox", "Instagram — Mozilla Firefox", "0x1"), Where("org.kde.dolphin", "Pictures", "0x2")):
        assert judge(share, laptop) is None, laptop


def test_an_unlabelled_tap_in_a_phone_feed_must_say_what_it_taps():
    got = judge(parse_line("click 360 1475", width=720, height=1560), phone_where("com.instagram.android"))
    assert isinstance(got, NeedsTarget) and "feed" in got.reason


# ---- names ------------------------------------------------------------------------------------------------------------
APPS = (PhoneApp("com.instagram.android", "Instagram"), PhoneApp("com.instagram.barcelona", "Threads"),
        PhoneApp("com.google.android.youtube", "YouTube"), PhoneApp("com.google.android.apps.youtube.music", "YouTube Music"),
        PhoneApp("com.whatsapp", "WhatsApp"))


def test_resolve_takes_a_package_then_a_label_then_a_label_it_starts():
    assert resolve("com.instagram.barcelona", APPS) == (APPS[1],)
    assert resolve("instagram", APPS) == (APPS[0],)
    assert resolve("You Tube", APPS) == (APPS[2],)
    assert resolve("Insta", APPS) == (APPS[0],)
    assert resolve("YouT", APPS) == (APPS[2], APPS[3])
    assert resolve("Telegram", APPS) == () and resolve("  ", APPS) == ()


def test_a_foreground_app_takes_its_label_from_the_app_list():
    front = PhoneApp("com.whatsapp", activity=".HomeActivity")
    assert labelled(front, APPS) == PhoneApp("com.whatsapp", "WhatsApp", ".HomeActivity")
    alien = PhoneApp("com.example.sideloaded", activity=".Main")
    assert labelled(alien, APPS) == alien and alien.named() == "com.example.sideloaded"


def test_known_names_each_app_by_its_label_and_package_only():
    got = {k.label: k.names for k in known(APPS)}
    assert got["Threads"] == {"threads", "cominstagrambarcelona"}
    assert len(got) == len(APPS)
