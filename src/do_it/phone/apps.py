"""The phone's apps: what they are called, which one is in front, and the one policy for which ones Do It may touch.
Pure: no I/O. Public.

One function, `refusal(app, rules, locked)`, answers "may input reach the phone while this app is in front, or may
`open` start it?" for every reader: the phone's input guard (per event), `Phone.op` (before `open`), and the frame mask
(a refusal that `hides` turns the phone picture grey and `withheld`). No reader re-derives any part of it.

The tables below are data so a test can list them and an agent editing them sees all of it:
- OFF_LIMITS_PACKAGES / OFF_LIMITS_WORDS / SETTINGS_*: never touched or seen by default (banking, payments, wallets,
  authenticators, password managers, Samsung Pass, the security pages of Settings).
- PHONE_KINDS: package -> the laptop's window kinds (consequence.KINDS: mail, chat, feed), so tier 1 and tier 2
  treat Instagram on the phone as a feed window, WhatsApp as a chat, as on the laptop. Browsers, galleries and video
  editors are feeds too: their taps get the same second look. No app is a "shop": the laptop
  asks before every click in a shop window, which is meant for a checkout page, not a whole shopping app.
- PHONE_CONSEQUENCE: the phone's words for acts with consequences ("Share", "Add to story"), on top of
  consequence.LABELS, read only when Where.device == "phone".
"""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass, replace
from typing import Iterable

from ..safety.consequence import Consequence
from ..safety.user_rules import Known, Rule, UserRules, refusal as broken, tight


@dataclass(frozen=True)
class PhoneApp:
    """An app on the phone. `activity` is set only for the app in front (the resumed activity's class)."""
    package: str  # com.instagram.android: the identity every rule keys on
    label: str = ""  # Instagram; "" until the app list has been read
    activity: str = ""  # .activity.MainTabActivity

    @property
    def names(self) -> tuple[str, ...]:
        """Tight names (user_rules.tight) a user rule may match: the label, the whole package, and its owner (the segment
        after the first: whatsapp in com.whatsapp.w4b), so "Never open WhatsApp" covers com.whatsapp.w4b. Other segments
        are not names: org.telegram.messenger is not Messenger, com.status.saver.whatsapp is not WhatsApp. A vendor whose
        namespace holds unrelated apps (com.google, com.facebook, ...) is no owner: "Never open Facebook" spares
        Messenger (com.facebook.orca)."""
        parts = self.package.split(".")
        owner = tight(parts[1]) if len(parts) > 1 and parts[1].lower() not in VENDORS else ""
        return tuple(dict.fromkeys(n for n in (tight(self.label), tight(self.package), owner) if n))

    def named(self) -> str:
        """How the model and the island read it: the label, or the package when no label is known."""
        return self.label or self.package


@dataclass(frozen=True)
class Foreground:
    """The phone at one read: the app in front and the lock screen. Swapped whole by the watch, never mutated."""
    app: PhoneApp | None  # None: unknown (screen off, the read failed): fail closed
    locked: bool  # the lock screen is up: nothing is touched until the user unlocks
    mono: float  # time.monotonic() at the end of the read


class Fence(enum.Enum):
    """Why the phone is refused. The order is the order `refusal` checks."""
    LOCKED = "locked"
    UNKNOWN = "unknown"
    OFF_LIMITS = "off_limits"
    RULE = "rule"

    @property
    def hides(self) -> bool:
        """The phone picture is grey and withheld from the model: an app it must not see. A lock screen or an unknown
        read is not hidden (an unknown would flash grey on every slow read)."""
        return self in (Fence.OFF_LIMITS, Fence.RULE)


@dataclass(frozen=True)
class Refusal:
    fence: Fence
    why: str  # what the model reads, one line

    @property
    def hides(self) -> bool:
        return self.fence.hides


# Package owners that are platforms or vendors of many unrelated apps, so not one app's name (PhoneApp.names).
VENDORS = frozenset({"android", "google", "samsung", "sec", "microsoft", "facebook", "meta", "amazon", "apple"})

LOCKED = "the phone is locked: ask the user to unlock it"
UNKNOWN_APP = "cannot tell which app is in front on the phone; look again"

OFF_LIMITS_PACKAGES: frozenset[str] = frozenset({
    # payments and wallets (India first, the user's market), then global
    "net.one97.paytm", "com.phonepe.app", "com.google.android.apps.nbu.paisa.user", "in.org.npci.upiapp",
    "in.amazon.mShop.android.shopping.upi", "com.mobikwik_new", "com.google.android.apps.walletnfcrel",
    "com.paypal.android.p2pmobile", "com.samsung.android.spay", "com.samsung.android.samsungpay.gear",
    "com.dreamplug.androidapp", "com.enstage.wibmo.hdfc", "com.freecharge.android",
    # banks
    "com.sbi.lotusintouch", "com.sbi.SBIFreedomPlus", "com.snapwork.hdfc", "com.csam.icici.bank.imobile",
    "com.axis.mobile", "com.msf.kbank.mobile", "com.bankofbaroda.mconnect",
    # authenticators, password managers, Samsung Pass, Secure Folder
    "com.google.android.apps.authenticator2", "com.azure.authenticator", "com.authy.authy",
    "com.x8bit.bitwarden", "com.onepassword.android", "com.agilebits.onepassword", "com.lastpass.lpandroid",
    "org.keepassdroid", "com.kunzisoft.keepass.free", "com.kunzisoft.keepass.libre", "proton.android.pass",
    "com.samsung.android.samsungpass", "com.samsung.android.authfw", "com.samsung.knox.securefolder",
    # the system's Allow and Install dialogs
    "com.google.android.permissioncontroller", "com.google.android.packageinstaller",
    "com.android.permissioncontroller", "com.android.packageinstaller",
})
# Matched on the label and on the package, where a word must be a whole segment (com.example.upi, not upiapp).
OFF_LIMITS_WORDS = re.compile(r"\b(bank|banking|upi|wallet|pay|authenticator|otp|password|passwords|vault|keepass"
                              r"|samsung pass|biometrics?)\b", re.I)
SETTINGS_PACKAGES = frozenset({"com.android.settings", "com.samsung.android.settings"})
# Matched on the resumed activity's class. Unverified on One UI 8: pin to what `dumpsys` prints on the S26.
SETTINGS_SECURITY = re.compile(r"Security|Biometric|Fingerprint|Face|Lock|Password|Credential|Encrypt|DeviceAdmin"
                               r"|Developer|AutoBlocker|SecureFolder|Knox|Privacy|Pass\b", re.A)

PHONE_KINDS: dict[str, str] = {
    "com.instagram.android": "feed", "com.instagram.barcelona": "feed", "com.facebook.katana": "feed",
    "com.twitter.android": "feed", "com.linkedin.android": "feed", "com.zhiliaoapp.musically": "feed",
    "com.google.android.youtube": "feed", "com.snapchat.android": "feed", "com.ss.android.ugc.trill": "feed",
    # browsers, galleries and video editors: a tap there can post, share or delete, so it gets a feed's second look
    "com.android.chrome": "feed", "com.sec.android.app.sbrowser": "feed", "org.mozilla.firefox": "feed",
    "com.google.android.apps.photos": "feed", "com.sec.android.gallery3d": "feed",
    "com.lemon.lvoverseas": "feed", "com.instagram.basel": "feed",  # CapCut, Edits
    "com.whatsapp": "chat", "com.whatsapp.w4b": "chat", "org.telegram.messenger": "chat",
    "org.thoughtcrime.securesms": "chat", "com.google.android.apps.messaging": "chat",
    "com.samsung.android.messaging": "chat", "com.facebook.orca": "chat", "com.discord": "chat", "com.Slack": "chat",
    "com.google.android.gm": "mail", "com.microsoft.office.outlook": "mail",
    "com.samsung.android.email.provider": "mail",
}
PHONE_CONSEQUENCE: dict[Consequence, re.Pattern] = {c: re.compile(p, re.I) for c, p in {
    Consequence.POST: r"^(share|post|publish|upload|add to (your )?story|your story|repost)\b",
    Consequence.SEND: r"^send\b",  # not "Reply": it opens a draft in mail and chat; on a feed IN_A_KIND asks
    Consequence.DELETE: r"^(delete|discard|remove|move to (the )?(trash|bin|recycle bin))\b",
    Consequence.PAY: r"^(pay|buy|subscribe|boost|promote)\b",
}.items()}


def off_limits(app: PhoneApp) -> str | None:
    """Why Do It never touches or sees this app by default, or None: its package (or one of its own family), a word of
    its label or package, or a security page of Settings."""
    if any(app.package == p or app.package.startswith(p + ".") for p in OFF_LIMITS_PACKAGES):
        return "it is a banking, payment, wallet, password or security app"
    if m := OFF_LIMITS_WORDS.search(app.label) or OFF_LIMITS_WORDS.search(app.package):
        return f'its name says "{m[0]}"'
    if app.package in SETTINGS_PACKAGES and SETTINGS_SECURITY.search(app.activity):
        return "it is a security page of Settings"
    return None


def ruled(app: PhoneApp, rules: UserRules) -> Rule | None:
    """The user's rule that names this app (PhoneApp.names), or None. Tier 1 reads it too, so one match decides."""
    names = set(app.names)
    return next((r for r in rules.rules if r.blocks and r.names & names), None)


def refusal(app: PhoneApp | None, rules: UserRules, locked: bool = False) -> Refusal | None:
    """THE phone policy. None: input may reach the phone with `app` in front (or `open` may start it).
    Order: locked -> unknown (app None: fail closed) -> off limits by default -> the user's own rules, matched on
    `app.names` and refused in their words (user_rules.refusal)."""
    if locked:
        return Refusal(Fence.LOCKED, LOCKED)
    if app is None or not app.package:
        return Refusal(Fence.UNKNOWN, UNKNOWN_APP)
    if why := off_limits(app):
        return Refusal(Fence.OFF_LIMITS, f"{app.named()} on the phone is off limits ({why}): Do It never touches or sees "
                                         "it; ask the user to do this part")
    if rule := ruled(app, rules):
        return Refusal(Fence.RULE, broken(rule, f"{app.named()} on the phone is an app it covers"))
    return None


def resolve(said: str, apps: Iterable[PhoneApp]) -> tuple[PhoneApp, ...]:
    """The apps `said` names: an exact package, then an exact label (tight), then labels that start with it. More than
    one hit is returned whole so `open` lists them and starts none, as linux/launch.py does on the laptop."""
    apps = tuple(apps)
    wanted, key = said.strip().lower(), tight(said)
    if not key:
        return ()
    for test in (lambda a: a.package.lower() == wanted, lambda a: tight(a.label) == key,
                 lambda a: tight(a.label).startswith(key)):
        if hits := tuple(a for a in apps if test(a)):
            return hits
    return ()


def labelled(app: PhoneApp, apps: Iterable[PhoneApp]) -> PhoneApp:
    """`app` (from a foreground read, no label) with its label from the app list."""
    return next((replace(app, label=a.label) for a in apps if a.package == app.package and a.label), app)


def known(apps: Iterable[PhoneApp]) -> list[Known]:
    """The phone's apps as user_rules.Known, so a rule naming an app only the phone has ("Never open PhonePe") is
    understood and enforced. The app recompiles the rules with laptop + phone Known when the phone links. Named by the
    label and the package only: an owner here would join every rule that names the app, so "Never open Threads"
    (com.instagram.barcelona) would block Instagram too."""
    return [Known(a.named(), frozenset({tight(a.label), tight(a.package)} - {""})) for a in apps]
