"""Convert the bounded sfizz static FX1 routing profile."""

from math import isclose

from ufor import audio_effects
from ufor.samples.instrument import (
    EffectBus,
    EffectSend,
    GeneratedSampleSlot,
    SampleInstrumentScore,
    SampleSlot,
)
from ufor.samples.processing import ChannelRoute
from ufor.streams import AudioType

from .model import (
    InstrumentLocation,
    Opcode,
    ParsedEffect,
    ParsedRegion,
    SfzEffectRouting,
    SfzLocation,
    UnimplementedFeature,
)
from .spatial import valid_stereo_pairs


def import_effects[Slot: SampleSlot | GeneratedSampleSlot](
    owner: str,
    outputs: list[str],
    sections: list[ParsedEffect],
    slots: list[Slot],
    regions: list[ParsedRegion],
    issues: list[UnimplementedFeature],
) -> tuple[list[EffectBus], list[SfzEffectRouting]]:
    pairs: dict[int, list[ParsedEffect]] = {}
    for section in sections:
        values = {o.opcode: o.value for o in section.opcodes}
        output = values.get('output', '0')
        if '_' in output:
            return [], []
        try:
            pair = int(output)
        except ValueError:
            return [], []
        if pair < 0:
            return [], []
        pairs.setdefault(pair, []).append(section)

    handled: set[tuple[int, int]] = set()
    unhandled_sends: set[tuple[int, int]] = set()
    buses: dict[int, EffectBus] = {}
    direct_gains: dict[int, float] = {}
    splits = []
    for pair, declarations in pairs.items():
        if len(declarations) != 1 or pair >= len(outputs) // 2:
            continue
        section = declarations[0]
        values = {o.opcode: o.value for o in section.opcodes}
        if (
            values.keys() - _SECTION_FIELDS
            or values.get('bus') != 'fx1'
            or values.get('type') not in (None, 'gain')
            or ('gain' in values and 'type' not in values)
        ):
            continue
        direct = _bounded(values.get('directtomain', '100'), 0, 100)
        main = _bounded(values.get('fx1tomain', '0'), 0, 100)
        mix = _bounded(values.get('fx1tomix', '0'), 0, 100)
        gain_db = _bounded(values.get('gain', '0'), -144, 48)
        if direct is None or main is None or mix is None or gain_db is None:
            continue
        bus_name = f'sfz-output-{pair}-fx1'
        channels = outputs[2 * pair : 2 * pair + 2]
        split = SfzEffectRouting(bus=bus_name, main=main / 100, mix=mix / 100)
        buses[pair] = EffectBus(
            name=bus_name,
            input_channels=channels,
            graph=_gain_graph(owner, gain_db),
            returns=[
                ChannelRoute(input=i, output=o, gain=split.main + split.mix)
                for i, o in zip(('left', 'right'), channels, strict=True)
            ],
        )
        direct_gains[pair] = direct / 100
        splits.append(split)
        handled.add((section.line, section.column))
        handled.update((o.line, o.column) for o in section.opcodes)

    for index, (slot, region) in enumerate(zip(slots, regions, strict=True)):
        pair = _routed_pair(slot, outputs)
        if pair not in buses:
            unhandled_sends.update((o.line, o.column) for o in region.effect_sends)
            continue
        assert pair is not None
        bus = buses[pair]
        changes: dict[str, object] = {'direct_gain': direct_gains[pair]}
        if region.effect_sends:
            declaration = region.effect_sends[-1]
            amount = _bounded(declaration.value, 0, 100)
            if amount is None:
                unhandled_sends.add((declaration.line, declaration.column))
            else:
                changes['sends'] = [EffectSend(bus=bus.name, gain=amount / 100)]
                handled.update((o.line, o.column) for o in region.effect_sends)
        slots[index] = slot.model_copy(update=changes)

    handled.difference_update(unhandled_sends)
    issues[:] = [
        issue
        for issue in issues
        if not isinstance(issue.location, SfzLocation)
        or (issue.location.expanded_line or issue.location.line, issue.location.column)
        not in handled
    ]
    return list(buses.values()), splits


def export_effects(
    score: SampleInstrumentScore,
    routing: list[SfzEffectRouting],
    enabled: bool,
    issues: list[UnimplementedFeature],
) -> tuple[list[list[str]], dict[str, Opcode]]:
    if not (score.body.effect_buses or routing) and all(
        s.direct_gain == 1.0 and not s.sends for s in score.body.slots
    ):
        return [], {}
    outputs = next(
        p.stream.channels for p in score.outputs if isinstance(p.stream, AudioType)
    )
    bus_names = {b.name for b in score.body.effect_buses}
    for index, split in enumerate(routing):
        if split.bus not in bus_names:
            _issue(
                issues,
                f'effect_routing[{index}]',
                'The SFZ return split names an unknown effect bus',
            )
    slot_pairs = [_routed_pair(s, outputs) for s in score.body.slots]
    dry: dict[int, set[float]] = {}
    for slot, pair in zip(score.body.slots, slot_pairs, strict=True):
        if pair is not None:
            dry.setdefault(pair, set()).add(slot.direct_gain)
    bus_pairs = [_bus_pair(b, outputs) for b in score.body.effect_buses]
    sections: list[list[str]] = []
    bus_for_pair: dict[int, str] = {}
    for index, (bus, pair) in enumerate(
        zip(score.body.effect_buses, bus_pairs, strict=True)
    ):
        if not enabled:
            _issue(
                issues,
                f'body.effect_buses[{index}]',
                'SFZ effects require output_response="sfizz_static_buses"',
            )
            continue
        gain = _static_gain(bus.graph)
        wet = _return_gain(bus)
        matching = [r for r in routing if r.bus == bus.name]
        pair_gains = dry.get(pair, {1.0}) if pair is not None else set()
        direct = next(iter(pair_gains)) if len(pair_gains) == 1 else None
        if (
            not valid_stereo_pairs(outputs)
            or pair is None
            or bus_pairs.count(pair) != 1
            or gain is None
            or wet is None
            or direct is None
            or not 0 <= direct <= 1
        ):
            _issue(
                issues,
                f'body.effect_buses[{index}]',
                'SFZ requires one static FX1 bus per pair with a common direct gain',
            )
            continue
        if len(matching) > 1 or (
            matching
            and not isclose(
                matching[0].main + matching[0].mix, wet, rel_tol=0, abs_tol=1e-14
            )
        ):
            _issue(
                issues,
                f'body.effect_buses[{index}].returns',
                'SFZ Main and Mix intent must match the portable return gain',
            )
            continue
        main = matching[0].main if matching else min(wet, 1.0)
        mix = matching[0].mix if matching else wet - main
        section = [
            '<effect>',
            f'output={pair}',
            'bus=fx1',
            f'directtomain={_percent(direct)}',
            f'fx1tomain={_percent(main)}',
            f'fx1tomix={_percent(mix)}',
        ]
        if gain:
            section.extend(['type=gain', f'gain={gain:.15g}'])
        sections.append(section)
        bus_for_pair[pair] = bus.name

    sends: dict[str, Opcode] = {}
    for index, (slot, pair) in enumerate(
        zip(score.body.slots, slot_pairs, strict=True)
    ):
        bus = bus_for_pair.get(pair) if pair is not None else None
        if slot.direct_gain != 1.0 and bus is None:
            _issue(
                issues,
                f'body.slots[{index}].direct_gain',
                'SFZ direct gain requires the same value on every slot '
                'of an exported effect pair',
            )
        if slot.sends:
            if (
                len(slot.sends) == 1
                and slot.sends[0].bus == bus
                and slot.sends[0].gain <= 1
            ):
                sends[slot.name] = Opcode(
                    name='effect1', value=_percent(slot.sends[0].gain)
                )
            else:
                _issue(
                    issues,
                    f'body.slots[{index}].sends',
                    'SFZ supports a static FX1 send to the slot output pair',
                )
    return sections, sends


def _gain_graph(owner: str, gain_db: float) -> audio_effects.EffectGraph:
    return audio_effects.EffectGraph(
        scope=audio_effects.AttachmentScope.instrument,
        owner=owner,
        inputs=[
            audio_effects.GraphInput(
                name='send',
                channels=['left', 'right'],
                source=audio_effects.MainStream(),
            )
        ],
        processors=[audio_effects.Gain(name='gain', gain_db=gain_db)],
        connections=[
            audio_effects.Connection(
                processor='gain',
                port='input',
                source=audio_effects.InputSource(input='send'),
            )
        ],
        output=audio_effects.ProcessorSource(processor='gain'),
        maximum_block_frames=512,
    )


def _routed_pair(
    slot: SampleSlot | GeneratedSampleSlot, outputs: list[str]
) -> int | None:
    pairs = {outputs.index(r.output) // 2 for r in slot.channels}
    return pairs.pop() if len(pairs) == 1 else None


def _bus_pair(bus: EffectBus, outputs: list[str]) -> int | None:
    return next(
        (
            i // 2
            for i in range(0, len(outputs), 2)
            if outputs[i : i + 2] == bus.input_channels
        ),
        None,
    )


def _return_gain(bus: EffectBus) -> float | None:
    routes = {(r.input, r.output): r.gain for r in bus.returns}
    pairs = zip(bus.graph.output_channels(), bus.input_channels, strict=True)
    if len(routes) != 2:
        return None
    gains = [routes.get(p) for p in pairs]
    first, second = gains
    if first is not None and first == second and 0 <= first <= 2:
        return first
    return None


def _static_gain(graph: audio_effects.EffectGraph) -> float | None:
    if (
        len(graph.processors) != 1
        or graph.modulation.parameters
        or graph.modulation.routes
        or graph.bindings
    ):
        return None
    processor = graph.processors[0]
    if (
        isinstance(processor, audio_effects.Gain)
        and processor.mix == 1
        and -144 <= processor.gain_db <= 48
    ):
        return processor.gain_db
    return None


def _bounded(text: str, low: float, high: float) -> float | None:
    if '_' in text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if low <= value <= high else None


def _percent(gain: float) -> str:
    return f'{gain * 100:.15g}'


def _issue(issues: list[UnimplementedFeature], path: str, reason: str) -> None:
    issues.append(
        UnimplementedFeature(
            location=InstrumentLocation(path=path), value=None, reason=reason
        )
    )


_SECTION_FIELDS = {
    'output',
    'bus',
    'directtomain',
    'fx1tomain',
    'fx1tomix',
    'type',
    'gain',
}
