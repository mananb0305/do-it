"""Which of the words being said name a thing: an app this desk has, or what comes after "play", "open", "search for",
"type" (or before "chalao", "खोलो" ...), or something quoted. The island shows those in its accent colour, so the user
sees at a glance what Do It took as the object of the request. Pure: text in, spans out.

    spans("hey open spotify and play kind of blue", apps)
        -> (("hey open ", False), ("spotify", True), (" and play ", False), ("kind of blue", True))
"""
from __future__ import annotations

import re
from typing import Iterable

Span = tuple[str, bool]

# App names that are also everyday words: they mark an app only right after a verb that opens or names one, so "show
# the biggest files" lights nothing while "open files" does.
GENERIC = frozenset("""
    files settings terminal calculator videos music camera clocks clock maps weather contacts calendar help console disks
    characters fonts logs software photos notes mail screenshot web chess mines sudoku boxes connections extensions tour
    text editor document viewer image viewer archive manager system monitor about color picker
    """.split()) | frozenset({"text editor", "document viewer", "image viewer", "archive manager", "system monitor"})

APP_VERBS = r"open|launch|start|switch to|go to|focus|close|quit|in|on|using|with"
# English verbs whose object follows them, up to a joint word or a stop.
OBJECT_VERBS = (r"play|open|launch|start|search for|search|look up|look for|find|google|type|write|message|text|"
                r"email|call|switch to|go to")
JOINT = r"and|then|that|in|on|with|using|from|to|for|please|now|after|before|aur|phir|फिर|और"
# Hindi and Hinglish verbs come after their object: "kind of blue चलाओ", "spotify kholo".
VERBS_AFTER = (r"खोलो|खोल दो|चलाओ|चला दो|बजाओ|लगाओ|लिखो|टाइप करो|ढूंढो|ढूँढो|सर्च करो|"
               r"kholo|khol do|chalao|chala do|bajao|lagao|likho|type karo|dhundo|dhoondo|search karo")
MAX_OBJECT_WORDS = 6

_QUOTED = re.compile(r"\"[^\"]+\"|“[^”]+”|'[^']+'|‘[^’]+’")
_OBJECT = re.compile(rf"\b(?:{OBJECT_VERBS})\s+(?:(?:the|a|an|my|some)\s+)?(?!(?:{JOINT}|me|it|this|them)\b)(.+?)"
                     rf"(?=\s+(?:{JOINT})\b|\s*[,.?!;:।]|$)", re.IGNORECASE)
_BEFORE = re.compile(rf"(?:^|(?<=[,.?!;:।])\s*|(?<=\s)(?:{JOINT})\s+)(\S(?:.*?\S)??)\s+(?:{VERBS_AFTER})(?=\s|$|[,.?!;:।])",
                     re.IGNORECASE)


def _words(text: str, start: int, end: int) -> tuple[int, int] | None:
    """(start, end) of at most MAX_OBJECT_WORDS words of text[start:end], from the left; None when it is empty."""
    found = list(re.finditer(r"\S+", text[start:end]))[:MAX_OBJECT_WORDS]
    if not found:
        return None
    return start + found[0].start(), start + found[-1].end()


def _app_marks(text: str, apps: Iterable[str]) -> list[tuple[int, int]]:
    names = sorted({a.strip().lower() for a in apps if len(a.strip()) >= 2}, key=len, reverse=True)
    if not names:
        return []
    alternation = "|".join(re.escape(n) for n in names)
    out = []
    for m in re.finditer(rf"(?<![\w-])({alternation})(?![\w-])", text, re.IGNORECASE):
        name = m[1].lower()
        before = text[:m.start()].rstrip().lower()
        after = text[m.end():].lstrip().lower()
        named = (re.search(rf"\b(?:{APP_VERBS})$", before) is not None
                 or re.match(rf"(?:{VERBS_AFTER})(?:\s|$)", after) is not None)
        if name not in GENERIC or named:
            out.append((m.start(), m.end()))
    return out


def marks(text: str, apps: Iterable[str] = ()) -> list[tuple[int, int]]:
    """The (start, end) of every named thing in `text`, sorted, none overlapping (the earliest, then the longest wins).
    `apps`: the names of the apps this desk has (launch.read_entries' Entry.name)."""
    found = [(m.start(), m.end()) for m in _QUOTED.finditer(text)]
    found += _app_marks(text, apps)
    for m in _OBJECT.finditer(text):
        if (span := _words(text, m.start(1), m.end(1))) is not None:
            found.append(span)
    for m in _BEFORE.finditer(text):
        start, end = m.start(1), m.end(1)
        words = list(re.finditer(r"\S+", text[start:end]))[-MAX_OBJECT_WORDS:]  # the words just before the verb
        if words:
            found.append((start + words[0].start(), start + words[-1].end()))
    out: list[tuple[int, int]] = []
    for s, e in sorted(found, key=lambda se: (se[0], -(se[1] - se[0]))):
        if out and s < out[-1][1]:
            continue
        out.append((s, e))
    return out


def spans(text: str, apps: Iterable[str] = ()) -> tuple[Span, ...]:
    """`text` cut into (piece, named) spans, in order: their pieces joined give `text` back exactly."""
    out: list[Span] = []
    at = 0
    for s, e in marks(text, apps):
        if s > at:
            out.append((text[at:s], False))
        out.append((text[s:e], True))
        at = e
    if at < len(text):
        out.append((text[at:], False))
    return tuple(out)


def tail_spans(tail: str, whole: str, apps: Iterable[str] = ()) -> tuple[Span, ...]:
    """`spans` of the end of `whole` that `tail` shows (model.tail: maybe "…" and then the last words), judged on all of
    `whole`, so a thing named before the cut ("search for | the weather") is still named after it. A `tail` that is
    not the end of `whole` is judged on its own."""
    words = " ".join(whole.split())
    shown = tail[1:] if tail.startswith("…") else tail
    if not shown or not words.endswith(shown):
        return spans(tail, apps)
    cut = len(words) - len(shown)
    out: list[Span] = [("…", False)] if tail.startswith("…") else []
    at = 0
    for piece, named in spans(words, apps):
        end = at + len(piece)
        if end > cut:
            out.append((piece[max(0, cut - at):], named))
        at = end
    merged: list[Span] = []
    for piece, named in out:
        if merged and merged[-1][1] == named:
            merged[-1] = (merged[-1][0] + piece, named)
        else:
            merged.append((piece, named))
    return tuple(merged)
