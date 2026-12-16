"""Colours as people tell them apart (CIE Lab, D65), looked up instead of converted: a Lab conversion of every
frame costs about 31 ms, a table lookup under 1 ms."""
from __future__ import annotations

import numpy as np

BITS = 6
LEVELS = 1 << BITS
SHIFT = 8 - BITS
MASK = LEVELS - 1
TO_XYZ = np.array([[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750],
                   [0.0193339, 0.1191920, 0.9503041]])
WHITE = np.array([0.95047, 1.0, 1.08883])


def lab(rgb: np.ndarray) -> np.ndarray:
    v = np.asarray(rgb, float) / 255
    v = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
    t = v @ TO_XYZ.T / WHITE
    f = np.where(t > (6 / 29) ** 3, np.cbrt(t), t * (29 / 6) ** 2 / 3 + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def near(rgb, tolerance: float) -> np.ndarray:
    v = (np.arange(LEVELS) << SHIFT) + (1 << SHIFT) / 2
    b, g, r = np.meshgrid(v, v, v, indexing="ij")
    distance = np.linalg.norm(lab(np.stack([r, g, b], -1)) - lab(np.asarray(rgb)), axis=-1)
    return (distance <= tolerance).ravel()


def match(table: np.ndarray, px: np.ndarray) -> np.ndarray:
    """Which of these RGBX pixels (little-endian uint32) the table holds."""
    index = ((px >> SHIFT) & MASK
             | (px >> (8 + SHIFT - BITS)) & (MASK << BITS)
             | (px >> (16 + SHIFT - 2 * BITS)) & (MASK << 2 * BITS))
    return table.take(index)
