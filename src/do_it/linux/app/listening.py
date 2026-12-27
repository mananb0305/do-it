"""What hands-free listening keeps of what it hears: pure functions over the words, no audio and no GTK.

`junk`: what a speech engine makes of a cough, a breath or silence ("Thank you.", "you", "[BLANK_AUDIO]"). It never
starts a request and never cuts a running batch. `heed`: the words Always listening acts on, after the optional
"Do it, ..." and, for a new request, a check that the words read as one ("open...", "can you...", "no, ... instead",
"why can't you...", "my phone...") and not as someone talking about something ("she said click..."), unless they
follow Do It's answer. `ending`: when the words so far may close the utterance early, and when they must wait for more.

The request check is English only and looks at the start of each sentence or clause, so "Yeah, hi. Can you close
it?" is a request but "he told me to open it" is not. Words in another script, or with a language other than English
set, always pass it.
"""
from __future__ import annotations

import re

from . import fastpath
from .state import APP_NAME

# A whole command in few words: a short pause may end it. "no" and "wait" are not: a correction often follows them.
QUICK = frozenset({"stop", "stop it", "stop that", "stop now", "cancel", "undo", "redo", "yes", "yeah", "yep",
                   "okay", "ok", "go back", "never mind", "nevermind", "continue", "keep going", "pause", "that's it",
                   "done"})
KEEP = QUICK | {"no", "nope", "wait", "next", "back", "enter"}  # short words that are never dropped as junk
# A whole utterance that only says stop: it always counts, with the app's name required or not, so stopping by voice
# never needs the name. "no, stop", "stop please" and "wait wait" are the same words.
STOPS = frozenset({"stop", "stop it", "stop that", "stop now", "stop stop", "wait", "wait wait", "hold on", "cancel",
                   "cancel it", "cancel that", "never mind", "nevermind", "pause"})
STOP_EXTRAS = frozenset({"no", "please", "oh", "okay", "ok", "hey"})
# Whisper's words for silence, a cough or a keyboard: the subtitles it was trained on. Whole utterances only, so
# "thank you, now close it" is a request.
WHISPER_JUNK = frozenset({
    "thank you", "thank you very much", "thank you so much", "thanks", "thanks a lot", "thank you for watching",
    "thanks for watching", "thank you for listening", "thanks for listening", "please subscribe", "subscribe",
    "like and subscribe", "please like and subscribe", "you", "bye", "bye bye", "goodbye", "the end", "so", "i",
    "the", "a", "and", "oh", "huh", "see you next time", "see you in the next video", "i'll see you next time",
    "subtitles by the amara org community", "продолжение следует", "ご視聴ありがとうございました", "字幕by索兰娅",
})
FILLER = frozenset({"um", "umm", "uh", "uhh", "uh-huh", "hmm", "hm", "hmmm", "mm", "mmm", "mhm", "mm-hmm", "erm",
                    "er", "ah", "ahh", "eh", "huh"})
TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|♪+")  # [BLANK_AUDIO], (music), *cough*

# A new request starts with one of these, once the openers are off.
VERBS = frozenset("""
    add align apply archive arrange ask attach block bold book bookmark bring buy call cancel change check choose
    circle clear click close collapse compare compose connect continue copy create cut decline decrease delete
    describe disable dismiss do download drag draw drop edit email empty enable enter erase exit expand explain
    export fill filter find finish fix flip focus follow format forward fullscreen get give go google grab help hide
    highlight hit hold increase insert install italicize join jump keep label launch leave list load lock log look
    lower make mark maximise maximize message minimise minimize move mute navigate note open order paste pause pick
    pin play point post press print put quit raise read record redo refresh reload remind remove rename reopen repeat
    replace reply reset resize restart restore resume retry return reverse rewind rotate run save say scroll search
    select send set share show shut sign skip snooze sort split star start stop submit summarise summarize swipe
    switch take tap tell text toggle translate try turn type underline undo unmute unpin unselect update upload use
    view visit wait watch write zoom
""".split())
# Said before the request itself: dropped before the request is looked for.
OPENERS = frozenset({"ok", "okay", "so", "hey", "hi", "hello", "alright", "now", "then", "and", "but", "also", "um",
                     "uh", "oh", "well", "yes", "yeah", "just", "hmm", "please"})
# A correction: words that start with one of these always pass.
CORRECTIONS = frozenset({"no", "nope", "actually", "instead", "wait", "sorry", "not", "don't", "dont", "rather",
                         "stop", "cancel", "undo"})
FRAMES = (("can", "you"), ("could", "you"), ("would", "you"), ("will", "you"), ("can", "u"), ("could", "u"),
          ("i", "want", "you", "to"), ("i", "need", "you", "to"), ("i'd", "like", "you", "to"),
          ("i", "would", "like", "you", "to"), ("i", "want", "to"), ("i", "need", "to"), ("i'd", "like", "to"),
          ("i", "would", "like", "to"), ("i'd", "like"), ("let's",), ("let", "me"), ("help", "me"), ("show", "me"))
WH = frozenset({"what", "where", "which", "how", "why", "who", "when", "what's", "where's", "how's", "who's"})
AUX = frozenset({"is", "are", "was", "do", "does", "did", "can", "could", "should", "would", "will", "s", "much",
                 "many", "long", "far", "button", "menu", "tab", "window", "app", "one", "time", "day"})
ASK = frozenset({"is", "are", "did", "does", "do", "has", "have", "can"})  # "is it done?", "did it work?"
ASKED = frozenset({"it", "this", "that", "you", "there", "the", "my"})
# A question to Do It with "you" in it ("why can't you close it?"). Not "you know what I mean?".
ASKS = WH | ASK | {"could", "would", "will", "should", "can't", "won't", "aren't", "isn't", "doesn't", "didn't",
                   "couldn't", "wouldn't", "haven't", "hasn't"}
YOU = frozenset({"you", "your", "you're", "u", "yourself"})
DEVICES = frozenset({"phone", "mobile", "laptop", "screen", "computer", "desktop", "pc", "tablet"})  # "my phone..."
POINTERS = frozenset({"the", "that", "this", "those", "these"})  # "the other one", "that one"
ONES = frozenset({"one", "ones", "button", "link", "tab", "window", "icon", "file", "folder", "item", "row"})
# Romanised Hindi puts the verb last: "chrome kholo", "neeche scroll karo".
HINDI = frozenset({"karo", "kholo", "dikhao", "chalao", "likho", "bhejo", "dabao", "hatao", "jao", "chalo", "batao",
                   "lagao", "ruko", "bandh", "kijiye", "karna", "kar"})
# The words cannot end here: the sentence goes on.
JOINERS = frozenset({"then", "and", "to", "the", "a", "an", "or", "with", "into", "from", "of", "but", "for", "my",
                     "your", "called", "named", "saying", "says"})
ALONE = frozenset({"click", "type", "open", "press", "scroll", "search", "write", "select", "go", "switch", "close",
                   "find", "send", "move", "drag"})
NAME = re.escape(APP_NAME.lower()).replace(r"\ ", r"[\s-]?")
CALLED = re.compile(rf"^\W*(?:(?:hey|ok|okay)\W+)?{NAME}\b\W*", re.IGNORECASE)
CALLED_COMMA = re.compile(rf"^\W*(?:(?:hey|ok|okay)\W+)?{NAME}\s*[,:]\s*", re.IGNORECASE)


def words(text: str) -> list[str]:
    """Lower case, curly quotes made straight, punctuation off but for the apostrophe inside a word."""
    s = text.translate(str.maketrans({"’": "'", "‘": "'"})).lower()
    s = re.sub(r"[^\w\s'-]+", " ", s)
    s = re.sub(r"(?<!\w)['-]|['-](?!\w)", " ", s)
    return s.split()


def key(text: str) -> str:
    return " ".join(words(text))


def junk(text: str, engine: str = "whisper") -> bool:
    """True for words a speech engine made of no speech. `engine`: "whisper" (on this computer), "deepgram" or
    "sarvam". Whisper's subtitle phrases are junk only from Whisper: from the others they were said."""
    if key(text) in KEEP or fastpath.match(text):
        return False
    bare = TAGS.sub(" ", text)
    if not any(c.isalnum() for c in bare):
        return True
    said = words(bare)
    if all(w in FILLER for w in said):
        return True
    if engine != "whisper":
        return False
    sentences = [k for part in re.split(r"[.!?…。]+", bare) if (k := key(part))]
    if all(s in WHISPER_JUNK for s in sentences):
        return True
    return len(said) >= 2 and len(set(said)) == 1 and said[0] in WHISPER_JUNK  # "you you you"


def _after(said: list[str], start: tuple[str, ...]) -> list[str] | None:
    return said[len(start):] if tuple(said[: len(start)]) == start else None


def addressed(text: str, language: str = "en") -> bool:
    """Whether words that would start a new request read as one: an instruction, a question to Do It or a
    correction at the start of any sentence or clause, or words about the user's phone, laptop or screen. Narration
    and someone else's words ("she said click the blue one", "and then he left") do not."""
    if language not in ("en", "en-IN", "auto") or not text.isascii():
        return True
    said = words(text)
    if any(a == "my" and b.removesuffix("'s") in DEVICES for a, b in zip(said, said[1:])):
        return True
    return any(_asks(part) for part in [text, *re.split(r"[.!?…;,]+", text)] if words(part))


def _asks(text: str) -> bool:
    """`addressed` for one sentence or clause: what it starts with, once the openers are off."""
    if fastpath.match(text):
        return True
    said = words(text)
    rest = list(said)
    while rest and (rest[0] in OPENERS or rest[0] in CORRECTIONS or rest[:2] == ["never", "mind"]):
        if rest[0] in CORRECTIONS or rest[0] == "never":
            return True
        rest = rest[1:]
    if not rest:
        return key(text) in KEEP
    if "instead" in said or len(rest) <= 3 and rest[-1] in ("again", "please") or rest == ["one", "more", "time"]:
        return True
    if key(" ".join(rest)) in KEEP:
        return True
    for frame in FRAMES:
        if _after(rest, frame) is not None:
            return True
    first = rest[0]
    if first in VERBS:
        return True
    if first in ("double", "right", "left", "middle") and rest[1:2] == ["click"]:
        return True
    if first in WH and len(rest) >= 2 and (first.endswith("'s") or rest[1] in AUX):
        return True
    if first in ASK and len(rest) >= 2 and rest[1] in ASKED:
        return True
    if first in ASKS and any(w in YOU for w in rest):
        return True
    if first in POINTERS and len(rest) <= 5 and (rest[-1] in ONES or "one" in rest):
        return True
    return rest[-1] in HINDI


def called(text: str) -> str | None:
    """The words after the app's name when they start with it ("Do it, open Firefox" -> "open Firefox"), else
    None. "" when the name is all there is."""
    m = CALLED.match(text)
    return text[m.end():].strip() if m else None


def stopping(text: str) -> bool:
    """The words only say stop ("stop", "no, stop!", "wait", "cancel that please")."""
    said = words(text)
    while said and said[0] in STOP_EXTRAS:
        said = said[1:]
    while said and said[-1] in STOP_EXTRAS:
        said = said[:-1]
    return " ".join(said) in STOPS


def heed(text: str, steering: bool = False, language: str = "en", named: bool = False,
         following: bool = False) -> tuple[str | None, str]:
    """The words Always listening acts on, and "", or None and why they are ignored. `steering`: a task is running,
    so the words correct it or are more of what the user dictates, and only the name is required of them. `following`:
    Do It answered a moment ago, so words that do not read as a request are kept too ("the phone window now", "I don't
    understand"), with why as the second item. `named`: the user's setting that only words that begin with the app's
    name count; the name is taken off. Words that only say stop (`stopping`) count without it."""
    if named:
        rest = called(text)
        if rest is None and stopping(text):
            return text, ""
        if rest is None:
            return None, f"it does not begin with {APP_NAME}"
        return (rest, "") if rest else (None, "the name alone")
    if m := CALLED_COMMA.match(text):  # "Do it, open Firefox": said to Do It by name. "Do it again" is not.
        return (rest, "") if (rest := text[m.end():].strip()) else (None, "the name alone")
    if steering or addressed(text, language):
        return text, ""
    if following:
        return text, "it follows Do It's answer"
    return None, "it does not read as a request"


def ending(text: str) -> str:
    """"now": the words are a whole command ("scroll down", "stop"), so a short pause may end them. "wait": they
    cannot end here (a trailing "and", "then", "the", an open quote, a lone "click"), so the longer pause applies
    even after a full stop. "" otherwise: the sentence's own ending decides."""
    said = words(text)
    if not said:
        return ""
    plain = text.translate(str.maketrans({"“": '"', "”": '"'}))
    if plain.count('"') % 2 or text.count("“") > text.count("”"):
        return "wait"
    if said[-1] in JOINERS or len(said) == 1 and said[0] in ALONE:
        return "wait"
    # A click by name is only a candidate until the window is read ("click the second result" may go on), so it waits.
    if key(text) in QUICK or (m := fastpath.match(text)) and m.kind != "labels":
        return "now"
    return ""
