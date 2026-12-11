"""SFZ modulation signals expressed using portable generator composition."""

from collections.abc import Mapping, Sequence
from fractions import Fraction
from math import (
    ceil,
    copysign,
    floor,
    frexp,
    fsum,
    inf,
    isfinite,
    nextafter,
    prod,
    sqrt,
    trunc,
)
from struct import pack, unpack
from typing import Literal

from ufor import envelfo, modulation, oscillator, segments
from ufor.control import Clock
from ufor.lfo import Reset
from ufor.number import bounded_number
from ufor.samples.processing import CallbackControlResponse, ControlBinding

from .model import ParsedOpcode, UnimplementedFeature
from .parser import _add_unimplemented
from .registry import (
    NUMBERED_EQ_FIELDS,
    NUMBERED_LFO,
    NUMBERED_LFO_FIELDS,
    LfoControlInput,
    lfo_parameter_control,
)

LfoResponse = Literal[
    'diagnose', 'sfizz_parabolic', 'sfizz_waveforms', 'portable_seeded'
]
FilterLfoResponse = Literal[
    'diagnose',
    'sfizz_triangle',
    'sfizz_parabolic',
    'sfizz_waveforms',
    'portable_seeded',
]
CcCrossfadeResponse = Literal['diagnose', 'portable_ramp', 'sfizz_endpoints']
DirectKeyPressureResponse = Literal['diagnose', 'portable_step', 'sfizz_callback']
ExportControllerCurves = dict[int, tuple[float, ...] | None]
EqLfoResponse = Literal['diagnose', 'sfizz_waveforms', 'portable_seeded']
LfoRateResponse = Literal['diagnose', 'portable_step', 'sfizz_callback']
LfoDepthResponse = Literal['diagnose', 'portable_step', 'sfizz_callback']
# sfizz subtracts the single-precision MIDI gap from its outgoing velocity span.
SFIZZ_VELOCITY_OUT_MAXIMUM = 1.0 - unpack('!f', pack('!f', 1 / 127))[0]
NUMBERED_DEPTH_FIELDS = (
    'pitch',
    'volume',
    'amplitude',
    'pan',
    'position',
    'width',
    'cutoff',
    'cutoff2',
    'resonance',
    'resonance2',
    *NUMBERED_EQ_FIELDS,
)
LfoBeatResponse = Literal['diagnose', 'portable_transport']
AdmittedLfoControl = tuple[
    LfoControlInput, ParsedOpcode, float, Fraction, CallbackControlResponse | None
]
LfoRateControls = dict[str, list[AdmittedLfoControl]]
RouteDepthModulation = tuple[float, modulation.Modulation, list[ControlBinding]]
LEGACY_LFO_SOURCES = {
    'amplfo': 'amplitude-lfo',
    'pitchlfo': 'pitch-lfo',
    'fillfo': 'filter-lfo',
}
AMPLFO_REFERENCE = 'sfz-amplitude-lfo'
# The next power of two produces nonfinite binary64 gain endpoints.
AMPLFO_DEPTH_SCALE_LIMIT = 4096
# The next power of two produces nonfinite cents-to-ratio endpoints.
PITCH_FILTER_DEPTH_SCALE_LIMIT = 2**20
# Keep the basis below the sampler's finite linear gain ceiling.
NUMBERED_AMPLITUDE_DEPTH_SCALE_LIMIT = 2.0**996


def selected_wave(
    declarations: dict[str, ParsedOpcode],
    prefix: str,
    response: FilterLfoResponse,
    unimplemented: list[UnimplementedFeature],
    *,
    default: int = 1,
) -> int | None:
    if (item := declarations.get(f'{prefix}_wave')) is None:
        return 0 if response == 'sfizz_triangle' else default
    if response == 'sfizz_triangle' and item.value == '0':
        return 0
    if response in ('sfizz_waveforms', 'portable_seeded'):
        try:
            wave = int(item.value)
        except ValueError:
            raise ValueError(
                f'{item.opcode} must be an integer: {item.value}'
            ) from None
        if 0 <= wave <= 7 or (wave == 12 and response == 'portable_seeded'):
            return wave
        reason = (
            'SFZ sample-and-hold requires the portable_seeded LFO profile'
            if wave == 12
            else 'SFZ LFO waveform is outside the supported range'
        )
    else:
        reason = 'An explicit SFZ LFO waveform requires an explicit waveform profile'
    _add_unimplemented(unimplemented, item, reason)
    return None


def numbered_lfos(
    declarations: list[ParsedOpcode],
    pitch_response: LfoResponse,
    volume_response: LfoResponse,
    pan_response: Literal['diagnose', 'sfizz_waveforms', 'portable_seeded'],
    filter_response: FilterLfoResponse,
    eq_response: EqLfoResponse,
    output_rate: float,
    ordinary_attack: bool,
    unimplemented: list[UnimplementedFeature],
    *,
    depth_response: LfoDepthResponse,
    beat_response: LfoBeatResponse,
    midi_available: bool,
    callback_key_pressure: bool,
    custom_curves: Mapping[int, list[float] | None],
) -> tuple[
    list[
        tuple[
            int,
            float,
            dict[str, tuple[ParsedOpcode, float]],
            envelfo.LFO | envelfo.Patch,
        ]
    ],
    dict[str, RouteDepthModulation],
]:
    groups: dict[int, dict[str, ParsedOpcode]] = {}
    step_groups: dict[int, list[tuple[str, ParsedOpcode]]] = {}
    controller_groups: dict[
        tuple[int, str], dict[tuple[LfoControlInput, str], ParsedOpcode]
    ] = {}
    beat_numbers = _numbered_beat_numbers(declarations)
    for declaration in declarations:
        if match := NUMBERED_LFO.fullmatch(declaration.opcode):
            number = int(match[1])
            if number not in beat_numbers and (
                parameter_control := lfo_parameter_control(declaration.opcode)
            ):
                _, field, kind, controller = parameter_control
                if field in NUMBERED_DEPTH_FIELDS:
                    groups.setdefault(number, {})
                    controller_groups.setdefault((number, field), {})[
                        controller, kind
                    ] = declaration
                continue
            field = {
                'wave1': 'wave',
                'offset1': 'offset',
                'ratio1': 'ratio',
                'scale1': 'scale',
                'cutoff1': 'cutoff',
                'resonance1': 'resonance',
            }.get(match[2], match[2])
            groups.setdefault(number, {})[field] = declaration
            if field.startswith('step') and field in NUMBERED_LFO_FIELDS:
                step_groups.setdefault(number, []).append((field, declaration))
    admitted = _numbered_depth_controls(
        controller_groups,
        depth_response,
        midi_available,
        output_rate,
        unimplemented,
        callback_key_pressure=callback_key_pressure,
        custom_curves=custom_curves,
    )
    live_depths: dict[str, RouteDepthModulation] = {}
    result: list[
        tuple[
            int,
            float,
            dict[str, tuple[ParsedOpcode, float]],
            envelfo.LFO | envelfo.Patch,
        ]
    ] = []
    for number, group in sorted(groups.items()):
        beat_rate = None
        if 'beats' in group:
            beat_rate = _fixed_beat_rate(group, beat_response, unimplemented)
            if beat_rate is None:
                continue
        unsupported = [d for n, d in group.items() if n not in NUMBERED_LFO_FIELDS]
        if unsupported:
            for declaration in unsupported:
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    'SFZ numbered LFO modifier has no implemented portable mapping',
                )
            continue
        depths: dict[str, tuple[ParsedOpcode, float]] = {}
        for field, response, choice, low, high in (
            ('pitch', pitch_response, 'pitch_lfo_response', -12000, 12000),
            ('volume', volume_response, 'amplitude_lfo_response', -144, 48),
            ('amplitude', volume_response, 'amplitude_lfo_response', 0, 10000),
            ('pan', pan_response, 'pan_lfo_response', -200, 200),
            ('position', pan_response, 'pan_lfo_response', -200, 200),
            ('width', pan_response, 'pan_lfo_response', -200, 200),
            ('cutoff', filter_response, 'filter_lfo_response', -12000, 12000),
            ('cutoff2', filter_response, 'filter_lfo_response', -12000, 12000),
            ('resonance', filter_response, 'filter_lfo_response', 0, 96),
            ('resonance2', filter_response, 'filter_lfo_response', 0, 96),
            *(
                (n, eq_response, 'eq_lfo_response', -EQ_FIELDS[f][2], EQ_FIELDS[f][2])
                for n, (_, f) in NUMBERED_EQ_FIELDS.items()
            ),
        ):
            controls = admitted.get((number, field), [])
            declaration = group.get(field)
            if declaration is None and not controls:
                continue
            reason = None
            if not 1 <= number < 2**32:
                reason = 'SFZ numbered LFO index must be a positive 32-bit integer'
            elif not ordinary_attack:
                reason = 'SFZ numbered LFO supports only ordinary note-on triggers'
            elif response not in ('sfizz_waveforms', 'portable_seeded'):
                reason = f'SFZ numbered LFO requires {choice}="sfizz_waveforms"'
            if reason:
                if declaration is not None:
                    _add_unimplemented(unimplemented, declaration, reason)
            else:
                depth = (
                    _numbered_value(declaration, low, high, unimplemented)
                    if declaration is not None
                    else 0.0
                )
                if depth is not None and (depth or field == 'amplitude' or controls):
                    depths[field] = (
                        declaration if declaration is not None else controls[0][1],
                        depth,
                    )
        if not depths:
            continue
        prefix = f'lfo{number}'
        canonical = {f'{prefix}_{n}': d for n, d in group.items()}
        values = {n: d.value for n, d in canonical.items()}
        values.setdefault(f'{prefix}_freq', '0')
        valid = True
        step_fields = step_groups.get(number)
        step_levels = _step_levels(step_fields, unimplemented) if step_fields else None
        if step_fields and step_levels is None:
            valid = False
        for name, low, high in [
            ('freq', 0, 100),
            ('delay', 0, 30),
            ('fade', 0, 30),
            ('phase', 0, 1),
        ]:
            opcode = f'{prefix}_{name}'
            if (item := canonical.get(opcode)) is not None and _numbered_value(
                item, low, high, unimplemented
            ) is None:
                valid = False
        count = max(
            (
                int(n[-1])
                for n in group
                if n[:-1] in ('wave', 'ratio', 'offset', 'scale')
            ),
            default=1,
        )
        waves: list[int] = []
        seeded_wave: ParsedOpcode | None = None
        for index in range(1, count + 1):
            suffix = str(index) if index > 1 else ''
            wave_item = (
                group.get(f'wave{suffix}') if index > 1 or step_fields is None else None
            )
            wave = selected_wave(
                {f'{prefix}_wave': wave_item} if wave_item else {},
                prefix,
                'portable_seeded',
                unimplemented,
                default=0,
            )
            if wave is None:
                valid = False
            if wave == 12:
                seeded_wave = wave_item
            waves.append(wave or 0)
            for name, low, high in [
                ('ratio', 0, 100),
                ('offset', -1, 1),
                ('scale', 0, 1),
            ]:
                if (
                    item := group.get(f'{name}{suffix}')
                ) is not None and _numbered_value(
                    item, low, high, unimplemented
                ) is None:
                    valid = False
        if not valid:
            continue
        if seeded_wave is not None:
            for field, (declaration, _) in list(depths.items()):
                response = (
                    pitch_response
                    if field == 'pitch'
                    else volume_response
                    if field in ('volume', 'amplitude')
                    else pan_response
                    if field in ('pan', 'position', 'width')
                    else eq_response
                    if field in NUMBERED_EQ_FIELDS
                    else filter_response
                )
                if response != 'portable_seeded':
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        f'{seeded_wave.opcode} requires the portable_seeded profile',
                    )
                    del depths[field]
            if not depths:
                continue
        if (
            step_levels is None
            and count == 1
            and seeded_wave is None
            and not group.keys() & {'ratio', 'offset', 'scale'}
        ):
            literal_parabolic = waves[0] == 1 and (
                beat_rate is not None
                or (
                    'amplitude' in depths
                    and not any(
                        float(values.get(f'{prefix}_{k}', '0'))
                        for k in ('delay', 'fade')
                    )
                )
            )
            body = waveform_lfo(
                values,
                prefix,
                output_rate,
                waves[0],
                literal_parabolic=literal_parabolic,
            )
            extent = 1.0
        else:
            body = subwave_lfo(values, prefix, output_rate, waves, step_levels)
            extent = subwave_extent(body)
        if beat_rate is not None:
            assert isinstance(body, envelfo.LFO) and isinstance(body.rate, Fraction)
            try:
                bounded_number(body.rate)
            except ValueError:
                _add_unimplemented(
                    unimplemented,
                    group.get('freq', group['beats']),
                    'SFZ stopped LFO frequency exceeds the portable exact range',
                )
                continue
            body = envelfo.LFO.model_validate(
                body.model_dump()
                | {
                    'clock': Clock.beats,
                    'position_driver': envelfo.PositionDriver.transport,
                    'reset': Reset.transport,
                    'rate': beat_rate,
                    'stopped_rate_hz': body.rate,
                }
            )
        if (
            (amplitude := depths.get('amplitude')) is not None
            and amplitude[1]
            and numbered_signal_minimum(body) < 0
            and not signed_numbered_amplitude(body)
        ):
            _add_unimplemented(
                unimplemented,
                amplitude[0],
                'Signed SFZ numbered amplitude requires a supported waveform',
            )
            del depths['amplitude']
        for field in NUMBERED_DEPTH_FIELDS:
            if field not in depths or not (
                controls := admitted.pop((number, field), [])
            ):
                continue
            source = f'numbered-lfo-{number}'
            name = source if field == 'pitch' else f'{source}-{field}'
            base = depths[field][1]
            live = _numbered_depth_modulation(
                name, field, body, base, controls, unimplemented
            )
            if live is not None:
                live_depths[name] = live
            elif not base and (field != 'amplitude' or field not in group):
                del depths[field]
        if depths:
            result.append((number, extent, depths, body))
    for group in admitted.values():
        for _, declaration, _, _, _ in group:
            _add_unimplemented(
                unimplemented,
                declaration,
                'SFZ numbered depth control requires a supported LFO destination',
            )
    return result, live_depths


def _numbered_beat_numbers(declarations: list[ParsedOpcode]) -> set[int]:
    return {
        int(m[1])
        for d in declarations
        if (m := NUMBERED_LFO.fullmatch(d.opcode)) and m[2] == 'beats'
    }


def _fixed_beat_rate(
    group: dict[str, ParsedOpcode],
    response: LfoBeatResponse,
    unimplemented: list[UnimplementedFeature],
) -> Fraction | None:
    period = group['beats']
    if response == 'diagnose':
        _add_unimplemented(
            unimplemented,
            period,
            'SFZ beat LFO requires lfo_beat_response="portable_transport"',
        )
        return None
    unsupported = []
    for name, declaration in group.items():
        if name in (
            'beats',
            'freq',
            'wave',
            'phase',
            'pitch',
            'volume',
            'amplitude',
            'pan',
            'position',
            'width',
            'cutoff',
            'cutoff2',
            'resonance',
            'resonance2',
            *NUMBERED_EQ_FIELDS,
        ):
            continue
        if name in ('delay', 'fade'):
            try:
                if not Fraction(declaration.value):
                    continue
            except (ValueError, ZeroDivisionError):
                pass
        unsupported.append(declaration)
    if unsupported:
        for declaration in unsupported:
            _add_unimplemented(
                unimplemented,
                declaration,
                'SFZ beat LFO supports fixed pitch, gain, spatial, filter and '
                'EQ depths on one untimed wave',
            )
        return None
    wave = group.get('wave')
    if wave is not None:
        try:
            index = int(wave.value)
        except ValueError:
            index = None
        if index != 1 and index not in TRIANGLE_WIDTHS and index not in PULSE_WIDTHS:
            _add_unimplemented(
                unimplemented,
                wave,
                'SFZ beat LFO requires an untimed deterministic wave (0 through 7)',
            )
            return None
    try:
        if not 0 < float(period.value) <= 1000:
            raise ValueError('invalid beat period')
        length = Fraction(period.value)
        if length > 1000:
            raise ValueError('invalid beat period')
        bounded_number(length)
        rate = 1 / length
        bounded_number(rate)
        return rate
    except (ValueError, ZeroDivisionError, OverflowError):
        _add_unimplemented(
            unimplemented,
            period,
            'SFZ beat LFO period requires an exact positive number of beats up to 1000',
        )
        return None


def stopped_frequency_lfo(body: envelfo.LFO) -> tuple[envelfo.LFO, str] | None:
    """Recover the same single waveform in its fixed stopped-Hz form."""
    if (
        body.stopped_rate_hz is None
        or not (
            body.shape in (oscillator.Waveform.triangle, oscillator.Waveform.parabolic)
            and body.center == 0
            or body.shape == oscillator.Waveform.square
            and body.center == body.depth == 0.5
        )
        or not isinstance(body.rate, Fraction)
        or not body.rate
        or not 0 < 1 / body.rate <= 1000
        or (period := _decimal(1 / body.rate)) is None
    ):
        return None
    return body.model_copy(
        update={
            'clock': Clock.seconds,
            'position_driver': envelfo.PositionDriver.elapsed,
            'reset': Reset.trigger,
            'rate': body.stopped_rate_hz,
            'stopped_rate_hz': None,
        }
    ), period


def lfo_control_route(
    reference: str,
    field: Literal['rate', 'depth'],
    controller: LfoControlInput,
    amount: float,
    *,
    callback: CallbackControlResponse | None = None,
) -> modulation.Route:
    suffix = f'cc-{controller}' if isinstance(controller, int) else controller
    name = f'{reference}-{field}-{suffix}'
    return modulation.Route(
        name=name,
        source=name,
        target=modulation.Target(name=f'envelfo-{reference}', parameter=field),
        operation=modulation.Operation.add,
        unit=modulation.Unit.hz if field == 'rate' else modulation.Unit.ratio,
        points=callback_pressure_points(callback, amount, None, False)
        if callback is not None
        else [
            modulation.Point(input=0, amount=0),
            modulation.Point(input=1, amount=amount),
        ],
    )


def route_depth_control(
    name: str,
    controller: LfoControlInput,
    amount: float,
    *,
    operation: modulation.Operation = modulation.Operation.add,
    callback: CallbackControlResponse | None = None,
) -> modulation.Route:
    route = lfo_control_route(name, 'depth', controller, amount, callback=callback)
    return route.model_copy(
        update={
            'target': modulation.Target(name=f'route-{name}', parameter='depth'),
            'operation': operation,
        }
    )


def numbered_spatial_route(
    source: str,
    field: str,
    target: modulation.Target,
    depth: float,
    extent: float = 1.0,
) -> modulation.Route:
    amount = (depth / 100) * extent
    return modulation.Route(
        name=f'{source}-{field}',
        source=source,
        target=target,
        operation=modulation.Operation.add,
        unit=modulation.Unit.normalized,
        points=[
            modulation.Point(input=-extent, amount=-amount),
            modulation.Point(input=extent, amount=amount),
        ],
    )


def numbered_eq_route(
    source: str, option: str, depth: float, extent: float = 1.0
) -> modulation.Route:
    index, field = NUMBERED_EQ_FIELDS[option]
    parameter, unit, _, _ = EQ_FIELDS[field]
    amount = depth * extent
    return modulation.Route(
        name=f'{source}-{option}',
        source=source,
        target=modulation.Target(name=f'eq-sfz-eq-{index}', parameter=parameter),
        operation=modulation.Operation.add,
        unit=unit,
        points=[
            modulation.Point(input=-extent, amount=-amount),
            modulation.Point(input=extent, amount=amount),
        ],
    )


def numbered_lfo_route(
    source: str,
    field: Literal[
        'pitch', 'volume', 'amplitude', 'cutoff', 'cutoff2', 'resonance', 'resonance2'
    ],
    depth: float,
    extent: float = 1.0,
    *,
    signed_amplitude: bool = False,
) -> modulation.Route:
    if field in ('cutoff', 'cutoff2', 'resonance', 'resonance2'):
        index = 2 if field.endswith('2') else 1
        resonance = field.startswith('resonance')
        base, divisor = (10, 20) if resonance else (2, 1200)
        exponent = depth * extent / divisor
        return modulation.Route(
            name=f'{source}-{field}',
            source=source,
            target=modulation.Target(
                name=f'filter-sfz-filter-{index}',
                parameter='q' if resonance else 'cutoff_hz',
            ),
            operation=modulation.Operation.multiply,
            unit=modulation.Unit.ratio,
            interpolation=modulation.Interpolation.exponential,
            points=[
                modulation.Point(input=-extent, amount=base**-exponent),
                modulation.Point(input=extent, amount=base**exponent),
            ],
        )
    gain = field != 'pitch'
    unipolar_amplitude = field == 'amplitude' and not signed_amplitude
    amount = (depth / 100 if field == 'amplitude' else depth) * extent
    return modulation.Route(
        name=f'{source}-{field}' if gain else source,
        source=source,
        target=modulation.Target(
            name='processing', parameter='amplitude' if gain else 'tuning_cents'
        ),
        operation=modulation.Operation.multiply if gain else modulation.Operation.add,
        unit=modulation.Unit.ratio if gain else modulation.Unit.cents,
        points=[
            modulation.Point(
                input=0 if unipolar_amplitude else -extent,
                amount=10 ** (-amount / 20)
                if field == 'volume'
                else 0
                if unipolar_amplitude
                else -amount,
            ),
            modulation.Point(
                input=extent,
                amount=10 ** (amount / 20) if field == 'volume' else amount,
            ),
        ],
        interpolation=modulation.Interpolation.exponential
        if field == 'volume'
        else modulation.Interpolation.linear,
    )


def lfo_rate_controls(
    declarations: list[ParsedOpcode],
    response: LfoRateResponse,
    midi_available: bool,
    output_rate: float,
    unimplemented: list[UnimplementedFeature],
    *,
    callback_key_pressure: bool,
    custom_curves: Mapping[int, list[float] | None],
) -> LfoRateControls:
    groups: dict[str, dict[tuple[LfoControlInput, str], ParsedOpcode]] = {}
    beat_numbers = _numbered_beat_numbers(declarations)
    for declaration in declarations:
        if (match := lfo_parameter_control(declaration.opcode)) and match[1] == 'freq':
            prefix, _, kind, controller = match
            source = LEGACY_LFO_SOURCES.get(prefix)
            if source is None and int(prefix[3:]) in beat_numbers:
                continue
            reference = f'sfz-{source}' if source else f'numbered-lfo-{int(prefix[3:])}'
            groups.setdefault(reference, {})[controller, kind] = declaration
    admitted: LfoRateControls = {}
    for reference, group in groups.items():
        reason = None
        if response == 'diagnose':
            reason = (
                'SFZ LFO rate requires lfo_rate_response="portable_step" '
                'or "sfizz_callback"'
            )
        elif not midi_available:
            reason = 'SFZ LFO rate requires a shared MIDI channel binding request'
        elif not output_rate.is_integer() or not 0 < output_rate < 2**32:
            reason = 'SFZ LFO rate requires a positive 32-bit integer sample rate'
        if reason is not None:
            for declaration in group.values():
                _add_unimplemented(unimplemented, declaration, reason)
            continue
        if controls := _lfo_controls(
            group,
            'LFO rate',
            -100,
            100,
            unimplemented,
            callback_key_pressure=callback_key_pressure
            and reference.startswith('numbered-lfo-'),
            callback_cc=response == 'sfizz_callback',
            custom_curves=custom_curves,
        ):
            admitted[reference] = controls
    return admitted


def legacy_lfo_can_start_from_zero(
    prefix: str, wave: int | None, controls: LfoRateControls, values: dict[str, str]
) -> bool:
    """Admit zero base rate when a supported control can advance a direct wave."""
    if not (wave in TRIANGLE_WIDTHS or wave in PULSE_WIDTHS):
        return False
    rates = controls.get(f'sfz-{LEGACY_LFO_SOURCES[prefix]}')
    return bool(
        rates
        and all(a > 0 for _, _, a, _, _ in rates)
        and not any(float(values.get(f'{prefix}_{n}', '0')) for n in ('delay', 'fade'))
    )


def lfo_rate_modulation(
    controls: LfoRateControls,
    generators: dict[str, envelfo.EnveLFO],
    values: dict[str, str],
    unimplemented: list[UnimplementedFeature],
) -> tuple[modulation.Modulation, list[ControlBinding]]:
    sources: list[modulation.Source] = []
    parameters: list[modulation.Parameter] = []
    routes: list[modulation.Route] = []
    bindings: list[ControlBinding] = []
    for reference, admitted in controls.items():
        body = generators.get(reference)
        if not isinstance(body, envelfo.LFO) or body.delay or body.fade_in:
            prefix = next(
                (
                    p
                    for p, source in LEGACY_LFO_SOURCES.items()
                    if reference == f'sfz-{source}'
                ),
                None,
            )
            reason = (
                'Combined SFZ LFO rate can become negative'
                if prefix is not None
                and not float(values.get(f'{prefix}_freq', '0'))
                and any(a < 0 for _, _, a, _, _ in admitted)
                else 'SFZ LFO rate requires a supported single wave '
                'without delay or fade'
            )
            for _, declaration, _, _, _ in admitted:
                _add_unimplemented(unimplemented, declaration, reason)
            continue
        assert isinstance(body.rate, Fraction)
        group_routes = [
            lfo_control_route(reference, 'rate', n, a, callback=c)
            for n, _, a, _, c in admitted
        ]
        minimum, maximum = additive_bounds(group_routes, float(body.rate))
        if minimum < 0:
            for _, declaration, _, _, _ in admitted:
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    'Combined SFZ LFO rate can become negative',
                )
            continue
        parameters.append(
            modulation.Parameter(
                target=group_routes[0].target,
                unit=modulation.Unit.hz,
                scope='voice',
                minimum=minimum,
                maximum=maximum,
                default=float(body.rate),
            )
        )
        routes.extend(group_routes)
        for (controller, _, _, smoothing, callback), route in zip(
            admitted, group_routes, strict=True
        ):
            source, binding = _lfo_control_source(
                route, controller, smoothing=smoothing, callback=callback
            )
            sources.append(source)
            bindings.append(binding)
    return modulation.Modulation(
        parameters=parameters, sources=sources, routes=routes
    ), bindings


def legacy_lfo_depth_scale(
    prefix: str, base: float, ranges: list[tuple[float, float]]
) -> tuple[float, bool] | None:
    low = base + sum(a for a, _ in ranges)
    high = base + sum(b for _, b in ranges)
    extent = max(abs(low), abs(high))
    limit = (
        AMPLFO_DEPTH_SCALE_LIMIT
        if prefix == 'amplfo'
        else PITCH_FILTER_DEPTH_SCALE_LIMIT
    )
    if not 0 < extent <= limit:
        return None
    # A power of two preserves authored binary float amounts across normalization.
    fraction, exponent = frexp(extent)
    exponent -= fraction == 0.5
    scale = 2.0 ** max(0, exponent)
    signed_route = low < 0 < high
    return (scale if signed_route else copysign(scale, low or high)), signed_route


def legacy_lfo_depth_route(prefix: str, depth: float) -> modulation.Route:
    source = LEGACY_LFO_SOURCES[prefix]
    if prefix == 'pitchlfo':
        return modulation.Route(
            name=source,
            source=source,
            target=modulation.Target(name='processing', parameter='tuning_cents'),
            operation=modulation.Operation.add,
            unit=modulation.Unit.cents,
            points=[
                modulation.Point(input=-1, amount=-depth),
                modulation.Point(input=1, amount=depth),
            ],
        )
    amplitude = prefix == 'amplfo'
    base, unit = (10, 20) if amplitude else (2, 1200)
    return modulation.Route(
        name=source if amplitude else 'lfo-sfz-filter-1-cutoff',
        source=source,
        target=modulation.Target(
            name='processing' if amplitude else 'filter-sfz-filter-1',
            parameter='amplitude' if amplitude else 'cutoff_hz',
        ),
        operation=modulation.Operation.multiply,
        unit=modulation.Unit.ratio,
        interpolation=modulation.Interpolation.exponential,
        points=[
            modulation.Point(input=-1, amount=base ** (-depth / unit)),
            modulation.Point(input=1, amount=base ** (depth / unit)),
        ],
    )


def legacy_lfo_depth_modulation(
    prefix: str,
    declarations: list[ParsedOpcode],
    body: envelfo.LFO | envelfo.Patch | None,
    base: float,
    response: LfoDepthResponse,
    midi_available: bool,
    output_rate: float,
    unimplemented: list[UnimplementedFeature],
    *,
    custom_curves: Mapping[int, list[float] | None],
) -> RouteDepthModulation | None:
    group = {
        (m[3], m[2]): d
        for d in declarations
        if (m := lfo_parameter_control(d.opcode)) and m[:2] == (prefix, 'depth')
    }
    if not group:
        return None
    feature = f'{prefix} depth'
    reason = None
    if response == 'diagnose':
        reason = f'SFZ {feature} requires a portable_step or sfizz_callback profile'
    elif not midi_available:
        reason = f'SFZ {feature} requires a shared MIDI channel binding request'
    elif not output_rate.is_integer() or not 0 < output_rate < 2**32:
        reason = f'SFZ {feature} requires a positive 32-bit integer sample rate'
    elif not isinstance(body, envelfo.LFO) or body.center or body.delay or body.fade_in:
        reason = (
            f'SFZ {feature} requires a zero-centered single wave without delay or fade'
        )
    if reason:
        for declaration in group.values():
            _add_unimplemented(unimplemented, declaration, reason)
        return None
    low, high = (-144, 48) if prefix == 'amplfo' else (-12000, 12000)
    admitted = _lfo_controls(
        group,
        feature,
        low,
        high,
        unimplemented,
        callback_key_pressure=False,
        callback_cc=response == 'sfizz_callback',
        custom_curves=custom_curves,
    )
    if not admitted:
        return None
    reference = f'sfz-{LEGACY_LFO_SOURCES[prefix]}'
    ranges = [_lfo_depth_range(a, b) for _, _, a, _, b in admitted]
    basis = legacy_lfo_depth_scale(prefix, base, ranges)
    if basis is None:
        for _, declaration, _, _, _ in admitted:
            _add_unimplemented(
                unimplemented,
                declaration,
                f'Combined SFZ {feature} must fit the finite modulation basis',
            )
        return None
    scale, signed_route = basis
    depth = base / scale
    normalized = [a / scale for _, _, a, _, _ in admitted]
    if depth * scale != base or any(
        n * scale != a for n, (_, _, a, _, _) in zip(normalized, admitted, strict=True)
    ):
        for _, declaration, _, _, _ in admitted:
            _add_unimplemented(
                unimplemented, declaration, f'SFZ {feature} loses precision'
            )
        return None
    if signed_route:
        field = {'amplfo': 'volume', 'pitchlfo': 'pitch', 'fillfo': 'cutoff'}[prefix]
        carrier = legacy_lfo_depth_route(prefix, scale)
        return _controlled_route_depth(carrier.name, field, base, scale, admitted)
    routes = [
        lfo_control_route(reference, 'depth', c, n, callback=b)
        for n, (c, _, _, _, b) in zip(normalized, admitted, strict=True)
    ]
    sources: list[modulation.Source] = []
    bindings: list[ControlBinding] = []
    for (controller, _, _, smoothing, callback), route in zip(
        admitted, routes, strict=True
    ):
        source, binding = _lfo_control_source(
            route, controller, smoothing=smoothing, callback=callback
        )
        sources.append(source)
        bindings.append(binding)
    return (
        scale,
        modulation.Modulation(
            parameters=[additive_parameter(routes, depth)],
            sources=sources,
            routes=routes,
        ),
        bindings,
    )


def _lfo_controls(
    group: dict[tuple[LfoControlInput, str], ParsedOpcode],
    feature: str,
    minimum: int,
    maximum: int,
    unimplemented: list[UnimplementedFeature],
    *,
    callback_key_pressure: bool,
    callback_cc: bool,
    custom_curves: Mapping[int, list[float] | None],
    keep_zero: bool = False,
) -> list[AdmittedLfoControl]:
    callback_groups: dict[LfoControlInput, dict[str, ParsedOpcode]] = {}
    plain = {}
    for (control, kind), declaration in group.items():
        named_key_pressure = callback_cc and declaration.opcode.endswith('polyaft')
        if (
            named_key_pressure
            or (control == 'polyaft' and callback_key_pressure)
            or (
                callback_cc
                and (
                    control == 'chanaft' or isinstance(control, int) and control <= 127
                )
            )
        ):
            callback_groups.setdefault(control, {})[kind] = declaration
        else:
            plain[control, kind] = declaration
    controls: list[AdmittedLfoControl] = [
        (c, d, a, Fraction(0), None)
        for c, d, a in _plain_lfo_controls(
            plain, feature, minimum, maximum, unimplemented, keep_zero=keep_zero
        )
    ]
    for control, authored in callback_groups.items():
        result = _lfo_callback_control(
            authored,
            minimum,
            maximum,
            custom_curves,
            unimplemented,
            control=control,
        )
        if result is not None:
            declaration, amount, smoothing, callback = result
            if amount or keep_zero or callback.key_pressure_group is not None:
                controls.append((control, declaration, amount, smoothing, callback))
    return controls


def _lfo_callback_control(
    group: dict[str, ParsedOpcode],
    minimum: int,
    maximum: int,
    custom_curves: Mapping[int, list[float] | None],
    unimplemented: list[UnimplementedFeature],
    *,
    control: LfoControlInput,
) -> tuple[ParsedOpcode, float, Fraction, CallbackControlResponse] | None:
    declaration = group.get('amount')
    values = {k: d.value for k, d in group.items()}
    try:
        amount = float(values.get('amount', '0'))
        curve = int(values.get('curvecc', '0'))
        smoothing = int(values.get('smoothcc', '0'))
        step = float(values.get('stepcc', '0'))
    except ValueError:
        amount, curve, smoothing, step = float('nan'), -1, -1, -1
    raw_key_pressure = (
        control == 'polyaft'
        and declaration is not None
        and declaration.opcode.endswith('polyaft')
    )
    named_pressure = raw_key_pressure or (
        declaration is not None and declaration.opcode.endswith('chanaft')
    )
    levels = custom_curves.get(curve) if not named_pressure else None
    if (
        declaration is None
        or not minimum <= amount <= maximum
        or not 0 <= curve <= 255
        or (not named_pressure and curve in custom_curves and levels is None)
        or not 0 <= smoothing <= 65535
        or not (isfinite(step) and step >= 0)
    ):
        for item in group.values():
            _add_unimplemented(
                unimplemented,
                item,
                'Invalid SFZ LFO callback control',
            )
        return None
    try:
        normalized = callback_pressure_step(amount, step)
    except OverflowError:
        _add_unimplemented(
            unimplemented, declaration, 'Callback control step exceeds binary32'
        )
        return None
    curve_index = curve if curve <= 6 else 0
    points = (
        callback_cc_curve(curve_index, levels)
        if isinstance(control, int)
        else [p.amount for p in controller_points(1, curve_index, levels)]
    )
    callback = CallbackControlResponse(
        points=[0.0, 1.0] if control == 'chanaft' or raw_key_pressure else points,
        step=normalized,
        initial=(points[0] or None) if smoothing and control == 'chanaft' else None,
        key_pressure_group=(
            f'sfz-curve-{curve}'
            if control == 'polyaft' and not raw_key_pressure
            else None
        ),
    )
    return declaration, amount, Fraction(smoothing, 1000), callback


def _plain_lfo_controls(
    group: dict[tuple[LfoControlInput, str], ParsedOpcode],
    feature: str,
    minimum: int,
    maximum: int,
    unimplemented: list[UnimplementedFeature],
    *,
    keep_zero: bool = False,
) -> list[tuple[LfoControlInput, ParsedOpcode, float]]:
    modified = {n for n, kind in group if kind != 'amount'}
    admitted: list[tuple[LfoControlInput, ParsedOpcode, float]] = []
    for (controller, _), declaration in group.items():
        if isinstance(controller, int) and controller > 127:
            _add_unimplemented(
                unimplemented, declaration, f'SFZ {feature} CC must be 0 to 127'
            )
        elif controller in modified:
            _add_unimplemented(
                unimplemented,
                declaration,
                f'SFZ {feature} supports plain CCs with no curve, '
                'smoothing or step modifier',
            )
        else:
            amount = _numbered_value(declaration, minimum, maximum, unimplemented)
            if amount is not None and (amount or keep_zero):
                admitted.append((controller, declaration, amount))
    return admitted


def _numbered_depth_controls(
    groups: dict[tuple[int, str], dict[tuple[LfoControlInput, str], ParsedOpcode]],
    response: LfoDepthResponse,
    midi_available: bool,
    output_rate: float,
    unimplemented: list[UnimplementedFeature],
    *,
    callback_key_pressure: bool,
    custom_curves: Mapping[int, list[float] | None],
) -> dict[tuple[int, str], list[AdmittedLfoControl]]:
    reason = None
    if response == 'diagnose':
        reason = (
            'SFZ numbered LFO depth requires lfo_depth_response="portable_step" '
            'or "sfizz_callback"'
        )
    elif not midi_available:
        reason = 'SFZ numbered LFO depth requires a shared MIDI channel binding request'
    elif not output_rate.is_integer() or not 0 < output_rate < 2**32:
        reason = 'SFZ numbered LFO depth requires a positive 32-bit integer sample rate'
    admitted = {}
    for (number, field), group in groups.items():
        if reason:
            for declaration in group.values():
                _add_unimplemented(unimplemented, declaration, reason)
        else:
            low, high = numbered_lfo_depth_bounds(field)
            if controls := _lfo_controls(
                group,
                f'numbered LFO {field} depth',
                low,
                high,
                unimplemented,
                callback_key_pressure=callback_key_pressure,
                callback_cc=response == 'sfizz_callback',
                custom_curves=custom_curves,
                keep_zero=field == 'amplitude',
            ):
                admitted[number, field] = controls
    return admitted


def numbered_lfo_depth_bounds(field: str) -> tuple[int, int]:
    if field in NUMBERED_EQ_FIELDS:
        _, name = NUMBERED_EQ_FIELDS[field]
        limit = EQ_FIELDS[name][2]
        return -limit, limit
    if field == 'volume':
        return -144, 48
    if field in ('pan', 'position', 'width'):
        return -200, 200
    if field == 'amplitude':
        return 0, 10000
    if field in ('resonance', 'resonance2'):
        return 0, 96
    return -12000, 12000


def numbered_lfo_depth_limit(field: str) -> float:
    if field == 'amplitude':
        return NUMBERED_AMPLITUDE_DEPTH_SCALE_LIMIT
    if field in ('volume', 'resonance', 'resonance2'):
        return AMPLFO_DEPTH_SCALE_LIMIT
    return PITCH_FILTER_DEPTH_SCALE_LIMIT


def route_depth_range_scale(
    field: str,
    base: float,
    ranges: list[tuple[float, float]],
    *,
    allow_zero: bool = False,
) -> float | None:
    if field == 'amplitude':
        factor = prod(high for _, high in ranges)
        if not isfinite(factor):
            return None
        extent = max(1.0, abs(base), abs(base) * factor)
    else:
        low = base + fsum(a for a, _ in ranges)
        high = base + fsum(b for _, b in ranges)
        extent = max(abs(low), abs(high))
    if extent == 0 and allow_zero:
        # A silent route can still select the shared callback pressure key.
        return 1.0
    if not 0 < extent <= numbered_lfo_depth_limit(field):
        return None
    fraction, exponent = frexp(extent)
    # A positive binary power preserves signed amounts through normalization.
    power = exponent - (fraction == 0.5)
    return 2.0 ** (power if field in NUMBERED_EQ_FIELDS else max(0, power))


def _numbered_depth_modulation(
    name: str,
    field: str,
    body: envelfo.LFO | envelfo.Patch,
    base: float,
    admitted: list[AdmittedLfoControl],
    unimplemented: list[UnimplementedFeature],
) -> RouteDepthModulation | None:
    amounts = [a for _, _, a, _, _ in admitted]
    amplitude = field == 'amplitude'
    ranges = [_lfo_depth_range(a, b, percent=amplitude) for _, _, a, _, b in admitted]
    scale = route_depth_range_scale(
        field,
        base,
        ranges,
        allow_zero=any(
            b is not None and b.key_pressure_group is not None
            for _, _, _, _, b in admitted
        ),
    )
    reason = None
    if amplitude and not signed_numbered_amplitude(body):
        reason = 'SFZ numbered amplitude depth requires a supported waveform'
    elif not amplitude and (
        not isinstance(body, envelfo.LFO) or body.center or body.delay or body.fade_in
    ):
        reason = (
            'SFZ numbered LFO depth requires a zero-centered single wave '
            'without delay or fade'
        )
    elif (
        amplitude
        and isinstance(body, envelfo.Patch)
        and numbered_signal_minimum(body) >= 0
    ):
        reason = (
            'SFZ numbered amplitude depth requires a signed timed or composite waveform'
        )
    elif amplitude and any(lo < 0 for lo, _ in ranges):
        reason = 'SFZ numbered amplitude depth requires nonnegative factors'
    elif scale is None:
        reason = 'Combined SFZ numbered LFO depth exceeds the finite modulation basis'
    elif (base / scale) * scale != base or any(
        (a / scale) * scale != a for a in amounts
    ):
        reason = 'SFZ numbered LFO depth loses precision'
    if reason is not None:
        for _, declaration, _, _, _ in admitted:
            _add_unimplemented(unimplemented, declaration, reason)
        return None
    assert scale is not None
    return _controlled_route_depth(name, field, base, scale, admitted)


def _controlled_route_depth(
    name: str,
    field: str,
    base: float,
    scale: float,
    admitted: list[AdmittedLfoControl],
) -> RouteDepthModulation:
    amplitude = field == 'amplitude'
    operation = modulation.Operation.multiply if amplitude else modulation.Operation.add
    divisor = 100 if amplitude else scale
    controls = []
    callbacks = {}
    for controller, _, amount, smoothing, callback in admitted:
        route = route_depth_control(
            name, controller, amount / divisor, operation=operation, callback=callback
        )
        controls.append((controller, route, smoothing))
        if callback is not None:
            callbacks[route.source] = callback
    return route_depth_definition(field, base, scale, controls, callbacks)


def _lfo_depth_range(
    amount: float, callback: CallbackControlResponse | None, *, percent: bool = False
) -> tuple[float, float]:
    if callback is None:
        amount = amount / 100 if percent else amount
        return min(0, amount), max(0, amount)
    points = callback_pressure_points(callback, amount, None, percent)
    amounts = [p.amount for p in points]
    return min(amounts), max(amounts)


def route_depth_definition(
    field: str,
    base: float,
    scale: float,
    controls: Sequence[tuple[LfoControlInput, modulation.Route, Fraction]],
    callbacks: Mapping[str, CallbackControlResponse] | None = None,
) -> RouteDepthModulation:
    sources, bindings = zip(
        *(
            _lfo_control_source(
                r,
                c,
                smoothing=s,
                callback=callbacks.get(r.source) if callbacks else None,
            )
            for c, r, s in controls
        ),
        strict=True,
    )
    routes = [r for _, r, _ in controls]
    definition = modulation.Modulation(
        parameters=[
            modulation.Parameter(
                target=routes[0].target,
                scope='voice',
                unit=modulation.Unit.ratio,
                minimum=0 if field == 'amplitude' and base >= 0 else -1,
                maximum=1,
                default=base / scale,
            )
        ],
        sources=list(sources),
        routes=routes,
    )
    return scale, definition, list(bindings)


def _lfo_control_source(
    route: modulation.Route,
    controller: LfoControlInput,
    *,
    smoothing: Fraction = Fraction(0),
    callback: CallbackControlResponse | None = None,
) -> tuple[modulation.Source, ControlBinding]:
    if isinstance(controller, int):
        control = 'sustain' if controller == 64 else f'cc-{controller}'
    else:
        control = 'channel-pressure' if controller == 'chanaft' else 'key-pressure'
    return (
        modulation.Source(
            name=route.source,
            scope='trigger' if controller == 'polyaft' else 'part',
            minimum=route.points[0].input if callback is not None else 0,
            maximum=route.points[-1].input if callback is not None else 1,
        ),
        ControlBinding(
            name=route.source,
            control=control,
            smoothing=smoothing,
            callback=callback,
        ),
    )


def _step_levels(
    declarations: list[tuple[str, ParsedOpcode]],
    unimplemented: list[UnimplementedFeature],
) -> list[float] | None:
    levels: list[float] = []
    valid = True
    for field, declaration in declarations:
        if field == 'steps':
            count = _numbered_value(declaration, 0, 128, unimplemented)
            if count is None:
                valid = False
            elif not count.is_integer():
                _add_unimplemented(
                    unimplemented, declaration, 'SFZ step count must be an integer'
                )
                valid = False
            else:
                size = int(count)
                del levels[size:]
                levels.extend([0.0] * (size - len(levels)))
            continue
        index = int(field[4:]) - 1
        if _numbered_value(declaration, -100, 100, unimplemented) is None:
            valid = False
            continue
        levels.extend([0.0] * (index + 1 - len(levels)))
        levels[index] = float(Fraction(declaration.value) / 100)
    return levels if valid else None


def additive_bounds(routes: list[modulation.Route], base: float) -> tuple[float, float]:
    return (
        base + sum(min(0, *(p.amount for p in r.points)) for r in routes),
        base + sum(max(0, *(p.amount for p in r.points)) for r in routes),
    )


def additive_parameter(
    routes: list[modulation.Route],
    base: float,
) -> modulation.Parameter:
    minimum, maximum = additive_bounds(routes, base)
    return modulation.Parameter(
        target=routes[0].target,
        unit=routes[0].unit,
        scope='voice',
        minimum=minimum,
        maximum=maximum,
        default=base,
    )


def ratio_parameter(
    routes: list[modulation.Route], target: modulation.Target
) -> modulation.Parameter:
    # Keep zero and neutral unity in the bounds as signed factors are combined.
    minimum, maximum = 0.0, 1.0
    for route in routes:
        low = min(0, *(p.amount for p in route.points))
        high = max(1, *(p.amount for p in route.points))
        products = (minimum * low, minimum * high, maximum * low, maximum * high)
        minimum, maximum = min(products), max(products)
    return modulation.Parameter(
        target=target,
        unit=modulation.Unit.ratio,
        scope='voice',
        minimum=minimum,
        maximum=maximum,
        default=1,
    )


def cc_fade_points(
    incoming: bool, start: int, end: int, power: bool
) -> tuple[list[modulation.Point], modulation.Interpolation]:
    if end <= start:
        if incoming and start:
            return [
                modulation.Point(input=0, amount=0),
                modulation.Point(input=start / 127, amount=1),
            ], modulation.Interpolation.step
        return [
            modulation.Point(input=0, amount=1),
            modulation.Point(input=1, amount=1),
        ], modulation.Interpolation.step
    if not power:
        return [
            modulation.Point(input=start / 127, amount=float(not incoming)),
            modulation.Point(input=end / 127, amount=float(incoming)),
        ], modulation.Interpolation.linear
    return [
        modulation.Point(
            input=i / 127,
            amount=sqrt((i - start if incoming else end - i) / (end - start)),
        )
        for i in range(start, end + 1)
    ], modulation.Interpolation.linear


def controller_points(
    depth: float,
    curve: int,
    levels: list[float] | None = None,
    *,
    ratio: tuple[int, int] | None = None,
    step: float = 0,
    percent: bool = False,
) -> list[modulation.Point]:
    grid = Fraction(repr(step)) if step > 0 and depth > 0 else None
    factors: Sequence[float | Fraction]
    if levels is not None:
        factors = levels
    elif curve < 4:
        start, end = ((0, 1), (-1, 1), (1, 0), (1, -1))[curve]
        if grid is None:
            factors = [float(start), float(end)]
        else:
            factors = [Fraction(start * (127 - i) + end * i, 127) for i in range(128)]
    else:
        positions = [i / 127 for i in range(128)]
        factors = [
            x * x if curve == 4 else sqrt(x if curve == 5 else 1 - x) for x in positions
        ]
    if grid is None:
        scale = depth / 100 if percent else depth
        amounts = [scale * float(v) for v in factors]
    else:
        exact_depth = Fraction(repr(depth))
        amounts = [
            float(
                grid
                * trunc(
                    exact_depth
                    * (v if isinstance(v, Fraction) else Fraction(repr(v)))
                    / grid
                )
            )
            for v in factors
        ]
    if ratio is not None:
        base, scale = ratio
        amounts = [base ** (v / scale) for v in amounts]
    elif percent and grid is not None:
        amounts = [v / 100 for v in amounts]
    return [
        modulation.Point(input=i / (len(amounts) - 1), amount=v)
        for i, v in enumerate(amounts)
    ]


def callback_cc_curve(curve: int, levels: list[float] | None = None) -> list[float]:
    if levels is not None or curve >= 4:
        return [p.amount for p in controller_points(1, curve, levels)]
    start, end = ((0.0, 1.0), (-1.0, 1.0), (1.0, 0.0), (1.0, -1.0))[curve]
    last = 127
    increment = _binary32((end - start) / last)
    lanes = [_binary32(start + i * increment) for i in range(4)]
    advance = 4 * increment
    points: list[float] = []
    # The pinned arm64 reference evaluates complete 16-frame groups in four
    # lanes and restarts the final scalar group at the fused prefix endpoint.
    prefix = last // 16 * 16
    for _ in range(0, prefix, 4):
        points.extend(lanes)
        lanes = [_binary32(v + advance) for v in lanes]
    value = _binary32(start + prefix * increment)
    for _ in range(prefix, last):
        points.append(value)
        value = _binary32(value + increment)
    return [*points, end]


def callback_pressure_step(
    depth: float, step: float, *, percent: bool = False
) -> float:
    if depth <= 0 or step == 0:
        return 0.0
    depth = _callback_step_input(depth, percent)
    if depth == 0:
        return 0.0
    step = _callback_step_input(step, percent)
    return float(unpack('!f', pack('!f', step / depth))[0])


def callback_pressure_authored_step(
    depth: float, normalized: float, *, percent: bool = False
) -> float | None:
    if normalized == 0:
        return 0.0
    if depth <= 0:
        return None
    scale = 100 if percent else 1
    estimate = normalized * _callback_step_input(depth, percent) * scale
    if not 0 < estimate <= 3.4028234663852886e38:
        return None
    word = unpack('!I', pack('!f', estimate))[0]
    for candidate in (word, word - 1, word + 1, word - 2, word + 2):
        if 0 < candidate < 0x7F800000:
            step = float(unpack('!f', pack('!I', candidate))[0])
            try:
                restored = callback_pressure_step(depth, step, percent=percent)
            except OverflowError:
                continue
            if restored == normalized:
                return step
    return None


def _callback_step_input(value: float, percent: bool) -> float:
    value = _binary32(value)
    return _binary32(value / 100) if percent else value


def _binary32(value: float) -> float:
    return unpack('!f', pack('!f', value))[0]


def callback_pressure_points(
    response: CallbackControlResponse,
    depth: float,
    ratio: tuple[int, int] | None,
    percent: bool,
) -> list[modulation.Point]:
    initial = response.initial or 0
    bounds = (min(0, initial, *response.points), max(1, initial, *response.points))
    amounts = [v * (depth / 100 if percent else depth) for v in bounds]
    if ratio is not None:
        base, scale = ratio
        amounts = [base ** (a / scale) for a in amounts]
    return [
        modulation.Point(input=x, amount=y)
        for x, y in zip(bounds, amounts, strict=True)
    ]


def callback_pressure_curve_index(response: CallbackControlResponse) -> int | None:
    group = response.key_pressure_group
    if group is None or not group.startswith('sfz-curve-'):
        return None
    index = group.removeprefix('sfz-curve-')
    if not index.isascii() or not index.isdecimal() or len(index) > 3:
        return None
    value = int(index)
    return value if 0 <= value <= 255 and str(value) == index else None


def export_controller_curve(
    curves: ExportControllerCurves, levels: tuple[float, ...]
) -> int | None:
    for index, value in curves.items():
        if value == levels:
            return index
    index = next((i for i in range(7, 256) if i not in curves), None)
    if index is not None:
        curves[index] = levels
    return index


def export_channel_pressure_curve(
    response: CallbackControlResponse, curves: ExportControllerCurves
) -> int | None:
    if response.key_pressure_group is not None or response.points != [0.0, 1.0]:
        return None
    initial = response.initial
    if initial is None:
        return 0
    if initial in (-1.0, 1.0):
        return 1 if initial < 0 else 2
    if initial == 0 or abs(initial) > 1e16:
        return None
    # Channel pressure ignores these knots once its smoother is running.
    return export_controller_curve(curves, (initial, *([1.0] * 127)))


def export_callback_cc_curve(
    response: CallbackControlResponse, curves: ExportControllerCurves
) -> int | None:
    if response.key_pressure_group is not None or response.initial is not None:
        return None
    for curve in range(7):
        if response.points in (
            callback_cc_curve(curve),
            [p.amount for p in controller_points(1, curve)],
        ):
            return curve
    levels = tuple(response.points)
    if len(levels) != 128 or any(abs(v) > 1e16 for v in levels):
        return None
    return export_controller_curve(curves, levels)


def pitch_wheel_trigger_maximum(high: int) -> float:
    """Return the last wheel position before sfizz's next 7-bit CC value."""
    return min(8191, ((high + 1) * 8191 - 1) // 127) / 8191


def stepped_bend_points(up: float, down: float, step: float) -> list[modulation.Point]:
    grid = Fraction(repr(step))
    return [
        *_stepped_bend_side(down, grid, negative=True),
        *_stepped_bend_side(up, grid, negative=False),
    ]


def stepped_bend_values(
    points: list[modulation.Point],
) -> tuple[float, float, float] | None:
    step = min((abs(p.amount) for p in points if p.amount), default=2.0)
    if not 1 < step <= 12000:
        return None
    grid = Fraction(repr(step))
    negative = [p for p in points if p.input < 0]
    positive = [p for p in points if p.input > 0]
    if not negative or not positive or len(negative) + len(positive) != len(points):
        return None
    down = _stepped_bend_depth(negative, grid, negative=True)
    up = _stepped_bend_depth(positive, grid, negative=False)
    return (up, down, step) if up is not None and down is not None else None


def _stepped_bend_side(
    depth: float, grid: Fraction, *, negative: bool
) -> list[modulation.Point]:
    depth_magnitude = abs(Fraction(repr(depth)))
    count = depth_magnitude // grid
    sign = -1 if depth < 0 else 1
    points = []
    if negative:
        points.append(modulation.Point(input=-1, amount=float(sign * count * grid)))
        for index in range(count, 0, -1):
            boundary = -Fraction(8191, 8192) * index * grid / depth_magnitude
            # A negative step holds at the threshold itself. Advance to the
            # next float only when the rounded boundary cannot represent >.
            rounded = float(boundary)
            if Fraction(rounded) <= boundary:
                rounded = nextafter(rounded, inf)
            points.append(
                modulation.Point(input=rounded, amount=float(sign * (index - 1) * grid))
            )
    else:
        for index in range(1, count + 1):
            boundary = index * grid / depth_magnitude
            rounded = float(boundary)
            if Fraction(rounded) < boundary:
                rounded = nextafter(rounded, inf)
            points.append(
                modulation.Point(input=rounded, amount=float(sign * index * grid))
            )
        if not points or points[-1].input < 1:
            points.append(modulation.Point(input=1, amount=float(sign * count * grid)))
    return points


def _stepped_bend_depth(
    points: list[modulation.Point], grid: Fraction, *, negative: bool
) -> float | None:
    if negative and len(points) > 1:
        magnitude = grid * Fraction(8191, 8192) / -Fraction(points[-1].input)
        sign = points[0].amount
    elif not negative and (first := next((p for p in points if p.amount), None)):
        magnitude = grid / Fraction(first.input)
        sign = first.amount
    else:
        return (
            0.0 if _stepped_bend_side(0.0, grid, negative=negative) == points else None
        )
    if magnitude > 12001:
        return None
    estimate = copysign(float(magnitude), sign)
    # Inverting the first transition can move the inferred depth by a few
    # floats. Rebuild the complete side to verify the recovered value.
    candidates = [estimate] + [
        nextafter(estimate, direction, steps=distance)
        for distance in range(1, 4)
        for direction in (-inf, inf)
    ]
    return next(
        (
            d
            for d in candidates
            if abs(d) <= 12000
            and _stepped_bend_side(d, grid, negative=negative) == points
        ),
        None,
    )


def _numbered_value(
    declaration: ParsedOpcode,
    low: int,
    high: int,
    unimplemented: list[UnimplementedFeature],
) -> float | None:
    value = float(declaration.value)
    if not isfinite(value):
        raise ValueError(f'{declaration.opcode} must be finite')
    if low <= value <= high:
        return value
    _add_unimplemented(
        unimplemented,
        declaration,
        f'{declaration.opcode} is outside the verified {low}-{high} range',
    )
    return None


def accepted_lfo(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    prefix: str,
    response: LfoResponse,
    depth_limit: float,
    control_triggered: bool,
    unimplemented: list[UnimplementedFeature],
    *,
    allow_zero_depth: bool = False,
    allow_zero_rate: bool = False,
) -> bool:
    invalid = False
    for suffix, low, high in [
        ('freq', 0, 20),
        ('depth', -depth_limit, depth_limit),
        ('delay', 0, 100),
        ('fade', 0, 100),
    ]:
        name = f'{prefix}_{suffix}'
        value = float(values.get(name, '0'))
        if not isfinite(value):
            raise ValueError(f'{name} must be finite')
        if not low <= value <= high:
            _add_unimplemented(
                unimplemented,
                declarations[name],
                f'{name} is outside the verified {low}-{high} range',
            )
            invalid = True
    if (
        invalid
        or not (allow_zero_depth or float(values.get(f'{prefix}_depth', '0')))
        or not (allow_zero_rate or float(values.get(f'{prefix}_freq', '0')))
    ):
        return False
    reason = None
    if control_triggered or values.get('trigger', 'attack') != 'attack':
        reason = 'SFZ LFO supports only ordinary note-on triggers in this profile'
    elif response == 'diagnose':
        choice = (
            'pitch_lfo_response' if prefix == 'pitchlfo' else 'amplitude_lfo_response'
        )
        reason = (
            f'SFZ LFO requires {choice}="sfizz_parabolic", "sfizz_waveforms" '
            'or "portable_seeded" '
            'to accept waveform, phase and depth conventions'
        )
    if reason is not None:
        if declaration := declarations.get(f'{prefix}_depth'):
            _add_unimplemented(unimplemented, declaration, reason)
        return False
    return True


def waveform_lfo(
    values: dict[str, str],
    prefix: str,
    output_rate: float,
    wave: int,
    *,
    literal_parabolic: bool = False,
) -> envelfo.LFO | envelfo.Patch:
    if wave == 1:
        if literal_parabolic:
            return envelfo.LFO(
                shape='parabolic',
                rate=Fraction(values.get(f'{prefix}_freq', '0')),
                phase=Fraction(values.get(f'{prefix}_phase', '0')) % 1,
            )
        return parabolic_lfo(values, prefix, output_rate)
    rate = Fraction(values.get(f'{prefix}_freq', '0'))
    delay = Fraction(
        ceil(Fraction(values.get(f'{prefix}_delay', '0')) * output_rate)
    ) / Fraction(output_rate)
    fade = Fraction(values.get(f'{prefix}_fade', '0'))
    if wave == 12:
        half_cycle = 1 / (2 * rate)
        fade_left = max(Fraction(0), fade - half_cycle)
        start_level = float(half_cycle / fade) if fade_left else 1.0
        # Phase zero first recurs after one half-cycle. The activation envelope
        # hides SampleHold's initial draw and then picks up the authored fade.
        return envelfo.Patch(
            envelfos={
                'oscillator': envelfo.LFO(
                    rate=2 * rate,
                    markers=[envelfo.Marker(name='draw', position=0)],
                ),
                'held': envelfo.SampleHold(),
                'activation': envelfo.Envelope(
                    initial=0,
                    segments=[
                        segments.Segment(duration=delay + half_cycle, to=0),
                        segments.Segment(duration=0, to=start_level),
                        segments.Segment(duration=fade_left, to=1),
                    ],
                ),
                'signal': envelfo.Product(inputs=['held', 'activation']),
            },
            outputs={'signal': 'signal'},
            events=[
                envelfo.PatchEventConnection(
                    source='oscillator.draw',
                    target='held',
                    action='sample',
                    delay=delay,
                )
            ],
        )
    pulse = wave in PULSE_WIDTHS
    phase = Fraction(values.get(f'{prefix}_phase', '0')) - rate * delay
    if wave == 0:
        phase += Fraction(1, 4)
    oscillator = envelfo.LFO(
        shape='square' if pulse else 'triangle',
        rate=rate,
        phase=phase % 1,
        duty_cycle=PULSE_WIDTHS[wave] if pulse else TRIANGLE_WIDTHS[wave],
        center=0.5 if pulse else 0,
        depth=0.5 if pulse else 1,
    )
    if not delay and not fade:
        return oscillator
    # Gate the signal before the nonlinear route, not its mapped contribution.
    # The phase offset makes the first audible cycle start after the delay.
    return envelfo.Patch(
        envelfos={
            'oscillator': oscillator,
            'activation': _activation(delay, fade),
            'signal': envelfo.Product(inputs=['oscillator', 'activation']),
        },
        outputs={'signal': 'signal'},
    )


def parabolic_lfo(
    values: dict[str, str], prefix: str, output_rate: float
) -> envelfo.Patch:
    """Compose sfizz's v1 sine approximation, u * (2 - abs(u))."""
    rate = Fraction(values[f'{prefix}_freq'])
    delay = Fraction(
        ceil(Fraction(values.get(f'{prefix}_delay', '0')) * output_rate)
    ) / Fraction(output_rate)
    triangle = waveform_lfo(values, prefix, output_rate, 0)
    phase = Fraction(values.get(f'{prefix}_phase', '0')) - rate * delay
    bodies = (
        triangle.model_dump()['envelfos']
        if isinstance(triangle, envelfo.Patch)
        else {'oscillator': triangle}
    )
    triangle_output = 'signal' if isinstance(triangle, envelfo.Patch) else 'oscillator'
    return envelfo.Patch(
        envelfos=bodies | _parabolic_nodes(rate, phase, triangle_output),
        outputs={'signal': 'parabolic'},
    )


def subwave_lfo(
    values: dict[str, str],
    prefix: str,
    output_rate: float,
    waves: list[int],
    step_levels: list[float] | None = None,
) -> envelfo.Patch:
    frequency = Fraction(values[f'{prefix}_freq'])
    phase = Fraction(values.get(f'{prefix}_phase', '0'))
    delay = Fraction(
        ceil(Fraction(values.get(f'{prefix}_delay', '0')) * output_rate)
    ) / Fraction(output_rate)
    fade = Fraction(values.get(f'{prefix}_fade', '0'))
    bodies: dict[
        str,
        envelfo.LFO
        | envelfo.Envelope
        | envelfo.SampleHold
        | envelfo.Sum
        | envelfo.Product
        | envelfo.Affine,
    ] = {}
    events: list[envelfo.PatchEventConnection] = []
    subwaves: list[str] = []
    for index, wave in enumerate(waves, 1):
        suffix = str(index) if index > 1 else ''
        rate = frequency * Fraction(values.get(f'{prefix}_ratio{suffix}', '1'))
        start_phase = phase - rate * delay
        output = f'oscillator-{index}'
        steps = step_levels if index == 1 else None
        if steps is not None:
            bodies[output] = _step_envelope(steps, rate, phase % 1, delay)
        elif wave == 12:
            held, ready = f'held-{index}', f'hold-ready-{index}'
            clock, gate, connections = _seeded_subwave(
                output, held, rate, phase % 1, delay, output_rate
            )
            bodies.update({output: clock, held: envelfo.SampleHold()})
            if gate is None:
                ready = output
            else:
                bodies[ready] = gate
            events.extend(connections)
            output = f'hold-signal-{index}'
            bodies[output] = envelfo.Product(inputs=[held, ready])
        else:
            oscillator = waveform_lfo(
                {'sub_freq': str(rate), 'sub_phase': str(start_phase)},
                'sub',
                output_rate,
                0 if wave == 1 else wave,
            )
            assert isinstance(oscillator, envelfo.LFO)
            bodies[output] = oscillator
            if wave == 1:
                bodies.update(_parabolic_nodes(rate, start_phase, output, f'-{index}'))
                output = f'parabolic-{index}'
        name = f'sub-{index}'
        bodies[name] = envelfo.Affine(
            input=output,
            scale=0
            if steps == []
            else float(values.get(f'{prefix}_scale{suffix}', '1')),
            offset=0
            if steps == []
            else float(values.get(f'{prefix}_offset{suffix}', '0')),
        )
        subwaves.append(name)
    output = subwaves[0]
    if len(subwaves) > 1:
        bodies['mix'] = envelfo.Sum(inputs=subwaves)
        output = 'mix'
    if delay or fade:
        bodies['activation'] = _activation(delay, fade)
        bodies['signal'] = envelfo.Product(inputs=[output, 'activation'])
        output = 'signal'
    return envelfo.Patch(envelfos=bodies, outputs={'signal': output}, events=events)


def _seeded_subwave(
    clock_name: str,
    held: str,
    rate: Fraction,
    phase: Fraction,
    delay: Fraction,
    output_rate: float,
) -> tuple[envelfo.LFO, envelfo.Envelope | None, list[envelfo.PatchEventConnection]]:
    start_phase = (phase - rate * delay) % 1
    half_turn = Fraction(1, 2)
    if not rate:
        return (
            envelfo.LFO(
                rate=rate,
                phase=phase,
                center=float(phase > half_turn),
                depth=0,
                delay=delay + 1 / Fraction(output_rate),
            ),
            None,
            [],
        )
    markers = [
        envelfo.Marker(name='cycle', position=0),
        envelfo.Marker(name='half', position=half_turn),
    ]
    clock = envelfo.LFO(rate=rate, phase=start_phase, markers=markers)
    # Skip crossings at or before activation without queuing delayed events.
    connections = [
        envelfo.PatchEventConnection(
            source=f'{clock_name}.{m.name}',
            target=held,
            action='sample',
            offset=(
                floor(start_phase + rate * delay - m.position)
                - floor(start_phase - m.position)
            ),
        )
        for m in markers
    ]
    if phase >= half_turn:
        # The initial seeded draw becomes audible after the first sample.
        ready = delay + 1 / Fraction(output_rate)
    else:
        ready = delay + (half_turn - phase) / rate
    return clock, _activation(ready, Fraction(0)), connections


def _step_envelope(
    levels: list[float], rate: Fraction, phase: Fraction, delay: Fraction
) -> envelfo.Envelope:
    step_index = int(phase * len(levels))
    if not levels or not rate:
        level = levels[step_index] if levels else 0.0
        return envelfo.Envelope(
            initial=level,
            polarity='bipolar',
            segments=[segments.Segment(duration=0, to=level)],
        )
    step = 1 / (len(levels) * rate)
    prefix = [segments.Segment(duration=delay, to=0)] if delay else []
    if phase:
        for index in range(step_index, len(levels)):
            level = levels[index]
            hold = (
                (index + 1 - phase * len(levels)) * step
                if index == step_index
                else step
            )
            prefix.extend(
                [
                    segments.Segment(duration=0, to=level),
                    segments.Segment(duration=hold, to=level),
                ]
            )
    loop: list[segments.Segment] = []
    for level in levels:
        loop.extend(
            [
                segments.Segment(duration=0, to=level),
                segments.Segment(duration=step, to=level),
            ]
        )
    if prefix:
        elapsed = delay + ((1 - phase) / rate if phase else 0)
        return envelfo.Envelope(
            initial=0,
            polarity='bipolar',
            playback='loop',
            segments=prefix + loop,
            markers=[
                envelfo.Marker(
                    name='step-start', position=elapsed / (elapsed + 1 / rate)
                ),
                envelfo.Marker(name='step-end', position=1),
            ],
            loop_start='step-start',
            loop_end='step-end',
        )
    return envelfo.Envelope(
        initial=0, polarity='bipolar', playback='loop', segments=loop
    )


def subwave_extent(body: envelfo.Patch) -> float:
    # Every waveform, including the correlated parabolic product, is within
    # [-1, 1] before scaling. Keep route bounds tighter than patch validation.
    return max(
        1.0,
        sum(
            abs(b.offset) + b.scale
            for n, b in body.envelfos.items()
            if n.startswith('sub-') and isinstance(b, envelfo.Affine)
        ),
    )


def numbered_source_extent(body: envelfo.LFO | envelfo.Patch) -> float:
    if isinstance(body, envelfo.LFO):
        return 1.0
    low, high = body.signal_ranges[body.outputs['signal']]
    return max(1.0, -low, high)


def signed_numbered_amplitude(body: envelfo.LFO | envelfo.Patch) -> bool:
    return isinstance(body, envelfo.Patch) or (
        (
            body.shape == envelfo.Waveform.parabolic
            or body.shape == envelfo.Waveform.triangle
            and body.duty_cycle in TRIANGLE_WIDTHS.values()
        )
        and body.center == 0
        and body.depth == 1
        and not (body.delay or body.fade_in)
    )


def numbered_signal_minimum(body: envelfo.LFO | envelfo.Patch) -> float:
    if isinstance(body, envelfo.LFO):
        return _lfo_minimum(body)
    subwaves = [
        (n.removeprefix('sub-'), b)
        for n, b in body.envelfos.items()
        if n.startswith('sub-') and isinstance(b, envelfo.Affine)
    ]
    if not subwaves:
        clock = body.envelfos.get('oscillator')
        if not isinstance(clock, envelfo.LFO):
            return -1
        minimum = _lfo_minimum(clock)
        if 'parabolic' in body.envelfos:
            minimum *= 2 - abs(minimum)
    else:
        minimum = 0.0
        for index, affine in subwaves:
            clock = body.envelfos.get(f'oscillator-{index}')
            lower = -1.0
            if isinstance(clock, envelfo.LFO):
                if affine.input == f'hold-signal-{index}':
                    lower = -1.0 if clock.rate else -clock.center
                else:
                    lower = _lfo_minimum(clock)
                    if affine.input == f'parabolic-{index}':
                        lower *= 2 - abs(lower)
            elif isinstance(clock, envelfo.Envelope):
                lower = min(
                    float(s.to)
                    for s in clock.segments
                    if isinstance(s, segments.Segment)
                )
            minimum += affine.offset + affine.scale * lower
    return min(0.0, minimum) if 'activation' in body.envelfos else minimum


def _lfo_minimum(body: envelfo.LFO) -> float:
    if body.rate == 0:
        return body.center + body.depth * oscillator.shape_value(
            body.shape, body.phase, body.duty_cycle
        )
    return body.center - body.depth


def _parabolic_nodes(
    rate: Fraction, phase: Fraction, triangle: str, suffix: str = ''
) -> dict[str, envelfo.LFO | envelfo.Affine | envelfo.Product]:
    double = f'double{suffix}'
    factor = f'factor{suffix}'
    return {
        double: envelfo.LFO(shape='triangle', rate=2 * rate, phase=(2 * phase) % 1),
        factor: envelfo.Affine(input=double, scale=-0.5, offset=1.5),
        f'parabolic{suffix}': envelfo.Product(inputs=[triangle, factor]),
    }


def _activation(delay: Fraction, fade: Fraction) -> envelfo.Envelope:
    return envelfo.Envelope(
        initial=0,
        segments=[
            segments.Segment(duration=delay, to=0),
            segments.Segment(duration=fade, to=1),
        ],
    )


def lfo_values(
    body: envelfo.EnveLFO,
    prefix: str,
    output_rate: float,
    *,
    extent: float,
    allow_zero_rate: bool = False,
) -> dict[str, str] | None:
    if (
        prefix.startswith('lfo')
        and isinstance(body, envelfo.Patch)
        and 'sub-1' in body.envelfos
    ):
        return _subwave_values(body, prefix, output_rate)
    oscillator = (
        body.envelfos.get('oscillator') if isinstance(body, envelfo.Patch) else body
    )
    if not isinstance(oscillator, envelfo.LFO) or not isinstance(
        oscillator.rate, Fraction
    ):
        return None
    rate = oscillator.rate
    seeded = isinstance(body, envelfo.Patch) and isinstance(
        body.envelfos.get('held'), envelfo.SampleHold
    )
    if seeded:
        rate /= 2
    numbered = prefix.startswith('lfo')
    if (numbered and not 0 <= rate <= 100) or (
        not numbered and (not 0 <= rate <= 20 or not rate and not allow_zero_rate)
    ):
        return None
    frequency = _decimal(rate)
    if frequency is None:
        return None
    values = {f'{prefix}_freq': frequency}
    delay = Fraction(0)
    if isinstance(body, envelfo.Patch) and 'activation' in body.envelfos:
        activation = body.envelfos['activation']
        if not isinstance(activation, envelfo.Envelope) or len(activation.segments) != (
            3 if seeded else 2
        ):
            return None
        first, second = activation.segments[0], activation.segments[-1]
        if not isinstance(first, segments.Segment) or not isinstance(
            second, segments.Segment
        ):
            return None
        delay, fade = first.duration, second.duration
        if seeded:
            half_cycle = 1 / (2 * rate)
            delay -= half_cycle
            fade = fade + half_cycle if fade else Fraction(0)
        timing = _lfo_timing(prefix, output_rate, delay, fade, 30 if numbered else 100)
        if timing is None:
            return None
        values.update(timing)
    literal_parabolic = numbered and oscillator.shape == envelfo.Waveform.parabolic
    waves = (
        (12,)
        if seeded
        else (1,)
        if literal_parabolic or extent != 1
        else (*TRIANGLE_WIDTHS, *PULSE_WIDTHS)
    )
    for wave in waves:
        candidate = values.copy()
        if numbered:
            phase = (
                oscillator.phase
                + rate * delay
                - (
                    Fraction(1, 4)
                    if wave == 0 or wave == 1 and not literal_parabolic
                    else 0
                )
            ) % 1
            if (phase_text := _decimal(phase)) is None:
                continue
            if phase:
                candidate[f'{prefix}_phase'] = phase_text
        if (
            waveform_lfo(
                candidate,
                prefix,
                output_rate,
                wave,
                literal_parabolic=literal_parabolic,
            )
            == body
        ):
            if wave != (0 if numbered else 1):
                candidate[f'{prefix}_wave'] = str(wave)
            return candidate
    return None


def _subwave_values(
    body: envelfo.Patch, prefix: str, output_rate: float
) -> dict[str, str] | None:
    # Only the effective rates are stored. A base of 100 Hz represents every
    # supported rate with a decimal ratio in [0, 100].
    values = {f'{prefix}_freq': '100'}
    delay = Fraction(0)
    if (activation := body.envelfos.get('activation')) is not None:
        if (
            not isinstance(activation, envelfo.Envelope)
            or len(activation.segments) != 2
        ):
            return None
        first, second = activation.segments
        if not isinstance(first, segments.Segment) or not isinstance(
            second, segments.Segment
        ):
            return None
        delay = first.duration
        timing = _lfo_timing(prefix, output_rate, delay, second.duration, 30)
        if timing is None:
            return None
        values.update(timing)
    waves: list[int] = []
    step_levels = None
    for index in range(1, 9):
        subwave = body.envelfos.get(f'sub-{index}')
        oscillator = body.envelfos.get(f'oscillator-{index}')
        if subwave is None:
            break
        if not isinstance(subwave, envelfo.Affine):
            return None
        if not -1 <= subwave.offset <= 1 or not 0 <= subwave.scale <= 1:
            return None
        suffix = str(index) if index > 1 else ''
        wave = 0
        if isinstance(oscillator, envelfo.Envelope) and index == 1:
            decoded = _step_values(oscillator, delay)
            if decoded is None:
                return None
            rate, phase, step_levels = decoded
            values[f'{prefix}_steps'] = str(len(step_levels))
            for i, level in enumerate(step_levels, 1):
                if level:
                    decimal = _decimal(Fraction(repr(level)) * 100)
                    assert decimal is not None
                    values[f'{prefix}_step{i}'] = decimal
        elif isinstance(oscillator, envelfo.LFO):
            rate = oscillator.rate
            if not isinstance(rate, Fraction):
                return None
            widths = PULSE_WIDTHS if oscillator.shape == 'square' else TRIANGLE_WIDTHS
            selected = next(
                (w for w, d in widths.items() if d == oscillator.duty_cycle), None
            )
            if subwave.input == f'hold-signal-{index}':
                wave = 12
            else:
                if selected is None:
                    return None
                wave = (
                    1
                    if selected == 0 and subwave.input == f'parabolic-{index}'
                    else selected
                )
            phase = (
                oscillator.phase
                + rate * delay
                - (Fraction(1, 4) if wave in (0, 1) else 0)
            ) % 1
            values[f'{prefix}_wave{suffix}'] = str(wave)
        else:
            return None
        if not 0 <= rate <= 10000:
            return None
        ratio = _decimal(rate / 100)
        if ratio is None:
            return None
        if phase is not None:
            phase_text = _decimal(phase)
            if (
                phase_text is None
                or values.setdefault(f'{prefix}_phase', phase_text) != phase_text
            ):
                return None
        values[f'{prefix}_ratio{suffix}'] = ratio
        if subwave.scale != 1:
            values[f'{prefix}_scale{suffix}'] = repr(subwave.scale)
        if subwave.offset:
            values[f'{prefix}_offset{suffix}'] = repr(subwave.offset)
        waves.append(wave)
    return (
        values
        if waves
        and subwave_lfo(values, prefix, output_rate, waves, step_levels) == body
        else None
    )


def _step_values(
    body: envelfo.Envelope, delay: Fraction
) -> tuple[Fraction, Fraction | None, list[float]] | None:
    if body.playback == 'once' and isinstance(body.initial, float):
        return Fraction(0), None, [body.initial]
    holds = [s for s in body.segments if isinstance(s, segments.Segment) and s.duration]
    length = sum((s.duration for s in holds), Fraction(0))
    start = next(
        (m.position for m in body.markers if m.name == 'step-start'), Fraction(0)
    )
    prefix = start * length
    cycle = length - prefix
    if cycle <= 0 or prefix < delay:
        return None
    elapsed = Fraction(0)
    loop: list[segments.Segment] = []
    for hold in holds:
        if elapsed >= prefix:
            loop.append(hold)
        elapsed += hold.duration
    if not 1 <= len(loop) <= 128:
        return None
    rate = 1 / cycle
    return rate, (-(prefix - delay) * rate) % 1, [float(s.to) for s in loop]


def _lfo_timing(
    prefix: str, output_rate: float, delay: Fraction, fade: Fraction, limit: int
) -> dict[str, str] | None:
    if not 0 <= delay <= limit + 1 / output_rate or not 0 <= float(fade) <= limit:
        return None
    fade_text = _decimal(fade)
    if fade_text is None:
        return None
    # Any duration rounding up to the same frame rebuilds the same patch.
    delay_value = min(float(limit), float(delay) - 0.5 / output_rate) if delay else 0.0
    if not 0 <= delay_value <= limit:
        return None
    return {f'{prefix}_delay': repr(delay_value), f'{prefix}_fade': fade_text}


def _decimal(value: Fraction) -> str | None:
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        return None
    digits = max(twos, fives)
    scaled = value.numerator * 2 ** (digits - twos) * 5 ** (digits - fives)
    return f'{scaled}e-{digits}' if digits else str(scaled)


PULSE_WIDTHS = {
    2: Fraction(3, 4),
    3: Fraction(1, 2),
    4: Fraction(1, 4),
    5: Fraction(1, 8),
}
TRIANGLE_WIDTHS = {0: Fraction(1, 2), 6: Fraction(1), 7: Fraction(0)}

EQ_FIELDS = {
    'freq': ('frequency_hz', modulation.Unit.hz, 20000, 'Hz'),
    'gain': ('gain_db', modulation.Unit.db, 96, 'dB'),
    'bw': ('bandwidth_octaves', modulation.Unit.ratio, 4, 'octaves'),
}

CONTROLLER_DEPTHS = {
    'pitch': (-12000, 12000, 'cents', 120000),
    'oscillator_detune': (-12000, 12000, 'cents', 120000),
    'oscillator_mod_depth': (0, 10000, 'percent', 10000),
    'pan': (-200, 200, 'percent', 200),
    'position': (-200, 200, 'percent', 200),
    'width': (-200, 200, 'percent', 200),
    'volume': (-144, 48, 'dB', 6000),
    'amplitude': (-10000, 10000, 'percent', 10000),
    'cutoff': (-12000, 12000, 'cents', 1_000_000),
    'cutoff2': (-12000, 12000, 'cents', 1_000_000),
    'resonance': (0, 96, 'dB', 6000),
    'resonance2': (0, 96, 'dB', 6000),
}
CONTROLLER_RATIOS = {
    'volume': (10, 20),
    'cutoff': (2, 1200),
    'cutoff2': (2, 1200),
    'resonance': (10, 20),
    'resonance2': (10, 20),
}
