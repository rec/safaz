"""Compile parsed SFZ regions into a native sample instrument."""

import re
from collections.abc import Collection
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import isfinite, log10, prod
from pathlib import PurePosixPath
from typing import Literal

from ufor import envelfo, modulation, segments
from ufor.approach import ExponentialApproach
from ufor.assets import (
    AudioAsset,
    AudioDescription,
    ContentIdentity,
    RelativeFileLocation,
)
from ufor.control import Scope
from ufor.interface import AudioBinding, EventType, Input, Output, PerformanceBinding
from ufor.number import bounded_number
from ufor.performance_binding import (
    MidiController,
    MidiPerformanceInput,
    MidiPitchBend,
    PerformanceBindingScore,
    PerformanceInputBinding,
)
from ufor.samples import controls, crossfade, enums, playback, processing, selection
from ufor.samples.instrument import (
    GeneratedSampleSlot,
    SampleInstrument,
    SampleInstrumentScore,
    SampleSettings,
    SampleSlot,
    Slot,
)
from ufor.samples.loop_points import CallbackLoopControls
from ufor.samples.metadata import AudioMetadata
from ufor.samples.onset import OnsetGrid
from ufor.samples.source import (
    BandLimitedSource,
    GeneratedSource,
    OscillatorPairSource,
    PitchedGeneratedSource,
    SilenceSource,
    SineSource,
    UnisonSource,
    generated_input_channels,
)
from ufor.samples.variation import Variation
from ufor.samples.window import SourceWindowControls
from ufor.streams import AudioType
from ufor.time import Rate, Timebase

from .effect_buses import import_effects
from .filter_envelope import filter_envelope
from .filters import (
    EQ_MAX_GAIN_DB,
    EQ_RESPONSES,
    FILTER_RESPONSES,
    cutoff_limit,
    eq_parameters,
    eq_resonance,
    eq_velocity_in_range,
)
from .flex_envelope import FlexEnvelopeResponse, flex_envelopes
from .generated import (
    BAND_LIMITED_SOURCE_WAVES,
    NOISE_SOURCES,
    GeneratedSourceResponse,
    sfizz_unison_voices,
    shift_sine_phase,
)
from .loop_crossfade import DEFAULT_CROSSFADE_SECONDS, pre_entry_crossfade_frames
from .model import (
    MultipleLoops,
    ParsedOpcode,
    ParsedRegion,
    SfzCompileResult,
    SfzLocation,
    SfzMidiBindingRequest,
    SfzSource,
    UnimplementedFeature,
    _channel_routes,
    channel_names,
)
from .modulators import (
    CONTROLLER_DEPTHS,
    CONTROLLER_RATIOS,
    EQ_FIELDS,
    SFIZZ_VELOCITY_OUT_MAXIMUM,
    CcCrossfadeResponse,
    DirectKeyPressureResponse,
    EqLfoResponse,
    FilterLfoResponse,
    LfoBeatResponse,
    LfoDepthResponse,
    LfoRateResponse,
    LfoResponse,
    accepted_lfo,
    additive_parameter,
    binary32,
    callback_cc_curve,
    callback_pressure_curve_index,
    callback_pressure_points,
    callback_pressure_step,
    cc_fade_points,
    controller_points,
    legacy_lfo_can_start_from_zero,
    legacy_lfo_depth_modulation,
    legacy_lfo_depth_route,
    lfo_rate_controls,
    lfo_rate_modulation,
    numbered_eq_route,
    numbered_lfo_route,
    numbered_lfos,
    numbered_signal_minimum,
    numbered_source_extent,
    numbered_spatial_route,
    pitch_wheel_trigger_maximum,
    ratio_parameter,
    selected_wave,
    stepped_bend_points,
    waveform_lfo,
)
from .parser import (
    NOTE,
    NOTES,
    _add_unimplemented,
    _locate_feature,
    _sfz_issue_position,
    sample_paths,
    sample_reference,
)
from .polyphony import (
    MAX_NOTE_VOICES,
    PolyphonyOverflow,
    is_release_pool,
    oversized_batch,
)
from .registry import (
    AMP_VELOCITY_CURVE,
    CHANNEL_PRESSURE_CC,
    CONTINUOUS_CC,
    CONTINUOUS_CC_ALIASES,
    CONTROLLER_CONDITION,
    CONTROLLER_CROSSFADE,
    CONTROLLER_TRIGGER,
    DIRECT_PRESSURE_TARGETS,
    EQUALIZER_BAND,
    FLEX_DEPTH_CC,
    FLEX_ENVELOPE,
    FLEX_STAGE_CC,
    INITIAL_CONTROLLER,
    LOOP_POINT_CC,
    NUMBERED_EQ_FIELDS,
    OPCODE_ALIASES,
    PEDAL_RESERVED_CCS,
    PITCH_BEND_CC,
    POLYPHONIC_PRESSURE_CC,
    SAMPLE_WINDOW_CC,
    lfo_parameter_control,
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
    release_stage,
    sfizz_repeat_span,
)
from .spatial import (
    STEREO_TARGETS,
    OutputResponse,
    canonical_pan_routes,
    stereo_pair_routes,
    stereo_routes,
    valid_stereo_pairs,
)


def compile_instrument(
    source: SfzSource,
    *,
    name: str,
    title: str,
    assets: dict[str, AudioMetadata],
    output_timebase: Timebase,
    output_channels: list[str],
    sample_base: PurePosixPath | None = None,
    output_response: OutputResponse = 'diagnose',
    sequence_counter: Literal['reject', 'all_note_ons'] = 'reject',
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
    filter_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    eq_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    eq_lfo_response: EqLfoResponse = 'diagnose',
    flex_envelope_response: FlexEnvelopeResponse = 'diagnose',
    filter_lfo_response: FilterLfoResponse = 'diagnose',
    filter_envelope_response: Literal['diagnose', 'portable_exponential'] = 'diagnose',
    pitch_lfo_response: LfoResponse = 'diagnose',
    amplitude_lfo_response: LfoResponse = 'diagnose',
    lfo_rate_response: LfoRateResponse = 'diagnose',
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    lfo_beat_response: LfoBeatResponse = 'diagnose',
    pan_lfo_response: Literal[
        'diagnose', 'sfizz_waveforms', 'portable_seeded'
    ] = 'diagnose',
    pitch_bend_response: Literal[
        'diagnose', 'sfizz_symmetric', 'portable_ramp'
    ] = 'diagnose',
    variation_response: Literal['diagnose', 'portable_seeded'] = 'diagnose',
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
    sample_end_response: SampleEndResponse = 'source_exhaustion',
    sample_count_response: SampleCountResponse = 'portable_one_shot',
    sample_sync_response: SampleSyncResponse = 'diagnose',
    generated_source_response: GeneratedSourceResponse = 'diagnose',
    sample_window_response: SampleWindowResponse = 'diagnose',
    loop_point_response: LoopPointResponse = 'diagnose',
    cc_crossfade_response: CcCrossfadeResponse = 'diagnose',
    pitch_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    volume_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    amplitude_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    pan_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    filter_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    filter_pressure_response: Literal['diagnose', 'portable_step'] = 'diagnose',
    direct_key_pressure_response: DirectKeyPressureResponse = 'diagnose',
    eq_cc_response: Literal['diagnose', 'portable_ramp', 'sfizz_callback'] = 'diagnose',
    sfizz_default_cc7_gain: bool = False,
    midi_binding: SfzMidiBindingRequest | None = None,
) -> SfzCompileResult:
    """Build a native document from parsed text and caller-supplied asset facts."""
    if output_response not in ('diagnose', 'stereo_pairs', 'sfizz_static_buses'):
        raise ValueError(f'Unknown SFZ output response: {output_response}')
    if output_response != 'diagnose' and not valid_stereo_pairs(output_channels):
        raise ValueError('SFZ output requires 2 to 32 distinct names in stereo pairs')
    if sequence_counter not in ('reject', 'all_note_ons'):
        raise ValueError(f'Unknown SFZ sequence counter rule: {sequence_counter}')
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
    sostenuto = sostenuto_response == 'sfizz_default'
    if sostenuto and (
        logical_release_response != 'sfizz_callback' or midi_binding is None
    ):
        raise ValueError(
            'SFZ sostenuto requires the callback release profile and a MIDI binding'
        )
    if release_velocity_response not in ('paired_onset', 'sfizz_latest_key'):
        raise ValueError(f'Unknown SFZ release velocity: {release_velocity_response}')
    if controller_trigger_response not in ('portable_message', 'sfizz_changes'):
        raise ValueError(
            f'Unknown SFZ controller trigger response: {controller_trigger_response}'
        )
    if filter_response not in ('diagnose', 'sfizz_rbj'):
        raise ValueError(f'Unknown SFZ filter response: {filter_response}')
    if eq_response not in ('diagnose', 'sfizz_rbj'):
        raise ValueError(f'Unknown SFZ EQ response: {eq_response}')
    if eq_lfo_response not in ('diagnose', 'sfizz_waveforms', 'portable_seeded'):
        raise ValueError(f'Unknown SFZ EQ LFO response: {eq_lfo_response}')
    if lfo_rate_response not in ('diagnose', 'portable_step', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ LFO rate response: {lfo_rate_response}')
    if lfo_depth_response not in ('diagnose', 'portable_step', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ LFO depth response: {lfo_depth_response}')
    if lfo_beat_response not in ('diagnose', 'portable_transport'):
        raise ValueError(f'Unknown SFZ LFO beat response: {lfo_beat_response}')
    if flex_envelope_response not in (
        'diagnose',
        'portable_linear',
        'portable_sampled',
        'portable_stage_entry',
        'portable_dynamic',
        'sfizz_callback',
    ):
        raise ValueError(
            f'Unknown SFZ flexible envelope response: {flex_envelope_response}'
        )
    if filter_lfo_response not in (
        'diagnose',
        'sfizz_triangle',
        'sfizz_parabolic',
        'sfizz_waveforms',
        'portable_seeded',
    ):
        raise ValueError(f'Unknown SFZ filter LFO response: {filter_lfo_response}')
    if filter_envelope_response not in ('diagnose', 'portable_exponential'):
        raise ValueError(
            f'Unknown SFZ filter envelope response: {filter_envelope_response}'
        )
    if pitch_lfo_response not in (
        'diagnose',
        'sfizz_parabolic',
        'sfizz_waveforms',
        'portable_seeded',
    ):
        raise ValueError(f'Unknown SFZ pitch LFO response: {pitch_lfo_response}')
    if amplitude_lfo_response not in (
        'diagnose',
        'sfizz_parabolic',
        'sfizz_waveforms',
        'portable_seeded',
    ):
        raise ValueError(
            f'Unknown SFZ amplitude LFO response: {amplitude_lfo_response}'
        )
    if pan_lfo_response not in ('diagnose', 'sfizz_waveforms', 'portable_seeded'):
        raise ValueError(f'Unknown SFZ pan LFO response: {pan_lfo_response}')
    if pitch_bend_response not in ('diagnose', 'sfizz_symmetric', 'portable_ramp'):
        raise ValueError(f'Unknown SFZ pitch bend response: {pitch_bend_response}')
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
    if cc_crossfade_response not in ('diagnose', 'portable_ramp', 'sfizz_endpoints'):
        raise ValueError(f'Unknown SFZ CC crossfade response: {cc_crossfade_response}')
    if pitch_cc_response not in ('diagnose', 'portable_ramp', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ pitch CC response: {pitch_cc_response}')
    if volume_cc_response not in ('diagnose', 'portable_ramp', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ volume CC response: {volume_cc_response}')
    if amplitude_cc_response not in ('diagnose', 'portable_ramp', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ amplitude CC response: {amplitude_cc_response}')
    if pan_cc_response not in ('diagnose', 'portable_ramp', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ pan CC response: {pan_cc_response}')
    if filter_cc_response not in ('diagnose', 'portable_ramp', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ filter CC response: {filter_cc_response}')
    if filter_pressure_response not in ('diagnose', 'portable_step'):
        raise ValueError(
            f'Unknown SFZ filter pressure response: {filter_pressure_response}'
        )
    if direct_key_pressure_response not in (
        'diagnose',
        'portable_step',
        'sfizz_callback',
    ):
        raise ValueError(
            f'Unknown SFZ direct key pressure response: {direct_key_pressure_response}'
        )
    if eq_cc_response not in ('diagnose', 'portable_ramp', 'sfizz_callback'):
        raise ValueError(f'Unknown SFZ EQ CC response: {eq_cc_response}')
    paths = sample_paths(source, sample_base=sample_base)
    if missing := [p for p in paths if p not in assets]:
        raise ValueError(f'Missing audio metadata for SFZ samples: {missing}')
    asset_ids = {p: f'asset-{i}' for i, p in enumerate(paths, 1)}
    native_assets: list[AudioAsset] = []
    clocks = {output_timebase.name: output_timebase}
    for path in paths:
        metadata = assets[path]
        clock = Timebase(
            name=f'native-{metadata.sample_rate}',
            rate=Rate(numerator=metadata.sample_rate),
        )
        if clock.name in clocks and clocks[clock.name] != clock:
            raise ValueError('Output timebase conflicts with a native asset clock')
        clocks[clock.name] = clock
        channels = channel_names(metadata.channels)
        native_assets.append(
            AudioAsset(
                name=asset_ids[path],
                location=RelativeFileLocation(path=path),
                encoding=metadata.encoding,
                content=ContentIdentity(
                    byte_length=metadata.byte_length, sha256=metadata.sha256
                ),
                audio=AudioDescription(
                    timebase=clock.name, channels=channels, frames=metadata.frames
                ),
            )
        )
    unimplemented = list(source.unimplemented)
    sustain_cc, sustain_low, sostenuto_cc, sostenuto_low = _shared_pedal_settings(
        source.regions, sostenuto, unimplemented
    )
    controller_defaults = _controller_defaults(source.control_opcodes, unimplemented)
    initial_cc7_gain_db = 0.0
    if (
        sfizz_default_cc7_gain
        and 7 not in controller_defaults
        and not source.curves
        and not any(
            re.search(r'cc0*7$', o.opcode) for r in source.regions for o in r.opcodes
        )
    ):
        # sfizz installs its implicit squared CC7 gain only when CC7 is unused.
        initial_cc7_gain_db = 40 * log10(100 / 127)
    articulations = _keyswitches(
        source.regions,
        unimplemented,
        sfizz_changes=controller_trigger_response == 'sfizz_changes',
    )
    controller_numbers = {
        int(match.group(2))
        for region in source.regions
        for opcode in region.opcodes
        if (
            match := CONTROLLER_CONDITION.fullmatch(opcode.opcode)
            or CONTROLLER_TRIGGER.fullmatch(opcode.opcode)
            or CONTROLLER_CROSSFADE.fullmatch(opcode.opcode)
        )
        and not (
            int(match[2]) > 127
            and CONTROLLER_TRIGGER.fullmatch(opcode.opcode)
            and (
                int(match[2]) != PITCH_BEND_CC
                or controller_trigger_response == 'sfizz_changes'
            )
        )
    }
    controller_numbers.update(controller_defaults)
    live_cc_responses = {
        'pitch': pitch_cc_response,
        'oscillator_detune': pitch_cc_response,
        'oscillator_mod_depth': amplitude_cc_response,
        'volume': volume_cc_response,
        'amplitude': amplitude_cc_response,
        'pan': pan_cc_response,
        'position': pan_cc_response,
        'width': pan_cc_response,
        'cutoff': filter_cc_response,
        'cutoff2': filter_cc_response,
        'resonance': filter_cc_response,
        'resonance2': filter_cc_response,
        **{f'eq{i}_{n}': eq_cc_response for i in range(1, 4) for n in EQ_FIELDS},
    }
    sfizz_cc_numbers = {
        int(m[3])
        for r in source.regions
        for d in r.opcodes
        if (m := CONTINUOUS_CC.fullmatch(d.opcode))
        and (m[2] in ('cc', 'oncc') or m[1] in ('amplitude', 'oscillator_mod_depth'))
        and int(m[3]) <= 127
        and live_cc_responses[CONTINUOUS_CC_ALIASES.get(m[1], m[1])] != 'diagnose'
    }
    sfizz_cc_numbers.update(
        m[3]
        for r in source.regions
        for d in r.opcodes
        if (m := lfo_parameter_control(d.opcode))
        and m[2] == 'amount'
        and isinstance(m[3], int)
        and m[3] <= 127
        and (lfo_rate_response if m[1] == 'freq' else lfo_depth_response) != 'diagnose'
    )
    if sample_window_response == 'portable_onset':
        sfizz_cc_numbers.update(
            int(m[2])
            for r in source.regions
            for d in r.opcodes
            if (m := SAMPLE_WINDOW_CC.fullmatch(d.opcode)) and int(m[2]) <= 127
        )
    if loop_point_response != 'diagnose':
        sfizz_cc_numbers.update(
            int(m[1])
            for r in source.regions
            for d in r.opcodes
            if (m := LOOP_POINT_CC.fullmatch(d.opcode)) and int(m[1]) <= 127
        )
    if flex_envelope_response in (
        'portable_stage_entry',
        'portable_dynamic',
        'sfizz_callback',
    ):
        sfizz_cc_numbers.update(
            int(cc[3])
            for r in source.regions
            for d in r.opcodes
            if (envelope := FLEX_ENVELOPE.fullmatch(d.opcode))
            and (cc := FLEX_STAGE_CC.fullmatch(envelope[2]))
            and int(cc[3]) <= 127
        )
    if flex_envelope_response != 'diagnose':
        sfizz_cc_numbers.update(
            int(cc[3])
            for r in source.regions
            for d in r.opcodes
            if (envelope := FLEX_ENVELOPE.fullmatch(d.opcode))
            and (cc := FLEX_DEPTH_CC.fullmatch(envelope[2]))
            and int(cc[3]) <= 127
        )
    controller_numbers.update(sfizz_cc_numbers)
    release_history_triggers: set[str] = set()
    if release_key_response == 'sfizz_live':
        release_history_triggers.add('release_key')
    if logical_release_response != 'diagnose':
        release_history_triggers.add('release')
    if release_history_triggers:
        sfizz_cc_numbers.update(
            int(m[2])
            for r in source.regions
            if next(
                (d.value for d in reversed(r.opcodes) if d.opcode == 'trigger'), None
            )
            in release_history_triggers
            for d in r.opcodes
            if (m := CONTROLLER_CONDITION.fullmatch(d.opcode))
        )
    if cc_crossfade_response == 'sfizz_endpoints':
        sfizz_cc_numbers.update(
            int(m[2])
            for r in source.regions
            for d in r.opcodes
            if (m := CONTROLLER_CROSSFADE.fullmatch(d.opcode))
        )
    control_defaults = {
        n: v for n, v in {7: 100 / 127, 10: 0.5, 11: 1}.items() if n in sfizz_cc_numbers
    } | {n: v / 127 for n, v in controller_defaults.items()}
    custom_curves: dict[int, list[float] | None] = {}
    curve_indices: dict[int, ParsedOpcode] = {}
    if any(r != 'diagnose' for r in live_cc_responses.values()) or (
        flex_envelope_response != 'diagnose'
        and any(
            (envelope := FLEX_ENVELOPE.fullmatch(d.opcode))
            and (cc := FLEX_DEPTH_CC.fullmatch(envelope[2]))
            and cc[2] in ('oncc', 'cc', 'curvecc')
            for r in source.regions
            for d in r.opcodes
        )
    ):
        unimplemented = [
            i
            for i in unimplemented
            if not isinstance(i.location, SfzLocation) or i.location.header != 'curve'
        ]
        custom_curves, curve_indices = _custom_curves(source.curves, unimplemented)
    if any(number > 127 for number in controller_numbers):
        raise ValueError('SFZ controller number must be between 0 and 127')
    if sostenuto:
        controller_numbers.update((sustain_cc, sostenuto_cc))
    binding = _midi_binding(
        source, name, title, midi_binding, unimplemented, controller_numbers
    )
    slots: list[Slot] = []
    slices: list[playback.Slice] = []
    slot_regions: list[ParsedRegion] = []
    previous_velocity: list[modulation.Point] = []
    choke_targets: dict[str, dict[str, selection.Choke]] = {}
    for index, region in enumerate(source.regions, 1):
        if (
            result := _slot(
                index,
                assets,
                asset_ids,
                output_channels,
                route_stereo_pairs=output_response != 'diagnose',
                region=region,
                sample_base=sample_base,
                unimplemented=unimplemented,
                sequence_counter=sequence_counter,
                timed_choke_response=timed_choke_response,
                release_history_triggers=release_history_triggers,
                callback_release=logical_release_response == 'sfizz_callback',
                articulations=articulations,
                output_rate=output_timebase.rate.numerator
                / output_timebase.rate.denominator,
                filter_response=filter_response,
                eq_response=eq_response,
                eq_lfo_response=eq_lfo_response,
                flex_envelope_response=flex_envelope_response,
                filter_lfo_response=filter_lfo_response,
                filter_envelope_response=filter_envelope_response,
                pitch_lfo_response=pitch_lfo_response,
                amplitude_lfo_response=amplitude_lfo_response,
                lfo_rate_response=lfo_rate_response,
                lfo_depth_response=lfo_depth_response,
                lfo_beat_response=lfo_beat_response,
                pan_lfo_response=pan_lfo_response,
                midi_available=binding is not None,
                pitch_bend_response=pitch_bend_response,
                variation_response=variation_response,
                sfizz_reverse_coordinates=reverse_coordinates == 'sfizz_stream',
                hold_sample_end=sample_end_response == 'portable_hold',
                sample_count_response=sample_count_response,
                sample_sync_response=sample_sync_response,
                generated_source_response=generated_source_response,
                sample_window_response=sample_window_response,
                loop_point_response=loop_point_response,
                cc_crossfade_response=cc_crossfade_response,
                live_cc_responses=live_cc_responses,
                filter_pressure_response=filter_pressure_response,
                direct_key_pressure_response=direct_key_pressure_response,
                custom_curves=custom_curves,
                controller_trigger_response=controller_trigger_response,
            )
        ) is not None:
            slot, sample_slice, victim = result
            if victim is not None:
                group, choke = victim
                choke_targets.setdefault(group, {})[choke.group] = choke
            if metadata := source.slot_metadata.get(index):
                slot = type(slot).model_validate(slot.model_dump() | metadata)
            # Pydantic revalidates the 128 knots for each slot. Share equal
            # frozen points, keeping every route's editable list independent.
            for route in slot.modulation.routes:
                if route.name == 'velocity-amplitude':
                    if route.points == previous_velocity:
                        route.points[:] = previous_velocity
                    else:
                        previous_velocity = route.points
                    break
            slots.append(slot)
            if sample_slice is not None:
                slices.append(sample_slice)
            slot_regions.append(region)
    if direct_key_pressure_response == 'sfizz_callback' and custom_curves:
        controls_used = {
            b.control
            for slot in slots
            for b in slot.bindings
            if isinstance(b, processing.ControlBinding)
        }
        for index, required in ((1, {'cc-10'}), (4, {'cc-7', 'cc-11'})):
            if index in curve_indices and not required <= controls_used:
                _add_unimplemented(
                    unimplemented,
                    curve_indices[index],
                    'SFZ curve override also affects implicit MIDI pan or gain',
                )
        slots = _renumber_callback_pressure_curves(slots, custom_curves.keys())
    for index, region in enumerate(slot_regions):
        group = _group(
            next(
                (o.value for o in reversed(region.opcodes) if o.opcode == 'group'), None
            )
        )
        if group is not None and group in choke_targets:
            slots[index] = slots[index].model_copy(
                update={'chokes': list(choke_targets[group].values())}
            )
    slots, voice_pools = _polyphony_pools(
        slots, slot_regions, unimplemented, polyphony_overflow
    )
    note_voice_pools, fast_note_pool_slots = _note_voice_pools(
        slots, slot_regions, unimplemented, note_polyphony_response
    )
    effect_buses, effect_routing = (
        import_effects(
            name,
            output_channels,
            output_timebase.rate.numerator / output_timebase.rate.denominator,
            source.effects,
            slots,
            slot_regions,
            unimplemented,
        )
        if slots and output_response == 'sfizz_static_buses'
        else ([], [])
    )
    document = None
    trigger_controls = {
        r.control
        for s in slots
        if s.control_trigger is not None
        for r in s.control_trigger.ranges
    }
    has_bend = 'pitch-bend' in trigger_controls or any(
        b.name == 'pitch-bend' for s in slots for b in s.bindings
    )
    has_pressure = (
        any(
            c.control == 'channel-pressure' for s in slots for c in s.control_conditions
        )
        or any(
            isinstance(b, processing.ControlBinding) and b.control == 'channel-pressure'
            for s in slots
            for b in s.bindings
        )
        or 'channel-pressure' in trigger_controls
    )
    has_key_pressure_control = 'key-pressure' in trigger_controls or any(
        isinstance(b, processing.ControlBinding) and b.control == 'key-pressure'
        for s in slots
        for b in s.bindings
    )
    has_key_pressure = has_key_pressure_control or any(
        s.key_pressure is not None for s in slots
    )
    has_program = any(
        c.control == 'program' for s in slots for c in s.control_conditions
    )
    if (
        has_bend or has_pressure or has_key_pressure or has_program
    ) and binding is not None:
        binding = binding.model_copy(
            update={
                'body': binding.body.model_copy(
                    update={
                        'midi': [
                            m.model_copy(
                                update={
                                    'pitch_bend': MidiPitchBend(control='pitch-bend')
                                    if has_bend
                                    else None,
                                    'channel_pressure': 'channel-pressure'
                                    if has_pressure
                                    else None,
                                    'polyphonic_pressure': has_key_pressure,
                                    'program_change': 'program'
                                    if has_program
                                    else None,
                                }
                            )
                            for m in binding.body.midi
                        ],
                    }
                )
            }
        )
    if slots:
        input_kinds: list[
            Literal['trigger', 'release', 'control_change', 'key_pressure']
        ] = ['trigger', 'release', 'control_change']
        if has_key_pressure:
            input_kinds.append('key_pressure')
        document = SampleInstrumentScore.model_validate(
            dict(
                name=name,
                title=title,
                timebases=list(clocks.values()),
                assets=native_assets,
                inputs=[
                    Input(
                        name='performance',
                        stream=EventType(
                            timebase=output_timebase.name,
                            kinds=input_kinds,
                        ),
                        binding=PerformanceBinding(),
                    )
                ],
                outputs=[
                    Output(
                        name='audio',
                        stream=AudioType(
                            timebase=output_timebase.name, channels=output_channels
                        ),
                        binding=AudioBinding(),
                    )
                ],
                body=SampleInstrument(
                    pan_law=processing.PanLaw.sfizz,
                    logical_release_at_note_off='release' in release_history_triggers,
                    logical_release_checks_callback_attacks=logical_release_response
                    == 'sfizz_callback',
                    release_attacks_by_key=logical_release_response == 'sfizz_callback',
                    release_choked_attacks=logical_release_response == 'sfizz_callback',
                    suppress_delayed_release_chokes=logical_release_response
                    == 'sfizz_callback'
                    and any(
                        s.trigger == enums.TriggerKind.logical_release and s.chokes
                        for s in slots
                    ),
                    physical_release_without_attack='release_key'
                    in release_history_triggers,
                    release_velocity_from_latest_key=release_velocity_response
                    == 'sfizz_latest_key',
                    settings=SampleSettings(
                        processing=processing.Processing(volume_db=initial_cc7_gain_db),
                        controls={
                            'sustain': controls.ControlDeclaration(
                                default=control_defaults.get(64, 0)
                            )
                        }
                        | {
                            f'cc-{number}': controls.ControlDeclaration(
                                default=control_defaults.get(number, 0)
                            )
                            for number in controller_numbers
                            if number != 64
                        }
                        | (
                            {
                                'pitch-bend': controls.ControlDeclaration(
                                    polarity='bipolar'
                                )
                            }
                            if has_bend
                            else {}
                        )
                        | (
                            {'program': controls.ControlDeclaration()}
                            if has_program
                            else {}
                        )
                        | (
                            {'channel-pressure': controls.ControlDeclaration()}
                            if has_pressure
                            else {}
                        )
                        | (
                            {'key-pressure': controls.ControlDeclaration()}
                            if has_key_pressure_control
                            else {}
                        ),
                        key_pressure_control='key-pressure'
                        if has_key_pressure_control
                        else None,
                        sustain=selection.Sustain(
                            control='sustain'
                            if sustain_cc == 64
                            else f'cc-{sustain_cc}',
                            threshold=sustain_low / 127 if sostenuto else 0.5,
                        ),
                        sostenuto=selection.Sustain(
                            control='sustain'
                            if sostenuto_cc == 64
                            else f'cc-{sostenuto_cc}',
                            threshold=sostenuto_low / 127,
                        )
                        if sostenuto and binding is not None
                        else None,
                        articulations=articulations,
                    ),
                    slots=slots,
                    effect_buses=effect_buses,
                    slices=slices,
                    voice_pools=voice_pools,
                    note_voice_pools=note_voice_pools,
                ),
            )
            | source.instrument_metadata
        )
    unimplemented = [_locate_feature(f, source.source_lines) for f in unimplemented]
    unimplemented = sorted(dict.fromkeys(unimplemented), key=_sfz_issue_position)
    return SfzCompileResult(
        instrument=document,
        binding=binding if document is not None else None,
        effect_routing=effect_routing,
        initial_cc7_gain_db=initial_cc7_gain_db,
        fast_note_pool_slots=fast_note_pool_slots,
        unimplemented=unimplemented,
    )


def _custom_curves(
    sections: list[list[ParsedOpcode]],
    unimplemented: list[UnimplementedFeature],
) -> tuple[dict[int, list[float] | None], dict[int, ParsedOpcode]]:
    result: dict[int, list[float] | None] = {}
    explicit: dict[int, ParsedOpcode] = {}
    implicit_index = 7
    explicit_indexing = False
    for section in sections:
        index_item = next(
            (d for d in reversed(section) if d.opcode == 'curve_index'), None
        )
        if index_item is None:
            if explicit_indexing or implicit_index > 255:
                continue
            index = implicit_index
            implicit_index += 1
        else:
            explicit_indexing = True
            try:
                index = int(index_item.value)
            except ValueError:
                index = -1
            if not 0 <= index <= 255:
                _add_unimplemented(
                    unimplemented, index_item, 'SFZ curve index must be 0 to 255'
                )
                result[0] = None
                continue
            explicit[index] = index_item
        points = {0: 0.0, 127: 1.0}
        valid = True
        for item in section:
            if item.opcode == 'curve_index':
                continue
            point = re.fullmatch(r'v([0-9]{1,3})', item.opcode)
            if point is None or (number := int(point[1])) > 127:
                _add_unimplemented(
                    unimplemented, item, 'SFZ curve expects a point from v000 to v127'
                )
                valid = False
                continue
            try:
                value = float(item.value)
            except ValueError:
                value = float('nan')
            if not -1e16 <= value <= 1e16:
                _add_unimplemented(
                    unimplemented,
                    item,
                    'SFZ curve point must be finite and within ±1e16',
                )
                valid = False
                continue
            points[number] = value
        if valid:
            levels = _interpolated_velocity_curve(points)
            for number, value in points.items():
                levels[number] = value
            result[index] = levels
        else:
            result[index] = None
    return result, explicit


def _renumber_callback_pressure_curves(
    slots: list[Slot], custom_indices: Collection[int]
) -> list[Slot]:
    used = {
        index
        for slot in slots
        for binding in slot.bindings
        if isinstance(binding, processing.ControlBinding)
        and binding.callback is not None
        and (index := callback_pressure_curve_index(binding.callback)) is not None
    }
    overrides = sorted(used.intersection(custom_indices, range(7)))
    free = (index for index in range(7, 256) if index not in used)
    replacements = {
        f'sfz-curve-{old}': f'sfz-curve-{new}'
        for old, new in zip(overrides, free, strict=False)
    }
    if not replacements:
        return slots
    result: list[Slot] = []
    for slot in slots:
        bindings = []
        for binding in slot.bindings:
            if (
                isinstance(binding, processing.ControlBinding)
                and (callback := binding.callback) is not None
                and (group := callback.key_pressure_group) in replacements
            ):
                callback = callback.model_copy(
                    update={'key_pressure_group': replacements[group]}
                )
                binding = binding.model_copy(update={'callback': callback})
            bindings.append(binding)
        result.append(slot.model_copy(update={'bindings': bindings}))
    return result


def _controller_defaults(
    opcodes: list[ParsedOpcode], unimplemented: list[UnimplementedFeature]
) -> dict[int, int]:
    declarations: dict[int, list[ParsedOpcode]] = {}
    values: dict[int, set[int]] = {}
    for opcode in opcodes:
        match = INITIAL_CONTROLLER.fullmatch(opcode.opcode)
        assert match is not None
        number = _integer(match.group(1), opcode.opcode, minimum=0, maximum=127)
        value = _integer(opcode.value, opcode.opcode, minimum=0, maximum=127)
        declarations.setdefault(number, []).append(opcode)
        values.setdefault(number, set()).add(value)
    defaults: dict[int, int] = {}
    for number, candidates in values.items():
        if len(candidates) == 1:
            defaults[number] = next(iter(candidates))
        else:
            defaults[number] = 0
            for opcode in declarations[number]:
                _add_unimplemented(
                    unimplemented, opcode, 'SFZ initial controller values conflict'
                )
    return defaults


def _sticky_keys(opcodes: list[ParsedOpcode]) -> tuple[range, list[ParsedOpcode]]:
    bounds = [o for o in opcodes if o.opcode in ('sw_lolast', 'sw_hilast')]
    if bounds:
        low = high = _key(bounds[0].value, bounds[0].opcode)
        for opcode in bounds:
            if opcode.opcode == 'sw_lolast':
                low = _key(opcode.value, opcode.opcode)
            else:
                high = _key(opcode.value, opcode.opcode)
        return range(low, high + 1), bounds
    for opcode in reversed(opcodes):
        if opcode.opcode == 'sw_last':
            key = _key(opcode.value, opcode.opcode)
            return range(key, key + 1), [opcode]
    return range(0), []


def _keyswitches(
    regions: list[ParsedRegion],
    unimplemented: list[UnimplementedFeature],
    *,
    sfizz_changes: bool,
) -> selection.Articulations | None:
    sticky_keys: set[int] = set()
    ranges: set[tuple[int, int]] = set()
    defaults: set[int] = set()
    switches: dict[tuple[int, int], ParsedOpcode] = {}
    default_declarations: dict[tuple[int, int], ParsedOpcode] = {}
    missing_range = False
    for region in regions:
        values = {o.opcode: o.value for o in region.opcodes}
        declarations = {o.opcode: o for o in region.opcodes}
        if 'sw_default' in values:
            defaults.add(_key(values['sw_default'], 'sw_default'))
            opcode = declarations['sw_default']
            default_declarations[(opcode.line, opcode.column)] = opcode
        selected_keys, selected_opcodes = _sticky_keys(region.opcodes)
        held = [declarations[n] for n in ('sw_down', 'sw_up') if n in declarations]
        if not selected_opcodes and not held:
            continue
        sticky_keys.update(selected_keys)
        for opcode in [*selected_opcodes, *held]:
            switches[(opcode.line, opcode.column)] = opcode
        if 'sw_lokey' not in values or 'sw_hikey' not in values:
            missing_range = True
            continue
        ranges.add(
            (
                _key(values['sw_lokey'], 'sw_lokey'),
                _key(values['sw_hikey'], 'sw_hikey'),
            )
        )
    if not switches:
        return None
    if defaults and not sticky_keys:
        for opcode in default_declarations.values():
            _add_unimplemented(
                unimplemented,
                opcode,
                'SFZ sw_default without sw_last requires '
                'verified initialization semantics',
            )
    if missing_range or len(ranges) != 1:
        reason = (
            'SFZ keyswitch conditions require sw_lokey and sw_hikey'
            if missing_range
            else 'SFZ keyswitch ranges differ between regions'
        )
        for opcode in switches.values():
            _add_unimplemented(unimplemented, opcode, reason)
        return None
    if len(defaults) > 1:
        for opcode in default_declarations.values():
            _add_unimplemented(unimplemented, opcode, 'SFZ keyswitch defaults conflict')
        return None
    low, high = next(iter(ranges))
    if low > high or any(not low <= key <= high for key in sticky_keys | defaults):
        raise ValueError('SFZ keyswitch keys and default must lie within the range')
    for opcode in switches.values():
        if (
            opcode.opcode in ('sw_down', 'sw_up')
            and not low <= _key(opcode.value, opcode.opcode) <= high
        ):
            _add_unimplemented(
                unimplemented,
                opcode,
                'SFZ held keyswitch lies outside the declared switch range',
            )
    default = next(iter(defaults)) if defaults else None
    return selection.Articulations(
        ids=[f'sfz-switch-{key}' for key in sorted(sticky_keys)],
        default=f'sfz-switch-{default}' if default in sticky_keys else None,
        keys=[
            selection.KeySwitch(
                key=key,
                articulation=f'sfz-switch-{key}' if key in sticky_keys else None,
                preserve_selection=sfizz_changes
                and bool(sticky_keys)
                and key not in sticky_keys,
            )
            for key in range(low, high + 1)
        ],
    )


def _polyphony_pools(
    slots: list[Slot],
    regions: list[ParsedRegion],
    unimplemented: list[UnimplementedFeature],
    overflow: PolyphonyOverflow,
) -> tuple[list[Slot], list[selection.VoicePool]]:
    groups: dict[str, list[tuple[int, ParsedOpcode | None]]] = {}
    for index, region in enumerate(regions):
        values = {o.opcode: o.value for o in region.opcodes}
        declaration = next(
            (o for o in reversed(region.opcodes) if o.opcode == 'polyphony'), None
        )
        group = _group(values.get('group'))
        if 'group' in values and group is None:
            group = 'sfz-group-0'
        elif group is None:
            group = (
                f'sfz-header-{declaration.line}-{declaration.column}'
                if declaration is not None and declaration.header == 'group'
                else 'sfz-group-0'
            )
        groups.setdefault(group, []).append((index, declaration))

    pools: list[selection.VoicePool] = []
    for group, members in groups.items():
        declarations = [o for _, o in members if o is not None]
        if not declarations:
            continue
        values = {o.value for o in declarations}
        if any(o is None for _, o in members) or len(values) != 1:
            reason = 'Conflicting or missing SFZ polyphony limits within one group'
        elif (value := next(iter(values))) in (
            'legato_high',
            'legato_last',
            'legato_low',
        ):
            reason = 'SFZ legato polyphony requires a native note-priority model'
        else:
            maximum = _integer(value, 'polyphony', minimum=1)
            member_slots = [slots[index] for index, _ in members]
            release_oldest = overflow == 'oldest_release'
            pools.append(
                selection.VoicePool(
                    name=group,
                    policy=selection.VoicePolicy(
                        maximum_voices=maximum,
                        overflow=(
                            enums.VoiceOverflow.release_oldest
                            if release_oldest
                            else enums.VoiceOverflow.replace_oldest
                        ),
                    ),
                )
            )
            for index, _ in members:
                slots[index] = slots[index].model_copy(update={'voice_pool': group})
            reason = (
                'SFZ polyphony uses assumed oldest-immediate voice retirement; '
                'pass polyphony_overflow=oldest_immediate to accept it'
            )
            oversized = oversized_batch(member_slots, maximum)
            if release_oldest and (
                not is_release_pool(member_slots)
                or any(
                    not _normal_polyphony_release(regions[index])
                    for index, _ in members
                )
            ):
                reason = (
                    'SFZ oldest_release requires one release trigger kind, '
                    'effective off_mode=normal, and regions without chokes'
                )
            elif overflow != 'diagnose' and not oversized:
                continue
            elif overflow != 'diagnose':
                reason = 'SFZ polyphony limit can reject simultaneous region layers'
            elif oversized:
                reason += '; limit can reject simultaneous region layers'
        seen: set[tuple[int, int]] = set()
        for declaration in declarations:
            location = declaration.line, declaration.column
            if location not in seen:
                _add_unimplemented(unimplemented, declaration, reason)
                seen.add(location)
    return slots, pools


def _normal_polyphony_release(region: ParsedRegion) -> bool:
    setter = next(
        (o for o in reversed(region.opcodes) if o.opcode in ('off_mode', 'off_time')),
        None,
    )
    return (
        setter is not None and setter.opcode == 'off_mode' and setter.value == 'normal'
    )


def _note_voice_pools(
    slots: list[Slot],
    regions: list[ParsedRegion],
    unimplemented: list[UnimplementedFeature],
    response: Literal['diagnose', 'portable_release'],
) -> tuple[list[selection.NoteVoicePool], list[str]]:
    groups: dict[str, list[tuple[Slot, dict[str, ParsedOpcode]]]] = {}
    for slot, region in zip(slots, regions, strict=True):
        declarations = {d.opcode: d for d in region.opcodes}
        group = declarations.get('group')
        name = _group(group.value if group is not None else None) or 'sfz-group-0'
        groups.setdefault(name, []).append((slot, declarations))
    pools: list[selection.NoteVoicePool] = []
    fast_slots: list[str] = []
    pool_opcodes: list[ParsedOpcode] = []
    incompatible = any(s.voice_pool is not None or s.chokes for s in slots) or any(
        'off_time' in d
        or ('off_mode' in d and d['off_mode'].value not in ('fast', 'normal'))
        for members in groups.values()
        for _, d in members
    )
    for name, members in groups.items():
        opcodes = [
            o
            for _, d in members
            for n, o in d.items()
            if n in ('note_polyphony', 'note_selfmask')
        ]
        if not opcodes:
            continue
        limits = [d.get('note_polyphony') for _, d in members]
        masks = {
            d['note_selfmask'].value if 'note_selfmask' in d else 'on'
            for _, d in members
        }
        reason = None
        if masks - {'on', 'off'}:
            reason = 'SFZ note_selfmask must be on or off'
        elif all(o is None for o in limits):
            continue
        elif response == 'diagnose':
            reason = (
                'Pass note_polyphony_response=portable_release to select authored tails'
            )
        elif incompatible:
            reason = (
                'SFZ note pools with group limits, chokes or custom off modes '
                'need qualification'
            )
        elif any(o is None for o in limits) or len(masks) != 1:
            reason = (
                'SFZ note pools require a shared limit and mask rule per numeric group'
            )
        elif any(s.trigger != enums.TriggerKind.start for s, _ in members):
            reason = (
                'SFZ note pools require note-on regions in the entire numeric group'
            )
        else:
            try:
                maximums = {
                    _integer(o.value, o.opcode, minimum=1, maximum=MAX_NOTE_VOICES)
                    for o in limits
                    if o is not None
                }
            except ValueError as error:
                reason = str(error)
            else:
                if len(maximums) != 1:
                    reason = 'SFZ note pools require a shared limit per numeric group'
                else:
                    pools.append(
                        selection.NoteVoicePool(
                            name=name,
                            templates=[s.name for s, _ in members],
                            maximum_voices=next(iter(maximums)),
                            victim=enums.NoteVoiceVictim.quietest_eligible
                            if masks == {'on'}
                            else enums.NoteVoiceVictim.oldest,
                        )
                    )
                    fast_slots.extend(
                        s.name
                        for s, d in members
                        if 'off_mode' not in d or d['off_mode'].value == 'fast'
                    )
                    pool_opcodes.extend(opcodes)
        if reason is not None:
            for opcode in opcodes:
                _add_unimplemented(unimplemented, opcode, reason)
    pooled_templates = {n for p in pools for n in p.templates}
    if oversized_batch([s for s in slots if s.name in pooled_templates], 1):
        for opcode in pool_opcodes:
            _add_unimplemented(
                unimplemented,
                opcode,
                'SFZ note pools need at most one pooled region per onset',
            )
        return [], []
    return pools, fast_slots


def _shared_pedal_settings(
    regions: list[ParsedRegion],
    enabled: bool,
    issues: list[UnimplementedFeature],
) -> tuple[int, int, int, int]:
    settings = {
        'sustain_lo': (1, 1, 127),
        'sostenuto_cc': (66, 0, 119),
        'sostenuto_lo': (1, 1, 127),
        'sustain_cc': (64, 0, 119),
    }
    declarations = [
        {
            o.opcode: o
            for o in r.opcodes
            if o.opcode in settings
            or o.opcode
            in (
                'sustain_sw',
                'sostenuto_sw',
            )
        }
        for r in regions
    ]
    opcodes = dict.fromkeys(o for r in declarations for o in r.values())
    if not enabled:
        for opcode in opcodes:
            _add_unimplemented(
                issues,
                opcode,
                'SFZ pedal opcodes require sostenuto_response="sfizz_default"',
            )
        return 64, 1, 66, 1
    for opcode in opcodes:
        if opcode.opcode.endswith('_sw') and opcode.value != 'on':
            _add_unimplemented(
                issues, opcode, 'The shared SFZ pedal profile requires both switches on'
            )
    resolved = {}
    for name, (default, low, high) in settings.items():
        values = set()
        sources = dict.fromkeys(r.get(name) for r in declarations)
        for opcode in sources:
            if opcode is None:
                values.add(default)
                continue
            try:
                value = (
                    _pedal_threshold(opcode)
                    if name.endswith('_lo')
                    else _integer(opcode.value, name, minimum=low, maximum=high)
                )
                if name.endswith('_cc') and value in PEDAL_RESERVED_CCS:
                    raise ValueError(f'SFZ {name} cannot share the gain or pan control')
            except ValueError as error:
                _add_unimplemented(issues, opcode, str(error))
                continue
            values.add(value)
        if len(values) > 1:
            for opcode in sources:
                if opcode is not None:
                    _add_unimplemented(
                        issues,
                        opcode,
                        'SFZ pedal settings must agree across all regions',
                    )
        resolved[name] = next(iter(values)) if len(values) == 1 else default
    if resolved['sustain_cc'] == resolved['sostenuto_cc']:
        for opcode in opcodes:
            if opcode.opcode.endswith('_cc'):
                _add_unimplemented(
                    issues,
                    opcode,
                    'SFZ sustain and sostenuto require distinct controllers',
                )
        resolved['sustain_cc'], resolved['sostenuto_cc'] = 64, 66
    return (
        resolved['sustain_cc'],
        resolved['sustain_lo'],
        resolved['sostenuto_cc'],
        resolved['sostenuto_lo'],
    )


def _pedal_threshold(opcode: ParsedOpcode) -> int:
    value = _number(opcode.value, opcode.opcode)
    if not 0 < value <= 127:
        raise ValueError(f'{opcode.opcode} must be greater than zero and at most 127')
    # sfizz rounds the authored number and division to float32 before
    # comparing it with the normalized 7-bit CC. Export the first CC that passes.
    raw = binary32(value)
    normalized = binary32(raw / 127)
    if normalized == 0:
        raise ValueError(f'{opcode.opcode} is too small for a positive threshold')
    return next(n for n in range(1, 128) if binary32(n / 127) >= normalized)


def _midi_binding(
    source: SfzSource,
    name: str,
    title: str,
    request: SfzMidiBindingRequest | None,
    unimplemented: list[UnimplementedFeature],
    controller_numbers: set[int],
) -> PerformanceBindingScore | None:
    ranges: set[tuple[int, int]] = set()
    declarations: dict[tuple[int, int], ParsedOpcode] = {}
    conditions: dict[tuple[int, int], ParsedOpcode] = {}
    for region in source.regions:
        values = {o.opcode: o.value for o in region.opcodes}
        low = _integer(values.get('lochan', '1'), 'lochan', minimum=1, maximum=16)
        high = _integer(values.get('hichan', '16'), 'hichan', minimum=1, maximum=16)
        if low > high:
            raise ValueError('lochan must not exceed hichan')
        ranges.add((low, high))
        for opcode in region.opcodes:
            if opcode.opcode in ('lochan', 'hichan'):
                declarations[(opcode.line, opcode.column)] = opcode
            if CONTROLLER_CONDITION.fullmatch(
                opcode.opcode
            ) or CONTROLLER_TRIGGER.fullmatch(opcode.opcode):
                conditions[(opcode.line, opcode.column)] = opcode
    if request is None or len(ranges) > 1:
        reason = (
            'SFZ initial controller value requires a MIDI binding request'
            if request is None
            else 'SFZ initial controller value has no shared MIDI channel binding'
        )
        for opcode in source.control_opcodes:
            _add_unimplemented(unimplemented, opcode, reason)
        reason = (
            'SFZ MIDI channel range requires an external controller binding'
            if request is None
            else 'Per-region MIDI channel ranges require native channel eligibility'
        )
        for opcode in declarations.values():
            _add_unimplemented(unimplemented, opcode, reason)
        if conditions:
            reason = (
                'SFZ controller condition requires a MIDI binding request'
                if request is None
                else 'SFZ controller condition has no shared MIDI channel binding'
            )
            for opcode in conditions.values():
                _add_unimplemented(unimplemented, opcode, reason)
        return None
    if not ranges:
        return None
    low, high = next(iter(ranges))
    return PerformanceBindingScore(
        name=f'{name}-midi',
        title=f'{title} MIDI input',
        body=PerformanceInputBinding(
            instrument=request.instrument,
            midi=[
                MidiPerformanceInput(
                    channels=list(range(low, high + 1)),
                    part=request.part,
                    repeated_key_release=request.repeated_key_release,
                    controllers=[MidiController(number=64, control='sustain')]
                    + [
                        MidiController(number=n, control=f'cc-{n}')
                        for n in sorted(controller_numbers - {64})
                    ],
                )
            ],
        ),
    )


def amplitude_envelope(values: dict[str, str]) -> envelfo.Envelope:
    """Translate SFZ's DAHDSR vocabulary into the one shared segment model."""
    start = _number(values.get('ampeg_start', '0'), 'ampeg_start') / 100
    if not 0 <= start <= 1:
        raise ValueError('ampeg_start must be between 0 and 100 percent')
    durations = [
        Fraction(values.get(f'ampeg_{n}', '0'))
        for n in ('delay', 'attack', 'hold', 'decay')
    ]
    sustain = _number(values.get('ampeg_sustain', '100'), 'ampeg_sustain') / 100
    return envelfo.Envelope(
        initial=start,
        segments=[
            segments.Segment(duration=d, to=t, curve=c)
            for d, t, c in zip(
                durations, [start, 1, 1, sustain], [0, 0, 0, -5], strict=True
            )
        ],
        release=[
            release_stage(
                _number(values.get('ampeg_release', '0.001'), 'ampeg_release')
            )
        ],
    )


def _slot(
    index: int,
    asset_metadata: dict[str, AudioMetadata],
    asset_ids: dict[str, str],
    output_channels: list[str],
    *,
    route_stereo_pairs: bool,
    region: ParsedRegion,
    sample_base: PurePosixPath | None,
    unimplemented: list[UnimplementedFeature],
    sequence_counter: Literal['reject', 'all_note_ons'],
    timed_choke_response: TimedChokeResponse,
    release_history_triggers: set[str],
    callback_release: bool,
    articulations: selection.Articulations | None,
    output_rate: float,
    filter_response: Literal['diagnose', 'sfizz_rbj'],
    eq_response: Literal['diagnose', 'sfizz_rbj'],
    eq_lfo_response: EqLfoResponse,
    flex_envelope_response: FlexEnvelopeResponse,
    filter_lfo_response: FilterLfoResponse,
    filter_envelope_response: Literal['diagnose', 'portable_exponential'],
    pitch_lfo_response: LfoResponse,
    amplitude_lfo_response: LfoResponse,
    lfo_rate_response: LfoRateResponse,
    lfo_depth_response: LfoDepthResponse,
    lfo_beat_response: LfoBeatResponse,
    pan_lfo_response: Literal['diagnose', 'sfizz_waveforms', 'portable_seeded'],
    midi_available: bool,
    pitch_bend_response: Literal['diagnose', 'sfizz_symmetric', 'portable_ramp'],
    variation_response: Literal['diagnose', 'portable_seeded'],
    sfizz_reverse_coordinates: bool,
    hold_sample_end: bool,
    sample_count_response: SampleCountResponse,
    sample_sync_response: SampleSyncResponse,
    generated_source_response: GeneratedSourceResponse,
    sample_window_response: SampleWindowResponse,
    loop_point_response: LoopPointResponse,
    cc_crossfade_response: CcCrossfadeResponse,
    live_cc_responses: dict[
        str, Literal['diagnose', 'portable_ramp', 'sfizz_callback']
    ],
    filter_pressure_response: Literal['diagnose', 'portable_step'],
    direct_key_pressure_response: DirectKeyPressureResponse,
    custom_curves: dict[int, list[float] | None],
    controller_trigger_response: Literal['portable_message', 'sfizz_changes'],
) -> tuple[Slot, playback.Slice | None, tuple[str, selection.Choke] | None] | None:
    has_control_trigger = any(
        CONTROLLER_TRIGGER.fullmatch(o.opcode) for o in region.opcodes
    )
    values: dict[str, str] = {}
    declarations: dict[str, ParsedOpcode] = {}
    low_key = 0
    high_key = 127
    pitch_keycenter = 60
    last_key = -1
    last_pitch_keycenter = -1
    last_playback_mode_opcode = None
    for position, item in enumerate(region.opcodes):
        opcode = OPCODE_ALIASES.get(item.opcode, item.opcode)
        if condition := CONTROLLER_CONDITION.fullmatch(
            opcode
        ) or CONTROLLER_CROSSFADE.fullmatch(opcode):
            opcode = f'{condition[1]}cc{int(condition[2])}'
        if eq_name := EQUALIZER_BAND.fullmatch(opcode):
            number, field = eq_name.groups()
            opcode = f'eq{int(number)}_{field.replace("velto", "vel2")}'
        value = item.value
        values[opcode] = value
        declarations[opcode] = item
        if sample_count_response != 'portable_one_shot' and opcode in (
            'count',
            'loop_mode',
        ):
            last_playback_mode_opcode = opcode
        if opcode == 'key':
            last_key = position
            if not (has_control_trigger and value == '-1'):
                low_key = high_key = pitch_keycenter = _key(value, opcode)
        elif opcode == 'lokey':
            low_key = _key(value, opcode)
        elif opcode == 'hikey':
            high_key = _key(value, opcode)
        elif opcode == 'pitch_keycenter':
            last_pitch_keycenter = position
            pitch_keycenter = _key(value, opcode)

    authored_loop_mode = values.get('loop_mode')
    playback_mode = (
        'one_shot' if last_playback_mode_opcode == 'count' else authored_loop_mode
    )
    control_only = has_control_trigger and values.get('key') == '-1'
    velocity_modulation = _velocity_modulation(values)
    control_trigger = None
    if has_control_trigger:
        control_trigger = _control_trigger(
            region,
            values,
            pitch_keycenter,
            articulations,
            unimplemented,
            playback_mode=(
                playback_mode
                if controller_trigger_response == 'sfizz_changes'
                else authored_loop_mode
            ),
            sfizz_changes=controller_trigger_response == 'sfizz_changes',
            allow_wheel_bend=pitch_bend_response != 'diagnose',
            allow_cc_fades=cc_crossfade_response == 'sfizz_endpoints',
            seeded_variation=variation_response == 'portable_seeded',
        )
        if control_trigger is None:
            return None

    if (
        not control_only
        and last_key > last_pitch_keycenter >= 0
        and _key(values['key'], 'key')
        != _key(values['pitch_keycenter'], 'pitch_keycenter')
    ):
        _add_unimplemented(
            unimplemented,
            declarations['key'],
            'SFZ players disagree when key follows a conflicting pitch_keycenter',
        )

    if (sample := values.get('sample')) is None:
        raise ValueError(f'Region {index}: sample is required')
    generated = None
    random_phase = False
    if sample.startswith('*'):
        source = _generated_source(
            values,
            declarations,
            generated_source_response,
            control_trigger is not None,
            unimplemented,
        )
        if source is None:
            return None
        generated, random_phase = source
    else:
        for name in (
            'oscillator_phase',
            'oscillator_multi',
            'oscillator_detune',
            'oscillator_mod_depth',
            'oscillator_mode',
        ):
            if (opcode := declarations.get(name)) is not None:
                _add_unimplemented(
                    unimplemented,
                    opcode,
                    f'SFZ file {name} requires a wavetable source profile',
                )
    if 'end' in values and _integer(values['end'], 'end', minimum=-1) <= (
        0 if sfizz_reverse_coordinates and values.get('direction') == 'reverse' else -1
    ):
        _add_unimplemented(
            unimplemented,
            declarations['end'],
            'Silent SFZ regions that can choke other voices are not implemented',
        )
        return None

    tracking = _integer(
        values.get('pitch_keytrack', '100'),
        'pitch_keytrack',
        minimum=-1200,
        maximum=1200,
    )
    mapping = playback.Mapping(
        lowest_key=low_key,
        highest_key=high_key,
        reference_pitch_hz=(
            440.0 * 2 ** ((pitch_keycenter - 69) / 12)
            if tracking or isinstance(generated, PitchedGeneratedSource)
            else None
        ),
        minimum_velocity=_velocity(values.get('lovel', '1'), 'lovel'),
        maximum_velocity=_velocity(values.get('hivel', '127'), 'hivel'),
        pitch_tracking=bool(tracking),
    )

    sample_path = (
        sample_reference(region, sample, sample_base=sample_base)
        if generated is None
        else None
    )
    metadata = asset_metadata[sample_path] if sample_path is not None else None
    source_channels = metadata.channels if metadata is not None else 1
    if generated is not None:
        source_channels = len(generated_input_channels(generated))
    baked_pair: list[str] | None = None
    output = declarations.get('output')
    if route_stereo_pairs:
        try:
            pair = int(output.value) if output is not None else 0
        except ValueError:
            assert output is not None
            _add_unimplemented(unimplemented, output, 'SFZ output must be an integer')
            return None
        if not 0 <= pair < len(output_channels) // 2:
            assert output is not None
            _add_unimplemented(
                unimplemented,
                output,
                'SFZ output is outside the configured stereo pairs',
            )
            return None
        if source_channels not in (1, 2):
            _add_unimplemented(
                unimplemented,
                output or declarations['sample'],
                'SFZ stereo-pair routing requires a mono or stereo source',
            )
            return None
        if output_channels != ['left', 'right']:
            baked_pair = output_channels[2 * pair : 2 * pair + 2]
    elif output is not None:
        _add_unimplemented(
            unimplemented, output, 'SFZ output requires output_response="stereo_pairs"'
        )
    kwargs: dict[str, object] = {
        'name': f'region-{index}',
        'mapping': mapping,
    }
    if generated is None:
        kwargs['slice'] = f'slice-{index}'
    else:
        kwargs['source'] = generated
        kwargs['random_phase'] = random_phase
    if control_trigger is not None:
        if control_only:
            kwargs['trigger'] = enums.TriggerKind.control
        kwargs['control_trigger'] = control_trigger
    release_trigger = values.get('trigger') in ('release', 'release_key')
    release_history = values.get('trigger') in release_history_triggers
    if (release_dead := declarations.get('rt_dead')) is not None:
        if values.get('trigger') != 'release' or not release_history:
            _add_unimplemented(
                unimplemented,
                release_dead,
                'SFZ rt_dead requires trigger=release and a logical release profile',
            )
        elif release_dead.value == 'on':
            kwargs['logical_release_without_attack'] = True
        elif release_dead.value == 'off':
            if not callback_release:
                _add_unimplemented(
                    unimplemented,
                    release_dead,
                    'SFZ rt_dead=off requires '
                    'logical_release_response="sfizz_callback"',
                )
        else:
            _add_unimplemented(
                unimplemented, release_dead, 'SFZ rt_dead expects on or off'
            )
    sticky_keys, sticky_opcodes = _sticky_keys(region.opcodes)
    if sticky_opcodes and not sticky_keys:
        _add_unimplemented(
            unimplemented,
            sticky_opcodes[-1],
            'SFZ sticky keyswitch bounds are reversed',
        )
        return None
    switch_count = len({'sw_down', 'sw_up'} & values.keys()) + bool(sticky_keys)
    combined_latch = (
        (
            control_trigger is not None
            or release_history
            or controller_trigger_response == 'sfizz_changes'
            and values.get('trigger', 'attack') == 'attack'
        )
        and switch_count > 1
        and articulations is not None
    )
    sticky = [f'sfz-switch-{k}' for k in sticky_keys]
    if combined_latch and articulations is not None:
        if sticky and any(
            k.articulation is None and not k.preserve_selection
            for k in articulations.keys
        ):
            _add_unimplemented(
                unimplemented,
                sticky_opcodes[-1],
                'Combined switches on a sparse range require '
                'controller_trigger_response="sfizz_changes"',
            )
            return None
        down = _key(values['sw_down'], 'sw_down') if 'sw_down' in values else None
        up = _key(values['sw_up'], 'sw_up') if 'sw_up' in values else None
        press = {up: False} if up is not None else {}
        if down is not None:
            # sfizz dispatches held-down assignments after held-up assignments.
            press[down] = True
        edges = sorted(press.items())
        kwargs['key_latch'] = selection.KeyLatch(
            initially_enabled=articulations.default in sticky,
            articulations=sticky,
            press=[selection.KeyLatchEdge(key=k, enabled=v) for k, v in edges],
            release=[selection.KeyLatchEdge(key=k, enabled=not v) for k, v in edges],
        )
    elif articulations is not None and sticky:
        kwargs['articulations'] = sticky
    key_conditions = []
    for name in ('sw_down', 'sw_up', 'sw_previous'):
        if name not in values:
            continue
        key = _key(values[name], name)
        if release_trigger and not release_history:
            _add_unimplemented(
                unimplemented,
                declarations[name],
                'Release keyswitch condition needs a history profile; '
                'choose the physical or logical release profile',
            )
        elif name == 'sw_previous':
            kwargs['previous_key'] = key
        elif (
            not combined_latch
            and articulations is not None
            and any(s.key == key for s in articulations.keys)
        ):
            key_conditions.append(
                selection.KeyCondition(key=key, pressed=name == 'sw_down')
            )
    kwargs['key_conditions'] = key_conditions
    conditions = []
    for number in sorted(
        {
            int(match.group(2))
            for name in values
            if (match := CONTROLLER_CONDITION.fullmatch(name))
        }
    ):
        low = _integer(
            values.get(f'locc{number}', '0'), f'locc{number}', minimum=0, maximum=127
        )
        high = _integer(
            values.get(f'hicc{number}', '127'),
            f'hicc{number}',
            minimum=0,
            maximum=127,
        )
        conditions.append(
            selection.ControlCondition(
                control='sustain' if number == 64 else f'cc-{number}',
                minimum_value=low / 127,
                maximum_value=high / 127,
            )
        )
    if conditions:
        if release_trigger and not release_history:
            for name, opcode in declarations.items():
                if CONTROLLER_CONDITION.fullmatch(name):
                    _add_unimplemented(
                        unimplemented,
                        opcode,
                        (
                            'Logical release needs physical note-off history; use '
                            'logical_release_response="sfizz_note_off"'
                            if values.get('trigger') == 'release'
                            else 'Physical release needs '
                            'release_key_response="sfizz_live"'
                        ),
                    )
        else:
            kwargs['control_conditions'] = conditions
    for family, kind in (
        ('chanaft', 'channel pressure'),
        ('polyaft', 'polyphonic pressure'),
        ('prog', 'program'),
    ):
        lower, upper = f'lo{family}', f'hi{family}'
        bounds = [declarations[n] for n in (lower, upper) if n in values]
        if not bounds:
            continue
        reason = None
        if not midi_available:
            reason = f'SFZ {kind} needs a MIDI binding'
        elif release_trigger and not release_history:
            reason = (
                'SFZ release program needs a matching release history profile'
                if family == 'prog'
                else 'SFZ release pressure needs a matching release history profile'
            )
        elif control_trigger is not None or values.get('trigger') not in (
            None,
            'attack',
            'release',
            'release_key',
        ):
            reason = f'SFZ {kind} condition needs a note or profiled release'
        else:
            low = _integer(values.get(lower, '0'), lower, minimum=0, maximum=127)
            high = _integer(values.get(upper, '127'), upper, minimum=0, maximum=127)
            if low > high:
                reason = f'SFZ {kind} requires an increasing range'
            elif family != 'polyaft':
                conditions.append(
                    selection.ControlCondition(
                        control='program' if family == 'prog' else 'channel-pressure',
                        minimum_value=low / 127,
                        maximum_value=high / 127,
                    )
                )
                kwargs['control_conditions'] = conditions
            else:
                kwargs['key_pressure'] = selection.KeyPressureRange(
                    minimum=low / 127, maximum=high / 127
                )
        if reason is not None:
            for opcode in bounds:
                _add_unimplemented(unimplemented, opcode, reason)
    if 'seq_length' in values or 'seq_position' in values:
        if (sequence_counter == 'reject' and control_trigger is None) or values.get(
            'trigger'
        ) not in (
            None,
            'attack',
        ):
            reason = (
                'SFZ sequence requires an explicit counter rule'
                if sequence_counter == 'reject'
                else 'Native sequence positions require note-on triggers'
            )
            for name in ('seq_length', 'seq_position'):
                if name in declarations:
                    _add_unimplemented(
                        unimplemented,
                        declarations[name],
                        reason,
                    )
        else:
            length = _integer(
                values.get('seq_length', '1'), 'seq_length', minimum=1, maximum=100
            )
            position = _integer(
                values.get('seq_position', '1'),
                'seq_position',
                minimum=1,
                maximum=100,
            )
            kwargs['sequence'] = selection.SequencePosition(
                length=length, position=position
            )
    if 'lorand' in values or 'hirand' in values:
        if values.get('trigger') in ('release', 'release_key'):
            for name in ('lorand', 'hirand'):
                if name in declarations:
                    _add_unimplemented(
                        unimplemented,
                        declarations[name],
                        'Release random eligibility requires the note-on draw',
                    )
        else:
            kwargs['random_range'] = selection.RandomRange(
                minimum=_number(values.get('lorand', '0'), 'lorand'),
                maximum=_number(values.get('hirand', '1'), 'hirand'),
            )
    if name := values.get('region_label'):
        kwargs['title'] = name
    sample_slice = None
    empty_static_window = False
    if metadata is None:
        result = {}
        if (delay_opcode := declarations.get('delay')) is not None:
            delay = _start_delay(delay_opcode, unimplemented)
            if delay is not None:
                result['start_delay_seconds'] = delay
    else:
        assert sample_path is not None
        result = _playback(
            index,
            values,
            declarations,
            metadata,
            unimplemented,
            sfizz_reverse_coordinates,
            playback_mode,
            sample_count_response != 'portable_one_shot',
            sample_count_response == 'sfizz_repeat',
            allow_control_only_delay=(
                control_only and controller_trigger_response == 'sfizz_changes'
            ),
        )
        start_frame = result.pop('start_frame', 0)
        end_frame = result.pop('end_frame', metadata.frames)
        assert isinstance(start_frame, int) and isinstance(end_frame, int)
        if start_frame >= end_frame and (
            bounds := [
                d for d in region.opcodes if SAMPLE_WINDOW_CC.fullmatch(d.opcode)
            ]
        ):
            if sample_window_response == 'diagnose':
                for declaration in bounds:
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        'SFZ source window has an empty static interval',
                    )
                return None
            empty_static_window = True
            if sfizz_reverse_coordinates and values.get('direction') == 'reverse':
                end_frame = metadata.frames
            else:
                start_frame = 0
        sample_slice = playback.Slice.model_validate(
            dict(
                name=f'slice-{index}',
                asset=asset_ids[sample_path],
                start_frame=start_frame,
                end_frame=end_frame,
                loop=result.pop('loop', None),
            )
        )
        if (
            control_trigger is not None
            and sample_slice.loop is not None
            and (
                sample_slice.loop.direction
                != result.get('direction', enums.Direction.forward)
                or result.get('direction') == enums.Direction.backward
                and not sfizz_reverse_coordinates
            )
        ):
            _add_unimplemented(
                unimplemented,
                declarations['loop_mode'],
                'SFZ controller loops must follow the playback stream',
            )
            return None
        if (
            sample_count_response == 'sfizz_repeat'
            and isinstance(plays := result.get('play_count'), int)
            and plays > 1
        ):
            span = sfizz_repeat_span(sample_slice)
            reason = None
            if values.get('trigger', 'attack') != 'attack' or (
                control_trigger is not None
                and controller_trigger_response != 'sfizz_changes'
            ):
                reason = (
                    'SFZ repeat seams require attack regions and sfizz_changes '
                    'for controller starts'
                )
            elif span <= 0:
                reason = 'SFZ repeat seams require at least three source frames'
            elif (
                result.get('direction') == enums.Direction.backward
                and not sfizz_reverse_coordinates
            ):
                reason = (
                    'SFZ reverse repeat seams require reverse_coordinates='
                    '"sfizz_stream"'
                )
            elif _integer(values.get('offset_random', '0'), 'offset_random', minimum=0):
                reason = 'SFZ repeat seams require a fixed start offset'
            if reason is None:
                result['repeat_span_frames'] = span
            else:
                _add_unimplemented(unimplemented, declarations['count'], reason)
                result.pop('play_count')
    slot_playback = playback.SlotPlayback.model_validate(result)
    kwargs['playback'] = slot_playback
    processing_values = _processing(
        values, declarations, source_channels, unimplemented
    )
    width = _number(values.get('width', '100'), 'width') / 100
    position = _number(values.get('position', '0'), 'position') / 100
    authored_pan = _number(values.get('pan', '0'), 'pan') / 100
    for name, value in (('width', width), ('position', position)):
        if not -1 <= value <= 1:
            raise ValueError(f'{name} must be between -100 and 100')
    if baked_pair is not None:
        kwargs['channels'] = stereo_pair_routes(
            baked_pair,
            stereo=source_channels == 2,
            width=width,
            pan=authored_pan,
            position=position,
        )
        processing_values.pop('pan', None)
        processing_values.pop('stereo_balance', None)
    else:
        kwargs['channels'] = _channel_routes(source_channels, output_channels)
    if baked_pair is None and source_channels == 2 and (width != 1 or position):
        if width == 1 and not authored_pan:
            processing_values['stereo_balance'] = position
        else:
            kwargs['channels'] = stereo_routes(width, authored_pan, position)
            processing_values.pop('stereo_balance', None)
    elif source_channels > 2:
        for name, active in (('width', width != 1), ('position', bool(position))):
            if active:
                _add_unimplemented(
                    unimplemented,
                    declarations[name],
                    'SFZ stereo width and position require a stereo sample',
                )
    kwargs['variation'] = _variation(
        values,
        declarations,
        slot_playback,
        sample_slice,
        processing_values,
        variation_response,
        control_trigger is not None,
        unimplemented,
    )
    if filters := _filters(
        values, declarations, output_rate, filter_response, unimplemented
    ):
        processing_values['filters'] = filters
        processing_values['filter_order'] = processing.FilterOrder.after_amplitude
    spatial_targets: dict[str, str] = {}
    if output_channels == ['left', 'right'] or baked_pair is not None:
        if source_channels == 1:
            spatial_targets = {'pan': 'pan'}
        elif source_channels == 2:
            spatial_targets = STEREO_TARGETS
    ordinary_attack = (
        control_trigger is None and values.get('trigger', 'attack') == 'attack'
    )
    controller_routes = _continuous_cc(
        region.opcodes,
        midi_available,
        live_cc_responses,
        custom_curves,
        {f.name for f in filters},
        spatial_targets,
        unimplemented,
        key_pressure_response=direct_key_pressure_response,
        ordinary_attack=ordinary_attack,
        unison=isinstance(generated, UnisonSource),
        oscillator_pair=isinstance(generated, OscillatorPairSource),
    )
    for number, suffix, control in (
        (1, 'chanaft', 'channel-pressure'),
        (1, 'polyaft', 'key-pressure'),
        (2, 'chanaft', 'channel-pressure'),
        (2, 'polyaft', 'key-pressure'),
    ):
        target = 'cutoff' if number == 1 else 'cutoff2'
        opcode = f'{target}_{suffix}'
        if (declaration := declarations.get(opcode)) is None:
            continue
        filter_name = f'sfz-filter-{number}'
        depth = _number(declaration.value, opcode)
        reason = None
        if filter_pressure_response == 'diagnose':
            reason = (
                'SFZ filter pressure requires filter_pressure_response="portable_step"'
            )
        elif not midi_available:
            reason = (
                'SFZ filter pressure requires a shared MIDI channel binding request'
            )
        elif control_trigger is not None:
            reason = 'SFZ filter pressure requires a note or release region'
        elif not any(f.name == filter_name for f in filters):
            reason = 'SFZ filter pressure requires a supported static filter'
        elif not -12000 <= depth <= 12000:
            reason = 'SFZ filter pressure depth must be between -12000 and 12000 cents'
        if reason is not None:
            _add_unimplemented(unimplemented, declaration, reason)
        elif depth:
            name = f'{target}-{control}'
            controller_routes.append(
                (
                    declaration,
                    modulation.Route(
                        name=name,
                        source=name,
                        target=modulation.Target(
                            name=f'filter-{filter_name}', parameter='cutoff_hz'
                        ),
                        operation=modulation.Operation.multiply,
                        unit=modulation.Unit.ratio,
                        points=controller_points(depth, 0, ratio=(2, 1200)),
                        interpolation=modulation.Interpolation.exponential,
                    ),
                    processing.ControlBinding(name=name, control=control),
                )
            )
    lfo_declarations = region.opcodes
    if not ordinary_attack:
        lfo_declarations = []
        for declaration in region.opcodes:
            if (
                declaration.opcode.endswith('polyaft')
                and (control := lfo_parameter_control(declaration.opcode)) is not None
                and (lfo_rate_response if control[1] == 'freq' else lfo_depth_response)
                == 'sfizz_callback'
            ):
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    'Callback key pressure requires an attack region',
                )
            else:
                lfo_declarations.append(declaration)
    rate_controls = lfo_rate_controls(
        lfo_declarations,
        lfo_rate_response,
        midi_available,
        output_rate,
        unimplemented,
        callback_key_pressure=direct_key_pressure_response == 'sfizz_callback',
        custom_curves=custom_curves,
    )
    depth_controls: dict[str, list[ParsedOpcode]] = {}
    for declaration in lfo_declarations:
        if (m := lfo_parameter_control(declaration.opcode)) and m[1] == 'depth':
            depth_controls.setdefault(m[0], []).append(declaration)
    numbered, numbered_depths = numbered_lfos(
        region.opcodes,
        pitch_lfo_response,
        amplitude_lfo_response,
        pan_lfo_response,
        filter_lfo_response,
        eq_lfo_response,
        output_rate,
        ordinary_attack,
        unimplemented,
        depth_response=lfo_depth_response,
        beat_response=lfo_beat_response,
        midi_available=midi_available,
        callback_key_pressure=direct_key_pressure_response == 'sfizz_callback',
        custom_curves=custom_curves,
    )
    eq_modulators = [
        (d, r) for d, r, _ in controller_routes if r.target.name.startswith('eq-')
    ]
    for number, extent, depths, _ in numbered:
        for option, (declaration, depth) in depths.items():
            if option not in NUMBERED_EQ_FIELDS:
                continue
            source = f'numbered-lfo-{number}'
            if live := numbered_depths.get(f'{source}-{option}'):
                depth = live[0]
            eq_modulators.append(
                (declaration, numbered_eq_route(source, option, depth, extent))
            )
    flex_amplitude, flex_bodies, flex_routes, flex_depths = flex_envelopes(
        region.opcodes,
        flex_envelope_response,
        ordinary_attack,
        spatial_targets,
        unimplemented,
        custom_curves,
        midi_available=midi_available,
        callback_key_pressure=direct_key_pressure_response == 'sfizz_callback',
    )
    eq_modulators.extend(
        (d, r) for d, r in flex_routes if r.target.name.startswith('eq-')
    )
    equalizer, equalizer_parameters, eq_routes = _equalizer(
        declarations, output_rate, eq_response, eq_modulators, unimplemented
    )
    if equalizer:
        processing_values['equalizer'] = equalizer
        processing_values['filter_order'] = processing.FilterOrder.after_amplitude
    slot_envelope = flex_amplitude or amplitude_envelope(values)
    kwargs['envelope'] = slot_envelope
    if (
        hold_sample_end
        and sample_slice is not None
        and flex_amplitude is None
        and (control_trigger is None or controller_trigger_response == 'sfizz_changes')
        and values.get('trigger') in (None, 'attack')
        and can_hold_sample_end(slot_playback.mode, slot_playback, sample_slice)
    ):
        slot_playback = slot_playback.model_copy(
            update={
                'end_hold_release_time_constant_seconds': FAST_RELEASE_TIME_CONSTANT
            }
        )
        kwargs['playback'] = slot_playback
    if sample_slice is not None and metadata is not None:
        sample_slice, source_window = _source_window(
            region.opcodes,
            values,
            sample_slice,
            slot_playback,
            metadata.frames,
            unimplemented,
            response=sample_window_response,
            midi_available=midi_available,
            ordinary_attack=ordinary_attack,
            sfizz_reverse_coordinates=sfizz_reverse_coordinates,
            hold_sample_end=hold_sample_end and flex_amplitude is None,
        )
        if source_window is not None:
            kwargs['source_window'] = source_window
        elif empty_static_window:
            return None
        if points := _callback_loop_controls(
            region.opcodes,
            sample_slice.loop,
            slot_playback,
            metadata.sample_rate,
            unimplemented,
            response=loop_point_response,
            midi_available=midi_available,
            ordinary_attack=ordinary_attack,
            sfizz_reverse_coordinates=sfizz_reverse_coordinates,
            source_window=source_window,
        ):
            kwargs['loop_point_controls'] = points
    sources: list[modulation.Source] = []
    parameters: list[modulation.Parameter] = []
    routes: list[modulation.Route] = []
    bindings: list[processing.Binding] = []
    generators: dict[str, envelfo.EnveLFO] = {}
    spatial_lfos: dict[int, list[modulation.Route]] = {}
    for number, extent, depths, _ in numbered:
        for field in STEREO_TARGETS:
            if (authored := depths.get(field)) is None:
                continue
            declaration, depth = authored
            if (target := spatial_targets.get(field)) is None:
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    f'SFZ {field} LFO requires the matching source layout routed '
                    'to one stereo pair',
                )
                continue
            source = f'numbered-lfo-{number}'
            if live := numbered_depths.get(f'{source}-{field}'):
                depth = live[0]
            spatial_lfos.setdefault(number, []).append(
                numbered_spatial_route(
                    source,
                    field,
                    modulation.Target(name='processing', parameter=target),
                    depth,
                    extent,
                ),
            )
    spatial_parameters = set(spatial_targets.values())
    spatial_routes = (
        [r for _, r, _ in controller_routes if r.target.parameter in spatial_parameters]
        + [r for group in spatial_lfos.values() for r in group]
        + [r for _, r in flex_routes if r.target.parameter in spatial_parameters]
    )
    if spatial_routes:
        if source_channels == 2 or baked_pair is not None:
            kwargs['channels'] = canonical_pan_routes(
                output_channels if baked_pair is None else baked_pair,
                stereo=source_channels == 2,
            )
        bases = {'pan': authored_pan, 'position': position, 'width': width}
        for field, parameter in spatial_targets.items():
            base = bases[field]
            processing_values[parameter] = base
            if group := [r for r in spatial_routes if r.target.parameter == parameter]:
                parameters.append(additive_parameter(group, base))
    slot_processing = processing.Processing.model_validate(processing_values)
    if processing_values:
        kwargs['processing'] = slot_processing
    if result := velocity_modulation:
        velocity_kind = 'velocity'
        velocity_maximum = 1
        if control_trigger is not None and result.points[-1].amount != 1:
            velocity_kind = 'note_velocity'
            velocity_maximum = 2
            result = result.model_copy(
                update={
                    'source': velocity_kind,
                    'points': [*result.points, modulation.Point(input=2, amount=1)],
                }
            )
        sources.append(
            modulation.Source(
                name=velocity_kind, scope='voice', minimum=0, maximum=velocity_maximum
            )
        )
        parameters.append(
            modulation.Parameter(
                target=result.target,
                unit=modulation.Unit.ratio,
                scope=Scope.voice,
                minimum=0,
                maximum=1,
                default=1,
            )
        )
        routes.append(result)
        bindings.append(processing.EventBinding(name=velocity_kind, kind=velocity_kind))
    pitch_velocity = _velocity_pitch_modulation(values)
    if pitch_velocity is not None:
        if not any(s.name == 'velocity' for s in sources):
            sources.append(
                modulation.Source(name='velocity', scope='voice', minimum=0, maximum=1)
            )
            bindings.append(processing.EventBinding(name='velocity', kind='velocity'))
        routes.append(pitch_velocity)
    if eq_routes:
        if any(r.source == 'velocity' for r in eq_routes) and not any(
            s.name == 'velocity' for s in sources
        ):
            sources.append(
                modulation.Source(name='velocity', scope='voice', minimum=0, maximum=1)
            )
            bindings.append(processing.EventBinding(name='velocity', kind='velocity'))
        parameters.extend(equalizer_parameters)
        routes.extend(eq_routes)
        for carrier in eq_routes:
            if live := numbered_depths.get(carrier.name):
                _, definition, control_bindings = live
                parameters.extend(definition.parameters)
                sources.extend(definition.sources)
                routes.extend(definition.routes)
                bindings.extend(control_bindings)
    eq_sources = {r.source for r in eq_routes}
    velocity_times = (
        _velocity_envelope_times(values, slot_envelope)
        if flex_amplitude is None
        else []
    )
    for parameter_name, base, amount in velocity_times:
        if not any(source.name == 'velocity' for source in sources):
            sources.append(
                modulation.Source(name='velocity', scope='voice', minimum=0, maximum=1)
            )
            bindings.append(processing.EventBinding(name='velocity', kind='velocity'))
        target = modulation.Target(name='envelope', parameter=parameter_name)
        parameters.append(
            modulation.Parameter(
                target=target,
                unit=modulation.Unit.seconds,
                scope=Scope.voice,
                minimum=min(base, base + amount),
                maximum=max(base, base + amount),
                default=base,
            )
        )
        routes.append(
            modulation.Route(
                name=f'velocity-{parameter_name}',
                source='velocity',
                target=target,
                operation=modulation.Operation.add,
                unit=modulation.Unit.seconds,
                points=[
                    modulation.Point(input=0, amount=0),
                    modulation.Point(input=1, amount=amount),
                ],
            )
        )
    key_routes = [
        r
        for r in (
            _key_amplitude_modulation(values),
            _key_pitch_modulation(tracking, pitch_keycenter),
        )
        if r is not None
    ]
    envelope = filter_envelope(
        values,
        declarations,
        output_rate,
        filter_envelope_response,
        control_trigger is not None,
        any(f.name == 'sfz-filter-1' for f in filters),
        unimplemented,
    )
    filter_wave = selected_wave(
        declarations, 'fillfo', filter_lfo_response, unimplemented
    )
    fillfo_controls = depth_controls.get('fillfo', [])
    legacy_filter = (
        _filter_lfo_modulation(
            values,
            declarations,
            next((f for f in filters if f.name == 'sfz-filter-1'), None),
            cutoff_limit(output_rate),
            control_trigger is not None,
            filter_lfo_response,
            unimplemented,
            allow_zero_rate=legacy_lfo_can_start_from_zero(
                'fillfo', filter_wave, rate_controls, values
            ),
            allow_zero_depth=bool(fillfo_controls) and lfo_depth_response != 'diagnose',
        )
        if filter_wave is not None
        else None
    )
    filter_oscillator = (
        waveform_lfo(values, 'fillfo', output_rate, filter_wave)
        if filter_wave is not None and legacy_filter is not None
        else None
    )
    filter_depth = (
        _number(values.get('fillfo_depth', '0'), 'fillfo_depth')
        if filter_oscillator is not None
        else 0
    )
    live_filter = legacy_lfo_depth_modulation(
        'fillfo',
        fillfo_controls,
        filter_oscillator,
        filter_depth,
        lfo_depth_response,
        midi_available,
        output_rate,
        unimplemented,
        custom_curves=custom_curves,
    )
    if live_filter is not None:
        legacy_filter = legacy_lfo_depth_route('fillfo', live_filter[0])
    elif not filter_depth:
        legacy_filter = None
    numbered_filters: dict[str, tuple[ParsedOpcode, modulation.Route]] = {}
    for number, extent, depths, _ in numbered:
        for field, filter_index in (
            ('cutoff', 1),
            ('cutoff2', 2),
            ('resonance', 1),
            ('resonance2', 2),
        ):
            if (setting := depths.get(field)) is None:
                continue
            declaration, depth = setting
            filter_name = f'sfz-filter-{filter_index}'
            if not any(f.name == filter_name for f in filters):
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    f'SFZ numbered {field} LFO requires a supported static filter',
                )
                continue
            source = f'numbered-lfo-{number}'
            name = f'{source}-{field}'
            if live := numbered_depths.get(name):
                depth = live[0]
            numbered_filters[name] = (
                declaration,
                numbered_lfo_route(source, field, depth, extent),
            )
    filter_modulators = numbered_filters | {
        r.name: (d, r)
        for d, r, _ in controller_routes
        if r.target.name.startswith('filter-')
    }
    filter_targets = {f'filter-{f.name}' for f in filters}
    for declaration, route in flex_routes:
        if not route.target.name.startswith('filter-'):
            continue
        if route.target.name in filter_targets:
            filter_modulators[route.name] = declaration, route
        else:
            _add_unimplemented(
                unimplemented,
                declaration,
                'SFZ envelope requires a supported static filter',
            )
    filter_parameters, filter_routes = _filter_tracking_modulation(
        values,
        declarations,
        filters,
        mapping,
        output_rate,
        control_trigger is not None,
        legacy_filter,
        envelope,
        filter_modulators,
        unimplemented,
        live_depth_declarations=fillfo_controls if live_filter is not None else [],
    )
    parameters.extend(filter_parameters)
    if envelope_routes := [r for r in filter_routes if r.source == 'filter-envelope']:
        assert envelope is not None
        generators['sfz-filter-envelope'] = envelope
        sources.append(
            modulation.Source(
                name='filter-envelope', scope='voice', minimum=0, maximum=1
            )
        )
        bindings.append(
            processing.GeneratorBinding(
                name='filter-envelope',
                reference='sfz-filter-envelope',
                release_timing=processing.ReleaseTiming.voice,
            )
        )
        routes.extend(envelope_routes)
    if lfo_routes := [r for r in filter_routes if r.source == 'filter-lfo']:
        assert filter_oscillator is not None
        oscillator = filter_oscillator
        if live_filter is not None:
            _, live_modulation, live_bindings = live_filter
            assert isinstance(oscillator, envelfo.LFO)
            depth_parameter = live_modulation.parameters[0]
            if depth_parameter.target.is_lfo_parameter():
                oscillator = oscillator.model_copy(
                    update={'depth': depth_parameter.default}
                )
            sources.extend(live_modulation.sources)
            routes.extend(live_modulation.routes)
            parameters.extend(live_modulation.parameters)
            bindings.extend(live_bindings)
        generators['sfz-filter-lfo'] = oscillator
        # The two correlated triangles in the parabolic patch have a conservative bound.
        extent = 2 if filter_wave == 1 else 1
        sources.append(
            modulation.Source(
                name='filter-lfo', scope='voice', minimum=-extent, maximum=extent
            )
        )
        bindings.append(
            processing.GeneratorBinding(
                name='filter-lfo',
                reference='sfz-filter-lfo',
                output='signal' if isinstance(oscillator, envelfo.Patch) else None,
            )
        )
        routes.extend(lfo_routes)
    key_routes.extend(r for r in filter_routes if r.source == 'key')
    velocity_routes = [r for r in filter_routes if r.source == 'velocity']
    if velocity_routes:
        if not any(s.name == 'velocity' for s in sources):
            sources.append(
                modulation.Source(name='velocity', scope='voice', minimum=0, maximum=1)
            )
            bindings.append(processing.EventBinding(name='velocity', kind='velocity'))
        routes.extend(velocity_routes)
    retained_filter_modulators = [
        r for r in filter_routes if r.name in filter_modulators
    ]
    routes.extend(retained_filter_modulators)
    for carrier in retained_filter_modulators:
        if live := numbered_depths.get(carrier.name):
            _, definition, control_bindings = live
            parameters.extend(definition.parameters)
            sources.extend(definition.sources)
            routes.extend(definition.routes)
            bindings.extend(control_bindings)
    filter_sources = {r.source for r in retained_filter_modulators}
    if key_routes:
        sources.append(
            modulation.Source(name='key', scope='voice', minimum=0, maximum=127)
        )
        for route in key_routes:
            if (
                route.target.name != 'processing'
                or route.target.parameter == 'tuning_cents'
            ):
                routes.append(route)
                continue
            base = getattr(slot_processing, route.target.parameter)
            amounts = [p.amount for p in route.points]
            parameters.append(
                modulation.Parameter(
                    target=route.target,
                    unit=route.unit,
                    scope=Scope.voice,
                    minimum=base + min(0, *amounts),
                    maximum=base + max(0, *amounts),
                    default=base,
                )
            )
            routes.append(route)
        bindings.append(processing.EventBinding(name='key', kind='key'))
    for prefix, source, response, limit in (
        ('pitchlfo', 'pitch-lfo', pitch_lfo_response, 1200),
        ('amplfo', 'amplitude-lfo', amplitude_lfo_response, 10),
    ):
        amplitude = prefix == 'amplfo'
        live_depth_controls = depth_controls.get(prefix, [])
        wave = selected_wave(declarations, prefix, response, unimplemented)
        admitted = wave is not None and accepted_lfo(
            values,
            declarations,
            prefix,
            response,
            limit,
            control_trigger is not None,
            unimplemented,
            allow_zero_depth=bool(live_depth_controls)
            and lfo_depth_response != 'diagnose',
            allow_zero_rate=legacy_lfo_can_start_from_zero(
                prefix, wave, rate_controls, values
            ),
        )
        oscillator = (
            waveform_lfo(values, prefix, output_rate, wave)
            if admitted and wave is not None
            else None
        )
        depth = (
            float(values.get(f'{prefix}_depth', '0')) if oscillator is not None else 0
        )
        if live := legacy_lfo_depth_modulation(
            prefix,
            live_depth_controls,
            oscillator,
            depth,
            lfo_depth_response,
            midi_available,
            output_rate,
            unimplemented,
            custom_curves=custom_curves,
        ):
            assert isinstance(oscillator, envelfo.LFO)
            depth, live_modulation, live_bindings = live
            depth_parameter = live_modulation.parameters[0]
            if depth_parameter.target.is_lfo_parameter():
                oscillator = oscillator.model_copy(
                    update={'depth': depth_parameter.default}
                )
            sources.extend(live_modulation.sources)
            routes.extend(live_modulation.routes)
            parameters.extend(live_modulation.parameters)
            bindings.extend(live_bindings)
        if oscillator is None or not depth:
            continue
        generators[f'sfz-{source}'] = oscillator
        extent = 2 if wave == 1 else 1
        sources.append(
            # Interval bounds do not capture correlation between the two triangles.
            modulation.Source(
                name=source, scope='voice', minimum=-extent, maximum=extent
            )
        )
        bindings.append(
            processing.GeneratorBinding(
                name=source,
                reference=f'sfz-{source}',
                output='signal' if isinstance(oscillator, envelfo.Patch) else None,
            )
        )
        if amplitude:
            target = modulation.Target(name='processing', parameter='amplitude')
            existing = next((p for p in parameters if p.target == target), None)
            if existing is not None:
                parameters.remove(existing)
            parameters.append(
                modulation.Parameter(
                    target=target,
                    scope=Scope.voice,
                    unit=modulation.Unit.ratio,
                    minimum=0,
                    maximum=10 ** (abs(depth) / 20),
                    default=1,
                )
            )
        routes.append(legacy_lfo_depth_route(prefix, depth))
    gain_modulated = False
    for number, extent, depths, oscillator in numbered:
        source = f'numbered-lfo-{number}'
        if (
            source not in eq_sources
            and source not in filter_sources
            and number not in spatial_lfos
            and not depths.keys() & {'pitch', 'volume', 'amplitude'}
        ):
            continue
        generators[source] = oscillator
        source_extent = max(extent, numbered_source_extent(oscillator))
        sources.append(
            modulation.Source(
                name=source,
                scope='voice',
                minimum=-source_extent,
                maximum=source_extent,
            )
        )
        bindings.append(
            processing.GeneratorBinding(
                name=source,
                reference=source,
                output='signal' if isinstance(oscillator, envelfo.Patch) else None,
            )
        )
        for carrier in spatial_lfos.get(number, []):
            routes.append(carrier)
            if live := numbered_depths.get(carrier.name):
                _, definition, control_bindings = live
                parameters.extend(definition.parameters)
                sources.extend(definition.sources)
                routes.extend(definition.routes)
                bindings.extend(control_bindings)
        for field in ('pitch', 'volume', 'amplitude'):
            if (setting := depths.get(field)) is None:
                continue
            _, depth = setting
            gain_modulated |= field != 'pitch'
            carrier = numbered_lfo_route(
                source,
                field,
                depth,
                extent,
                signed_amplitude=(
                    field == 'amplitude'
                    and depth != 0
                    and numbered_signal_minimum(oscillator) < 0
                ),
            )
            if live := numbered_depths.get(carrier.name):
                scale, definition, control_bindings = live
                carrier = numbered_lfo_route(
                    source, field, scale, extent, signed_amplitude=field == 'amplitude'
                )
                parameters.extend(definition.parameters)
                sources.extend(definition.sources)
                routes.extend(definition.routes)
                bindings.extend(control_bindings)
            routes.append(carrier)
    wheel_triggered = control_trigger is not None and any(
        r.control == 'pitch-bend' for r in control_trigger.ranges
    )
    if (not wheel_triggered or not _disabled_pitch_bend(values)) and (
        bend := _pitch_bend(
            values,
            declarations,
            midi_available,
            control_trigger is not None
            and not wheel_triggered
            and controller_trigger_response != 'sfizz_changes',
            pitch_bend_response,
            unimplemented,
        )
    ):
        route, smoothing = bend
        sources.append(
            modulation.Source(name='pitch-bend', scope='part', minimum=-1, maximum=1)
        )
        bindings.append(
            processing.ControlBinding(
                name='pitch-bend', control='pitch-bend', smoothing=smoothing
            )
        )
        routes.append(route)
    gain_ceiling = prod(
        max(1.0, *(p.amount for p in r.points))
        for r in routes
        if r.target.parameter == 'amplitude'
    )
    for declaration, route in flex_routes:
        if route.target.name != 'processing':
            continue
        if route.target.parameter == 'amplitude':
            ceiling = gain_ceiling * max(1.0, *(p.amount for p in route.points))
            if ceiling > 1e300:
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    'Combined SFZ volume modulators exceed the native gain range',
                )
                continue
            gain_ceiling = ceiling
            gain_modulated = True
        routes.append(route)
    used_sources = {r.source for r in routes}
    for name, body in flex_bodies.items():
        if name not in used_sources:
            continue
        generators[name] = body
        signed = body.polarity == 'bipolar' or any(
            r.source == name and r.points[0].input < 0 for r in routes
        )
        sources.append(
            modulation.Source(
                name=name,
                scope='voice',
                minimum=-1 if signed else 0,
                maximum=1,
            )
        )
        bindings.append(
            processing.GeneratorBinding(
                name=name, reference=name, release_timing=processing.ReleaseTiming.voice
            )
        )
    pair_detune: list[modulation.Route] = []
    pair_depth: list[modulation.Route] = []
    for declaration, route, binding in controller_routes:
        if route.target.name.startswith('filter-'):
            if route.source not in filter_sources:
                continue
        elif route.target.name.startswith('eq-'):
            if route not in eq_routes:
                continue
        else:
            if route.target.name == 'oscillator-pair':
                if route.target.parameter == 'detune_cents':
                    bounds = additive_parameter([*pair_detune, route], 0)
                    if max(abs(bounds.minimum), abs(bounds.maximum)) > 120000:
                        _add_unimplemented(
                            unimplemented,
                            declaration,
                            'Combined oscillator detune CCs exceed 120000 cents',
                        )
                        continue
                    pair_detune.append(route)
                else:
                    pair_depth.append(route)
            if route.target.parameter == 'amplitude':
                ceiling = gain_ceiling * max(1.0, *(p.amount for p in route.points))
                if ceiling > 1e300:
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        'Combined SFZ volume modulators exceed the native gain range',
                    )
                    continue
                gain_ceiling = ceiling
                gain_modulated = True
            routes.append(route)
        sources.append(
            modulation.Source(
                name=route.source,
                scope='trigger' if binding.control == 'key-pressure' else 'part',
                minimum=route.points[0].input if binding.callback is not None else 0,
                maximum=route.points[-1].input if binding.callback is not None else 1,
            )
        )
        bindings.append(binding)
    if pair_detune:
        parameters.append(additive_parameter(pair_detune, 0))
    if pair_depth:
        parameters.append(ratio_parameter(pair_depth, pair_depth[0].target))
    pitch_routes = [r for r in routes if r.target.parameter == 'tuning_cents']
    if pitch_routes:
        parameters.append(
            additive_parameter(pitch_routes, slot_processing.tuning_cents)
        )
    fades, cc_routes = _controller_crossfades(
        declarations, cc_crossfade_response, midi_available, unimplemented
    )
    for route, binding in cc_routes:
        sources.append(
            modulation.Source(name=route.source, scope='part', minimum=0, maximum=1)
        )
        routes.append(route)
        bindings.append(binding)
    if gain_modulated or cc_routes:
        volume_target = modulation.Target(name='processing', parameter='amplitude')
        parameters = [p for p in parameters if p.target != volume_target]
        parameters.append(
            ratio_parameter(
                [r for r in routes if r.target == volume_target], volume_target
            )
        )
    lfo_rates, rate_bindings = lfo_rate_modulation(
        rate_controls,
        generators,
        values,
        unimplemented,
    )
    parameters.extend(lfo_rates.parameters)
    routes.extend(lfo_rates.routes)
    sources.extend(lfo_rates.sources)
    bindings.extend(rate_bindings)
    for carrier in routes.copy():
        if live := flex_depths.get(carrier.name):
            _, definition, control_bindings = live
            parameters.extend(definition.parameters)
            sources.extend(definition.sources)
            routes.extend(definition.routes)
            bindings.extend(control_bindings)
    if generators:
        kwargs['envelfos'] = generators
    if routes:
        kwargs['modulation'] = dict(
            sources=sources, parameters=parameters, routes=routes
        )
        kwargs['bindings'] = bindings
    note_fades = _crossfades(
        values,
        mixed_mapping=mapping if control_trigger is not None else None,
    )
    if layer_fades := [*note_fades, *fades]:
        kwargs['crossfades'] = layer_fades
    if result := _trigger(values, declarations, unimplemented):
        kwargs['trigger'] = result
    victim = None
    if off_by := _group(values.get('off_by')):
        setter = next(
            (
                d
                for d in reversed(region.opcodes)
                if d.opcode in ('off_mode', 'off_time')
            ),
            None,
        )
        mode = (
            'fast'
            if setter is None
            else ('time' if setter.opcode == 'off_time' else setter.value)
        )
        if mode not in ('fast', 'normal', 'time'):
            raise ValueError(f'Unsupported SFZ off_mode: {mode}')
        if flex_amplitude is not None:
            mode = 'normal'
        seconds: float | None = None
        release_time_constant: float | None = None
        if mode == 'fast' and timed_choke_response == 'portable_captured':
            mode = 'captured'
            release_time_constant = FAST_RELEASE_TIME_CONSTANT
        if mode == 'time':
            assert setter is not None
            seconds = _number(values.get('off_time', '0.006'), 'off_time')
            note_release = slot_envelope.release[0]
            if not 0 <= seconds <= 100:
                _add_unimplemented(
                    unimplemented, setter, 'SFZ off_time must be 0 to 100 seconds'
                )
                mode = ''
            elif timed_choke_response == 'portable_captured':
                mode = 'captured'
                release_time_constant = seconds / 9
                seconds = None
            elif (
                timed_choke_response != 'portable_fade'
                and seconds > 0
                and not any(
                    n == 'release-0-time_constant' for n, _, _ in velocity_times
                )
                and isinstance(note_release, ExponentialApproach)
                and note_release.time_constant > 0
                and max(note_release.minimum_time_constant, seconds / 9)
                == max(note_release.minimum_time_constant, note_release.time_constant)
            ):
                mode = 'normal'
                seconds = None
            elif timed_choke_response != 'portable_fade' or not seconds:
                _add_unimplemented(
                    unimplemented,
                    setter,
                    'SFZ timed release requires a positive duration and matching '
                    'effective ampeg_release, or select a timed_choke_response profile',
                )
                mode = ''
        if mode:
            suffix = f'{mode}-{index}' if mode in ('time', 'captured') else mode
            choke_group = f'{off_by}-{suffix}'
            kwargs['choke_group'] = choke_group
            victim = (
                off_by,
                selection.Choke(
                    group=choke_group,
                    mode={
                        'fast': enums.ChokeMode.immediate,
                        'normal': enums.ChokeMode.release,
                        'time': enums.ChokeMode.fade,
                        'captured': enums.ChokeMode.release,
                    }[mode],
                    fade_seconds=seconds,
                    release_time_constant_seconds=release_time_constant,
                ),
            )
    if ('sync_beats' in declarations or 'sync_offset' in declarations) and (
        grid := _sample_onset_grid(
            declarations,
            sample_sync_response,
            ordinary_attack and generated is None,
            bool(
                slot_playback.start_delay_seconds
                or _number(values.get('delay', '0'), 'delay')
                or _number(values.get('delay_random', '0'), 'delay_random')
            ),
            'source_window' in kwargs,
            unimplemented,
        )
    ) is not None:
        kwargs['onset_grid'] = grid
    slot_type = SampleSlot if generated is None else GeneratedSampleSlot
    return slot_type.model_validate(kwargs), sample_slice, victim


def _generated_source(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    response: GeneratedSourceResponse,
    control_triggered: bool,
    issues: list[UnimplementedFeature],
) -> tuple[GeneratedSource, bool] | None:
    sample = values['sample']
    waveform = BAND_LIMITED_SOURCE_WAVES.get(sample)
    noise = NOISE_SOURCES.get(sample)
    if noise is not None and response != 'portable_noise':
        _add_unimplemented(
            issues,
            declarations['sample'],
            'Generated SFZ noise requires generated_source_response="portable_noise"',
        )
        return None
    if waveform is not None and response not in (
        'portable_band_limited',
        'portable_noise',
    ):
        _add_unimplemented(
            issues,
            declarations['sample'],
            'Generated SFZ waveform requires '
            'generated_source_response="portable_band_limited"',
        )
        return None
    if response == 'diagnose':
        _add_unimplemented(
            issues,
            declarations['sample'],
            'Generated SFZ samples require '
            'generated_source_response="sfizz_fixed_phase"',
        )
        return None
    if noise is None and waveform is None and sample not in ('*sine', '*silence'):
        _add_unimplemented(
            issues,
            declarations['sample'],
            f'{sample} has no mapping in the selected generated source profile',
        )
        return None
    if control_triggered or values.get('trigger', 'attack') != 'attack':
        _add_unimplemented(
            issues,
            declarations.get('trigger', declarations['sample']),
            'Generated SFZ sources require a note-on region',
        )
        return None
    periodic_wave = 'sine' if sample == '*sine' else waveform
    mode = _integer(
        values.get('oscillator_mode', '0'), 'oscillator_mode', minimum=0, maximum=2
    )
    if (
        periodic_wave is None
        and (opcode := declarations.get('oscillator_mode')) is not None
    ):
        _add_unimplemented(issues, opcode, 'Oscillator modes require a periodic source')
    count = _integer(
        values.get('oscillator_multi', '1'), 'oscillator_multi', minimum=1, maximum=9
    )
    pair = periodic_wave is not None and (mode != 0 or count == 2)
    unison = periodic_wave is not None and not pair and count >= 3
    if (pair or unison) and response not in ('portable_band_limited', 'portable_noise'):
        _add_unimplemented(
            issues,
            declarations['oscillator_mode' if mode else 'oscillator_multi'],
            'Multiple periodic oscillators require a portable generator profile',
        )
        return None
    if noise is not None:
        noise = noise.model_copy(update={'stereo': count >= 3})
    elif (
        periodic_wave is None
        and (multi := declarations.get('oscillator_multi')) is not None
    ):
        _add_unimplemented(
            issues, multi, 'Multiple oscillators require a periodic source'
        )
    detune = 0.0
    if (opcode := declarations.get('oscillator_detune')) is not None:
        if unison or pair:
            detune = _number(opcode.value, 'oscillator_detune')
            if not -12000 <= detune <= 12000:
                _add_unimplemented(
                    issues,
                    opcode,
                    'Oscillator detune must be between -12000 and 12000 cents',
                )
                return None
        else:
            _add_unimplemented(
                issues,
                opcode,
                'Oscillator detune requires multiple periodic oscillators',
            )
    depth = 0.0
    if (opcode := declarations.get('oscillator_mod_depth')) is not None:
        if not pair:
            _add_unimplemented(
                issues,
                opcode,
                'Oscillator modulation depth requires an oscillator pair',
            )
        else:
            depth = _number(opcode.value, 'oscillator_mod_depth') / 100
            if not 0 <= depth <= 100:
                _add_unimplemented(
                    issues,
                    opcode,
                    'Oscillator modulation depth must be 0 to 10000 percent',
                )
                return None
    phase_cycles = 0.0
    random_phase = False
    if (phase := declarations.get('oscillator_phase')) is not None:
        phase_cycles = _number(phase.value, 'oscillator_phase')
        if sample == '*sine' or waveform is not None:
            if phase_cycles < 0 and response in (
                'portable_band_limited',
                'portable_noise',
            ):
                random_phase = True
                phase_cycles = 0.0
            elif not 0 <= phase_cycles <= 1:
                _add_unimplemented(
                    issues,
                    phase,
                    'Fixed SFZ waveform phase must be between 0 and 1 cycles',
                )
                return None
        elif phase_cycles != 0:
            _add_unimplemented(
                issues, phase, 'Generated source profile requires oscillator_phase=0'
            )
            return None
    incompatible = [
        d
        for name, d in declarations.items()
        if name
        in (
            'count',
            'offset',
            'offset_random',
            'end',
            'loop_start',
            'loop_end',
            'loop_count',
            'loop_crossfade',
            'loop_type',
            'sample_fadeout',
        )
        or SAMPLE_WINDOW_CC.fullmatch(name)
        or LOOP_POINT_CC.fullmatch(name)
        or (name == 'loop_mode' and d.value != 'no_loop')
        or (name == 'direction' and d.value != 'forward')
    ]
    if incompatible:
        for opcode in incompatible:
            _add_unimplemented(
                issues, opcode, 'Generated SFZ sources have no file bounds or traversal'
            )
        return None
    if (pair or unison) and periodic_wave is not None:
        phase = phase_cycles % 1
        if periodic_wave == 'sine' and not random_phase:
            phase = shift_sine_phase(phase)
        if pair:
            return OscillatorPairSource(
                waveform=periodic_wave,
                phase_cycles=phase,
                mode='frequency' if mode else 'ring',
                modulator_detune_cents=detune,
                depth=depth,
                stereo=count >= 3,
            ), random_phase
        return UnisonSource(
            waveform=periodic_wave,
            phase_cycles=phase,
            voices=sfizz_unison_voices(count, detune),
        ), random_phase
    if sample == '*sine':
        return SineSource(
            phase_cycles=0 if random_phase else shift_sine_phase(phase_cycles % 1)
        ), random_phase
    if waveform is not None:
        return BandLimitedSource(
            waveform=waveform, phase_cycles=phase_cycles % 1
        ), random_phase
    if noise is not None:
        return noise, False
    return SilenceSource(), False


def _sample_onset_grid(
    declarations: dict[str, ParsedOpcode],
    response: SampleSyncResponse,
    file_attack: bool,
    delayed: bool,
    windowed: bool,
    issues: list[UnimplementedFeature],
) -> OnsetGrid | None:
    period = declarations.get('sync_beats')
    offset = declarations.get('sync_offset')
    if period is None and offset is None:
        return None
    if response == 'diagnose':
        for opcode in (period, offset):
            if opcode is not None:
                _add_unimplemented(
                    issues,
                    opcode,
                    'SFZ sample sync requires sample_sync_response="portable_grid"',
                )
        return None
    beats = []
    for opcode in (period, offset):
        if opcode is None:
            beats.append(Fraction(0))
            continue
        try:
            decimal = Decimal(opcode.value)
            if (
                not decimal.is_finite()
                or not 0 <= decimal <= MAX_SAMPLE_SYNC_BEATS
                or (decimal and decimal.adjusted() < -19)
            ):
                raise ValueError
            value = Fraction(decimal)
            bounded_number(value)
        except (InvalidOperation, ValueError):
            _add_unimplemented(
                issues,
                opcode,
                'SFZ sample sync requires exact decimal beats in the range [0, 32]',
            )
        else:
            beats.append(value)
    if len(beats) != 2:
        return None
    period_beats, offset_beats = beats
    reason = None
    if not period_beats:
        if offset is not None and offset_beats:
            _add_unimplemented(
                issues, offset, 'SFZ sync_offset requires positive sync_beats'
            )
        return None
    if not file_attack:
        reason = 'SFZ sample sync requires a file-backed ordinary note-on region'
    elif delayed:
        reason = 'SFZ sample sync requires zero fixed and randomized start delay'
    elif windowed:
        reason = 'SFZ sample sync cannot capture controller-dependent source windows'
    if reason is not None:
        for opcode in (period, offset):
            if opcode is not None:
                _add_unimplemented(issues, opcode, reason)
        return None
    return OnsetGrid(period_beats=period_beats, offset_beats=offset_beats)


def _start_delay(
    opcode: ParsedOpcode,
    issues: list[UnimplementedFeature],
    *,
    one_shot_attack: bool = False,
) -> Fraction | None:
    try:
        duration = Decimal(opcode.value)
    except InvalidOperation:
        raise ValueError(f'delay must be numeric: {opcode.value}') from None
    if not duration.is_finite() or not 0 <= duration <= 100:
        raise ValueError('delay must be between 0 and 100 seconds')
    delay = None if duration and duration.adjusted() < -19 else Fraction(duration)
    if delay is None or max(delay.numerator, delay.denominator) >= 2**63:
        _add_unimplemented(
            issues, opcode, 'SFZ start delay exceeds the native exact rational range'
        )
    elif delay and one_shot_attack:
        _add_unimplemented(
            issues,
            opcode,
            'SFZ one-shot delayed note-off behavior differs between players',
        )
    else:
        return delay
    return None


def _source_window(
    opcodes: list[ParsedOpcode],
    values: dict[str, str],
    sample: playback.Slice,
    settings: playback.SlotPlayback,
    frames: int,
    issues: list[UnimplementedFeature],
    *,
    response: SampleWindowResponse,
    midi_available: bool,
    ordinary_attack: bool,
    sfizz_reverse_coordinates: bool,
    hold_sample_end: bool,
) -> tuple[playback.Slice, SourceWindowControls | None]:
    declarations = {
        (m[1], int(m[2])): d
        for d in opcodes
        if (m := SAMPLE_WINDOW_CC.fullmatch(d.opcode))
    }
    if not declarations:
        return sample, None
    reason = None
    reverse = settings.direction == enums.Direction.backward
    direction = enums.Direction.backward if reverse else enums.Direction.forward
    loop = sample.loop
    if response == 'diagnose':
        reason = 'CC sample bounds require sample_window_response="portable_onset"'
    elif not midi_available:
        reason = 'CC sample bounds require a shared MIDI channel binding request'
    elif any(number > 127 for _, number in declarations):
        reason = 'CC sample bounds require standard 7-bit MIDI controllers'
    elif not ordinary_attack:
        reason = 'CC sample bounds require an ordinary note-on region'
    elif reverse and not sfizz_reverse_coordinates:
        reason = 'Reverse CC sample bounds require reverse_coordinates="sfizz_stream"'
    elif loop is not None and loop.direction != direction:
        reason = 'Looped CC sample bounds require a directional loop matching playback'
    elif (
        settings.play_count not in (None, 1)
        or settings.repeat_span_frames is not None
        or settings.end_fade_seconds
        or settings.end_hold_release_time_constant_seconds is not None
        or _integer(values.get('offset_random', '0'), 'offset_random', minimum=0)
    ):
        reason = 'CC sample bounds require no repeats, end processing or random offset'
    elif 'end' in values and _integer(values['end'], 'end', minimum=0) == 0:
        reason = 'Pinned sfizz reserves end=0 for silent regions'
    if reason is None:
        depths: dict[str, dict[str, int]] = {'offset': {}, 'end': {}}
        for (bound, number), declaration in declarations.items():
            control = 'sustain' if number == 64 else f'cc-{number}'
            depths[bound][control] = _integer(
                declaration.value, declaration.opcode, minimum=-(2**53), maximum=2**53
            )
        continuous = (
            loop is not None
            and loop.mode == enums.LoopMode.through_release
            and loop.repeat_count is None
        )
        if continuous and not depths['offset']:
            return sample, SourceWindowControls(
                end_depths=depths['end'], loop_policy='preserve_continuous'
            )
        if continuous:
            policy = 'preserve_continuous'
        elif loop is not None:
            policy = 'capture_containing_loop'
        else:
            policy = 'unlooped'
        window = SourceWindowControls(
            offset_frames=_integer(values.get('offset', '0'), 'offset', minimum=0),
            offset_depths=depths['offset'],
            end_depths=depths['end'],
            loop_policy=policy,
            loop_exit_release_time_constant_seconds=(
                FAST_RELEASE_TIME_CONSTANT
                if hold_sample_end and policy == 'capture_containing_loop'
                else None
            ),
        )
        source = sample.model_copy(
            update={'end_frame': frames} if reverse else {'start_frame': 0}
        )
        names = window.offset_depths.keys() | window.end_depths.keys()
        try:
            window.validate_slice(
                source, {n: controls.ControlDeclaration() for n in names}, direction
            )
        except ValueError as error:
            if loop is None:
                # All referenced controls were declared above. Only an empty
                # onset interval can fail validation for this unlooped slice.
                return source, window.model_copy(update={'empty_policy': 'choke_only'})
            reason = str(error)
        else:
            return source, window
    for declaration in declarations.values():
        _add_unimplemented(issues, declaration, reason)
    return sample, None


def _callback_loop_controls(
    opcodes: list[ParsedOpcode],
    loop: playback.Loop | None,
    settings: playback.SlotPlayback,
    sample_rate: float,
    issues: list[UnimplementedFeature],
    *,
    response: LoopPointResponse,
    midi_available: bool,
    ordinary_attack: bool,
    sfizz_reverse_coordinates: bool,
    source_window: SourceWindowControls | None,
) -> CallbackLoopControls | None:
    declarations = {
        ('start' if d.opcode.startswith('loop_start') else 'end', int(m[1])): d
        for d in opcodes
        if (m := LOOP_POINT_CC.fullmatch(d.opcode))
    }
    if not declarations:
        return None
    direction = settings.direction or enums.Direction.forward
    reason = None
    if response == 'diagnose':
        reason = 'CC loop points require an explicit loop_point_response'
    elif not midi_available or any(n > 127 for _, n in declarations):
        reason = 'CC loop points require a shared binding for 7-bit MIDI controllers'
    elif direction == enums.Direction.backward and not sfizz_reverse_coordinates:
        reason = 'Reverse CC loop points require reverse_coordinates="sfizz_stream"'
    elif (
        not ordinary_attack
        or direction == enums.Direction.mirror
        or loop is None
        or loop.direction != direction
    ):
        reason = 'CC loop points require a directional note-on loop'
    elif source_window is not None and not source_window.preserves_playback_end:
        reason = 'CC loop points require an unchanged end when using a source window'
    elif response == 'sfizz_callback' and (
        loop.mode != enums.LoopMode.through_release or loop.repeat_count is not None
    ):
        reason = (
            'CC loop points with finite wrap counts or sustain release require '
            'loop_point_response="portable_callback"'
        )
    if reason is not None:
        for d in declarations.values():
            _add_unimplemented(issues, d, reason)
        return None
    depths: dict[str, dict[str, int]] = {'start': {}, 'end': {}}
    for (bound, number), d in declarations.items():
        name = 'sustain' if number == 64 else f'cc-{number}'
        depths[bound][name] = _integer(
            d.value, d.opcode, minimum=-(2**31 - 1), maximum=2**31 - 1
        )
    crossfade = next(
        (d for d in reversed(opcodes) if d.opcode == 'loop_crossfade'), None
    )
    seconds = (
        DEFAULT_CROSSFADE_SECONDS
        if crossfade is None
        else _number(crossfade.value, 'loop_crossfade')
    )
    width = pre_entry_crossfade_frames(seconds, sample_rate, 2**31)
    if width == 2**31:
        _add_unimplemented(
            issues,
            crossfade or next(iter(declarations.values())),
            'CC loop-point fade exceeds pinned sfizz frame bounds',
        )
        return None
    return CallbackLoopControls(
        start_depths=depths['start'],
        end_depths=depths['end'],
        pre_entry_fade_frames=width,
    )


def _playback(
    index: int,
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    metadata: AudioMetadata,
    unimplemented: list[UnimplementedFeature],
    sfizz_reverse_coordinates: bool,
    mode: str | None,
    sfizz_count_order: bool,
    sfizz_repeat: bool,
    *,
    allow_control_only_delay: bool,
) -> dict[str, object]:
    result: dict[str, object] = {}
    reversed_stream = sfizz_reverse_coordinates and values.get('direction') == 'reverse'
    if 'offset' in values:
        result['start_frame'] = _integer(values['offset'], 'offset', minimum=0)
    if 'end' in values:
        end = _integer(values['end'], 'end', minimum=0)
        result['end_frame'] = end + 1

    if (direction := values.get('direction')) is not None:
        if direction not in ('forward', 'reverse'):
            raise ValueError(f'Region {index}: unsupported direction: {direction}')
        result['direction'] = (
            enums.Direction.forward
            if direction == 'forward'
            else enums.Direction.backward
        )

    if 'count' in values:
        count = _integer(
            values['count'],
            'count',
            minimum=0,
            maximum=2**32 - 1 if sfizz_count_order else 2**32,
        )
        if sfizz_count_order:
            if count and (
                mode == 'one_shot' or sfizz_repeat and count > 1 and mode == 'no_loop'
            ):
                result['play_count'] = count
            elif count > 1 and mode == 'no_loop':
                _add_unimplemented(
                    unimplemented,
                    declarations['count'],
                    'SFZ count with a later no_loop needs '
                    'note-off-sensitive sample repeats',
                )
        elif count == 0:
            _add_unimplemented(
                unimplemented,
                declarations['count'],
                'SFZ count=0 differs between players',
            )
        else:
            result['play_count'] = count
            mode = 'one_shot'
    embedded_loop = None if reversed_stream else metadata.embedded_loop
    if (
        isinstance(embedded_loop, MultipleLoops)
        and (mode is None or mode.startswith('loop_'))
        and ('loop_start' not in values or 'loop_end' not in values)
    ):
        _add_unimplemented(
            unimplemented,
            declarations['sample'],
            f'Only the first of {embedded_loop.count} embedded RIFF loops is imported',
        )
    if (
        embedded_loop is not None
        and embedded_loop.loop_type not in (0, 1, 2)
        and 'loop_type' not in values
        and (
            mode is None
            or mode.startswith('loop_')
            and ('loop_start' not in values or 'loop_end' not in values)
        )
    ):
        _add_unimplemented(
            unimplemented,
            declarations['sample'],
            f'RIFF smpl loop type {embedded_loop.loop_type} is not implemented',
        )
        embedded_loop = None
        if mode is not None:
            mode = 'no_loop'

    if mode is None:
        if not reversed_stream and not metadata.embedded_loop_known:
            _add_unimplemented(
                unimplemented,
                declarations['sample'],
                'Embedded loop metadata cannot be read from this sample format; '
                'set loop_mode explicitly',
            )
            mode = 'no_loop'
        else:
            mode = 'loop_continuous' if embedded_loop is not None else 'no_loop'
    if mode not in ('no_loop', 'one_shot', 'loop_continuous', 'loop_sustain'):
        raise ValueError(f'Region {index}: unsupported loop_mode: {mode}')
    release_trigger = values.get('trigger') in ('release', 'release_key')
    if release_trigger and mode == 'loop_continuous':
        _add_unimplemented(
            unimplemented,
            declarations.get('loop_mode', declarations['sample']),
            'Release-triggered loop_continuous playback is not implemented',
        )
        mode = 'one_shot'
    if mode == 'one_shot' or release_trigger:
        result['mode'] = enums.PlaybackMode.one_shot
    elif mode.startswith('loop_'):
        start = values.get('loop_start')
        end = values.get('loop_end')
        if reversed_stream:
            if start is None:
                start = '0'
            if end is None:
                end = values.get('end', str(metadata.frames - 1))
        embedded_type = (
            embedded_loop.loop_type
            if embedded_loop is not None and (start is None or end is None)
            else 0
        )
        default_loop_type = {0: 'forward', 1: 'alternate', 2: 'backward'}.get(
            embedded_type, 'forward'
        )
        loop_type = values.get('loop_type', default_loop_type)
        if reversed_stream and loop_type != 'forward':
            _add_unimplemented(
                unimplemented,
                declarations['loop_type'],
                'Pinned sfizz uses forward traversal of the reversed stream',
            )
            loop_type = 'forward'
        if loop_type not in ('forward', 'backward', 'alternate'):
            raise ValueError(f'Region {index}: unsupported loop_type: {loop_type}')
        if start is None and embedded_loop is not None:
            start = str(embedded_loop.start_frame)
        if end is None and embedded_loop is not None:
            end = str(embedded_loop.end_frame - 1)
        if start is None or end is None:
            raise ValueError(
                f'Region {index}: loop_start and loop_end require file metadata '
                'or explicit values'
            )
        loop_start = _integer(start, 'loop_start', minimum=0)
        result['loop'] = playback.Loop(
            start_frame=loop_start,
            end_frame=_integer(end, 'loop_end', minimum=0) + 1,
            direction={
                'forward': enums.Direction.forward,
                'backward': enums.Direction.backward,
                'alternate': enums.Direction.mirror,
            }[loop_type],
            mode=(
                enums.LoopMode.through_release
                if mode == 'loop_continuous'
                else enums.LoopMode.until_release
            ),
            repeat_count=(
                _integer(values['loop_count'], 'loop_count', minimum=0)
                if 'loop_count' in values
                else None
            ),
        )
    elif 'loop_count' in values and not (sfizz_count_order and 'count' in values):
        _add_unimplemented(
            unimplemented,
            declarations['loop_count'],
            'SFZ loop_count requires an active loop',
        )
    if 'loop_type' in values and 'loop' not in result:
        _add_unimplemented(
            unimplemented,
            declarations['loop_type'],
            'SFZ loop_type requires an active loop',
        )
    if (delay_opcode := declarations.get('delay')) is not None:
        delay = _start_delay(
            delay_opcode,
            unimplemented,
            one_shot_attack=not release_trigger
            and not allow_control_only_delay
            and result.get('mode') == enums.PlaybackMode.one_shot,
        )
        if delay is not None:
            result['start_delay_seconds'] = delay
    if 'sample_fadeout' in values:
        fade = _number(values['sample_fadeout'], 'sample_fadeout')
        if not 0 <= fade < float('inf'):
            raise ValueError('sample_fadeout must be finite and nonnegative')
        if fade and (result.get('loop') or result.get('play_count')):
            _add_unimplemented(
                unimplemented,
                declarations['sample_fadeout'],
                'Sample end fade with looping or repetition is not implemented',
            )
        else:
            result['end_fade_seconds'] = fade
    start_frame = result.get('start_frame', 0)
    end_frame = result.get('end_frame', metadata.frames)
    assert isinstance(start_frame, int)
    assert isinstance(end_frame, int)
    if start_frame >= metadata.frames:
        raise ValueError(f'Region {index}: offset is beyond the end of the sample')
    if end_frame > metadata.frames:
        raise ValueError(f'Region {index}: end is beyond the end of the sample')
    loop = result.get('loop')
    assert loop is None or isinstance(loop, playback.Loop)
    if loop is not None and (
        loop.start_frame < start_frame or loop.end_frame > end_frame
    ):
        if not reversed_stream:
            raise ValueError(f'Region {index}: loop is outside the playback interval')
        _add_unimplemented(
            unimplemented,
            declarations.get(
                'loop_start' if loop.start_frame < start_frame else 'loop_end',
                declarations.get('loop_mode', declarations['sample']),
            ),
            'Pinned sfizz reverse loop exceeds the native playback interval',
        )
        del result['loop']
        loop = None
    crossfade_opcode = declarations.get('loop_crossfade')
    if (
        loop is not None
        and loop.direction == enums.Direction.forward
        and (reversed_stream or values.get('direction') != 'reverse')
    ):
        seconds = (
            DEFAULT_CROSSFADE_SECONDS
            if crossfade_opcode is None
            else _number(crossfade_opcode.value, 'loop_crossfade')
        )
        if not isfinite(seconds):
            raise ValueError('loop_crossfade must be finite')
        width = pre_entry_crossfade_frames(
            seconds, metadata.sample_rate, loop.start_frame
        )
        if width:
            loop = loop.model_copy(
                update={
                    'crossfade_frames': width,
                    'crossfade_mode': enums.LoopCrossfadeMode.pre_entry,
                }
            )
            result['loop'] = loop
    elif crossfade_opcode is not None:
        _add_unimplemented(
            unimplemented,
            crossfade_opcode,
            'SFZ loop_crossfade requires an active forward loop in the playback stream',
        )
    if reversed_stream:
        result['start_frame'] = metadata.frames - end_frame
        result['end_frame'] = metadata.frames - start_frame
        if loop is not None:
            result['loop'] = loop.model_copy(
                update={
                    'start_frame': metadata.frames - loop.end_frame,
                    'end_frame': metadata.frames - loop.start_frame,
                    'direction': enums.Direction.backward,
                }
            )
    return result


def _processing(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    channels: int,
    unimplemented: list[UnimplementedFeature],
) -> dict[str, object]:
    result: dict[str, object] = {}
    if 'volume' in values:
        volume = _number(values['volume'], 'volume')
        if not isfinite(volume):
            raise ValueError('volume must be finite')
        result['volume_db'] = volume
    if (phase := values.get('phase')) is not None:
        if phase not in ('normal', 'invert'):
            raise ValueError(f'Unsupported SFZ phase: {phase}')
        result['invert_polarity'] = phase == 'invert'
    tuning = _integer(values.get('tune', '0'), 'tune', minimum=-100, maximum=100)
    tuning += 100 * _integer(
        values.get('transpose', '0'), 'transpose', minimum=-127, maximum=127
    )
    if tuning:
        result['tuning_cents'] = tuning
    if 'pan' in values:
        pan = _number(values['pan'], 'pan') / 100
        if not -1 <= pan <= 1:
            raise ValueError('pan must be between -100 and 100')
        if channels == 1:
            result['pan'] = pan
        elif channels == 2:
            result['stereo_balance'] = pan
        elif pan:
            _add_unimplemented(
                unimplemented,
                declarations['pan'],
                'Panning multichannel samples is not implemented',
            )
    return result


def _variation(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    slot_playback: playback.SlotPlayback,
    sample: playback.Slice | None,
    processing_values: dict[str, object],
    response: Literal['diagnose', 'portable_seeded'],
    control_triggered: bool,
    unimplemented: list[UnimplementedFeature],
) -> Variation:
    offset = _integer(
        values.get('offset_random', '0'), 'offset_random', minimum=0, maximum=2**31 - 1
    )
    delay = _number(values.get('delay_random', '0'), 'delay_random')
    gain = _number(values.get('amp_random', '0'), 'amp_random')
    pitch = _number(values.get('pitch_random', '0'), 'pitch_random')
    result: dict[str, float | int] = {}
    for opcode, field, value, lower, upper in (
        ('offset_random', 'offset_frames', offset, 0, 2**31 - 1),
        ('delay_random', 'delay_seconds', delay, 0, 100),
        ('amp_random', 'gain_db', gain, -24, 24),
        ('pitch_random', 'pitch_cents', pitch, -12000, 12000),
    ):
        if not lower <= value <= upper:
            raise ValueError(f'{opcode} must be between {lower} and {upper}')
        if not value:
            continue
        reason = None
        if response == 'diagnose':
            reason = 'SFZ variation requires variation_response="portable_seeded"'
        elif control_triggered or values.get('trigger', 'attack') != 'attack':
            reason = (
                'Seeded SFZ variation is verified only for ordinary note-on regions'
            )
        elif opcode == 'offset_random' and (
            slot_playback.direction == enums.Direction.backward
            or sample is None
            or sample.loop is not None
            or sample.end_frame is None
            or sample.start_frame + offset >= sample.end_frame
        ):
            reason = 'Random offset requires forward unlooped playback within the slice'
        elif opcode == 'delay_random' and (
            slot_playback.mode == enums.PlaybackMode.one_shot
            or delay + (slot_playback.start_delay_seconds or 0) > 100
        ):
            reason = (
                'Random delay requires verified note-off behavior '
                'and a total of at most 100 seconds'
            )
        if reason is not None:
            _add_unimplemented(unimplemented, declarations[opcode], reason)
        elif opcode in ('amp_random', 'pitch_random'):
            target = 'volume_db' if opcode == 'amp_random' else 'tuning_cents'
            base = processing_values.get(target, 0)
            assert isinstance(base, (int, float))
            processing_values[target] = base + value / 2
            result[field] = abs(value) / 2
        else:
            result[field] = value
    return Variation.model_validate(result)


def _equalizer(
    declarations: dict[str, ParsedOpcode],
    rate: float,
    response: Literal['diagnose', 'sfizz_rbj'],
    live_routes: list[tuple[ParsedOpcode, modulation.Route]],
    unimplemented: list[UnimplementedFeature],
) -> tuple[
    list[processing.EqualizerBand], list[modulation.Parameter], list[modulation.Route]
]:
    bands: dict[int, dict[str, ParsedOpcode]] = {}
    for name, declaration in declarations.items():
        if match := EQUALIZER_BAND.fullmatch(name):
            number, field = match.groups()
            bands.setdefault(int(number), {})[field] = declaration
    result: list[processing.EqualizerBand] = []
    parameters: list[modulation.Parameter] = []
    routes: list[modulation.Route] = []
    fill_default = True
    for index, default in enumerate((50, 500, 5000), 1):
        band = bands.pop(index, {})
        name = f'sfz-eq-{index}'
        live = [(d, r) for d, r in live_routes if r.target.name == f'eq-{name}']
        values = {n: d.value for n, d in band.items()}
        frequency = _number(values.get('freq', '0'), f'eq{index}_freq')
        if frequency:
            fill_default = False
        elif fill_default:
            frequency = default
        bandwidth = _number(values.get('bw', '1'), f'eq{index}_bw')
        gain = _number(values.get('gain', '0'), f'eq{index}_gain')
        if not band and not live:
            continue
        if not all(isfinite(n) for n in (frequency, bandwidth, gain)):
            raise ValueError(f'eq{index} parameters must be finite')
        reason = None
        if response == 'diagnose':
            reason = 'SFZ equalizer requires eq_response="sfizz_rbj"'
        elif (band_response := EQ_RESPONSES.get(values.get('type', 'peak'))) is None:
            reason = 'Unsupported SFZ equalizer type'
        elif not -96 <= gain <= 96 or not 0.001 <= bandwidth <= 4:
            reason = 'SFZ equalizer gain or bandwidth is outside the verified range'
        elif not gain and not live and not ({'vel2gain', 'vel2freq'} & values.keys()):
            continue
        elif not 1 <= frequency <= cutoff_limit(rate):
            reason = 'SFZ equalizer frequency is outside the verified output-rate range'
        else:
            width = max(0.01, bandwidth)
            band_routes = []
            for opcode, field, unit, base in (
                ('vel2freq', 'frequency_hz', modulation.Unit.hz, frequency),
                ('vel2gain', 'gain_db', modulation.Unit.db, gain),
            ):
                if (declaration := band.get(opcode)) is None:
                    continue
                depth = _number(declaration.value, declaration.opcode)
                if not depth:
                    continue
                if not eq_velocity_in_range(field, base, depth, width, rate):
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        'SFZ EQ velocity exceeds the verified range',
                    )
                    continue
                route = modulation.Route(
                    name=f'{name}-{opcode}',
                    source='velocity',
                    target=modulation.Target(name=f'eq-{name}', parameter=field),
                    operation=modulation.Operation.add,
                    unit=unit,
                    points=[
                        modulation.Point(input=0, amount=0),
                        modulation.Point(input=1, amount=depth),
                    ],
                )
                band_routes.append(route)
            for declaration, route in live:
                if (
                    route.target.parameter == 'bandwidth_octaves' and bandwidth < width
                ) or eq_parameters(
                    [*band_routes, route], frequency, gain, width, rate
                ) is None:
                    _add_unimplemented(
                        unimplemented,
                        declaration,
                        'Combined SFZ EQ modulation exceeds the verified range',
                    )
                    continue
                band_routes.append(route)
            resolved = eq_parameters(band_routes, frequency, gain, width, rate)
            assert resolved is not None
            parameters.extend(resolved)
            routes.extend(band_routes)
            if not (gain or band_routes):
                continue
            dynamic_width = any(r.target.parameter != 'gain_db' for r in band_routes)
            result.append(
                processing.EqualizerBand(
                    name=name,
                    frequency_hz=frequency,
                    gain_db=min(EQ_MAX_GAIN_DB, gain),
                    resonance=None
                    if dynamic_width
                    else eq_resonance(frequency, width, rate),
                    bandwidth_octaves=width if dynamic_width else None,
                    response=band_response,
                )
            )
        if reason is not None:
            for declaration in (*band.values(), *(d for d, _ in live)):
                _add_unimplemented(unimplemented, declaration, reason)
    for band in bands.values():
        for declaration in band.values():
            _add_unimplemented(
                unimplemented, declaration, 'SFZ EQ supports bands 1 to 3'
            )
    return result, parameters, routes


def _filters(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    output_rate: float,
    filter_response: Literal['diagnose', 'sfizz_rbj'],
    unimplemented: list[UnimplementedFeature],
) -> list[processing.ResonantFilter]:
    result: list[processing.ResonantFilter] = []
    second_names = (
        'fil2_type',
        'cutoff2',
        'resonance2',
        'fil2_keytrack',
        'fil2_keycenter',
        'fil2_veltrack',
    )
    second_declared = any(n in values for n in second_names)
    for index, names in enumerate(
        [('fil_type', 'cutoff', 'resonance'), ('fil2_type', 'cutoff2', 'resonance2')], 1
    ):
        type_name, cutoff_name, resonance_name = names
        tracking_names = (
            (
                'fil_keytrack',
                'fil_keycenter',
                'fil_veltrack',
                'fillfo_freq',
                'fillfo_depth',
                'fillfo_delay',
                'fillfo_fade',
            )
            if index == 1
            else ('fil2_keytrack', 'fil2_keycenter', 'fil2_veltrack')
        )
        filter_type = values.get(type_name, 'lpf_2p')
        cutoff = (
            _number(values[cutoff_name], cutoff_name) if cutoff_name in values else None
        )
        resonance = _number(values.get(resonance_name, '0'), resonance_name)
        if cutoff is not None and (not isfinite(cutoff) or cutoff < 0):
            raise ValueError(f'{cutoff_name} must be finite and nonnegative')
        if not 0 <= resonance <= 40:
            raise ValueError(f'{resonance_name} must be between 0 and 40 dB')
        if filter_type not in FILTER_RESPONSES:
            _add_unimplemented(
                unimplemented,
                declarations[type_name],
                'SFZ filter type has no verified static native equivalent',
            )
            continue
        if cutoff is None:
            authored = [
                declarations[n] for n in (*names, *tracking_names) if n in declarations
            ]
            if not authored and index == 1 and second_declared:
                authored = [declarations[n] for n in second_names if n in declarations]
            if authored:
                _add_unimplemented(
                    unimplemented,
                    authored[0],
                    f'SFZ filter {index} has no explicit cutoff; '
                    'player initialization differs',
                )
            continue
        if cutoff == 0:
            reason = 'SFZ players disagree on cutoff=0 filter behavior'
        elif not 1 <= cutoff <= cutoff_limit(output_rate):
            reason = (
                'SFZ cutoff exceeds the verified unclamped static filter range '
                'at the output sample rate'
            )
        elif filter_response == 'diagnose':
            reason = (
                'SFZ filter requires filter_response="sfizz_rbj" '
                'to accept the verified static response'
            )
        else:
            result.append(
                processing.ResonantFilter(
                    name=f'sfz-filter-{index}',
                    response=FILTER_RESPONSES[filter_type],
                    cutoff_hz=cutoff,
                    q=10 ** (resonance / 20),
                )
            )
            continue
        _add_unimplemented(unimplemented, declarations[cutoff_name], reason)
    return result


def _filter_tracking_modulation(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    filters: list[processing.ResonantFilter],
    mapping: playback.Mapping,
    output_rate: float,
    control_triggered: bool,
    legacy_lfo: modulation.Route | None,
    envelope: envelfo.Envelope | None,
    filter_modulators: dict[str, tuple[ParsedOpcode, modulation.Route]],
    unimplemented: list[UnimplementedFeature],
    *,
    live_depth_declarations: list[ParsedOpcode],
) -> tuple[list[modulation.Parameter], list[modulation.Route]]:
    parameters: list[modulation.Parameter] = []
    routes: list[modulation.Route] = []
    upper = cutoff_limit(output_rate)
    for index, prefix in enumerate(('fil', 'fil2'), 1):
        track_name, center_name = f'{prefix}_keytrack', f'{prefix}_keycenter'
        velocity_name = f'{prefix}_veltrack'
        try:
            tracking = int(values.get(track_name, '0'))
        except ValueError:
            raise ValueError(f'{track_name} must be an integer') from None
        center = _key(values.get(center_name, '60'), center_name)
        try:
            velocity = int(values.get(velocity_name, '0'))
        except ValueError:
            raise ValueError(f'{velocity_name} must be an integer') from None
        filter = next((f for f in filters if f.name == f'sfz-filter-{index}'), None)
        candidates: list[modulation.Route] = []
        for name, amount, source in (
            (track_name, tracking, 'key'),
            (velocity_name, velocity, 'velocity'),
        ):
            if amount == 0:
                continue
            reason = None
            if source == 'key' and not 0 <= amount <= 1200:
                reason = (
                    'SFZ filter key tracking is outside the verified 0-1200 cents range'
                )
            elif source == 'velocity' and not -9600 <= amount <= 9600:
                reason = (
                    'SFZ filter velocity tracking is outside the verified '
                    '-9600-9600 cents range'
                )
            elif control_triggered:
                reason = (
                    'SFZ filter key tracking requires a note key, '
                    'absent on controller triggers'
                    if source == 'key'
                    else 'SFZ filter velocity tracking has no verified '
                    'controller-trigger velocity'
                )
            elif source == 'velocity' and values.get('trigger') in (
                'release',
                'release_key',
            ):
                reason = (
                    'SFZ filter velocity tracking has no verified '
                    'release-trigger velocity'
                )
            if reason is not None:
                _add_unimplemented(unimplemented, declarations[name], reason)
                continue
            if filter is None:
                continue
            points = (
                [
                    modulation.Point(
                        input=k, amount=2 ** (amount * (k - center) / 1200)
                    )
                    for k in range(mapping.lowest_key, mapping.highest_key + 1)
                ]
                if source == 'key'
                else [
                    modulation.Point(input=0, amount=1),
                    modulation.Point(input=1, amount=2 ** (amount / 1200)),
                ]
            )
            if any(not 1 <= filter.cutoff_hz * p.amount <= upper for p in points):
                _add_unimplemented(
                    unimplemented,
                    declarations[name],
                    'SFZ tracked cutoff exceeds the verified unclamped filter range '
                    'for a playable key or note velocity at the output sample rate',
                )
                continue
            candidates.append(
                modulation.Route(
                    name=f'{source}-{filter.name}-cutoff',
                    source=source,
                    target=modulation.Target(
                        name=f'filter-{filter.name}', parameter='cutoff_hz'
                    ),
                    operation=modulation.Operation.multiply,
                    unit=modulation.Unit.ratio,
                    points=points,
                    interpolation=(
                        modulation.Interpolation.linear
                        if source == 'key'
                        else modulation.Interpolation.exponential
                    ),
                )
            )
        if index == 1:
            if envelope is not None and filter is not None:
                depth = float(values['fileg_depth'])
                candidates.append(
                    modulation.Route(
                        name='envelope-filter-cutoff',
                        source='filter-envelope',
                        target=modulation.Target(
                            name=f'filter-{filter.name}', parameter='cutoff_hz'
                        ),
                        operation=modulation.Operation.multiply,
                        unit=modulation.Unit.ratio,
                        interpolation=modulation.Interpolation.exponential,
                        points=[
                            modulation.Point(input=0, amount=1),
                            modulation.Point(input=1, amount=2 ** (depth / 1200)),
                        ],
                    )
                )
            if legacy_lfo is not None:
                candidates.append(legacy_lfo)
        if filter is None:
            continue
        extra = [
            r
            for _, r in filter_modulators.values()
            if r.target.name == f'filter-{filter.name}'
        ]
        candidates.extend(r for r in extra if r.target.parameter == 'cutoff_hz')
        resonance = [r for r in extra if r.target.parameter == 'q']
        for group, base, floor, ceiling, unit, label in (
            (candidates, filter.cutoff_hz, 1, upper, modulation.Unit.hz, 'cutoff'),
            (resonance, filter.q, 0.001, 1000, modulation.Unit.ratio, 'resonance'),
        ):
            if not group:
                continue
            low = high = base
            for route in group:
                low *= min(p.amount for p in route.points)
                high *= max(p.amount for p in route.points)
            if not floor <= low <= high <= ceiling:
                for route in group:
                    name = (
                        track_name
                        if route.source == 'key'
                        else velocity_name
                        if route.source == 'velocity'
                        else 'fileg_depth'
                        if route.source == 'filter-envelope'
                        else 'fillfo_depth'
                    )
                    affected = (
                        live_depth_declarations
                        if route.source == 'filter-lfo' and live_depth_declarations
                        else [
                            filter_modulators[route.name][0]
                            if route.name in filter_modulators
                            else declarations[name]
                        ]
                    )
                    for declaration in affected:
                        _add_unimplemented(
                            unimplemented,
                            declaration,
                            f'Combined SFZ {label} modulation exceeds the verified '
                            'unclamped filter range; retaining only the static filter',
                        )
                continue
            parameters.append(
                modulation.Parameter(
                    target=group[0].target,
                    unit=unit,
                    scope=Scope.voice,
                    minimum=min(base, low),
                    maximum=max(base, high),
                    default=base,
                )
            )
            routes.extend(group)
    return parameters, routes


def _filter_lfo_modulation(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    filter: processing.ResonantFilter | None,
    upper: float,
    control_triggered: bool,
    response: FilterLfoResponse,
    unimplemented: list[UnimplementedFeature],
    *,
    allow_zero_rate: bool,
    allow_zero_depth: bool,
) -> modulation.Route | None:
    settings = {
        n: _number(values.get(n, '0'), n)
        for n in ('fillfo_freq', 'fillfo_depth', 'fillfo_delay', 'fillfo_fade')
    }
    bounds = {
        'fillfo_freq': (0, 20),
        'fillfo_depth': (-1200, 1200),
        'fillfo_delay': (0, 100),
        'fillfo_fade': (0, 100),
    }
    invalid = False
    for name, value in settings.items():
        if not isfinite(value):
            raise ValueError(f'{name} must be finite')
        low, high = bounds[name]
        if not low <= value <= high:
            _add_unimplemented(
                unimplemented,
                declarations[name],
                f'{name} is outside the verified {low}-{high} range',
            )
            invalid = True
    if (
        invalid
        or (settings['fillfo_depth'] == 0 and not allow_zero_depth)
        or (settings['fillfo_freq'] == 0 and not allow_zero_rate)
    ):
        return None
    reason = None
    if control_triggered or values.get('trigger', 'attack') != 'attack':
        reason = (
            'SFZ filter LFO supports only ordinary note-on triggers in this profile'
        )
    elif response == 'diagnose':
        reason = (
            'SFZ filter LFO requires filter_lfo_response="sfizz_parabolic" '
            'or filter_lfo_response="sfizz_triangle", "sfizz_waveforms", '
            'or "portable_seeded" '
            'to select its waveform'
        )
    if reason is not None:
        if declaration := declarations.get('fillfo_depth'):
            _add_unimplemented(unimplemented, declaration, reason)
        return None
    if filter is None:
        return None
    depth = settings['fillfo_depth']
    route = legacy_lfo_depth_route('fillfo', depth)
    if any(not 1 <= filter.cutoff_hz * p.amount <= upper for p in route.points):
        _add_unimplemented(
            unimplemented,
            declarations['fillfo_depth'],
            'SFZ filter LFO cutoff exceeds the verified unclamped filter range',
        )
        return None
    return route


def _control_trigger(
    region: ParsedRegion,
    values: dict[str, str],
    pitch_keycenter: int,
    articulations: selection.Articulations | None,
    unimplemented: list[UnimplementedFeature],
    *,
    playback_mode: str | None,
    sfizz_changes: bool,
    allow_wheel_bend: bool,
    allow_cc_fades: bool,
    seeded_variation: bool,
) -> selection.ControlTrigger | None:
    declarations: list[ParsedOpcode] = []
    ranges: dict[int, dict[str, int]] = {}
    for opcode in region.opcodes:
        if match := CONTROLLER_TRIGGER.fullmatch(opcode.opcode):
            edge, controller = match.groups()
            number = int(controller)
            if number > POLYPHONIC_PRESSURE_CC:
                _add_unimplemented(
                    unimplemented,
                    opcode,
                    'This extended SFZ trigger has no MIDI event binding',
                )
                return None
            ranges.setdefault(number, {})[edge] = _integer(
                opcode.value, opcode.opcode, minimum=-1, maximum=127
            )
            declarations.append(opcode)
    control_only = values.get('key') == '-1'
    switches = {'sw_last', 'sw_lolast', 'sw_hilast', 'sw_down', 'sw_up'} & values.keys()
    reason = None
    if (
        PITCH_BEND_CC in ranges
        and not _disabled_pitch_bend(values)
        and not (allow_wheel_bend and ('bend_up' in values or 'bend_down' in values))
    ):
        reason = (
            'SFZ pitch-wheel triggers require disabled pitch bending or an explicit '
            'bend range with the sfizz_symmetric or portable_ramp pitch bend profile'
        )
    elif not sfizz_changes and ranges.keys() & {
        CHANNEL_PRESSURE_CC,
        POLYPHONIC_PRESSURE_CC,
    }:
        reason = 'SFZ pressure triggers require the sfizz_changes profile'
    elif POLYPHONIC_PRESSURE_CC in ranges and control_only:
        reason = 'SFZ polyphonic pressure triggers require a playable key range'
    elif len(ranges) != 1 and not sfizz_changes:
        reason = 'Multiple SFZ triggering controllers require the sfizz_changes profile'
    elif 'trigger' in values and (control_only or values['trigger'] != 'attack'):
        reason = 'SFZ controller trigger combined with explicit trigger is not defined'
    elif not control_only and not sfizz_changes:
        reason = (
            'SFZ controller trigger requires explicit key=-1 to disable note selection'
        )
    elif playback_mode != 'one_shot' and not (
        sfizz_changes
        and playback_mode in ('no_loop', 'loop_continuous', 'loop_sustain')
    ):
        reason = (
            'SFZ controller trigger requires explicit one-shot playback '
            'or an explicit supported loop mode with sfizz_changes'
        )
    elif switches and (not sfizz_changes or articulations is None):
        reason = (
            'SFZ controller switches require a shared consumed range with sfizz_changes'
        )
    elif ('lorand' in values or 'hirand' in values) and not (
        sfizz_changes and seeded_variation
    ):
        reason = (
            'SFZ controller random ranges require sfizz_changes and '
            'variation_response="portable_seeded"'
        )
    elif control_only and (
        _integer(
            values.get('pitch_keytrack', '100'),
            'pitch_keytrack',
            minimum=-1200,
            maximum=1200,
        )
        != 0
        or _number(values.get('amp_veltrack', '100'), 'amp_veltrack') != 0
    ):
        reason = (
            'SFZ controller trigger requires explicit '
            'pitch_keytrack=0 and amp_veltrack=0'
        )
    elif (
        any(
            control_only
            and n in ('lokey', 'hikey', 'lovel', 'hivel')
            or n.startswith('seq_')
            and not sfizz_changes
            or n.startswith('sw_')
            and (
                not sfizz_changes
                or n
                not in switches | {'sw_previous', 'sw_lokey', 'sw_hikey', 'sw_default'}
            )
            or n.startswith('ampeg_vel2')
            or n.startswith(('xfin_', 'xfout_'))
            and not (
                sfizz_changes
                and (
                    allow_cc_fades
                    and CONTROLLER_CROSSFADE.fullmatch(n)
                    or not control_only
                    and n.endswith(('_lokey', '_hikey', '_lovel', '_hivel'))
                )
            )
            or not control_only
            and (
                'vel2' in n
                or 'velto' in n
                or n.endswith('_veltrack')
                and n not in ('amp_veltrack', 'pitch_veltrack')
                or n.endswith('_keytrack')
                and n not in ('amp_keytrack', 'pitch_keytrack')
            )
            for n in values
        )
        or not control_only
        and _integer(
            values.get('pitch_keytrack', '100'),
            'pitch_keytrack',
            minimum=-1200,
            maximum=1200,
        )
        not in (0, 100)
        or _number(values.get('amp_keytrack', '0'), 'amp_keytrack')
        or _integer(
            values.get('pitch_veltrack', '0'),
            'pitch_veltrack',
            minimum=-9600,
            maximum=9600,
        )
    ):
        reason = (
            'SFZ controller trigger has note-dependent or unverified selection behavior'
        )
    if (
        reason is None
        and not sfizz_changes
        and any(len(r) != 2 for r in ranges.values())
    ):
        reason = 'SFZ controller trigger requires both explicit range endpoints'
    if reason is None and any(-1 in r.values() for r in ranges.values()):
        reason = (
            'Unassigned SFZ controller trigger endpoints have no native trigger mapping'
        )
    if reason is not None:
        for opcode in declarations:
            _add_unimplemented(unimplemented, opcode, reason)
        return None
    mapped_controls = {
        64: 'sustain',
        PITCH_BEND_CC: 'pitch-bend',
        CHANNEL_PRESSURE_CC: 'channel-pressure',
        POLYPHONIC_PRESSURE_CC: 'key-pressure',
    }
    primary, *additional = (
        selection.ControlCondition(
            control=mapped_controls.get(n, f'cc-{n}'),
            minimum_value=r.get('lo', 0) / 127,
            maximum_value=(
                pitch_wheel_trigger_maximum(r.get('hi', 127))
                if n == PITCH_BEND_CC
                else r.get('hi', 127) / 127
            ),
        )
        for n, r in ranges.items()
    )
    return selection.ControlTrigger(
        control=primary.control,
        minimum_value=primary.minimum_value,
        maximum_value=primary.maximum_value,
        pitch_hz=440.0 * 2 ** ((pitch_keycenter - 69) / 12),
        velocity=1,
        additional_ranges=additional,
        value_change_only=sfizz_changes,
    )


def _trigger(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    unimplemented: list[UnimplementedFeature],
) -> enums.TriggerKind | None:
    value = values.get('trigger')
    if value in (None, 'attack'):
        return None
    if value == 'release':
        return enums.TriggerKind.logical_release
    if value == 'release_key':
        return enums.TriggerKind.release
    if value in ('first', 'legato'):
        _add_unimplemented(
            unimplemented,
            declarations['trigger'],
            f'trigger={value} is not implemented',
        )
        return None
    raise ValueError(f'Unsupported SFZ trigger: {value}')


def _disabled_pitch_bend(values: dict[str, str]) -> bool:
    return (
        _number(values.get('bend_up', '200'), 'bend_up') == 0
        and _number(values.get('bend_down', '-200'), 'bend_down') == 0
        and 'bend_step' not in values
        and 'bend_smooth' not in values
    )


def _pitch_bend(
    values: dict[str, str],
    declarations: dict[str, ParsedOpcode],
    midi_available: bool,
    control_triggered: bool,
    response: Literal['diagnose', 'sfizz_symmetric', 'portable_ramp'],
    unimplemented: list[UnimplementedFeature],
) -> tuple[modulation.Route, Fraction] | None:
    names = [
        n for n in ('bend_up', 'bend_down', 'bend_step', 'bend_smooth') if n in values
    ]
    if not names:
        return None
    up = _number(values.get('bend_up', '200'), 'bend_up')
    down = _number(values.get('bend_down', '-200'), 'bend_down')
    step = _number(values.get('bend_step', '1'), 'bend_step')
    try:
        smooth = int(values.get('bend_smooth', '0'))
    except ValueError:
        smooth = -1
    reason = None
    if not -12000 <= up <= 12000 or not -12000 <= down <= 12000:
        reason = 'SFZ pitch bend is outside the verified -12000 to 12000 cents range'
    elif not isfinite(step) or step < 1:
        reason = 'SFZ bend step must be a finite value of at least one cent'
    elif step > 1 and response != 'portable_ramp':
        reason = 'SFZ stepped pitch bend requires pitch_bend_response="portable_ramp"'
    elif not 0 <= smooth <= 65535:
        reason = 'SFZ bend smoothing must be an integer from 0 to 65535 milliseconds'
    elif smooth and response != 'portable_ramp':
        reason = 'SFZ bend smoothing requires pitch_bend_response="portable_ramp"'
    elif not midi_available:
        reason = 'SFZ pitch bend requires a shared MIDI channel binding request'
    elif response == 'diagnose':
        reason = (
            'SFZ pitch bend requires pitch_bend_response="sfizz_symmetric" '
            'to accept its negative-endpoint convention'
        )
    elif control_triggered or values.get('trigger', 'attack') != 'attack':
        reason = 'SFZ pitch bend supports only ordinary note-on regions in this profile'
    if reason is not None:
        for name in names:
            _add_unimplemented(unimplemented, declarations[name], reason)
        return None
    route = modulation.Route(
        name='pitch-bend',
        source='pitch-bend',
        target=modulation.Target(name='processing', parameter='tuning_cents'),
        operation=modulation.Operation.add,
        unit=modulation.Unit.cents,
        points=stepped_bend_points(up, down, step)
        if step > 1
        else [
            modulation.Point(input=-1, amount=down),
            modulation.Point(input=-8191 / 8192, amount=down),
            modulation.Point(input=0, amount=0),
            modulation.Point(input=1, amount=up),
        ],
        interpolation=modulation.Interpolation.step
        if step > 1
        else modulation.Interpolation.linear,
    )
    return route, Fraction(smooth, 1000)


def _continuous_cc(
    declarations: list[ParsedOpcode],
    midi_available: bool,
    responses: dict[str, Literal['diagnose', 'portable_ramp', 'sfizz_callback']],
    custom_curves: dict[int, list[float] | None],
    filters: set[str],
    spatial_targets: dict[str, str],
    unimplemented: list[UnimplementedFeature],
    *,
    key_pressure_response: DirectKeyPressureResponse,
    ordinary_attack: bool,
    unison: bool,
    oscillator_pair: bool,
) -> list[tuple[ParsedOpcode, modulation.Route, processing.ControlBinding]]:
    groups: dict[tuple[str, int], dict[str, ParsedOpcode]] = {}
    for declaration in declarations:
        if match := CONTINUOUS_CC.fullmatch(declaration.opcode):
            target, field, number = match.groups()
            target = CONTINUOUS_CC_ALIASES.get(target, target)
            groups.setdefault((target, int(number)), {})[
                'oncc' if field == 'cc' else field
            ] = declaration
    result: list[tuple[ParsedOpcode, modulation.Route, processing.ControlBinding]] = []
    for (target, number), group in sorted(groups.items()):
        direct_pressure = target in DIRECT_PRESSURE_TARGETS
        channel_pressure = direct_pressure and number == CHANNEL_PRESSURE_CC
        key_pressure = direct_pressure and number == POLYPHONIC_PRESSURE_CC
        callback_pressure = key_pressure and key_pressure_response == 'sfizz_callback'
        callback_cc = 0 <= number <= 127 and responses[target] == 'sfizz_callback'
        ratio = CONTROLLER_RATIOS.get(target)
        amplitude = target == 'amplitude'
        pair_depth = target == 'oscillator_mod_depth'
        pair_detune = oscillator_pair and target == 'oscillator_detune'
        spatial = target in STEREO_TARGETS
        percent = amplitude or spatial or pair_depth
        multiply = ratio is not None or amplitude or pair_depth
        eq_band, _, eq_field = target.partition('_')
        eq = EQ_FIELDS.get(eq_field)
        if eq is None:
            low, high, unit, limit = CONTROLLER_DEPTHS[target]
        else:
            _, _, limit, unit = eq
            low, high = -limit, limit
        filter_name = (
            f'sfz-filter-{2 if target.endswith("2") else 1}'
            if target.startswith(('cutoff', 'resonance'))
            else None
        )
        values = {n: d.value for n, d in group.items()}
        depth = _number(values.get('oncc', '0'), f'{target}_oncc{number}')
        step = _number(values.get('stepcc', '0'), f'{target}_stepcc{number}')
        try:
            curve = int(values.get('curvecc', '0'))
            smooth = int(values.get('smoothcc', '0'))
        except ValueError:
            curve = smooth = -1
        reason = None
        if target == 'oscillator_detune' and not (unison or oscillator_pair):
            reason = (
                'SFZ oscillator detune CC requires a portable periodic '
                'unison or oscillator pair'
            )
        elif pair_depth and not oscillator_pair:
            reason = 'SFZ oscillator modulation depth CC requires an oscillator pair'
        elif key_pressure and key_pressure_response == 'diagnose':
            reason = (
                'Pinned sfizz CC130 shares pressure from the first requesting voice '
                'across the render block. Use '
                'direct_key_pressure_response="sfizz_callback" for callback timing '
                'or "portable_step" for event timing'
            )
        elif responses[target] == 'diagnose':
            profile = (
                'eq'
                if eq
                else 'filter'
                if filter_name
                else 'pan'
                if spatial
                else 'pitch'
                if target == 'oscillator_detune'
                else 'amplitude'
                if pair_depth
                else target
            )
            reason = f'SFZ {target} CC requires {profile}_cc_response="portable_ramp"'
            if 0 <= number <= 127:
                reason += ' or "sfizz_callback"'
        elif not midi_available and channel_pressure:
            reason = (
                'SFZ channel pressure CC129 requires a shared MIDI channel binding '
                'request'
            )
        elif not midi_available:
            reason = f'SFZ {target} CC requires a shared MIDI channel binding request'
        elif key_pressure and not ordinary_attack:
            reason = 'SFZ CC130 requires an ordinary note-on region'
        elif not (channel_pressure or key_pressure or 0 <= number <= 127):
            reason = f'SFZ {target} CC requires a standard 7-bit MIDI controller'
        elif channel_pressure and group.keys() - {'oncc'}:
            reason = f'SFZ channel pressure CC129 requires a plain {target} depth'
        elif spatial and target not in spatial_targets:
            reason = (
                f'SFZ {target} CC requires the matching source layout routed to one '
                'stereo pair'
            )
        elif filter_name is not None and filter_name not in filters:
            reason = f'SFZ {target} CC requires a supported static filter'
        elif not low <= depth <= high:
            reason = f'SFZ {target} CC depth must be between {low} and {high} {unit}'
        elif not 0 <= curve <= 255 or (
            curve in custom_curves and custom_curves[curve] is None
        ):
            reason = f'SFZ {target} CC references an invalid curve'
        elif not 0 <= smooth <= 65535:
            reason = f'SFZ {target} CC smoothing must be 0 to 65535 whole milliseconds'
        elif not isfinite(step) or step < 0:
            reason = f'SFZ {target} CC step must be finite and nonnegative'
        elif any(
            abs(depth * level) > limit for level in custom_curves.get(curve) or []
        ):
            reason = f'SFZ {target} CC curve exceeds the native parameter range'
        if reason:
            for declaration in group.values():
                _add_unimplemented(unimplemented, declaration, reason)
            continue
        if not (depth or amplitude or pair_depth or callback_pressure):
            continue
        declaration = group.get('oncc') or next(iter(group.values()))
        curve_index = curve if curve <= 6 else 0
        levels = custom_curves.get(curve)
        callback = None
        if callback_pressure or callback_cc:
            try:
                normalized = callback_pressure_step(
                    depth, step, percent=callback_cc and percent
                )
            except OverflowError:
                _add_unimplemented(
                    unimplemented,
                    declaration,
                    f'Callback CC{number} step exceeds binary32',
                )
                continue
            callback = processing.CallbackControlResponse(
                points=callback_cc_curve(curve_index, levels)
                if callback_cc
                else [p.amount for p in controller_points(1, curve_index, levels)],
                step=normalized,
                key_pressure_group=f'sfz-curve-{curve}' if callback_pressure else None,
            )
            points = callback_pressure_points(callback, depth, ratio, percent)
        else:
            points = controller_points(
                depth,
                curve_index,
                levels,
                ratio=ratio,
                step=step,
                percent=percent,
            )
        name = f'{target}-cc-{number}'
        if eq is not None:
            address = modulation.Target(
                name=f'eq-sfz-eq-{eq_band[2:]}', parameter=eq[0]
            )
        elif spatial:
            address = modulation.Target(
                name='processing', parameter=spatial_targets[target]
            )
        elif pair_depth or pair_detune:
            address = modulation.Target(
                name='oscillator-pair',
                parameter='depth_scale' if pair_depth else 'detune_cents',
            )
        elif filter_name is None:
            address = modulation.Target(
                name='processing',
                parameter='amplitude' if ratio or amplitude else 'tuning_cents',
            )
        else:
            address = modulation.Target(
                name=f'filter-{filter_name}',
                parameter='q' if target.startswith('resonance') else 'cutoff_hz',
            )
        result.append(
            (
                declaration,
                modulation.Route(
                    name=name,
                    source=name,
                    target=address,
                    operation=modulation.Operation.multiply
                    if multiply
                    else modulation.Operation.add,
                    unit=eq[1]
                    if eq is not None
                    else modulation.Unit.normalized
                    if spatial
                    else modulation.Unit.ratio
                    if multiply
                    else modulation.Unit.cents,
                    points=points,
                    interpolation=modulation.Interpolation.exponential
                    if ratio
                    else modulation.Interpolation.linear,
                ),
                processing.ControlBinding(
                    name=name,
                    control='channel-pressure'
                    if channel_pressure
                    else 'key-pressure'
                    if key_pressure
                    else 'sustain'
                    if number == 64
                    else f'cc-{number}',
                    smoothing=Fraction(smooth, 1000),
                    callback=callback,
                ),
            )
        )
    return result


def _velocity_modulation(values: dict[str, str]) -> modulation.Route | None:
    tracking = _number(values.get('amp_veltrack', '100'), 'amp_veltrack')
    if not -100 <= tracking <= 100:
        raise ValueError('amp_veltrack must be between -100 and 100')
    if tracking == 0:
        return None

    specified: dict[int, float] = {}
    for opcode, value in values.items():
        if match := AMP_VELOCITY_CURVE.fullmatch(opcode):
            velocity = int(match.group(1))
            if velocity > 127:
                raise ValueError(f'{opcode} velocity must be between 0 and 127')
            amount = _number(value, opcode)
            if not 0 <= amount <= 1:
                raise ValueError(f'{opcode} must be between 0 and 1')
            specified[velocity] = amount

    if specified:
        specified.setdefault(0, 0.0)
        specified.setdefault(127, 1.0)
        curve = _interpolated_velocity_curve(specified)
    else:
        curve = [(v / 127) ** 2 for v in range(128)]

    proportion = abs(tracking) / 100
    gains = (
        [1 - proportion * (1 - a) for a in curve]
        if tracking > 0
        else [proportion * (1 - a) for a in curve]
    )
    return modulation.Route(
        name='velocity-amplitude',
        source='velocity',
        unit=modulation.Unit.ratio,
        target=modulation.Target(name='processing', parameter='amplitude'),
        operation=modulation.Operation.multiply,
        points=[modulation.Point(input=v / 127, amount=a) for v, a in enumerate(gains)],
    )


def _key_amplitude_modulation(values: dict[str, str]) -> modulation.Route | None:
    center = _key(values.get('amp_keycenter', '60'), 'amp_keycenter')
    tracking = _number(values.get('amp_keytrack', '0'), 'amp_keytrack')
    if not -96 <= tracking <= 12:
        raise ValueError('amp_keytrack must be between -96 and 12')
    if not tracking:
        return None
    return modulation.Route(
        name='key-amplitude',
        source='key',
        target=modulation.Target(name='processing', parameter='volume_db'),
        operation=modulation.Operation.add,
        unit=modulation.Unit.db,
        points=[
            modulation.Point(input=key, amount=(key - center) * tracking)
            for key in (0, 127)
        ],
    )


def _key_pitch_modulation(tracking: int, center: int) -> modulation.Route | None:
    if tracking in (0, 100):
        return None
    return modulation.Route(
        name='key-pitch',
        source='key',
        target=modulation.Target(name='processing', parameter='tuning_cents'),
        operation=modulation.Operation.add,
        unit=modulation.Unit.cents,
        points=[
            modulation.Point(input=key, amount=(key - center) * (tracking - 100))
            for key in (0, 127)
        ],
    )


def _velocity_pitch_modulation(values: dict[str, str]) -> modulation.Route | None:
    tracking = _integer(
        values.get('pitch_veltrack', '0'),
        'pitch_veltrack',
        minimum=-9600,
        maximum=9600,
    )
    if not tracking:
        return None
    return modulation.Route(
        name='velocity-pitch',
        source='velocity',
        target=modulation.Target(name='processing', parameter='tuning_cents'),
        operation=modulation.Operation.add,
        unit=modulation.Unit.cents,
        points=[
            modulation.Point(input=0, amount=0),
            modulation.Point(input=1, amount=tracking),
        ],
    )


def _velocity_envelope_times(
    values: dict[str, str], definition: envelfo.Envelope
) -> list[tuple[str, float, float]]:
    result: list[tuple[str, float, float]] = []
    for name, phase, index in (
        ('delay', 'on', 0),
        ('attack', 'on', 1),
        ('hold', 'on', 2),
        ('decay', 'on', 3),
        ('release', 'release', 0),
    ):
        opcode = f'ampeg_vel2{name}'
        if opcode not in values:
            continue
        parts = definition.segments if phase == 'on' else definition.release
        segment = parts[index]
        amount = _number(values[opcode], opcode)
        if not -100 <= amount <= 100:
            raise ValueError(f'{opcode} must be between -100 and 100')
        if isinstance(segment, ExponentialApproach):
            base = _number(values.get('ampeg_release', '0.001'), 'ampeg_release')
            parameter = f'{phase}-{index}-time_constant'
        else:
            assert isinstance(segment, segments.Segment)
            base = float(segment.duration)
            parameter = f'{phase}-{index}-duration'
        if base + amount < 0:
            raise ValueError(f'{opcode} makes envelope duration negative')
        if isinstance(segment, ExponentialApproach):
            base /= 9
            amount /= 9
        result.append((parameter, base, amount))
    return result


def _crossfades(
    values: dict[str, str],
    *,
    mixed_mapping: playback.Mapping | None,
) -> list[crossfade.KeyCrossfade]:
    result: list[crossfade.KeyCrossfade] = []
    for source, suffix in (
        (enums.CrossfadeInput.key, 'key'),
        (enums.CrossfadeInput.velocity, 'vel'),
    ):
        curve_value = values.get(
            f'xf_{suffix}curve', 'power' if mixed_mapping is not None else 'gain'
        )
        if curve_value not in ('gain', 'power'):
            raise ValueError(f'Unsupported xf_{suffix}curve: {curve_value}')
        if curve_value == 'gain':
            curve = enums.FadeCurve.linear
        elif mixed_mapping is not None:
            curve = enums.FadeCurve.square_root
        else:
            curve = enums.FadeCurve.equal_power
        for direction, prefix in (
            (enums.FadeDirection.fade_in, 'xfin'),
            (enums.FadeDirection.fade_out, 'xfout'),
        ):
            low_opcode, high_opcode = f'{prefix}_lo{suffix}', f'{prefix}_hi{suffix}'
            low, high = values.get(low_opcode), values.get(high_opcode)
            if low is None and high is None:
                continue
            if low is None or high is None:
                if mixed_mapping is None:
                    raise ValueError(
                        f'{low_opcode} and {high_opcode} are required together'
                    )
                default = '0' if direction == enums.FadeDirection.fade_in else '127'
                low = default if low is None else low
                high = default if high is None else high
            start = (
                _key(low, low_opcode)
                if source == enums.CrossfadeInput.key
                else _velocity(low, low_opcode)
            )
            end = (
                _key(high, high_opcode)
                if source == enums.CrossfadeInput.key
                else _velocity(high, high_opcode)
            )
            if mixed_mapping is not None:
                if (
                    source == enums.CrossfadeInput.velocity
                    and direction == enums.FadeDirection.fade_out
                    and end == 1
                ):
                    if start >= 126 / 127:
                        continue
                    end = SFIZZ_VELOCITY_OUT_MAXIMUM
                if direction == enums.FadeDirection.fade_in and start >= end:
                    if source == enums.CrossfadeInput.velocity:
                        end = start
                    elif start <= mixed_mapping.lowest_key:
                        continue
                    else:
                        # The last silent key and first audible key are adjacent.
                        start, end = start - 1, start
                elif direction == enums.FadeDirection.fade_out and start >= end:
                    if start == end or source == enums.CrossfadeInput.velocity:
                        continue
                    # sfizz subtracts the key endpoints in an unsigned 8-bit span.
                    end += 256
            result.append(
                crossfade.KeyCrossfade(
                    input=source,
                    direction=direction,
                    start=start,
                    end=end,
                    curve=curve,
                )
            )
    return result


def _controller_crossfades(
    declarations: dict[str, ParsedOpcode],
    response: CcCrossfadeResponse,
    midi_available: bool,
    unimplemented: list[UnimplementedFeature],
) -> tuple[
    list[crossfade.ControlCrossfade],
    list[tuple[modulation.Route, processing.ControlBinding]],
]:
    curve = declarations.get('xf_cccurve')
    if curve is not None and curve.value not in ('gain', 'power'):
        raise ValueError(f'Unsupported xf_cccurve: {curve.value}')
    endpoints: dict[tuple[str, int], dict[str, ParsedOpcode]] = {}
    for name, declaration in declarations.items():
        if match := CONTROLLER_CROSSFADE.fullmatch(name):
            direction, bound = match.group(1).split('_')
            endpoints.setdefault((direction, int(match.group(2))), {})[bound] = (
                declaration
            )
    result: list[crossfade.ControlCrossfade] = []
    routes: list[tuple[modulation.Route, processing.ControlBinding]] = []
    for (direction, number), pair in endpoints.items():
        bounds = {
            n: _integer(d.value, d.opcode, minimum=0, maximum=127)
            for n, d in pair.items()
        }
        reason = None
        if response == 'sfizz_endpoints':
            if not midi_available:
                reason = (
                    'SFZ CC crossfade requires a shared MIDI channel binding request'
                )
        elif len(bounds) != 2 or bounds['lo'] >= bounds['hi']:
            reason = 'SFZ CC crossfade requires two explicit increasing endpoints'
        elif not midi_available:
            reason = 'SFZ CC crossfade requires a shared MIDI channel binding request'
        elif curve is None or curve.value != 'gain':
            reason = 'SFZ CC power crossfade has no verified native gain law'
        elif response == 'diagnose':
            reason = 'SFZ CC crossfade requires cc_crossfade_response="portable_ramp"'
        if reason is not None:
            for declaration in pair.values():
                _add_unimplemented(unimplemented, declaration, reason)
            continue
        control = 'sustain' if number == 64 else f'cc-{number}'
        if response == 'sfizz_endpoints':
            incoming = direction == 'xfin'
            default = 0 if incoming else 127
            start = bounds.get('lo', default)
            stored_end = min(127, bounds['hi'] + 1) if 'hi' in bounds else default
            points, interpolation = cc_fade_points(
                incoming, start, stored_end - 1, curve is None or curve.value == 'power'
            )
            name = f'cc-{direction}-{number}'
            routes.append(
                (
                    modulation.Route(
                        name=name,
                        source=name,
                        target=modulation.Target(
                            name='processing', parameter='amplitude'
                        ),
                        unit=modulation.Unit.ratio,
                        operation=modulation.Operation.multiply,
                        points=points,
                        interpolation=interpolation,
                    ),
                    processing.ControlBinding(name=name, control=control),
                )
            )
            continue
        result.append(
            crossfade.ControlCrossfade(
                input=enums.CrossfadeInput.control,
                control=control,
                direction=(
                    enums.FadeDirection.fade_in
                    if direction == 'xfin'
                    else enums.FadeDirection.fade_out
                ),
                start=bounds['lo'] / 127,
                end=bounds['hi'] / 127,
            )
        )
    return result, routes


def _interpolated_velocity_curve(points: dict[int, float]) -> list[float]:
    result = [0.0] * 128
    ordered = sorted(points.items())
    pairs = zip(ordered, ordered[1:], strict=False)
    for (start, start_value), (end, end_value) in pairs:
        for velocity in range(start, end + 1):
            fraction = (velocity - start) / (end - start)
            result[velocity] = start_value + fraction * (end_value - start_value)
    return result


def _key(value: str, opcode: str) -> int:
    try:
        key = int(value)
    except ValueError:
        if (match := NOTE.fullmatch(value)) is None:
            raise ValueError(f'Invalid {opcode}: {value}') from None
        name, accidental, octave = match.groups()
        key = 12 * (int(octave) + 1) + NOTES[name.lower()]
        key += {'': 0, '#': 1, 'b': -1}[accidental]
    if not 0 <= key <= 127:
        raise ValueError(f'{opcode} must be between 0 and 127')
    return key


def _velocity(value: str, opcode: str) -> float:
    return _integer(value, opcode, minimum=0, maximum=127) / 127


def _integer(
    value: str, opcode: str, *, minimum: int, maximum: int | None = None
) -> int:
    try:
        result = int(value)
    except ValueError:
        raise ValueError(f'{opcode} must be an integer: {value}') from None
    if result < minimum or maximum is not None and result > maximum:
        limit = (
            f'{minimum} to {maximum}' if maximum is not None else f'at least {minimum}'
        )
        raise ValueError(f'{opcode} must be {limit}')
    return result


def _number(value: str, opcode: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise ValueError(f'{opcode} must be numeric: {value}') from None


def _group(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        number = int(value)
    except ValueError:
        raise ValueError(f'SFZ group must be an integer: {value}') from None
    if not -(2**31) <= number < 2**31:
        raise ValueError('SFZ group must fit in a signed 32-bit integer')
    return f'sfz-group-{number}' if number else None
