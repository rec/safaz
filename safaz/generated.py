"""Explicit conversion profiles for SFZ generators."""

from math import sqrt
from typing import Literal

from ufor.samples.source import NoiseSource

GeneratedSourceResponse = Literal[
    'diagnose', 'sfizz_fixed_phase', 'portable_band_limited', 'portable_noise'
]

BAND_LIMITED_SOURCE_WAVES: dict[str, Literal['triangle', 'square', 'saw']] = {
    '*tri': 'triangle',
    '*triangle': 'triangle',
    '*square': 'square',
    '*saw': 'saw',
}

NOISE_SOURCES = {
    '*noise': NoiseSource(distribution='uniform', peak=1),
    '*gnoise': NoiseSource(distribution='sum_of_four_uniforms', peak=sqrt(3) / 2),
}


def shift_sine_phase(cycles: float) -> float:
    """Translate sine phases between sfizz and the portable positive sine."""
    # Subtract directly above a half-cycle to avoid rounding across the wrap.
    return cycles - 0.5 if cycles >= 0.5 else (cycles + 0.5) % 1
