"""What one finished piece of the user's speech means to a `when heard` order: keys to press, nothing, or the end
of the order. No guess ever presses a key: a word is a key only if it is one of the order's key names or one of a
few sound-alikes for them."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Literal

STOPS = frozenset({"stop", "wait", "enough", "pause", "halt", "hold", "freeze", "cancel", "quit", "abort",
                   "no", "don't", "undo"})
FILLERS = frozenset({"uh", "um", "er", "ah", "hmm", "okay", "ok", "yeah", "and", "then", "now", "go", "please", "so"})

# Only where the sound is close and the word is not a command the user might mean ("done", "let", "light" and
# "town" are left out on purpose).
SOUNDS_LIKE = {
    "up": ("op", "app"),
    "down": ("dawn",),
    "left": ("lift",),
    "right": ("write", "rite"),
}


@dataclass(frozen=True)
class Verdict:
    kind: Literal["press", "ignore", "unheard", "end"]
    keys: tuple[str, ...] = ()
    misses: tuple[str, ...] = ()


def vocabulary(keys: tuple[str, ...]) -> dict[str, str]:
    heard = {k: k for k in keys}
    for key in keys:
        for word in SOUNDS_LIKE.get(key, ()):
            heard.setdefault(word, key)
    return heard


def words(text: str) -> list[str]:
    """Unicode words, lower case: letters and digits of any script, their combining marks, and apostrophes inside."""
    out, word = [], ""
    for ch in text.lower().replace("’", "'"):
        if ch.isalnum() or unicodedata.category(ch).startswith("M") or ch == "'" and word:
            word += ch
        elif word:
            out.append(word.rstrip("'"))
            word = ""
    return [w for w in out + [word.rstrip("'")] if w]


def english(language: str) -> bool:
    return language == "en" or language.startswith("en-")


def understand(text: str, vocab: dict[str, str], language: str = "en") -> Verdict:
    said = spoken = words(text)
    if STOPS.intersection(spoken):
        return Verdict("end")
    if english(language):
        spoken = [w for w in spoken if w not in FILLERS]
    if not spoken:
        return Verdict("ignore")
    if all(w in vocab for w in spoken):
        return Verdict("press", tuple(vocab[w] for w in spoken))
    if english(language):
        if len(said) == 1:
            return Verdict("unheard", misses=said)
        unknown = tuple(w for w in spoken if w not in vocab)
        if len(spoken) - len(unknown) > len(unknown):
            return Verdict("press", tuple(vocab[w] for w in spoken if w in vocab), unknown)
    return Verdict("end")
