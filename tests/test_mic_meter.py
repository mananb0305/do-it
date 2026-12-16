"""The voice level the pill's ring follows, taken from the audio the mic already delivers."""
import array
import math

from do_it.linux.app.voice import MicMeter


def tone(amplitude: float, n: int = 2400) -> bytes:
    return array.array("h", (int(amplitude * 32767 * math.sin(i / 7)) for i in range(n))).tobytes()


def test_a_loud_voice_fills_the_level_and_silence_lets_it_fall():
    m = MicMeter()
    assert m.level == 0.0
    m.feed(tone(0.3))
    assert m.level > 0.8
    for _ in range(20):
        m.feed(bytes(4800))
    assert m.level < 0.02


def test_a_quiet_room_is_not_a_voice():
    m = MicMeter()
    m.feed(tone(0.0008))
    assert m.level < 0.1


def test_the_level_rises_at_once_and_falls_gradually():
    m = MicMeter()
    m.feed(tone(0.3))
    top = m.level
    m.feed(bytes(4800))
    assert 0 < m.level < top and m.level > top * 0.5


def test_a_wrapped_mic_hands_on_the_same_chunks_before_it_measures_them_and_passes_its_arguments():
    seen, made = [], []

    class Mic:
        def __init__(self, on_audio, on_end=None):
            made.append((on_audio, on_end))

    m = MicMeter()
    mic = m.wrap(Mic)(lambda chunk: seen.append((chunk, m.level)), "ended")
    assert isinstance(mic, Mic) and made[0][1] == "ended"
    chunk = tone(0.3)
    made[0][0](chunk)
    assert seen == [(chunk, 0.0)], "the listener had it before the meter did"
    assert m.level > 0.8


def test_a_chunk_of_nothing_or_one_byte_is_no_trouble():
    m = MicMeter()
    m.feed(b"")
    m.feed(b"\x01")
    assert m.level == 0.0
