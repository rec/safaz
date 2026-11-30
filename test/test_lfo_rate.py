from fractions import Fraction

import pytest
from ufor import envelfo, modulation
from ufor.interface import ScoreReference
from ufor.samples import processing
from ufor.samples.metadata import AudioMetadata
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult, SfzMidiBindingRequest
from safaz.modulators import LfoRateResponse


@pytest.mark.parametrize(
    ('base', 'amount', 'bounds'),
    [(0, 12, (0, 12)), (12, -12, (0, 12))],
)
def test_numbered_lfo_rate_round_trips_shared_pitch_and_volume(
    base: int, amount: int, bounds: tuple[int, int]
) -> None:
    result = _compile(
        f'<group> lfo01_freq_oncc10={amount + 1}\n'
        '<region> sample=a.wav key=60 amp_veltrack=0 '
        f'lfo1_freq={base} lfo1_freq_oncc10={amount} lfo1_pitch=40 lfo1_volume=2',
        profile='portable_step',
    )
    assert result.complete and result.instrument is not None and result.binding
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, envelfo.LFO) and body.rate == base
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'numbered-lfo-1'
    } == {'amplitude', 'tuning_cents'}
    parameter = next(
        p for p in slot.modulation.parameters if p.target.parameter == 'rate'
    )
    assert parameter.target.name == 'envelfo-numbered-lfo-1'
    assert parameter.unit == modulation.Unit.hz
    assert (parameter.minimum, parameter.maximum) == bounds
    assert parameter.default == base
    route = next(r for r in slot.modulation.routes if r.target == parameter.target)
    assert route.points == [
        modulation.Point(input=0, amount=0),
        modulation.Point(input=1, amount=amount),
    ]
    assert (
        processing.ControlBinding(
            name=route.source, control='cc-10', smoothing=Fraction(0)
        )
        in slot.bindings
    )
    assert result.instrument.body.settings.controls['cc-10'].default == 0.5

    denied = exporter.write(result.instrument, midi_binding=result.binding)
    assert not denied.complete
    assert 'lfo1_freq_oncc10=' not in denied.contents
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert exported.complete, exported.unimplemented
    assert f'lfo1_freq_oncc10={amount}' in exported.contents
    assert 'set_cc10=' not in exported.contents
    restored = _compile(exported.contents, profile='portable_step')
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize(
    ('suffix', 'opcodes', 'reason'),
    [
        ('lfo1_freq_oncc20=-13', {'lfo1_freq_oncc20'}, 'negative'),
        ('lfo1_freq_oncc128=4', {'lfo1_freq_oncc128'}, '0 to 127'),
        ('lfo1_delay=1 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        ('lfo1_fade=1 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        ('lfo1_wave=1 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        ('lfo1_wave2=0 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        (
            'lfo1_freq_oncc20=4 lfo1_freq_smoothcc20=5',
            {'lfo1_freq_oncc20', 'lfo1_freq_smoothcc20'},
            'no curve, smoothing or step',
        ),
    ],
)
def test_unsupported_numbered_rate_keeps_the_static_lfo(
    suffix: str, opcodes: set[str], reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav key=60 lfo1_freq=12 lfo1_volume=2 ' + suffix,
        profile='portable_step',
    )
    assert not result.complete and result.instrument is not None
    assert {i.location.opcode for i in result.unimplemented} == opcodes
    assert all(reason in i.reason for i in result.unimplemented)
    slot = result.instrument.body.slots[0]
    assert 'numbered-lfo-1' in slot.envelfos
    assert not any(p.target.parameter == 'rate' for p in slot.modulation.parameters)


@pytest.mark.parametrize(
    ('profile', 'bind_midi', 'reason'),
    [
        ('diagnose', True, 'lfo_rate_response'),
        ('portable_step', False, 'MIDI channel binding'),
    ],
)
def test_numbered_rate_requires_a_profile_and_shared_midi_binding(
    profile: LfoRateResponse, bind_midi: bool, reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav lfo1_freq=12 lfo1_volume=2 lfo1_freq_oncc20=4',
        profile=profile,
        bind_midi=bind_midi,
    )
    assert not result.complete and result.instrument is not None
    assert result.unimplemented[0].location.opcode == 'lfo1_freq_oncc20'
    assert reason in result.unimplemented[0].reason
    assert 'numbered-lfo-1' in result.instrument.body.slots[0].envelfos


def test_numbered_rate_export_diagnoses_native_smoothing() -> None:
    result = _compile(
        '<region> sample=a.wav lfo1_freq=12 lfo1_volume=2 lfo1_freq_oncc20=4',
        profile='portable_step',
    )
    assert result.complete and result.instrument is not None and result.binding
    instrument = result.instrument
    slot = instrument.body.slots[0]
    bindings = [
        b.model_copy(update={'smoothing': Fraction(1, 200)})
        if isinstance(b, processing.ControlBinding)
        else b
        for b in slot.bindings
    ]
    body = instrument.body.model_copy(
        update={'slots': [slot.model_copy(update={'bindings': bindings})]}
    )
    exported = exporter.write(
        instrument.model_copy(update={'body': body}),
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert not exported.complete
    assert 'lfo1_freq_oncc20=' not in exported.contents


def _compile(
    text: str, *, profile: LfoRateResponse, bind_midi: bool = True
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(text),
        name='lfo-rate',
        title='LFO Rate',
        assets={
            'a.wav': AudioMetadata(
                channels=1,
                frames=48_000,
                sample_rate=48_000,
                encoding='WAV/PCM_16',
                byte_length=96_044,
                sha256='0' * 64,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48_000)),
        output_channels=['left', 'right'],
        amplitude_lfo_response='sfizz_waveforms',
        pitch_lfo_response='sfizz_waveforms',
        lfo_rate_response=profile,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if bind_midi
        else None,
    )
