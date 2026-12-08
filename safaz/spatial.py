"""Static SFZ stereo routing under the mathematical sfizz pan law."""

from math import acos, asin, atan2, cos, isclose, pi, sin, sqrt
from typing import Literal

from ufor.modulation import Route
from ufor.samples.processing import ChannelRoute, PanLaw, pan_gains

OutputResponse = Literal['diagnose', 'stereo_pairs', 'sfizz_static_buses']

STEREO_TARGETS = {
    'pan': 'stereo_balance',
    'width': 'stereo_width',
    'position': 'stereo_position',
}


def is_legacy_position_route(route: Route) -> bool:
    return (
        route.target.name == 'processing'
        and route.target.parameter == 'stereo_balance'
        and (
            route.source.startswith('position-cc-')
            or route.name == f'{route.source}-position'
        )
    )


def valid_stereo_pairs(outputs: list[str]) -> bool:
    return (
        2 <= len(outputs) <= 32
        and len(outputs) % 2 == 0
        and all(outputs)
        and len(set(outputs)) == len(outputs)
    )


def canonical_pan_routes(outputs: list[str], *, stereo: bool) -> list[ChannelRoute]:
    """Route the source to its selected pair before dynamic pan or balance."""
    inputs = ('left', 'right') if stereo else ('mono', 'mono')
    gain = 1.0 if stereo else sqrt(0.5)
    return [
        ChannelRoute(input=i, output=o, gain=gain)
        for i, o in zip(inputs, outputs, strict=True)
    ]


def stereo_pair_routes(
    outputs: list[str], *, stereo: bool, width: float, pan: float, position: float
) -> list[ChannelRoute]:
    """Bake dry pan and stereo mixing for a pair without a native pan stage."""
    if stereo:
        labels = dict(zip(('left', 'right'), outputs, strict=True))
        compensation = pan_gains(0, PanLaw.sfizz, stereo=True)[0]
        return [
            ChannelRoute(
                input=r.input, output=labels[r.output], gain=r.gain * compensation
            )
            for r in stereo_routes(width, pan, position)
        ]
    return [
        ChannelRoute(input='mono', output=o, gain=g)
        for o, g in zip(
            outputs, pan_gains(pan, PanLaw.sfizz, stereo=False), strict=True
        )
        if g != 0
    ]


def stereo_pair_opcodes(
    routes: list[ChannelRoute], outputs: list[str], *, stereo: bool
) -> tuple[int, float, float, float] | None:
    """Recover the selected pair, width, pan and position from dry native routes."""
    channel_indices = {name: i for i, name in enumerate(outputs)}
    pairs = {channel_indices[r.output] // 2 for r in routes}
    if len(pairs) != 1:
        return None
    pair = pairs.pop()
    labels = ('left', 'right')
    if stereo:
        compensation = pan_gains(0, PanLaw.sfizz, stereo=True)[0]
        normalized = [
            ChannelRoute(
                input=r.input,
                output=labels[channel_indices[r.output] % 2],
                gain=r.gain / compensation,
            )
            for r in routes
        ]
        controls = stereo_opcodes(normalized)
        return (pair, *controls) if controls is not None else None
    gains = {channel_indices[r.output] % 2: r.gain for r in routes if r.input == 'mono'}
    if len(gains) != len(routes):
        return None
    left, right = gains.get(0, 0.0), gains.get(1, 0.0)
    pan = _position(atan2(right, left))
    reconstructed = pan_gains(pan, PanLaw.sfizz, stereo=False)
    if isclose(left, reconstructed[0], rel_tol=1e-14) and isclose(
        right, reconstructed[1], rel_tol=1e-14
    ):
        return pair, 1.0, pan, 0.0
    return None


def stereo_routes(width: float, pan: float, position: float = 0) -> list[ChannelRoute]:
    """Apply input pan, the symmetric width matrix, and output position."""
    angle = (width + 1) * pi / 4
    cross = 0.0 if width == 1 else cos(angle)
    direct = 0.0 if width == -1 else sin(angle)
    left, right = _stage_gains(pan)
    output_left, output_right = _stage_gains(position)
    routes = [
        ChannelRoute(input=i, output=o, gain=g)
        for i, o, g in (
            ('left', 'left', left * direct * output_left),
            ('left', 'right', left * cross * output_right),
            ('right', 'left', right * cross * output_left),
            ('right', 'right', right * direct * output_right),
        )
        if g != 0
    ]
    return routes or [ChannelRoute(input='left', output='left', gain=0)]


def stereo_opcodes(routes: list[ChannelRoute]) -> tuple[float, float, float] | None:
    gains = {(r.input, r.output): r.gain for r in routes}
    pairs = [('left', 'left'), ('left', 'right'), ('right', 'left'), ('right', 'right')]
    if len(gains) != len(routes) or gains.keys() - set(pairs):
        return None
    ll, lr, rl, rr = (gains.get(p, 0.0) for p in pairs)
    if min(ll, lr, rl, rr) < 0 or max(ll, lr, rl, rr) > 2.000000000000001:
        return None
    direct, cross = ll + rr, lr + rl
    left, right = ll + lr, rl + rr
    if not direct and not cross:
        return 1, -1, 1
    candidates = [(_position(atan2(direct, cross)), _position(atan2(right, left)), 0.0)]
    if min(ll, lr, rl, rr) > 0:
        # Products of opposite entries cancel the two independent pan stages.
        candidates.append(
            (
                _position(atan2(sqrt(ll) * sqrt(rr), sqrt(lr) * sqrt(rl))),
                _position(atan2(sqrt(rl) * sqrt(rr), sqrt(ll) * sqrt(lr))),
                _position(atan2(sqrt(lr) * sqrt(rr), sqrt(ll) * sqrt(rl))),
            )
        )
    elif (sparse := _sparse_controls(ll, lr, rl, rr)) is not None:
        candidates.append(sparse)
    for candidate in candidates:
        reconstructed = {(r.input, r.output): r.gain for r in stereo_routes(*candidate)}
        if all(
            isclose(gains.get(p, 0.0), reconstructed.get(p, 0.0), rel_tol=1e-14)
            for p in pairs
        ):
            return candidate
    return None


def _sparse_controls(
    ll: float, lr: float, rl: float, rr: float
) -> tuple[float, float, float] | None:
    if not (lr or rl):
        pan, position = _diagonal_pan(ll, rr)
        return 1, pan, position
    if not (ll or rr):
        pan, position = _diagonal_pan(lr, rl)
        return -1, pan, -position
    if not (rl or rr):
        width, position = _sine_pan(ll, lr)
        return width, -1, position
    if not (ll or lr):
        width, position = _sine_pan(rl, rr)
        return -width, 1, position
    if not (lr or rr):
        width, pan = _sine_pan(ll, rl)
        return width, pan, -1
    if not (ll or rl):
        width, pan = _sine_pan(lr, rr)
        return -width, pan, 1
    return None


def _diagonal_pan(first: float, second: float) -> tuple[float, float]:
    # The two diagonal gains are 2 cos(a) cos(b) and 2 sin(a) sin(b).
    total = acos(min(1, max(-1, (first - second) / 2)))
    difference = acos(min(1, (first + second) / 2))
    return _position((total + difference) / 2), _position((total - difference) / 2)


def _sine_pan(first: float, second: float) -> tuple[float, float]:
    # The surviving gains are 2 sin(a) cos(b) and 2 cos(a) sin(b).
    total = asin(min(1, (first + second) / 2))
    difference = asin(min(1, max(-1, (first - second) / 2)))
    return _position((total + difference) / 2), _position((total - difference) / 2)


def _stage_gains(position: float) -> tuple[float, float]:
    if position == 0:
        return 1, 1
    angle = (position + 1) * pi / 4
    return (
        0.0 if position == 1 else sqrt(2) * cos(angle),
        0.0 if position == -1 else sqrt(2) * sin(angle),
    )


def _position(angle: float) -> float:
    position = min(1.0, max(-1.0, 4 * angle / pi - 1))
    # Keep common decimal spellings when the trigonometric inverse adds noise.
    rounded = round(position, 14)
    return rounded if isclose(position, rounded, rel_tol=1e-14) else position
