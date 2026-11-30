"""Translate pinned sfizz pre-entry loop crossfade durations."""

from ctypes import c_float
from math import floor

DEFAULT_CROSSFADE_SECONDS = 0.001


def pre_entry_crossfade_frames(seconds: float, sample_rate: float, start: int) -> int:
    """Apply sfizz's lower bound, float opcode precision and source clipping."""
    duration = c_float(max(DEFAULT_CROSSFADE_SECONDS, seconds)).value
    return floor(min(start, duration * sample_rate + 0.5))
