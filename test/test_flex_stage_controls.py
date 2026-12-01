from fractions import Fraction

import pytest
from ufor.envelfo import EnvelopeStageControls
from ufor.interface import ScoreReference
from ufor.samples.metadata import AudioMetadata
from ufor.time import Rate, Timebase

from safaz.compiler import compile_instrument
from safaz.exporter import write
from safaz.flex_envelope import FlexEnvelopeResponse
from safaz.model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest
from safaz.parser import parse


def test_stage_entry_amplitude_round_trips_signed_cc_depths_and_shapes() -> None:
    result = _compile(
        '<control> set_cc1=64\n'
        '<region> sample=a.wav loop_mode=no_loop '
        'eg2_ampeg=1 eg2_sustain=1 eg2_dynamic=0 '
        'eg2_time0=0.0625 eg2_shape0=4 eg2_level0=0.25 eg2_level0_oncc1=0.25 '
        'eg2_time0_oncc2=0.0625 eg2_time0_oncc5=-0.03125 '
        'eg2_level1=0.75 eg2_level1_oncc3=-0.25 '
        'eg2_time2=0.0625 eg2_level2=0 eg2_shape2=-4 eg2_time2_oncc4=0.0625'
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    assert result.binding is not None
    body = result.instrument.body
    assert body.settings.controls['cc-1'].default == 64 / 127
    envelope = body.slots[0].envelope
    assert envelope is not None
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
    restored = _compile(exported.contents)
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
            'eg1_ampeg=1 eg1_pitch=50',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_stage_entry',
            'amplitude replacement only',
        ),
        (
            'eg1_pitch=50',
            'eg1_time0_oncc1=0.1',
            True,
            'portable_stage_entry',
            'amplitude replacement only',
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


def _compile(
    text: str,
    *,
    profile: FlexEnvelopeResponse = 'portable_stage_entry',
    midi: bool = True,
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
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if midi
        else None,
    )
