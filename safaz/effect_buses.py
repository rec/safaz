"""Convert the bounded sfizz static effect-bus routing profile."""

import re
from math import cos, isclose, log2, log10, pi
from struct import pack, unpack

from ufor import audio_effects
from ufor.samples.instrument import (
    EffectBus,
    EffectSend,
    GeneratedSampleSlot,
    SampleInstrumentScore,
    SampleSlot,
)
from ufor.samples.processing import ChannelRoute, EqualizerBand, ResonantFilter
from ufor.streams import AudioType

from .filters import (
    EQ_MAX_GAIN_DB,
    EQ_RESPONSES,
    FILTER_RESPONSES,
    cutoff_limit,
    eq_resonance,
    inverse_value,
)
from .model import (
    InstrumentLocation,
    Opcode,
    ParsedEffect,
    ParsedOpcode,
    ParsedRegion,
    SfzEffectRouting,
    SfzLocation,
    UnimplementedFeature,
)
from .registry import EFFECT_SEND
from .spatial import valid_stereo_pairs


def import_effects[Slot: SampleSlot | GeneratedSampleSlot](
    owner: str,
    outputs: list[str],
    rate: float,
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
    buses: dict[int, dict[int, EffectBus]] = {}
    direct_gains: dict[int, float] = {}
    splits = []
    for pair, declarations in pairs.items():
        if pair >= len(outputs) // 2:
            continue
        channels = outputs[2 * pair : 2 * pair + 2]
        result = _import_pair(owner, pair, channels, rate, declarations)
        if result is None:
            continue
        direct, indexed, pair_splits = result
        buses[pair] = indexed
        direct_gains[pair] = direct
        splits.extend(pair_splits)
        for section in declarations:
            handled.add((section.line, section.column))
            handled.update((o.line, o.column) for o in section.opcodes)

    for index, (slot, region) in enumerate(zip(slots, regions, strict=True)):
        pair = _routed_pair(slot, outputs)
        if pair not in buses:
            unhandled_sends.update((o.line, o.column) for o in region.effect_sends)
            continue
        assert pair is not None
        main_bus = buses[pair].get(0)
        changes: dict[str, object] = {
            'direct_gain': direct_gains[pair] if main_bus is None else 0
        }
        declarations_by_index: dict[int, list[ParsedOpcode]] = {}
        for declaration in region.effect_sends:
            match = EFFECT_SEND.fullmatch(declaration.opcode)
            number = _effect_index(match[1]) if match is not None else None
            if number is None:
                unhandled_sends.add((declaration.line, declaration.column))
            else:
                declarations_by_index.setdefault(number, []).append(declaration)
        sends = [] if main_bus is None else [EffectSend(bus=main_bus.name, gain=1)]
        for number, send_declarations in sorted(declarations_by_index.items()):
            bus = buses[pair].get(number)
            amount = _bounded(send_declarations[-1].value, 0, 100)
            locations = {(o.line, o.column) for o in send_declarations}
            if bus is None or amount is None:
                unhandled_sends.update(locations)
            else:
                sends.append(EffectSend(bus=bus.name, gain=amount / 100))
                handled.update(locations)
        if sends:
            changes['sends'] = sends
        slots[index] = slot.model_copy(update=changes)

    handled.difference_update(unhandled_sends)
    issues[:] = [
        issue
        for issue in issues
        if not isinstance(issue.location, SfzLocation)
        or (issue.location.expanded_line or issue.location.line, issue.location.column)
        not in handled
    ]
    return [b for pair in buses.values() for b in pair.values()], splits


def _import_pair(
    owner: str,
    pair: int,
    channels: list[str],
    rate: float,
    declarations: list[ParsedEffect],
) -> tuple[float, dict[int, EffectBus], list[SfzEffectRouting]] | None:
    processors: dict[int, list[audio_effects.Processor]] = {}
    started_buses: set[int] = set()
    return_text: dict[tuple[int, str], str] = {}
    numbers: set[int] = set()
    direct_text = '100'
    for section in declarations:
        values = {o.opcode: o.value for o in section.opcodes}
        direct_text = values.get('directtomain', direct_text)
        for opcode in section.opcodes:
            if opcode.opcode in _SECTION_FIELDS:
                continue
            match = _RETURN.fullmatch(opcode.opcode)
            number = _effect_index(match[1]) if match is not None else None
            if number is None:
                return None
            assert match is not None
            numbers.add(number)
            return_text[number, match[2]] = opcode.value
        bus = values.get('bus', 'main')
        explicit_processor = bool(values.keys() & _PROCESSOR_FIELDS)
        if bus in ('', 'main'):
            if not explicit_processor:
                # sfizz installs a passthrough stage for routing-only declarations.
                started_buses.add(0)
                continue
            number = 0
        elif not bus.startswith('fx') or (number := _effect_index(bus[2:])) is None:
            return None
        numbers.add(number)
        if explicit_processor:
            processor = _effect_processor(
                values, rate, first=number not in started_buses
            )
            if processor is None:
                return None
            processors.setdefault(number, []).append(processor)
        started_buses.add(number)
    direct = _bounded(direct_text, 0, 100)
    if direct is None:
        return None
    indexed: dict[int, EffectBus] = {}
    splits = []
    for number in sorted(numbers):
        main = (
            direct
            if number == 0
            else _bounded(return_text.get((number, 'main'), '0'), 0, 100)
        )
        mix = _bounded(return_text.get((number, 'mix'), '0'), 0, 100)
        if main is None or mix is None:
            return None
        bus_name = (
            f'sfz-output-{pair}-fx{number}' if number else f'sfz-output-{pair}-main'
        )
        split = SfzEffectRouting(bus=bus_name, main=main / 100, mix=mix / 100)
        stages = processors.get(number) or [audio_effects.Gain(name='gain', gain_db=0)]
        indexed[number] = EffectBus(
            name=bus_name,
            input_channels=channels,
            graph=_effect_graph(owner, stages),
            returns=[
                ChannelRoute(input=i, output=o, gain=split.main + split.mix)
                for i, o in zip(('left', 'right'), channels, strict=True)
            ],
        )
        splits.append(split)
    return direct / 100, indexed, splits


def export_effects(
    score: SampleInstrumentScore,
    rate: float,
    routing: list[SfzEffectRouting],
    enabled: bool,
    issues: list[UnimplementedFeature],
) -> tuple[list[list[str]], dict[str, list[Opcode]]]:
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
    reserved: dict[int, set[int]] = {}
    authored_numbers: dict[str, int] = {}
    main_pairs: set[int] = set()
    for bus, pair in zip(score.body.effect_buses, bus_pairs, strict=True):
        if pair is None:
            continue
        if bus.name == f'sfz-output-{pair}-main':
            authored_numbers[bus.name] = 0
            main_pairs.add(pair)
            continue
        prefix = f'sfz-output-{pair}-fx'
        if bus.name.startswith(prefix):
            suffix = bus.name.removeprefix(prefix)
            number = _effect_index(suffix)
            if number is not None and suffix == str(number):
                authored_numbers[bus.name] = number
                reserved.setdefault(pair, set()).add(number)
    sections: list[list[str]] = []
    addresses: dict[str, tuple[int, int]] = {}
    exported_pairs: set[int] = set()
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
        stages = _effect_opcodes(bus.graph, rate)
        wet = _return_gain(bus) if stages is not None else None
        matching = [r for r in routing if r.bus == bus.name]
        number = authored_numbers.get(bus.name)
        default_direct = 0.0 if number == 0 else 1.0
        pair_gains = dry.get(pair, {default_direct}) if pair is not None else set()
        direct = next(iter(pair_gains)) if len(pair_gains) == 1 else None
        if (
            not valid_stereo_pairs(outputs)
            or pair is None
            or stages is None
            or wet is None
            or direct is None
            or not 0 <= direct <= 1
        ):
            _issue(
                issues,
                f'body.effect_buses[{index}]',
                'SFZ requires a static stereo effect chain and a common direct gain',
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
        if number == 0 and (
            mix != 0
            or direct != 0
            or any(
                not any(s.bus == bus.name and s.gain == 1 for s in slot.sends)
                for slot, selected in zip(score.body.slots, slot_pairs, strict=True)
                if selected == pair
            )
        ):
            _issue(
                issues,
                f'body.effect_buses[{index}]',
                'SFZ Main effects require unity sends in place of the dry signal '
                'and a single Main return',
            )
            continue
        occupied = reserved.setdefault(pair, set())
        if number is None:
            number = next(
                (n for n in range(1, _MAX_EFFECT_BUS + 1) if n not in occupied), None
            )
            if number is None:
                _issue(
                    issues,
                    f'body.effect_buses[{index}]',
                    'SFZ supports at most 256 effect buses per output pair',
                )
                continue
            occupied.add(number)
        header = [
            '<effect>',
            f'output={pair}',
            'bus=main' if number == 0 else f'bus=fx{number}',
        ]
        section = list(header)
        if number == 0:
            section.append(f'directtomain={_percent(main)}')
            exported_pairs.add(pair)
        elif pair not in main_pairs and pair not in exported_pairs:
            section.append(f'directtomain={_percent(direct)}')
            exported_pairs.add(pair)
        if number:
            section.extend(
                [
                    f'fx{number}tomain={_percent(main)}',
                    f'fx{number}tomix={_percent(mix)}',
                ]
            )
        section.extend(stages[0] or (['type=gain', 'gain=0'] if number == 0 else []))
        sections.append(section)
        sections.extend([*header, *stage] for stage in stages[1:])
        addresses[bus.name] = (pair, number)

    if enabled and valid_stereo_pairs(outputs):
        for pair, gains in sorted(dry.items()):
            if pair in exported_pairs or pair in main_pairs or len(gains) != 1:
                continue
            direct = next(iter(gains))
            if 0 <= direct < 1:
                sections.append(
                    ['<effect>', f'output={pair}', f'directtomain={_percent(direct)}']
                )
                exported_pairs.add(pair)

    sends: dict[str, list[Opcode]] = {}
    for index, (slot, pair) in enumerate(
        zip(score.body.slots, slot_pairs, strict=True)
    ):
        if slot.direct_gain != 1.0 and pair not in exported_pairs:
            _issue(
                issues,
                f'body.slots[{index}].direct_gain',
                'SFZ direct gain requires the same value on every slot '
                'of an exported effect pair',
            )
        if slot.sends:
            if all(
                s.bus in addresses and addresses[s.bus][0] == pair and s.gain <= 1
                for s in slot.sends
            ):
                sends[slot.name] = [
                    Opcode(name=f'effect{addresses[s.bus][1]}', value=_percent(s.gain))
                    for s in sorted(slot.sends, key=lambda send: addresses[send.bus][1])
                    if addresses[s.bus][1] != 0
                ]
            else:
                _issue(
                    issues,
                    f'body.slots[{index}].sends',
                    'SFZ supports static sends to effect buses on the slot output pair',
                )
    return sections, sends


def _effect_processor(
    values: dict[str, str], rate: float, *, first: bool
) -> audio_effects.Processor | None:
    kind = values.get('type')
    if kind == 'fverb':
        return _plate_reverb(values)
    if values.keys() & _REVERB_FIELDS:
        return None
    if kind == 'disto':
        return _hysteresis_distortion(values, first=first)
    if values.keys() & _DISTORTION_FIELDS:
        return None
    if kind == 'strings':
        return _sympathetic_strings(values, rate)
    if values.keys() & _STRINGS_FIELDS:
        return None
    if kind == 'comp':
        return _oversampled_compressor(values)
    if values.keys() & _COMPRESSOR_FIELDS:
        return None
    if kind == 'gate':
        return _oversampled_gate(values, rate)
    if values.keys() & _GATE_FIELDS:
        return None
    if kind == 'limiter':
        if values.keys() & (_PROCESSOR_FIELDS - {'type'}):
            return None
        return audio_effects.PeakFollowerLimiter(name='limiter')
    if kind == 'apan':
        return _auto_pan(values, rate)
    if values.keys() & _AUTO_PAN_FIELDS:
        return None
    if kind == 'lofi':
        if values.keys() & (_PROCESSOR_FIELDS - {'type', *_LOFI_FIELDS}):
            return None
        bit_reduction = _bounded(values.get('bitred', '0'), 0, 100)
        decimation = _bounded(values.get('decim', '0'), 0, 100)
        if bit_reduction is None or decimation is None:
            return None
        processor = audio_effects.Lofi(
            name='lofi', bit_reduction=bit_reduction, decimation=decimation
        )
        try:
            processor.phase_increment(rate)
        except ValueError:
            return None
        return processor
    if values.keys() & _LOFI_FIELDS:
        return None
    upper = cutoff_limit(rate)
    if kind in ('filter', 'eq') and upper < 1:
        return None
    if kind == 'filter':
        if values.keys() & {'gain', 'width', *_EQ_FIELDS, *_RECTIFIER_FIELDS}:
            return None
        response = FILTER_RESPONSES.get(values.get('filter_type', 'lpf_2p'))
        cutoff = _bounded(values.get('filter_cutoff', '0'), 0, upper)
        resonance = _bounded(values.get('filter_resonance', '0'), 0, 96)
        if response is None or cutoff is None or resonance is None:
            return None
        return audio_effects.Filter(
            name='filter',
            filters=[
                ResonantFilter(
                    name='filter',
                    response=response,
                    cutoff_hz=max(1, cutoff),
                    q=10 ** (min(60, resonance) / 20),
                )
            ],
        )
    if values.keys() & _FILTER_FIELDS:
        return None
    if kind == 'eq':
        if values.keys() & {'gain', 'width', *_RECTIFIER_FIELDS}:
            return None
        eq_type = EQ_RESPONSES.get(values.get('eq_type', 'peak'))
        frequency = _bounded(values.get('eq_freq', '0'), 0, upper)
        width = _bounded(values.get('eq_bw', '1'), 0.001, 4)
        gain = _bounded(values.get('eq_gain', '0'), -96, 96)
        if eq_type is None or frequency is None or width is None or gain is None:
            return None
        frequency = max(1, frequency)
        width = max(0.01, width)
        clamped_q = eq_resonance(frequency, width, rate) == 0.001
        return audio_effects.Equalizer(
            name='eq',
            bands=[
                EqualizerBand(
                    name='band',
                    response=eq_type,
                    frequency_hz=frequency,
                    gain_db=min(EQ_MAX_GAIN_DB, gain),
                    bandwidth_octaves=None if clamped_q else width,
                    resonance=0.001 if clamped_q else None,
                )
            ],
        )
    if values.keys() & _EQ_FIELDS:
        return None
    if kind == 'rectify':
        mode = values.get('rectify_mode', 'half')
        amount = _bounded(values.get('rectify', '0'), 0, 100)
        if (
            mode not in ('half', 'full')
            or amount is None
            or values.keys() & {'gain', 'width'}
        ):
            return None
        return audio_effects.Rectifier(
            name='rectify', amount=amount / (100 if mode == 'full' else 200)
        )
    if values.keys() & _RECTIFIER_FIELDS:
        return None
    if kind == 'width' and 'gain' not in values:
        width = _bounded(values['width'], -100, 100) if 'width' in values else None
        if width is None and 'width' in values:
            return None
        same, cross = _width_coefficients(width)
        return audio_effects.ChannelMatrix(
            name='width',
            input_channels=['left', 'right'],
            output_channels=['left', 'right'],
            coefficients=[[same, cross], [cross, same]],
        )
    if kind in (None, 'gain') and 'width' not in values:
        if kind is None and 'gain' in values:
            return None
        gain_db = _bounded(values.get('gain', '0'), -144, 48)
        if gain_db is not None:
            return audio_effects.Gain(name='gain', gain_db=gain_db)
    return None


def _plate_reverb(values: dict[str, str]) -> audio_effects.PlateReverb | None:
    if values.keys() & (_PROCESSOR_FIELDS - {'type', *_REVERB_FIELDS}):
        return None
    profile = _REVERB_PROFILES.get(values.get('reverb_type', 'large_hall').lower())
    dry = _bounded(values.get('reverb_dry', '0'), 0, 100)
    wet = _bounded(values.get('reverb_wet', '0'), 0, 100)
    drive = _bounded(values.get('reverb_input', '0'), 0, 100)
    size = _bounded(values.get('reverb_size', '0'), 0, 100)
    predelay = _bounded(values.get('reverb_predelay', '0'), 0, 10)
    tone = _bounded(values.get('reverb_tone', '100'), 0, 100)
    damp = _bounded(values.get('reverb_damp', '0'), 0, 100)
    if (
        profile is None
        or dry is None
        or wet is None
        or drive is None
        or size is None
        or predelay is None
        or tone is None
        or damp is None
    ):
        return None
    density, maximum_decay, modulation_hz, modulation_seconds = profile
    return audio_effects.PlateReverb(
        name='fverb',
        input_gain=drive / 100,
        dry_gain=dry / 100,
        wet_gain=0.6 * wet / 100,
        decay=maximum_decay * (0.5 + size / 200),
        predelay_seconds=predelay,
        tone_hz=_plate_cutoff(tone),
        damping_hz=_plate_cutoff(100 - damp / 2),
        tail_density=density,
        modulation_hz=modulation_hz,
        modulation_seconds=modulation_seconds,
    )


def _plate_cutoff(control: float) -> float:
    return 440 * 2 ** ((21 + control * 1.08 - 69) / 12)


def _plate_frequency_control(hertz: float) -> float:
    return (12 * log2(hertz / 440) + 48) / 1.08


def _hysteresis_distortion(
    values: dict[str, str], *, first: bool
) -> audio_effects.HysteresisDistortion | None:
    if values.keys() & (_PROCESSOR_FIELDS - {'type', *_DISTORTION_FIELDS}):
        return None
    stages = _bounded(values.get('disto_stages', '1'), 1, 4)
    dry = _bounded(values.get('disto_dry', '0'), 0, 100)
    depth = _bounded(values.get('disto_depth', '0'), 0, 100)
    tone = _bounded(values.get('disto_tone', '100'), 0, 100)
    wet = _bounded(values.get('disto_wet', '0'), 0, 100)
    if (
        stages is None
        or stages != int(stages)
        or dry is None
        or depth is None
        or tone is None
        or wet is None
    ):
        return None
    return audio_effects.HysteresisDistortion(
        name='disto',
        stages=int(stages),
        input_gain=_float32(dry) / 100,
        depth=_float32(depth) / 100,
        tone=_float32(tone) / 100,
        mix=_float32(wet) / 100 if first else 1.0,
    )


def _sympathetic_strings(
    values: dict[str, str], rate: float
) -> audio_effects.SympatheticStrings | None:
    if values.keys() & (_PROCESSOR_FIELDS - {'type', *_STRINGS_FIELDS}):
        return None
    count = _bounded(values.get('strings_number', '88'), 0, 88)
    wet = _bounded(values.get('strings_wet', '0'), 0, 100)
    if count is None or count != int(count) or wet is None:
        return None
    processor = audio_effects.SympatheticStrings(
        name='strings', count=int(count), wet=_float32(wet) / 100
    )
    try:
        processor.validate_rate(rate)
    except ValueError:
        return None
    return processor


def _oversampled_compressor(
    values: dict[str, str],
) -> audio_effects.OversampledCompressor | None:
    if values.keys() & (_PROCESSOR_FIELDS - {'type', *_COMPRESSOR_FIELDS}):
        return None
    link = _bounded(values.get('comp_stlink', '0'), 0, 1)
    if link not in (0, 1):
        return None
    threshold = _bounded(values.get('comp_threshold', '0'), -100, 0)
    attack = _bounded(values.get('comp_attack', '0'), 0, 10)
    release = _bounded(values.get('comp_release', '0'), 0, 10)
    ratio = _bounded(values.get('comp_ratio', '1'), 1, 50)
    gain = _bounded(values.get('comp_gain', '0'), -100, 100)
    if (
        threshold is None
        or attack is None
        or release is None
        or ratio is None
        or gain is None
    ):
        return None
    return audio_effects.OversampledCompressor(
        name='comp',
        threshold_db=threshold,
        attack_seconds=attack,
        release_seconds=release,
        ratio=ratio,
        input_gain_db=gain,
        detector_link=audio_effects.OversampledDetectorLink.callback_held_right
        if link == 1
        else audio_effects.OversampledDetectorLink.independent,
    )


def _oversampled_gate(
    values: dict[str, str], rate: float
) -> audio_effects.OversampledGate | None:
    if values.keys() & (_PROCESSOR_FIELDS - {'type', *_GATE_FIELDS}):
        return None
    link = _bounded(values.get('gate_stlink', '0'), 0, 1)
    if link not in (0, 1):
        return None
    threshold = _bounded(values.get('gate_threshold', '0'), -100, 0)
    attack = _bounded(values.get('gate_attack', '0'), 0, 10)
    release = _bounded(values.get('gate_release', '0'), 0, 10)
    hold = _bounded(values.get('gate_hold', '0'), 0, 10)
    if (
        threshold is None
        or attack is None
        or release is None
        or hold is None
        or _float32(_float32(2 * rate) * _float32(hold)) >= 2**31
    ):
        return None
    return audio_effects.OversampledGate(
        name='gate',
        threshold_db=threshold,
        attack_seconds=attack,
        release_seconds=release,
        hold_seconds=hold,
        detector_link=audio_effects.OversampledDetectorLink.callback_held_right
        if link == 1
        else audio_effects.OversampledDetectorLink.independent,
    )


def _auto_pan(values: dict[str, str], rate: float) -> audio_effects.AutoPan | None:
    if values.keys() & (_PROCESSOR_FIELDS - {'type', *_AUTO_PAN_FIELDS}):
        return None
    wave = _bounded(values.get('apan_waveform', '0'), 0, len(_AUTO_PAN_WAVES) - 1)
    frequency = _bounded(values.get('apan_freq', '0'), 0, 3.4028234663852886e38)
    phase = _bounded(values.get('apan_phase', '0.5'), -(2**31), 2**31)
    depth = _bounded(values.get('apan_depth', '0'), 0, 100)
    dry = _bounded(values.get('apan_dry', '0'), 0, 100)
    wet = _bounded(values.get('apan_wet', '0'), 0, 100)
    if (
        wave is None
        or wave != int(wave)
        or frequency is None
        or phase is None
        or depth is None
        or dry is None
        or wet is None
    ):
        return None
    phase = _float32(phase)
    if phase >= 2**31:
        return None
    phase -= int(phase)
    processor = audio_effects.AutoPan(
        name='apan',
        wave=_AUTO_PAN_WAVES[int(wave)],
        frequency_hz=frequency,
        phase_offset=_float32(phase + (phase < 0)),
        depth=_float32(depth) / 100,
        dry=_float32(dry) / 100,
        wet=_float32(wet) / 100,
    )
    try:
        processor.phase_increment(rate)
    except ValueError:
        return None
    return processor


def _effect_graph(
    owner: str, stages: list[audio_effects.Processor]
) -> audio_effects.EffectGraph:
    if len(stages) > 1:
        stages = [
            p.model_copy(update={'name': f'{p.name}-{index}'})
            for index, p in enumerate(stages, 1)
        ]
    source: audio_effects.AudioSource = audio_effects.InputSource(input='send')
    connections: list[audio_effects.Connection] = []
    for processor in stages:
        connections.append(
            audio_effects.Connection(
                processor=processor.name, port='input', source=source
            )
        )
        source = audio_effects.ProcessorSource(processor=processor.name)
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
        processors=stages,
        connections=connections,
        output=source,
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


def _effect_opcodes(
    graph: audio_effects.EffectGraph, rate: float
) -> list[list[str]] | None:
    if (
        len(graph.inputs) != 1
        or graph.inputs[0].channels != ['left', 'right']
        or not isinstance(graph.inputs[0].source, audio_effects.MainStream)
        or graph.modulation.parameters
        or graph.modulation.routes
        or graph.bindings
        or graph.envelfos
        or graph.timebases
        or graph.assets
        or len(graph.connections) != len(graph.processors)
    ):
        return None
    source: audio_effects.AudioSource = audio_effects.InputSource(
        input=graph.inputs[0].name
    )
    processors = {p.name: p for p in graph.processors}
    connections = {(c.processor, c.port): c.source for c in graph.connections}
    stages: list[list[str]] = []
    for name in graph.order():
        if connections.get((name, 'input')) != source:
            return None
        opcodes = _stage_opcodes(processors[name], rate, first=not stages)
        if opcodes is None:
            return None
        if not opcodes and len(processors) > 1:
            opcodes = ['type=gain', 'gain=0']
        stages.append(opcodes)
        source = audio_effects.ProcessorSource(processor=name)
    if graph.output != source:
        return None
    return stages


def _plate_opcodes(processor: audio_effects.PlateReverb) -> list[str] | None:
    if processor.mix != 1 or processor.wet_gain > 0.6:
        return None
    geometry = (
        processor.tail_density,
        processor.modulation_hz,
        processor.modulation_seconds,
    )
    profile = next(
        (
            (n, d)
            for n, (g, d, f, t) in _REVERB_PROFILES.items()
            if geometry == (g, f, t)
        ),
        None,
    )
    if profile is None:
        return None
    name, decay = profile
    controls = {
        'reverb_size': round(200 * (processor.decay / decay - 0.5), 12),
        'reverb_tone': round(_plate_frequency_control(processor.tone_hz), 12),
        'reverb_damp': round(
            2 * (100 - _plate_frequency_control(processor.damping_hz)), 12
        ),
    }
    if any(not 0 <= v <= 100 for v in controls.values()):
        return None
    controls.update(
        reverb_predelay=processor.predelay_seconds,
        reverb_input=processor.input_gain * 100,
        reverb_dry=processor.dry_gain * 100,
        reverb_wet=processor.wet_gain / 0.6 * 100,
    )
    return [
        'type=fverb',
        f'reverb_type={name}',
        *(f'{k}={v!r}' for k, v in controls.items()),
    ]


def _stage_opcodes(
    processor: audio_effects.Processor, rate: float, *, first: bool
) -> list[str] | None:
    if isinstance(processor, audio_effects.PlateReverb):
        return _plate_opcodes(processor)
    if isinstance(processor, audio_effects.HysteresisDistortion):
        if not first and processor.mix != 1:
            return None
        return [
            'type=disto',
            f'disto_stages={processor.stages}',
            f'disto_dry={processor.input_gain * 100!r}',
            f'disto_depth={processor.depth * 100!r}',
            f'disto_tone={processor.tone * 100!r}',
            f'disto_wet={processor.mix * 100!r}',
        ]
    if isinstance(processor, audio_effects.SympatheticStrings):
        percent = processor.wet * 100
        if processor.mix != 1 or _float32(_float32(percent) / 100) != _float32(
            processor.wet
        ):
            return None
        try:
            processor.validate_rate(rate)
        except ValueError:
            return None
        return [
            'type=strings',
            f'strings_number={processor.count}',
            f'strings_wet={percent!r}',
        ]
    if isinstance(processor, audio_effects.OversampledCompressor):
        if processor.mix != 1:
            return None
        return [
            'type=comp',
            f'comp_threshold={processor.threshold_db!r}',
            f'comp_attack={processor.attack_seconds!r}',
            f'comp_release={processor.release_seconds!r}',
            f'comp_ratio={processor.ratio!r}',
            f'comp_gain={processor.input_gain_db!r}',
            *(
                ['comp_stlink=1']
                if processor.detector_link
                == audio_effects.OversampledDetectorLink.callback_held_right
                else []
            ),
        ]
    if isinstance(processor, audio_effects.OversampledGate):
        if (
            processor.mix != 1
            or _float32(_float32(2 * rate) * _float32(processor.hold_seconds)) >= 2**31
        ):
            return None
        return [
            'type=gate',
            f'gate_threshold={processor.threshold_db!r}',
            f'gate_attack={processor.attack_seconds!r}',
            f'gate_release={processor.release_seconds!r}',
            f'gate_hold={processor.hold_seconds!r}',
            *(
                ['gate_stlink=1']
                if processor.detector_link
                == audio_effects.OversampledDetectorLink.callback_held_right
                else []
            ),
        ]
    if isinstance(processor, audio_effects.PeakFollowerLimiter):
        return ['type=limiter'] if processor.mix == 1 else None
    if isinstance(processor, audio_effects.AutoPan):
        if processor.mix != 1 or any(
            _float32(_float32(v * 100) / 100) != _float32(v)
            for v in (processor.depth, processor.dry, processor.wet)
        ):
            return None
        try:
            processor.phase_increment(rate)
        except ValueError:
            return None
        # A tiny negative phase wraps to one after normalization in binary32.
        phase = (
            -1e-8 if _float32(processor.phase_offset) == 1 else processor.phase_offset
        )
        return [
            'type=apan',
            f'apan_waveform={_AUTO_PAN_WAVES.index(processor.wave)}',
            f'apan_freq={processor.frequency_hz!r}',
            f'apan_phase={phase!r}',
            f'apan_depth={processor.depth * 100!r}',
            f'apan_dry={processor.dry * 100!r}',
            f'apan_wet={processor.wet * 100!r}',
        ]
    if isinstance(processor, audio_effects.Lofi):
        if processor.mix != 1:
            return None
        try:
            processor.phase_increment(rate)
        except ValueError:
            return None
        return [
            'type=lofi',
            f'bitred={processor.bit_reduction!r}',
            f'decim={processor.decimation!r}',
        ]
    if isinstance(processor, audio_effects.Rectifier):
        if processor.mix != 1:
            return None
        percent = inverse_value(
            100 * processor.amount, lambda n: n / 100, processor.amount, 0, 100
        )
        if percent is not None:
            return ['type=rectify', 'rectify_mode=full', f'rectify={percent!r}']
    if (
        isinstance(processor, audio_effects.Gain)
        and processor.mix == 1
        and -144 <= processor.gain_db <= 48
    ):
        if processor.gain_db:
            return ['type=gain', f'gain={processor.gain_db:.15g}']
        return []
    if isinstance(processor, audio_effects.ChannelMatrix):
        stereo = ['left', 'right']
        if processor.input_channels != stereo or processor.output_channels != stereo:
            return None
        (same, cross), (other_cross, other_same) = processor.coefficients
        if (same, cross) != (other_same, other_cross):
            return None
        if (same, cross) == _width_coefficients(None):
            return ['type=width']
        if (width := _authored_width(same, cross)) is not None:
            return ['type=width', f'width={width!r}']
    if isinstance(processor, audio_effects.Filter) and len(processor.filters) == 1:
        section = processor.filters[0]
        response = next(
            (n for n, r in FILTER_RESPONSES.items() if r == section.response), None
        )
        resonance = inverse_value(
            20 * log10(section.q), lambda n: 10 ** (n / 20), section.q, 0, 60
        )
        canonical = ResonantFilter(
            name=section.name,
            response=section.response,
            cutoff_hz=section.cutoff_hz,
            q=section.q,
        )
        if (
            response is not None
            and resonance is not None
            and 1 <= section.cutoff_hz <= cutoff_limit(rate)
            and processor
            == audio_effects.Filter(name=processor.name, filters=[canonical])
        ):
            return [
                'type=filter',
                f'filter_type={response}',
                f'filter_cutoff={section.cutoff_hz!r}',
                f'filter_resonance={resonance!r}',
            ]
    if isinstance(processor, audio_effects.Equalizer) and len(processor.bands) == 1:
        band = processor.bands[0]
        eq_type = next(n for n, r in EQ_RESPONSES.items() if r == band.response)
        if not 1 <= band.frequency_hz <= cutoff_limit(rate):
            return None
        width = band.bandwidth_octaves
        if width is None:
            if (
                band.resonance != 0.001
                or eq_resonance(band.frequency_hz, 4, rate) != 0.001
            ):
                return None
            width = 4.0
        elif (
            not 0.01 <= width <= 4
            or eq_resonance(band.frequency_hz, width, rate) == 0.001
        ):
            return None
        if (
            -96 <= band.gain_db <= EQ_MAX_GAIN_DB
            and processor == audio_effects.Equalizer(name=processor.name, bands=[band])
        ):
            return [
                'type=eq',
                f'eq_type={eq_type}',
                f'eq_freq={band.frequency_hz!r}',
                f'eq_bw={width!r}',
                f'eq_gain={band.gain_db!r}',
            ]
    return None


def _width_coefficients(width: float | None) -> tuple[float, float]:
    # Width.cpp omits the normalization for its own default initializer.
    if width is None:
        return 1, 0
    normalized = _float32(_float32(width) / 100)
    position = _float32(0.5 + normalized * _float32(0.005))
    return _pan_lookup(_float32(1 - position)), _pan_lookup(position)


def _pan_lookup(position: float) -> float:
    index = int(_float32(position * _PAN_TABLE_END + 0.5))
    return _float32(cos(index * (pi / (2 * _PAN_TABLE_END))))


def _authored_width(same: float, cross: float) -> float | None:
    # Many percentages address the same table entries. Prefer the endpoints
    # and center, then choose a deterministic representative in the matching bin.
    for width in (-100.0, 0.0, 100.0):
        if _width_coefficients(width) == (same, cross):
            return width
    lower, upper = -100.0, 100.0
    while lower < (width := (lower + upper) / 2) < upper:
        diag, off_diag = _width_coefficients(width)
        if (diag, off_diag) == (same, cross):
            return width
        if (diag, -off_diag) < (same, -cross):
            lower = width
        else:
            upper = width
    return None


def _float32(value: float) -> float:
    return unpack('=f', pack('=f', value))[0]


def _bounded(text: str, low: float, high: float) -> float | None:
    if '_' in text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if low <= value <= high else None


def _effect_index(text: str) -> int | None:
    digits = text.lstrip('0')
    if not (0 < len(digits) <= 3 and digits.isascii() and digits.isdecimal()):
        return None
    number = int(digits)
    return number if number <= _MAX_EFFECT_BUS else None


def _percent(gain: float) -> str:
    return f'{gain * 100:.15g}'


def _issue(issues: list[UnimplementedFeature], path: str, reason: str) -> None:
    issues.append(
        UnimplementedFeature(
            location=InstrumentLocation(path=path), value=None, reason=reason
        )
    )


_FILTER_FIELDS = {'filter_type', 'filter_cutoff', 'filter_resonance'}
_EQ_FIELDS = {'eq_type', 'eq_freq', 'eq_bw', 'eq_gain'}
_RECTIFIER_FIELDS = {'rectify_mode', 'rectify'}
_LOFI_FIELDS = {'bitred', 'decim'}
_GATE_FIELDS = {
    'gate_threshold',
    'gate_attack',
    'gate_release',
    'gate_hold',
    'gate_stlink',
}
_COMPRESSOR_FIELDS = {
    'comp_threshold',
    'comp_attack',
    'comp_release',
    'comp_ratio',
    'comp_gain',
    'comp_stlink',
}
_STRINGS_FIELDS = {'strings_number', 'strings_wet'}
_REVERB_FIELDS = {
    'reverb_type',
    'reverb_dry',
    'reverb_wet',
    'reverb_input',
    'reverb_size',
    'reverb_predelay',
    'reverb_tone',
    'reverb_damp',
}
_REVERB_PROFILES = {
    'large_room': (0.8, 0.65, 0.6, 0.0005),
    'mid_room': (0.5, 0.5, 1.25, 0.0005),
    'small_room': (0.2, 0.05, 1.5, 0.0005),
    'large_hall': (0.8, 0.9, 0.275, 0.0015),
    'mid_hall': (0.5, 0.75, 0.5, 0.0015),
    'small_hall': (0.2, 0.5, 0.65, 0.0015),
    'chamber': (0.8, 0.95, 0.85, 0.0015),
}
_DISTORTION_FIELDS = {
    'disto_stages',
    'disto_dry',
    'disto_depth',
    'disto_tone',
    'disto_wet',
}
_AUTO_PAN_FIELDS = {
    'apan_waveform',
    'apan_freq',
    'apan_phase',
    'apan_depth',
    'apan_dry',
    'apan_wet',
}
_AUTO_PAN_WAVES = list(audio_effects.AutoPanWave)
_PROCESSOR_FIELDS = {
    'type',
    'gain',
    'width',
    *_FILTER_FIELDS,
    *_EQ_FIELDS,
    *_RECTIFIER_FIELDS,
    *_LOFI_FIELDS,
    *_GATE_FIELDS,
    *_COMPRESSOR_FIELDS,
    *_STRINGS_FIELDS,
    *_DISTORTION_FIELDS,
    *_REVERB_FIELDS,
    *_AUTO_PAN_FIELDS,
}
_SECTION_FIELDS = {'output', 'bus', 'directtomain', *_PROCESSOR_FIELDS}
_RETURN = re.compile(r'fx([0-9]+)to(main|mix)')
_MAX_EFFECT_BUS = 256

_PAN_TABLE_END = 4094
