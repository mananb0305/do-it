"""The named things in the words being said, which the island's Listening line shows in its accent colour. Pure."""
import pytest

from do_it.island.model import tail
from do_it.island.words import spans, tail_spans

APPS = ("Spotify", "Firefox", "Files", "Google Chrome", "Settings", "Visual Studio Code")


def named(text: str, apps=APPS) -> list[str]:
    return [piece for piece, is_named in spans(text, apps) if is_named]


@pytest.mark.parametrize("text,expected", [
    ("hey open spotify and play kind of blue", ["spotify", "kind of blue"]),
    ("open firefox and search for the weather", ["firefox", "weather"]),
    ("play lo-fi beats on youtube", ["lo-fi beats"]),
    ('type "hello world" in the chat', ['"hello world"']),
    ("message Aesha that I will be late", ["Aesha"]),
    ("switch to google chrome", ["google chrome"]),
    ("Open Visual Studio Code then type main", ["Visual Studio Code", "main"]),
    ("open files", ["files"]),
])
def test_apps_and_the_objects_of_verbs_are_named(text, expected):
    assert named(text) == expected


@pytest.mark.parametrize("text", [
    "show the biggest files in downloads",  # an app name that is an everyday word, with no verb naming an app
    "what time is it",
    "play it again",
    "open it",
    "search for",
    "",
])
def test_text_with_nothing_named_has_no_spans_marked(text):
    assert named(text) == []


@pytest.mark.parametrize("text,expected", [
    ("spotify खोलो और kind of blue चलाओ", ["spotify", "kind of blue"]),
    ("spotify kholo aur arijit singh ke gaane chalao", ["spotify", "arijit singh ke gaane"]),
    ("google chrome kholo", ["google chrome"]),
])
def test_hindi_and_hinglish_name_what_comes_before_the_verb(text, expected):
    assert named(text) == expected


def test_hindi_with_nothing_named():
    assert named("डाउनलोड फ़ोल्डर की सबसे बड़ी फ़ाइलें दिखाओ") == []
    assert named("मौसम कैसा है") == []


def test_the_spans_give_the_text_back_exactly_and_never_overlap():
    for text in ("hey open spotify and play kind of blue", "…and then play kind of", "spotify खोलो और kind of blue चलाओ",
                 'open firefox, type "a b" and search for cats', "no apps known here", "  spaced  out  "):
        out = spans(text, APPS)
        assert "".join(piece for piece, _ in out) == text
        assert all(piece for piece, _ in out), "no empty pieces"
        assert all(not (a[1] and b[1]) for a, b in zip(out, out[1:])), "two named pieces in a row merge or part"


def test_with_no_apps_known_the_objects_still_show_and_a_tail_cut_mid_phrase_still_reads():
    assert named("hey open spotify and play kind of blue", ()) == ["spotify", "kind of blue"], "after open, play"
    assert named("i like spotify a lot", ()) == [], "an app name is only known from the desk's apps"
    assert named("i like spotify a lot") == ["spotify"]
    assert named("…and then play kind of") == ["kind of"], "the words so far, as they come"
    assert named("play " + "very " * 10 + "long") == ["very " * 5 + "very"], "at most six words"


def test_a_tail_keeps_what_was_named_before_its_cut():
    whole = "open firefox and then search for the weather in Ahmedabad tomorrow morning"
    shown = tail(whole)
    assert shown.startswith("…") and "search" not in shown, "the verb has scrolled off"
    out = tail_spans(shown, whole, APPS)
    assert "".join(p for p, _ in out) == shown
    assert [p for p, n in out if n] == ["weather"]
    assert tail_spans("hey open spotify", "hey open spotify", APPS) == spans("hey open spotify", APPS)
    assert tail_spans("…of blue and more", "play kind of blue and more", APPS) == \
        (("…", False), ("of blue", True), (" and more", False)), "cut inside a named thing: its end stays named"
    assert tail_spans("not its end", "something else", APPS) == spans("not its end", APPS)
