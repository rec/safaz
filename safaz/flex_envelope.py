"""Fixed stages, CC-captured stages, and depth controls for SFZ envelopes."""

from bisect import bisect_left
from collections.abc import Mapping
from fractions import Fraction
from math import fsum, isfinite, log2, log10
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
    ExportControllerCurves,
    RouteDepthModulation,
    _decimal,
    callback_pressure_authored_step,
    callback_pressure_curve_index,
    callback_pressure_step,
    controller_points,
    export_controller_curve,
    numbered_lfo_depth_limit,
    route_depth_control,
    route_depth_definition,
    route_depth_range_scale,
)
from .parser import _add_unimplemented
from .registry import (
    FLEX_DEPTH_CC,
    FLEX_ENVELOPE,
    FLEX_ENVELOPE_DESTINATIONS,
    FLEX_ENVELOPE_FIELDS,
    FLEX_STAGE_CC,
    NUMBERED_EQ_FIELDS,
    PRESSURE_CCS,
    LfoControlInput,
    pressure_cc_control,
)
from .spatial import STEREO_TARGETS

FlexEnvelopeResponse = Literal[
    'diagnose',
    'portable_linear',
    'portable_sampled',
    'portable_stage_entry',
    'portable_dynamic',
    'sfizz_callback',
]


def flex_envelopes(
    declarations: list[ParsedOpcode],
    response: FlexEnvelopeResponse,
    ordinary_attack: bool,
    spatial_targets: dict[str, str],
    unimplemented: list[UnimplementedFeature],
    custom_curves: dict[int, list[float] | None],
    *,
    midi_available: bool,
    callback_key_pressure: bool,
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
        body = None
        if stage_ccs:
            dynamic = group.get('dynamic')
            dynamic_enabled = _flag(dynamic.value) if dynamic is not None else False
            has_destinations = bool(
                depth_ccs or group.keys() & set(FLEX_ENVELOPE_DESTINATIONS)
            )
            if response not in (
                'portable_stage_entry',
                'portable_dynamic',
                'sfizz_callback',
            ):
                reason = (
                    'SFZ stage controls require '
                    'flex_envelope_response="portable_stage_entry"'
                    ', "portable_dynamic", or "sfizz_callback"'
                )
            elif dynamic is not None and dynamic_enabled is None:
                reason = 'SFZ egN_dynamic requires a boolean'
                _add_unimplemented(unimplemented, dynamic, reason)
            elif (
                dynamic is not None
                and dynamic_enabled
                and response == 'portable_stage_entry'
            ):
                reason = (
                    'SFZ stage-entry controls require egN_dynamic=0. '
                    'Choose flex_envelope_response="portable_dynamic" '
                    'or "sfizz_callback" for dynamic refresh'
                )
                _add_unimplemented(unimplemented, dynamic, reason)
            elif not ordinary_attack or not 1 <= number <= 4:
                reason = (
                    'SFZ stage controls require an ordinary note-on and an '
                    'envelope index from 1 through 4'
                )
            elif replaces_amplitude == has_destinations:
                reason = (
                    'SFZ stage controls require amplitude replacement '
                    'or modulation destinations'
                )
            elif not midi_available:
                reason = (
                    'SFZ stage controls require a shared MIDI channel binding request'
                )
            else:
                body = _controlled_envelope(
                    {n: d.value for n, d in group.items()},
                    timing='callback' if response == 'sfizz_callback' else 'portable',
                )
                reason = None
                if body is None:
                    reason = (
                        'SFZ stage controls require standard 7-bit CCs, finite stage '
                        'durations and unipolar targets, with release ending at zero'
                    )
            if reason is not None:
                for declaration in (*stage_ccs.values(), *depth_ccs.values()):
                    _add_unimplemented(unimplemented, declaration, reason)
                continue
            assert body is not None
            if replaces_amplitude:
                amplitude = body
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
            body is None
            and (
                body := _fixed_envelope(
                    {n: d.value for n, d in group.items()},
                    sampled=response != 'portable_linear',
                    allow_dynamic=response in ('portable_dynamic', 'sfizz_callback'),
                )
            )
            is None
        ):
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
        live = _flex_depths(
            source,
            group,
            depth_ccs,
            midi_available,
            custom_curves,
            unimplemented,
            callback_timing=response == 'sfizz_callback',
            callback_key_pressure=callback_key_pressure,
        )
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
        if live and minimum == 0 and not body.stage_controls:
            # Route-depth scaling can send a nonnegative envelope below zero.
            body = body.model_copy(update={'polarity': Polarity.bipolar})
            minimum = -1
        for option in FLEX_ENVELOPE_DESTINATIONS:
            controlled = live.get(option)
            declaration = group.get(option)
            if declaration is None and controlled is None:
                continue
            route_minimum = minimum
            if controlled is not None:
                declaration, definition = controlled
                if body.stage_controls and not _nonnegative_depth(definition[1]):
                    route_minimum = -1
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
            if option in STEREO_TARGETS:
                if option not in spatial_targets:
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        f'SFZ {option} envelope requires the matching source layout '
                        'routed to one stereo pair',
                    )
                    continue
                target = modulation.Target(
                    name='processing', parameter=spatial_targets[option]
                )
            ratio = option in CONTROLLER_RATIOS
            points = _points(option, route_minimum, depth)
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
    custom_curves: dict[int, list[float] | None],
    unimplemented: list[UnimplementedFeature],
    *,
    callback_timing: bool,
    callback_key_pressure: bool,
) -> dict[str, tuple[ParsedOpcode, RouteDepthModulation]] | None:
    controls: dict[tuple[str, int], dict[str, ParsedOpcode]] = {}
    for name, declaration in declarations.items():
        match = FLEX_DEPTH_CC.fullmatch(name)
        assert match is not None
        option, kind, cc = match.groups()
        controls.setdefault((option, int(cc)), {})['oncc' if kind == 'cc' else kind] = (
            declaration
        )
    grouped: dict[
        str,
        list[
            tuple[
                LfoControlInput,
                list[modulation.Point],
                Fraction,
                ParsedOpcode,
                processing.CallbackControlResponse | None,
            ]
        ],
    ] = {}
    for (option, cc), authored in controls.items():
        controller = pressure_cc_control(cc)
        pressure = not isinstance(controller, int)
        channel_callback = callback_timing and controller == 'chanaft'
        key_callback = (
            callback_timing and callback_key_pressure and controller == 'polyaft'
        )
        callback_pressure = channel_callback or key_callback
        _, _, low, high = _destination(option)
        amplitude = option == 'amplitude'
        values = {k: v.value for k, v in authored.items()}
        declaration = authored.get('oncc') or next(iter(authored.values()))
        try:
            depth = float(values.get('oncc', '0'))
            curve = int(values.get('curvecc', '0'))
            smooth = int(values.get('smoothcc', '0'))
            step = float(values.get('stepcc', '0'))
        except ValueError:
            depth, curve, smooth, step = float('nan'), -1, -1, -1
        levels = custom_curves.get(curve) if not pressure or callback_pressure else None
        if (
            pressure
            and not callback_pressure
            and (
                authored.keys() != {'oncc'}
                or (controller == 'polyaft' and 0 in custom_curves)
            )
        ):
            for item in authored.values():
                _add_unimplemented(
                    unimplemented, item, 'SFZ envelope pressure requires a plain depth'
                )
            return None
        if (
            not midi_available
            or (not pressure and cc > 127)
            or not (0 if amplitude else low) <= depth <= high
            or not 0 <= curve <= 255
            or (
                (not pressure or callback_pressure)
                and curve in custom_curves
                and levels is None
            )
            or not 0 <= smooth <= 65535
            or not (isfinite(step) and step >= 0)
            or 'oncc' not in authored
        ):
            reason = (
                'SFZ envelope depth requires a shared MIDI binding, 7-bit CCs, '
                'an in-range base CC depth, a valid curve, a nonnegative finite step, '
                'and 0 to 65535 whole milliseconds of smoothing'
            )
            for item in authored.values():
                _add_unimplemented(unimplemented, item, reason)
            return None
        curve_index = curve if curve <= 6 else 0
        callback = None
        initial = None
        if channel_callback:
            # sfizz bypasses the curve for pressure events but uses it to
            # initialize a smoother from the zero pressure at file load.
            if smooth:
                initial = controller_points(1, curve_index, levels)[0].amount or None
            curve_index, levels = 0, None
        if callback_timing and (not pressure or callback_pressure):
            if key_callback:
                try:
                    step = callback_pressure_step(depth, step)
                except OverflowError:
                    step = float('inf')
            else:
                step = step / depth if depth > 0 else 0.0
            if not 0 <= step <= 3.4028234663852886e38:
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    'Callback depth step cannot be represented in binary32',
                )
                return None
            callback = processing.CallbackControlResponse(
                points=[p.amount for p in controller_points(1, curve_index, levels)],
                step=step,
                initial=initial,
                key_pressure_group=f'sfz-curve-{curve}' if key_callback else None,
            )
            points = _callback_depth_points(callback, depth, amplitude)
        else:
            points = controller_points(
                depth, curve_index, levels, percent=amplitude, step=step
            )
        limit = high / 100 if amplitude else numbered_lfo_depth_limit(option)
        if any(
            not (-limit if not amplitude else 0) <= p.amount <= limit for p in points
        ):
            _add_unimplemented(
                unimplemented,
                declaration,
                'SFZ envelope CC curve exceeds its depth range',
            )
            return None
        if amplitude or any(p.amount for p in points):
            grouped.setdefault(option, []).append(
                (controller, points, Fraction(smooth, 1000), declaration, callback)
            )
    result: dict[str, tuple[ParsedOpcode, RouteDepthModulation]] = {}
    for option, entries in grouped.items():
        base = float(group[option].value) if option in group else 0.0
        _, _, low, high = _destination(option)
        scale = route_depth_range_scale(
            option, base, [_depth_range(p) for _, p, _, _, _ in entries]
        )
        declaration = entries[0][3]
        amplitude = option == 'amplitude'
        if (
            not low <= base <= high
            or scale is None
            or (base / scale) * scale != base
            or (
                not amplitude
                and any(
                    (p.amount / scale) * scale != p.amount
                    for _, ps, _, _, _ in entries
                    for p in ps
                )
            )
        ):
            _add_unimplemented(
                unimplemented,
                declaration,
                'Combined SFZ envelope depth exceeds its finite basis',
            )
            return None
        routes = [
            (c, _flex_depth_route(f'{source}-{option}', c, p, scale, amplitude), s)
            for c, p, s, _, _ in entries
        ]
        graph = route_depth_definition(
            option,
            base,
            scale,
            routes,
            {
                r.source: callback
                for (_, r, _), e in zip(routes, entries, strict=True)
                if (callback := e[4]) is not None
            },
        )
        result[option] = declaration, graph
    return result


def _callback_depth_points(
    callback: processing.CallbackControlResponse, amount: float, amplitude: bool
) -> list[modulation.Point]:
    low, high = min(callback.points), max(callback.points)
    if callback.step:
        low, high = min(0.0, low), max(0.0, high)
    if callback.initial is not None:
        low, high = min(callback.initial, low), max(callback.initial, high)
    depth = amount / 100 if amplitude else amount
    return [
        modulation.Point(input=v, amount=v * depth) for v in dict.fromkeys((low, high))
    ]


def _depth_range(points: list[modulation.Point]) -> tuple[float, float]:
    return min(p.amount for p in points), max(p.amount for p in points)


def _nonnegative_depth(definition: modulation.Modulation) -> bool:
    parameter = definition.parameters[0]
    return parameter.default >= 0 and (
        all(r.operation == modulation.Operation.multiply for r in definition.routes)
        or parameter.default
        + fsum(min(0, min(p.amount for p in r.points)) for r in definition.routes)
        >= 0
    )


def _flex_depth_route(
    carrier: str,
    cc: LfoControlInput,
    points: list[modulation.Point],
    scale: float,
    amplitude: bool,
) -> modulation.Route:
    route = route_depth_control(
        carrier,
        cc,
        0,
        operation=modulation.Operation.multiply
        if amplitude
        else modulation.Operation.add,
    )
    return route.model_copy(
        update={
            'points': points
            if amplitude
            else [
                modulation.Point(input=p.input, amount=p.amount / scale) for p in points
            ]
        }
    )


def flex_envelope_export(
    slot: Slot,
    route: modulation.Route,
    destination: str,
    controllers: Mapping[str, LfoControlInput],
    curves: ExportControllerCurves,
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
    valid_minimums = (0, -1) if body.stage_controls else (minimum,)
    source = next((s for s in slot.modulation.sources if s.name == route.source), None)
    if source is None or (
        source.scope != 'voice'
        or source.minimum not in valid_minimums
        or source.maximum != 1
    ):
        return None
    if body.stage_controls and route.points[0].input == -1:
        minimum = -1
    depth_targets = {
        modulation.Target(name=f'route-{r.name}', parameter='depth')
        for r in slot.modulation.routes
        if r.source == route.source
    }
    values = flex_envelope_values(
        body,
        index,
        controllers={n: c for n, c in controllers.items() if isinstance(c, int)}
        if body.stage_controls
        else None,
        promoted_polarity=not body.stage_controls
        and any(p.target in depth_targets for p in slot.modulation.parameters),
    )
    if values is None:
        return None
    opcode = f'eg{index}_{destination}'
    target = modulation.Target(name=f'route-{route.name}', parameter='depth')
    parameter = next(
        (p for p in slot.modulation.parameters if p.target == target), None
    )
    if parameter is not None:
        if minimum != -1 and not body.stage_controls:
            return None
        controlled = _flex_depth_export(
            slot, route, opcode, destination, parameter, controllers, curves, minimum
        )
        if controlled is None:
            return None
        control_values, routes = controlled
        return values | control_values, binding.reference, routes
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
    elif destination == 'amplitude' or destination in STEREO_TARGETS:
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
    opcode: str,
    destination: str,
    parameter: modulation.Parameter,
    controllers: Mapping[str, LfoControlInput],
    curves: ExportControllerCurves,
    minimum: int,
) -> tuple[dict[str, str], list[modulation.Route]] | None:
    end = carrier.points[-1].amount
    if end <= 0 or carrier.name != f'{carrier.source}-{destination}':
        return None
    ratio = CONTROLLER_RATIOS.get(destination)
    if ratio is not None:
        logarithm = log10 if ratio[0] == 10 else log2
        estimate = logarithm(end) * ratio[1]
    else:
        estimate = (
            end * 100
            if destination == 'amplitude' or destination in STEREO_TARGETS
            else end
        )
    if not 0 < estimate <= 2 * numbered_lfo_depth_limit(destination):
        return None
    scale = 2.0 ** round(log2(estimate))
    if _points(destination, minimum, scale) != carrier.points:
        return None
    _, _, low, high = _destination(destination)
    base = parameter.default * scale
    if not low <= base <= high:
        return None
    routes = [r for r in slot.modulation.routes if r.target == parameter.target]
    amplitude = destination == 'amplitude'
    controls = []
    ranges: list[tuple[float, float]] = []
    values = {opcode: repr(base)}
    seen: set[LfoControlInput] = set()
    callbacks: dict[str, processing.CallbackControlResponse] = {}
    pending = curves.copy()
    for route in routes:
        binding = next((b for b in slot.bindings if b.name == route.source), None)
        if not isinstance(binding, processing.ControlBinding):
            return None
        control = controllers.get(binding.control)
        milliseconds = binding.smoothing * 1000
        if (
            control is None
            or control in seen
            or (isinstance(control, int) and not 0 <= control <= 127)
            or milliseconds.denominator != 1
            or not 0 <= milliseconds <= 65535
        ):
            return None
        points = [
            modulation.Point(
                input=p.input, amount=p.amount if amplitude else p.amount * scale
            )
            for p in route.points
        ]
        if route != _flex_depth_route(carrier.name, control, points, scale, amplitude):
            return None
        bounds = (0 if amplitude else low, high)
        step = 0.0
        if binding.callback is not None:
            callback = binding.callback
            if (control == 'polyaft') != (callback.key_pressure_group is not None):
                return None
            if callback.initial is not None and not milliseconds:
                return None
            conversion = _export_callback_depth(
                points,
                callback,
                bounds,
                amplitude,
                pending,
                pressure=control == 'chanaft',
            )
            if conversion is None:
                return None
            amount, curve, step = conversion
            callbacks[route.source] = callback
        else:
            conversion = _flex_depth_curve(points, bounds, amplitude, pending)
            if conversion is None:
                return None
            amount, curve = conversion
        if (
            not isinstance(control, int)
            and binding.callback is None
            and (curve or milliseconds)
        ):
            return None
        cc = control if isinstance(control, int) else PRESSURE_CCS[control]
        values[f'{opcode}_oncc{cc}'] = repr(amount)
        if curve:
            values[f'{opcode}_curvecc{cc}'] = str(curve)
        if milliseconds:
            values[f'{opcode}_smoothcc{cc}'] = str(milliseconds.numerator)
        if step:
            values[f'{opcode}_stepcc{cc}'] = repr(step)
        ranges.append(_depth_range(points))
        controls.append((control, route, binding.smoothing))
        seen.add(control)
    if not ranges or route_depth_range_scale(destination, base, ranges) != scale:
        return None
    _, definition, bindings = route_depth_definition(
        destination, base, scale, controls, callbacks
    )
    if (
        definition.parameters != [parameter]
        or minimum == 0
        and not _nonnegative_depth(definition)
        or any(s not in slot.modulation.sources for s in definition.sources)
        or any(b not in slot.bindings for b in bindings)
    ):
        return None
    curves.update(pending)
    return values, routes


def _export_callback_depth(
    points: list[modulation.Point],
    callback: processing.CallbackControlResponse,
    bounds: tuple[int, int],
    amplitude: bool,
    curves: ExportControllerCurves,
    *,
    pressure: bool,
) -> tuple[float, int, float] | None:
    endpoint = max(points, key=lambda p: abs(p.input))
    estimate = endpoint.amount / endpoint.input if endpoint.input else 0.0
    amount = next(
        (
            a
            for a in nearby_values(estimate * (100 if amplitude else 1))
            if bounds[0] <= a <= bounds[1]
            and (a or amplitude)
            and points == _callback_depth_points(callback, a, amplitude)
        ),
        None,
    )
    if amount is None:
        return None
    if callback.key_pressure_group is not None:
        curve = callback_pressure_curve_index(callback)
        if curve is None or callback.initial is not None:
            return None
        builtin = controller_points(1, curve if curve <= 6 else 0)
        levels = curves.get(curve) or tuple(p.amount for p in builtin)
        step = callback_pressure_authored_step(amount, callback.step)
        if tuple(callback.points) != levels or step is None:
            return None
        return amount, curve, step
    step = 0.0
    if callback.step:
        if amount <= 0:
            return None
        restored = next(
            (
                s
                for s in nearby_values(callback.step * amount)
                if isfinite(s) and s / amount == callback.step
            ),
            None,
        )
        if restored is None:
            return None
        step = restored
    if pressure:
        if callback.points != [0.0, 1.0]:
            return None
        initial = callback.initial
        if initial is None:
            return amount, 0, step
        if initial in (-1.0, 1.0):
            return amount, 1 if initial < 0 else 2, step
        if initial == 0:
            return None
        # Channel pressure ignores these knots once its smoother is running.
        levels = (initial, *([1.0] * 127))
    else:
        if callback.initial is not None:
            return None
        for curve in range(7):
            if callback.points == [p.amount for p in controller_points(1, curve)]:
                return amount, curve, step
        levels = tuple(callback.points)
    if len(levels) != 128 or any(abs(v) > 1e16 for v in levels):
        return None
    curve = export_controller_curve(curves, levels)
    if curve is None:
        return None
    return amount, curve, step


def _flex_depth_curve(
    points: list[modulation.Point],
    bounds: tuple[int, int],
    amplitude: bool,
    curves: ExportControllerCurves,
) -> tuple[float, int] | None:
    for curve in range(4) if len(points) == 2 else range(4, 7):
        end = points[0 if curve in (2, 3, 6) else -1].amount
        depths = nearby_values(end * 100) if amplitude else (end,)
        amount = next(
            (
                d
                for d in depths
                if (d or amplitude)
                and bounds[0] <= d <= bounds[1]
                and controller_points(d, curve, percent=amplitude) == points
            ),
            None,
        )
        if amount is not None:
            return amount, curve
    if (
        len(points) != 128
        or any(p.input != i / 127 for i, p in enumerate(points))
        or any(
            abs(p.amount) > 1e16 or (amplitude and not 0 <= p.amount <= 100)
            for p in points
        )
        or not any(p.amount for p in points)
        and not amplitude
    ):
        return None
    levels = tuple(p.amount for p in points)
    index = export_controller_curve(curves, levels)
    if index is None:
        return None
    return (100.0 if amplitude else 1.0), index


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
        if body.dynamic_stage_controls:
            values[f'{prefix}_dynamic'] = '1'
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
        _controlled_envelope(
            canonical,
            {v: k for k, v in controllers.items()},
            timing=body.stage_control_timing,
        )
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
    if option in STEREO_TARGETS:
        return (
            modulation.Target(
                name='processing',
                parameter=STEREO_TARGETS[option],
            ),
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
    if option == 'amplitude' or option in STEREO_TARGETS:
        depth /= 100
    return [
        modulation.Point(
            input=x, amount=ratio[0] ** (depth * x / ratio[1]) if ratio else depth * x
        )
        for x in (minimum, 1)
    ]


def _fixed_envelope(
    values: dict[str, str], *, sampled: bool, allow_dynamic: bool = False
) -> envelfo.Envelope | None:
    dynamic = _flag(values.get('dynamic', '0'))
    if (
        values.keys() - FLEX_ENVELOPE_FIELDS
        or dynamic is None
        or (dynamic and not allow_dynamic)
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


def _controlled_envelope(
    values: dict[str, str],
    control_names: dict[int, str] | None = None,
    *,
    timing: Literal['portable', 'callback'],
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
        dynamic = _flag(fixed.pop('dynamic', '0'))
        fixed_body = _fixed_envelope(fixed, sampled=True)
        if (
            dynamic is None
            or fixed_body is None
            or fixed_body.polarity != Polarity.unipolar
        ):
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
            fixed_body.model_dump()
            | {
                'stage_controls': captured,
                'dynamic_stage_controls': dynamic,
                'stage_control_timing': timing,
            }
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
