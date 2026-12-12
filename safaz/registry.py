"""SFZ v1/v2 support catalog and diagnostics.

Opcode names and versions follow sfzformat.com at source revision
2f933f593895f92dcc2fc78a1ca4110158250272 (CC0-1.0).
"""

import re
from enum import StrEnum, auto
from typing import Literal

LfoControlInput = int | Literal['chanaft', 'polyaft']
PITCH_BEND_CC = 128
CHANNEL_PRESSURE_CC = 129
POLYPHONIC_PRESSURE_CC = 130
PEDAL_RESERVED_CCS = frozenset({7, 10, 11})
PRESSURE_CCS: dict[Literal['chanaft', 'polyaft'], int] = {
    'chanaft': CHANNEL_PRESSURE_CC,
    'polyaft': POLYPHONIC_PRESSURE_CC,
}
DIRECT_PRESSURE_TARGETS = ('pitch', 'volume', 'amplitude', 'pan')


class Support(StrEnum):
    supported = auto()
    asset_metadata = auto()
    new_model = auto()
    controller_binding = auto()
    ambiguous = auto()
    vendor_extension = auto()


def opcode_support(name: str) -> tuple[Support, str | None, str | None]:
    """Classify a concrete opcode and return support, version, and category."""
    if LOOP_POINT_CC.fullmatch(name[:-1] + '0' if name.endswith('N') else name):
        standard = (
            'loop_startccN' if name.startswith('loop_start') else 'loop_lengthccN'
        )
        version, category = STANDARD_OPCODES[standard]
        return Support.controller_binding, version, category
    canonical = OPCODE_ALIASES.get(name, name)
    entry = STANDARD_OPCODES.get(name)
    if entry is None:
        entry = next(
            (STANDARD_OPCODES[k] for k, p in TEMPLATES.items() if p.fullmatch(name)),
            None,
        )
    version, category = entry if entry is not None else (None, None)
    continuous_cc = (
        CONTINUOUS_CC.fullmatch(
            'eq1_' + canonical[4:-1] + '0'
            if canonical.startswith('eqN_') and canonical.endswith('X')
            else canonical[:-1] + '0'
            if canonical.endswith('N')
            else canonical
        )
        is not None
    )
    lfo_control = lfo_parameter_control(canonical) is not None
    if SAMPLE_WINDOW_CC.fullmatch(canonical.replace('N', '0')):
        return Support.controller_binding, version, category
    if (
        canonical in PARSABLE_OPCODES
        or CONTROLLER_CONDITION.fullmatch(canonical)
        or CONTROLLER_TRIGGER.fullmatch(canonical)
        or CONTROLLER_CROSSFADE.fullmatch(canonical)
        or continuous_cc
        or lfo_control
        or _numbered_lfo_option(canonical)
        or _flex_envelope_option(canonical)
        or EQUALIZER_BAND.fullmatch(canonical)
        or name == 'amp_velcurve_N'
        or AMP_VELOCITY_CURVE.fullmatch(canonical)
    ):
        if canonical in ASSET_OPCODES:
            return Support.asset_metadata, version, category
        if (
            canonical in AMBIGUOUS_OPCODES
            or EQUALIZER_BAND.fullmatch(canonical)
            or _numbered_lfo_option(canonical)
            or _flex_envelope_option(canonical)
        ):
            return Support.ambiguous, version, category
        if (
            canonical in CONDITIONAL_BINDING_OPCODES
            or lfo_control
            or CONTROLLER_TRIGGER.fullmatch(canonical)
            or CONTROLLER_CROSSFADE.fullmatch(canonical)
            or continuous_cc
        ):
            return Support.controller_binding, version, category
        return Support.supported, version, category
    if entry is None:
        return Support.vendor_extension, None, None
    if name in ASSET_OPCODES:
        return Support.asset_metadata, version, category
    if name in AMBIGUOUS_OPCODES:
        return Support.ambiguous, version, category
    if category in ('Effects', 'Performance Parameters/EQ', 'Wavetable Oscillator') or (
        category is not None and category.startswith('Performance Parameters/Filter')
    ):
        return Support.new_model, version, category
    if (
        category == 'Region Logic/MIDI Conditions'
        or category == 'Curves'
        or name in ('note_offset', 'octave_offset')
        or 'cc' in name
        or any(word in name for word in ('chanaft', 'polyaft', 'bend', 'sw_', 'prog'))
    ):
        return Support.controller_binding, version, category
    return Support.new_model, version, category


def header_support(name: str) -> Support:
    """Classify a standard header or a vendor extension."""
    return HEADERS.get(name, Support.vendor_extension)


def pressure_cc_control(number: int) -> LfoControlInput:
    return next((p for p, n in PRESSURE_CCS.items() if n == number), number)


def lfo_parameter_control(name: str) -> tuple[str, str, str, LfoControlInput] | None:
    """Identify supported LFO controls, including legacy aliases and pressure."""
    if match := LEGACY_LFO_PRESSURE.fullmatch(name):
        prefix, field, pressure = match.groups()
        return (
            prefix,
            field,
            'amount',
            'chanaft' if pressure == 'chanaft' else 'polyaft',
        )
    if match := LFO_PARAMETER_CC.fullmatch(name):
        prefix, field, kind, controller = match.groups()
    elif match := LEGACY_LFO_PARAMETER_ALIAS.fullmatch(name):
        prefix, field, controller = match.groups()
        kind = 'oncc'
    else:
        return None
    if field == 'cutoff1':
        field = 'cutoff'
    if field == 'resonance1':
        field = 'resonance'
    fields = (
        (
            'freq',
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
        )
        if prefix.startswith('lfo')
        else ('freq', 'depth')
    )
    if field in fields or (prefix.startswith('lfo') and field in NUMBERED_EQ_FIELDS):
        input_control = int(controller)
        control: LfoControlInput = input_control
        if prefix.startswith('lfo'):
            control = pressure_cc_control(input_control)
        return prefix, field, 'amount' if kind == 'oncc' else kind, control
    return None


def _numbered_lfo_option(name: str) -> bool:
    prefix, _, field = name.partition('_')
    if prefix == 'lfoN' and field.startswith('eqX'):
        field = 'eq1' + field[3:]
    return (field in NUMBERED_LFO_FIELDS or name == 'lfoN_stepX') and (
        prefix == 'lfoN' or NUMBERED_LFO.fullmatch(name) is not None
    )


def _flex_envelope_option(name: str) -> bool:
    if name.startswith('egN_'):
        field = name[4:].replace('X', '0').replace('eq0', 'eq1')
    elif match := FLEX_ENVELOPE.fullmatch(name):
        field = match[2]
    else:
        return False
    return (
        field in ('ampeg', 'time0_onccN', 'level0_onccN')
        or field in FLEX_ENVELOPE_FIELDS
        or FLEX_STAGE_CC.fullmatch(field) is not None
        or FLEX_DEPTH_CC.fullmatch(field) is not None
    )


def diagnostic_reason(name: str, *, header: bool = False) -> str:
    """Explain an unsupported construct using the same registry as the table."""
    if header and name == 'curve':
        return 'SFZ curve header requires curve-table support'
    if header and name == 'effect':
        return 'SFZ effect header requires effect routing support'
    if header and name == 'sample':
        return 'SFZ sample header requires sample-definition support'
    status = header_support(name) if header else opcode_support(name)[0]
    if status == Support.controller_binding:
        return 'SFZ construct requires an external controller binding'
    if status == Support.ambiguous:
        return 'SFZ construct requires an explicit player semantics choice'
    if status == Support.asset_metadata:
        return 'SFZ construct requires asset metadata or verification'
    if status == Support.vendor_extension:
        return 'Vendor or unrecognized SFZ extension is not implemented'
    if header:
        return 'SFZ header requires a native model'
    category = opcode_support(name)[2] or ''
    if category.startswith('Performance Parameters/Filter'):
        return 'SFZ filter behavior has no implemented conversion'
    if category == 'Effects' or EFFECT_SEND.fullmatch(name):
        return 'SFZ effect requires a native effects routing model'
    if category == 'Wavetable Oscillator':
        return 'SFZ oscillator requires a synthesis-source model'
    if category == 'Performance Parameters/EQ':
        return 'SFZ equalizer requires an exact native EQ model'
    if name in (
        'sync_beats',
        'sync_offset',
        'delay_beats',
        'stop_beats',
        'lobpm',
        'hibpm',
    ):
        return 'SFZ beat timing requires a transport and tempo model'
    return 'SFZ construct requires a native instrument model'


def support_table() -> str:
    """Generate the public support table from the runtime registry."""
    lines = [
        '# SFZ support',
        '',
        'Generated from `safaz.registry` using the '
        '[SFZ Format catalog](https://sfzformat.com/opcodes/) at revision '
        '`2f933f593895f92dcc2fc78a1ca4110158250272`.',
        '',
        '`supported` entries may have value-specific constraints. '
        '`asset_metadata` requires measured or verified sample facts. '
        '`ambiguous` requires an explicit player-semantics choice. '
        'The other classifications are reported as unsupported.',
        '',
        'Numeric `polyphony` imports as a group-scoped voice pool using '
        'oldest-immediate retirement and a default diagnostic. '
        '`polyphony_overflow="oldest_immediate"` accepts that rule. '
        "`oldest_release` keeps the evicted layer's normal envelope release "
        'for release-only groups with one trigger kind and no chokes. '
        'Conflicting limits, legato values, and limits that may '
        'reject simultaneous layers remain diagnosed. Export preserves eligible '
        'pools with the same explicit retirement profile.',
        '',
        '`note_polyphony_response="portable_release"` imports and exports '
        'uniform numeric groups with limits from 1 to 256 and one pooled '
        'region per onset. `note_selfmask=on` is the default and selects '
        'the quietest eligible voice. `off` selects the oldest voice. '
        'Victims and their sibling layers enter authored release.',
        '',
        '`off_time` preserves a conventional release when its duration matches '
        '`ampeg_release`. The explicit `timed_choke_response="portable_fade"` '
        'profile round-trips positive durations as linear fades. '
        '`timed_choke_response="portable_captured"` maps timed and fast chokes '
        'to captured amplitude releases with the victim envelope minimum '
        'and tail. Flexible amplitude envelopes keep their authored release.',
        '',
        '`generated_source_response="sfizz_fixed_phase"` imports and exports '
        '`sample=*sine` and `sample=*silence` on note-on regions. Fixed '
        'sine phase accepts zero through one cycle with the pinned half-cycle offset. '
        '`generated_source_response="portable_band_limited"` also maps '
        '`*tri`/`*triangle`, `*square`, and `*saw` to portable '
        'band-limited waves with fixed phase from zero through one cycle. '
        'Export spells the triangle `*triangle`. '
        'Negative phase selects one seeded phase per periodic voice. '
        '`oscillator_multi` from 3 through 9 and `oscillator_detune` select '
        'a stereo periodic stack with shared onset phase. '
        '`oscillator_detune_onccN` adds common pitch modulation across the '
        'stack with the selected pitch CC response. '
        'In two-operator ring and frequency modulation, detune CCs shift '
        'only the modulator. Modulation-depth CCs multiply the authored '
        'depth with the selected amplitude CC response. '
        '`generated_source_response="portable_noise"` adds `*noise` and '
        '`*gnoise` with seeded per-voice streams. `oscillator_multi` from 3 '
        'through 9 selects independent stereo streams for these generators. '
        'Generated slots participate in note release and chokes without a '
        'file asset. Other waveforms and file traversal '
        'remain diagnosed.',
        '',
        'Static two-pole `lpf_2p`, `hpf_2p`, `bpf_2p`, and `brf_2p` filters '
        'require `filter_response="sfizz_rbj"` to accept the verified sfizz '
        'static response. Without that choice, the filter is omitted with a '
        'diagnostic. `fil_type`/`cutoff`/`resonance` and their second-filter '
        'counterparts map to ordered native filters with Q = 10^(resonance/20). '
        '`fil_keytrack`/`fil_keycenter` and their second-filter counterparts '
        "map exact integer-key cutoff ratios over each region's playable keys. "
        'Tracking is 0-1200 cents per key, with center key 60 by default. '
        '`fil_veltrack`/`fil2_veltrack` map exact continuous exponential velocity '
        'ratios from -9600 to 9600 cents. Export recognizes exact keyboard and '
        'velocity routes on either filter. Keyboard and velocity ratios multiply; '
        'an out-of-range combination retains only the static filter. '
        'Controller and release-trigger velocity tracking remain diagnosed. '
        'Unverified tracking and tracked cutoff outside the verified range '
        'retain the static filter with a diagnostic. '
        'Declared filters without cutoff, explicit zero, unsupported types, '
        'other modulation, and cutoff outside the unclamped native/output-rate bounds '
        'remain diagnosed. Accepted static responses use native '
        '`filter_order=after_amplitude` to match the sfizz voice pipeline. '
        'Export writes up to two supported static filters in this order. '
        'Static peaking and shelf EQ require `eq_response="sfizz_rbj"`. Up to '
        'three ordered bands use digital octave-bandwidth correction and run '
        'after the amplitude envelope and resonant filters. Frequency and gain '
        'can latch from velocity. With `eq_cc_response="portable_ramp"` and a MIDI '
        'binding, CCs add live frequency, gain, and width within the combined EQ '
        'bounds. `eq_cc_response="sfizz_callback"` interpolates ordinary MIDI '
        'controllers within each render block. Export preserves effective curves '
        'and smoothing. Numbered LFOs '
        'can drive the same destinations with `eq_lfo_response="sfizz_waveforms"` '
        'or `"portable_seeded"`. With `flex_envelope_response="portable_linear"`, '
        'fixed envelope stages can drive EQ, both filters, pitch, volume, pan, '
        'and signed amplitude modulation. With '
        '`flex_envelope_response="portable_sampled"`, '
        '`egN_shapeX` additionally uses the 128 sampled-power knots for that stage. '
        'The stage-entry and dynamic profiles support CC control of stage duration '
        'and level for amplitude replacement or named envelope modulation. '
        '`flex_envelope_response="portable_dynamic"` refreshes `egN_dynamic=1` '
        'on a voice-relative 16-frame grid. '
        '`flex_envelope_response="sfizz_callback"` uses the declared callback '
        'and its queued CC events for fixed and dynamic stage controls. '
        'The sfizz extension `egN_ampeg` can replace '
        'the voice amplitude envelope for note, pedal, and choke release. '
        'Destination depth CCs require a shared MIDI binding and apply '
        'through release. Depths add across CCs except '
        'for amplitude, where the CC depth is a multiplicative percentage. '
        'Built-in and custom CC curves and steps map MIDI values to depths. '
        'Portable profiles ramp the input from the event frame before depth mapping. '
        'The callback profile transforms ordinary 7-bit CC values before interpolation '
        'and applies smoothing in groups of up to 16 frames from the callback start. '
        'It exports curves, steps and smoothing. Callback CC129 interpolates raw '
        'channel pressure and supports steps and smoothing. A curve can initialize '
        'its smoother before the first callback. '
        'Plain CC130 depth follows the triggering key. '
        'Export recovers representable widths at the same rate. '
        'Basic first-filter LFOs additionally require '
        '`filter_lfo_response="sfizz_parabolic"` or `"sfizz_triangle"`. Fixed '
        'frequency and signed depth use a voice-local waveform starting at zero '
        'rising after its delay. '
        'Fade scales the signal before cutoff exponentiation. '
        'Nonordinary triggers remain diagnosed. Combined cutoff modulation '
        'outside bounds retains only the static filter. Export recognizes the '
        'verified first-filter waveforms, including delay and fade. '
        'First-filter envelopes additionally require '
        '`filter_envelope_response="portable_exponential"`: fixed DAHDSR/start '
        'and signed depth use captured exponential approaches and terminal fades. '
        'The convention uses continuous crossings, rather than sfizz sample/block '
        'threshold observation. Combined modulation must stay within cutoff bounds. '
        'Only ordinary note-on triggers are supported. Export writes the bounded '
        'first-filter envelope if it can recreate the native shape at the same '
        'rate, including combinations with supported tracking. Richer modifiers '
        'and other cutoff modulation remain diagnosed.',
        '',
        'Pitch LFOs require `pitch_lfo_response="sfizz_parabolic"`. '
        'Fixed frequency (0-20 Hz), signed depth (-1200 to 1200 cents), delay '
        'and fade use the delayed zero-rising parabolic sine approximation. '
        'Pitch, key and velocity contributions add in cents. Export recognizes '
        'the verified key and velocity routes with or without the pitch LFO. '
        'Other triggers remain diagnosed for the LFO.',
        '',
        'Amplitude LFOs require `amplitude_lfo_response="sfizz_parabolic"`. '
        'Signed depth (-10 to 10 dB) becomes multiplicative gain, including '
        'velocity gain. Delay and fade shape the parabolic signal before dB-to-gain '
        'conversion. Export recognizes the exact shape with or without a '
        'representable velocity gain route. Other triggers remain diagnosed.',
        'The `sfizz_waveforms` option on each LFO response handles explicit '
        'sfizz `fillfo_wave`, `pitchlfo_wave` and `amplfo_wave` values 0–7. '
        'This includes bipolar triangle, parabolic, ramp and saw, and '
        'unipolar pulses. The `portable_seeded` LFO option also accepts wave 12 '
        'with initial silence and seeded half-cycle sample-and-hold.',
        'Numbered `lfoN_pitch` and `lfoN_volume` routes use the same explicit '
        'waveform choice with an SFZ 2 triangle default, authored phase and '
        'fixed timing. `lfoN_cutoff` and `lfoN_cutoff2` target supported '
        'static filters with the numbered waveform profile. `lfoN_resonance` '
        'and `lfoN_resonance2` map resonance modulation to Q. One oscillator '
        'can drive multiple destinations. '
        'Plain cutoff depth CCs use `lfoN_cutoff_onccC` or '
        '`lfoN_cutoff2_onccC` with `lfo_depth_response="portable_step"`. '
        'Up to eight deterministic subwaves sum before delay and fade. '
        'Use `lfoN_waveX`, `lfoN_ratioX`, `lfoN_scaleX`, and `lfoN_offsetX`. '
        '`lfoN_steps` and `lfoN_stepX` replace the first subwave with '
        'up to 128 equal-duration steps. '
        'Numbered wave 12 requires the `portable_seeded` profile and '
        'uses an independent sample-and-hold stream for each subwave. '
        '`lfoN_amplitude` supports direct linear gain when the resulting '
        'multiplier cannot be negative. '
        'Other numbered destinations and oscillator modifiers retain diagnostics.',
        '',
        '`lfo_rate_response="portable_step"` maps plain frequency CCs for '
        'supported numbered and legacy single-wave LFOs without delay or fade. '
        'Legacy LFOs accept `freqccK` aliases and can start from a zero or omitted '
        'base frequency when a supported control can advance the oscillator. '
        'Legacy `freqchanaft` and `freqpolyaft` add part and key pressure in Hz '
        'alongside plain CCs, with nonnegative rate bounds '
        'and event-timed steps. Export with the same profile preserves the rate '
        'routes. Numbered rate and depth accept plain CC129 and CC130 for '
        'channel pressure and the triggering key. '
        'The `sfizz_callback` rate and depth profiles apply callback '
        'interpolation, stepping, and smoothing to MIDI CCs. Numbered CC129 '
        'and legacy named channel pressure also support callback timing. '
        'Legacy named polyphonic pressure interpolates independently for each '
        'key on ordinary note-on regions under those profiles. '
        'Select `direct_key_pressure_response="sfizz_callback"` for shared '
        'callback key selection and curve processing on numbered CC130.',
        '',
        '`lfo_depth_response="portable_step"` maps legacy depth CCs and '
        'pressure for `amplfo`, `pitchlfo`, and `fillfo` with a single '
        'zero-centered wave without delay or fade. It applies additive '
        'event-timed dB or cents changes through zero, including a zero base '
        'depth. First-filter cutoff keeps the verified bounds.',
        'The same profile maps independent numbered `lfoN_pitch_onccX`, '
        '`lfoN_volume_onccX`, and `lfoN_pan_onccX` depths on a shared '
        'zero-centered single wave, '
        'including an omitted base and changes crossing zero.',
        'Numbered `lfoN_amplitude` preserves signed gain on deterministic '
        'single waves, composite waves, and step tables, including delay and fade. '
        '`portable_seeded` also supports signed sample-and-hold amplitude.',
        'Plain `lfoN_amplitude_onccX` depths multiply the authored base on an '
        'untimed triangle, parabolic, ramp or saw and on signed timed or '
        'composite waveforms, including seeded subwaves under `portable_seeded`. '
        'A zero factor or omitted base silences '
        'the route.',
        'Plain `lfoN_resonance_onccX` and `lfoN_resonance2_onccX` add '
        'depth independently on both filters within the verified Q range.',
        'Plain `lfoN_eqXfreq_onccN`, `lfoN_eqXgain_onccN`, and '
        '`lfoN_eqXbw_onccN` add independent depths within the verified EQ bounds.',
        '',
        '`lfo_beat_response="portable_transport"` maps fixed positive '
        '`lfoN_beats` periods for numbered pitch, volume, linear amplitude, pan, '
        'filter cutoff, resonance, and EQ frequency, gain and bandwidth on an '
        'untimed deterministic wave (0 through 7) with the corresponding '
        'waveform profiles. '
        'A host tempo map supplies playing phase. `lfoN_freq` supplies the '
        'per-voice Hz fallback while stopped and defaults to zero.',
        '',
        'Pitch bend requires an explicit MIDI binding and '
        '`pitch_bend_response="sfizz_symmetric"`. `bend_up` and `bend_down` '
        'map signed cents with center zero; the bottom two MIDI wheel values '
        'share the negative endpoint, matching sfizz. Unsmoothed continuous '
        'bend (`bend_smooth=0`, `bend_step=1`) is supported. '
        '`pitch_bend_response="portable_ramp"` accepts integer `bend_smooth` '
        'times in milliseconds using a linear ramp in wheel position. '
        'This profile also truncates cents toward zero for `bend_step` above one. '
        'Nonordinary triggers and mixed channel ranges remain diagnosed. '
        'No bend is added to instruments without explicit bend declarations.',
        'Export with the MIDI binding preserves the verified bend curve.',
        '`pitch_cc_response="portable_ramp"` accepts `pitch_onccN` with '
        'the shared MIDI binding, predefined curves 0–6, and integer smoothing '
        'times in milliseconds. It also resolves sparse `<curve>` tables '
        'for pitch CCs. Positive depths support CC steps through a held-value '
        'lookup table. `pitch_cc_response="sfizz_callback"` interpolates ordinary '
        'controllers within each render block and preserves steps and smoothing.',
        '`volume_cc_response="portable_ramp"` maps `volume_onccN` to dB gain '
        'with the same curves and portable controller ramp. '
        '`volume_cc_response="sfizz_callback"` interpolates ordinary MIDI '
        'controllers within each render block and preserves steps and smoothing.',
        '`amplitude_cc_response="portable_ramp"` maps sfizz linear amplitude '
        'CCs with signed gains, including explicit zero depth. '
        '`amplitude_cc_response="sfizz_callback"` uses block interpolation '
        'for ordinary MIDI CCs and preserves controller steps and smoothing.',
        '`pan_cc_response="portable_ramp"` maps pan CCs to mono pan or stereo '
        'input balance. Stereo width and output position CCs use independent '
        'stages. Each stage saturates its summed value at the endpoints. '
        '`pan_cc_response="sfizz_callback"` applies callback timing to ordinary '
        'MIDI controllers for each of these stages.',
        '`pan_lfo_response="sfizz_waveforms"` maps numbered LFOs to those '
        'same stages. Fixed linear envelopes can also drive each stage. '
        'The generators can share a waveform or envelope across destinations.',
        '`filter_cc_response="portable_ramp"` maps live CCs to cutoff and Q '
        'on both supported filters, subject to the combined modulation bounds. '
        '`filter_cc_response="sfizz_callback"` preserves callback timing, steps, '
        'and smoothing for ordinary MIDI controllers.',
        '`filter_pressure_response="portable_step"` maps the sfizz opcodes '
        '`cutoff_chanaft` and `cutoff2_chanaft` with event-timed steps '
        'and verified sfizz held values.',
        '`cutoff_polyaft` and `cutoff2_polyaft` use per-key pressure through '
        'the same profile.',
        '',
        '`set_ccN` imports under `<control>` as a named-control default, '
        'including sustain for CC 64. It remains classified as '
        '`controller_binding`: without an explicit MIDI binding request or '
        'a shared channel range, the default is retained with a diagnostic. '
        'Conflicting initial values remain diagnosed. Export with a MIDI binding '
        'preserves exact 7-bit defaults.',
        '',
        '`loprog` and `hiprog` select inclusive MIDI programs 0 through 127 '
        'with a MIDI binding. Program 0 is active at startup.',
        '',
        '`lochanaft` and `hichanaft` use the latest MIDI channel pressure '
        'through a part control with a MIDI binding. Both 7-bit endpoints '
        'are inclusive. The matching release history profile is required '
        'for either release trigger.',
        '`lopolyaft` and `hipolyaft` use the same bounds and release profiles, '
        'with the latest pressure tracked separately for each part and key.',
        '',
        '`sw_down` and `sw_up` require a shared consumed switch range; '
        '`sw_previous` tracks every prior note-on in the part. '
        '`release_key_response="sfizz_live"` supports current controller '
        'conditions, previous-note history, and sticky and held switches at physical '
        'note-off, including played notes with no matching attack region. '
        'Combined release switches update a single region latch. '
        '`logical_release_response="sfizz_note_off"` captures the '
        'same conditions at physical note-off for pedal-delayed logical '
        'releases. `rt_dead=on` allows a logical release without an attack. '
        '`logical_release_response="sfizz_callback"` checks allocated attacks '
        'against the release region for omitted `rt_dead` and `rt_dead=off`. '
        '`sostenuto_response="sfizz_default"` also imports shared '
        '`sostenuto_cc`, `sostenuto_lo`, `sustain_cc`, and `sustain_lo`. '
        '`release_velocity_response="sfizz_latest_key"` captures '
        'the latest onset velocity for each released key. Export preserves '
        'the shared switch range, sticky default, held conditions and previous '
        'note for representable regions. `on_loccN`/`on_hiccN` import '
        'note-independent one-shots with a MIDI binding. The same applies to '
        '`start_loccN`/`start_hiccN`. The `sfizz_changes` controller trigger '
        'profile accepts several triggering CCs, omitted endpoints, and '
        'changed values only. It also supports mixed note and controller '
        'starts with explicit one_shot, no_loop, loop_continuous, or loop_sustain. '
        'Under `sfizz_repeat`, a trailing `count` can select one-shot playback. '
        'Whole-sample repeats also round-trip on controller-only regions. '
        'Fixed delay is available on controller-only starts and on mixed regions '
        'without one-shot playback. '
        'Loops can be finite and must follow the sample playback direction. '
        'Reverse loops require `reverse_coordinates="sfizz_stream"`. '
        'Region-local sequence positions are shared by mapped notes '
        'and in-range CC messages, channel pressure (129), keyed polyphonic '
        'pressure (130), or pitch wheel (128) with pitch bending disabled '
        'or an explicit bend range under `sfizz_symmetric` or `portable_ramp`. '
        'An explicit range can also bend voices started by other controllers. '
        'Matching polyphonic pressure repeats can start the region. Custom '
        'mixed-start velocity curves shape note gain independently of controller gain. '
        'Either type of controller-enabled region can use sticky and held switches '
        'in one latch and a shared consumed range, and can test the previous note-on. '
        '`sw_lolast` and `sw_hilast` select an inclusive sticky interval. '
        'A sticky interval can share a latch with held switch edges. '
        '`sfizz_changes` also applies that latch to note-only attack regions. '
        'Unassigned keys in sticky ranges preserve the selected articulation. '
        'Live CC fades use '
        '`cc_crossfade_response="sfizz_endpoints"`. Key and velocity fades '
        'shape only note starts in mixed regions. They support omitted bounds, '
        'incoming steps and wrapped outgoing key spans. Seeded random gates use '
        '`variation_response="portable_seeded"`. Export '
        'preserves exact 7-bit ranges under the matching profile.',
        '',
        'Live CC crossfades require a shared MIDI binding, explicit 7-bit '
        'endpoints, `xf_cccurve=gain`, and '
        '`cc_crossfade_response="portable_ramp"`. The profile uses a 5 ms '
        'part-local linear controller ramp; SFZ power and player smoothing '
        'remain outside this profile. Export uses the same explicit choice.',
        '`cc_crossfade_response="sfizz_endpoints"` uses pinned sfizz held MIDI '
        'endpoints and power gains, with portable interpolation and a 5 ms input ramp.',
        '',
        'Static stereo `width` and `position` use the mathematical sfizz pan '
        'law. Input pan precedes width mixing and output position follows it. '
        'Export verifies the reconstructed channel matrix.',
        '',
        'Plain `pitch_oncc129`, `volume_oncc129`, `amplitude_oncc129`, and '
        '`pan_oncc129` use the shared MIDI channel pressure binding with '
        'their existing portable ramp profiles. With '
        '`direct_key_pressure_response="portable_step"`, the equivalent CC130 '
        'opcodes follow timed MIDI key pressure for each note-on voice and its '
        'release tail, with controller curves, steps and input smoothing. '
        'The same choice enables export. '
        '`direct_key_pressure_response="sfizz_callback"` shares the first '
        'requesting voice’s key pressure for each callback group, applies the '
        'curve and step before smoothing, and preserves custom curve identity '
        'on export. Built-in overrides move to free custom indices. Overrides '
        'that affect implicit MIDI pan or gain remain diagnosed. '
        'The default diagnoses CC130.',
        '',
        '`output_response="stereo_pairs"` imports and exports dry mono and stereo '
        'regions over the caller’s ordered stereo pairs. Static pan, width and '
        'position can be represented by routes to the selected pair.',
        'With either pan CC profile, mono pan and all three '
        'independent stereo stages can be modulated within the selected pair.',
        '`output_response="sfizz_static_buses"` adds the Main dry path and parallel '
        'buses `fx1` through `fx256` per pair with ordered static `type=gain`, '
        '`type=width`, two-pole `type=filter`, peaking or shelving `type=eq`, '
        '`type=rectify`, `type=lofi`, `type=apan`, `type=limiter`, and linked or '
        'independent `type=gate` and `type=comp` stages. It also supports '
        'static `type=disto`, `type=fverb`, and `type=strings` stages. '
        'Strings accept fixed `strings_number` and `strings_wet`. Buses accept '
        'inherited `effectN` sends '
        'and independent `directtomain`, `fxNtomain` and `fxNtomix` gains.',
        '',
        '`variation_response="portable_seeded"` accepts bounded random gain, '
        'pitch, offset and delay in ordinary note-on regions. It preserves '
        'the variation ranges using independent, deterministic native draws. '
        'Export with the same profile preserves representable distributions. '
        'Unsafe offsets, ambiguous delays and seed portability retain diagnostics.',
        '',
        '`reverse_coordinates="sfizz_stream"` reflects reverse offsets and loop '
        'bounds from the end of the source. Pinned sfizz ignores embedded reverse '
        'loops. Forward loops in the playback stream use the sfizz '
        '`loop_crossfade` duration, with a 1 ms default and minimum. The fade '
        'is clipped to the source audio before loop entry.',
        '',
        '`sample_count_response="sfizz_order"` respects the order of `count` '
        'and `loop_mode` and accepts `count=0` without additional plays. '
        'A later `no_loop` with multiple plays requires a diagnostic.',
        '',
        '`sample_count_response="sfizz_repeat"` preserves the restart seam for '
        'eligible finite whole-sample repeats, including a later `no_loop` '
        'and controller starts with `controller_trigger_response="sfizz_changes"`.',
        '',
        '`sample_end_response="portable_hold"` round-trips a held final frame '
        'and fast release for eligible conventional one-shots, finite repeats, '
        'controller starts under `sfizz_changes`, '
        'and controller-adjusted loop exits.',
        '',
        '`sample_window_response="portable_onset"` imports and exports '
        'controller-dependent offset and end on note-on regions with a shared '
        'MIDI binding. Backward traversal uses `sfizz_stream`. Empty '
        'unlooped windows apply their choke rules without starting a voice. '
        'Directional windows can capture both bounds around a complete authored loop. '
        'Indefinite continuous loops capture eligible offsets and '
        'retain their authored end.',
        '',
        '`loop_point_response="sfizz_callback"` imports and exports '
        '`loop_start_onccN` and `loop_end_onccN` on indefinite directional '
        'continuous note-on loops with shared 7-bit MIDI bindings. Legacy '
        'aliases export in their canonical form. Reverse playback uses '
        '`sfizz_stream`. The final controller values in each callback resolve '
        'the loop and its pre-entry fade for the whole callback.',
        '',
        '`loop_point_response="portable_callback"` also supports finite '
        'wrap counts and sustain loops. The cursor applies the remaining '
        'wrap count per frame and enters release at the note-off frame.',
        '',
        '`sample_sync_response="portable_grid"` round-trips `sync_beats` and '
        '`sync_offset` on file-backed note-on regions without start delays or '
        'controller-dependent source windows. Playback requires a predeclared '
        'host clock.',
        '',
        '| Kind | Name | Version | Classification |',
        '| --- | --- | --- | --- |',
    ]
    for name, version in STANDARD_HEADERS.items():
        lines.append(
            f'| Header | `<{name}>` | {version} | {header_support(name).value} |'
        )
    for name, (version, _) in STANDARD_OPCODES.items():
        lines.append(
            f'| Opcode | `{name}` | {version} | {opcode_support(name)[0].value} |'
        )
    return '\n'.join(lines) + '\n'


HEADERS = {
    'region': Support.supported,
    'group': Support.supported,
    'control': Support.supported,
    'global': Support.supported,
    'master': Support.supported,
    'curve': Support.controller_binding,
    'effect': Support.new_model,
    'sample': Support.new_model,
}
STANDARD_HEADERS = {
    'region': 'SFZ v1',
    'group': 'SFZ v1',
    'control': 'SFZ v2',
    'global': 'SFZ v2',
    'curve': 'SFZ v2',
    'effect': 'SFZ v2',
    'sample': 'SFZ v2',
}
PARSABLE_OPCODES = {
    'sync_beats',
    'sync_offset',
    'bend_up',
    'bend_down',
    'bend_step',
    'bend_smooth',
    '#define',
    'default_path',
    'ampeg_attack',
    'ampeg_decay',
    'ampeg_delay',
    'ampeg_hold',
    'ampeg_release',
    'ampeg_start',
    'ampeg_sustain',
    'ampeg_vel2attack',
    'ampeg_vel2decay',
    'ampeg_vel2delay',
    'ampeg_vel2hold',
    'ampeg_vel2release',
    'amp_veltrack',
    'amp_keycenter',
    'amp_keytrack',
    'amp_random',
    'count',
    'cutoff_chanaft',
    'cutoff_polyaft',
    'cutoff2_chanaft',
    'cutoff2_polyaft',
    'cutoff',
    'cutoff2',
    'delay',
    'delay_random',
    'direction',
    'end',
    'fil_type',
    'fil_keytrack',
    'fil_keycenter',
    'fil_veltrack',
    'fillfo_freq',
    'fillfo_depth',
    'fillfo_delay',
    'fillfo_fade',
    'fillfo_wave',
    'fileg_delay',
    'fileg_attack',
    'fileg_hold',
    'fileg_decay',
    'fileg_release',
    'fileg_start',
    'fileg_sustain',
    'fileg_depth',
    'pitchlfo_freq',
    'pitchlfo_depth',
    'pitchlfo_delay',
    'pitchlfo_fade',
    'pitchlfo_wave',
    'amplfo_freq',
    'amplfo_depth',
    'amplfo_delay',
    'amplfo_fade',
    'amplfo_wave',
    'fil2_type',
    'fil2_keytrack',
    'fil2_keycenter',
    'fil2_veltrack',
    'group',
    'hichan',
    'hichanaft',
    'hikey',
    'hipolyaft',
    'hiprog',
    'hirand',
    'hivel',
    'key',
    'lochan',
    'lochanaft',
    'lokey',
    'lopolyaft',
    'loprog',
    'lorand',
    'loop_end',
    'loop_count',
    'loop_mode',
    'loop_crossfade',
    'loop_start',
    'loop_type',
    'lovel',
    'note_polyphony',
    'note_selfmask',
    'off_by',
    'off_mode',
    'off_time',
    'offset',
    'offset_random',
    'oscillator_detune',
    'oscillator_mod_depth',
    'oscillator_mode',
    'oscillator_multi',
    'oscillator_phase',
    'output',
    'pan',
    'phase',
    'pitch_keycenter',
    'pitch_keytrack',
    'pitch_random',
    'pitch_veltrack',
    'polyphony',
    'position',
    'region_label',
    'resonance',
    'resonance2',
    'rt_dead',
    'sample',
    'sample_fadeout',
    'sostenuto_cc',
    'sostenuto_lo',
    'sostenuto_sw',
    'sustain_cc',
    'sustain_lo',
    'sustain_sw',
    'sw_default',
    'sw_hikey',
    'sw_hilast',
    'sw_last',
    'sw_down',
    'sw_up',
    'sw_previous',
    'sw_lokey',
    'sw_lolast',
    'seq_length',
    'seq_position',
    'transpose',
    'trigger',
    'tune',
    'volume',
    'width',
    'xf_keycurve',
    'xf_cccurve',
    'xf_velcurve',
    'xfin_hikey',
    'xfin_hivel',
    'xfin_lokey',
    'xfin_lovel',
    'xfout_hikey',
    'xfout_hivel',
    'xfout_lokey',
    'xfout_lovel',
}
OPCODE_ALIASES = {
    'cutoff1_chanaft': 'cutoff_chanaft',
    'cutoff1_polyaft': 'cutoff_polyaft',
    'amp_attack': 'ampeg_attack',
    'amp_decay': 'ampeg_decay',
    'amp_delay': 'ampeg_delay',
    'amp_hold': 'ampeg_hold',
    'amp_release': 'ampeg_release',
    'amp_sustain': 'ampeg_sustain',
    'amp_vel2attack': 'ampeg_vel2attack',
    'amp_vel2decay': 'ampeg_vel2decay',
    'amp_vel2delay': 'ampeg_vel2delay',
    'amp_vel2hold': 'ampeg_vel2hold',
    'amp_vel2release': 'ampeg_vel2release',
    'loopend': 'loop_end',
    'loopmode': 'loop_mode',
    'loopstart': 'loop_start',
    'pitch': 'tune',
}
ASSET_OPCODES = {
    'sample',
    'end',
    'offset',
    'loop_mode',
    'loop_start',
    'loop_end',
    'md5',
}
AMBIGUOUS_OPCODES = {
    'sync_beats',
    'sync_offset',
    'note_polyphony',
    'note_selfmask',
    'off_time',
    'oscillator_detune',
    'oscillator_mod_depth',
    'oscillator_mode',
    'oscillator_multi',
    'oscillator_phase',
    'amp_random',
    'delay_random',
    'offset_random',
    'pitch_random',
    'fileg_delay',
    'fileg_attack',
    'fileg_hold',
    'fileg_decay',
    'fileg_release',
    'fileg_start',
    'fileg_sustain',
    'fileg_depth',
    'amplfo_freq',
    'amplfo_depth',
    'amplfo_delay',
    'amplfo_fade',
    'amplfo_wave',
    'pitchlfo_freq',
    'pitchlfo_depth',
    'pitchlfo_delay',
    'pitchlfo_fade',
    'pitchlfo_wave',
    'cutoff',
    'cutoff2',
    'fil_type',
    'fil_keytrack',
    'fil_keycenter',
    'fil_veltrack',
    'fillfo_freq',
    'fillfo_depth',
    'fillfo_delay',
    'fillfo_fade',
    'fillfo_wave',
    'fil2_type',
    'fil2_keytrack',
    'fil2_keycenter',
    'fil2_veltrack',
    'polyphony',
    'resonance',
    'resonance2',
    'seq_length',
    'seq_position',
}
CONDITIONAL_BINDING_OPCODES = {
    'sostenuto_cc',
    'sostenuto_lo',
    'sostenuto_sw',
    'sustain_cc',
    'sustain_lo',
    'sustain_sw',
    'cutoff_chanaft',
    'cutoff_polyaft',
    'cutoff2_chanaft',
    'cutoff2_polyaft',
    'lochanaft',
    'hichanaft',
    'lopolyaft',
    'hipolyaft',
    'loprog',
    'hiprog',
    'xf_cccurve',
    'lochan',
    'hichan',
    'bend_up',
    'bend_down',
    'bend_step',
    'bend_smooth',
}
AMP_VELOCITY_CURVE = re.compile(r'amp_velcurve_(\d+)')
CONTROLLER_CONDITION = re.compile(r'(lo|hi)cc(\d+)')
CONTROLLER_TRIGGER = re.compile(r'(?:on|start)_(lo|hi)cc(\d+)')
CONTROLLER_CROSSFADE = re.compile(r'(xf(?:in|out)_(?:lo|hi))cc(\d+)')
CONTINUOUS_CC = re.compile(
    r'(pitch|tune|oscillator_detune|oscillator_mod_depth|pan|width|position|volume|gain|amplitude|'
    r'cutoff[12]?|resonance[12]?|eq[123]_(?:freq|gain|bw))_'
    r'(oncc|cc|curvecc|smoothcc|stepcc)(\d+)'
)
SAMPLE_WINDOW_CC = re.compile(r'(offset|end)_(?:oncc|cc)(\d+)')
LOOP_POINT_CC = re.compile(
    r'loop_(?:(?:start|end|length)_(?:oncc|cc)|(?:start|length)cc)(\d+)'
)
EFFECT_SEND = re.compile(r'effect([0-9]+)')
CONTINUOUS_CC_ALIASES = {
    'tune': 'pitch',
    'gain': 'volume',
    'cutoff1': 'cutoff',
    'resonance1': 'resonance',
}
INITIAL_CONTROLLER = re.compile(r'set_cc(\d+)')
FLEX_ENVELOPE = re.compile(r'eg(\d+)_(\w+)')
FLEX_STAGE_CC = re.compile(r'(time|level)(\d)_oncc(\d+)')
FLEX_DEPTH_CC = re.compile(
    r'(pitch|pan|width|position|volume|amplitude|cutoff[12]?|resonance[12]?|eq[123](?:freq|gain|bw))_'
    r'(oncc|cc|curvecc|stepcc|smoothcc)(\d+)'
)
EQUALIZER_BAND = re.compile(r'eq(\d+|N)_(freq|bw|gain|type|vel(?:2|to)(?:freq|gain))')
STANDARD_OPCODES: dict[str, tuple[str, str]] = {
    '#define': ('SFZ v2', 'Instrument Settings'),
    'amp_attack': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_decay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_delay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_hold': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_keycenter': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'amp_keytrack': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'amp_random': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'amp_release': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_vel2attack': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_vel2decay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_vel2delay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_vel2hold': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_vel2release': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_vel2sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amp_velcurve_N': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'amp_veltrack': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'ampeg_attack': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_attack_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'ampeg_decay': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_decay_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'ampeg_delay': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_delay_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'ampeg_hold': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_hold_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'ampeg_release': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_release_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'ampeg_start': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_start_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'ampeg_sustain': ('SFZ v1', 'Modulation/Envelope Generators'),
    'ampeg_sustain_onccN': ('SFZ v2', 'Modulation/Envelope Generators'),
    'amplfo_delay': ('SFZ v1', 'Modulation/LFO'),
    'amplfo_depth': ('SFZ v1', 'Modulation/LFO'),
    'amplfo_depth_onccN': ('SFZ v2', 'Modulation/LFO'),
    'amplfo_fade': ('SFZ v1', 'Modulation/LFO'),
    'amplfo_freq': ('SFZ v1', 'Modulation/LFO'),
    'apan_depth': ('SFZ v2', 'Effects'),
    'apan_dry': ('SFZ v2', 'Effects'),
    'apan_freq': ('SFZ v2', 'Effects'),
    'apan_phase': ('SFZ v2', 'Effects'),
    'apan_waveform': ('SFZ v2', 'Effects'),
    'apan_wet': ('SFZ v2', 'Effects'),
    'apf_1p': ('SFZ v2', 'Performance Parameters/Filter'),
    'bend_down': ('SFZ v1', 'Performance Parameters/Pitch'),
    'bend_smooth': ('SFZ v2', 'Performance Parameters/Pitch'),
    'bend_step': ('SFZ v1', 'Performance Parameters/Pitch'),
    'bend_stepdown': ('SFZ v2', 'Performance Parameters/Pitch'),
    'bend_stepup': ('SFZ v2', 'Performance Parameters/Pitch'),
    'bend_up': ('SFZ v1', 'Performance Parameters/Pitch'),
    'bitred': ('SFZ v2', 'Effects'),
    'bpf_1p': ('SFZ v2', 'Performance Parameters/Filter'),
    'bpf_2p_sv': ('SFZ v2', 'Performance Parameters/Filter'),
    'brf_1p': ('SFZ v2', 'Performance Parameters/Filter'),
    'brf_2p_sv': ('SFZ v2', 'Performance Parameters/Filter'),
    'bus': ('SFZ v2', 'Effects'),
    'bypass_onccN': ('SFZ v2', 'Effects'),
    'comb': ('SFZ v2', 'Performance Parameters/Filter'),
    'comp_attack': ('SFZ v2', 'Effects'),
    'comp_gain': ('SFZ v2', 'Effects'),
    'comp_ratio': ('SFZ v2', 'Effects'),
    'comp_release': ('SFZ v2', 'Effects'),
    'comp_stlink': ('SFZ v2', 'Effects'),
    'comp_threshold': ('SFZ v2', 'Effects'),
    'count': ('SFZ v1', 'Sound Source/Sample Playback'),
    'cutoff': ('SFZ v1', 'Performance Parameters/Filter'),
    'cutoff_curveccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'cutoff_onccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'cutoff_random': ('SFZ v2', 'Performance Parameters/Filter'),
    'cutoff_smoothccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'cutoff_stepccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'cutoff2': ('SFZ v2', 'Performance Parameters/Filter'),
    'decim': ('SFZ v2', 'Effects'),
    'default_path': ('SFZ v2', 'Instrument Settings'),
    'delay': ('SFZ v1', 'Sound Source/Sample Playback'),
    'delay_beats': ('SFZ v2', 'Sound Source/Sample Playback'),
    'delay_cutoff': ('SFZ v2', 'Effects'),
    'delay_damphi': ('SFZ v2', 'Effects'),
    'delay_damplo': ('SFZ v2', 'Effects'),
    'delay_dry': ('SFZ v2', 'Effects'),
    'delay_feedback': ('SFZ v2', 'Effects'),
    'delay_filter': ('SFZ v2', 'Effects'),
    'delay_input': ('SFZ v2', 'Effects'),
    'delay_levelc': ('SFZ v2', 'Effects'),
    'delay_levell': ('SFZ v2', 'Effects'),
    'delay_levelr': ('SFZ v2', 'Effects'),
    'delay_lfofreq': ('SFZ v2', 'Effects'),
    'delay_moddepth': ('SFZ v2', 'Effects'),
    'delay_mode': ('SFZ v2', 'Effects'),
    'delay_onccN': ('SFZ v2', 'Sound Source/Sample Playback'),
    'delay_panc': ('SFZ v2', 'Effects'),
    'delay_panl': ('SFZ v2', 'Effects'),
    'delay_panr': ('SFZ v2', 'Effects'),
    'delay_random': ('SFZ v1', 'Sound Source/Sample Playback'),
    'delay_resonance': ('SFZ v2', 'Effects'),
    'delay_samples': ('SFZ v2', 'Sound Source/Sample Playback'),
    'delay_spread': ('SFZ v2', 'Effects'),
    'delay_syncc_onccN': ('SFZ v2', 'Effects'),
    'delay_syncl_onccN': ('SFZ v2', 'Effects'),
    'delay_syncr_onccN': ('SFZ v2', 'Effects'),
    'delay_time_tap': ('SFZ v2', 'Effects'),
    'delay_timec': ('SFZ v2', 'Effects'),
    'delay_timel': ('SFZ v2', 'Effects'),
    'delay_timer': ('SFZ v2', 'Effects'),
    'delay_wet': ('SFZ v2', 'Effects'),
    'direction': ('SFZ v2', 'Sound Source/Sample Playback'),
    'directtomain': ('SFZ v2', 'Effects'),
    'disto_depth': ('SFZ v2', 'Effects'),
    'disto_dry': ('SFZ v2', 'Effects'),
    'disto_stages': ('SFZ v2', 'Effects'),
    'disto_tone': ('SFZ v2', 'Effects'),
    'disto_wet': ('SFZ v2', 'Effects'),
    'dsp_order': ('SFZ v2', 'Effects'),
    'effect1': ('SFZ v1', 'Effects'),
    'effect2': ('SFZ v1', 'Effects'),
    'effect3': ('SFZ v2', 'Effects'),
    'effect4': ('SFZ v2', 'Effects'),
    'egN_amplitude': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_bitred': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_curveX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_cutoff': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_cutoff2': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_decim': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_depth_lfoX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_depthadd_lfoX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_driveshape': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_eqXbw': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_eqXfreq': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_eqXgain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_freq_lfoX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_levelX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_loop': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_loop_count': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_noiselevel': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_noisestep': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_noisetone': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_pan': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_pan_curve': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_pitch': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_points': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_rectify': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_resonance': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_resonance2': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_ringmod': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_shapeX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_timeX': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_volume': ('SFZ v2', 'Modulation/Envelope Generators'),
    'egN_width': ('SFZ v2', 'Modulation/Envelope Generators'),
    'end': ('SFZ v1', 'Sound Source/Sample Playback'),
    'eq_bw': ('SFZ v2', 'Effects'),
    'eq_freq': ('SFZ v2', 'Effects'),
    'eq_gain': ('SFZ v2', 'Effects'),
    'eq_type': ('SFZ v2', 'Effects'),
    'eqN_bw': ('SFZ v1', 'Performance Parameters/EQ'),
    'eqN_bw_onccX': ('SFZ v2', 'Performance Parameters/EQ'),
    'eqN_freq': ('SFZ v1', 'Performance Parameters/EQ'),
    'eqN_freq_onccX': ('SFZ v2', 'Performance Parameters/EQ'),
    'eqN_gain': ('SFZ v1', 'Performance Parameters/EQ'),
    'eqN_gain_onccX': ('SFZ v2', 'Performance Parameters/EQ'),
    'eqN_type': ('SFZ v2', 'Performance Parameters/EQ'),
    'eqN_vel2freq': ('SFZ v2', 'Performance Parameters/EQ'),
    'eqN_vel2gain': ('SFZ v2', 'Performance Parameters/EQ'),
    'eqN_veltofreq': ('SFZ v1', 'Performance Parameters/EQ'),
    'eqN_veltogain': ('SFZ v1', 'Performance Parameters/EQ'),
    'fil_attack': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_decay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_delay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_depth': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_hold': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_keycenter': ('SFZ v1', 'Performance Parameters/Filter'),
    'fil_keytrack': ('SFZ v1', 'Performance Parameters/Filter'),
    'fil_random': ('SFZ v1', 'Performance Parameters/Filter'),
    'fil_release': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_type': ('SFZ v1', 'Performance Parameters/Filter'),
    'fil_vel2attack': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_vel2decay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_vel2delay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_vel2depth': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_vel2hold': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_vel2release': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_vel2sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'fil_veltrack': ('SFZ v1', 'Performance Parameters/Filter'),
    'fil2_keycenter': ('SFZ v2', 'Performance Parameters/Filter'),
    'fil2_keytrack': ('SFZ v2', 'Performance Parameters/Filter'),
    'fil2_type': ('SFZ v2', 'Performance Parameters/Filter'),
    'fil2_veltrack': ('SFZ v2', 'Performance Parameters/Filter'),
    'fileg_attack': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_decay': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_delay': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_depth': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_hold': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_release': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_start': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fileg_sustain': ('SFZ v1', 'Modulation/Envelope Generators'),
    'fillfo_delay': ('SFZ v1', 'Modulation/LFO'),
    'fillfo_depth': ('SFZ v1', 'Modulation/LFO'),
    'fillfo_depth_onccN': ('SFZ v2', 'Modulation/LFO'),
    'fillfo_fade': ('SFZ v1', 'Modulation/LFO'),
    'fillfo_freq': ('SFZ v1', 'Modulation/LFO'),
    'filter_cutoff': ('SFZ v2', 'Effects'),
    'filter_resonance': ('SFZ v2', 'Effects'),
    'filter_type': ('SFZ v2', 'Effects'),
    'fxNtomain': ('SFZ v2', 'Effects'),
    'fxNtomix': ('SFZ v2', 'Effects'),
    'gain_onccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'gain_random': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'gate_attack': ('SFZ v2', 'Effects'),
    'gate_onccN': ('SFZ v2', 'Effects'),
    'gate_release': ('SFZ v2', 'Effects'),
    'gate_stlink': ('SFZ v2', 'Effects'),
    'gate_threshold': ('SFZ v2', 'Effects'),
    'group': ('SFZ v1', 'Instrument Settings/Voice Lifecycle'),
    'hibend': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'hibpm': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'hiccN': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'hichan': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'hichanaft': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'hikey': ('SFZ v1', 'Region Logic/Key Mapping'),
    'hipolyaft': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'hiprog': ('SFZ v2', 'Region Logic/MIDI Conditions'),
    'hirand': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'hitimer': ('SFZ v2', 'Region Logic/Internal Conditions'),
    'hivel': ('SFZ v1', 'Region Logic/Key Mapping'),
    'hpf_2p_sv': ('SFZ v2', 'Performance Parameters/Filter'),
    'hpf_4p': ('SFZ v2', 'Performance Parameters/Filter'),
    'hpf_6p': ('SFZ v2', 'Performance Parameters/Filter'),
    'image': ('SFZ v2', 'Loading'),
    'internal': ('SFZ v2', 'Effects'),
    'key': ('SFZ v1', 'Region Logic/Key Mapping'),
    'lfoN_amplitude': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_bitred': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_count': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_cutoff': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_cutoff2': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_decim': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_delay': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_depth_lfoX': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_depthadd_lfoX': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_drive': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_eqXbw': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_eqXfreq': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_eqXgain': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_fade': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_freq': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_freq_lfoX': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_noiselevel': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_noisestep': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_noisetone': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_pan': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_phase': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_pitch': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_resonance': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_resonance2': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_smooth': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_steps': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_stepX': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_volume': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_wave': ('SFZ v2', 'Modulation/LFO'),
    'lfoN_width': ('SFZ v2', 'Modulation/LFO'),
    'load_end': ('SFZ v2', 'Loading'),
    'load_mode': ('SFZ v2', 'Loading'),
    'load_start': ('SFZ v2', 'Loading'),
    'lobend': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'lobpm': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'loccN': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'lochan': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'lochanaft': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'lokey': ('SFZ v1', 'Region Logic/Key Mapping'),
    'loop_count': ('SFZ v2', 'Sound Source/Sample Playback'),
    'loop_crossfade': ('SFZ v2', 'Sound Source/Sample Playback'),
    'loop_end': ('SFZ v1', 'Sound Source/Sample Playback'),
    'loop_lengthccN': ('SFZ v2', 'Sound Source/Sample Playback'),
    'loop_mode': ('SFZ v1', 'Sound Source/Sample Playback'),
    'loop_start': ('SFZ v1', 'Sound Source/Sample Playback'),
    'loop_startccN': ('SFZ v2', 'Sound Source/Sample Playback'),
    'loop_tune': ('SFZ v2', 'Sound Source/Sample Playback'),
    'loop_type': ('SFZ v2', 'Sound Source/Sample Playback'),
    'lopolyaft': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'loprog': ('SFZ v2', 'Region Logic/MIDI Conditions'),
    'lorand': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'lotimer': ('SFZ v2', 'Region Logic/Internal Conditions'),
    'lovel': ('SFZ v1', 'Region Logic/Key Mapping'),
    'lpf_2p_sv': ('SFZ v2', 'Performance Parameters/Filter'),
    'lpf_4p': ('SFZ v2', 'Performance Parameters/Filter'),
    'lpf_6p': ('SFZ v2', 'Performance Parameters/Filter'),
    'md5': ('SFZ v2', 'Sound Source/Sample Playback'),
    'noise_filter': ('SFZ v2', 'Performance Parameters/Filter'),
    'noise_level': ('SFZ v2', 'Performance Parameters/Filter'),
    'noise_step': ('SFZ v2', 'Performance Parameters/Filter'),
    'noise_stereo': ('SFZ v2', 'Performance Parameters/Filter'),
    'noise_tone': ('SFZ v2', 'Performance Parameters/Filter'),
    'note_offset': ('SFZ v2', 'Instrument Settings'),
    'note_polyphony': ('SFZ v2', 'Instrument Settings/Voice Lifecycle'),
    'note_selfmask': ('SFZ v2', 'Instrument Settings/Voice Lifecycle'),
    'octave_offset': ('SFZ v2', 'Instrument Settings'),
    'off_by': ('SFZ v1', 'Instrument Settings/Voice Lifecycle'),
    'off_mode': ('SFZ v1', 'Instrument Settings/Voice Lifecycle'),
    'offset': ('SFZ v1', 'Sound Source/Sample Playback'),
    'offset_onccN': ('SFZ v2', 'Sound Source/Sample Playback'),
    'offset_random': ('SFZ v1', 'Sound Source/Sample Playback'),
    'on_hiccN': ('SFZ v1', 'Region Logic/Triggers'),
    'on_loccN': ('SFZ v1', 'Region Logic/Triggers'),
    'oscillator': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_detune': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_mod_depth': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_mode': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_multi': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_phase': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_quality': ('SFZ v2', 'Wavetable Oscillator'),
    'oscillator_table_size': ('SFZ v2', 'Wavetable Oscillator'),
    'output': ('SFZ v1', 'Instrument Settings/Voice Lifecycle'),
    'pan': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'pan_curveccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'pan_keycenter': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'pan_keytrack': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'pan_onccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'pan_smoothccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'pan_stepccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'pan_veltrack': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'phase': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'phaser_depth': ('SFZ v2', 'Effects'),
    'phaser_feedback': ('SFZ v2', 'Effects'),
    'phaser_freq': ('SFZ v2', 'Effects'),
    'phaser_phase_onccN': ('SFZ v2', 'Effects'),
    'phaser_stages': ('SFZ v2', 'Effects'),
    'phaser_waveform': ('SFZ v2', 'Effects'),
    'phaser_wet': ('SFZ v2', 'Effects'),
    'pink': ('SFZ v2', 'Performance Parameters/Filter'),
    'pitch_attack': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_curveccN': ('SFZ v2', 'Performance Parameters/Pitch'),
    'pitch_decay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_delay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_depth': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_hold': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_keycenter': ('SFZ v1', 'Performance Parameters/Pitch'),
    'pitch_keytrack': ('SFZ v1', 'Performance Parameters/Pitch'),
    'pitch_onccN': ('SFZ v2', 'Performance Parameters/Pitch'),
    'pitch_random': ('SFZ v1', 'Performance Parameters/Pitch'),
    'pitch_release': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_smoothccN': ('SFZ v2', 'Performance Parameters/Pitch'),
    'pitch_stepccN': ('SFZ v2', 'Performance Parameters/Pitch'),
    'pitch_sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2attack': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2decay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2delay': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2depth': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2hold': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2release': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_vel2sustain': ('SFZ v2', 'Modulation/Envelope Generators'),
    'pitch_veltrack': ('SFZ v1', 'Performance Parameters/Pitch'),
    'pitcheg_attack': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_decay': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_delay': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_depth': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_hold': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_release': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_start': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitcheg_sustain': ('SFZ v1', 'Modulation/Envelope Generators'),
    'pitchlfo_delay': ('SFZ v1', 'Modulation/LFO'),
    'pitchlfo_depth': ('SFZ v1', 'Modulation/LFO'),
    'pitchlfo_depth_onccN': ('SFZ v2', 'Modulation/LFO'),
    'pitchlfo_fade': ('SFZ v1', 'Modulation/LFO'),
    'pitchlfo_freq': ('SFZ v1', 'Modulation/LFO'),
    'pkf_2p': ('SFZ v2', 'Performance Parameters/Filter'),
    'polyphony': ('SFZ v2', 'Instrument Settings/Voice Lifecycle'),
    'position': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'release_key': ('SFZ v2', 'Region Logic/Triggers'),
    'resonance': ('SFZ v1', 'Performance Parameters/Filter'),
    'resonance_curveccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'resonance_onccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'resonance_smoothccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'resonance_stepccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'resonance2': ('SFZ v2', 'Performance Parameters/Filter'),
    'resonance2_ccN': ('SFZ v2', 'Performance Parameters/Filter'),
    'reverb_damp': ('SFZ v2', 'Effects'),
    'reverb_dry': ('SFZ v2', 'Effects'),
    'reverb_input': ('SFZ v2', 'Effects'),
    'reverb_predelay': ('SFZ v2', 'Effects'),
    'reverb_size': ('SFZ v2', 'Effects'),
    'reverb_tone': ('SFZ v2', 'Effects'),
    'reverb_type': ('SFZ v2', 'Effects'),
    'reverb_wet': ('SFZ v2', 'Effects'),
    'reverse_hiccN': ('SFZ v2', 'Sound Source/Sample Playback'),
    'reverse_loccN': ('SFZ v2', 'Sound Source/Sample Playback'),
    'rt_dead': ('SFZ v2', 'Instrument Settings/Voice Lifecycle'),
    'rt_decay': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'sample': ('SFZ v1', 'Sound Source/Sample Playback'),
    'sample_fadeout': ('SFZ v2', 'Sound Source/Sample Playback'),
    'sample_quality': ('SFZ v2', 'Loading'),
    'seq_length': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'seq_position': ('SFZ v1', 'Region Logic/Internal Conditions'),
    'set_ccN': ('SFZ v2', 'Instrument Settings'),
    'sostenuto_cc': ('ARIA', 'Region Logic/MIDI Conditions'),
    'sostenuto_lo': ('ARIA', 'Region Logic/MIDI Conditions'),
    'sostenuto_sw': ('SFZ v2', 'Region Logic/MIDI Conditions'),
    'start_hiccN': ('SFZ v2', 'Region Logic/Triggers'),
    'start_loccN': ('SFZ v2', 'Region Logic/Triggers'),
    'static_cyclic_level': ('SFZ v2', 'Effects'),
    'static_cyclic_time': ('SFZ v2', 'Effects'),
    'static_filter': ('SFZ v2', 'Effects'),
    'static_level': ('SFZ v2', 'Effects'),
    'static_random_level': ('SFZ v2', 'Effects'),
    'static_random_maxtime': ('SFZ v2', 'Effects'),
    'static_random_mintime': ('SFZ v2', 'Effects'),
    'static_stereo': ('SFZ v2', 'Effects'),
    'static_tone': ('SFZ v2', 'Effects'),
    'stop_beats': ('SFZ v2', 'Sound Source/Sample Playback'),
    'stop_hiccN': ('SFZ v2', 'Region Logic/Triggers'),
    'stop_loccN': ('SFZ v2', 'Region Logic/Triggers'),
    'strings_number': ('SFZ v2', 'Effects'),
    'strings_wet_onccN': ('SFZ v2', 'Effects'),
    'sustain_cc': ('ARIA', 'Region Logic/MIDI Conditions'),
    'sustain_lo': ('ARIA', 'Region Logic/MIDI Conditions'),
    'sustain_sw': ('SFZ v2', 'Region Logic/MIDI Conditions'),
    'sw_default': ('SFZ v2', 'Region Logic/MIDI Conditions'),
    'sw_down': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sw_hikey': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sw_last': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sw_lokey': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sw_previous': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sw_up': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sw_vel': ('SFZ v1', 'Region Logic/MIDI Conditions'),
    'sync_beats': ('SFZ v1', 'Sound Source/Sample Playback'),
    'sync_offset': ('SFZ v1', 'Sound Source/Sample Playback'),
    'tdfir_dry': ('SFZ v2', 'Effects'),
    'tdfir_gain': ('SFZ v2', 'Effects'),
    'tdfir_impulse': ('SFZ v2', 'Effects'),
    'tdfir_wet': ('SFZ v2', 'Effects'),
    'transpose': ('SFZ v1', 'Performance Parameters/Pitch'),
    'trigger': ('SFZ v1', 'Region Logic/Triggers'),
    'tune': ('SFZ v1', 'Performance Parameters/Pitch'),
    'type': ('SFZ v2', 'Effects'),
    'vNNN': ('SFZ v2', 'Curves'),
    'volume': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'volume_curveccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'volume_onccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'volume_smoothccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'volume_stepccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'waveguide': ('SFZ v2', 'Sound Source/Sample Playback'),
    'width': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'width_curveccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'width_onccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'width_smoothccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'width_stepccN': ('SFZ v2', 'Performance Parameters/Amplifier'),
    'xf_cccurve': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xf_keycurve': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xf_velcurve': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfin_hiccN': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfin_hikey': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfin_hivel': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfin_loccN': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfin_lokey': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfin_lovel': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfout_hiccN': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfout_hikey': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfout_hivel': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfout_loccN': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfout_lokey': ('SFZ v1', 'Performance Parameters/Amplifier'),
    'xfout_lovel': ('SFZ v1', 'Performance Parameters/Amplifier'),
}
TEMPLATES = {
    k: re.compile(
        ''.join(r'\d+' if c in 'NX' else '.*' if c == '*' else re.escape(c) for c in k)
    )
    for k in STANDARD_OPCODES
    if any(c in k for c in 'NX*')
}
LFO_PARAMETER_CC = re.compile(
    r'(lfo\d+|amplfo|pitchlfo|fillfo)_'
    r'(freq|depth|pitch|volume|amplitude|pan|width|position|cutoff[12]?|resonance[12]?|'
    r'eq[123](?:freq|gain|bw))_'
    r'(oncc|curvecc|stepcc|smoothcc)(\d+)'
)
LEGACY_LFO_PARAMETER_ALIAS = re.compile(r'(amplfo|pitchlfo|fillfo)_(freq|depth)cc(\d+)')
LEGACY_LFO_PRESSURE = re.compile(
    r'(amplfo|pitchlfo|fillfo)_(freq|depth)(chanaft|polyaft)'
)
NUMBERED_LFO = re.compile(
    r'lfo(\d+)_(freq\w*|phase\w*|delay\w*|fade\w*|wave\d*|pitch\w*|volume\w*|pan\w*|'
    r'cutoff\w*|resonance\w*|amplitude\w*|position\w*|width\w*|'
    r'eq[123](?:freq|gain|bw)(?:_\w+)?|'
    r'beats\w*|steps|step\d+\w*|count|offset\d*|ratio\d*|scale\d*)'
)
NUMBERED_EQ_FIELDS = {
    f'eq{i}{n}': (i, n) for i in range(1, 4) for n in ('freq', 'gain', 'bw')
}
FLEX_ENVELOPE_DESTINATIONS = (
    *NUMBERED_EQ_FIELDS,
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
)
FLEX_ENVELOPE_FIELDS = {
    'sustain',
    'dynamic',
    *FLEX_ENVELOPE_DESTINATIONS,
    'cutoff1',
    'resonance1',
    *(f'{n}{i}' for n in ('time', 'level', 'shape') for i in range(8)),
}
NUMBERED_LFO_FIELDS = {
    *NUMBERED_EQ_FIELDS,
    'resonance',
    'resonance1',
    'resonance2',
    'cutoff',
    'cutoff1',
    'cutoff2',
    'freq',
    'beats',
    'phase',
    'delay',
    'fade',
    'pitch',
    'volume',
    'amplitude',
    'pan',
    'position',
    'width',
    'steps',
    *(f'step{index}' for index in range(1, 129)),
    *(
        f'{name}{index}'
        for name in ('wave', 'offset', 'ratio', 'scale')
        for index in ('', *range(1, 9))
    ),
}
