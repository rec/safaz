"""Fixed linear stages for numbered SFZ EQ envelopes."""

from fractions import Fraction
from typing import Literal

from ufor import envelfo, modulation, segments
from ufor.control import Polarity
from ufor.samples import enums, processing
from ufor.samples.instrument import SampleSlot

from .model import ParsedOpcode, UnimplementedFeature
from .modulators import EQ_FIELDS, _decimal
from .parser import _add_unimplemented
from .registry import FLEX_ENVELOPE, FLEX_EQ_FIELDS, NUMBERED_EQ_FIELDS

FlexEnvelopeResponse = Literal['diagnose', 'portable_linear']


def flex_eq_envelopes(
    declarations: list[ParsedOpcode],
    response: FlexEnvelopeResponse,
    ordinary_attack: bool,
    unimplemented: list[UnimplementedFeature],
) -> tuple[dict[str, envelfo.Envelope], list[tuple[ParsedOpcode, modulation.Route]]]:
    groups: dict[int, dict[str, ParsedOpcode]] = {}
    for declaration in declarations:
        if match := FLEX_ENVELOPE.fullmatch(declaration.opcode):
            groups.setdefault(int(match[1]), {})[match[2]] = declaration
    bodies: dict[str, envelfo.Envelope] = {}
    routes: list[tuple[ParsedOpcode, modulation.Route]] = []
    for number, group in sorted(groups.items()):
        reason = None
        if not group.keys() & NUMBERED_EQ_FIELDS.keys():
            reason = 'SFZ flexible envelope requires a supported EQ destination'
        elif response == 'diagnose':
            reason = 'Choose flex_envelope_response="portable_linear" for SFZ envelopes'
        elif not ordinary_attack:
            reason = 'SFZ flexible envelope requires an ordinary note-on trigger'
        elif not 1 <= number <= 4:
            reason = 'SFZ flexible envelope index must be 1 through 4'
        elif (body := _linear_envelope({n: d.value for n, d in group.items()})) is None:
            reason = 'SFZ flexible envelope requires fixed linear stages ending at zero'
        if reason is not None:
            for declaration in group.values():
                _add_unimplemented(unimplemented, declaration, reason)
            continue
        assert body is not None
        source = f'flex-envelope-{number}'
        minimum = -1 if body.polarity == Polarity.bipolar else 0
        for option, (index, field) in NUMBERED_EQ_FIELDS.items():
            if (declaration := group.get(option)) is None:
                continue
            depth = float(declaration.value)
            parameter, unit, limit, _ = EQ_FIELDS[field]
            if not -limit <= depth <= limit:
                _add_unimplemented(
                    unimplemented, declaration, 'SFZ EQ envelope depth is out of range'
                )
                continue
            if not depth:
                continue
            bodies[source] = body
            routes.append(
                (
                    declaration,
                    modulation.Route(
                        name=f'{source}-{option}',
                        source=source,
                        target=modulation.Target(
                            name=f'eq-sfz-eq-{index}', parameter=parameter
                        ),
                        operation=modulation.Operation.add,
                        unit=unit,
                        points=[
                            modulation.Point(input=minimum, amount=depth * minimum),
                            modulation.Point(input=1, amount=depth),
                        ],
                    ),
                )
            )
    return bodies, routes


def flex_eq_export(
    slot: SampleSlot, route: modulation.Route, destination: str
) -> tuple[dict[str, str], str] | None:
    index = route.source.removeprefix('flex-envelope-')
    if index not in ('1', '2', '3', '4'):
        return None
    binding = processing.GeneratorBinding(
        name=route.source,
        reference=route.source,
        release_timing=processing.ReleaseTiming.voice,
    )
    body = slot.envelfos.get(binding.reference)
    _, unit, limit, _ = EQ_FIELDS[destination[3:]]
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
        or route.operation != modulation.Operation.add
        or route.interpolation != modulation.Interpolation.linear
        or route.unit != unit
        or len(route.points) != 2
    ):
        return None
    minimum = -1 if body.polarity == Polarity.bipolar else 0
    if (
        modulation.Source(name=route.source, scope='voice', minimum=minimum, maximum=1)
        not in slot.modulation.sources
    ):
        return None
    start, end = route.points
    if (
        (start.input, end.input) != (minimum, 1)
        or start.amount != minimum * end.amount
        or not 0 < abs(end.amount) <= limit
        or not body.release
        or len(body.segments) + len(body.release) > 8
    ):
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
    canonical = {n.removeprefix(f'{prefix}_'): v for n, v in values.items()}
    if _linear_envelope(canonical) != body:
        return None
    values[f'{prefix}_{destination}'] = repr(end.amount)
    return values, binding.reference


def _linear_envelope(values: dict[str, str]) -> envelfo.Envelope | None:
    if values.keys() - FLEX_EQ_FIELDS or values.get('dynamic', '0') != '0':
        return None
    if any(float(v) != 0 for n, v in values.items() if n.startswith('shape')):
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
        if not (0 <= duration <= 100 and -1 <= level <= 1):
            return None
        if point == sustain and not duration:
            return None
        levels.append(level)
        stages.append(segments.Segment(duration=duration, to=level))
    if levels[-1]:
        return None
    return envelfo.Envelope(
        segments=stages[: sustain + 1],
        release=stages[sustain + 1 :],
        polarity=Polarity.bipolar if min(levels) < 0 else Polarity.unipolar,
    )
