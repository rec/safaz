from fractions import Fraction
from math import inf, nextafter
from typing import Literal

import pytest
from envelfo import patch
from envelfo.runtime import envelfo_at, initial_envelfo
from ufor import envelfo, modulation
from ufor.interface import ScoreReference
from ufor.samples import controls, processing
from ufor.samples.metadata import AudioMetadata
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest
from safaz.modulators import DirectKeyPressureResponse


def compile_modulation(
    text: str,
    pitch: Literal[
        'diagnose', 'sfizz_parabolic', 'sfizz_waveforms'
    ] = 'sfizz_parabolic',
    amplitude: Literal['diagnose', 'sfizz_parabolic'] = 'sfizz_parabolic',
    midi: bool = False,
    bend: Literal['diagnose', 'sfizz_symmetric', 'portable_ramp'] = 'sfizz_symmetric',
    document: bool = False,
    pitch_cc: Literal['diagnose', 'portable_ramp', 'sfizz_callback'] = 'diagnose',
    volume_cc: Literal['diagnose', 'portable_ramp', 'sfizz_callback'] = 'diagnose',
    amplitude_cc: Literal['diagnose', 'portable_ramp', 'sfizz_callback'] = 'diagnose',
    pan_cc: Literal['diagnose', 'portable_ramp'] = 'diagnose',
    direct_key_pressure: DirectKeyPressureResponse = 'diagnose',
    pan_lfo: Literal['diagnose', 'sfizz_waveforms', 'portable_seeded'] = 'diagnose',
    flex_envelope: Literal['diagnose', 'portable_linear'] = 'diagnose',
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(
            text
            if document
            else '<region> sample=a.wav key=60 loop_mode=one_shot ' + text
        ),
        name='test',
        title='Test',
        assets={
            'a.wav': AudioMetadata(
                channels=1,
                sample_rate=48000,
                frames=48000,
                encoding='WAV/PCM_16',
                byte_length=96044,
                sha256='0' * 64,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=['left', 'right'],
        pitch_lfo_response=pitch,
        amplitude_lfo_response=amplitude,
        pitch_bend_response=bend,
        pitch_cc_response=pitch_cc,
        volume_cc_response=volume_cc,
        amplitude_cc_response=amplitude_cc,
        pan_cc_response=pan_cc,
        direct_key_pressure_response=direct_key_pressure,
        pan_lfo_response=pan_lfo,
        flex_envelope_response=flex_envelope,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if midi
        else None,
    )


@pytest.mark.parametrize('velocity', [0, 100])
def test_pitch_and_amplitude_lfos_export_and_round_trip(velocity: int) -> None:
    bend = 'bend_up=700 bend_down=-150 ' if velocity else ''
    original = compile_modulation(
        f'{bend}pitchlfo_freq=2.00000000000000001 pitchlfo_depth=-333.5 '
        f'amp_veltrack={velocity} pitch_keytrack=-150 pitch_veltrack=1200 '
        'amp_keytrack=-0.15 amp_keycenter=50 volume=-8 '
        'amplfo_freq=4 amplfo_depth=-2.2 amplfo_delay=0.00004 amplfo_fade=0.2 tune=17',
        midi=bool(bend),
    )
    assert original.complete and original.instrument is not None
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(exported.contents, document=True, midi=bool(bend))
    assert restored.complete and restored.instrument is not None
    before, after = original.instrument.body.slots[0], restored.instrument.body.slots[0]
    assert after.envelfos == before.envelfos
    assert after.bindings == before.bindings
    assert after.modulation == before.modulation
    assert restored.binding == original.binding


@pytest.mark.parametrize('milliseconds', [1, 65535])
def test_smoothed_pitch_bend_preserves_the_authored_ramp_on_round_trip(
    milliseconds: int,
) -> None:
    original = compile_modulation(
        f'bend_up=1200 bend_down=-300 bend_smooth={milliseconds}',
        midi=True,
        bend='portable_ramp',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    binding = next(b for b in slot.bindings if b.name == 'pitch-bend')
    assert isinstance(binding, processing.ControlBinding)
    assert binding.smoothing == Fraction(milliseconds, 1000)
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents, document=True, midi=True, bend='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].bindings == slot.bindings
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize('curve', range(7))
def test_pitch_cc_preserves_curve_and_smoothing_through_export(curve: int) -> None:
    original = compile_modulation(
        f'tune_cc10=-700 pitch_curvecc10={curve} pitch_smoothcc10=11 amp_veltrack=0',
        midi=True,
        pitch_cc='portable_ramp',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    default = original.instrument.body.settings.controls['cc-10'].default
    assert default == 0.5
    x = 64 / 127
    gain = (x, 2 * x - 1, 1 - x, 1 - 2 * x, x * x, x**0.5, (1 - x) ** 0.5)[curve]
    measured = modulation.evaluate(
        slot.modulation, {'pitch-cc-10': modulation.SourceValue(value=x)}
    )
    assert measured[0].value == pytest.approx(-700 * gain)
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    assert 'set_cc10=' not in exported.contents
    restored = compile_modulation(
        exported.contents, document=True, midi=True, pitch_cc='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].bindings == slot.bindings
    assert restored.instrument.body.slots[0].modulation == slot.modulation
    assert restored.instrument.body.settings.controls['cc-10'].default == default


@pytest.mark.parametrize('curve', range(8))
def test_volume_cc_scales_gain_in_db_and_round_trips_with_pitch(curve: int) -> None:
    original = compile_modulation(
        '<curve> curve_index=7 v000=-0.5 v064=0.25 v127=1.1\n'
        '<region> sample=a.wav loop_mode=one_shot gain_cc10=-48.5 '
        f'volume_curvecc10={curve} '
        'volume_smoothcc10=11 pitch_oncc10=100 amp_veltrack=0',
        document=True,
        midi=True,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    x = 64.5 / 127
    left, right = 64 / 127, 65 / 127
    factor = (
        x,
        2 * x - 1,
        1 - x,
        1 - 2 * x,
        (left**2 + right**2) / 2,
        (left**0.5 + right**0.5) / 2,
        ((1 - left) ** 0.5 + (1 - right) ** 0.5) / 2,
        0.25 + 0.5 * (1.1 - 0.25) / 63,
    )[curve]
    resolved = {
        p.target.parameter: p.value
        for p in modulation.evaluate(
            slot.modulation,
            {
                n: modulation.SourceValue(value=x)
                for n in ('pitch-cc-10', 'volume-cc-10')
            },
        )
    }
    assert resolved == pytest.approx(
        {'amplitude': 10 ** (-48.5 * factor / 20), 'tuning_cents': 100 * x}
    )
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents,
        document=True,
        midi=True,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].bindings == slot.bindings
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_direct_channel_pressure_round_trips_pitch_and_volume_with_ordinary_cc() -> (
    None
):
    original = compile_modulation(
        'tune_cc129=-300 gain_oncc129=6 pitch_oncc1=25 amp_veltrack=0',
        midi=True,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
    )
    assert original.complete and original.instrument is not None, original.unimplemented
    assert original.binding is not None
    (channel,) = original.binding.body.midi
    assert channel.channel_pressure == 'channel-pressure'
    assert sorted(c.number for c in channel.controllers) == [1, 64]
    assert original.instrument.body.settings.controls['channel-pressure'] == (
        controls.ControlDeclaration()
    )
    (slot,) = original.instrument.body.slots
    assert {
        b.name
        for b in slot.bindings
        if isinstance(b, processing.ControlBinding)
        and b.control == channel.channel_pressure
    } == {'pitch-cc-129', 'volume-cc-129'}
    values = modulation.evaluate(
        slot.modulation,
        {
            'pitch-cc-1': modulation.SourceValue(value=1),
            'pitch-cc-129': modulation.SourceValue(value=0.5),
            'volume-cc-129': modulation.SourceValue(value=0.5),
        },
    )
    assert {v.target.parameter: v.value for v in values} == pytest.approx(
        {'amplitude': 10 ** (3 / 20), 'tuning_cents': -125}
    )
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    assert 'pitch_oncc129=-300' in exported.contents
    assert 'volume_oncc129=6' in exported.contents
    assert 'set_cc129=' not in exported.contents
    restored = compile_modulation(
        exported.contents,
        document=True,
        midi=True,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
    )
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.binding == original.binding
    assert restored.instrument.body.slots[0].bindings == slot.bindings
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize(
    ('opcode', 'midi', 'reason'),
    [
        ('pitch_oncc129', False, 'shared MIDI channel binding'),
        ('volume_oncc129', False, 'shared MIDI channel binding'),
        ('amplitude_oncc129', False, 'shared MIDI channel binding'),
        ('pan_oncc129', False, 'shared MIDI channel binding'),
        ('pitch_oncc130', True, 'first requesting voice'),
        ('volume_oncc130', True, 'first requesting voice'),
        ('amplitude_oncc130', True, 'first requesting voice'),
        ('pan_oncc130', True, 'first requesting voice'),
        ('volume_curvecc129', True, 'plain volume depth'),
        ('amplitude_smoothcc129', True, 'plain amplitude depth'),
        ('pan_stepcc129', True, 'plain pan depth'),
    ],
)
def test_direct_pressure_diagnostics_keep_the_authored_opcode_location(
    opcode: str, midi: bool, reason: str
) -> None:
    result = compile_modulation(
        f'{opcode}=6 amp_veltrack=0',
        midi=midi,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
        amplitude_cc='portable_ramp',
        pan_cc='portable_ramp',
    )
    assert result.instrument is not None
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == opcode
    assert reason in issue.reason
    assert result.instrument.body.slots[0].modulation.routes == []


@pytest.mark.parametrize(
    ('target', 'depth'),
    [('pitch', 1200), ('volume', 6), ('amplitude', -50), ('pan', 200)],
)
@pytest.mark.parametrize('profile', ['portable_step', 'sfizz_callback'])
def test_direct_key_pressure_round_trips_only_with_explicit_profile(
    target: str, depth: int, profile: DirectKeyPressureResponse
) -> None:
    options = dict(
        midi=True,
        direct_key_pressure=profile,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
        amplitude_cc='portable_ramp',
        pan_cc='portable_ramp',
    )
    imported = compile_modulation(f'{target}_oncc130={depth} amp_veltrack=0', **options)
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    assert imported.binding.body.midi[0].polyphonic_pressure
    assert imported.instrument.body.settings.key_pressure_control == 'key-pressure'
    (slot,) = imported.instrument.body.slots
    (source,) = slot.modulation.sources
    assert source.scope == 'trigger'
    (binding,) = slot.bindings
    assert binding == processing.ControlBinding(
        name=source.name,
        control='key-pressure',
        smoothing=Fraction(0),
        callback=processing.CallbackControlResponse(
            points=[0, 1], key_pressure_group='sfz-curve-0'
        )
        if profile == 'sfizz_callback'
        else None,
    )
    declined = exporter.write(imported.instrument, midi_binding=imported.binding)
    assert not declined.complete
    assert f'{target}_oncc130=' not in declined.contents
    alternate = 'portable_step' if profile == 'sfizz_callback' else 'sfizz_callback'
    declined = exporter.write(
        imported.instrument,
        midi_binding=imported.binding,
        direct_key_pressure_response=alternate,
    )
    assert not declined.complete
    assert f'{target}_oncc130=' not in declined.contents
    exported = exporter.write(
        imported.instrument,
        midi_binding=imported.binding,
        direct_key_pressure_response=profile,
    )
    assert exported.complete, exported.unimplemented
    assert f'{target}_oncc130={depth}' in exported.contents
    restored = compile_modulation(exported.contents, document=True, **options)
    assert restored.complete and restored.instrument and restored.binding, (
        restored.unimplemented
    )
    assert restored.binding.body == imported.binding.body
    assert restored.instrument.body.slots[0].bindings == slot.bindings
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize(('first_curve', 'second_curve'), [(7, 8), (0, 7)])
def test_callback_key_pressure_preserves_distinct_curve_identities(
    first_curve: int, second_curve: int
) -> None:
    source = (
        f'<curve> curve_index={first_curve} v000=-0.5 v127=0.75\n'
        f'<curve> curve_index={second_curve} v000=-0.5 v127=0.75\n'
        '<global> sample=a.wav amp_veltrack=0 loop_mode=one_shot\n'
        f'<region> key=60 pitch_oncc130=800 pitch_curvecc130={first_curve} '
        f'pitch_stepcc130=28 volume_oncc130=20 volume_curvecc130={first_curve} '
        'volume_stepcc130=0.7\n'
        f'<region> key=61 volume_oncc130=20 volume_curvecc130={second_curve} '
        'volume_stepcc130=0.7\n'
        '<region> key=62 volume_oncc130=6 volume_curvecc130=9 '
        'pitch_oncc1=120 pitch_stepcc1=15\n'
    )
    options = dict(
        midi=True,
        document=True,
        direct_key_pressure='sfizz_callback',
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
    )
    result = compile_modulation(source, **options)
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    first, second, _ = result.instrument.body.slots
    pitch, volume = first.bindings
    (other,) = second.bindings
    assert isinstance(pitch, processing.ControlBinding) and pitch.callback is not None
    assert (
        isinstance(volume, processing.ControlBinding)
        and volume.callback == pitch.callback
    )
    assert isinstance(other, processing.ControlBinding) and other.callback is not None
    assert other.callback.points == pitch.callback.points
    assert other.callback.key_pressure_group != pitch.callback.key_pressure_group
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        direct_key_pressure_response='sfizz_callback',
    )
    assert exported.complete, exported.unimplemented
    assert 'curve_index=0\n' not in exported.contents
    assert 'curve_index=9\n' not in exported.contents
    assert 'curve_index=10\n' in exported.contents
    restored = compile_modulation(exported.contents, **options)
    assert restored.complete and restored.instrument, restored.unimplemented
    assert [(s.modulation, s.bindings) for s in restored.instrument.body.slots] == [
        (s.modulation, s.bindings) for s in result.instrument.body.slots
    ]


@pytest.mark.parametrize('index', [1, 4])
def test_callback_curve_overrides_diagnose_shared_implicit_midi_routes(
    index: int,
) -> None:
    result = compile_modulation(
        f'<curve> curve_index={index} v000=0 v127=0.75\n'
        '<region> sample=a.wav key=60 loop_mode=one_shot amp_veltrack=0 '
        f'volume_oncc130=6 volume_curvecc130={index}',
        midi=True,
        document=True,
        volume_cc='portable_ramp',
        direct_key_pressure='sfizz_callback',
    )
    assert result.instrument is not None
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'curve_index'
    assert 'implicit MIDI pan or gain' in issue.reason


@pytest.mark.parametrize(
    ('opcode', 'extra', 'midi', 'pitch_profile', 'reason'),
    [
        ('pitch_oncc130', '', False, 'portable_ramp', 'shared MIDI channel binding'),
        ('pitch_oncc130', '', True, 'diagnose', 'pitch_cc_response'),
        ('pitch_oncc130', 'trigger=release', True, 'portable_ramp', 'ordinary note-on'),
        ('pitch_curvecc130', '', True, 'portable_ramp', 'invalid curve'),
        ('pitch_stepcc130', '', True, 'portable_ramp', 'finite and nonnegative'),
        ('pitch_smoothcc130', '', True, 'portable_ramp', 'whole milliseconds'),
    ],
)
def test_key_pressure_requires_a_bound_note_on_route_and_valid_modifiers(
    opcode: str,
    extra: str,
    midi: bool,
    pitch_profile: Literal['diagnose', 'portable_ramp'],
    reason: str,
) -> None:
    result = compile_modulation(
        f'{opcode}=-1 amp_veltrack=0 {extra}',
        midi=midi,
        direct_key_pressure='portable_step',
        pitch_cc=pitch_profile,
    )
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == opcode
    assert reason in issue.reason


@pytest.mark.parametrize('volume_depth,expected_db', [(12, 2.5), (-12, -384 / 127)])
@pytest.mark.parametrize('cc', [1, 130])
def test_controller_steps_quantize_held_levels_and_preserve_the_effective_curve(
    volume_depth: int, expected_db: float, cc: int
) -> None:
    options = dict(
        midi=True,
        pitch_cc='portable_ramp',
        volume_cc='portable_ramp',
        direct_key_pressure='portable_step',
    )
    result = compile_modulation(
        f'pitch_oncc{cc}=800 pitch_curvecc{cc}=1 pitch_stepcc{cc}=37.5 '
        f'pitch_smoothcc{cc}=2 volume_oncc{cc}={volume_depth} '
        f'volume_stepcc{cc}=1.25 amp_veltrack=0',
        **options,
    )
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    resolved = {
        p.target.parameter: p.value
        for p in modulation.evaluate(
            slot.modulation,
            {
                s.name: modulation.SourceValue(value=32 / 127)
                for s in slot.modulation.sources
            },
        )
    }
    assert resolved == pytest.approx(
        {'amplitude': 10 ** (expected_db / 20), 'tuning_cents': -375}
    )
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        direct_key_pressure_response='portable_step',
    )
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(exported.contents, document=True, **options)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation
    assert restored.instrument.body.slots[0].bindings == slot.bindings


@pytest.mark.parametrize(
    ('amplitude', 'gain'),
    [
        ('amplitude_cc1=125', 1.25),
        ('amplitude_oncc1=-50', -0.5),
        ('amplitude_oncc1=0', 0),
        ('amplitude_curvecc1=0', 0),
    ],
)
def test_amplitude_cc_multiplies_volume_gain_and_round_trips(
    amplitude: str, gain: float
) -> None:
    imported = compile_modulation(
        f'{amplitude} volume_oncc1=-6 amp_veltrack=0',
        midi=True,
        volume_cc='portable_ramp',
        amplitude_cc='portable_ramp',
    )
    assert imported.complete and imported.instrument is not None
    slot = imported.instrument.body.slots[0]
    resolved = modulation.evaluate(
        slot.modulation,
        {s.name: modulation.SourceValue(value=1) for s in slot.modulation.sources},
    )
    assert len(resolved) == 1
    assert resolved[0].value == pytest.approx(gain * 10 ** (-6 / 20))
    exported = exporter.write(imported.instrument, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents,
        document=True,
        midi=True,
        volume_cc='portable_ramp',
        amplitude_cc='portable_ramp',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize(
    ('target', 'depth', 'step'),
    [('amplitude', 63, 8), ('volume', 11.25, 2.5), ('pitch', 740.5, 25)],
)
def test_direct_cc_callback_round_trips_a_custom_curve_and_step(
    target: str, depth: float, step: float
) -> None:
    imported = compile_modulation(
        '<curve> curve_index=17 v000=-0.75 v064=0.25 v127=0.9\n'
        '<region> sample=a.wav loop_mode=one_shot amp_veltrack=0 '
        f'{target}_oncc21={depth} {target}_curvecc21=17 '
        f'{target}_stepcc21={step} {target}_smoothcc21=2',
        document=True,
        midi=True,
        pitch_cc='sfizz_callback',
        amplitude_cc='sfizz_callback',
        volume_cc='sfizz_callback',
    )
    assert imported.complete and imported.instrument, imported.unimplemented
    (slot,) = imported.instrument.body.slots
    (binding,) = slot.bindings
    assert isinstance(binding, processing.ControlBinding)
    assert binding.callback is not None
    assert binding.callback.points[64] == 0.25
    assert binding.callback.step > 0

    exported = exporter.write(imported.instrument, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents,
        document=True,
        midi=True,
        pitch_cc='sfizz_callback',
        amplitude_cc='sfizz_callback',
        volume_cc='sfizz_callback',
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    (restored_slot,) = restored.instrument.body.slots
    assert restored_slot.modulation == slot.modulation
    assert restored_slot.bindings == slot.bindings


def test_pan_cc_retains_the_range_before_saturation() -> None:
    imported = compile_modulation(
        'pan=50 pan_oncc1=30 pan_oncc2=25 amp_veltrack=0',
        midi=True,
        pan_cc='portable_ramp',
    )
    assert imported.complete and imported.instrument is not None
    slot = imported.instrument.body.slots[0]
    assert slot.processing.pan == 0.5
    assert [r.source for r in slot.modulation.routes] == [
        'pan-cc-1',
        'pan-cc-2',
    ]
    assert slot.modulation.parameters[0].maximum == pytest.approx(1.05)


@pytest.mark.parametrize('depth', [30, 40])
def test_numbered_pan_lfo_shares_pitch_generator_through_saturation(
    depth: int,
) -> None:
    original = compile_modulation(
        f'lfo1_freq=8 lfo1_pan={depth} lfo1_pitch=100 '
        'pan=40 pan_oncc1=25 amp_veltrack=0',
        pitch='sfizz_waveforms',
        midi=True,
        pan_cc='portable_ramp',
        pan_lfo='sfizz_waveforms',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    targets = [r.target.parameter for r in slot.modulation.routes]
    assert targets.count('pan') == 2 and 'tuning_cents' in targets
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents,
        document=True,
        midi=True,
        pitch='sfizz_waveforms',
        pan_cc='portable_ramp',
        pan_lfo='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_flexible_pan_envelope_contributes_to_saturation_and_preserves_pitch() -> None:
    result = compile_modulation(
        'pan=40 pan_oncc1=25 lfo1_freq=8 lfo1_pan=20 '
        'eg1_pan=20 eg1_pitch=100 eg1_time0=0.1 eg1_level0=1 '
        'eg1_time1=0.1 eg1_level1=0 amp_veltrack=0',
        midi=True,
        pan_cc='portable_ramp',
        pan_lfo='sfizz_waveforms',
        flex_envelope='portable_linear',
    )
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert set(slot.envelfos) == {'flex-envelope-1', 'numbered-lfo-1'}
    targets = [r.target.parameter for r in slot.modulation.routes]
    assert targets.count('pan') == 3 and 'tuning_cents' in targets


def test_numbered_pan_sample_hold_round_trips_with_the_seeded_profile() -> None:
    text = 'lfo1_freq=8 lfo1_wave=12 lfo1_pan=40 amp_veltrack=0'
    diagnosed = compile_modulation(text, pan_lfo='sfizz_waveforms')
    assert [d.location.opcode for d in diagnosed.unimplemented] == ['lfo1_pan']
    original = compile_modulation(text, pan_lfo='portable_seeded')
    assert original.complete and original.instrument is not None
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents, document=True, pan_lfo='portable_seeded'
    )
    assert restored.complete and restored.instrument is not None
    original_slot = original.instrument.body.slots[0]
    restored_slot = restored.instrument.body.slots[0]
    assert restored_slot.modulation == original_slot.modulation
    assert restored_slot.envelfos == original_slot.envelfos


@pytest.mark.parametrize(
    ('amplitude', 'start', 'end', 'smooth'),
    [
        (
            'amplitude_oncc1=50 amplitude_curvecc1=1',
            -0.5,
            0.5,
            0,
        ),
        (
            'amplitude_oncc1=-50 amplitude_curvecc1=2',
            -0.5,
            0,
            0,
        ),
        (
            'amplitude_oncc1=-50 amplitude_stepcc1=25 amplitude_smoothcc1=10',
            0,
            -0.5,
            10,
        ),
    ],
)
def test_signed_amplitude_cc_curves_and_smoothing_round_trip(
    amplitude: str, start: float, end: float, smooth: int
) -> None:
    imported = compile_modulation(
        f'{amplitude} amp_veltrack=0',
        midi=True,
        amplitude_cc='portable_ramp',
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    slot = imported.instrument.body.slots[0]
    (route,) = slot.modulation.routes
    assert [p.amount for p in route.points] == [start, end]
    assert slot.bindings[0].smoothing == Fraction(smooth, 1000)
    exported = exporter.write(imported.instrument, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents, document=True, midi=True, amplitude_cc='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots[0].modulation == slot.modulation
    assert restored.instrument.body.slots[0].bindings == slot.bindings


def test_signed_amplitude_cc_retains_a_stepped_custom_curve() -> None:
    original = compile_modulation(
        '<curve> curve_index=7 v000=-1 v064=0.25 v127=1\n'
        '<region> sample=a.wav amp_veltrack=0 loop_mode=no_loop '
        'amplitude_oncc1=50 amplitude_curvecc1=7 amplitude_stepcc1=20',
        document=True,
        midi=True,
        amplitude_cc='portable_ramp',
    )
    assert original.complete and original.instrument is not None, original.unimplemented
    slot = original.instrument.body.slots[0]
    (route,) = slot.modulation.routes
    assert [route.points[i].amount for i in (0, 64, 127)] == [-0.4, 0, 0.4]
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents, document=True, midi=True, amplitude_cc='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_two_negative_amplitude_cc_factors_retain_the_positive_product() -> None:
    imported = compile_modulation(
        'amplitude_oncc1=-200 amplitude_oncc2=-300 amp_veltrack=0',
        midi=True,
        amplitude_cc='portable_ramp',
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    slot = imported.instrument.body.slots[0]
    (parameter,) = slot.modulation.parameters
    assert (parameter.minimum, parameter.maximum, parameter.default) == (-3, 6, 1)
    (resolved,) = modulation.evaluate(
        slot.modulation,
        {s.name: modulation.SourceValue(value=1) for s in slot.modulation.sources},
    )
    assert resolved.value == 6
    exported = exporter.write(imported.instrument, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents, document=True, midi=True, amplitude_cc='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_sparse_pitch_cc_curves_keep_sfizz_indexing_and_round_trip() -> None:
    original = compile_modulation(
        '<curve> v064=0.25\n'
        '<curve> curve_index=1 v000=-0.5 v064=0.4 v064=0.75\n'
        '<curve> v064=0.9\n'
        '<region> sample=a.wav loop_mode=one_shot pitch_oncc1=900 pitch_curvecc1=1 '
        'pitch_oncc2=900 pitch_curvecc2=1 pitch_oncc3=300 pitch_curvecc3=7 '
        'pitch_oncc4=100 pitch_curvecc4=8 amp_veltrack=0',
        document=True,
        midi=True,
        pitch_cc='portable_ramp',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    measured = modulation.evaluate(
        slot.modulation,
        {
            f'pitch-cc-{number}': modulation.SourceValue(value=value)
            for number, value in [(1, 64 / 127), (2, 1), (3, 32 / 127), (4, 0.5)]
        },
    )
    assert measured[0].value == pytest.approx(900 * 0.75 + 900 + 300 * 0.125 + 50)
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('<curve>') == 2
    restored = compile_modulation(
        exported.contents, document=True, midi=True, pitch_cc='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_invalid_pitch_cc_curve_does_not_fall_back_to_a_predefined_curve() -> None:
    result = compile_modulation(
        '<curve> curve_index=1 v000=0 v127=nan\n'
        '<region> sample=a.wav pitch_oncc1=900 pitch_curvecc1=1 pitch_oncc2=300 '
        'amp_veltrack=0',
        document=True,
        midi=True,
        pitch_cc='portable_ramp',
    )
    assert result.instrument is not None
    assert [r.name for r in result.instrument.body.slots[0].modulation.routes] == [
        'pitch-cc-2'
    ]
    assert any('invalid curve' in i.reason for i in result.unimplemented)


@pytest.mark.parametrize(
    'up,down,step',
    [(800, -400, 100), (-713.91, 614.05, 3.125), (37.1, -93.9, 111.1)],
)
def test_stepped_pitch_bend_round_trips_its_playable_levels(
    up: float, down: float, step: float
) -> None:
    original = compile_modulation(
        f'bend_up={up} bend_down={down} bend_step={step} amp_veltrack=0',
        midi=True,
        bend='portable_ramp',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    if up == 800:
        negative_edge = -8191 / (4 * 8192)
        for value, amount in (
            (-1, -400),
            (-8191 / 8192, -400),
            (negative_edge, -100),
            (nextafter(negative_edge, inf), 0),
            (0, 0),
            (nextafter(0.125, -inf), 0),
            (0.125, 100),
            (1, 800),
        ):
            measured = modulation.evaluate(
                slot.modulation, {'pitch-bend': modulation.SourceValue(value=value)}
            )
            assert measured[0].value == amount
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = compile_modulation(
        exported.contents, document=True, midi=True, bend='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize('depth', [-1200, 333.5, 1200])
@pytest.mark.parametrize('delay,fade', [(0, 0), (0.1, 0.2)])
def test_pitch_lfo_uses_signed_cents_and_delayed_voice_phase(
    depth: float, delay: float, fade: float
) -> None:
    result = compile_modulation(
        f'pitchlfo_freq=2 pitchlfo_depth={depth} pitchlfo_delay={delay} '
        f'pitchlfo_fade={fade} tune=17 pitch_veltrack=100'
    )
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    oscillator = slot.envelfos['sfz-pitch-lfo']
    for at in [
        Fraction(0),
        Fraction(1, 20),
        Fraction(1, 5),
        Fraction(3, 8),
        Fraction(1),
    ]:
        if isinstance(oscillator, envelfo.Patch):
            value = patch.advance_patch(
                oscillator,
                patch.initial_patch(oscillator, Fraction(0)),
                at,
                next_delivery=at + 1,
            ).values['signal']
        else:
            value = envelfo_at(
                oscillator, initial_envelfo(oscillator, Fraction(0)), at
            ).value
        age = max(0, float(at) - delay)
        gate = 0 if float(at) < delay else min(1, age / fade) if fade else 1
        x = 2 * ((2 * age) % 1) - 1
        signal = -4 * x * (1 - abs(x)) * gate
        observed = modulation.evaluate(
            slot.modulation,
            {
                s.name: modulation.SourceValue(
                    value=value if s.name == 'pitch-lfo' else 0.5
                )
                for s in slot.modulation.sources
            },
        )
        assert next(
            v.value for v in observed if v.target.parameter == 'tuning_cents'
        ) == pytest.approx(17 + 50 + depth * signal)


@pytest.mark.parametrize(
    'extra',
    [
        'pitchlfo_delay=-1',
        'pitchlfo_fade=101',
        'pitchlfo_freq=21',
        'pitchlfo_depth=1201',
        'trigger=release',
    ],
)
def test_unverified_pitch_lfo_is_diagnosed_without_generator(extra: str) -> None:
    result = compile_modulation('pitchlfo_freq=2 pitchlfo_depth=100 ' + extra)
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].envelfos == {}
    assert any(f.location.opcode.startswith('pitchlfo_') for f in result.unimplemented)


def test_pitch_lfo_requires_explicit_convention() -> None:
    result = compile_modulation('pitchlfo_freq=2 pitchlfo_depth=100', pitch='diagnose')
    assert not result.complete
    assert 'pitch_lfo_response' in result.unimplemented[0].reason


@pytest.mark.parametrize('depth', [-10, -6, 6, 10])
def test_amplitude_lfo_fades_decibels_before_gain_conversion(depth: float) -> None:
    result = compile_modulation(f'amplfo_freq=2 amplfo_depth={depth} amplfo_fade=0.5')
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    oscillator = slot.envelfos['sfz-amplitude-lfo']
    at = Fraction(1, 16)
    signal = patch.advance_patch(
        oscillator,
        patch.initial_patch(oscillator, Fraction(0)),
        at,
        next_delivery=at + 1,
    ).values['signal']
    assert signal == 0.75 / 8
    observed = modulation.evaluate(
        slot.modulation,
        {
            s.name: modulation.SourceValue(
                value=signal if s.name == 'amplitude-lfo' else 0.5
            )
            for s in slot.modulation.sources
        },
    )
    velocity = modulation.map_value(
        next(r for r in slot.modulation.routes if r.source == 'velocity'), 0.5
    )
    assert next(
        v.value for v in observed if v.target.parameter == 'amplitude'
    ) == pytest.approx(velocity * 10 ** (depth * 0.75 / 8 / 20))


@pytest.mark.parametrize(
    'extra', ['amplfo_depth=11', 'amplfo_delay=-1', 'amplfo_freq=21', 'trigger=release']
)
def test_unverified_amplitude_lfo_remains_diagnosed(extra: str) -> None:
    result = compile_modulation('amplfo_freq=2 amplfo_depth=6 ' + extra)
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].envelfos == {}


def test_amplitude_lfo_requires_its_own_convention() -> None:
    result = compile_modulation('amplfo_freq=2 amplfo_depth=6', amplitude='diagnose')
    assert not result.complete
    assert 'amplitude_lfo_response' in result.unimplemented[0].reason


@pytest.mark.parametrize('up,down', [(200, -200), (1200, -300), (-100, 500), (0, 0)])
def test_pitch_bend_preserves_asymmetric_endpoints_and_center(
    up: int, down: int
) -> None:
    result = compile_modulation(
        f'bend_up={up} bend_down={down} tune=17 pitch_veltrack=100', midi=True
    )
    assert result.complete
    assert result.instrument is not None and result.binding is not None
    assert result.binding.body.midi[0].pitch_bend.control == 'pitch-bend'
    slot = result.instrument.body.slots[0]
    assert next(b for b in slot.bindings if b.name == 'pitch-bend').smoothing == 0
    for bend in [-1, -0.5, 0, 0.5, 1]:
        observed = modulation.evaluate(
            slot.modulation,
            {
                s.name: modulation.SourceValue(
                    value=bend if s.name == 'pitch-bend' else 0.5
                )
                for s in slot.modulation.sources
            },
        )
        assert next(
            v.value for v in observed if v.target.parameter == 'tuning_cents'
        ) == pytest.approx(
            67 + (bend * up if bend >= 0 else min(1, -bend * 8192 / 8191) * down)
        )


@pytest.mark.parametrize(
    'declaration,midi',
    [
        ('bend_up=201', False),
        ('bend_up=12001', True),
        ('bend_smooth=10', True),
        ('bend_step=100', True),
        ('bend_down=-200 trigger=release', True),
    ],
)
def test_unverified_pitch_bend_has_located_diagnostics_and_no_route(
    declaration: str, midi: bool
) -> None:
    result = compile_modulation(declaration, midi=midi)
    assert not result.complete
    assert result.instrument is not None
    assert not any(
        b.name == 'pitch-bend' for b in result.instrument.body.slots[0].bindings
    )
    assert any(f.location.opcode.startswith('bend_') for f in result.unimplemented)


def test_pitch_bend_rejects_mixed_channel_ranges() -> None:
    result = compile_modulation(
        'lochan=1 hichan=1 bend_up=200 <region> sample=a.wav key=60 '
        'loop_mode=one_shot lochan=2 hichan=2 bend_up=200',
        midi=True,
    )
    assert not result.complete
    assert result.binding is None
    assert result.instrument is not None
    assert all(
        not any(b.name == 'pitch-bend' for b in s.bindings)
        for s in result.instrument.body.slots
    )


def test_pitch_bend_convention_is_explicit_even_with_midi_binding() -> None:
    result = compile_modulation('bend_up=200', midi=True, bend='diagnose')
    assert not result.complete
    assert 'sfizz_symmetric' in result.unimplemented[0].reason
