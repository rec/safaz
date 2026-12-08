from fractions import Fraction
from typing import Literal

import pytest
from ufor.envelfo import EnvelopeStageControls
from ufor.interface import ScoreReference
from ufor.samples.metadata import AudioMetadata
from ufor.samples.processing import ControlBinding
from ufor.time import Rate, Timebase

from safaz.compiler import compile_instrument
from safaz.exporter import write
from safaz.flex_envelope import FlexEnvelopeResponse
from safaz.model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest
from safaz.parser import parse


@pytest.mark.parametrize('profile', ['portable_linear', 'sfizz_callback'])
@pytest.mark.parametrize(
    'depths',
    [
        'eg1_pitch=-100 eg1_pitch_oncc1=240 eg1_pitch_oncc2=-60',
        'eg1_pitch=-100 eg1_pitch_cc1=240 eg1_pitch_curvecc1=1 '
        'eg1_pitch_stepcc1=11 eg1_pitch_smoothcc1=25',
        'eg1_pan_oncc1=-25',
        'eg1_pan_oncc129=35 eg1_volume_oncc130=6',
        'eg1_volume=-6 eg1_volume_oncc1=12 eg1_pitch=50',
        'eg1_ampeg=1 eg1_amplitude=-50 eg1_amplitude_oncc1=25.3',
        'eg1_amplitude=50 eg1_amplitude_oncc1=25.3 eg1_amplitude_curvecc1=5 '
        'eg1_amplitude_smoothcc1=10',
        'eg1_amplitude_oncc1=0',
        'cutoff=3000 resonance=6 eg1_cutoff1_oncc1=100 eg1_resonance1_oncc1=3',
        'cutoff=3000 cutoff2=4000 resonance2=6 '
        'eg1_cutoff2_oncc1=100 eg1_resonance2_oncc1=3',
        'eq1_freq=2200 eq1_gain=4 eg1_eq1freq_oncc1=-0.25 '
        'eg1_eq1gain_oncc1=0.25 eg1_eq1bw_oncc1=0.125',
    ],
)
def test_fixed_envelope_destination_depth_round_trips(
    depths: str, profile: Literal['portable_linear', 'sfizz_callback']
) -> None:
    result = _compile(
        '<control> set_cc1=64\n'
        '<region> sample=a.wav loop_mode=no_loop eg1_time0=0.1 '
        f'eg1_level0=0.75 eg1_time1=0.1 {depths}',
        profile=profile,
        filter_response='sfizz_rbj',
        eq_response='sfizz_rbj',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    body = result.instrument.body
    assert body.settings.controls['cc-1'].default == 64 / 127
    exported = write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    assert '_oncc' in exported.contents
    restored = _compile(
        exported.contents,
        profile=profile,
        filter_response='sfizz_rbj',
        eq_response='sfizz_rbj',
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body.slots == body.slots


@pytest.mark.parametrize('profile', ['portable_sampled', 'sfizz_callback'])
def test_fixed_envelope_depth_custom_curve_overrides_built_in_curve(
    profile: Literal['portable_sampled', 'sfizz_callback'],
) -> None:
    result = _compile(
        '<curve> curve_index=0 v000=-0.5 v064=0.25 v127=0.75\n'
        '<region> sample=a.wav loop_mode=no_loop '
        'eg1_time0=0.1 eg1_level0=0.75 eg1_time1=0.1 eg1_pitch_oncc1=240',
        profile=profile,
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    route = next(r for r in slot.modulation.routes if r.target.parameter == 'depth')
    if profile == 'sfizz_callback':
        binding = next(b for b in slot.bindings if b.name == route.source)
        assert isinstance(binding, ControlBinding) and binding.callback is not None
        assert [binding.callback.points[i] for i in (0, 64, 127)] == [-0.5, 0.25, 0.75]
        assert [p.amount for p in route.points] == [-120 / 256, 180 / 256]
    else:
        assert [route.points[i].amount for i in (0, 64, 127)] == [
            -120 / 256,
            60 / 256,
            180 / 256,
        ]
    exported = write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    assert '<curve>' in exported.contents
    restored = _compile(exported.contents, profile=profile)
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body.slots[0] == slot


@pytest.mark.parametrize(
    ('opcode', 'midi'),
    [
        ('eg1_pitch_oncc1=10', False),
        ('eg1_pitch_oncc128=10', True),
        ('eg1_pitch_smoothcc1=10', True),
        ('eg1_amplitude_oncc1=-10', True),
    ],
)
def test_fixed_envelope_reports_unrepresentable_depth_controls(
    opcode: str, midi: bool
) -> None:
    result = _compile(
        f'<region> sample=a.wav eg1_time0=0.1 eg1_level0=0.25 eg1_time1=0.1\n{opcode}',
        profile='portable_linear',
        midi=midi,
    )
    assert result.instrument and not result.complete
    assert any(
        issue.location.opcode == opcode.split('=')[0] and '7-bit CCs' in issue.reason
        for issue in result.unimplemented
    )


@pytest.mark.parametrize(
    ('profile', 'dynamic'),
    [
        ('portable_stage_entry', False),
        ('portable_dynamic', True),
        ('sfizz_callback', False),
        ('sfizz_callback', True),
    ],
)
def test_controlled_amplitude_round_trips_signed_cc_depths_and_shapes(
    profile: FlexEnvelopeResponse,
    dynamic: bool,
) -> None:
    result = _compile(
        '<control> set_cc1=64\n'
        '<region> sample=a.wav loop_mode=no_loop '
        f'eg2_ampeg=1 eg2_sustain=1 eg2_dynamic={int(dynamic)} '
        'eg2_time0=0.0625 eg2_shape0=4 eg2_level0=0.25 eg2_level0_oncc1=0.25 '
        'eg2_time0_oncc2=0.0625 eg2_time0_oncc5=-0.03125 '
        'eg2_level1=0.75 eg2_level1_oncc3=-0.25 '
        'eg2_time2=0.0625 eg2_level2=0 eg2_shape2=-4 eg2_time2_oncc4=0.0625',
        profile=profile,
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    assert result.binding is not None
    body = result.instrument.body
    assert body.settings.controls['cc-1'].default == 64 / 127
    envelope = body.slots[0].envelope
    assert envelope is not None
    assert envelope.dynamic_stage_controls is dynamic
    assert envelope.stage_control_timing == (
        'callback' if profile == 'sfizz_callback' else 'portable'
    )
    assert envelope.stage_controls == [
        EnvelopeStageControls(
            phase='on',
            segment_index=0,
            duration_depths={'cc-2': Fraction(1, 16), 'cc-5': Fraction(-1, 32)},
            target_depths={'cc-1': 0.25},
        ),
        EnvelopeStageControls(
            phase='on', segment_index=1, target_depths={'cc-3': -0.25}
        ),
        EnvelopeStageControls(
            phase='release', segment_index=0, duration_depths={'cc-4': Fraction(1, 16)}
        ),
    ]
    exported = write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    assert 'eg1_level1_oncc3=-0.25' in exported.contents
    assert 'eg1_time0_oncc5=-3125e-5' in exported.contents
    assert 'eg1_time2_oncc4=625e-4' in exported.contents
    assert 'eg1_shape0=4.0' in exported.contents
    assert 'eg1_shape2=-4.0' in exported.contents
    assert ('eg1_dynamic=1' in exported.contents) is dynamic
    restored = _compile(exported.contents, profile=profile)
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots[0].envelope == envelope
    assert restored.instrument.body.settings.controls == body.settings.controls

    unbound = write(result.instrument)
    assert not unbound.complete
    assert any(
        'stage controls require a shared MIDI' in i.reason
        for i in unbound.unimplemented
    )


@pytest.mark.parametrize(
    ('options', 'opcode', 'midi', 'profile', 'reason'),
    [
        (
            'eg1_ampeg=1',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_sampled',
            'portable_stage_entry',
        ),
        (
            'eg1_ampeg=1 eg1_dynamic=1',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_stage_entry',
            'egN_dynamic=0',
        ),
        (
            'eg1_ampeg=1 eg1_dynamic=sometimes',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_dynamic',
            'egN_dynamic requires a boolean',
        ),
        (
            'eg1_ampeg=1 eg1_pitch=50',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_stage_entry',
            'amplitude replacement or modulation destinations',
        ),
        (
            '',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_stage_entry',
            'amplitude replacement or modulation destinations',
        ),
        (
            'eg1_ampeg=1',
            'eg1_time0_oncc1=0.1',
            False,
            'portable_stage_entry',
            'shared MIDI channel',
        ),
        (
            'eg1_ampeg=1',
            'eg1_time0_oncc129=0.1',
            True,
            'portable_stage_entry',
            '7-bit CCs',
        ),
        (
            'eg1_ampeg=1',
            'eg1_time0_oncc1=-0.2',
            True,
            'portable_stage_entry',
            'finite stage durations',
        ),
        (
            'eg1_ampeg=1',
            'eg1_level1_oncc1=0.1',
            True,
            'portable_stage_entry',
            'release ending at zero',
        ),
    ],
)
def test_stage_entry_diagnostics_keep_the_authored_controller_location(
    options: str, opcode: str, midi: bool, profile: FlexEnvelopeResponse, reason: str
) -> None:
    result = _compile(
        f'<region> sample=a.wav loop_mode=no_loop {options} '
        'eg1_time0=0.1 eg1_level0=0.25 eg1_time1=0.1\n'
        f'{opcode}',
        profile=profile,
        midi=midi,
    )
    assert result.instrument is not None and not result.complete
    assert any(
        issue.location
        == SfzLocation(header='region', opcode=opcode.split('=')[0], line=2, column=1)
        and reason in issue.reason
        for issue in result.unimplemented
    )
    envelope = result.instrument.body.slots[0].envelope
    assert envelope is not None and not envelope.stage_controls


@pytest.mark.parametrize(
    ('profile', 'dynamic'),
    [
        ('portable_stage_entry', False),
        ('portable_dynamic', True),
        ('sfizz_callback', True),
    ],
)
def test_named_stage_controls_and_live_depth_share_one_filter_and_eq_envelope(
    profile: FlexEnvelopeResponse,
    dynamic: bool,
) -> None:
    result = _compile(
        '<region> sample=a.wav loop_mode=no_loop amp_veltrack=0 '
        f'eg1_dynamic={int(dynamic)} '
        'cutoff=2000 eq1_freq=2400 '
        'eq1_gain=2 eq1_bw=1 eg1_time0=0.125 eg1_level0=0.25 '
        'eg1_level0_oncc20=0.5 eg1_time1=0.125 eg1_time1_oncc21=-0.0625 '
        'eg1_cutoff=-500 eg1_eq1gain=4 eg1_eq1gain_oncc22=3',
        profile=profile,
        filter_response='sfizz_rbj',
        eq_response='sfizz_rbj',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    assert slot.envelope is not None and not slot.envelope.stage_controls
    assert list(slot.envelfos) == ['flex-envelope-1']
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'flex-envelope-1'
    } == {'cutoff_hz', 'gain_db'}
    exported = write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('eg1_level0_oncc20=0.5') == 1
    assert ('eg1_dynamic=1' in exported.contents) is dynamic
    recovered = _compile(
        exported.contents,
        profile=profile,
        filter_response='sfizz_rbj',
        eq_response='sfizz_rbj',
    )
    assert recovered.complete and recovered.instrument, recovered.unimplemented
    assert recovered.instrument.body == result.instrument.body


def test_dynamic_envelope_without_stage_depths_uses_fixed_segments() -> None:
    result = _compile(
        '<region> sample=a.wav loop_mode=no_loop eg1_ampeg=1 eg1_dynamic=1 '
        'eg1_time0=0.0625 eg1_level0=1 eg1_time1=0.0625 eg1_level1=0',
        profile='portable_dynamic',
        midi=False,
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    envelope = result.instrument.body.slots[0].envelope
    assert envelope is not None and not envelope.dynamic_stage_controls
    exported = write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert 'eg1_dynamic' not in exported.contents


def test_stage_controls_round_trip_a_signed_live_depth() -> None:
    result = _compile(
        '<region> sample=a.wav loop_mode=no_loop eg1_time0=0.125 eg1_level0=0.25 '
        'eg1_level0_oncc20=0.5 eg1_time1=0.125 eg1_pitch=50 eg1_pitch_oncc21=-100'
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    envelope = slot.envelfos['flex-envelope-1']
    assert envelope.polarity == 'unipolar'
    assert any(
        s.name == 'flex-envelope-1' and s.minimum == -1 for s in slot.modulation.sources
    )
    exported = write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    assert 'eg1_pitch_oncc21=-100.0' in exported.contents
    recovered = _compile(exported.contents)
    assert recovered.complete and recovered.instrument, recovered.unimplemented
    assert recovered.instrument.body == result.instrument.body


def _compile(
    text: str,
    *,
    profile: FlexEnvelopeResponse = 'portable_stage_entry',
    midi: bool = True,
    filter_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    eq_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
) -> SfzCompileResult:
    return compile_instrument(
        parse(text),
        name='stage-controls',
        title='Stage controls',
        assets={
            'a.wav': AudioMetadata(
                sample_rate=48000,
                frames=48000,
                channels=1,
                encoding='WAV/PCM_16',
                byte_length=96044,
                sha256='0' * 64,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=['left', 'right'],
        flex_envelope_response=profile,
        filter_response=filter_response,
        eq_response=eq_response,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if midi
        else None,
    )
