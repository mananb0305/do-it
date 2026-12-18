"""Some laptop mics add a large constant offset to every sample. The mic takes it out before anyone hears the audio."""
from __future__ import annotations

import math
import random

import numpy as np

from do_it.linux.app import AUDIO_RATE
from do_it.linux.app.voice import CHUNK_BYTES, DCBlock

OFFSET = 7030  # what the built-in mic that showed the bug sits at
CHUNK = CHUNK_BYTES // 2


def offset_tone(seconds, amp=3000, hz=300, noise=100, seed=1):
    rnd = random.Random(seed)
    n = int(AUDIO_RATE * seconds)
    return np.array([OFFSET + amp * math.sin(2 * math.pi * hz * i / AUDIO_RATE) + rnd.gauss(0, noise)
                     for i in range(n)]).round().astype("<i2")


def run(block, pcm, sizes):
    out, i, k = [], 0, 0
    while i < len(pcm):
        n = sizes[k % len(sizes)]
        out.append(block(pcm[i : i + n].tobytes()))
        i, k = i + n, k + 1
    return out


def samples(chunks):
    return np.frombuffer(b"".join(chunks), dtype="<i2").astype(float)


def test_the_offset_is_gone_from_the_first_chunk_and_speech_survives():
    pcm = offset_tone(3.0)
    chunks = run(DCBlock(), pcm, [CHUNK])
    assert [len(c) for c in chunks] == [CHUNK * 2] * (len(pcm) // CHUNK)
    for c in chunks:
        assert abs(samples([c]).mean()) < 50
    out = samples(chunks)
    assert abs(out.std() * math.sqrt(2) / 3000 - 1) < 0.03
    assert out.max() < 32767 and out.min() > -32768


def test_chunked_audio_comes_out_as_if_filtered_in_one_pass():
    pcm = offset_tone(1.0)
    r = DCBlock.R
    x = pcm.astype(float)
    prev_x, prev_y, want = x[:CHUNK].mean(), 0.0, []
    for v in x:
        prev_y = v - prev_x + r * prev_y
        prev_x = v
        want.append(prev_y)
    want = np.clip(np.round(want), -32768, 32767)
    for sizes in ([CHUNK], [CHUNK, 7, 333, 1]):
        assert np.abs(samples(run(DCBlock(), pcm, sizes))[: len(want)] - want).max() <= 1


def test_a_huge_chunk_and_a_full_scale_step_neither_blow_up_nor_wrap():
    step = np.concatenate([np.full(AUDIO_RATE * 7, -32768), np.full(AUDIO_RATE, 32767)]).astype("<i2")
    out = samples([DCBlock()(step.tobytes())])
    assert len(out) == len(step)
    assert out[AUDIO_RATE * 7] == 32767
    assert abs(out[-1]) < 50


def test_an_empty_chunk_passes_through():
    assert DCBlock()(b"") == b""
