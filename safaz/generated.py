"""Explicit conversion profile for fixed-phase SFZ generators."""

from typing import Literal

GeneratedSourceResponse = Literal['diagnose', 'sfizz_fixed_phase']

# sfizz's phase-zero wavetable starts on the negative-going sine.
SFIZZ_SINE_PHASE = 0.5
