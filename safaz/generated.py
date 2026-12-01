"""Explicit conversion profiles for fixed-phase SFZ generators."""

from typing import Literal

GeneratedSourceResponse = Literal[
    'diagnose', 'sfizz_fixed_phase', 'portable_band_limited'
]

BAND_LIMITED_SOURCE_WAVES: dict[str, Literal['triangle', 'square', 'saw']] = {
    '*tri': 'triangle',
    '*triangle': 'triangle',
    '*square': 'square',
    '*saw': 'saw',
}


def shift_sine_phase(cycles: float) -> float:
    """Translate sine phases between sfizz and the portable positive sine."""
    # Subtract directly above a half-cycle to avoid rounding across the wrap.
    return cycles - 0.5 if cycles >= 0.5 else (cycles + 0.5) % 1
