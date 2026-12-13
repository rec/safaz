"""Export representable native sample instruments as SFZ text."""

import json
import math
from collections.abc import Collection, Mapping
from fractions import Fraction
from typing import Literal

from ufor import base, envelfo, envelope, modulation, segments
from ufor.approach import ExponentialApproach
from ufor.assets import RelativeFileLocation
from ufor.control import Clock, Scope
from ufor.performance_binding import MidiPitchBend, PerformanceBindingScore
from ufor.samples import controls, crossfade, enums, playback, processing, selection
from ufor.samples.instrument import (
    GeneratedSampleSlot,
    SampleInstrumentScore,
    SampleSettings,
    Slot,
    effective_selection,
    effective_settings,
)
from ufor.samples.onset import OnsetGrid
from ufor.samples.source import (
    BandLimitedSource,
    NoiseSource,
    OscillatorPairSource,
    SilenceSource,
    SineSource,
    UnisonSource,
    generated_input_channels,
)
from ufor.samples.window import SourceWindowControls
from ufor.streams import AudioType

from .effect_buses import export_effects
from .filter_envelope import exact_decimal, filter_envelope_values
from .filters import (
    EQ_MAX_GAIN_DB,
    EQ_RESPONSES,
    FILTER_RESPONSES,
    cutoff_limit,
    eq_bandwidth,
    eq_parameters,
    eq_resonance,
    eq_velocity_in_range,
    inverse_value,
    nearby_values,
)
from .flex_envelope import flex_envelope_export, flex_envelope_values
from .generated import (
    NOISE_SOURCES,
    GeneratedSourceResponse,
    sfizz_unison_voices,
    shift_sine_phase,
)
from .loop_crossfade import DEFAULT_CROSSFADE_SECONDS, pre_entry_crossfade_frames
from .model import (
    InstrumentLocation,
    Opcode,
    SfzEffectRouting,
    SfzExportResult,
    UnimplementedFeature,
    _channel_routes,
)
from .modulators import (
    AMPLFO_DEPTH_SCALE_LIMIT,
    AMPLFO_REFERENCE,
    CONTROLLER_DEPTHS,
    CONTROLLER_RATIOS,
    EQ_FIELDS,
    LEGACY_LFO_SOURCES,
    PITCH_FILTER_DEPTH_SCALE_LIMIT,
    SFIZZ_VELOCITY_OUT_MAXIMUM,
    CcCrossfadeResponse,
    DirectKeyPressureResponse,
    ExportControllerCurves,
    LfoBeatResponse,
    LfoDepthResponse,
    LfoRateResponse,
    additive_bounds,
    additive_parameter,
    callback_pressure_authored_step,
    callback_pressure_curve_index,
    callback_pressure_points,
    cc_fade_points,
    controller_points,
    export_callback_cc_curve,
    export_channel_pressure_curve,
    export_controller_curve,
    legacy_lfo_depth_route,
    legacy_lfo_depth_scale,
    lfo_control_route,
    lfo_values,
    numbered_eq_route,
    numbered_lfo_depth_bounds,
    numbered_lfo_depth_limit,
    numbered_lfo_route,
    numbered_signal_minimum,
    numbered_source_extent,
    numbered_spatial_route,
    pitch_wheel_trigger_maximum,
    ratio_parameter,
    route_depth_control,
    route_depth_range_scale,
    signed_numbered_amplitude,
    stepped_bend_values,
    stopped_frequency_lfo,
    subwave_extent,
)
from .parser import DELIMITED_INLINE_DIRECTIVE, INLINE_VARIABLE
from .polyphony import (
    MAX_NOTE_VOICES,
    PolyphonyOverflow,
    is_release_pool,
    oversized_batch,
)
from .registry import (
    CHANNEL_PRESSURE_CC,
    DIRECT_PRESSURE_TARGETS,
    FLEX_DEPTH_CC,
    FLEX_ENVELOPE,
    PEDAL_RESERVED_CCS,
    PITCH_BEND_CC,
    POLYPHONIC_PRESSURE_CC,
    PRESSURE_CCS,
    LfoControlInput,
    lfo_parameter_control,
    pressure_cc_control,
)
from .release import (
    FAST_RELEASE_TIME_CONSTANT,
    MAX_SAMPLE_SYNC_BEATS,
    LoopPointResponse,
    SampleCountResponse,
    SampleEndResponse,
    SampleSyncResponse,
    SampleWindowResponse,
    TimedChokeResponse,
    can_hold_sample_end,
    sfizz_repeat_span,
)
from .spatial import (
    STEREO_TARGETS,
    OutputResponse,
    is_legacy_position_route,
    stereo_opcodes,
    stereo_pair_opcodes,
    valid_stereo_pairs,
)

ChokeTarget = tuple[int, enums.ChokeMode, float | None]


def write(
    instrument: SampleInstrumentScore,
    *,
    midi_binding: PerformanceBindingScore | None = None,
    output_response: OutputResponse = 'diagnose',
    effect_routing: list[SfzEffectRouting] | None = None,
    polyphony_overflow: PolyphonyOverflow = 'diagnose',
    note_polyphony_response: Literal['diagnose', 'portable_release'] = 'diagnose',
    timed_choke_response: TimedChokeResponse = 'diagnose',
    release_key_response: Literal['diagnose', 'sfizz_live'] = 'diagnose',
    logical_release_response: Literal[
        'diagnose', 'sfizz_note_off', 'sfizz_callback'
    ] = 'diagnose',
    sostenuto_response: Literal['diagnose', 'sfizz_default'] = 'diagnose',
    release_velocity_response: Literal[
        'paired_onset', 'sfizz_latest_key'
    ] = 'paired_onset',
    controller_trigger_response: Literal[
        'portable_message', 'sfizz_changes'
    ] = 'portable_message',
    sequence_counter: Literal['reject', 'all_note_ons'] = 'reject',
    cc_crossfade_response: CcCrossfadeResponse = 'diagnose',
    direct_key_pressure_response: DirectKeyPressureResponse = 'diagnose',
    lfo_rate_response: LfoRateResponse = 'diagnose',
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    lfo_beat_response: LfoBeatResponse = 'diagnose',
    variation_response: Literal['diagnose', 'portable_seeded'] = 'diagnose',
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
    sample_end_response: SampleEndResponse = 'source_exhaustion',
    sample_count_response: SampleCountResponse = 'portable_one_shot',
    sample_sync_response: SampleSyncResponse = 'diagnose',
    generated_source_response: GeneratedSourceResponse = 'diagnose',
    sample_window_response: SampleWindowResponse = 'diagnose',
    loop_point_response: LoopPointResponse = 'diagnose',
    initial_cc7_gain_db: float = 0,
    fast_note_pool_slots: Collection[str] = (),
) -> SfzExportResult:
    """Serialize a native instrument without reading or writing sample assets."""
    if initial_cc7_gain_db:
        body = instrument.body
        settings = body.settings
        processing_settings = settings.processing.model_copy(
            update={'volume_db': settings.processing.volume_db - initial_cc7_gain_db}
        )
        settings = settings.model_copy(update={'processing': processing_settings})
        instrument = instrument.model_copy(
            update={'body': body.model_copy(update={'settings': settings})}
        )
    if output_response not in ('diagnose', 'stereo_pairs', 'sfizz_static_buses'):
        raise ValueError(f'Unknown SFZ output response: {output_response}')
    if polyphony_overflow not in ('diagnose', 'oldest_immediate', 'oldest_release'):
        raise ValueError(f'Unknown SFZ polyphony overflow rule: {polyphony_overflow}')
    if note_polyphony_response not in ('diagnose', 'portable_release'):
        raise ValueError(
            f'Unknown SFZ note polyphony response: {note_polyphony_response}'
        )
    if timed_choke_response not in ('diagnose', 'portable_fade', 'portable_captured'):
        raise ValueError(f'Unknown SFZ timed choke response: {timed_choke_response}')
    if release_key_response not in ('diagnose', 'sfizz_live'):
        raise ValueError(f'Unknown SFZ release-key response: {release_key_response}')
    if logical_release_response not in ('diagnose', 'sfizz_note_off', 'sfizz_callback'):
        raise ValueError(
            f'Unknown SFZ logical-release response: {logical_release_response}'
        )
    if sostenuto_response not in ('diagnose', 'sfizz_default'):
        raise ValueError(f'Unknown SFZ sostenuto response: {sostenuto_response}')
    if release_velocity_response not in ('paired_onset', 'sfizz_latest_key'):
        raise ValueError(f'Unknown SFZ release velocity: {release_velocity_response}')
    if controller_trigger_response not in ('portable_message', 'sfizz_changes'):
        raise ValueError(
            f'Unknown SFZ controller trigger response: {controller_trigger_response}'
        )
    if sequence_counter not in ('reject', 'all_note_ons'):
        raise ValueError(f'Unknown SFZ sequence counter rule: {sequence_counter}')
    if cc_crossfade_response not in ('diagnose', 'portable_ramp', 'sfizz_endpoints'):
        raise ValueError(f'Unknown SFZ CC crossfade response: {cc_crossfade_response}')
    if direct_key_pressure_response not in (
        'diagnose',
        'portable_step',
        'sfizz_callback',
    ):
        raise ValueError(
            f'Unknown SFZ direct key pressure response: {direct_key_pressure_response}'
        )
    if lfo_rate_response not in ('diagnose', 'portable_step', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ LFO rate response: {lfo_rate_response}')
    if lfo_depth_response not in ('diagnose', 'portable_step', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ LFO depth response: {lfo_depth_response}')
    if lfo_beat_response not in ('diagnose', 'portable_transport'):
        raise ValueError(f'Unknown SFZ LFO beat response: {lfo_beat_response}')
    if variation_response not in ('diagnose', 'portable_seeded'):
        raise ValueError(f'Unknown SFZ variation response: {variation_response}')
    if reverse_coordinates not in ('source_frames', 'sfizz_stream'):
        raise ValueError(f'Unknown SFZ reverse coordinates: {reverse_coordinates}')
    if sample_end_response not in ('source_exhaustion', 'portable_hold'):
        raise ValueError(f'Unknown SFZ sample end response: {sample_end_response}')
    if sample_count_response not in (
        'portable_one_shot',
        'sfizz_order',
        'sfizz_repeat',
    ):
        raise ValueError(f'Unknown SFZ sample count response: {sample_count_response}')
    if sample_sync_response not in ('diagnose', 'portable_grid'):
        raise ValueError(f'Unknown SFZ sample sync response: {sample_sync_response}')
    if generated_source_response not in (
        'diagnose',
        'sfizz_fixed_phase',
        'portable_band_limited',
        'portable_noise',
    ):
        raise ValueError(
            f'Unknown SFZ generated source response: {generated_source_response}'
        )
    if sample_window_response not in ('diagnose', 'portable_onset'):
        raise ValueError(
            f'Unknown SFZ sample window response: {sample_window_response}'
        )
    if loop_point_response not in ('diagnose', 'sfizz_callback', 'portable_callback'):
        raise ValueError(f'Unknown SFZ loop point response: {loop_point_response}')
    issues: list[UnimplementedFeature] = []
    effects, sends = export_effects(
        instrument,
        _output_rate(instrument),
        effect_routing or [],
        output_response == 'sfizz_static_buses',
        issues,
    )
    note_off_selection = logical_release_response != 'diagnose'
    if note_off_selection != instrument.body.logical_release_at_note_off and any(
        s.trigger == enums.TriggerKind.logical_release for s in instrument.body.slots
    ):
        _issue(
            issues,
            'body.logical_release_at_note_off',
            instrument.body.logical_release_at_note_off,
            'Logical-release export requires a profile matching the selection timing',
        )
    if not note_off_selection and any(
        s.logical_release_without_attack for s in instrument.body.slots
    ):
        _issue(
            issues,
            'body.logical_release_at_note_off',
            False,
            'SFZ rt_dead export requires a logical release profile',
        )
    callback_release = logical_release_response == 'sfizz_callback'
    if (
        callback_release != instrument.body.logical_release_checks_callback_attacks
        and any(
            s.trigger == enums.TriggerKind.logical_release
            for s in instrument.body.slots
        )
    ):
        _issue(
            issues,
            'body.logical_release_checks_callback_attacks',
            instrument.body.logical_release_checks_callback_attacks,
            'Logical-release export requires a profile matching the attack check',
        )
    if callback_release != instrument.body.release_attacks_by_key and any(
        s.trigger == enums.TriggerKind.start for s in instrument.body.slots
    ):
        _issue(
            issues,
            'body.release_attacks_by_key',
            instrument.body.release_attacks_by_key,
            'SFZ export requires a profile matching key-based attack release',
        )
    if (
        callback_release != instrument.body.release_choked_attacks
        and any(s.chokes for s in instrument.body.slots)
        and any(
            s.trigger in (enums.TriggerKind.release, enums.TriggerKind.logical_release)
            for s in instrument.body.slots
        )
    ):
        _issue(
            issues,
            'body.release_choked_attacks',
            instrument.body.release_choked_attacks,
            'SFZ export requires a profile matching choke-triggered release',
        )
    if callback_release != instrument.body.suppress_delayed_release_chokes and any(
        s.trigger == enums.TriggerKind.logical_release and s.chokes
        for s in instrument.body.slots
    ):
        _issue(
            issues,
            'body.suppress_delayed_release_chokes',
            instrument.body.suppress_delayed_release_chokes,
            'Logical-release export requires a profile matching the choke timing',
        )
    release_without_attack = release_key_response == 'sfizz_live'
    if (
        release_without_attack != instrument.body.physical_release_without_attack
        and any(s.trigger == enums.TriggerKind.release for s in instrument.body.slots)
    ):
        _issue(
            issues,
            'body.physical_release_without_attack',
            instrument.body.physical_release_without_attack,
            'Physical-release export needs a profile matching the attack requirement',
        )
    sostenuto = sostenuto_response == 'sfizz_default'
    if (instrument.body.settings.sostenuto is not None) != sostenuto:
        _issue(
            issues,
            'body.settings.sostenuto',
            instrument.body.settings.sostenuto,
            'SFZ export requires a matching sostenuto profile',
        )
    _instrument_issues(instrument, issues, sostenuto=sostenuto)
    latest_key_velocity = release_velocity_response == 'sfizz_latest_key'
    if latest_key_velocity != instrument.body.release_velocity_from_latest_key and any(
        s.trigger in (enums.TriggerKind.release, enums.TriggerKind.logical_release)
        for s in instrument.body.slots
    ):
        _issue(
            issues,
            'body.release_velocity_from_latest_key',
            instrument.body.release_velocity_from_latest_key,
            'Release export needs a profile matching the velocity source',
        )
    (
        controllers,
        bend_control,
        pressure_control,
        program_control,
        polyphonic_pressure,
        control_lines,
        global_lines,
    ) = _midi_export(instrument, midi_binding, issues)
    if sostenuto:
        global_lines.extend(
            _pedal_opcodes(
                instrument.body.settings, controllers, callback_release, issues
            )
        )
    limits = _polyphony_limits(
        instrument, polyphony_overflow, timed_choke_response, issues
    )
    groups, victims = _choke_groups(instrument, limits, timed_choke_response, issues)
    note_pool_opcodes = _note_pool_opcodes(
        instrument, note_polyphony_response, fast_note_pool_slots, issues
    )
    articulations = instrument.body.settings.articulations
    switches = _keyswitch_map(
        articulations, sfizz_changes=controller_trigger_response == 'sfizz_changes'
    )
    emitted_switches: set[int] = set()
    has_switch_condition = False
    regions: list[list[str]] = []
    velocity_curves: list[list[modulation.Point]] = []
    curves: ExportControllerCurves = {}
    if direct_key_pressure_response == 'sfizz_callback':
        for layer in (*instrument.body.groups, *instrument.body.slots):
            for binding in layer.bindings:
                if (
                    isinstance(binding, processing.ControlBinding)
                    and (response := binding.callback) is not None
                    and (curve := callback_pressure_curve_index(response)) is not None
                    and curve >= 7
                ):
                    levels = (
                        tuple(response.points) if len(response.points) == 128 else None
                    )
                    curves.setdefault(curve, levels)
    slot_groups = {g.name: g for g in instrument.body.groups}
    for i, slot in enumerate(instrument.body.slots):
        group = slot_groups.get(slot.group)
        if group is not None:
            slot = type(slot).model_validate(
                slot.model_dump()
                | effective_settings(slot, group).model_dump()
                | {'group': None, 'selection': effective_selection(slot, group)}
            )
        region_data = _region(
            instrument,
            slot,
            i,
            groups,
            victims,
            controllers,
            bend_control,
            pressure_control,
            instrument.body.settings.key_pressure_control
            if polyphonic_pressure
            else None,
            curves,
            cc_crossfade_response,
            lfo_rate_response,
            lfo_depth_response,
            lfo_beat_response,
            sequence_counter,
            variation_response == 'portable_seeded',
            reverse_coordinates == 'sfizz_stream',
            sample_end_response == 'portable_hold',
            sample_count_response,
            generated_source_response,
            sample_window_response,
            loop_point_response,
            output_response != 'diagnose',
            issues,
            direct_key_pressure_response=direct_key_pressure_response,
            controller_trigger_response=controller_trigger_response,
        )
        opcodes, velocity_curve = region_data or ([], [])
        written = {o.name for o in opcodes}
        for field, opcode in (
            ('delay_seconds', 'delay_random'),
            ('offset_frames', 'offset_random'),
            ('gain_db', 'amp_random'),
            ('pitch_cents', 'pitch_random'),
        ):
            if (value := getattr(slot.variation, field)) and opcode not in written:
                _issue(
                    issues,
                    f'body.slots[{i}].variation.{field}',
                    value,
                    'Pass variation_response=portable_seeded to accept native draws'
                    if variation_response == 'diagnose'
                    else 'Variation falls outside the portable SFZ export profile',
                )
        release_history = (
            slot.trigger == enums.TriggerKind.release
            and release_key_response == 'sfizz_live'
        ) or (
            slot.trigger == enums.TriggerKind.logical_release
            and note_off_selection
            and instrument.body.logical_release_at_note_off
        )
        conditions = _keyswitch_opcodes(
            slot,
            articulations,
            switches,
            i,
            issues,
            release_history,
            sfizz_changes=controller_trigger_response == 'sfizz_changes',
        )
        conditions.extend(
            _controller_conditions(
                slot,
                controllers,
                pressure_control,
                program_control,
                i,
                issues,
                release_history,
            )
        )
        if (key_pressure := slot.key_pressure) is not None:
            bounds = _condition_range(key_pressure.minimum, key_pressure.maximum)
            if (
                polyphonic_pressure
                and bounds is not None
                and (slot.trigger == enums.TriggerKind.start or release_history)
            ):
                low, high = bounds
                conditions.extend(
                    [
                        Opcode(name='lopolyaft', value=str(low)),
                        Opcode(name='hipolyaft', value=str(high)),
                    ]
                )
            else:
                _issue(
                    issues,
                    f'body.slots[{i}].key_pressure',
                    key_pressure,
                    'SFZ polyphonic pressure needs a MIDI binding and a 7-bit '
                    'range on a note or profiled release',
                )
        fades = _crossfade_opcodes(
            slot, f'body.slots[{i}]', controllers, cc_crossfade_response, issues
        )
        if region_data is None:
            continue
        velocity_curves.append(velocity_curve)
        if not isinstance(slot, GeneratedSampleSlot) and slot.onset_grid is not None:
            opcodes.extend(
                _sample_sync_opcodes(
                    slot.onset_grid,
                    sample_sync_response,
                    f'body.slots[{i}].onset_grid',
                    issues,
                )
            )
        opcodes.extend(sends.get(slot.name, []))
        if slot.voice_pool is not None and slot.voice_pool in limits:
            opcodes.append(Opcode(name='polyphony', value=str(limits[slot.voice_pool])))
            if polyphony_overflow == 'oldest_release':
                opcodes.append(Opcode(name='off_mode', value='normal'))
        opcodes.extend(note_pool_opcodes.get(slot.name, []))
        sticky_bounds = {
            o.name: int(o.value)
            for o in conditions
            if o.name in ('sw_last', 'sw_lolast', 'sw_hilast')
        }
        if 'sw_last' in sticky_bounds:
            emitted_switches.add(sticky_bounds['sw_last'])
        elif sticky_bounds:
            emitted_switches.update(
                range(sticky_bounds['sw_lolast'], sticky_bounds['sw_hilast'] + 1)
            )
        has_switch_condition |= any(
            o.name in ('sw_last', 'sw_lolast', 'sw_down', 'sw_up') for o in conditions
        )
        opcodes.extend(conditions)
        opcodes.extend(fades)
        metadata = '// recs:slot ' + _json(
            {
                'name': slot.name,
                'title': slot.title,
                'description': slot.description,
                'tags': slot.tags,
            }
        )
        regions.append(
            [metadata, '<region>', *(f'{o.name}={o.value}' for o in opcodes)]
        )
    if not regions:
        _issue(
            issues,
            'body.slots',
            instrument.body.slots,
            'No slot can be represented as an SFZ region',
        )
        return SfzExportResult(
            contents='// Generated by safaz\n',
            unimplemented=list(dict.fromkeys(issues)),
        )
    lines = [
        '// Generated by safaz',
        '// recs:instrument '
        + _json(
            {
                'version': 2,
                'title': instrument.title,
                'description': instrument.description,
                'tags': instrument.tags,
            }
        ),
    ]
    if articulations is not None:
        if (
            switches is None
            or not has_switch_condition
            or emitted_switches != set(switches.values())
        ):
            _issue(
                issues,
                'body.settings.articulations',
                articulations,
                'SFZ requires a contiguous consumed switch range '
                'and a region for each sticky switch. Unassigned keys must '
                'match the selected controller trigger profile',
            )
        if switches is not None and has_switch_condition:
            keys = [k.key for k in articulations.keys]
            global_lines.extend([f'sw_lokey={min(keys)}', f'sw_hikey={max(keys)}'])
            if (
                articulations.default is not None
                and (key := switches[articulations.default]) in emitted_switches
            ):
                global_lines.append(f'sw_default={key}')
    if control_lines:
        lines.extend(['', '<control>', *control_lines])
    for effect in effects:
        lines.extend(['', *effect])
    for index, values in curves.items():
        if values is None:
            continue
        lines.extend(['', '<curve>', f'curve_index={index}'])
        lines.extend(f'v{i:03d}={_number_text(v)}' for i, v in enumerate(values))
    # Keep explicit knots for fractional velocities. Only a curve shared by
    # every emitted region can safely be inherited from the global header.
    first = velocity_curves[0]
    if len(regions) > 1 and first and all(c == first for c in velocity_curves):
        global_lines.extend(_velocity_lines(first))
    else:
        for region, points in zip(regions, velocity_curves, strict=True):
            region.extend(_velocity_lines(points))
    if global_lines:
        lines.extend(['', '<global>', *global_lines])
    if bend_control is not None and not any(
        line.startswith('bend_up=') for region in regions for line in region
    ):
        _issue(
            issues, 'midi_binding', bend_control, 'No region can export the MIDI bend'
        )
    generator_pressure: set[LfoControlInput] = set()
    if pressure_control is not None or polyphonic_pressure:
        for region in regions:
            for line in region:
                opcode = line.partition('=')[0]
                if (lfo := lfo_parameter_control(opcode)) and isinstance(lfo[3], str):
                    generator_pressure.add(lfo[3])
                elif (
                    (flex := FLEX_ENVELOPE.fullmatch(opcode))
                    and (depth := FLEX_DEPTH_CC.fullmatch(flex[2]))
                    and depth[2] == 'oncc'
                ):
                    generator_pressure.add(pressure_cc_control(int(depth[3])))
    if (
        pressure_control is not None
        and 'chanaft' not in generator_pressure
        and not any(
            line.startswith(
                (
                    'lochanaft=',
                    'cutoff_chanaft=',
                    'cutoff2_chanaft=',
                    f'on_locc{CHANNEL_PRESSURE_CC}=',
                    *(
                        f'{t}_oncc{CHANNEL_PRESSURE_CC}='
                        for t in DIRECT_PRESSURE_TARGETS
                    ),
                )
            )
            for region in regions
            for line in region
        )
    ):
        _issue(
            issues,
            'midi_binding',
            pressure_control,
            'No region can export the MIDI channel pressure binding',
        )
    if (
        polyphonic_pressure
        and 'polyaft' not in generator_pressure
        and not any(
            line.startswith(
                (
                    'lopolyaft=',
                    'cutoff_polyaft=',
                    'cutoff2_polyaft=',
                    f'on_locc{POLYPHONIC_PRESSURE_CC}=',
                    *(
                        f'{t}_oncc{POLYPHONIC_PRESSURE_CC}='
                        for t in DIRECT_PRESSURE_TARGETS
                    ),
                )
            )
            for region in regions
            for line in region
        )
    ):
        _issue(
            issues,
            'midi_binding',
            polyphonic_pressure,
            'No region can export the MIDI polyphonic pressure binding',
        )
    for region in regions:
        lines.append('')
        lines.extend(region)
    lines.append('')
    return SfzExportResult(
        contents='\n'.join(lines), unimplemented=list(dict.fromkeys(issues))
    )


def _instrument_issues(
    document: SampleInstrumentScore,
    issues: list[UnimplementedFeature],
    *,
    sostenuto: bool,
) -> None:
    instrument = document.body.settings
    if document.body.pan_law != processing.PanLaw.sfizz:
        _issue(
            issues,
            'body.pan_law',
            document.body.pan_law,
            'SFZ playback uses the sfizz pan convention, not the native pan law',
        )
    if instrument.voice_policy is not None:
        _issue(
            issues,
            'body.settings.voice_policy',
            instrument.voice_policy,
            'Voice policy has no exact SFZ conversion',
        )
    for i, parameter in enumerate(document.parameters):
        _issue(
            issues,
            f'parameters[{i}]',
            parameter,
            'Public parameter exports have no SFZ conversion',
        )
    if instrument.selections:
        for i, value in enumerate(instrument.selections):
            _issue(
                issues,
                f'body.settings.selections[{i}]',
                value,
                'SFZ alternate-selection behavior is not represented',
            )
    if not sostenuto and instrument.sustain != selection.Sustain(control='sustain'):
        _issue(
            issues,
            'body.settings.sustain',
            instrument.sustain,
            'SFZ only provides its implicit canonical sustain-pedal behavior',
        )
    _sound_issues(instrument, 'body.settings', issues)


def _sound_issues(
    settings: processing.SoundSettings,
    path: str,
    issues: list[UnimplementedFeature],
) -> None:
    for name, value in settings.envelfos.items():
        _issue(
            issues,
            f'{path}.envelfos.{name}',
            value,
            'Instrument envelfos have no implemented SFZ conversion',
        )
    for i, value in enumerate(settings.modulation.routes):
        _issue(
            issues,
            f'{path}.modulation.routes[{i}]',
            value,
            'Instrument-wide modulation has no exact SFZ region conversion',
        )


def _region(
    document: SampleInstrumentScore,
    slot: Slot,
    index: int,
    groups: dict[str, int],
    victims: dict[str, ChokeTarget],
    controllers: dict[str, int],
    bend_control: str | None,
    pressure_control: str | None,
    key_pressure_control: str | None,
    curves: ExportControllerCurves,
    cc_crossfade_response: CcCrossfadeResponse,
    lfo_rate_response: LfoRateResponse,
    lfo_depth_response: LfoDepthResponse,
    lfo_beat_response: LfoBeatResponse,
    sequence_counter: Literal['reject', 'all_note_ons'],
    seeded_variation: bool,
    sfizz_reverse_coordinates: bool,
    hold_sample_end: bool,
    sample_count_response: SampleCountResponse,
    generated_source_response: GeneratedSourceResponse,
    sample_window_response: SampleWindowResponse,
    loop_point_response: LoopPointResponse,
    route_stereo_pairs: bool,
    issues: list[UnimplementedFeature],
    *,
    direct_key_pressure_response: DirectKeyPressureResponse,
    controller_trigger_response: Literal['portable_message', 'sfizz_changes'],
) -> tuple[list[Opcode], list[modulation.Point]] | None:
    path = f'body.slots[{index}]'
    control = _control_trigger_export(
        document,
        slot,
        controllers,
        path,
        issues,
        bend_control=bend_control,
        pressure_control=pressure_control,
        key_pressure_control=key_pressure_control,
        sfizz_changes=controller_trigger_response == 'sfizz_changes',
        sfizz_reverse_coordinates=sfizz_reverse_coordinates,
        allow_cc_fades=cc_crossfade_response == 'sfizz_endpoints',
        seeded_variation=seeded_variation,
    )
    if slot.control_trigger is not None and not control:
        _filter_opcodes(document, slot, path, issues, controllers, {})
        _slot_issues(slot, path, issues)
        return None
    sample_slice = None
    pitched_source = False
    oscillator_phase: float | None = None
    oscillator_multi: int | None = None
    oscillator_detune: float | None = None
    oscillator_depth: float | None = None
    oscillator_mode: int | None = None
    if isinstance(slot, GeneratedSampleSlot):
        if slot.random_phase and generated_source_response not in (
            'portable_band_limited',
            'portable_noise',
        ):
            _issue(
                issues,
                f'{path}.random_phase',
                slot.random_phase,
                'Random oscillator phase requires '
                'generated_source_response="portable_band_limited"',
            )
            return None
        if isinstance(
            slot.source, (BandLimitedSource, UnisonSource, OscillatorPairSource)
        ) and generated_source_response not in (
            'portable_band_limited',
            'portable_noise',
        ):
            _issue(
                issues,
                f'{path}.source',
                slot.source,
                'Generated SFZ waveform requires '
                'generated_source_response="portable_band_limited"',
            )
            return None
        if (
            isinstance(slot.source, NoiseSource)
            and generated_source_response != 'portable_noise'
        ):
            _issue(
                issues,
                f'{path}.source',
                slot.source,
                'Generated SFZ noise requires '
                'generated_source_response="portable_noise"',
            )
            return None
        if generated_source_response == 'diagnose':
            _issue(
                issues,
                f'{path}.source',
                slot.source,
                'Generated SFZ samples require '
                'generated_source_response="sfizz_fixed_phase"',
            )
            return None
        if isinstance(
            slot.source,
            (SineSource, BandLimitedSource, UnisonSource, OscillatorPairSource),
        ):
            pitched_source = True
            waveform = (
                'sine' if isinstance(slot.source, SineSource) else slot.source.waveform
            )
            sample = f'*{waveform}'
            oscillator_phase = slot.source.phase_cycles
            if waveform == 'sine':
                oscillator_phase = shift_sine_phase(oscillator_phase)
                if shift_sine_phase(oscillator_phase) != slot.source.phase_cycles:
                    _issue(
                        issues,
                        f'{path}.source.phase_cycles',
                        slot.source.phase_cycles,
                        'Sine phase has no exact SFZ round trip',
                    )
                    return None
            if isinstance(slot.source, UnisonSource):
                oscillator_multi = len(slot.source.voices)
                oscillator_detune = -slot.source.voices[1].detune_cents
                if oscillator_multi < 3 or slot.source.voices != sfizz_unison_voices(
                    oscillator_multi, oscillator_detune
                ):
                    _issue(
                        issues,
                        f'{path}.source.voices',
                        slot.source.voices,
                        'Unison voices do not match the SFZ detune and stereo gains',
                    )
                    return None
            elif isinstance(slot.source, OscillatorPairSource):
                if slot.source.stereo and slot.source.mode == 'ring':
                    _issue(
                        issues,
                        f'{path}.source.stereo',
                        True,
                        'SFZ ring modulation has mono source routing',
                    )
                    return None
                oscillator_multi = 3 if slot.source.stereo else 2
                oscillator_mode = 2 if slot.source.mode == 'frequency' else 0
                oscillator_detune = slot.source.modulator_detune_cents
                oscillator_depth = next(
                    (
                        d
                        for d in nearby_values(100 * slot.source.depth)
                        if 0 <= d <= 10000 and d / 100 == slot.source.depth
                    ),
                    None,
                )
                if oscillator_depth is None:
                    _issue(
                        issues,
                        f'{path}.source.depth',
                        slot.source.depth,
                        'Oscillator pair depth has no exact SFZ percent round trip',
                    )
                    return None
        elif isinstance(slot.source, NoiseSource):
            noise_sample = next(
                (
                    n
                    for n, s in NOISE_SOURCES.items()
                    if (s.distribution, s.peak)
                    == (slot.source.distribution, slot.source.peak)
                ),
                None,
            )
            if noise_sample is None:
                _issue(
                    issues,
                    f'{path}.source',
                    slot.source,
                    'Generated noise level has no exact SFZ generator mapping',
                )
                return None
            sample = noise_sample
            oscillator_multi = 3 if slot.source.stereo else None
        elif isinstance(slot.source, SilenceSource):
            sample = '*silence'
        else:
            _issue(
                issues,
                f'{path}.source',
                slot.source,
                f'Generated source {slot.source.kind!r} has no SFZ representation',
            )
            return None
        if slot.random_phase:
            oscillator_phase = -1.0
        source_channels = len(generated_input_channels(slot.source))
    else:
        sample_slice = next(s for s in document.body.slices if s.name == slot.slice)
        asset = next(a for a in document.assets if a.name == sample_slice.asset)
        if not isinstance(asset.location, RelativeFileLocation):
            _issue(
                issues,
                f'{path}.sample',
                asset.location,
                'SFZ export requires a relative-file sample location',
            )
            return None
        sample = asset.location.path
        source_channels = len(asset.audio.channels)
    outputs = next(
        p.stream.channels for p in document.outputs if isinstance(p.stream, AudioType)
    )
    pair = None
    spatial = None
    baked_pairs = route_stereo_pairs and outputs != ['left', 'right']
    if baked_pairs:
        if (
            valid_stereo_pairs(outputs)
            and document.body.pan_law == processing.PanLaw.sfizz
        ):
            stereo = source_channels == 2
            if (
                source_channels in (1, 2)
                and _has_spatial_processing(document, slot, stereo)
                and (
                    start := processing.spatial_pair_start(
                        outputs, slot.channels, stereo=stereo
                    )
                )
                is not None
            ):
                pair = start // 2
            elif (
                source_channels in (1, 2)
                and (
                    controls := stereo_pair_opcodes(
                        slot.channels, outputs, stereo=source_channels == 2
                    )
                )
                is not None
            ):
                pair, width, pan, position = controls
                spatial = width, pan, position
        if pair is None:
            _issue(
                issues,
                f'{path}.channels',
                slot.channels,
                'SFZ stereo-pair export requires representable dry routes to one pair',
            )
    else:
        try:
            expected_channels = _channel_routes(source_channels, outputs)
        except ValueError:
            expected_channels = []
        if (
            slot.channels != expected_channels
            and source_channels == 2
            and expected_channels
            and document.body.pan_law == processing.PanLaw.sfizz
            and not (document.body.settings.processing.pan or slot.processing.pan)
        ):
            spatial = stereo_opcodes(slot.channels)
        if slot.channels != expected_channels and spatial is None:
            _issue(
                issues,
                f'{path}.channels',
                slot.channels,
                'Custom channel routing has no SFZ conversion',
            )
    sample_safe = sample_slice is None or _safe_sample(sample)
    if not sample_safe:
        _issue(
            issues,
            f'{path}.sample',
            sample,
            'Sample reference contains syntax that is unsafe in portable SFZ',
        )
    mapping_eligible = _mapping_eligible(
        slot.mapping, path, issues, pitched_source=pitched_source
    )
    if not sample_safe or not mapping_eligible:
        _diagnose_omitted_slot(
            document,
            slot,
            path,
            controllers,
            bend_control,
            pressure_control,
            key_pressure_control,
            cc_crossfade_response,
            sfizz_reverse_coordinates,
            sample_window_response,
            loop_point_response,
            issues,
            pitched_source=pitched_source,
        )
        return None

    opcodes = [Opcode(name='sample', value=sample)]
    if oscillator_phase is not None:
        opcodes.append(
            Opcode(name='oscillator_phase', value=_number_text(oscillator_phase))
        )
    if oscillator_multi is not None:
        opcodes.append(Opcode(name='oscillator_multi', value=str(oscillator_multi)))
    if oscillator_detune is not None:
        opcodes.append(
            Opcode(name='oscillator_detune', value=_number_text(oscillator_detune))
        )
    if oscillator_mode is not None:
        opcodes.append(Opcode(name='oscillator_mode', value=str(oscillator_mode)))
    if oscillator_depth is not None:
        opcodes.append(
            Opcode(name='oscillator_mod_depth', value=_number_text(oscillator_depth))
        )
    if pair:
        opcodes.append(Opcode(name='output', value=str(pair)))
    if spatial is not None:
        width, pan, position = spatial
        if width != 1 or not baked_pairs:
            opcodes.append(Opcode(name='width', value=_number_text(100 * width)))
        if pan:
            opcodes.append(Opcode(name='pan', value=_number_text(100 * pan)))
        if position:
            opcodes.append(Opcode(name='position', value=_number_text(100 * position)))
    if slot.title is not None and _safe_value(slot.title):
        opcodes.insert(0, Opcode(name='region_label', value=slot.title))
    if slot.trigger != enums.TriggerKind.control:
        opcodes.extend(_mapping(slot.mapping, pitched_source=pitched_source))
    opcodes.extend(control)
    if slot.sequence is not None:
        if slot.sequence.length > 100:
            _issue(
                issues,
                f'{path}.sequence',
                slot.sequence,
                'SFZ sequence requires a length of at most 100',
            )
        else:
            opcodes.extend(
                [
                    Opcode(name='seq_length', value=str(slot.sequence.length)),
                    Opcode(name='seq_position', value=str(slot.sequence.position)),
                ]
            )
            if sequence_counter == 'reject' and not control:
                _issue(
                    issues,
                    f'{path}.sequence',
                    slot.sequence,
                    'Pass sequence_counter=all_note_ons to accept the SFZ counter rule',
                )
    opcodes.extend(_random_range_opcodes(slot.random_range))
    if not control:
        opcodes.extend(_trigger_opcodes(slot, path, issues))
    opcodes.extend(_choking(slot, groups, victims))
    opcodes.extend(
        _playback_opcodes(
            document,
            slot,
            path,
            issues,
            sfizz_reverse_coordinates,
            sample_count_response,
            sample_window_response,
            loop_point_response,
            controllers,
        )
    )
    seeded_variation &= slot.trigger == enums.TriggerKind.start
    if seeded_variation:
        opcodes.extend(_playback_variation_opcodes(document, slot, sample_slice))
    opcodes.extend(
        _processing_opcodes(
            document,
            slot,
            path,
            issues,
            seeded_variation,
            pitched_source=pitched_source,
        )
    )
    lfo_rates: dict[str, list[Opcode]] = {}
    lfo_inputs: dict[str, LfoControlInput] = dict(controllers)
    if pressure_control is not None:
        lfo_inputs[pressure_control] = 'chanaft'
    if key_pressure_control is not None:
        lfo_inputs[key_pressure_control] = 'polyaft'
    if lfo_rate_response != 'diagnose' and slot.trigger == enums.TriggerKind.start:
        slot, lfo_rates = _lfo_rate_export(
            slot,
            lfo_inputs,
            _output_rate(document),
            curves,
            callback_key_pressure=direct_key_pressure_response == 'sfizz_callback',
            callback_cc=lfo_rate_response == 'sfizz_callback',
        )
    lfo_beats: dict[str, Opcode] = {}
    if lfo_beat_response == 'portable_transport':
        slot, lfo_beats = _lfo_beat_export(slot)
    envelopes, envelope_routes = _envelope_opcodes(
        document, slot, path, issues, controllers
    )
    opcodes.extend(envelopes)
    hold = slot.playback.end_hold_release_time_constant_seconds
    imported_hold = (
        FAST_RELEASE_TIME_CONSTANT
        if hold_sample_end
        and sample_slice is not None
        and (
            slot.trigger == enums.TriggerKind.start
            and slot.control_trigger is None
            or controller_trigger_response == 'sfizz_changes'
            and slot.control_trigger is not None
        )
        and (slot.playback.direction or document.body.settings.playback.direction)
        != enums.Direction.mirror
        and any(o.name == 'ampeg_release' for o in envelopes)
        and can_hold_sample_end(
            slot.playback.mode or document.body.settings.playback.mode,
            slot.playback,
            sample_slice,
        )
        else None
    )
    if hold != imported_hold:
        _issue(
            issues,
            f'{path}.playback.end_hold_release_time_constant_seconds',
            hold,
            'Held sample end differs from the selected SFZ sample_end_response',
        )
    if (
        not isinstance(slot, GeneratedSampleSlot)
        and (window := slot.source_window) is not None
    ):
        exit_hold = window.loop_exit_release_time_constant_seconds
        imported_exit_hold = (
            FAST_RELEASE_TIME_CONSTANT
            if hold_sample_end
            and window.loop_policy == 'capture_containing_loop'
            and any(o.name == 'ampeg_release' for o in envelopes)
            else None
        )
        if exit_hold != imported_exit_hold:
            _issue(
                issues,
                f'{path}.source_window.loop_exit_release_time_constant_seconds',
                exit_hold,
                'Held loop exit differs from the selected SFZ sample_end_response',
            )
    if slot.trigger != enums.TriggerKind.start:
        lfo_depth_response = 'diagnose'
    filters, filter_routes, generators = _filter_opcodes(
        document,
        slot,
        path,
        issues,
        controllers,
        curves,
        pressure_control,
        key_pressure_control,
        allow_zero_lfo_rate=f'sfz-{LEGACY_LFO_SOURCES["fillfo"]}' in lfo_rates,
        lfo_depth_response=lfo_depth_response,
        lfo_inputs=lfo_inputs,
    )
    opcodes.extend(o for o in filters if o not in envelopes)
    equalizer, eq_routes, eq_generators = _eq_opcodes(
        document,
        slot,
        path,
        issues,
        controllers,
        curves,
        lfo_depth_response=lfo_depth_response,
        lfo_inputs=lfo_inputs,
    )
    opcodes.extend(o for o in equalizer if o not in filters and o not in envelopes)
    generators.update(eq_generators)
    modulation_opcodes, velocity_curve = _modulation_opcodes(
        document,
        slot,
        path,
        issues,
        filter_routes + envelope_routes + eq_routes,
        generators,
        controllers,
        bend_control,
        curves,
        cc_crossfade_response,
        pressure_control=pressure_control,
        key_pressure_control=key_pressure_control,
        direct_key_pressure_response=direct_key_pressure_response,
        lfo_depth_response=lfo_depth_response,
        active_lfo_rates=lfo_rates.keys(),
        beat_lfos=lfo_beats.keys(),
        lfo_inputs=lfo_inputs,
    )
    opcodes.extend(
        o
        for o in modulation_opcodes
        if o not in filters and o not in equalizer and o not in envelopes
    )
    for reference, rate_opcodes in lfo_rates.items():
        if reference in generators:
            opcodes.extend(rate_opcodes)
        else:
            _issue(
                issues,
                f'{path}.envelfos.{reference}',
                slot.envelfos[reference],
                'SFZ rate CCs require an exported LFO',
            )
    opcodes.extend(o for r, o in lfo_beats.items() if r in generators)
    _slot_issues(slot, path, issues, generators)
    return opcodes, velocity_curve


def _diagnose_omitted_slot(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    controllers: dict[str, int],
    bend_control: str | None,
    pressure_control: str | None,
    key_pressure_control: str | None,
    cc_crossfade_response: CcCrossfadeResponse,
    sfizz_reverse_coordinates: bool,
    sample_window_response: SampleWindowResponse,
    loop_point_response: LoopPointResponse,
    issues: list[UnimplementedFeature],
    *,
    pitched_source: bool,
) -> None:
    _trigger_opcodes(slot, path, issues)
    _playback_opcodes(
        document,
        slot,
        path,
        issues,
        sfizz_reverse_coordinates,
        'portable_one_shot',
        sample_window_response,
        loop_point_response,
        controllers,
    )
    instrument = document.body.settings.processing
    local = slot.processing
    if (
        not pitched_source
        and not slot.mapping.pitch_tracking
        and slot.mapping.reference_pitch_hz is not None
    ):
        _issue(
            issues,
            f'{path}.mapping.reference_pitch_hz',
            slot.mapping.reference_pitch_hz,
            'An untracked SFZ region cannot retain a reference pitch as metadata',
        )
    if (instrument.pan + local.pan) and (
        instrument.stereo_balance + local.stereo_balance
    ):
        _issue(
            issues,
            f'{path}.processing',
            local,
            'One SFZ pan opcode cannot distinguish simultaneous pan and balance',
        )
    _, eq_routes, eq_generators = _eq_opcodes(
        document, slot, path, issues, controllers, {}
    )
    _, envelope_routes = _envelope_opcodes(document, slot, path, issues, controllers)
    _, filter_routes, generators = _filter_opcodes(
        document,
        slot,
        path,
        issues,
        controllers,
        {},
        pressure_control,
        key_pressure_control,
    )
    generators.update(eq_generators)
    _modulation_opcodes(
        document,
        slot,
        path,
        issues,
        filter_routes + envelope_routes + eq_routes,
        generators,
        controllers,
        bend_control,
        {},
        cc_crossfade_response,
        pressure_control=pressure_control,
    )
    _slot_issues(slot, path, issues, generators)


def _mapping_eligible(
    mapping: playback.Mapping,
    path: str,
    issues: list[UnimplementedFeature],
    *,
    pitched_source: bool = False,
) -> bool:
    valid = True
    if not 0 <= mapping.lowest_key <= mapping.highest_key <= 127:
        _issue(
            issues,
            f'{path}.mapping',
            mapping,
            'SFZ key bounds must be within 0 through 127',
        )
        valid = False
    for field in ('minimum_velocity', 'maximum_velocity'):
        value = getattr(mapping, field)
        if _velocity_number(value) is None:
            _issue(
                issues,
                f'{path}.mapping.{field}',
                value,
                'SFZ velocity bounds must be exact integer multiples of 1/127',
            )
            valid = False
    if mapping.event_key is not None:
        _issue(
            issues,
            f'{path}.mapping.event_key',
            mapping.event_key,
            'SFZ sustain event-key mappings require an external input binding',
        )
        valid = False
    key = _pitch_key(mapping.reference_pitch_hz)
    if (mapping.pitch_tracking or pitched_source) and key is None:
        _issue(
            issues,
            f'{path}.mapping.reference_pitch_hz',
            mapping.reference_pitch_hz,
            'Reference pitch has no in-range SFZ pitch key center',
        )
        valid = False
    elif (
        pitched_source
        and key is not None
        and (mapping.reference_pitch_hz != 440.0 * 2 ** ((key - 69) / 12))
    ):
        _issue(
            issues,
            f'{path}.mapping.reference_pitch_hz',
            mapping.reference_pitch_hz,
            'Generated oscillator export requires a 12-TET reference pitch',
        )
        valid = False
    return valid


def _mapping(
    mapping: playback.Mapping, *, pitched_source: bool = False
) -> list[Opcode]:
    result = [
        Opcode(name='lokey', value=str(mapping.lowest_key)),
        Opcode(name='hikey', value=str(mapping.highest_key)),
        Opcode(name='lovel', value=str(_velocity_number(mapping.minimum_velocity))),
        Opcode(name='hivel', value=str(_velocity_number(mapping.maximum_velocity))),
    ]
    if mapping.pitch_tracking or pitched_source:
        assert mapping.reference_pitch_hz is not None
        assert (key := _pitch_key(mapping.reference_pitch_hz)) is not None
        result.append(Opcode(name='pitch_keycenter', value=str(key)))
    if not mapping.pitch_tracking:
        result.append(Opcode(name='pitch_keytrack', value='0'))
    return result


def _random_range_opcodes(value: selection.RandomRange | None) -> list[Opcode]:
    if value is None:
        return []
    return [
        Opcode(name='lorand', value=str(value.minimum)),
        Opcode(name='hirand', value=str(value.maximum)),
    ]


def _trigger_opcodes(
    slot: Slot, path: str, issues: list[UnimplementedFeature]
) -> list[Opcode]:
    values = {
        enums.TriggerKind.start: None,
        enums.TriggerKind.release: 'release_key',
        enums.TriggerKind.logical_release: 'release',
    }
    if slot.trigger in values:
        value = values[slot.trigger]
        opcodes = [Opcode(name='trigger', value=value)] if value else []
        if slot.logical_release_without_attack:
            opcodes.append(Opcode(name='rt_dead', value='on'))
        return opcodes
    _issue(
        issues,
        f'{path}.trigger',
        slot.trigger,
        'Sustain-transition triggers require an external SFZ input binding',
    )
    return []


def _pedal_opcodes(
    settings: SampleSettings,
    controllers: dict[str, int],
    callback_release: bool,
    issues: list[UnimplementedFeature],
) -> list[str]:
    if (sostenuto := settings.sostenuto) is None:
        return []
    number = controllers.get(sostenuto.control)
    if (
        not callback_release
        or number is None
        or number in PEDAL_RESERVED_CCS
        or not 0 <= number < 120
    ):
        _issue(
            issues,
            'body.settings.sostenuto',
            sostenuto,
            'SFZ sostenuto requires callback release selection and a distinct MIDI CC',
        )
        return []
    sustain = settings.sustain
    sustain_number = controllers.get(sustain.control) if sustain is not None else None
    if (
        sustain is None
        or sustain_number is None
        or not 0 <= sustain_number < 120
        or sustain_number in PEDAL_RESERVED_CCS
        or sustain_number == number
    ):
        _issue(
            issues,
            'body.settings.sustain',
            sustain,
            'SFZ sustain requires a distinct MIDI CC without implicit gain or pan',
        )
        return []
    sustain_low = _velocity_number(sustain.threshold)
    sostenuto_low = _velocity_number(sostenuto.threshold)
    if sustain_low is None or sostenuto_low is None:
        _issue(
            issues,
            'body.settings.sostenuto',
            sostenuto,
            'SFZ shared pedal export requires whole MIDI thresholds',
        )
        return []
    return [
        f'{name}={value}'
        for name, value, default in (
            ('sustain_cc', sustain_number, 64),
            ('sustain_lo', sustain_low, 1),
            ('sostenuto_cc', number, 66),
            ('sostenuto_lo', sostenuto_low, 1),
        )
        if value != default
    ]


def _midi_export(
    document: SampleInstrumentScore,
    binding: PerformanceBindingScore | None,
    issues: list[UnimplementedFeature],
) -> tuple[
    dict[str, int], str | None, str | None, str | None, bool, list[str], list[str]
]:
    settings = document.body.settings
    if binding is None:
        if settings.controls != {'sustain': controls.ControlDeclaration()}:
            _issue(
                issues,
                'body.settings.controls',
                settings.controls,
                'Named instrument controls require an external SFZ input binding',
            )
        return {}, None, None, None, False, [], []
    midi = binding.body.midi[0]
    channels = sorted(midi.channels)
    if (
        len(binding.body.midi) != 1
        or channels != list(range(channels[0], channels[-1] + 1))
        or midi.tuning is not None
        or len({c.control for c in midi.controllers}) != len(midi.controllers)
        or not any(c.number == 64 for c in midi.controllers)
        or any(
            (c.minimum, c.maximum) != (0, 1)
            or (c.number == 64) != (c.control == 'sustain')
            for c in midi.controllers
        )
    ):
        _issue(
            issues,
            'midi_binding',
            binding,
            'SFZ needs contiguous MIDI channels and unscaled CC bindings',
        )
        return {}, None, None, None, False, [], []
    numbers = {c.control: c.number for c in midi.controllers}
    if settings.key_pressure_control is not None and (
        settings.key_pressure_control in numbers
        or settings.key_pressure_control == midi.channel_pressure
        or (
            midi.pitch_bend is not None
            and settings.key_pressure_control == midi.pitch_bend.control
        )
    ):
        _issue(
            issues,
            'midi_binding',
            settings.key_pressure_control,
            'SFZ key pressure must be separate from other MIDI controls',
        )
        return {}, None, None, None, False, [], []
    bend_control = None
    if (bend := midi.pitch_bend) is not None:
        if (
            bend != MidiPitchBend(control=bend.control)
            or settings.controls.get(bend.control)
            != controls.ControlDeclaration(polarity='bipolar')
            or bend.control in numbers
        ):
            _issue(
                issues,
                'midi_binding',
                bend,
                'SFZ bend needs unscaled bipolar MIDI input',
            )
        else:
            bend_control = bend.control
    pressure_control = midi.channel_pressure
    if pressure_control is not None and (
        settings.controls.get(pressure_control) != controls.ControlDeclaration()
        or pressure_control in numbers
        or pressure_control == bend_control
    ):
        _issue(
            issues,
            'midi_binding',
            pressure_control,
            'SFZ channel pressure needs a separate unipolar control with zero default',
        )
        pressure_control = None
    program_control = midi.program_change
    if program_control is not None and (
        settings.controls.get(program_control) != controls.ControlDeclaration()
        or program_control in numbers
        or program_control
        in (bend_control, pressure_control, settings.key_pressure_control)
    ):
        _issue(
            issues,
            'midi_binding',
            program_control,
            'SFZ programs need a separate unipolar control with zero default',
        )
        program_control = None
    result: dict[str, int] = {}
    defaults: list[str] = []
    for name, declaration in settings.controls.items():
        if name in (
            bend_control,
            pressure_control,
            program_control,
            settings.key_pressure_control,
        ):
            continue
        number = numbers.get(name)
        if name == 'sustain' and declaration == controls.ControlDeclaration():
            if number is not None:
                result[name] = number
            continue
        initial = _velocity_number(declaration.default)
        if (
            number == 10
            and declaration == controls.ControlDeclaration(default=0.5)
            and (
                any(
                    isinstance(b, processing.ControlBinding)
                    and (
                        b.name
                        in (
                            'pitch-cc-10',
                            'volume-cc-10',
                            'cc-xfin-10',
                            'cc-xfout-10',
                            'cutoff-cc-10',
                            'cutoff2-cc-10',
                            'resonance-cc-10',
                            'resonance2-cc-10',
                        )
                        or any(
                            r.source == b.name
                            and (
                                r.target.name.startswith('eq-')
                                or r.target.is_lfo_parameter()
                            )
                            for r in s.modulation.routes
                        )
                    )
                    and b.control == name
                    for s in document.body.slots
                    for b in s.bindings
                )
                or any(
                    c.control == name
                    for s in document.body.slots
                    if s.trigger == enums.TriggerKind.release
                    or (
                        document.body.logical_release_at_note_off
                        and s.trigger == enums.TriggerKind.logical_release
                    )
                    for c in s.control_conditions
                )
            )
        ):
            result[name] = number
            continue
        if (
            number is None
            or initial is None
            or not 0 <= initial <= 127
            or declaration != controls.ControlDeclaration(default=initial / 127)
        ):
            _issue(
                issues,
                f'body.settings.controls.{name}',
                declaration,
                'An SFZ control requires a MIDI CC binding and an exact 7-bit default',
            )
            continue
        result[name] = number
        defaults.append(f'set_cc{number}={initial}')
    for name in numbers.keys() - settings.controls.keys():
        _issue(issues, 'midi_binding', name, 'MIDI CC references an undeclared control')
    global_lines = (
        [f'lochan={channels[0]}', f'hichan={channels[-1]}']
        if (channels[0], channels[-1]) != (1, 16)
        else []
    )
    return (
        result,
        bend_control,
        pressure_control,
        program_control,
        midi.polyphonic_pressure,
        defaults,
        global_lines,
    )


def _controller_conditions(
    slot: Slot,
    controllers: dict[str, int],
    pressure_control: str | None,
    program_control: str | None,
    index: int,
    issues: list[UnimplementedFeature],
    release_history: bool,
) -> list[Opcode]:
    result: list[Opcode] = []
    for i, condition in enumerate(slot.control_conditions):
        if condition.control in (pressure_control, program_control):
            program = condition.control == program_control
            suffix = 'prog' if program else 'chanaft'
            kind = 'program' if program else 'channel pressure'
            bounds = _condition_range(condition.minimum_value, condition.maximum_value)
            if (
                bounds is not None
                and (slot.trigger == enums.TriggerKind.start or release_history)
                and sum(c.control == condition.control for c in slot.control_conditions)
                == 1
            ):
                low, high = bounds
                result.extend(
                    [
                        Opcode(name=f'lo{suffix}', value=str(low)),
                        Opcode(name=f'hi{suffix}', value=str(high)),
                    ]
                )
            else:
                _issue(
                    issues,
                    f'body.slots[{index}].control_conditions[{i}]',
                    condition,
                    f'SFZ {kind} needs one 7-bit range on a note or profiled release',
                )
            continue
        bounds = _controller_range(condition, controllers)
        if (
            bounds is None
            or (
                not release_history
                and slot.trigger
                not in (enums.TriggerKind.start, enums.TriggerKind.control)
            )
            or sum(c.control == condition.control for c in slot.control_conditions) != 1
        ):
            _issue(
                issues,
                f'body.slots[{index}].control_conditions[{i}]',
                condition,
                'SFZ needs one 7-bit range per bound CC on note or control start, '
                'or a release with a matching history profile',
            )
            continue
        number, low, high = bounds
        result.extend(
            [
                Opcode(name=f'locc{number}', value=str(low)),
                Opcode(name=f'hicc{number}', value=str(high)),
            ]
        )
    return result


def _controller_range(
    condition: selection.ControlCondition, controllers: dict[str, int]
) -> tuple[int, int, int] | None:
    number = controllers.get(condition.control)
    maximum = condition.maximum_value
    if number == PITCH_BEND_CC:
        high = math.floor(maximum * 127)
        if maximum != pitch_wheel_trigger_maximum(high):
            return None
        maximum = high / 127
    bounds = _condition_range(condition.minimum_value, maximum)
    return (number, *bounds) if number is not None and bounds is not None else None


def _condition_range(minimum: float, maximum: float) -> tuple[int, int] | None:
    low, high = map(_velocity_number, (minimum, maximum))
    if (
        low is None
        or high is None
        or not 0 <= low <= high <= 127
        or (low / 127, high / 127) != (minimum, maximum)
    ):
        return None
    return low, high


def _control_trigger_export(
    document: SampleInstrumentScore,
    slot: Slot,
    controllers: dict[str, int],
    path: str,
    issues: list[UnimplementedFeature],
    *,
    bend_control: str | None,
    pressure_control: str | None,
    key_pressure_control: str | None,
    sfizz_changes: bool,
    sfizz_reverse_coordinates: bool,
    allow_cc_fades: bool,
    seeded_variation: bool,
) -> list[Opcode]:
    trigger = slot.control_trigger
    if trigger is None:
        return []
    if sfizz_changes and pressure_control is not None:
        controllers = controllers | {pressure_control: CHANNEL_PRESSURE_CC}
    if sfizz_changes and bend_control is not None:
        controllers = controllers | {bend_control: PITCH_BEND_CC}
    if sfizz_changes and key_pressure_control is not None:
        controllers = controllers | {key_pressure_control: POLYPHONIC_PRESSURE_CC}
    bounds = [
        b
        for r in trigger.ranges
        if (b := _controller_range(r, controllers)) is not None
    ]
    key = _pitch_key(trigger.pitch_hz)
    playback_settings = document.body.settings.playback
    playback_mode = slot.playback.mode or playback_settings.mode
    direction = slot.playback.direction or playback_settings.direction
    loop = (
        next(s.loop for s in document.body.slices if s.name == slot.slice)
        if not isinstance(slot, GeneratedSampleSlot)
        else None
    )
    articulations = document.body.settings.articulations
    control_only = slot.trigger == enums.TriggerKind.control
    wheel_triggered = any(n == PITCH_BEND_CC for n, _, _ in bounds)
    routes = [
        r
        for r in slot.modulation.routes
        if not (
            (wheel_triggered or sfizz_changes)
            and _pitch_bend_export(slot, r, bend_control) is not None
            or sfizz_changes
            and allow_cc_fades
            and _cc_fade_export(slot, r, controllers) is not None
        )
    ]
    if (
        len(bounds) != len(trigger.ranges)
        or trigger.value_change_only != sfizz_changes
        or bool(trigger.additional_ranges)
        and not sfizz_changes
        or key is None
        or trigger.velocity != 1
        or trigger.pitch_hz != 440.0 * 2 ** ((key - 69) / 12)
        or playback_mode != enums.PlaybackMode.one_shot
        and not (sfizz_changes and playback_mode == enums.PlaybackMode.while_held)
        or loop is not None
        and (
            not sfizz_changes
            or loop.direction != direction
            or direction == enums.Direction.mirror
            or direction == enums.Direction.backward
            and not sfizz_reverse_coordinates
        )
        or slot.playback.start_delay_seconds
        and not sfizz_changes
        or not control_only
        and not sfizz_changes
        or control_only
        and (
            any(n == POLYPHONIC_PRESSURE_CC for n, _, _ in bounds)
            or slot.mapping
            != playback.Mapping(
                lowest_key=0,
                highest_key=127,
                minimum_velocity=1 / 127,
                pitch_tracking=False,
            )
        )
        or not control_only
        and slot.mapping.pitch_tracking
        and slot.mapping.reference_pitch_hz != trigger.pitch_hz
        or slot.sequence is not None
        and not sfizz_changes
        or slot.random_range is not None
        and not (sfizz_changes and seeded_variation)
        or (slot.articulations or slot.key_conditions)
        and (
            not sfizz_changes
            or len(slot.key_conditions) > 1
            or bool(slot.articulations) == bool(slot.key_conditions)
            or slot.articulations
            and (
                articulations is None
                or any(
                    k.articulation is None and not k.preserve_selection
                    for k in articulations.keys
                )
            )
        )
        or slot.previous_key is not None
        and not sfizz_changes
        or any(
            isinstance(f, crossfade.ControlCrossfade)
            or f.curve == enums.FadeCurve.equal_power
            for f in slot.crossfades
        )
        or routes
        and (
            control_only
            or len(routes) != 1
            or not _amplitude_velocity_route(slot, routes[0])
            or [p.input for p in routes[0].points[:128]]
            != [i / 127 for i in range(128)]
            or not (
                len(routes[0].points) == 128
                and routes[0].points[-1].amount == 1
                or len(routes[0].points) == 129
                and routes[0].points[-2].amount != 1
            )
        )
    ):
        _issue(
            issues,
            f'{path}.control_trigger',
            trigger,
            'SFZ control triggers need 7-bit CC ranges and supported '
            'playback with the matching controller_trigger_response',
        )
        return []
    opcodes = []
    if control_only:
        opcodes.extend(
            [
                Opcode(name='key', value='-1'),
                Opcode(name='pitch_keytrack', value='0'),
            ]
        )
    if control_only or not slot.mapping.pitch_tracking:
        opcodes.append(Opcode(name='pitch_keycenter', value=str(key)))
    if wheel_triggered and len(routes) == len(slot.modulation.routes):
        opcodes.extend(
            [Opcode(name='bend_up', value='0'), Opcode(name='bend_down', value='0')]
        )
    for number, low, high in bounds:
        opcodes.extend(
            [
                Opcode(name=f'on_locc{number}', value=str(low)),
                Opcode(name=f'on_hicc{number}', value=str(high)),
            ]
        )
    return opcodes


def _keyswitch_map(
    articulations: selection.Articulations | None,
    *,
    sfizz_changes: bool,
) -> dict[str, int] | None:
    if articulations is None or articulations.controls or not articulations.keys:
        return None
    keys = sorted(k.key for k in articulations.keys)
    preserve_unassigned = sfizz_changes and bool(articulations.ids)
    if keys != list(range(keys[0], keys[-1] + 1)) or any(
        not k.consume
        or k.behavior != enums.KeyBehavior.latched
        or k.preserve_selection != (preserve_unassigned and k.articulation is None)
        for k in articulations.keys
    ):
        return None
    switches = {
        k.articulation: k.key for k in articulations.keys if k.articulation is not None
    }
    if switches.keys() != set(articulations.ids) or len(switches) != sum(
        k.articulation is not None for k in articulations.keys
    ):
        return None
    return switches


def _keyswitch_opcodes(
    slot: Slot,
    articulations: selection.Articulations | None,
    switches: dict[str, int] | None,
    index: int,
    issues: list[UnimplementedFeature],
    release_history: bool,
    *,
    sfizz_changes: bool,
) -> list[Opcode]:
    path = f'body.slots[{index}]'
    result: list[Opcode] = []
    sticky = slot.articulations
    if (latch := slot.key_latch) is not None:
        press = {e.key: e.enabled for e in latch.press}
        release = {e.key: e.enabled for e in latch.release}
        keys = (
            {k.key for k in articulations.keys} if articulations is not None else set()
        )
        mapped_keys = (
            sorted(switches[a] for a in latch.articulations if a in switches)
            if switches is not None
            else []
        )
        coincident = not latch.articulations and list(press.values()) == [True]
        if (
            articulations is not None
            and switches is not None
            and (
                slot.control_trigger is not None
                or release_history
                or sfizz_changes
                and slot.trigger == enums.TriggerKind.start
            )
            and not slot.articulations
            and not slot.key_conditions
            and (
                not latch.articulations
                or len(mapped_keys) == len(latch.articulations)
                and mapped_keys == list(range(mapped_keys[0], mapped_keys[-1] + 1))
                and all(
                    k.articulation is not None or k.preserve_selection
                    for k in articulations.keys
                )
            )
            and latch.initially_enabled
            == (articulations.default in latch.articulations)
            and (len(press) + bool(latch.articulations) >= 2 or coincident)
            and len(set(press.values())) == len(press)
            and press.keys() <= keys
            and release == {k: not v for k, v in press.items()}
        ):
            sticky = latch.articulations
            result.extend(
                Opcode(name='sw_down' if v else 'sw_up', value=str(k))
                for k, v in sorted(press.items())
            )
            if coincident:
                # Export both opcodes to retain an edge latch on re-import.
                result.append(Opcode(name='sw_up', value=str(next(iter(press)))))
        else:
            _issue(
                issues,
                f'{path}.key_latch',
                latch,
                'SFZ needs combined key switch edges in a shared consumed range',
            )
    if sticky:
        keys = (
            sorted(switches[a] for a in sticky)
            if switches is not None and all(a in switches for a in sticky)
            else []
        )
        if len(keys) == 1:
            result.append(Opcode(name='sw_last', value=str(keys[0])))
        elif keys and keys == list(range(keys[0], keys[-1] + 1)):
            result.extend(
                [
                    Opcode(name='sw_lolast', value=str(keys[0])),
                    Opcode(name='sw_hilast', value=str(keys[-1])),
                ]
            )
        else:
            _issue(
                issues,
                f'{path}.articulations',
                slot.articulations,
                'SFZ requires one continuous sticky keyswitch range per region',
            )
    if slot.key_conditions:
        keys = (
            {k.key for k in articulations.keys} if articulations is not None else set()
        )
        if (
            (
                slot.trigger in (enums.TriggerKind.start, enums.TriggerKind.control)
                or release_history
                and len(slot.key_conditions) == 1
                and not slot.articulations
            )
            and switches is not None
            and all(k.key in keys for k in slot.key_conditions)
            and len({k.pressed for k in slot.key_conditions})
            == len(slot.key_conditions)
        ):
            result.extend(
                Opcode(name='sw_down' if k.pressed else 'sw_up', value=str(k.key))
                for k in slot.key_conditions
            )
        else:
            _issue(
                issues,
                f'{path}.key_conditions',
                slot.key_conditions,
                'SFZ needs a shared consumed switch range '
                'and at most one condition of each kind',
            )
    if slot.previous_key is not None:
        if (
            slot.trigger in (enums.TriggerKind.start, enums.TriggerKind.control)
            or release_history
        ):
            result.append(Opcode(name='sw_previous', value=str(slot.previous_key)))
        else:
            _issue(
                issues,
                f'{path}.previous_key',
                slot.previous_key,
                'SFZ previous-key history requires a note-on region or '
                'a matching release history profile',
            )
    return result


def _polyphony_limits(
    document: SampleInstrumentScore,
    overflow: PolyphonyOverflow,
    timed_choke_response: TimedChokeResponse,
    issues: list[UnimplementedFeature],
) -> dict[str, int]:
    result: dict[str, int] = {}
    expected = (
        enums.VoiceOverflow.release_oldest
        if overflow == 'oldest_release'
        else enums.VoiceOverflow.replace_oldest
    )
    for i, pool in enumerate(document.body.voice_pools):
        members = [s for s in document.body.slots if s.voice_pool == pool.name]
        maximum = pool.policy.maximum_voices
        reason = None
        if (
            pool.policy.overflow != expected
            or pool.policy.same_key != enums.SameKey.stack
        ):
            reason = (
                'SFZ group polyphony requires stacked notes and a matching '
                'overflow profile'
            )
        elif overflow == 'oldest_release' and not is_release_pool(members):
            reason = (
                'SFZ oldest_release requires one release trigger kind and regions '
                'without chokes'
            )
        elif (
            not members
            or len({_choke_signature(s, timed_choke_response) for s in members}) != 1
        ):
            reason = 'SFZ polyphony requires one shared group per used voice pool'
        elif oversized_batch(members, maximum):
            reason = 'SFZ polyphony limit can reject simultaneous region layers'
        else:
            result[pool.name] = maximum
            if overflow == 'diagnose':
                reason = (
                    'Pass polyphony_overflow=oldest_immediate '
                    'to accept the SFZ group retirement rule'
                )
        if reason is not None:
            _issue(issues, f'body.voice_pools[{i}]', pool, reason)
    return result


def _note_pool_opcodes(
    document: SampleInstrumentScore,
    response: Literal['diagnose', 'portable_release'],
    fast_slots: Collection[str],
    issues: list[UnimplementedFeature],
) -> dict[str, list[Opcode]]:
    pools = document.body.note_voice_pools
    if not pools:
        return {}
    members = {n for p in pools for n in p.templates}
    reason = None
    if response == 'diagnose':
        reason = (
            'Pass note_polyphony_response=portable_release to export authored tails'
        )
    elif document.body.voice_pools or any(s.chokes for s in document.body.slots):
        reason = 'SFZ note pools with group limits or chokes need qualification'
    elif oversized_batch([s for s in document.body.slots if s.name in members], 1):
        reason = 'SFZ note pools need at most one pooled region per onset'
    if reason is not None:
        _issue(issues, 'body.note_voice_pools', pools, reason)
        return {}

    result: dict[str, list[Opcode]] = {}
    for index, pool in enumerate(pools):
        if pool.maximum_voices > MAX_NOTE_VOICES:
            _issue(
                issues,
                f'body.note_voice_pools[{index}].maximum_voices',
                pool.maximum_voices,
                f'SFZ note_polyphony supports up to {MAX_NOTE_VOICES}',
            )
            continue
        for name in pool.templates:
            result[name] = [
                Opcode(name='group', value=str(index + 1)),
                Opcode(name='note_polyphony', value=str(pool.maximum_voices)),
                Opcode(
                    name='off_mode', value='fast' if name in fast_slots else 'normal'
                ),
                Opcode(
                    name='note_selfmask',
                    value='off'
                    if pool.victim == enums.NoteVoiceVictim.oldest
                    else 'on',
                ),
            ]
    return result


def _choke_signature(
    slot: Slot, response: TimedChokeResponse
) -> tuple[tuple[str, enums.ChokeMode, float | None], ...]:
    return tuple(
        sorted(
            (c.group, *target)
            for c in slot.chokes
            if (target := _choke_target(c, response)) is not None
        )
    )


def _choke_target(
    choke: selection.Choke, response: TimedChokeResponse
) -> tuple[enums.ChokeMode, float | None] | None:
    if (constant := choke.release_time_constant_seconds) is not None:
        seconds = constant * 9
        if (
            response == 'portable_captured'
            and seconds <= 100
            and seconds / 9 == constant
        ):
            return choke.mode, seconds
        return None
    if choke.mode == enums.ChokeMode.fade:
        seconds = choke.fade_seconds
        if response == 'portable_fade' and seconds is not None and 0 < seconds <= 100:
            return choke.mode, seconds
        return None
    if choke.mode == enums.ChokeMode.immediate and response == 'portable_captured':
        return None
    return choke.mode, None


def _choke_groups(
    document: SampleInstrumentScore,
    limits: dict[str, int],
    response: TimedChokeResponse,
    issues: list[UnimplementedFeature],
) -> tuple[dict[str, int], dict[str, ChokeTarget]]:
    signatures: dict[
        tuple[str | None, tuple[tuple[str, enums.ChokeMode, float | None], ...]], int
    ] = {}
    groups: dict[str, int] = {}
    for slot in document.body.slots:
        pool = slot.voice_pool if slot.voice_pool in limits else None
        signature = _choke_signature(slot, response)
        if pool is not None or signature:
            key = pool, signature
            if key not in signatures:
                signatures[key] = len(signatures) + 1
            groups[slot.name] = signatures[key]
    incoming: dict[str, set[ChokeTarget]] = {}
    for i, slot in enumerate(document.body.slots):
        for j, choke in enumerate(slot.chokes):
            if (target := _choke_target(choke, response)) is None:
                if choke.release_time_constant_seconds is not None:
                    reason = (
                        'Captured choke export requires timed_choke_response='
                        '"portable_captured" and a duration representable '
                        'within 0 to 100 seconds'
                    )
                elif choke.mode == enums.ChokeMode.fade:
                    reason = (
                        'Timed fade export requires timed_choke_response='
                        '"portable_fade" and a duration up to 100 seconds'
                    )
                else:
                    reason = 'Instant choking cannot round-trip under portable_captured'
                _issue(
                    issues,
                    f'body.slots[{i}].chokes[{j}]',
                    choke,
                    reason,
                )
                continue
            incoming.setdefault(choke.group, set()).add((groups[slot.name], *target))
    victims: dict[str, ChokeTarget] = {}
    for group, rules in incoming.items():
        if len(rules) == 1:
            victims[group] = next(iter(rules))
        else:
            for i, slot in enumerate(document.body.slots):
                if slot.choke_group == group:
                    _issue(
                        issues,
                        f'body.slots[{i}].choke_group',
                        group,
                        'SFZ off_by cannot express multiple triggering groups or modes',
                    )
    return groups, victims


def _choking(
    slot: Slot,
    groups: dict[str, int],
    victims: dict[str, ChokeTarget],
) -> list[Opcode]:
    result: list[Opcode] = []
    if slot.name in groups:
        result.append(Opcode(name='group', value=str(groups[slot.name])))
    if slot.choke_group in victims:
        off_by, mode, seconds = victims[slot.choke_group]
        result.append(Opcode(name='off_by', value=str(off_by)))
        if seconds is not None:
            result.append(Opcode(name='off_time', value=_number_text(seconds)))
        else:
            result.append(
                Opcode(
                    name='off_mode',
                    value='fast' if mode == enums.ChokeMode.immediate else 'normal',
                )
            )
    return result


def _playback_opcodes(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    sfizz_reverse_coordinates: bool,
    sample_count_response: SampleCountResponse,
    sample_window_response: SampleWindowResponse,
    loop_point_response: LoopPointResponse,
    controllers: dict[str, int],
) -> list[Opcode]:
    if isinstance(slot, GeneratedSampleSlot):
        return _start_delay_opcodes(slot, path, issues)
    instrument = document.body.settings.playback
    value = slot.playback
    sample_slice = next(s for s in document.body.slices if s.name == slot.slice)
    direction = value.direction if value.direction is not None else instrument.direction
    direction_path = (
        f'{path}.playback.direction'
        if value.direction is not None
        else 'body.settings.playback.direction'
    )
    mode = value.mode if value.mode is not None else instrument.mode
    result: list[Opcode] = []
    if direction == enums.Direction.backward:
        result.append(Opcode(name='direction', value='reverse'))
    elif direction == enums.Direction.mirror:
        _issue(
            issues,
            direction_path,
            direction,
            'Mirror traversal has no exact SFZ direction',
        )
    reversed_stream = (
        sfizz_reverse_coordinates and direction == enums.Direction.backward
    )
    start, end = sample_slice.start_frame, sample_slice.end_frame
    frames = (
        next(a.audio.frames for a in document.assets if a.name == sample_slice.asset)
        if reversed_stream or slot.source_window is not None
        else None
    )
    if reversed_stream:
        assert frames is not None
        start, end = frames - end, frames - start
        if end == 1:
            _issue(
                issues,
                f'{path}.playback',
                sample_slice,
                'Pinned sfizz reserves end=0 for silent regions',
            )
        if end == frames:
            end = None
    window_opcodes: list[Opcode] = []
    if (window := slot.source_window) is not None:
        if not reversed_stream and end == 1:
            _issue(
                issues,
                f'{path}.source_window',
                window,
                'Pinned sfizz reserves end=0 for silent regions',
            )
        if window.empty_policy == 'choke_only' and (
            not (window.offset_depths or window.end_depths)
            or (frames is not None and window.offset_frames >= frames)
        ):
            _issue(
                issues,
                f'{path}.source_window',
                window,
                'Empty SFZ source windows require CC depths and an in-file offset',
            )
        window_opcodes = _source_window_opcodes(
            window,
            start,
            direction,
            sfizz_reverse_coordinates,
            controllers,
            path,
            issues,
            sample_window_response,
        )
        if window.captures_onset and (
            direction == enums.Direction.forward or reversed_stream
        ):
            start += window.offset_frames
    if start:
        result.append(Opcode(name='offset', value=str(start)))
    if end is not None:
        result.append(Opcode(name='end', value=str(_inclusive_end(end))))
    result.extend(window_opcodes)
    if sample_slice.loop is not None:
        loop = sample_slice.loop
        loop_start, loop_end = loop.start_frame, loop.end_frame
        if reversed_stream:
            assert frames is not None
            loop_start, loop_end = frames - loop_end, frames - loop_start
            if loop.direction != enums.Direction.backward:
                _issue(
                    issues,
                    f'{path}.playback.loop.direction',
                    loop.direction,
                    'Pinned sfizz reverse loops traverse backward in the source file',
                )
        result.extend(
            [
                Opcode(
                    name='loop_mode',
                    value=(
                        'loop_continuous'
                        if loop.mode == enums.LoopMode.through_release
                        else 'loop_sustain'
                    ),
                ),
                Opcode(name='loop_start', value=str(loop_start)),
                Opcode(name='loop_end', value=str(_inclusive_end(loop_end))),
            ]
        )
        if loop.repeat_count is not None:
            result.append(Opcode(name='loop_count', value=str(loop.repeat_count)))
        if not reversed_stream and loop.direction != enums.Direction.forward:
            result.append(
                Opcode(
                    name='loop_type',
                    value=(
                        'backward'
                        if loop.direction == enums.Direction.backward
                        else 'alternate'
                    ),
                )
            )
        stream_loop = (
            loop.direction == enums.Direction.backward
            if reversed_stream
            else direction == enums.Direction.forward
            and loop.direction == enums.Direction.forward
        )
        points = slot.loop_point_controls
        if points is not None:
            names = points.start_depths.keys() | points.end_depths.keys()
            reason = None
            if loop_point_response == 'diagnose':
                reason = 'CC loop points require an explicit loop_point_response'
            elif not stream_loop:
                reason = (
                    'Reverse CC loop points require reverse_coordinates="sfizz_stream"'
                )
            elif slot.control_trigger is not None:
                reason = 'CC loop points require an ordinary note-on loop'
            elif loop_point_response == 'sfizz_callback' and (
                loop.mode != enums.LoopMode.through_release
                or loop.repeat_count is not None
            ):
                reason = (
                    'CC loop points with finite wrap counts or sustain release require '
                    'loop_point_response="portable_callback"'
                )
            elif any(not 0 <= controllers.get(n, -1) <= 127 for n in names) or len(
                {controllers[n] for n in names}
            ) != len(names):
                reason = 'CC loop points require distinct 7-bit MIDI bindings'
            elif any(
                abs(depth) > 2**31 - 1
                for depths in (points.start_depths, points.end_depths)
                for depth in depths.values()
            ):
                reason = 'CC loop-point depths exceed pinned sfizz bounds'
            elif points.pre_entry_fade_frames >= 2**31:
                reason = 'CC loop-point fade exceeds pinned sfizz frame bounds'
            if reason is not None:
                _issue(issues, f'{path}.loop_point_controls', points, reason)
                points = None
            else:
                result.extend(
                    Opcode(
                        name=f'loop_{bound}_oncc{controllers[n]}', value=str(depths[n])
                    )
                    for bound, depths in (
                        ('start', points.start_depths),
                        ('end', points.end_depths),
                    )
                    for n in sorted(depths, key=controllers.__getitem__)
                )
        if stream_loop and (points is not None or loop_start or loop.crossfade_frames):
            asset_timebase = next(
                a.audio.timebase
                for a in document.assets
                if a.name == sample_slice.asset
            )
            rate = next(t.rate for t in document.timebases if t.name == asset_timebase)
            sample_rate = rate.numerator / rate.denominator
            clip = loop_start if points is None else None
            default_width = pre_entry_crossfade_frames(
                DEFAULT_CROSSFADE_SECONDS, sample_rate, clip
            )
            width = (
                loop.crossfade_frames
                if points is None
                else points.pre_entry_fade_frames
            )
            seconds = width / sample_rate
            if (
                loop.crossfade_frames
                and loop.crossfade_mode != enums.LoopCrossfadeMode.pre_entry
            ) or (
                points is not None and loop.crossfade_frames != min(loop_start, width)
            ):
                matches = False
            else:
                matches = (
                    pre_entry_crossfade_frames(seconds, sample_rate, clip) == width
                )
                if matches and width != default_width:
                    result.append(
                        Opcode(name='loop_crossfade', value=_number_text(seconds))
                    )
            if not matches:
                _issue(
                    issues,
                    f'{path}.playback.loop.crossfade_frames',
                    width,
                    'Loop crossfade differs from the representable SFZ pre-entry fade',
                )
        elif loop.crossfade_frames:
            _issue(
                issues,
                f'{path}.playback.loop.crossfade_frames',
                loop.crossfade_frames,
                'Loop crossfade frames have no exact implemented SFZ conversion',
            )
    else:
        result.append(
            Opcode(
                name='loop_mode',
                value='one_shot' if mode == enums.PlaybackMode.one_shot else 'no_loop',
            )
        )
    if value.play_count is not None:
        maximum = 2**32 if sample_count_response == 'portable_one_shot' else 2**32 - 1
        if value.play_count > maximum:
            _issue(
                issues,
                f'{path}.playback.play_count',
                value.play_count,
                'SFZ count exceeds its supported range',
            )
        else:
            count = Opcode(name='count', value=str(value.play_count))
            if (
                value.repeat_span_frames is not None
                and mode == enums.PlaybackMode.while_held
            ):
                result.insert(len(result) - 1, count)
            else:
                result.append(count)
    expected_span = (
        sfizz_repeat_span(sample_slice)
        if sample_count_response == 'sfizz_repeat'
        and (value.play_count or 0) > 1
        and slot.trigger in (enums.TriggerKind.start, enums.TriggerKind.control)
        and (slot.control_trigger is None or slot.control_trigger.value_change_only)
        and (direction != enums.Direction.backward or sfizz_reverse_coordinates)
        else None
    )
    if value.repeat_span_frames != expected_span:
        _issue(
            issues,
            f'{path}.playback.repeat_span_frames',
            value.repeat_span_frames,
            'Repeat seam differs from the selected SFZ sample_count_response',
        )
    result.extend(
        _start_delay_opcodes(
            slot,
            path,
            issues,
            one_shot_attack=mode == enums.PlaybackMode.one_shot
            and slot.trigger == enums.TriggerKind.start,
        )
    )
    if value.end_fade_seconds:
        result.append(
            Opcode(name='sample_fadeout', value=_number_text(value.end_fade_seconds))
        )
    return result


def _sample_sync_opcodes(
    grid: OnsetGrid,
    response: SampleSyncResponse,
    path: str,
    issues: list[UnimplementedFeature],
) -> list[Opcode]:
    if response == 'diagnose':
        _issue(
            issues,
            path,
            grid,
            'SFZ sample sync requires sample_sync_response="portable_grid"',
        )
        return []
    period = exact_decimal(grid.period_beats)
    offset = exact_decimal(grid.offset_beats)
    if (
        period is None
        or offset is None
        or grid.period_beats > MAX_SAMPLE_SYNC_BEATS
        or grid.offset_beats > MAX_SAMPLE_SYNC_BEATS
    ):
        _issue(
            issues,
            path,
            grid,
            'SFZ sample sync requires exact decimal beats in the range [0, 32]',
        )
        return []
    opcodes = [Opcode(name='sync_beats', value=period)]
    if grid.offset_beats:
        opcodes.append(Opcode(name='sync_offset', value=offset))
    return opcodes


def _start_delay_opcodes(
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    *,
    one_shot_attack: bool = False,
) -> list[Opcode]:
    result: list[Opcode] = []
    value = slot.playback
    if value.start_delay_seconds:
        seconds = Fraction(str(value.start_delay_seconds))
        if one_shot_attack:
            _issue(
                issues,
                f'{path}.playback.start_delay_seconds',
                value.start_delay_seconds,
                'SFZ one-shot delayed note-off behavior differs between players',
            )
        elif value.start_delay_seconds > 100:
            _issue(
                issues,
                f'{path}.playback.start_delay_seconds',
                value.start_delay_seconds,
                'SFZ delay exceeds 100 seconds',
            )
        elif (
            max(seconds.numerator, seconds.denominator) >= 2**63
            or (delay := exact_decimal(seconds)) is None
        ):
            _issue(
                issues,
                f'{path}.playback.start_delay_seconds',
                value.start_delay_seconds,
                'SFZ delay requires an exact finite decimal within the native range',
            )
        else:
            result.append(Opcode(name='delay', value=delay))
    return result


def _source_window_opcodes(
    window: SourceWindowControls,
    stream_start: int,
    direction: enums.Direction,
    sfizz_reverse_coordinates: bool,
    controllers: dict[str, int],
    path: str,
    issues: list[UnimplementedFeature],
    response: SampleWindowResponse,
) -> list[Opcode]:
    names = window.offset_depths.keys() | window.end_depths.keys()
    reason = None
    if response == 'diagnose':
        reason = 'CC sample bounds require sample_window_response="portable_onset"'
    elif direction == enums.Direction.backward and not sfizz_reverse_coordinates:
        reason = 'Reverse CC sample bounds require reverse_coordinates="sfizz_stream"'
    elif stream_start and window.captures_onset:
        reason = (
            'SFZ source window clamps the offset at the start of the playback stream'
        )
    elif any(not 0 <= controllers.get(n, -1) <= 127 for n in names):
        reason = 'CC sample bounds require a shared MIDI channel binding'
    if reason is not None:
        _issue(issues, f'{path}.source_window', window, reason)
        return []
    return [
        Opcode(name=f'{bound}_oncc{controllers[n]}', value=str(depths[n]))
        for bound, depths in (
            ('offset', window.offset_depths),
            ('end', window.end_depths),
        )
        for n in sorted(depths, key=controllers.__getitem__)
    ]


def _playback_variation_opcodes(
    document: SampleInstrumentScore, slot: Slot, sample: playback.Slice | None
) -> list[Opcode]:
    defaults = document.body.settings.playback
    settings = slot.playback
    result: list[Opcode] = []
    if (
        (delay := slot.variation.delay_seconds)
        and delay + settings.start_delay_seconds <= 100
        and (
            sample is None
            or (settings.mode or defaults.mode) != enums.PlaybackMode.one_shot
        )
        and settings.play_count is None
    ):
        result.append(Opcode(name='delay_random', value=_number_text(delay)))
    if (
        0 < (offset := slot.variation.offset_frames) <= 2**31 - 1
        and sample is not None
        and sample.start_frame + offset < sample.end_frame
        and sample.loop is None
        and (settings.direction or defaults.direction) == enums.Direction.forward
    ):
        result.append(Opcode(name='offset_random', value=str(offset)))
    return result


def _variation_base(
    midpoint: float,
    half_range: float,
    minimum: float,
    maximum: float,
    max_depth: float,
    *,
    integral: bool = False,
) -> tuple[float, float] | None:
    if not 0 < 2 * half_range <= max_depth:
        return None
    # Either orientation of the SFZ interval produces the same native draw.
    for half in (half_range, -half_range):
        for authored in nearby_values(midpoint - half):
            if (
                minimum <= authored <= maximum
                and (not integral or authored == round(authored))
                and authored + half == midpoint
            ):
                return authored, 2 * half
    return None


def _processing_opcodes(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    seeded_variation: bool,
    *,
    pitched_source: bool = False,
) -> list[Opcode]:
    instrument = document.body.settings.processing
    local = slot.processing
    volume = instrument.volume_db + local.volume_db
    tuning = instrument.tuning_cents + local.tuning_cents
    if slot.mapping.pitch_tracking and not pitched_source:
        assert slot.mapping.reference_pitch_hz is not None
        assert (key := _pitch_key(slot.mapping.reference_pitch_hz)) is not None
        reference = 440.0 * 2 ** ((key - 69) / 12)
        tuning += 1200 * math.log2(slot.mapping.reference_pitch_hz / reference)
    elif not pitched_source and slot.mapping.reference_pitch_hz is not None:
        _issue(
            issues,
            f'{path}.mapping.reference_pitch_hz',
            slot.mapping.reference_pitch_hz,
            'An untracked SFZ region cannot retain a reference pitch as metadata',
        )
    result: list[Opcode] = []
    if seeded_variation:
        if (
            gain := _variation_base(
                volume, slot.variation.gain_db, -math.inf, math.inf, 24
            )
        ) is not None:
            volume, depth = gain
            result.append(Opcode(name='amp_random', value=_number_text(depth)))
        if (
            pitch := _variation_base(
                tuning, slot.variation.pitch_cents, -12800, 12800, 12000, integral=True
            )
        ) is not None:
            tuning, depth = pitch
            result.append(Opcode(name='pitch_random', value=_number_text(depth)))
    if not math.isfinite(volume):
        _issue(
            issues,
            f'{path}.processing.volume_db',
            volume,
            'Combined volume must be finite',
        )
    elif volume:
        result.append(Opcode(name='volume', value=_number_text(volume)))
    if instrument.invert_polarity != local.invert_polarity:
        result.append(Opcode(name='phase', value='invert'))
    if tuning:
        nearest_cent = round(tuning)
        if tuning != nearest_cent:
            _issue(
                issues,
                f'{path}.processing.tuning_cents',
                tuning,
                'SFZ tuning has integral-cent resolution',
            )
        elif not -12800 <= nearest_cent <= 12800:
            _issue(
                issues,
                f'{path}.processing.tuning_cents',
                tuning,
                'Combined tuning exceeds SFZ transpose and tune ranges',
            )
        else:
            transpose = max(-127, min(127, round(nearest_cent / 100)))
            residual = nearest_cent - 100 * transpose
            if transpose:
                result.append(Opcode(name='transpose', value=str(transpose)))
            if residual:
                result.append(Opcode(name='tune', value=_number_text(residual)))
    pan = instrument.pan + local.pan
    balance = instrument.stereo_balance + local.stereo_balance
    width = instrument.stereo_width - 1 + local.stereo_width
    position = instrument.stereo_position + local.stereo_position
    if pan and balance:
        _issue(
            issues,
            f'{path}.processing',
            {'pan': pan, 'stereo_balance': balance},
            'One SFZ pan opcode cannot distinguish simultaneous pan and balance',
        )
    elif pan or balance:
        result.append(
            Opcode(
                name='position'
                if any(is_legacy_position_route(r) for r in slot.modulation.routes)
                else 'pan',
                value=_number_text(100 * (pan or balance)),
            )
        )
    for field, value, neutral in (('width', width, 1), ('position', position, 0)):
        if not -1 <= value <= 1:
            _issue(
                issues,
                f'{path}.processing.stereo_{field}',
                value,
                f'Combined SFZ {field} base exceeds [-100, 100] percent',
            )
        elif value != neutral:
            result.append(Opcode(name=field, value=_number_text(100 * value)))
    return result


def _envelope_opcodes(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    controllers: dict[str, int],
) -> tuple[list[Opcode], list[modulation.Route]]:
    value = slot.envelope or document.body.settings.envelope
    envelope_path = (
        f'{path}.envelope' if slot.envelope is not None else 'body.settings.envelope'
    )
    if value.stage_controls and any(
        not 0 <= controllers.get(n, -1) <= 127
        for stage in value.stage_controls
        for n in stage.duration_depths.keys() | stage.target_depths.keys()
    ):
        _issue(
            issues,
            envelope_path,
            value,
            'SFZ stage controls require a shared MIDI channel binding',
        )
        return [], []
    finite = [s for s in value.segments if isinstance(s, segments.Segment)]
    release = [s for s in value.release if isinstance(s, ExponentialApproach)]
    initial = value.initial
    representable = (
        value.clock == Clock.seconds
        and value.scope == Scope.voice
        and isinstance(initial, float)
        and 0 <= initial <= 1
        and value.start == 'activation'
        and value.playback == envelfo.PlaybackMode.once
        and value.position_driver == envelfo.PositionDriver.elapsed
        and not value.markers
        and value.hold
        and value.retrigger == envelope.Retrigger.current
        and len(finite) == len(value.segments) == 4
        and len(release) == len(value.release) == 1
    )
    if representable:
        representable = (
            [s.to for s in finite[:3]] == [value.initial, 1, 1]
            and [s.curve for s in finite] == [0, 0, 0, -5]
            and all(s.progress_table is None for s in finite)
            and release[0].asymptote == 0
            and release[0].threshold == 0.0001
            and release[0].transition_to == 0
            and release[0].transition_seconds == 0.05
            and release[0].minimum_transition_distance == 0.0001
            and release[0].minimum_time_constant == 0.006 / 9
        )
    if not representable:
        if (
            slot.trigger == enums.TriggerKind.start
            and slot.control_trigger is None
            and not slot.event_connections
            and value.polarity == 'unipolar'
            and all(
                c.mode == enums.ChokeMode.release
                and c.release_time_constant_seconds is None
                for s in document.body.slots
                for c in s.chokes
                if c.group == slot.choke_group
            )
        ):
            occupied = {
                n: b for n, b in slot.envelfos.items() if n.startswith('flex-envelope-')
            }
            indices = ('1', '2', '3', '4')
            shared = [i for i in indices if occupied.get(f'flex-envelope-{i}') == value]
            for index in (*shared, *indices):
                name = f'flex-envelope-{index}'
                if name in occupied and occupied[name] != value:
                    continue
                if (
                    flex := flex_envelope_values(value, index, controllers)
                ) is not None:
                    flex[f'eg{index}_ampeg'] = '1'
                    return [Opcode(name=n, value=v) for n, v in flex.items()], []
                break
        _issue(
            issues,
            envelope_path,
            value,
            'SFZ requires a seconds-based delay/attack/hold/decay envelope '
            'with linear attack, curved decay and a captured exponential release, '
            'or a flexible amplitude envelope with fixed SFZ stages',
        )
        return [], []
    assert isinstance(initial, float)
    values = dict(
        zip(
            ('ampeg_delay', 'ampeg_attack', 'ampeg_hold', 'ampeg_decay'),
            (float(s.duration) for s in finite),
            strict=True,
        )
    )
    values['ampeg_sustain'] = finite[-1].to * 100
    if initial:
        values['ampeg_start'] = initial * 100
    constant = release[0].time_constant
    release_seconds = constant * 9
    values['ampeg_release'] = (
        inverse_value(release_seconds, lambda n: n / 9, constant, 0, math.inf)
        or release_seconds
    )
    routes: list[modulation.Route] = []
    for name, parameter in (
        ('delay', 'on-0-duration'),
        ('attack', 'on-1-duration'),
        ('hold', 'on-2-duration'),
        ('decay', 'on-3-duration'),
        ('release', 'release-0-time_constant'),
    ):
        base = constant if name == 'release' else values[f'ampeg_{name}']
        target = modulation.Target(name='envelope', parameter=parameter)
        route = _additive_velocity_route(slot, target, base, modulation.Unit.seconds)
        if route is None:
            continue
        amount = route.points[1].amount
        if name == 'release':
            amount = inverse_value(amount * 9, lambda n: n / 9, amount, -100, 100)
        if (
            amount is not None
            and -100 <= amount <= 100
            and values[f'ampeg_{name}'] + amount >= 0
        ):
            values[f'ampeg_vel2{name}'] = amount
            routes.append(route)
    return [Opcode(name=n, value=_number_text(v)) for n, v in values.items()], routes


def _additive_velocity_route(
    slot: Slot, target: modulation.Target, base: float, unit: modulation.Unit
) -> modulation.Route | None:
    routes = [r for r in slot.modulation.routes if r.target == target]
    if len(routes) != 1:
        return None
    route = routes[0]
    if not _linear_velocity(slot, route, unit):
        return None
    end = base + route.points[1].amount
    if not math.isfinite(end):
        return None
    parameter = modulation.Parameter(
        target=target,
        unit=unit,
        scope=Scope.voice,
        minimum=min(base, end),
        maximum=max(base, end),
        default=base,
    )
    return route if parameter in slot.modulation.parameters else None


def _linear_velocity(
    slot: Slot, route: modulation.Route, unit: modulation.Unit
) -> bool:
    return (
        route.operation == modulation.Operation.add
        and route.unit == unit
        and route.interpolation == modulation.Interpolation.linear
        and [p.input for p in route.points] == [0, 1]
        and route.points[0].amount == 0
        and _event_source(slot, route, 'velocity', 1)
    )


def _eq_opcodes(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    controllers: dict[str, int],
    curves: ExportControllerCurves,
    *,
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    lfo_inputs: Mapping[str, LfoControlInput] | None = None,
) -> tuple[list[Opcode], list[modulation.Route], set[str]]:
    local = slot.processing
    common = document.body.settings.processing
    bands = [
        *(
            (b, f'{path}.processing.equalizer[{i}]')
            for i, b in enumerate(local.equalizer)
        ),
        *(
            (b, f'body.settings.processing.equalizer[{i}]')
            for i, b in enumerate(common.equalizer)
        ),
    ]
    if not bands:
        return [], [], set()
    rate = _output_rate(document)
    order = (
        local.filter_order if local.filters or local.equalizer else common.filter_order
    )
    result: list[Opcode] = []
    routes: list[modulation.Route] = []
    generators: set[str] = set()
    for index, (band, location) in enumerate(bands, 1):
        bandwidth = None
        if 1 <= band.frequency_hz <= cutoff_limit(rate):
            if band.resonance is not None:
                bandwidth = eq_bandwidth(band.frequency_hz, band.resonance, rate)
            elif (
                band.bandwidth_octaves is not None
                and 0.01 <= band.bandwidth_octaves <= 4
                and eq_resonance(band.frequency_hz, band.bandwidth_octaves, rate)
                > 0.001
            ):
                bandwidth = band.bandwidth_octaves
        if (
            index > 3
            or order != processing.FilterOrder.after_amplitude
            or bandwidth is None
            or not -96 <= band.gain_db <= EQ_MAX_GAIN_DB
        ):
            _issue(
                issues,
                location,
                band,
                'SFZ requires up to three in-range EQ bands after amplitude',
            )
            continue
        result.extend(
            Opcode(name=f'eq{index}_{field}', value=_number_text(value))
            for field, value in (
                ('freq', band.frequency_hz),
                ('bw', bandwidth),
                ('gain', band.gain_db),
            )
        )
        response = next(n for n, r in EQ_RESPONSES.items() if r == band.response)
        if response != 'peak':
            result.append(Opcode(name=f'eq{index}_type', value=response))
        if index > len(local.equalizer):
            continue
        band_values: dict[str, str] = {}
        band_routes: list[modulation.Route] = []
        band_depth_routes: list[modulation.Route] = []
        band_generators: set[str] = set()
        band_curves = curves.copy()
        for name, (field, unit, _, _) in EQ_FIELDS.items():
            if name != 'gain' and band.bandwidth_octaves is None:
                continue
            target = modulation.Target(name=f'eq-{band.name}', parameter=field)
            values: dict[str, str] = {}
            matching: list[modulation.Route] = []
            depth_routes: list[modulation.Route] = []
            field_generators: set[str] = set()
            field_curves = band_curves.copy()
            base = {'freq': band.frequency_hz, 'gain': band.gain_db, 'bw': bandwidth}[
                name
            ]
            for route in slot.modulation.routes:
                if route.target != target:
                    continue
                if name != 'bw' and _linear_velocity(slot, route, unit):
                    depth = route.points[1].amount
                    if not depth or not eq_velocity_in_range(
                        field, base, depth, bandwidth, rate
                    ):
                        continue
                    opcodes = {f'eq{index}_vel2{name}': _number_text(depth)}
                elif route.source.startswith('numbered-lfo-'):
                    lfo = _numbered_audio_lfo_export(
                        slot,
                        route,
                        rate,
                        lfo_depth_response,
                        controllers if lfo_inputs is None else lfo_inputs,
                        field_curves,
                        eq_destination=f'eq{index}{name}',
                    )
                    if lfo is None:
                        continue
                    opcodes, reference, consumed = lfo
                    depth_routes.extend(consumed)
                    field_generators.add(reference)
                elif route.source.startswith('flex-envelope-'):
                    exported = flex_envelope_export(
                        slot,
                        route,
                        f'eq{index}{name}',
                        controllers if lfo_inputs is None else lfo_inputs,
                        field_curves,
                    )
                    if exported is None:
                        continue
                    opcodes, reference, consumed = exported
                    depth_routes.extend(consumed)
                    field_generators.add(reference)
                else:
                    opcodes = _continuous_cc_export(
                        slot, route, controllers, field_curves, f'eq{index}_{name}'
                    )
                    if opcodes is None:
                        continue
                if opcodes.keys() & values.keys():
                    break
                values.update(opcodes)
                matching.append(route)
            else:
                if matching and additive_parameter(matching, base) in (
                    slot.modulation.parameters
                ):
                    band_values.update(values)
                    band_routes.extend(matching)
                    band_depth_routes.extend(depth_routes)
                    band_generators.update(field_generators)
                    band_curves = field_curves
        if (
            eq_parameters(band_routes, band.frequency_hz, band.gain_db, bandwidth, rate)
            is not None
        ):
            for name, value in band_values.items():
                opcode = Opcode(name=name, value=value)
                if opcode not in result:
                    result.append(opcode)
            routes.extend(band_routes)
            routes.extend(band_depth_routes)
            generators.update(band_generators)
            curves.update(band_curves)
    return result, routes, generators


def _filter_opcodes(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    controllers: dict[str, int],
    curves: ExportControllerCurves,
    pressure_control: str | None = None,
    key_pressure_control: str | None = None,
    *,
    allow_zero_lfo_rate: bool = False,
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    lfo_inputs: Mapping[str, LfoControlInput] | None = None,
) -> tuple[list[Opcode], list[modulation.Route], set[str]]:
    local = slot.processing
    common = document.body.settings.processing
    filters = [
        *((f, f'{path}.processing.filters[{i}]') for i, f in enumerate(local.filters)),
        *(
            (f, f'body.settings.processing.filters[{i}]')
            for i, f in enumerate(common.filters)
        ),
    ]
    if not filters:
        return [], [], set()
    output_rate = _output_rate(document)
    upper = cutoff_limit(output_rate)
    order = (
        local.filter_order if local.filters or local.equalizer else common.filter_order
    )
    values: dict[str, str] = {}
    for index, (filter, location) in enumerate(filters):
        response = next(
            (n for n, r in FILTER_RESPONSES.items() if r == filter.response), None
        )
        resonance = inverse_value(
            20 * math.log10(filter.q), lambda n: 10 ** (n / 20), filter.q, 0, 40
        )
        canonical = processing.ResonantFilter(
            name=filter.name,
            response=filter.response,
            cutoff_hz=filter.cutoff_hz,
            q=filter.q,
        )
        reason = None
        if len(filters) > 2:
            reason = 'SFZ supports at most two ordered filters'
        elif order != processing.FilterOrder.after_amplitude:
            reason = 'SFZ requires filters after the amplitude envelope'
        elif response is None or filter != canonical:
            reason = (
                'Filter does not use a supported single two-pole response and bounds'
            )
        elif not 1 <= filter.cutoff_hz <= upper or resonance is None:
            reason = 'Filter cutoff or resonance is outside the verified SFZ profile'
        if reason is not None:
            _issue(issues, location, filter, reason)
            continue
        assert response is not None and resonance is not None
        suffix = '2' if index else ''
        values[f'fil{suffix}_type'] = response
        values[f'cutoff{suffix}'] = _number_text(filter.cutoff_hz)
        values[f'resonance{suffix}'] = _number_text(resonance)
    if len(values) != 3 * len(filters):
        return [], [], set()
    generators: set[str] = set()
    exported_routes: list[modulation.Route] = []
    if slot.trigger in (
        enums.TriggerKind.start,
        enums.TriggerKind.release,
        enums.TriggerKind.logical_release,
    ):
        for index, (filter, _) in enumerate(filters):
            prefix = 'fil2' if index else 'fil'
            for resonance in (False, True):
                tracking, routes, references = _filter_modulation_opcodes(
                    slot,
                    filter,
                    prefix,
                    output_rate,
                    controllers,
                    curves,
                    resonance=resonance,
                    pressure_control=pressure_control,
                    key_pressure_control=key_pressure_control,
                    allow_zero_lfo_rate=allow_zero_lfo_rate,
                    lfo_depth_response=lfo_depth_response,
                    lfo_inputs=controllers if lfo_inputs is None else lfo_inputs,
                )
                values.update(tracking)
                exported_routes.extend(routes)
                generators.update(references)
    return (
        [Opcode(name=n, value=v) for n, v in values.items()],
        exported_routes,
        generators,
    )


def _filter_modulation_opcodes(
    slot: Slot,
    filter: processing.ResonantFilter,
    prefix: str,
    output_rate: float,
    controllers: dict[str, int],
    curves: ExportControllerCurves,
    *,
    resonance: bool,
    pressure_control: str | None,
    key_pressure_control: str | None,
    allow_zero_lfo_rate: bool,
    lfo_depth_response: LfoDepthResponse,
    lfo_inputs: Mapping[str, LfoControlInput],
) -> tuple[dict[str, str], list[modulation.Route], set[str]]:
    target = modulation.Target(
        name=f'filter-{filter.name}', parameter='q' if resonance else 'cutoff_hz'
    )
    routes = [r for r in slot.modulation.routes if r.target == target]
    if not routes:
        return {}, [], set()
    generators: set[str] = set()
    values: dict[str, str] = {}
    pending_curves = curves.copy()
    bounds: dict[str, tuple[float, float]] = {}
    depth_routes: list[modulation.Route] = []
    base = filter.q if resonance else filter.cutoff_hz
    low = high = base
    floor, upper = (0.001, 1000) if resonance else (1, cutoff_limit(output_rate))
    destination = ('resonance' if resonance else 'cutoff') + (
        '2' if prefix == 'fil2' else ''
    )
    for route in routes:
        minimum = min(p.amount for p in route.points)
        maximum = max(p.amount for p in route.points)
        if not floor <= base * minimum <= base * maximum <= upper:
            return {}, [], set()
        if not resonance and (key := _filter_key_tracking(slot, route)) is not None:
            tracking, center = key
            values[f'{prefix}_keytrack'] = str(tracking)
            values[f'{prefix}_keycenter'] = str(center)
            kind = 'key'
        elif route.source.startswith('numbered-lfo-'):
            if (
                lfo := _numbered_audio_lfo_export(
                    slot,
                    route,
                    output_rate,
                    lfo_depth_response,
                    lfo_inputs,
                    pending_curves,
                    filter_destination=destination,
                )
            ) is None:
                return {}, [], set()
            opcodes, reference, consumed = lfo
            depth_routes.extend(consumed)
            values.update(opcodes)
            generators.add(reference)
            kind = route.source
        elif route.source.startswith('flex-envelope-'):
            if (
                flex := flex_envelope_export(
                    slot, route, destination, lfo_inputs, pending_curves
                )
            ) is None:
                return {}, [], set()
            opcodes, reference, consumed = flex
            depth_routes.extend(consumed)
            values.update(opcodes)
            generators.add(reference)
            kind = route.source
        elif cc := _continuous_cc_export(
            slot, route, controllers, pending_curves, destination
        ):
            if values.keys() & cc.keys():
                return {}, [], set()
            values.update(cc)
            kind = route.source
        elif (
            not resonance
            and (
                pressure := _filter_pressure_export(
                    slot, route, pressure_control, key_pressure_control
                )
            )
            is not None
        ):
            kind, depth = pressure
            values[f'{destination}_{kind}'] = _number_text(depth)
        elif resonance:
            return {}, [], set()
        elif (
            lfo_depth_response != 'diagnose'
            and prefix == 'fil'
            and (
                live := _legacy_lfo_depth_export(
                    slot,
                    route,
                    'fillfo',
                    lfo_inputs,
                    output_rate,
                    pending_curves,
                    allow_zero_rate=allow_zero_lfo_rate,
                    callback_cc=lfo_depth_response == 'sfizz_callback',
                )
            )
            is not None
        ):
            opcodes, consumed = live
            depth_routes.extend(consumed)
            values.update(opcodes)
            generators.add(f'sfz-{route.source}')
            kind = 'lfo'
        elif _filter_exponential_route(route):
            if slot.trigger != enums.TriggerKind.start:
                return {}, [], set()
            if (depth := _filter_velocity_depth(slot, route)) is not None:
                values[f'{prefix}_veltrack'] = str(depth)
                kind = 'velocity'
            elif prefix == 'fil':
                envelope, generator = _filter_envelope_export(slot, route, output_rate)
                if generator is None:
                    return {}, [], set()
                values.update(envelope)
                generators.add(generator.reference)
                kind = 'envelope'
            else:
                return {}, [], set()
        elif (
            prefix == 'fil'
            and (
                lfo := _lfo_export(
                    slot,
                    route,
                    'fillfo',
                    output_rate,
                    allow_zero_rate=allow_zero_lfo_rate,
                )
            )
            is not None
        ):
            opcodes, reference, _ = lfo
            values.update(opcodes)
            generators.add(reference)
            kind = 'lfo'
        else:
            return {}, [], set()
        if kind in bounds:
            return {}, [], set()
        bounds[kind] = minimum, maximum
    for kind in (
        'key',
        'velocity',
        'envelope',
        'lfo',
        *(k for k in bounds if k.startswith('numbered-lfo-')),
        *(k for k in bounds if k.startswith(f'{destination}-cc-')),
        'chanaft',
        'polyaft',
        *(k for k in bounds if k.startswith('flex-envelope-')),
    ):
        if kind in bounds:
            minimum, maximum = bounds[kind]
            low *= minimum
            high *= maximum
    if not floor <= low <= high <= upper:
        return {}, [], set()
    parameter = modulation.Parameter(
        target=target,
        unit=modulation.Unit.ratio if resonance else modulation.Unit.hz,
        scope=Scope.voice,
        minimum=min(base, low),
        maximum=max(base, high),
        default=base,
    )
    if parameter not in slot.modulation.parameters:
        return {}, [], set()
    curves.update(pending_curves)
    return values, [*routes, *depth_routes], generators


def _filter_pressure_export(
    slot: Slot,
    route: modulation.Route,
    pressure_control: str | None,
    key_pressure_control: str | None,
) -> tuple[str, float] | None:
    if (
        route.operation != modulation.Operation.multiply
        or route.unit != modulation.Unit.ratio
        or route.interpolation != modulation.Interpolation.exponential
        or len(route.points) != 2
    ):
        return None
    for suffix, scope, control in (
        ('chanaft', 'part', pressure_control),
        ('polyaft', 'trigger', key_pressure_control),
    ):
        if (
            control is not None
            and processing.ControlBinding(name=route.source, control=control)
            in slot.bindings
            and modulation.Source(name=route.source, scope=scope, minimum=0, maximum=1)
            in slot.modulation.sources
        ):
            return next(
                (
                    (suffix, d)
                    for d in _ratio_amount_candidates(route.points[-1].amount, 2, 1200)
                    if d
                    and -12000 <= d <= 12000
                    and controller_points(d, 0, ratio=(2, 1200)) == route.points
                ),
                None,
            )
    return None


def _filter_key_tracking(slot: Slot, route: modulation.Route) -> tuple[int, int] | None:
    keys = range(slot.mapping.lowest_key, slot.mapping.highest_key + 1)
    if (
        route.operation != modulation.Operation.multiply
        or route.unit != modulation.Unit.ratio
        or route.interpolation != modulation.Interpolation.linear
        or [p.input for p in route.points] != list(keys)
        or any(p.amount <= 0 for p in route.points)
        or not any(b.name == route.source and b.kind == 'key' for b in slot.bindings)
        or modulation.Source(name=route.source, scope='voice', minimum=0, maximum=127)
        not in slot.modulation.sources
    ):
        return None
    offset = round(1200 * math.log2(route.points[0].amount))
    if len(keys) == 1:
        if route.points[0].amount == 1:
            return 100, keys.start
        candidates = [
            (offset // (keys.start - c), c)
            for c in sorted(range(128), key=lambda k: abs(k - 60))
            if c != keys.start and offset % (keys.start - c) == 0
        ]
    else:
        tracking = round(
            (1200 * math.log2(route.points[-1].amount) - offset) / (len(keys) - 1)
        )
        if not 1 <= tracking <= 1200 or offset % tracking:
            return None
        candidates = [(tracking, keys.start - offset // tracking)]
    return next(
        (
            (t, c)
            for t, c in candidates
            if 1 <= t <= 1200
            and 0 <= c <= 127
            and all(
                2 ** (t * (k - c) / 1200) == p.amount
                for k, p in zip(keys, route.points, strict=True)
            )
        ),
        None,
    )


def _filter_exponential_route(route: modulation.Route) -> bool:
    return (
        route.operation == modulation.Operation.multiply
        and route.unit == modulation.Unit.ratio
        and route.interpolation == modulation.Interpolation.exponential
        and len(route.points) == 2
        and route.points[0] == modulation.Point(input=0, amount=1)
        and route.points[1].input == 1
        and route.points[1].amount != 1
    )


def _filter_velocity_depth(slot: Slot, route: modulation.Route) -> int | None:
    if (
        not any(b.name == route.source and b.kind == 'velocity' for b in slot.bindings)
        or modulation.Source(name=route.source, scope='voice', minimum=0, maximum=1)
        not in slot.modulation.sources
    ):
        return None
    ratio = route.points[1].amount
    depth = round(1200 * math.log2(ratio))
    if -9600 <= depth <= 9600 and depth and 2 ** (depth / 1200) == ratio:
        return depth
    return None


def _filter_envelope_export(
    slot: Slot,
    route: modulation.Route,
    output_rate: float,
) -> tuple[dict[str, str], processing.GeneratorBinding | None]:
    if (
        slot.event_connections
        or modulation.Source(name=route.source, scope='voice', minimum=0, maximum=1)
        not in slot.modulation.sources
        or sum(r.source == route.source for r in slot.modulation.routes) != 1
    ):
        return {}, None
    binding = next((b for b in slot.bindings if b.name == route.source), None)
    if (
        not isinstance(binding, processing.GeneratorBinding)
        or binding.output is not None
        or binding.release_timing != processing.ReleaseTiming.voice
        or sum(
            isinstance(b, processing.GeneratorBinding)
            and b.reference == binding.reference
            for b in slot.bindings
        )
        != 1
    ):
        return {}, None
    body = slot.envelfos.get(binding.reference)
    if not isinstance(body, envelfo.Envelope):
        return {}, None
    if any(
        p.target.name == f'envelfo-{binding.reference}'
        for p in slot.modulation.parameters
    ):
        return {}, None
    ratio = route.points[1].amount
    depth = inverse_value(
        1200 * math.log2(ratio), lambda n: 2 ** (n / 1200), ratio, -12000, 12000
    )
    if depth is None or (values := filter_envelope_values(body, output_rate)) is None:
        return {}, None
    return values | {'fileg_depth': _number_text(depth)}, binding


def _lfo_export(
    slot: Slot,
    route: modulation.Route,
    prefix: str,
    output_rate: float,
    *,
    filter_destination: Literal['cutoff', 'cutoff2', 'resonance', 'resonance2']
    | None = None,
    eq_destination: str | None = None,
    allow_zero_rate: bool = False,
    beat_lfo: bool = False,
) -> tuple[dict[str, str], str, float] | None:
    numbered = prefix.startswith('lfo')
    if (
        slot.trigger != enums.TriggerKind.start
        or slot.control_trigger is not None
        or slot.event_connections
        or (
            not numbered
            and sum(r.source == route.source for r in slot.modulation.routes) != 1
        )
        or len(route.points) != 2
    ):
        return None
    gain = numbered and route.target.parameter == 'amplitude'
    spatial = _spatial_destination(route) if numbered else None
    amplitude = gain and route.interpolation == modulation.Interpolation.linear
    volume = gain and not amplitude
    route_extent = route.points[1].input
    signed = amplitude and route.points[0].input == -route_extent
    if (
        route.points[0].input != (0 if amplitude and not signed else -route_extent)
        or route_extent < 1
        or (not numbered and route_extent != 1)
    ):
        return None
    negative, positive = (p.amount for p in route.points)
    if amplitude:
        if (
            route.operation != modulation.Operation.multiply
            or route.unit != modulation.Unit.ratio
            or negative != (-positive if signed else 0)
        ):
            return None
        depth = next(
            (
                d
                for d in nearby_values(100 * (positive / route_extent))
                if 0 <= d <= 10000 and (d / 100) * route_extent == positive
            ),
            None,
        )
    elif prefix == 'pitchlfo' or (numbered and not gain and filter_destination is None):
        unit = modulation.Unit.normalized if spatial else modulation.Unit.cents
        limit = 200 if spatial else 12000 if numbered else 1200
        scale = 100 if spatial else 1
        if eq_destination is not None:
            _, unit, limit, _ = EQ_FIELDS[eq_destination[3:]]
        if (
            route.operation != modulation.Operation.add
            or route.unit != unit
            or route.interpolation != modulation.Interpolation.linear
            or negative != -positive
        ):
            return None
        depth = next(
            (
                d
                for d in nearby_values(scale * (positive / route_extent))
                if 0 < abs(d) <= limit and (d / scale) * route_extent == positive
            ),
            None,
        )
    else:
        if (
            route.operation != modulation.Operation.multiply
            or route.unit != modulation.Unit.ratio
            or route.interpolation != modulation.Interpolation.exponential
        ):
            return None
        is_gain = prefix == 'amplfo' or volume
        resonance = filter_destination in ('resonance', 'resonance2')
        base, scale = (10, 20) if is_gain or resonance else (2, 1200)
        low, high = (
            (-144, 48)
            if volume
            else (-10, 10)
            if is_gain
            else (-12000, 12000)
            if filter_destination and not resonance
            else (0, 96)
            if resonance
            else (-1200, 1200)
        )
        logarithm = math.log10 if base == 10 else math.log2
        estimate = (
            scale * (logarithm(positive) - logarithm(negative)) / (2 * route_extent)
        )
        depth = next(
            (
                d
                for d in nearby_values(estimate)
                if d
                and low <= d <= high
                and base ** (d * route_extent / scale) == positive
                and base ** (-d * route_extent / scale) == negative
            ),
            None,
        )
    if depth is None:
        return None
    binding = next((b for b in slot.bindings if b.name == route.source), None)
    if (
        not isinstance(binding, processing.GeneratorBinding)
        or binding.release_timing != processing.ReleaseTiming.event
        or sum(
            isinstance(b, processing.GeneratorBinding)
            and b.reference == binding.reference
            for b in slot.bindings
        )
        != 1
        or any(
            p.target.name == f'envelfo-{binding.reference}'
            for p in slot.modulation.parameters
        )
    ):
        return None
    body = slot.envelfos.get(binding.reference)
    if not isinstance(body, (envelfo.LFO, envelfo.Patch)) or binding.output != (
        'signal' if isinstance(body, envelfo.Patch) else None
    ):
        return None
    if numbered:
        expected_extent = (
            subwave_extent(body) if isinstance(body, envelfo.Patch) else 1.0
        )
        if route_extent != expected_extent:
            return None
        extent = max(route_extent, numbered_source_extent(body))
    else:
        compact = modulation.Source(
            name=route.source, scope='voice', minimum=-1, maximum=1
        )
        extent = 1 if compact in slot.modulation.sources else 2
    if (
        modulation.Source(
            name=route.source, scope='voice', minimum=-extent, maximum=extent
        )
        not in slot.modulation.sources
    ):
        return None
    values = lfo_values(
        body, prefix, output_rate, extent=extent, allow_zero_rate=allow_zero_rate
    )
    if values is None:
        return None
    if amplitude:
        signed_waveform = signed_numbered_amplitude(body)
        # A stopped-Hz copy can look constant while the playing oscillator is bipolar.
        bipolar = numbered_signal_minimum(body) < 0 or beat_lfo and signed_waveform
        if signed != (bool(depth) and bipolar) or (signed and not signed_waveform):
            return None
    suffix = (
        filter_destination
        or eq_destination
        or (
            'amplitude'
            if amplitude
            else 'volume'
            if volume
            else spatial
            if spatial is not None
            else 'pitch'
            if numbered
            else 'depth'
        )
    )
    return (
        values | {f'{prefix}_{suffix}': _number_text(depth)},
        binding.reference,
        depth,
    )


def _lfo_beat_export(slot: Slot) -> tuple[Slot, dict[str, Opcode]]:
    envelfos = slot.envelfos.copy()
    opcodes: dict[str, Opcode] = {}
    for reference, body in slot.envelfos.items():
        if (
            not reference.startswith('numbered-lfo-')
            or not isinstance(body, envelfo.LFO)
            or (fixed := stopped_frequency_lfo(body)) is None
        ):
            continue
        bindings = [
            b
            for b in slot.bindings
            if isinstance(b, processing.GeneratorBinding) and b.reference == reference
        ]
        if len(bindings) != 1 or bindings[0].name != reference:
            continue
        routes = [r for r in slot.modulation.routes if r.source == reference]
        if not routes or any(
            not (
                r.target.name == 'processing'
                and (
                    r.target.parameter
                    in ('tuning_cents', 'pan', *STEREO_TARGETS.values())
                    or r.target.parameter == 'amplitude'
                )
                or r.target.name.startswith('filter-')
                and r.target.parameter in ('cutoff_hz', 'q')
                or r.target.name.startswith('eq-')
                and r.target.parameter
                in ('frequency_hz', 'gain_db', 'bandwidth_octaves')
            )
            for r in routes
        ):
            continue
        depth_targets = {f'route-{r.name}' for r in routes}
        if any(
            p.target.name == f'envelfo-{reference}'
            or p.target.name in depth_targets
            and p.target.parameter == 'depth'
            for p in slot.modulation.parameters
        ):
            continue
        envelfos[reference], period = fixed
        number = reference.removeprefix('numbered-lfo-')
        opcodes[reference] = Opcode(name=f'lfo{number}_beats', value=period)
    return (
        slot.model_copy(update={'envelfos': envelfos}) if opcodes else slot
    ), opcodes


def _lfo_rate_export(
    slot: Slot,
    inputs: Mapping[str, LfoControlInput],
    output_rate: float,
    curves: ExportControllerCurves,
    *,
    callback_key_pressure: bool,
    callback_cc: bool,
) -> tuple[Slot, dict[str, list[Opcode]]]:
    if not output_rate.is_integer() or not 0 < output_rate < 2**32:
        return slot, {}
    handled: set[modulation.Target] = set()
    exported: dict[str, list[Opcode]] = {}
    for parameter in slot.modulation.parameters:
        target = parameter.target
        if target.parameter != 'rate' or not target.is_lfo_parameter():
            continue
        reference = target.name.removeprefix('envelfo-')
        if reference.startswith('numbered-lfo-'):
            prefix = f'lfo{reference.removeprefix("numbered-lfo-")}'
            source = reference
        else:
            source = reference.removeprefix('sfz-')
            prefix = next(
                (p for p, n in LEGACY_LFO_SOURCES.items() if source == n), None
            )
            if prefix is None or source == reference:
                continue
        body = slot.envelfos.get(reference)
        if (
            not isinstance(body, envelfo.LFO)
            or not isinstance(body.rate, Fraction)
            or body.clock != Clock.seconds
            or body.delay
            or body.fade_in
            or not any(
                isinstance(b, processing.GeneratorBinding)
                and b.name == source
                and b.reference == reference
                for b in slot.bindings
            )
        ):
            continue
        routes = [r for r in slot.modulation.routes if r.target == target]
        if not routes or (parameter.minimum, parameter.maximum) != additive_bounds(
            routes, float(body.rate)
        ):
            continue
        opcodes: list[Opcode] = []
        seen: set[LfoControlInput] = set()
        pending_curves = curves.copy()
        key_callback = (
            callback_key_pressure
            if reference.startswith('numbered-lfo-')
            else callback_cc
        )
        for route in routes:
            binding = next(b for b in slot.bindings if b.name == route.source)
            if isinstance(binding, processing.ControlBinding) and binding.callback:
                control = inputs.get(binding.control)
                opcode = f'{prefix}_freq'
                if (
                    control is None
                    or not (key_callback if control == 'polyaft' else callback_cc)
                    or control in seen
                    or (
                        values := _lfo_callback_control_export(
                            slot,
                            route,
                            binding,
                            pending_curves,
                            opcode,
                            (-100, 100),
                            control,
                        )
                    )
                    is None
                    or route
                    != lfo_control_route(
                        reference,
                        'rate',
                        control,
                        float(values[_lfo_control_opcode(opcode, control)]),
                        callback=binding.callback,
                    )
                ):
                    break
                opcodes.extend(Opcode(name=n, value=v) for n, v in values.items())
                seen.add(control)
                continue
            control = _lfo_control_input(slot, route, inputs)
            if (
                control is None
                or control in seen
                or (key_callback if control == 'polyaft' else callback_cc)
            ):
                break
            amount = route.points[-1].amount
            if not 0 < abs(amount) <= 100 or route != lfo_control_route(
                reference, 'rate', control, amount
            ):
                break
            opcodes.append(
                Opcode(
                    name=_lfo_control_opcode(f'{prefix}_freq', control),
                    value=_number_text(amount),
                )
            )
            seen.add(control)
        if len(seen) == len(routes):
            curves.update(pending_curves)
            handled.add(target)
            exported[reference] = opcodes
    if not handled:
        return slot, {}
    # Let the established LFO exporter check the waveform and all destinations.
    remaining = slot.modulation.model_copy(
        update={
            'parameters': [
                p for p in slot.modulation.parameters if p.target not in handled
            ],
            'routes': [r for r in slot.modulation.routes if r.target not in handled],
        }
    )
    return slot.model_copy(update={'modulation': remaining}), exported


def _lfo_control_opcode(parameter: str, control: LfoControlInput) -> str:
    if parameter.startswith('lfo') and not isinstance(control, int):
        control = PRESSURE_CCS[control]
    return (
        f'{parameter}_oncc{control}'
        if isinstance(control, int)
        else parameter + control
    )


def _lfo_control_input(
    slot: Slot, route: modulation.Route, inputs: Mapping[str, LfoControlInput]
) -> LfoControlInput | None:
    binding = next(b for b in slot.bindings if b.name == route.source)
    if (
        not isinstance(binding, processing.ControlBinding)
        or binding.smoothing
        or binding.callback is not None
    ):
        return None
    control = inputs.get(binding.control)
    if (
        modulation.Source(
            name=route.source,
            scope='trigger' if control == 'polyaft' else 'part',
            minimum=0,
            maximum=1,
        )
        in slot.modulation.sources
    ):
        return control
    return None


def _lfo_callback_control_export(
    slot: Slot,
    route: modulation.Route,
    binding: processing.ControlBinding,
    curves: ExportControllerCurves,
    opcode: str,
    bounds: tuple[int, int],
    control: LfoControlInput,
    *,
    scale: float = 1,
    percent: bool = False,
) -> dict[str, str] | None:
    response = binding.callback
    milliseconds = binding.smoothing * 1000
    if (
        response is None
        or (isinstance(control, int) and not 0 <= control <= 127)
        or milliseconds.denominator != 1
        or not 0 <= milliseconds <= 65535
        or modulation.Source(
            name=route.source,
            scope='trigger' if control == 'polyaft' else 'part',
            minimum=route.points[0].input,
            maximum=route.points[-1].input,
        )
        not in slot.modulation.sources
    ):
        return None
    if scale != 1:
        route = route.model_copy(
            update={
                'points': [
                    modulation.Point(input=p.input, amount=p.amount * scale)
                    for p in route.points
                ]
            }
        )
    legacy_pressure = isinstance(control, str) and not opcode.startswith('lfo')
    if legacy_pressure and control == 'polyaft':
        if (
            response != processing.CallbackControlResponse(points=[0.0, 1.0])
            or milliseconds
        ):
            return None
    values = _callback_cc_export(
        route,
        response,
        curves,
        opcode,
        None,
        percent,
        bounds,
        milliseconds.numerator,
        cc=(
            control
            if isinstance(control, int)
            else 129
            if legacy_pressure
            else PRESSURE_CCS[control]
        ),
    )
    if values is not None and legacy_pressure:
        # Legacy named pressure has no curve, step, or smoothing opcodes.
        if len(values) != 1:
            return None
        return {f'{opcode}{control}': values[f'{opcode}_oncc129']}
    return values


def _legacy_lfo_depth_export(
    slot: Slot,
    carrier: modulation.Route,
    prefix: str,
    inputs: Mapping[str, LfoControlInput],
    output_rate: float,
    curves: ExportControllerCurves,
    *,
    allow_zero_rate: bool,
    callback_cc: bool,
) -> tuple[dict[str, str], list[modulation.Route]] | None:
    if (
        carrier.source != LEGACY_LFO_SOURCES[prefix]
        or len(carrier.points) != 2
        or not output_rate.is_integer()
        or not 0 < output_rate < 2**32
    ):
        return None
    reference = f'sfz-{carrier.source}'
    body = slot.envelfos.get(reference)
    if not isinstance(body, envelfo.LFO) or body.center or body.delay or body.fade_in:
        return None
    binding = processing.GeneratorBinding(name=carrier.source, reference=reference)
    if (
        binding not in slot.bindings
        or sum(
            isinstance(b, processing.GeneratorBinding) and b.reference == reference
            for b in slot.bindings
        )
        != 1
    ):
        return None
    endpoint = carrier.points[1].amount
    limit = (
        AMPLFO_DEPTH_SCALE_LIMIT
        if prefix == 'amplfo'
        else PITCH_FILTER_DEPTH_SCALE_LIMIT
    )
    if prefix == 'pitchlfo':
        estimate = endpoint
    elif endpoint <= 0:
        return None
    else:
        estimate = (
            20 * math.log10(endpoint)
            if prefix == 'amplfo'
            else 1200 * math.log2(endpoint)
        )
    if not estimate or abs(estimate) > limit:
        return None
    scale = math.copysign(2.0 ** round(math.log2(abs(estimate))), estimate)
    if carrier != legacy_lfo_depth_route(prefix, scale):
        return None
    target = modulation.Target(name=f'route-{carrier.name}', parameter='depth')
    signed_parameter = next(
        (p for p in slot.modulation.parameters if p.target == target), None
    )
    if signed_parameter is None:
        target = modulation.Target(name=f'envelfo-{reference}', parameter='depth')
        normalized_base = body.depth
    else:
        if (
            body.depth != 1
            or signed_parameter.scope != 'voice'
            or signed_parameter.unit != modulation.Unit.ratio
            or (signed_parameter.minimum, signed_parameter.maximum) != (-1, 1)
        ):
            return None
        normalized_base = signed_parameter.default
    routes = [r for r in slot.modulation.routes if r.target == target]
    if not routes or (
        signed_parameter is None
        and additive_parameter(routes, body.depth) not in slot.modulation.parameters
    ):
        return None
    base = normalized_base * scale
    base_limit = 10 if prefix == 'amplfo' else 1200
    if not -base_limit <= base <= base_limit:
        return None
    seen: set[LfoControlInput] = set()
    control_opcodes: dict[str, str] = {}
    ranges: list[tuple[float, float]] = []
    pending_curves = curves.copy()
    opcode = f'{prefix}_depth'
    low, high = (-144, 48) if prefix == 'amplfo' else (-12000, 12000)
    for route in routes:
        control_binding = next(b for b in slot.bindings if b.name == route.source)
        if not isinstance(control_binding, processing.ControlBinding):
            return None
        callback = control_binding.callback
        control = inputs.get(control_binding.control)
        if control is None or control in seen:
            return None
        if callback is not None:
            if not callback_cc:
                return None
            mapped = _lfo_callback_control_export(
                slot,
                route,
                control_binding,
                pending_curves,
                opcode,
                (low, high),
                control,
                scale=scale,
            )
            if mapped is None:
                return None
            amount = float(mapped[_lfo_control_opcode(opcode, control)])
            control_opcodes.update(mapped)
        else:
            if _lfo_control_input(slot, route, inputs) is None or callback_cc:
                return None
            normalized = route.points[-1].amount
            amount = normalized * scale
            if not low <= amount <= high or amount / scale != normalized:
                return None
            control_opcodes[_lfo_control_opcode(opcode, control)] = _number_text(amount)
        expected = (
            lfo_control_route(
                reference, 'depth', control, amount / scale, callback=callback
            )
            if signed_parameter is None
            else route_depth_control(
                carrier.name, control, amount / scale, callback=callback
            )
        )
        if not amount or route != expected:
            return None
        seen.add(control)
        amounts = [p.amount * scale for p in route.points]
        ranges.append((min(0, *amounts), max(0, *amounts)))
    if legacy_lfo_depth_scale(prefix, base, ranges) != (
        scale,
        signed_parameter is not None,
    ):
        return None
    normalized_body = body.model_copy(update={'depth': 1.0})
    values = lfo_values(
        normalized_body,
        prefix,
        output_rate,
        extent=1,
        allow_zero_rate=allow_zero_rate,
    )
    if values is None:
        return None
    values[opcode] = _number_text(base)
    values.update(control_opcodes)
    curves.update(pending_curves)
    return values, routes


def _numbered_lfo_export(
    slot: Slot,
    route: modulation.Route,
    output_rate: float,
    *,
    filter_destination: Literal['cutoff', 'cutoff2', 'resonance', 'resonance2']
    | None = None,
    eq_destination: str | None = None,
    beat_lfo: bool = False,
) -> tuple[dict[str, str], str] | None:
    number = route.source.removeprefix('numbered-lfo-')
    if (
        number == route.source
        or not number.isascii()
        or not number.isdecimal()
        or not 1 <= int(number) < 2**32
        or number != str(int(number))
        or sum(
            r.source == route.source
            and r.target == route.target
            and r.interpolation == route.interpolation
            for r in slot.modulation.routes
        )
        != 1
    ):
        return None
    prefix = f'lfo{number}'
    if (
        lfo := _lfo_export(
            slot,
            route,
            prefix,
            output_rate,
            filter_destination=filter_destination,
            eq_destination=eq_destination,
            beat_lfo=beat_lfo,
        )
    ) is None:
        return None
    values, reference, _ = lfo
    return values, reference


def _numbered_audio_lfo_export(
    slot: Slot,
    carrier: modulation.Route,
    output_rate: float,
    response: LfoDepthResponse,
    inputs: Mapping[str, LfoControlInput],
    curves: ExportControllerCurves,
    *,
    filter_destination: Literal['cutoff', 'cutoff2', 'resonance', 'resonance2']
    | None = None,
    eq_destination: str | None = None,
    beat_lfo: bool = False,
) -> tuple[dict[str, str], str, list[modulation.Route]] | None:
    name = f'route-{carrier.name}'
    parameter = next(
        (
            p
            for p in slot.modulation.parameters
            if p.target.name == name and p.target.parameter == 'depth'
        ),
        None,
    )
    if parameter is None:
        static = _numbered_lfo_export(
            slot,
            carrier,
            output_rate,
            filter_destination=filter_destination,
            eq_destination=eq_destination,
            beat_lfo=beat_lfo,
        )
        return (*static, []) if static is not None else None
    linear_amplitude = carrier.name == f'{carrier.source}-amplitude'
    if (
        response == 'diagnose'
        or not output_rate.is_integer()
        or not 0 < output_rate < 2**32
        or (parameter.minimum, parameter.maximum) != (0 if linear_amplitude else -1, 1)
        or len(carrier.points) != 2
    ):
        return None
    spatial = _spatial_destination(carrier)
    field = filter_destination or (
        'pitch'
        if carrier.target.parameter == 'tuning_cents'
        else 'amplitude'
        if linear_amplitude
        else 'volume'
    )
    body = slot.envelfos.get(carrier.source)
    if linear_amplitude and isinstance(body, envelfo.Patch):
        if not signed_numbered_amplitude(body) or numbered_signal_minimum(body) >= 0:
            return None
        extent = subwave_extent(body)
    elif isinstance(body, envelfo.LFO) and not (
        body.center or body.delay or body.fade_in
    ):
        extent = 1.0
    else:
        return None
    depth_field = eq_destination or spatial or field
    endpoint = carrier.points[1].amount / extent
    if endpoint <= 0 or (depth_field == 'volume' and endpoint <= 1):
        return None
    estimate = (
        20 * math.log10(endpoint)
        if depth_field in ('volume', 'resonance', 'resonance2')
        else 1200 * math.log2(endpoint)
        if filter_destination
        else endpoint * 100
        if depth_field == 'amplitude' or depth_field in STEREO_TARGETS
        else endpoint
    )
    if not 0 < estimate <= numbered_lfo_depth_limit(depth_field) * 2:
        return None
    scale = 2.0 ** round(math.log2(estimate))
    basis = (
        numbered_eq_route(carrier.source, eq_destination, scale)
        if eq_destination is not None
        else numbered_spatial_route(carrier.source, spatial, carrier.target, scale)
        if spatial is not None
        else numbered_lfo_route(
            carrier.source, field, scale, extent, signed_amplitude=linear_amplitude
        )
    )
    if carrier != basis:
        return None
    low, high = numbered_lfo_depth_bounds(depth_field)
    base = parameter.default * scale
    if not low <= base <= high or base / scale != parameter.default:
        return None
    routes = [r for r in slot.modulation.routes if r.target == parameter.target]
    seen: set[LfoControlInput] = set()
    ranges: list[tuple[float, float]] = []
    control_opcodes: dict[str, str] = {}
    pending_curves = curves.copy()
    opcode = f'lfo{carrier.source.removeprefix("numbered-lfo-")}_{depth_field}'
    divisor = 100 if linear_amplitude else scale
    operation = (
        modulation.Operation.multiply if linear_amplitude else modulation.Operation.add
    )
    for route in routes:
        binding = next(b for b in slot.bindings if b.name == route.source)
        if isinstance(binding, processing.ControlBinding) and binding.callback:
            control = inputs.get(binding.control)
            if (
                control is None
                or (control != 'polyaft' and response != 'sfizz_callback')
                or control in seen
                or (
                    callback_opcodes := _lfo_callback_control_export(
                        slot,
                        route,
                        binding,
                        pending_curves,
                        opcode,
                        (low, high),
                        control,
                        scale=1 if linear_amplitude else scale,
                        percent=linear_amplitude,
                    )
                )
                is None
            ):
                return None
            amount = float(callback_opcodes[_lfo_control_opcode(opcode, control)])
            if (
                not linear_amplitude
                and not amount
                and binding.callback.key_pressure_group is None
            ) or route != route_depth_control(
                carrier.name,
                control,
                amount / divisor,
                operation=operation,
                callback=binding.callback,
            ):
                return None
            control_opcodes.update(callback_opcodes)
            endpoints = [p.amount for p in route.points]
            if linear_amplitude and min(endpoints) < 0:
                return None
            factor = 1 if linear_amplitude else scale
            ranges.append((min(endpoints) * factor, max(endpoints) * factor))
            seen.add(control)
            continue
        control = _lfo_control_input(slot, route, inputs)
        amount = route.points[-1].amount * divisor
        if (
            control is None
            or control in seen
            or (control != 'polyaft' and response == 'sfizz_callback')
            or (not linear_amplitude and not amount)
            or not low <= amount <= high
            or amount / divisor != route.points[-1].amount
            or route
            != route_depth_control(
                carrier.name, control, amount / divisor, operation=operation
            )
        ):
            return None
        value = amount / 100 if linear_amplitude else amount
        ranges.append((min(0, value), max(0, value)))
        control_opcodes[_lfo_control_opcode(opcode, control)] = _number_text(amount)
        seen.add(control)
    if (
        not ranges
        or route_depth_range_scale(
            depth_field, base, ranges, allow_zero='polyaft' in seen
        )
        != scale
    ):
        return None
    standard = _numbered_lfo_export(
        slot,
        numbered_eq_route(carrier.source, eq_destination, 1)
        if eq_destination is not None
        else numbered_spatial_route(carrier.source, spatial, carrier.target, 1)
        if spatial is not None
        else numbered_lfo_route(
            carrier.source, field, 1, extent, signed_amplitude=linear_amplitude
        ),
        output_rate,
        filter_destination=filter_destination,
        eq_destination=eq_destination,
    )
    if standard is None:
        return None
    values, reference = standard
    values[opcode] = _number_text(base)
    values.update(control_opcodes)
    curves.update(pending_curves)
    return values, reference, routes


def _pitch_modulation_export(
    document: SampleInstrumentScore,
    slot: Slot,
    controllers: dict[str, int],
    bend_control: str | None,
    curves: ExportControllerCurves,
    *,
    pressure_control: str | None,
    key_pressure_control: str | None,
    direct_key_pressure_response: DirectKeyPressureResponse,
    allow_zero_rate: bool,
    lfo_depth_response: LfoDepthResponse,
    lfo_inputs: Mapping[str, LfoControlInput],
) -> tuple[dict[str, str], list[modulation.Route], set[str]]:
    target = modulation.Target(name='processing', parameter='tuning_cents')
    routes = [r for r in slot.modulation.routes if r.target == target]
    if not routes or document.body.settings.processing.tuning_cents:
        return {}, [], set()
    center = _pitch_key(slot.mapping.reference_pitch_hz)
    if slot.mapping.pitch_tracking and (
        center is None
        or slot.mapping.reference_pitch_hz != 440.0 * 2 ** ((center - 69) / 12)
    ):
        return {}, [], set()
    values: dict[str, str] = {}
    generators: set[str] = set()
    pending_curves = curves.copy()
    depth_routes: list[modulation.Route] = []
    for route in routes:
        if (
            route.operation != modulation.Operation.add
            or route.unit != modulation.Unit.cents
        ):
            return {}, [], set()
        if 'bend_up' not in values:
            bend = _pitch_bend_export(slot, route, bend_control)
            if bend is not None:
                values.update(bend)
                continue
        destination = (
            'oscillator_detune'
            if isinstance(slot, GeneratedSampleSlot)
            and isinstance(slot.source, UnisonSource)
            and route.source.startswith('oscillator_detune-cc-')
            else 'pitch'
        )
        if cc := _continuous_cc_export(
            slot,
            route,
            controllers,
            pending_curves,
            destination,
            pressure_control=pressure_control,
            key_pressure_control=key_pressure_control,
            direct_key_pressure_response=direct_key_pressure_response,
        ):
            if values.keys() & cc.keys():
                return {}, [], set()
            values.update(cc)
            continue
        if (
            len(route.points) != 2
            or route.interpolation != modulation.Interpolation.linear
        ):
            return {}, [], set()
        if route.source.startswith('numbered-lfo-'):
            if (
                numbered := _numbered_audio_lfo_export(
                    slot,
                    route,
                    _output_rate(document),
                    lfo_depth_response,
                    lfo_inputs,
                    pending_curves,
                )
            ) is None:
                return {}, [], set()
            opcodes, reference, consumed = numbered
            depth_routes.extend(consumed)
            values.update(opcodes)
            generators.add(reference)
            continue
        if route.source.startswith('flex-envelope-'):
            if (
                flex := flex_envelope_export(
                    slot, route, 'pitch', lfo_inputs, pending_curves
                )
            ) is None:
                return {}, [], set()
            opcodes, reference, consumed = flex
            depth_routes.extend(consumed)
            if values.keys() & opcodes.keys():
                return {}, [], set()
            values.update(opcodes)
            generators.add(reference)
            continue
        start, end = route.points
        if (
            (start.input, end.input) == (0, 1)
            and start.amount == 0
            and 0 < abs(end.amount) <= 9600
            and end.amount == round(end.amount)
            and _event_source(slot, route, 'velocity', 1)
            and 'pitch_veltrack' not in values
        ):
            values['pitch_veltrack'] = _number_text(end.amount)
        elif (
            center is not None
            and slot.mapping.pitch_tracking
            and (start.input, end.input) == (0, 127)
            and _event_source(slot, route, 'key', 127)
            and 'pitch_keytrack' not in values
        ):
            if max(abs(start.amount), abs(end.amount)) > 1300 * 127:
                return {}, [], set()
            delta = round((end.amount - start.amount) / 127)
            tracking = 100 + delta
            if (
                not -1200 <= tracking <= 1200
                or tracking in (0, 100)
                or start.amount != -center * delta
                or end.amount != (127 - center) * delta
            ):
                return {}, [], set()
            values['pitch_keytrack'] = str(tracking)
        elif (
            lfo_depth_response != 'diagnose'
            and 'pitchlfo_depth' not in values
            and (
                live := _legacy_lfo_depth_export(
                    slot,
                    route,
                    'pitchlfo',
                    lfo_inputs,
                    _output_rate(document),
                    pending_curves,
                    allow_zero_rate=allow_zero_rate,
                    callback_cc=lfo_depth_response == 'sfizz_callback',
                )
            )
            is not None
        ):
            opcodes, consumed = live
            depth_routes.extend(consumed)
            values.update(opcodes)
            generators.add(f'sfz-{route.source}')
        elif (
            'pitchlfo_depth' not in values
            and (
                lfo := _lfo_export(
                    slot,
                    route,
                    'pitchlfo',
                    _output_rate(document),
                    allow_zero_rate=allow_zero_rate,
                )
            )
            is not None
        ):
            opcodes, reference, _ = lfo
            values.update(opcodes)
            generators.add(reference)
        else:
            return {}, [], set()
    if (
        additive_parameter(routes, slot.processing.tuning_cents)
        not in slot.modulation.parameters
    ):
        return {}, [], set()
    curves.update(pending_curves)
    return values, [*routes, *depth_routes], generators


def _pitch_bend_export(
    slot: Slot, route: modulation.Route, control: str | None
) -> dict[str, str] | None:
    if (
        control is None
        or slot.control_trigger is None
        and slot.trigger != enums.TriggerKind.start
        or route.target
        != modulation.Target(name='processing', parameter='tuning_cents')
        or route.operation != modulation.Operation.add
        or route.unit != modulation.Unit.cents
        or modulation.Source(name=route.source, scope='part', minimum=-1, maximum=1)
        not in slot.modulation.sources
    ):
        return None
    binding = next((b for b in slot.bindings if b.name == route.source), None)
    if not isinstance(binding, processing.ControlBinding) or binding.control != control:
        return None
    milliseconds = 1000 * binding.smoothing
    if milliseconds.denominator != 1 or not 0 <= milliseconds <= 65535:
        return None
    if route.interpolation == modulation.Interpolation.step:
        stepped = stepped_bend_values(route.points)
        if stepped is None:
            return None
        up, down, step = stepped
        values = {
            'bend_down': _number_text(down),
            'bend_up': _number_text(up),
            'bend_step': _number_text(step),
        }
    else:
        if route.interpolation != modulation.Interpolation.linear or [
            p.input for p in route.points
        ] != [-1, -8191 / 8192, 0, 1]:
            return None
        down, plateau, center, up = (p.amount for p in route.points)
        if down != plateau or center or max(abs(up), abs(down)) > 12000:
            return None
        values = {'bend_down': _number_text(down), 'bend_up': _number_text(up)}
    if milliseconds:
        values['bend_smooth'] = str(milliseconds.numerator)
    return values


def _continuous_cc_export(
    slot: Slot,
    route: modulation.Route,
    controllers: dict[str, int],
    curves: ExportControllerCurves,
    target: str,
    *,
    pressure_control: str | None = None,
    key_pressure_control: str | None = None,
    direct_key_pressure_response: DirectKeyPressureResponse = 'diagnose',
) -> dict[str, str] | None:
    ratio = CONTROLLER_RATIOS.get(target)
    linear_depth = target in ('amplitude', 'oscillator_mod_depth')
    spatial = target in STEREO_TARGETS
    percent = linear_depth or spatial
    eq = EQ_FIELDS.get(target.partition('_')[2])
    if eq is None:
        low, high, _, limit = CONTROLLER_DEPTHS[target]
        unit = (
            modulation.Unit.normalized
            if spatial
            else modulation.Unit.ratio
            if ratio or linear_depth
            else modulation.Unit.cents
        )
    else:
        _, unit, limit, _ = eq
        low, high = -limit, limit
    binding = next((b for b in slot.bindings if b.name == route.source), None)
    if not isinstance(binding, processing.ControlBinding):
        return None
    channel_pressure = binding.control == pressure_control
    key_pressure = binding.control == key_pressure_control
    pressure = channel_pressure or key_pressure
    callback = binding.callback
    number = (
        CHANNEL_PRESSURE_CC
        if channel_pressure
        else POLYPHONIC_PRESSURE_CC
        if key_pressure
        else controllers.get(binding.control)
    )
    if (
        number is None
        or (pressure and target not in DIRECT_PRESSURE_TARGETS)
        or (channel_pressure and binding.smoothing)
        or (
            key_pressure
            and direct_key_pressure_response
            != ('sfizz_callback' if callback is not None else 'portable_step')
        )
        or (callback is not None and channel_pressure)
        or (
            key_pressure
            and (slot.trigger != enums.TriggerKind.start or slot.control_trigger)
        )
        or (
            eq is None
            and target not in ('pitch', 'volume')
            and route.source != f'{target}-cc-{number}'
        )
        or route.interpolation
        != (
            modulation.Interpolation.exponential
            if ratio
            else modulation.Interpolation.linear
        )
        or route.operation
        != (
            modulation.Operation.multiply
            if ratio or linear_depth
            else modulation.Operation.add
        )
        or route.unit != unit
        or modulation.Source(
            name=route.source,
            scope='trigger' if key_pressure else 'part',
            minimum=route.points[0].input if callback is not None else 0,
            maximum=route.points[-1].input if callback is not None else 1,
        )
        not in slot.modulation.sources
    ):
        return None
    milliseconds = 1000 * binding.smoothing
    if milliseconds.denominator != 1 or not 0 <= milliseconds <= 65535:
        return None
    if callback is not None:
        return _callback_cc_export(
            route,
            callback,
            curves,
            target,
            ratio,
            percent,
            (low, high),
            milliseconds.numerator,
            cc=number,
        )
    candidates = range(4) if len(route.points) == 2 else range(4, 7)
    if channel_pressure:
        candidates = range(1)
    for curve in candidates:
        amount = route.points[0 if curve in (2, 3, 6) else -1].amount
        if ratio:
            depths = _ratio_amount_candidates(amount, *ratio)
        elif percent:
            estimate = amount * 100
            depths = [
                estimate,
                math.nextafter(estimate, -math.inf),
                math.nextafter(estimate, math.inf),
            ]
        else:
            depths = [amount]
        depth = next(
            (
                d
                for d in depths
                if (d or linear_depth)
                and low <= d <= high
                and controller_points(d, curve, ratio=ratio, percent=percent)
                == route.points
            ),
            None,
        )
        if depth is not None:
            break
    else:
        if (
            channel_pressure
            or len(route.points) != 128
            or any(p.input != i / 127 for i, p in enumerate(route.points))
        ):
            return None
        if ratio:
            base, scale = ratio
            amounts: list[float] = []
            for point in route.points:
                value = next(
                    (
                        d
                        for d in _ratio_amount_candidates(point.amount, base, scale)
                        if abs(d) <= limit and base ** (d / scale) == point.amount
                    ),
                    None,
                )
                if value is None:
                    return None
                amounts.append(value)
            levels = tuple(amounts)
        elif percent:
            levels = tuple(p.amount for p in route.points)
            if any(abs(v) > limit / 100 for v in levels):
                return None
        else:
            levels = tuple(p.amount for p in route.points)
            if any(abs(v) > limit for v in levels):
                return None
        curve = export_controller_curve(curves, levels)
        if curve is None:
            return None
        depth = 100.0 if percent else 1.0
    values = {f'{target}_oncc{number}': _number_text(depth)}
    if curve:
        values[f'{target}_curvecc{number}'] = str(curve)
    if milliseconds:
        values[f'{target}_smoothcc{number}'] = str(milliseconds.numerator)
    return values


def _callback_cc_export(
    route: modulation.Route,
    response: processing.CallbackControlResponse,
    curves: ExportControllerCurves,
    target: str,
    ratio: tuple[int, int] | None,
    percent: bool,
    bounds: tuple[int, int],
    milliseconds: int,
    *,
    cc: int = 130,
) -> dict[str, str] | None:
    if len(route.points) != 2 or (response.initial is not None and not milliseconds):
        return None
    endpoint = route.points[-1]
    if endpoint.input < 1:
        return None
    estimates = (
        _ratio_amount_candidates(endpoint.amount, *ratio)
        if ratio
        else list(nearby_values(endpoint.amount * (100 if percent else 1)))
    )
    depth = next(
        (
            d
            for estimate in estimates
            for d in nearby_values(estimate / endpoint.input)
            if bounds[0] <= d <= bounds[1]
            and callback_pressure_points(response, d, ratio, percent) == route.points
        ),
        None,
    )
    if (
        depth is None
        or (
            step := callback_pressure_authored_step(
                depth,
                response.step,
                percent=cc < 128 and percent,
            )
        )
        is None
    ):
        return None
    if cc == 129:
        curve = export_channel_pressure_curve(response, curves)
    elif cc == 130:
        curve = callback_pressure_curve_index(response)
        if response.initial is not None or curve is None:
            return None
        builtin = controller_points(1, curve if curve <= 6 else 0)
        levels = curves.get(curve) or tuple(p.amount for p in builtin)
        if tuple(response.points) != levels:
            return None
    else:
        curve = export_callback_cc_curve(response, curves)
    if curve is None:
        return None
    values = {f'{target}_oncc{cc}': _number_text(depth)}
    if curve:
        values[f'{target}_curvecc{cc}'] = str(curve)
    if milliseconds:
        values[f'{target}_smoothcc{cc}'] = str(milliseconds)
    if step:
        values[f'{target}_stepcc{cc}'] = _number_text(step)
    return values


def _ratio_amount_candidates(gain: float, base: int, scale: int) -> list[float]:
    if gain <= 0:
        return []
    logarithm = math.log10 if base == 10 else math.log2
    estimate = scale * logarithm(gain)
    return [estimate] + [
        math.nextafter(estimate, direction, steps=distance)
        for distance in range(1, 5)
        for direction in (-math.inf, math.inf)
    ]


def _event_source(slot: Slot, route: modulation.Route, kind: str, maximum: int) -> bool:
    return (
        any(b.name == route.source and b.kind == kind for b in slot.bindings)
        and modulation.Source(
            name=route.source, scope='voice', minimum=0, maximum=maximum
        )
        in slot.modulation.sources
    )


def _amplitude_velocity_route(slot: Slot, route: modulation.Route) -> bool:
    points = route.points
    if _event_source(slot, route, 'note_velocity', 2):
        if (
            slot.control_trigger is None
            or slot.trigger != enums.TriggerKind.start
            or points[-1] != modulation.Point(input=2, amount=1)
        ):
            return False
        points = points[:-1]
    elif not _event_source(slot, route, 'velocity', 1):
        return False
    return (
        route.target == modulation.Target(name='processing', parameter='amplitude')
        and route.operation == modulation.Operation.multiply
        and route.interpolation == modulation.Interpolation.linear
        and bool(points)
        and all(_velocity_number(p.input) is not None for p in points)
        and all(0 <= p.amount <= 1 for p in points)
    )


def _key_gain_export(
    document: SampleInstrumentScore, slot: Slot, route: modulation.Route
) -> tuple[Opcode, Opcode] | None:
    if (
        route.target != modulation.Target(name='processing', parameter='volume_db')
        or route.operation != modulation.Operation.add
        or route.unit != modulation.Unit.db
        or route.interpolation != modulation.Interpolation.linear
        or [p.input for p in route.points] != [0, 127]
        or not _event_source(slot, route, 'key', 127)
        or document.body.settings.processing.volume_db
        or sum(r.target == route.target for r in slot.modulation.routes) != 1
    ):
        return None
    left, right = (p.amount for p in route.points)
    if left == right or max(abs(left), abs(right)) > 96 * 127:
        return None
    estimate = (right - left) / 127
    if estimate == 0:
        return None
    pivot = -left / estimate
    if not -0.5 <= pivot <= 127.5:
        return None
    center = round(pivot)
    if center == 128:
        return None
    endpoint = 127 - center if center < 64 else -center
    amount = right if center < 64 else left
    depth = next(
        (
            n
            for n in nearby_values(amount / endpoint)
            if -96 <= n <= 12 and -center * n == left and (127 - center) * n == right
        ),
        None,
    )
    base = slot.processing.volume_db
    parameter = modulation.Parameter(
        target=route.target,
        unit=modulation.Unit.db,
        scope=Scope.voice,
        minimum=base + min(0, left, right),
        maximum=base + max(0, left, right),
        default=base,
    )
    if depth is None or parameter not in slot.modulation.parameters:
        return None
    return (
        Opcode(name='amp_keycenter', value=str(center)),
        Opcode(name='amp_keytrack', value=_number_text(depth)),
    )


def _cc_fade_export(
    slot: Slot, route: modulation.Route, controllers: dict[str, int]
) -> tuple[dict[str, str], str | None] | None:
    binding = next((b for b in slot.bindings if b.name == route.source), None)
    if (
        not isinstance(binding, processing.ControlBinding)
        or binding.smoothing != Fraction(1, 200)
        or (number := controllers.get(binding.control)) is None
        or route.name != route.source
        or route.name not in (f'cc-xfin-{number}', f'cc-xfout-{number}')
        or route.target != modulation.Target(name='processing', parameter='amplitude')
        or route.unit != modulation.Unit.ratio
        or route.operation != modulation.Operation.multiply
        or modulation.Source(name=route.source, scope='part', minimum=0, maximum=1)
        not in slot.modulation.sources
    ):
        return None
    incoming = route.name == f'cc-xfin-{number}'
    prefix = 'xfin' if incoming else 'xfout'
    law = None
    if route.interpolation == modulation.Interpolation.step:
        start = (
            _velocity_number(route.points[-1].input)
            if incoming and route.points[0].amount == 0
            else 0
            if incoming
            else 127
        )
        if start is None:
            return None
        end = min(start, 126)
        if cc_fade_points(incoming, start, end, False)[0] != route.points:
            return None
    elif route.interpolation == modulation.Interpolation.linear:
        start, end = map(
            _velocity_number, (route.points[0].input, route.points[-1].input)
        )
        if start is None or end is None or not 0 <= start < end <= 126:
            return None
        if cc_fade_points(incoming, start, end, False)[0] == route.points:
            law = 'gain' if end - start > 1 else None
        elif cc_fade_points(incoming, start, end, True)[0] == route.points:
            law = 'power'
        else:
            return None
    else:
        return None
    return {
        f'{prefix}_locc{number}': str(start),
        f'{prefix}_hicc{number}': str(end),
    }, law


def _amplitude_lfo_export(
    document: SampleInstrumentScore,
    slot: Slot,
    controllers: dict[str, int],
    cc_crossfade_response: CcCrossfadeResponse,
    curves: ExportControllerCurves,
    lfo_depth_response: LfoDepthResponse,
    *,
    pressure_control: str | None,
    key_pressure_control: str | None,
    direct_key_pressure_response: DirectKeyPressureResponse,
    allow_zero_rate: bool,
    lfo_inputs: Mapping[str, LfoControlInput],
    beat_lfos: Collection[str],
) -> tuple[dict[str, str], list[modulation.Route], set[str]]:
    target = modulation.Target(name='processing', parameter='amplitude')
    routes = [r for r in slot.modulation.routes if r.target == target]
    values: dict[str, str] = {}
    generators: set[str] = set()
    supported: list[modulation.Route] = []
    fade_laws: set[str] = set()
    pending_curves = curves.copy()
    velocity = False
    for route in routes:
        if _amplitude_velocity_route(slot, route) and not velocity:
            velocity = True
            continue
        if (
            cc_crossfade_response == 'sfizz_endpoints'
            and (fade := _cc_fade_export(slot, route, controllers)) is not None
        ):
            opcodes, law = fade
            if values.keys() & opcodes.keys():
                return {}, [], set()
            values.update(opcodes)
            if law:
                fade_laws.add(law)
            supported.append(route)
            continue
        if cc := _continuous_cc_export(
            slot,
            route,
            controllers,
            pending_curves,
            'volume',
            pressure_control=pressure_control,
            key_pressure_control=key_pressure_control,
            direct_key_pressure_response=direct_key_pressure_response,
        ) or _continuous_cc_export(
            slot,
            route,
            controllers,
            pending_curves,
            'amplitude',
            pressure_control=pressure_control,
            key_pressure_control=key_pressure_control,
            direct_key_pressure_response=direct_key_pressure_response,
        ):
            if values.keys() & cc.keys():
                return {}, [], set()
            values.update(cc)
            supported.append(route)
            continue
        if (
            lfo_depth_response != 'diagnose'
            and 'amplfo_depth' not in values
            and (
                live := _legacy_lfo_depth_export(
                    slot,
                    route,
                    'amplfo',
                    lfo_inputs,
                    _output_rate(document),
                    pending_curves,
                    allow_zero_rate=allow_zero_rate,
                    callback_cc=lfo_depth_response == 'sfizz_callback',
                )
            )
            is not None
        ):
            opcodes, depth_routes = live
            reference = AMPLFO_REFERENCE
            supported.extend(depth_routes)
        elif route.source.startswith('numbered-lfo-'):
            if (
                lfo := _numbered_audio_lfo_export(
                    slot,
                    route,
                    _output_rate(document),
                    lfo_depth_response,
                    lfo_inputs,
                    pending_curves,
                    beat_lfo=route.source in beat_lfos,
                )
            ) is None:
                return {}, [], set()
            opcodes, reference, depth_routes = lfo
            supported.extend(depth_routes)
        elif route.source.startswith('flex-envelope-'):
            destination = (
                'amplitude'
                if route.interpolation == modulation.Interpolation.linear
                else 'volume'
            )
            if (
                flex := flex_envelope_export(
                    slot, route, destination, lfo_inputs, pending_curves
                )
            ) is None:
                return {}, [], set()
            opcodes, reference, consumed = flex
            supported.extend(consumed)
        elif (
            'amplfo_depth' not in values
            and (
                legacy := _lfo_export(
                    slot,
                    route,
                    'amplfo',
                    _output_rate(document),
                    allow_zero_rate=allow_zero_rate,
                )
            )
            is not None
        ):
            opcodes, reference, _ = legacy
        else:
            return {}, [], set()
        values.update(opcodes)
        generators.add(reference)
        supported.append(route)
    if (
        not supported
        or ratio_parameter(routes, target) not in slot.modulation.parameters
    ):
        return {}, [], set()
    if len(fade_laws) > 1:
        return {}, [], set()
    if fade_laws:
        values['xf_cccurve'] = next(iter(fade_laws))
    curves.update(pending_curves)
    return values, supported, generators


def _spatial_destination(route: modulation.Route) -> str | None:
    if route.target.name != 'processing':
        return None
    if route.target.parameter == 'pan':
        return 'pan'
    if is_legacy_position_route(route):
        return 'position'
    return next(
        (n for n, p in STEREO_TARGETS.items() if p == route.target.parameter), None
    )


def _has_spatial_processing(
    document: SampleInstrumentScore, slot: Slot, stereo: bool
) -> bool:
    bases = (
        {'stereo_balance': 0, 'stereo_width': 1, 'stereo_position': 0}
        if stereo
        else {'pan': 0}
    )
    return any(
        any(getattr(s.processing, n) != v for n, v in bases.items())
        or any(
            r.target.name == 'processing' and r.target.parameter in bases
            for r in s.modulation.routes
        )
        for s in (document.body.settings, slot)
    )


def _spatial_modulation_export(
    document: SampleInstrumentScore,
    slot: Slot,
    controllers: dict[str, int],
    curves: ExportControllerCurves,
    *,
    pressure_control: str | None,
    key_pressure_control: str | None,
    direct_key_pressure_response: DirectKeyPressureResponse,
    lfo_depth_response: LfoDepthResponse,
    lfo_inputs: Mapping[str, LfoControlInput],
) -> tuple[dict[str, str], list[modulation.Route], set[str]]:
    routes = [r for r in slot.modulation.routes if _spatial_destination(r) is not None]
    if not routes:
        return {}, [], set()
    groups: dict[modulation.Target, list[modulation.Route]] = {}
    for route in routes:
        groups.setdefault(route.target, []).append(route)
    stereo = all(t.parameter != 'pan' for t in groups)
    legacy = any(is_legacy_position_route(r) for r in routes)
    outputs = next(
        p.stream.channels for p in document.outputs if isinstance(p.stream, AudioType)
    )
    paired = outputs != ['left', 'right']
    if (
        (not stereo and len(groups) != 1)
        or any(
            additive_parameter(group, getattr(slot.processing, target.parameter))
            not in slot.modulation.parameters
            for target, group in groups.items()
        )
        or (
            (paired or stereo)
            and (
                document.body.pan_law != processing.PanLaw.sfizz
                or processing.spatial_pair_start(outputs, slot.channels, stereo=stereo)
                is None
            )
        )
        or (
            legacy
            and (
                len(groups) != 1
                or slot.processing.pan
                or slot.processing.stereo_width != 1
                or slot.processing.stereo_position
                or document.body.settings.processing.pan
                or document.body.settings.processing.stereo_balance
                or document.body.settings.processing.stereo_width != 1
                or document.body.settings.processing.stereo_position
                or any(not is_legacy_position_route(r) for r in routes)
            )
        )
    ):
        return {}, [], set()
    pending_curves = curves.copy()
    values: dict[str, str] = {}
    generators: set[str] = set()
    depth_routes: list[modulation.Route] = []
    for route in routes:
        destination = _spatial_destination(route)
        assert destination is not None
        if route.source.startswith('numbered-lfo-'):
            lfo = _numbered_audio_lfo_export(
                slot,
                route,
                _output_rate(document),
                lfo_depth_response,
                lfo_inputs,
                pending_curves,
            )
            if lfo is None:
                return {}, [], set()
            opcodes, reference, consumed = lfo
            depth_routes.extend(consumed)
            generators.add(reference)
        elif route.source.startswith('flex-envelope-'):
            flex = flex_envelope_export(
                slot, route, destination, lfo_inputs, pending_curves
            )
            if flex is None:
                return {}, [], set()
            opcodes, reference, consumed = flex
            depth_routes.extend(consumed)
            generators.add(reference)
        else:
            cc = _continuous_cc_export(
                slot,
                route,
                controllers,
                pending_curves,
                destination,
                pressure_control=pressure_control,
                key_pressure_control=key_pressure_control,
                direct_key_pressure_response=direct_key_pressure_response,
            )
            if cc is None:
                return {}, [], set()
            opcodes = cc
        if any(
            values[k] != opcodes[k]
            or not route.source.startswith(('numbered-lfo-', 'flex-envelope-'))
            for k in values.keys() & opcodes.keys()
        ):
            return {}, [], set()
        values.update(opcodes)
    curves.update(pending_curves)
    return values, routes + depth_routes, generators


def _modulation_opcodes(
    document: SampleInstrumentScore,
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    exported_routes: list[modulation.Route],
    generators: set[str],
    controllers: dict[str, int],
    bend_control: str | None,
    curves: ExportControllerCurves,
    cc_crossfade_response: CcCrossfadeResponse,
    *,
    pressure_control: str | None,
    key_pressure_control: str | None = None,
    direct_key_pressure_response: DirectKeyPressureResponse = 'diagnose',
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    active_lfo_rates: Collection[str] = (),
    beat_lfos: Collection[str] = (),
    lfo_inputs: Mapping[str, LfoControlInput] | None = None,
) -> tuple[list[Opcode], list[modulation.Point]]:
    supported: list[modulation.Route] = []
    pitch, pitch_routes, pitch_generators = _pitch_modulation_export(
        document,
        slot,
        controllers,
        bend_control,
        curves,
        pressure_control=pressure_control,
        key_pressure_control=key_pressure_control,
        direct_key_pressure_response=direct_key_pressure_response,
        allow_zero_rate=f'sfz-{LEGACY_LFO_SOURCES["pitchlfo"]}' in active_lfo_rates,
        lfo_depth_response=lfo_depth_response,
        lfo_inputs=controllers if lfo_inputs is None else lfo_inputs,
    )
    volume, volume_routes, volume_generators = _amplitude_lfo_export(
        document,
        slot,
        controllers,
        cc_crossfade_response,
        curves,
        lfo_depth_response,
        pressure_control=pressure_control,
        key_pressure_control=key_pressure_control,
        direct_key_pressure_response=direct_key_pressure_response,
        allow_zero_rate=AMPLFO_REFERENCE in active_lfo_rates,
        beat_lfos=beat_lfos,
        lfo_inputs=controllers if lfo_inputs is None else lfo_inputs,
    )
    spatial, spatial_routes, spatial_generators = _spatial_modulation_export(
        document,
        slot,
        controllers,
        curves,
        pressure_control=pressure_control,
        key_pressure_control=key_pressure_control,
        direct_key_pressure_response=direct_key_pressure_response,
        lfo_depth_response=lfo_depth_response,
        lfo_inputs=controllers if lfo_inputs is None else lfo_inputs,
    )
    generators.update(pitch_generators, volume_generators, spatial_generators)
    result = [Opcode(name=n, value=v) for n, v in (pitch | volume | spatial).items()]
    pair_routes: list[modulation.Route] = []
    for field, opcode in (
        ('detune_cents', 'oscillator_detune'),
        ('depth_scale', 'oscillator_mod_depth'),
    ):
        address = modulation.Target(name='oscillator-pair', parameter=field)
        routes = [r for r in slot.modulation.routes if r.target == address]
        if not routes:
            continue
        parameter = (
            ratio_parameter(routes, address)
            if field == 'depth_scale'
            else additive_parameter(routes, 0)
        )
        if parameter not in slot.modulation.parameters:
            continue
        pending_curves = curves.copy()
        opcodes: dict[str, str] = {}
        for route in routes:
            cc = _continuous_cc_export(slot, route, controllers, pending_curves, opcode)
            if cc is None or opcodes.keys() & cc.keys():
                break
            opcodes.update(cc)
        else:
            curves.update(pending_curves)
            result.extend(Opcode(name=n, value=v) for n, v in opcodes.items())
            pair_routes.extend(routes)
    for i, curve in enumerate(slot.modulation.routes):
        if (
            curve in exported_routes
            or curve in pitch_routes
            or curve in volume_routes
            or curve in spatial_routes
            or curve in pair_routes
        ):
            continue
        if _amplitude_velocity_route(slot, curve):
            supported.append(curve)
            continue
        if (gain := _key_gain_export(document, slot, curve)) is not None:
            result.extend(gain)
            continue
        _issue(
            issues,
            f'{path}.modulation.routes[{i}]',
            curve,
            'Modulation route has no implemented exact SFZ mapping',
        )
    if len(supported) > 1:
        for curve in supported:
            _issue(
                issues,
                f'{path}.modulation',
                curve,
                'Multiple amplitude curves cannot share one SFZ amp_veltrack',
            )
        return [*result, Opcode(name='amp_veltrack', value='0')], []
    if not supported:
        return [*result, Opcode(name='amp_veltrack', value='0')], []
    result.append(Opcode(name='amp_veltrack', value='100'))
    if slot.control_trigger is not None and all(
        p.amount == 1 - (1 - p.input**2) for p in supported[0].points
    ):
        return result, []
    return result, supported[0].points


def _velocity_lines(points: list[modulation.Point]) -> list[str]:
    lines = []
    for point in points:
        if point.input == 2:
            continue
        velocity = _velocity_number(point.input)
        assert velocity is not None
        lines.append(f'amp_velcurve_{velocity}={_number_text(point.amount)}')
    return lines


def _crossfade_opcodes(
    slot: Slot,
    path: str,
    controllers: dict[str, int],
    response: CcCrossfadeResponse,
    issues: list[UnimplementedFeature],
) -> list[Opcode]:
    result: list[Opcode] = []
    curves: dict[str, enums.FadeCurve] = {}
    for i, fade in enumerate(slot.crossfades):
        cc_number = ''
        if fade.curve == enums.FadeCurve.square_root and slot.control_trigger is None:
            _issue(
                issues,
                f'{path}.crossfades[{i}].curve',
                fade.curve,
                'Square-root onset fades require the mixed SFZ controller profile',
            )
            continue
        if isinstance(fade, crossfade.ControlCrossfade):
            number = controllers.get(fade.control)
            start, end = map(_velocity_number, (fade.start, fade.end))
            if (
                number is None
                or response != 'portable_ramp'
                or fade.scope != 'part'
                or fade.smoothing_seconds != 0.005
                or fade.curve != enums.FadeCurve.linear
                or start is None
                or end is None
                or not 0 <= start < end <= 127
                or (fade.start, fade.end) != (start / 127, end / 127)
            ):
                _issue(
                    issues,
                    f'{path}.crossfades[{i}]',
                    fade,
                    'SFZ CC crossfade requires a bound 7-bit CC '
                    'and the portable ramp profile',
                )
                continue
            suffix, cc_number = 'cc', str(number)
        elif fade.input == enums.CrossfadeInput.velocity:
            start = _velocity_number(fade.start)
            end = _velocity_number(fade.end)
            if (
                slot.control_trigger is not None
                and fade.direction == enums.FadeDirection.fade_out
            ):
                if fade.end == SFIZZ_VELOCITY_OUT_MAXIMUM:
                    end = 127
                elif end == 127:
                    _issue(
                        issues,
                        f'{path}.crossfades[{i}].end',
                        fade.end,
                        'SFZ outgoing velocity fades end before maximum velocity',
                    )
                    continue
            if start is None or end is None:
                _issue(
                    issues,
                    f'{path}.crossfades[{i}]',
                    fade,
                    'SFZ velocity crossfades require integer multiples of 1/127',
                )
                continue
            suffix = 'vel'
        else:
            start, end, suffix = fade.start, fade.end, 'key'
            if (
                slot.control_trigger is not None
                and fade.direction == enums.FadeDirection.fade_out
                and 0 <= end - 256 < start
            ):
                end -= 256
            if not (0 <= start <= 127 and 0 <= end <= 127):
                _issue(
                    issues,
                    f'{path}.crossfades[{i}]',
                    fade,
                    'SFZ key crossfade bounds must encode a MIDI key interval',
                )
                continue
        if suffix in curves and curves[suffix] != fade.curve:
            _issue(
                issues,
                f'{path}.crossfades[{i}].curve',
                fade.curve,
                'SFZ permits only one crossfade curve per input in a region',
            )
            continue
        curves[suffix] = fade.curve
        prefix = 'xfin' if fade.direction == enums.FadeDirection.fade_in else 'xfout'
        result.extend(
            [
                Opcode(name=f'{prefix}_lo{suffix}{cc_number}', value=str(start)),
                Opcode(name=f'{prefix}_hi{suffix}{cc_number}', value=str(end)),
            ]
        )
    for suffix, curve in curves.items():
        result.append(
            Opcode(
                name=f'xf_{suffix}curve',
                value='gain' if curve == enums.FadeCurve.linear else 'power',
            )
        )
    return result


def _slot_issues(
    slot: Slot,
    path: str,
    issues: list[UnimplementedFeature],
    exported_generators: set[str] | None = None,
) -> None:
    for name in ('take', 'microphone', 'alignment_frames'):
        if value := getattr(slot, name):
            _issue(
                issues,
                f'{path}.{name}',
                value,
                'Linked microphone takes have no exact SFZ conversion',
            )
    if slot.selection:
        _issue(
            issues,
            f'{path}.selection',
            slot.selection,
            'SFZ alternate-selection behavior is not represented',
        )
    for name, value in slot.envelfos.items():
        if exported_generators is not None and name in exported_generators:
            continue
        _issue(
            issues,
            f'{path}.envelfos.{name}',
            value,
            'Envelfo has no implemented exact SFZ region mapping',
        )


def _pitch_key(value: float | None) -> int | None:
    if value is None:
        return None
    key = round(69 + 12 * math.log2(value / 440))
    return key if 0 <= key <= 127 else None


def _output_rate(document: SampleInstrumentScore) -> float:
    output = next(p.stream for p in document.outputs if isinstance(p.stream, AudioType))
    rate = next(t.rate for t in document.timebases if t.name == output.timebase)
    return rate.numerator / rate.denominator


def _velocity_number(value: object) -> int | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    scaled = value * 127
    rounded = round(scaled)
    return rounded if math.isclose(scaled, rounded, rel_tol=0, abs_tol=1e-12) else None


def _inclusive_end(value: int) -> int:
    return value - 1


def _number_text(value: object) -> str:
    assert isinstance(value, (int, float)) and not isinstance(value, bool)
    number = float(value)
    if number == 0:
        return '0'
    if number.is_integer():
        return str(int(number))
    return repr(number)


def _safe_sample(value: str) -> bool:
    return (
        _safe_value(value, allow_hash=True)
        and value == value.strip()
        and INLINE_VARIABLE.search(value) is None
        and not value.startswith('*')
        and DELIMITED_INLINE_DIRECTIVE.search(value, 1) is None
    )


def _safe_value(value: str, *, allow_hash: bool = False) -> bool:
    return (allow_hash or '#' not in value) and not any(
        token in value for token in ('\n', '\r', '//', '/*', '<', '=')
    )


def _issue(
    issues: list[UnimplementedFeature], path: str, value: object, reason: str
) -> None:
    issue = UnimplementedFeature(
        location=InstrumentLocation(path=path),
        value=_json_value(value),
        reason=reason,
    )
    issues.append(issue)


def _json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(',', ':'),
        default=_json_default,
    )


def _json_default(value: object) -> object:
    if isinstance(value, Fraction):
        return str(value)
    if isinstance(value, base.Model):
        return value.model_dump(mode='json')
    raise TypeError(f'Cannot serialize {type(value).__name__} as JSON')


def _json_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, base.Model):
        return value.model_dump_json(exclude_none=False)
    return _json(value)
