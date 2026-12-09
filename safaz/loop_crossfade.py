"""Translate pinned sfizz pre-entry loop crossfade durations."""

from ctypes import c_float
from math import floor

DEFAULT_CROSSFADE_SECONDS = 0.001


def pre_entry_crossfade_frames(
    seconds: float, sample_rate: float, start: int | None = None
) -> int:
    """Round sfizz's fade duration, optionally clipping it to the loop entry."""
    duration = c_float(max(DEFAULT_CROSSFADE_SECONDS, seconds)).value
    frames = duration * sample_rate + 0.5
    return floor(frames if start is None else min(start, frames))
