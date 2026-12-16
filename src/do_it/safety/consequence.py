"""Which acts have consequences: send, delete, pay, post.

A click at pixel coordinates mostly carries no element name: only GTK and Qt windows on Hyprland name the
button there (Control, checked in rules.py). What is left is the target text the model states
(`click X Y "Send"`), the window's class and title, and the keys that send. What none of those show gets
through; the README lists it under "Confirm before consequences".
"""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass

from ..commands import Command

TITLE_CHARS = 48
TYPED_CHARS = 60  # how much of typed text the question shows
BREAKS = "\r\n\u2028\u2029\x0b\x0c\x85"  # what ends a line: Enter, and the separators an app may take for it
LINE_BREAK = re.compile(f"[{BREAKS}]")
SPACE_OR_BREAK = re.compile(f"[ {BREAKS}]")
TAB_THEN_SPACE = re.compile(f"\t[\\s\\S]*[ {BREAKS}]")  # one text that moves the keyboard and then types where it may be a button
FIELD_FIRST = "click the field you mean first, then type"


class Consequence(enum.Enum):
    SEND = "send"
    DELETE = "delete"
    PAY = "pay"
    POST = "post"
    SYSTEM = "system"  # the session, the screen lock, a window or the shell

    @property
    def real(self) -> bool:
        """A send, a delete, a payment or a post: what test mode never does. A system question is not one."""
        return self is not Consequence.SYSTEM


ASKS = {Consequence.SEND: "Send this?", Consequence.DELETE: "Delete this?", Consequence.PAY: "Pay for this?",
        Consequence.POST: "Post this?", Consequence.SYSTEM: "Do this?"}

# What a label says it clicks. Nouns and neighbouring words ("Send feedback", "the first post in the feed",
# "Share screen") are not the act; a real Send, Delete, Pay or Post is. The model writes the label, so a model
# that lies about it gets through: the README lists that.
LABELS: dict[Consequence, re.Pattern] = {c: re.compile(p, re.I | re.A) for c, p in {
    Consequence.SEND: r"\bsend\b(?! (feedback|me|us|a code|a link|code|tips?)\b)"
                      r"|\bsubmit (application|order|payment|form|message|email|review|comment|post|report|request)\b",
    Consequence.DELETE: r"\bdelete\b|\berase (all|everything|disk|drive|data)\b|\bempty (the )?(trash|bin|recycle bin)\b"
                        r"|\bpermanently\b|^remove$|\bremove (account|all|everything|user|contact|member|device|card)\b"
                        r"|\bdiscard (draft|message|email|post)\b|\bclose account\b|\bmove to (the )?(trash|bin)\b",
    Consequence.PAY: r"\bpay\b(?! attention)|\bbuy (now|it|this|these)\b|^buy$|\bpurchase\b|\bplace (your |the |my )?order\b"
                     r"|\border now\b|\bdonate\b|\bconfirm (and pay|payment|(the |your |my )?order)\b"
                     r"|\bsubscribe (now|for)\b|\btransfer (money|funds|now|[$£€₹\d])|\bsubmit order\b"
                     r"|\b(complete|finish|finalize) (the |your |my )?(order|purchase|payment|checkout)\b"
                     r"|\bmake (a |the |your )?(payment|purchase|donation)\b|\bproceed to (payment|pay)\b"
                     r"|^(secure |express |guest )?check ?out( now| securely| as (a )?guest| with .{1,20})?$|\bproceed to check ?out\b",
    # post, publish and tweet name the act when the label starts with them, or call the button by it
    Consequence.POST: r"^(the )?(post|publish|tweet|retweet|repost)\b(?! (office|history|settings|guidelines|count|date|options|code|town|box|city|address|number)\b)"
                      r"|\b(and|&|then|to) (post|publish|tweet)$|\b(post|publish) button\b|\bshare (post|now|publicly)\b",
    Consequence.SYSTEM: r"\blog ?(out|off)\b|\bsign ?out\b|\bshut ?down\b|\bpower ?off\b|\breboot\b|\bsuspend\b|\bhibernate\b"
                        r"|^restart( now| computer| pc| system| device)?$|\brestart (now|computer|pc|system|device)\b"
                        r"|^lock( now| screen| session| computer)?$|\block (screen|session|computer)\b",
}.items()}
# Words that are the act only in a window of one kind: "Reply" posts on a feed and only opens a draft in mail.
IN_A_KIND: dict[str, tuple[Consequence, re.Pattern]] = {
    "feed": (Consequence.POST, re.compile(r"^(reply|comment)$", re.I)),
}
# In a checkout, any click may pay, so only what is plainly a way around the page or a form field passes.
PLAIN_IN_A_SHOP = re.compile(
    r"^(back|previous|cancel|close|edit( cart)?|search|home|menu|help|(view |go to )?(my )?(cart|basket)|add to (cart|basket)"
    r"|continue shopping|(apply )?(coupon|promo|discount)( code)?|apply|details|login|log in|sign in)$"
    r"|^(save for later|gift options|gift wrap|remove from (cart|basket))$"
    r"|\b(post code|name|e-?mail( address)?|phone( number)?|mobile( number)?|(street |billing |shipping )?address( line \d)?"
    r"|city|town( ?/ ?city)?|state|zip( code)?|postcode|postal code|pin ?code|landmark|country( ?/ ?region)?|card number"
    r"|expiry( date)?|expiration( date)?|cvv|cvc|security code|quantity|qty:? ?\d*|field|box|input)(\s*\((optional|required)\))?$",
    re.I)
# The noun use of "post": "the first post in the feed", "post from Ada".
NOT_POSTING = re.compile(r"\b(first|second|third|next|last|latest|top|recent|previous|this|that|each|every|any)\s+"
                         r"(\w+\s+)?post\b|\bposts?\s+(in|from|by|of|about)\b|\bposted\b", re.I)

BROWSERS = (r"mozilla firefox|firefox|google chrome|chromium|brave|vivaldi|microsoft edge|zen browser|librewolf|floorp"
            r"|waterfox|opera|epiphany")
BROWSER_CLASS = re.compile(r"firefox|chrom|brave|vivaldi|edge|zen|librewolf|floorp|waterfox|opera|epiphany|falkon|qutebrowser",
                           re.I)
# A browser adds its name to the end of every title, then sometimes a profile or a mode ("Brave - Personal",
# "Mozilla Firefox Private Browsing"). Where the class says it is a browser, everything after its name goes.
BROWSER_TAIL = re.compile(rf"\s+[-–—]\s+(?:{BROWSERS})\b[^-–—]*(?:\s+[-–—]\s+[^-–—]+)?$", re.I)
BROWSER_ANY = re.compile(rf"\s+[-–—]\s+(?:{BROWSERS})\b.*$", re.I)


def _on(name: str) -> str:
    """A product that is the page's whole title or its last part: `Home / X`, `Feed | LinkedIn`, `(3) Facebook`."""
    return rf"(?:^|[|•/–—-]\s?)(?:\(\d+\)\s?)?(?:{name})(?: photos and videos)?$"


def _seg(names: str) -> str:
    """A product that is a whole part of the title: `Slack | general | Acme`, `general - Acme - Slack`. A headline that
    only starts with its name ("Telegram bans scam channels") is not the product's own page."""
    return rf"(?:^|\s[-–—|•/]\s)(?:\(\d+\)\s)?(?:{names})(?:\s+web)?(?=\s[-–—|•/]\s|$)"


NEVER = r"(?!)"
# Window kinds. The class names a desktop app. A browser's class says nothing, so web apps go by the page title
# without the browser's name; products with a common word for a name ("signal", "element", "teams") only count by
# their class or in a form the product uses.
KINDS: dict[str, tuple[re.Pattern, re.Pattern]] = {k: (re.compile(app, re.I), re.compile(page, re.I)) for k, (app, page) in {
    "mail": (r"thunderbird|betterbird|evolution|kmail|geary|mailspring|claws-mail|trojita|proton-?mail",
             r"^(new (message|e-?mail|mail)|compose( new)?( message| mail| e-?mail)?|write|draft|reply|forward)(:|$)"
             r"|^(re|fwd?):"
             r"|(gmail|outlook|proton ?mail|fastmail|yahoo mail|zoho mail|webmail)$"),
    "chat": (r"slack|discord|vesktop|legcord|telegram|\bsignal\b|whatsapp|zapzap|\belement\b|teams|zulip|skype"
             r"|ferdium|mattermost|nheko|fractal|pidgin",
             _seg("slack|discord|telegram|whatsapp|messenger|zulip|skype|mattermost|microsoft teams|google chat")
             + r"|^element \|"),
    "shop": (NEVER,
             r"^(secure |express |guest )?checkout\b|\|\s?(secure )?checkout\b|\bshopping (cart|basket)\b"
             r"|^(your |my )?(cart|basket)\b|^(secure )?payment( details| method| information)?(\s[-|–—]|$)|\bplace your order\b"
             r"|\bbilling (address|details|information)\b|^pay with \w+" + "|" + _seg("paypal|stripe|razorpay")),
    "feed": (NEVER,
             r"\bx\.com\b|" + "|".join(_on(n) for n in ("x", "twitter", "facebook", "instagram", "linkedin", "mastodon",
                                                           "threads"))),
}.items()}


@dataclass(frozen=True)
class Where:
    """The window under a click, or with the keyboard, from the compositor. Empty when unknown."""
    app: str = ""
    title: str = ""
    address: str = ""
    device: str = ""  # "" for a laptop window, "phone" for the app in front on the phone (app is its package)

    @property
    def kinds(self) -> frozenset[str]:
        if self.device == "phone":  # the app in front on the phone: its package is its kind
            from ..phone.apps import PHONE_KINDS  # lazy: do_it.phone.apps imports this module

            return frozenset({PHONE_KINDS[self.app]} if self.app in PHONE_KINDS else ())
        page = (BROWSER_ANY if BROWSER_CLASS.search(self.app) else BROWSER_TAIL).sub("", self.title)
        return frozenset(k for k, (app, title) in KINDS.items() if app.search(self.app) or title.search(page))

    def named(self) -> str:
        title = self.title if len(self.title) <= TITLE_CHARS else self.title[:TITLE_CHARS] + "…"
        return f" in {title}" if title else ""


@dataclass(frozen=True)
class Control:
    """What accessibility says an act lands on, never a value: for typing, whether the keyboard is in a password field;
    for a click, the name of the button there. Empty when it is not known."""
    password: bool = False
    name: str = ""


class WindowUnreadable(Exception):
    """The compositor can name windows on this desktop but did not, this time."""

    MESSAGE = "could not tell which window this is; look again"


@dataclass(frozen=True)
class Held:
    consequence: Consequence
    question: str
    where: Where


@dataclass(frozen=True)
class NeedsTarget:
    reason: str


KEY_WORDS = {"control": "Ctrl", "return": "Enter", "cmd": "Super", "option": "Alt", "forwarddelete": "Delete",
             "escape": "Esc"}


def unside(key: str) -> str:
    """A key without its left or right: rightshift is shift, right stays right."""
    return key.removeprefix("right") if key.startswith("right") and key != "right" else key


def _plain_key(key: str) -> str:
    key = unside(key)
    return KEY_WORDS.get(key) or (key.title() if len(key) > 1 else key.upper())


def combo(keys) -> str:
    return "+".join(dict.fromkeys(_plain_key(k) for k in keys))


def describe(cmd: Command) -> str:
    """What the act does, in the words the user is shown: no coordinates and no command line."""
    a = cmd.args
    at = f' "{a["target"]}"' if a.get("target") else " at the marked spot"
    match cmd.verb:
        case "click" | "double":
            name = "Double-click" if cmd.verb == "double" else \
                {"right": "Right-click", "middle": "Middle-click"}.get(a["button"], "Click")
            return f"{name}{at}" + (f" {a['count']} times" if a.get("count", 1) > 1 else "")
        case "drag":
            return "Drag onto" + (f' "{a["target"]}"' if a.get("target") else " the marked spot")
        case "hold" if a["key"] == "mouse":
            return f"Hold the mouse button down{at}"
        case "hold":
            return f"Hold {combo([a['key']])}"
        case "press":
            return f"Press {combo(a['keys'])}"
        case "type":
            text = " ".join(a["text"].split())
            shown = f'Type "{text[:TYPED_CHARS]}{"…" if len(text) > TYPED_CHARS else ""}"'
            return shown + (" and press Enter" if LINE_BREAK.search(a["text"]) else "")
        case "scroll":
            return "Scroll"
        case "move":
            return "Move the pointer"
    return cmd.verb.capitalize()


def _ask(consequence: Consequence, what: str, where: Where) -> Held:
    return Held(consequence, f"{ASKS[consequence]}\n{what}{where.named()}", where)


def _plain(names) -> set[str]:
    return {unside(k) for k in names}


NEEDS = {"drag": 'drag X1 Y1 X2 Y2 "what it ends on"', "hold": 'click X Y "what it is" instead of hold mouse'}


def _enter(keys: set[str]) -> bool:
    """Enter, or the control codes a text field takes for it (ctrl+m is CR, ctrl+j is LF)."""
    return "return" in keys or "control" in keys and bool(keys & {"m", "j"})


def _tabbed_here(place: Where, tabbed) -> bool:
    return place.address in tabbed or "*" in tabbed  # "*": a Tab pressed where the window could not be read


def _keyboard(place: Where, keys: set[str], tabbed: bool) -> Consequence | None:
    """What an Enter or Space does in a window of each kind. `tabbed`: Do It has pressed Tab since its last click or
    typed text there, so the keyboard may be on a button, and Enter or Space presses it."""
    enter = _enter(keys)
    ctrl = bool(keys & {"control", "cmd"})
    activates = enter or "space" in keys
    line_break = enter and ("shift" not in keys or ctrl)  # shift+Enter is a new line; ctrl+shift+Enter is not
    for kind, consequence, sends in (
            ("mail", Consequence.SEND, enter and ctrl or tabbed and activates),
            ("chat", Consequence.SEND, line_break or tabbed and activates),
            ("shop", Consequence.PAY, activates),
            ("feed", Consequence.POST, line_break or tabbed and activates)):
        if sends and kind in place.kinds:
            return consequence
    return None


def says(text: str, place: Where) -> frozenset[Consequence]:
    """What a click's label, or a button's name, says the click does, from its words alone."""
    text = text.replace("_", " ")
    out = {c for c, p in LABELS.items() if p.search(text) and not (c is Consequence.POST and NOT_POSTING.search(text))}
    return frozenset(out | {c for kind, (c, p) in IN_A_KIND.items() if kind in place.kinds and p.search(text)})


def judge(cmd: Command, where, held=(), tabbed=frozenset()) -> Held | NeedsTarget | None:
    """None: nothing here needs the user. Held: ask first. NeedsTarget: the model must say what it clicks.
    `where`: a Where, or a function that reads it, called only when the answer depends on the window.
    `held`: the keys Do It holds down now, which join the keys of a press or a typed line break.
    `tabbed`: the windows where Do It pressed Tab since its last click or typed text."""
    look = where if callable(where) else (lambda: where)
    a = cmd.args
    if cmd.verb in ("click", "double", "drag") or cmd.verb == "hold" and a["key"] == "mouse":
        if label := a.get("target"):
            label = label.replace("_", " ")  # \b would not see Send in Send_
            for consequence, pattern in LABELS.items():
                if pattern.search(label) and not (consequence is Consequence.POST and NOT_POSTING.search(label)):
                    return _ask(consequence, describe(cmd), look())
            place = look()
            if place.device == "phone":  # the phone's own words for an act with consequences ("Share", "Add to story")
                from ..phone.apps import PHONE_CONSEQUENCE

                for consequence, pattern in PHONE_CONSEQUENCE.items():
                    if pattern.search(label.strip()):
                        return _ask(consequence, describe(cmd), place)
            for kind, (consequence, pattern) in IN_A_KIND.items():
                if kind in place.kinds and pattern.search(label):
                    return _ask(consequence, describe(cmd), place)
            if "shop" in place.kinds and not PLAIN_IN_A_SHOP.search(label.strip()):
                return _ask(Consequence.PAY, describe(cmd), place)
            return None
        if kinds := look().kinds:
            return NeedsTarget(f"this is a {'/'.join(sorted(kinds))} window, so say what you are clicking: "
                               f"{NEEDS.get(cmd.verb, 'click X Y \"what it is\"')}")
        return None
    if cmd.verb == "type":
        text = a["text"]
        if shortcut := _plain(held) & {"control", "cmd", "option"}:
            return NeedsTarget(f"release {combo(sorted(shortcut))} before typing: with it held, typed letters are shortcuts")
        spaced = SPACE_OR_BREAK.search(text)
        late = TAB_THEN_SPACE.search(text)
        if not (spaced and (tabbed or late) or LINE_BREAK.search(text)):
            return None
        place = look()
        if not place.kinds:
            return None
        if spaced and (_tabbed_here(place, tabbed) or late):
            return NeedsTarget(f"{FIELD_FIRST}: after a Tab the keyboard may be on a button, and a space or Enter presses it")
        keys = _plain([*held, "return"])
        if consequence := _keyboard(place, keys, False):
            return _ask(consequence, describe(cmd) + (f" while holding {combo(held)}" if held else ""), place)
        return None
    if cmd.verb not in ("press", "hold"):
        return None
    typed = a["keys"] if cmd.verb == "press" else [a["key"]]
    names = [*held, *typed]
    keys = _plain(names)
    deleting = "shift" in keys and keys & {"delete", "forwarddelete"}
    if not deleting and not (_enter(keys) or "space" in keys):
        return None
    place = look()
    if deleting:
        return _ask(Consequence.DELETE, f"Press {combo(names)}", place)
    if consequence := _keyboard(place, keys, _tabbed_here(place, tabbed) or "tab" in keys):
        return _ask(consequence, f"Press {combo(names)}", place)
    return None
