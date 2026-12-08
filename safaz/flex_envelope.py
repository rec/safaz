"""Fixed stages, CC-captured stages, and depth controls for SFZ envelopes."""

from bisect import bisect_left
from fractions import Fraction
from math import log2, log10
from struct import pack, unpack
from typing import Literal

from ufor import envelfo, modulation, segments
from ufor.control import Polarity
from ufor.samples import enums, processing
from ufor.samples.instrument import Slot

from .filters import nearby_values
from .model import ParsedOpcode, UnimplementedFeature
from .modulators import (
    CONTROLLER_DEPTHS,
    CONTROLLER_RATIOS,
    EQ_FIELDS,
    RouteDepthModulation,
    _decimal,
    numbered_lfo_depth_limit,
    route_depth_modulation,
    route_depth_scale,
)
from .parser import _add_unimplemented
from .registry import (
    FLEX_DEPTH_CC,
    FLEX_ENVELOPE,
    FLEX_ENVELOPE_DESTINATIONS,
    FLEX_ENVELOPE_FIELDS,
    FLEX_STAGE_CC,
    NUMBERED_EQ_FIELDS,
)

FlexEnvelopeResponse = Literal[
    'diagnose', 'portable_linear', 'portable_sampled', 'portable_stage_entry'
]


def flex_envelopes(
    declarations: list[ParsedOpcode],
    response: FlexEnvelopeResponse,
    ordinary_attack: bool,
    pan_target: str | None,
    unimplemented: list[UnimplementedFeature],
    *,
    midi_available: bool,
) -> tuple[
    envelfo.Envelope | None,
    dict[str, envelfo.Envelope],
    list[tuple[ParsedOpcode, modulation.Route]],
    dict[str, RouteDepthModulation],
]:
    groups: dict[int, dict[str, ParsedOpcode]] = {}
    for declaration in declarations:
        if match := FLEX_ENVELOPE.fullmatch(declaration.opcode):
            field, separator, modifier = match[2].partition('_')
            option = (
                {'cutoff1': 'cutoff', 'resonance1': 'resonance'}.get(field, field)
                + separator
                + modifier
            )
            groups.setdefault(int(match[1]), {})[option] = declaration
    bodies: dict[str, envelfo.Envelope] = {}
    routes: list[tuple[ParsedOpcode, modulation.Route]] = []
    depths: dict[str, RouteDepthModulation] = {}
    amplitude: envelfo.Envelope | None = None
    ampeg_selected = False
    for number, group in sorted(groups.items()):
        ampeg = group.pop('ampeg', None)
        flag = _flag(ampeg.value) if ampeg is not None else None
        if ampeg is not None and flag is None:
            _add_unimplemented(unimplemented, ampeg, 'SFZ egN_ampeg requires a boolean')
        if ampeg is not None and not 1 <= number <= 4:
            _add_unimplemented(
                unimplemented, ampeg, 'SFZ envelope index must be 1 through 4'
            )
        replaces_amplitude = not ampeg_selected and flag is True and 1 <= number <= 4
        ampeg_selected |= replaces_amplitude
        depth_ccs = {n: d for n, d in group.items() if FLEX_DEPTH_CC.fullmatch(n)}
        group = {n: d for n, d in group.items() if n not in depth_ccs}
        stage_ccs = {n: d for n, d in group.items() if FLEX_STAGE_CC.fullmatch(n)}
        if stage_ccs:
            dynamic = group.get('dynamic')
            if response != 'portable_stage_entry':
                reason = (
                    'SFZ stage controls require '
                    'flex_envelope_response="portable_stage_entry"'
                )
            elif dynamic is not None and _flag(dynamic.value) is not False:
                reason = 'SFZ stage-entry controls require egN_dynamic=0'
                _add_unimplemented(unimplemented, dynamic, reason)
            elif (
                not ordinary_attack
                or not replaces_amplitude
                or depth_ccs
                or group.keys() & set(FLEX_ENVELOPE_DESTINATIONS)
            ):
                reason = (
                    'SFZ stage controls require ordinary note-on '
                    'amplitude replacement only'
                )
            elif not midi_available:
                reason = (
                    'SFZ stage controls require a shared MIDI channel binding request'
                )
            else:
                controlled = _stage_entry_envelope(
                    {n: d.value for n, d in group.items()}
                )
                if controlled is not None:
                    amplitude = controlled
                    continue
                reason = (
                    'SFZ stage controls require standard 7-bit CCs, finite stage '
                    'durations and unipolar targets, with release ending at zero'
                )
            for declaration in (*stage_ccs.values(), *depth_ccs.values()):
                _add_unimplemented(unimplemented, declaration, reason)
            continue
        if (
            not replaces_amplitude
            and not depth_ccs
            and (
                not group
                or (
                    flag is not None
                    and 1 <= number <= 4
                    and group.keys() <= FLEX_ENVELOPE_FIELDS
                    and group.keys().isdisjoint(FLEX_ENVELOPE_DESTINATIONS)
                )
            )
        ):
            continue
        reason = None
        if (
            not replaces_amplitude
            and not depth_ccs
            and not group.keys() & set(FLEX_ENVELOPE_DESTINATIONS)
        ):
            reason = 'SFZ flexible envelope requires a supported destination'
        elif response == 'diagnose':
            reason = (
                'Choose flex_envelope_response="portable_linear" or '
                '"portable_sampled" for SFZ envelopes'
            )
        elif not ordinary_attack:
            reason = 'SFZ flexible envelope requires an ordinary note-on trigger'
        elif not 1 <= number <= 4:
            reason = 'SFZ flexible envelope index must be 1 through 4'
        elif (
            body := _fixed_envelope(
                {n: d.value for n, d in group.items()},
                sampled=response != 'portable_linear',
            )
        ) is None:
            reason = (
                'SFZ flexible envelope requires fixed stages ending at zero and '
                'a resolvable shape in [-100, 100] under '
                'flex_envelope_response="portable_sampled"'
                if response != 'portable_linear'
                else 'SFZ flexible envelope requires fixed linear stages ending at zero'
            )
        if reason is not None:
            for declaration in (*group.values(), *depth_ccs.values()):
                _add_unimplemented(unimplemented, declaration, reason)
            if replaces_amplitude and ampeg is not None:
                _add_unimplemented(unimplemented, ampeg, reason)
            continue
        assert body is not None
        source = f'flex-envelope-{number}'
        live = _flex_depths(source, group, depth_ccs, midi_available, unimplemented)
        if live is None:
            continue
        minimum = -1 if body.polarity == Polarity.bipolar else 0
        if replaces_amplitude and ampeg is not None:
            if minimum < 0:
                _add_unimplemented(
                    unimplemented,
                    ampeg,
                    'Flexible SFZ amplitude replacement requires nonnegative levels',
                )
            else:
                amplitude = body
        if live and minimum == 0:
            # Route-depth scaling can send a nonnegative envelope below zero.
            body = body.model_copy(update={'polarity': Polarity.bipolar})
            minimum = -1
        for option in FLEX_ENVELOPE_DESTINATIONS:
            controlled = live.get(option)
            declaration = group.get(option)
            if declaration is None and controlled is None:
                continue
            if controlled is not None:
                declaration, definition = controlled
                depth = definition[0]
            else:
                assert declaration is not None
                depth = float(declaration.value)
            target, unit, low, high = _destination(option)
            if controlled is None and not low <= depth <= high:
                _add_unimplemented(
                    unimplemented, declaration, 'SFZ envelope depth is out of range'
                )
                continue
            if not depth and option != 'amplitude':
                continue
            if option == 'pan':
                if pan_target is None:
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        'SFZ pan envelope requires left/right output and mono, or '
                        'stereo with identity width and zero output position',
                    )
                    continue
                target = modulation.Target(name='processing', parameter=pan_target)
            ratio = option in CONTROLLER_RATIOS
            points = _points(option, minimum, depth)
            if ratio and all(p.amount == 1 for p in points):
                continue
            bodies[source] = body
            if controlled is not None:
                depths[f'{source}-{option}'] = controlled[1]
            routes.append(
                (
                    declaration,
                    modulation.Route(
                        name=f'{source}-{option}',
                        source=source,
                        target=target,
                        operation=modulation.Operation.multiply
                        if ratio or option == 'amplitude'
                        else modulation.Operation.add,
                        unit=unit,
                        points=points,
                        interpolation=modulation.Interpolation.exponential
                        if ratio
                        else modulation.Interpolation.linear,
                    ),
                )
            )
    return amplitude, bodies, routes, depths


def _flex_depths(
    source: str,
    group: dict[str, ParsedOpcode],
    declarations: dict[str, ParsedOpcode],
    midi_available: bool,
    unimplemented: list[UnimplementedFeature],
) -> dict[str, tuple[ParsedOpcode, RouteDepthModulation]] | None:
    grouped: dict[str, list[tuple[int, float, ParsedOpcode]]] = {}
    for name, declaration in declarations.items():
        match = FLEX_DEPTH_CC.fullmatch(name)
        assert match is not None
        option, kind, cc = match.groups()
        _, _, low, high = _destination(option)
        low = 0 if option == 'amplitude' else low
        amount = float(declaration.value) if kind == 'oncc' else 0.0
        if (
            not midi_available
            or kind != 'oncc'
            or int(cc) > 127
            or not low <= amount <= high
        ):
            _add_unimplemented(
                unimplemented,
                declaration,
                'SFZ envelope depth requires a shared MIDI binding and '
                'in-range plain 7-bit CCs',
            )
            return None
        if amount or option == 'amplitude':
            grouped.setdefault(option, []).append((int(cc), amount, declaration))
    result: dict[str, tuple[ParsedOpcode, RouteDepthModulation]] = {}
    for option, entries in grouped.items():
        base = float(group[option].value) if option in group else 0.0
        _, _, low, high = _destination(option)
        scale = route_depth_scale(option, base, [a for _, a, _ in entries])
        declaration = entries[0][2]
        if (
            not low <= base <= high
            or scale is None
            or (base / scale) * scale != base
            or (
                option != 'amplitude'
                and any((a / scale) * scale != a for _, a, _ in entries)
            )
        ):
            _add_unimplemented(
                unimplemented,
                declaration,
                'Combined SFZ envelope depth exceeds its finite basis',
            )
            return None
        result[option] = (
            declaration,
            route_depth_modulation(
                f'{source}-{option}',
                option,
                base,
                scale,
                [(c, a) for c, a, _ in entries],
            ),
        )
    return result


def flex_envelope_export(
    slot: Slot, route: modulation.Route, destination: str, controllers: dict[str, int]
) -> tuple[dict[str, str], str, list[modulation.Route]] | None:
    index = route.source.removeprefix('flex-envelope-')
    if index not in ('1', '2', '3', '4'):
        return None
    binding = processing.GeneratorBinding(
        name=route.source,
        reference=route.source,
        release_timing=processing.ReleaseTiming.voice,
    )
    body = slot.envelfos.get(binding.reference)
    _, unit, low, high = _destination(destination)
    ratio = CONTROLLER_RATIOS.get(destination)
    if (
        slot.trigger != enums.TriggerKind.start
        or slot.control_trigger is not None
        or slot.event_connections
        or binding not in slot.bindings
        or any(
            p.target.name == f'envelfo-{binding.reference}'
            for p in slot.modulation.parameters
        )
        or not isinstance(body, envelfo.Envelope)
        or route.operation
        != (
            modulation.Operation.multiply
            if ratio or destination == 'amplitude'
            else modulation.Operation.add
        )
        or route.interpolation
        != (
            modulation.Interpolation.exponential
            if ratio
            else modulation.Interpolation.linear
        )
        or route.unit != unit
        or len(route.points) != 2
        or sum(
            r.source == route.source
            and r.target == route.target
            and r.interpolation == route.interpolation
            for r in slot.modulation.routes
        )
        != 1
    ):
        return None
    minimum = -1 if body.polarity == Polarity.bipolar else 0
    if (
        modulation.Source(name=route.source, scope='voice', minimum=minimum, maximum=1)
        not in slot.modulation.sources
    ):
        return None
    depth_targets = {
        modulation.Target(name=f'route-{r.name}', parameter='depth')
        for r in slot.modulation.routes
        if r.source == route.source
    }
    values = flex_envelope_values(
        body,
        index,
        promoted_polarity=any(
            p.target in depth_targets for p in slot.modulation.parameters
        ),
    )
    if values is None:
        return None
    opcode = f'eg{index}_{destination}'
    target = modulation.Target(name=f'route-{route.name}', parameter='depth')
    parameter = next(
        (p for p in slot.modulation.parameters if p.target == target), None
    )
    if parameter is not None:
        if minimum != -1:
            return None
        controlled = _flex_depth_export(
            slot, route, destination, parameter, controllers
        )
        if controlled is None:
            return None
        base, amounts, routes = controlled
        values[opcode] = repr(base)
        values.update({f'{opcode}_oncc{c}': repr(a) for c, a in amounts.items()})
        return values, binding.reference, routes
    end = route.points[-1].amount
    if ratio:
        base, scale = ratio
        logarithm = log10 if base == 10 else log2
        start = route.points[0].amount
        if end <= 0 or start <= 0:
            return None
        estimates = [logarithm(end) * scale]
        if minimum < 0:
            estimates.extend(
                (
                    -logarithm(start) * scale,
                    (logarithm(end) - logarithm(start)) * scale / 2,
                )
            )
        candidates = (d for estimate in estimates for d in nearby_values(estimate))
    elif destination in ('amplitude', 'pan'):
        candidates = nearby_values(end * 100)
    else:
        candidates = iter((end,))
    depth = next(
        (
            d
            for d in candidates
            if (d or destination == 'amplitude')
            and low <= d <= high
            and _points(destination, minimum, d) == route.points
        ),
        None,
    )
    if depth is None:
        return None
    values[opcode] = repr(depth)
    return values, binding.reference, []


def _flex_depth_export(
    slot: Slot,
    carrier: modulation.Route,
    destination: str,
    parameter: modulation.Parameter,
    controllers: dict[str, int],
) -> tuple[float, dict[int, float], list[modulation.Route]] | None:
    end = carrier.points[-1].amount
    if end <= 0 or carrier.name != f'{carrier.source}-{destination}':
        return None
    ratio = CONTROLLER_RATIOS.get(destination)
    if ratio is not None:
        logarithm = log10 if ratio[0] == 10 else log2
        estimate = logarithm(end) * ratio[1]
    else:
        estimate = end * 100 if destination in ('amplitude', 'pan') else end
    if not 0 < estimate <= 2 * numbered_lfo_depth_limit(destination):
        return None
    scale = 2.0 ** round(log2(estimate))
    if _points(destination, -1, scale) != carrier.points:
        return None
    _, _, low, high = _destination(destination)
    base = parameter.default * scale
    if not low <= base <= high:
        return None
    routes = [r for r in slot.modulation.routes if r.target == parameter.target]
    amounts: dict[int, float] = {}
    multiplicative = destination == 'amplitude'
    divisor = 100 if multiplicative else scale
    cc_low = 0 if multiplicative else low
    for route in routes:
        binding = next((b for b in slot.bindings if b.name == route.source), None)
        if not isinstance(binding, processing.ControlBinding):
            return None
        cc = controllers.get(binding.control, -1)
        normalized = route.points[-1].amount
        amount = next(
            (
                a
                for a in nearby_values(normalized * divisor)
                if (a or multiplicative)
                and cc_low <= a <= high
                and a / divisor == normalized
            ),
            None,
        )
        if not 0 <= cc <= 127 or cc in amounts or amount is None:
            return None
        amounts[cc] = amount
    if (
        not amounts
        or route_depth_scale(destination, base, list(amounts.values())) != scale
    ):
        return None
    _, definition, bindings = route_depth_modulation(
        carrier.name, destination, base, scale, list(amounts.items())
    )
    if (
        definition.parameters != [parameter]
        or definition.routes != routes
        or any(s not in slot.modulation.sources for s in definition.sources)
        or any(b not in slot.bindings for b in bindings)
    ):
        return None
    return base, amounts, routes


def flex_envelope_values(
    body: envelfo.Envelope,
    index: str,
    controllers: dict[str, int] | None = None,
    *,
    promoted_polarity: bool = False,
) -> dict[str, str] | None:
    if not body.release or len(body.segments) + len(body.release) > 8:
        return None
    prefix = f'eg{index}'
    values = {f'{prefix}_sustain': str(len(body.segments) - 1)}
    for point, stage in enumerate([*body.segments, *body.release]):
        if not isinstance(stage, segments.Segment):
            return None
        duration = _decimal(stage.duration)
        if duration is None or isinstance(stage.to, bool):
            return None
        values[f'{prefix}_time{point}'] = duration
        values[f'{prefix}_level{point}'] = repr(stage.to)
        if stage.progress_table is not None:
            shape = _table_shape(stage.progress_table)
            if shape is None:
                return None
            values[f'{prefix}_shape{point}'] = repr(shape)
    if body.stage_controls:
        if controllers is None:
            return None
        for control in body.stage_controls:
            point = control.segment_index
            if control.phase == 'release':
                point += len(body.segments)
            for lane, depths in (
                ('time', control.duration_depths),
                ('level', control.target_depths),
            ):
                if any(not 0 <= controllers.get(n, -1) <= 127 for n in depths):
                    return None
                for name in sorted(depths, key=controllers.__getitem__):
                    depth = depths[name]
                    text = (
                        _decimal(depth) if isinstance(depth, Fraction) else repr(depth)
                    )
                    if text is None:
                        return None
                    values[f'{prefix}_{lane}{point}_oncc{controllers[name]}'] = text
    canonical = {n.removeprefix(f'{prefix}_'): v for n, v in values.items()}
    rebuilt = (
        _stage_entry_envelope(canonical, {v: k for k, v in controllers.items()})
        if body.stage_controls and controllers is not None
        else _fixed_envelope(canonical, sampled=True)
    )
    if promoted_polarity and rebuilt is not None:
        rebuilt = rebuilt.model_copy(update={'polarity': Polarity.bipolar})
    if rebuilt != body:
        return None
    return values


def _destination(option: str) -> tuple[modulation.Target, modulation.Unit, int, int]:
    if option in NUMBERED_EQ_FIELDS:
        index, field = NUMBERED_EQ_FIELDS[option]
        parameter, unit, limit, _ = EQ_FIELDS[field]
        return (
            modulation.Target(name=f'eq-sfz-eq-{index}', parameter=parameter),
            unit,
            -limit,
            limit,
        )
    low, high = CONTROLLER_DEPTHS[option][:2]
    if option == 'pitch':
        return (
            modulation.Target(name='processing', parameter='tuning_cents'),
            modulation.Unit.cents,
            low,
            high,
        )
    if option == 'pan':
        return (
            modulation.Target(name='processing', parameter='pan'),
            modulation.Unit.normalized,
            low,
            high,
        )
    if option in ('volume', 'amplitude'):
        target = modulation.Target(name='processing', parameter='amplitude')
    else:
        index = 2 if option.endswith('2') else 1
        parameter = 'q' if option.startswith('resonance') else 'cutoff_hz'
        target = modulation.Target(
            name=f'filter-sfz-filter-{index}', parameter=parameter
        )
    return target, modulation.Unit.ratio, low, high


def _points(option: str, minimum: int, depth: float) -> list[modulation.Point]:
    ratio = CONTROLLER_RATIOS.get(option)
    if option in ('amplitude', 'pan'):
        depth /= 100
    return [
        modulation.Point(
            input=x, amount=ratio[0] ** (depth * x / ratio[1]) if ratio else depth * x
        )
        for x in (minimum, 1)
    ]


def _fixed_envelope(
    values: dict[str, str], *, sampled: bool
) -> envelfo.Envelope | None:
    if (
        values.keys() - FLEX_ENVELOPE_FIELDS
        or _flag(values.get('dynamic', '0')) is not False
    ):
        return None
    points = [int(n[-1]) for n in values if n.startswith(('time', 'level', 'shape'))]
    if not points:
        return None
    count = 1 + max(points)
    sustain = int(values.get('sustain', '0'))
    if not 0 <= sustain < count - 1:
        return None
    stages: list[segments.Segment | segments.IndefiniteSegment] = []
    levels: list[float] = []
    for point in range(count):
        duration = Fraction(values.get(f'time{point}', '0'))
        level = float(values.get(f'level{point}', '0'))
        shape = float(values.get(f'shape{point}', '0'))
        if not (
            0 <= duration <= 100
            and -1 <= level <= 1
            and -100 <= shape <= 100
            and (sampled or not shape)
        ):
            return None
        table = None
        if shape:
            exponent = _f32(1 + _f32(abs(shape)))
            if exponent == 1:
                return None
            table = _shape_table(exponent, concave=shape < 0)
        levels.append(level)
        stages.append(
            segments.Segment(duration=duration, to=level, progress_table=table)
        )
    if levels[-1]:
        return None
    return envelfo.Envelope(
        segments=stages[: sustain + 1],
        release=stages[sustain + 1 :],
        polarity=Polarity.bipolar if min(levels) < 0 else Polarity.unipolar,
    )


def _stage_entry_envelope(
    values: dict[str, str], control_names: dict[int, str] | None = None
) -> envelfo.Envelope | None:
    fixed: dict[str, str] = {}
    durations: dict[int, dict[str, Fraction]] = {}
    targets: dict[int, dict[str, float]] = {}
    try:
        for name, value in values.items():
            if (match := FLEX_STAGE_CC.fullmatch(name)) is None:
                fixed[name] = value
                continue
            lane, point, number = match[1], int(match[2]), int(match[3])
            if point > 7 or number > 127:
                return None
            control = (
                control_names[number]
                if control_names is not None
                else ('sustain' if number == 64 else f'cc-{number}')
            )
            fixed.setdefault(f'{lane}{point}', '0')
            if lane == 'time':
                duration = Fraction(value)
                if not -100 <= duration <= 100:
                    return None
                durations.setdefault(point, {})[control] = duration
            else:
                target = float(value)
                if not -1 <= target <= 1:
                    return None
                targets.setdefault(point, {})[control] = target
        fixed_body = _fixed_envelope(fixed, sampled=True)
        if fixed_body is None or fixed_body.polarity != Polarity.unipolar:
            return None
        onset_count = len(fixed_body.segments)
        captured = [
            envelfo.EnvelopeStageControls(
                phase='on' if p < onset_count else 'release',
                segment_index=p if p < onset_count else p - onset_count,
                duration_depths=durations.get(p, {}),
                target_depths=targets.get(p, {}),
            )
            for p in sorted(durations.keys() | targets.keys())
        ]
        return envelfo.Envelope.model_validate(
            fixed_body.model_dump() | {'stage_controls': captured}
        )
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


def _f32(value: float) -> float:
    return float(unpack('!f', pack('!f', value))[0])


def _shape_table(exponent: float, *, concave: bool) -> list[float]:
    # sfizz stores its equally spaced Curve points and the arithmetic around
    # each power in binary32. The portable segment interpolates those knots.
    if concave:
        return [_f32(1 - _f32(_f32(1 - x) ** exponent)) for x in _SHAPE_POSITIONS]
    return [_f32(x**exponent) for x in _SHAPE_POSITIONS]


def _table_shape(table: list[float]) -> float | None:
    if len(table) != len(_SHAPE_POSITIONS):
        return None
    low = int(unpack('!I', pack('!f', 1))[0]) + 1
    high = int(unpack('!I', pack('!f', 101))[0])
    exponents = range(low, high + 1)

    def matching_shapes(concave: bool) -> list[float]:
        def exponent_at(bits: int) -> float:
            word = bits if concave else high + low - bits
            return float(unpack('!f', pack('!I', word))[0])

        def knots_at(bits: int) -> list[float]:
            return _shape_table(exponent_at(bits), concave=concave)

        # Positive binary32 values sort by bit pattern. The table is
        # pointwise monotone in the exponent, with opposite order by sign.
        match = low + bisect_left(exponents, table, key=knots_at)
        return [
            (1 - exponent_at(b)) if concave else (exponent_at(b) - 1)
            for b in range(match, min(high + 1, match + 2))
            if knots_at(b) == table
        ]

    shapes = matching_shapes(False) + matching_shapes(True)
    return shapes[0] if len(shapes) == 1 else None


def _flag(text: str) -> bool | None:
    match text.lower():
        case 'on':
            return True
        case 'off':
            return False
    try:
        return bool(int(text))
    except ValueError:
        return None


_SHAPE_POSITIONS = [_f32(i / 127) for i in range(128)]
