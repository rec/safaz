"""Shared bounds and response names for the supported SFZ filter profile."""

from collections.abc import Callable, Iterator
from math import asinh, inf, log, nextafter, sin, sinh, tau

from ufor import modulation
from ufor.samples.processing import EqualizerResponse, FilterResponse

from .modulators import additive_parameter


def cutoff_limit(output_rate: float) -> float:
    return min(20_000, 0.999 * output_rate / 2)


def eq_resonance(frequency: float, bandwidth: float, rate: float) -> float:
    """Translate octave bandwidth to the pinned player's digital EQ Q."""
    omega = tau * frequency / rate
    scale = log(2) * omega / (2 * sin(omega))
    try:
        return max(0.001, 1 / (2 * sinh(scale * max(0.01, bandwidth))))
    except OverflowError:
        return 0.001


def eq_bandwidth(frequency: float, resonance: float, rate: float) -> float | None:
    omega = tau * frequency / rate
    scale = log(2) * omega / (2 * sin(omega))
    return inverse_value(
        min(4, max(0.01, asinh(0.5 / resonance) / scale)),
        lambda value: eq_resonance(frequency, value, rate),
        resonance,
        0.01,
        4,
    )


def eq_velocity_in_range(
    field: str, base: float, depth: float, bandwidth: float, rate: float
) -> bool:
    end = base + depth
    if field == 'gain_db':
        return -96 <= depth <= 96 and -120 <= min(base, end) <= max(base, end) <= 60
    return (
        -30000 <= depth <= 30000
        and 1 <= min(base, end) <= max(base, end) <= cutoff_limit(rate)
        and eq_resonance(max(base, end), bandwidth, rate) > 0.001
    )


def eq_parameters(
    routes: list[modulation.Route],
    frequency: float,
    gain: float,
    bandwidth: float,
    rate: float,
) -> list[modulation.Parameter] | None:
    """Calculate conservative simultaneous bounds and reject live DSP clipping."""
    bases = {
        'frequency_hz': frequency,
        'gain_db': gain,
        'bandwidth_octaves': bandwidth,
    }
    limits = {
        'frequency_hz': (1, cutoff_limit(rate)),
        'gain_db': (-120, EQ_MAX_GAIN_DB),
        'bandwidth_octaves': (0.01, 12),
    }
    parameters = []
    maxima = dict(bases)
    for field, base in bases.items():
        if matching := [r for r in routes if r.target.parameter == field]:
            parameter = additive_parameter(matching, base)
            low, high = limits[field]
            if not low <= parameter.minimum <= parameter.maximum <= high:
                return None
            parameters.append(parameter)
            maxima[field] = parameter.maximum
    if any(p.target.parameter != 'gain_db' for p in parameters) and (
        eq_resonance(maxima['frequency_hz'], maxima['bandwidth_octaves'], rate) <= 0.001
    ):
        return None
    return parameters


def nearby_values(value: float) -> Iterator[float]:
    """Try adjacent floats when inverting a rounded SFZ lookup."""
    yield value
    yield nextafter(value, -inf)
    yield nextafter(value, inf)


def inverse_value(
    estimate: float,
    forward: Callable[[float], float],
    value: float,
    minimum: float,
    maximum: float,
) -> float | None:
    return next(
        (
            n
            for n in nearby_values(estimate)
            if minimum <= n <= maximum and forward(n) == value
        ),
        None,
    )


EQ_MAX_GAIN_DB = 60
EQ_CC_FIELDS = {
    'freq': ('frequency_hz', modulation.Unit.hz, 20000, 'Hz'),
    'gain': ('gain_db', modulation.Unit.db, 96, 'dB'),
    'bw': ('bandwidth_octaves', modulation.Unit.ratio, 4, 'octaves'),
}
EQ_RESPONSES = {
    'peak': EqualizerResponse.peaking,
    'lshelf': EqualizerResponse.low_shelf,
    'hshelf': EqualizerResponse.high_shelf,
}


FILTER_RESPONSES = {
    'lpf_2p': FilterResponse.lowpass,
    'hpf_2p': FilterResponse.highpass,
    'bpf_2p': FilterResponse.bandpass,
    'brf_2p': FilterResponse.notch,
}
