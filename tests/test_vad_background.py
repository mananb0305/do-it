"""The VAD against steady background sound, with synthetic PCM generated in memory only."""
from __future__ import annotations

import array
import math
import random

import pytest

from do_it.audio.vad import EnergyVAD, rms_dbfs

RATE = 24000


def amp(db):
    return 32768 * 10 ** (db / 20)


def pcm(samples):
    return array.array("h", (max(-32768, min(32767, int(x))) for x in samples)).tobytes()


def hum(seconds, db, start=0.0):
    """A steady tone at the given RMS level."""
    a = amp(db) * math.sqrt(2)
    n = int(RATE * seconds)
    return pcm(a * math.sin(2 * math.pi * 220 * (start * RATE + i) / RATE) for i in range(n))


def fan(seconds, db, seed=1):
    """Steady broadband noise at the given RMS level."""
    rng = random.Random(seed)
    a = amp(db)
    return pcm(rng.gauss(0, a) for _ in range(int(RATE * seconds)))


def music(seconds, db):
    """A bed of three tones that swells 5 dB twice a second."""
    a = amp(db) / math.sqrt(1.5)
    tones = lambda i: sum(math.sin(2 * math.pi * f * i / RATE) for f in (196, 330, 523))
    swell = lambda i: 10 ** (2.5 * math.sin(2 * math.pi * 2 * i / RATE) / 20)
    return pcm(a * swell(i) * tones(i) for i in range(int(RATE * seconds)))


def word(seconds, db):
    """A spoken-word stand-in: a voice-pitched tone whose loudness swings with the syllables."""
    a = amp(db) / math.sqrt(0.1875)  # RMS of (0.5 - 0.5 cos)^2 * sin is sqrt(0.375 / 2)
    syllables = lambda i: 0.5 - 0.5 * math.cos(2 * math.pi * 4 * i / RATE)
    return pcm(a * syllables(i) * math.sin(2 * math.pi * 180 * i / RATE) for i in range(int(RATE * seconds)))


def mix(*parts):
    arrays = [array.array("h", p) for p in parts]
    n = max(len(a) for a in arrays)
    out = array.array("h", bytes(2 * n))
    for a in arrays:
        for i, x in enumerate(a):
            out[i] = max(-32768, min(32767, out[i] + x))
    return out.tobytes()


def silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def run(vad, stream, chunk_ms=50):
    """The (kind, seconds) of each start and end, and the length of each utterance."""
    events, lengths = [], []
    step = RATE * chunk_ms // 1000 * 2
    for i in range(0, len(stream), step):
        for e in vad.feed(stream[i : i + step]):
            if e.kind != "speech":
                events.append((e.kind, round(e.t, 2)))
            if e.kind == "end":
                lengths.append(len(e.pcm) / 2 / RATE)
    return events, lengths


def test_the_repro_a_steady_tone_does_not_run_to_the_cap():
    vad = EnergyVAD(rate=RATE, hangover_ms=400)
    events, lengths = run(vad, hum(30, -40))
    assert [k for k, _ in events].count("start") <= 1
    assert all(n < 5 for n in lengths)
    assert vad.noise_db > -50  # it learned the sound


@pytest.mark.parametrize("chunk_ms", [20, 30, 100])
def test_the_chunk_size_does_not_matter(chunk_ms):
    _, lengths = run(EnergyVAD(rate=RATE, hangover_ms=400), hum(30, -40), chunk_ms)
    assert len(lengths) <= 1 and all(n < 4 for n in lengths)


@pytest.mark.parametrize("make", [hum, fan, music])
@pytest.mark.parametrize("db", [-40, -30, -20, -13])
def test_steady_background_makes_at_most_one_short_utterance(make, db):
    vad = EnergyVAD(rate=RATE, hangover_ms=400)
    events, lengths = run(vad, make(60, db))
    assert len(lengths) <= 1 and all(n < 4 for n in lengths), events


def test_background_below_the_speech_floor_makes_none():
    events, _ = run(EnergyVAD(rate=RATE, hangover_ms=400), fan(20, -50))
    assert events == []


def say(total_s, first_s, gaps, db):
    """Five or six 0.35 s words, `gaps` apart, on a track of silence. Returns the track and each word's start."""
    track = array.array("h", bytes(2 * int(RATE * total_s)))
    t, starts = first_s, []
    for gap in gaps:
        w = array.array("h", word(0.35, db))
        track[int(RATE * t) : int(RATE * t) + len(w)] = w
        starts.append(t)
        t += 0.35 + gap
    return track.tobytes(), starts


@pytest.mark.parametrize("make", [hum, fan, music])
@pytest.mark.parametrize("db", [-40, -30, -20])
def test_words_over_background_each_close_as_their_own_utterance(make, db):
    vad = EnergyVAD(rate=RATE, hangover_ms=400)
    words, starts = say(25, 3.0, (0.6, 1.0, 0.6, 0.8, 1.0), db + 18)  # the bed has been on for 3 s first
    events, lengths = run(vad, mix(make(25, db), words))
    ends = [t for k, t in events if k == "end" and t >= 3.0]
    assert len(ends) == 5, events
    for end, at in zip(ends, starts):
        assert end - at < 0.35 + 0.4 + 0.15  # closed on the word and its hangover
    assert all(n < 3 for n in lengths)


@pytest.mark.parametrize("db", [-40, -25])
def test_words_over_background_that_was_there_from_the_start_still_close(db):
    vad = EnergyVAD(rate=RATE, hangover_ms=400)
    words, _ = say(20, 0.5, (0.6, 1.0, 0.6, 0.8, 1.0, 0.6), db + 18)
    _, lengths = run(vad, mix(fan(20, db), words))
    assert max(lengths) < 6 and len(lengths) >= 4, lengths


def test_quiet_room_timings_do_not_move():
    vad = EnergyVAD(rate=RATE, hangover_ms=400)
    events, lengths = run(vad, silence(1.0) + word(3.0, -25) + silence(1.0) + word(2.5, -30) + silence(1.0))
    assert [k for k, _ in events] == ["start", "end", "start", "end"]
    assert events[1][1] == pytest.approx(4.4, abs=0.1)  # 1.0 s of quiet, 3.0 s of speech, the 0.4 s hangover
    assert events[3][1] == pytest.approx(7.9, abs=0.1)


def test_a_long_sentence_in_a_quiet_room_is_not_cut_by_the_background_rule():
    vad = EnergyVAD(rate=RATE, hangover_ms=400)
    sentence = b"".join(word(0.4, -28 + (i % 3) * 4) + silence(0.2 if i % 2 else 0.0) for i in range(24))
    events, _ = run(vad, silence(0.5) + sentence + silence(1.0))
    assert [k for k, _ in events] == ["start", "end"]
    assert vad.noise_db < -50
