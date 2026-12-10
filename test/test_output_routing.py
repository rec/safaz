from fractions import Fraction
from math import sqrt

import pytest
from ufor.interface import ScoreReference
from ufor.samples.enums import Direction
from ufor.samples.metadata import AudioMetadata
from ufor.samples.processing import ChannelRoute, ControlBinding, PanLaw, pan_gains
from ufor.streams import AudioType
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest
from safaz.spatial import OutputResponse

OUTPUTS = ['main-left', 'main-right', 'aux-left', 'aux-right']
MIDI = SfzMidiBindingRequest(
    instrument=ScoreReference(path='instrument.toml'),
    part='main',
    repeated_key_release='oldest',
)


def test_mono_stereo_pair_retains_pan_and_channel_labels() -> None:
    compiled = _compile(
        '<global> output=1\n'
        '<region> sample=sample.wav key=60 pan=-35\n'
        '<region> sample=sample.wav key=61 output=0 pan=100'
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    first, second = document.body.slots
    left, right = pan_gains(-0.35, PanLaw.sfizz, stereo=False)
    assert first.channels == [
        ChannelRoute(input='mono', output='aux-left', gain=left),
        ChannelRoute(input='mono', output='aux-right', gain=right),
    ]
    assert second.channels == [
        ChannelRoute(input='mono', output='main-right', gain=10 ** (3 / 20))
    ]
    assert first.processing.pan == second.processing.pan == 0
    assert not exporter.write(document).complete
    written = exporter.write(document, output_response='stereo_pairs')
    assert written.complete, written.unimplemented
    assert 'output=1' in written.contents
    recovered = _compile(written.contents)
    assert recovered.complete and recovered.instrument is not None
    assert recovered.instrument.body == document.body


def test_stereo_pair_preserves_the_baked_width_pan_and_position_matrix() -> None:
    compiled = _compile(
        '<region> sample=sample.wav output=1 width=-30 pan=-25 position=40',
        sample_channels=2,
    )
    assert compiled.complete and compiled.instrument is not None
    document = compiled.instrument
    slot = document.body.slots[0]
    assert {r.output for r in slot.channels} == {'aux-left', 'aux-right'}
    assert len(slot.channels) == 4
    assert slot.processing.stereo_balance == 0
    written = exporter.write(document, output_response='stereo_pairs')
    assert written.complete, written.unimplemented
    recovered = _compile(written.contents, sample_channels=2)
    assert recovered.complete and recovered.instrument is not None
    assert {
        (r.input, r.output): r.gain for r in recovered.instrument.body.slots[0].channels
    } == pytest.approx(
        {(r.input, r.output): r.gain for r in slot.channels}, rel=1e-14, abs=0
    )


@pytest.mark.parametrize('invalid', ['-1', '2', '1.5'])
def test_outside_pair_has_located_output_diagnostic(invalid: str) -> None:
    compiled = _compile(
        f'<region> sample=sample.wav key=60 output={invalid}\n'
        '<region> sample=sample.wav key=61'
    )
    assert not compiled.complete and compiled.instrument is not None
    assert len(compiled.instrument.body.slots) == 1
    assert compiled.instrument.body.slots[0].mapping.lowest_key == 61
    issue = compiled.unimplemented[0]
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'output'
    assert issue.value == invalid


def test_canonical_stereo_retains_its_spatial_parameter() -> None:
    sfz = '<region> sample=sample.wav output=0 direction=reverse pan=60'
    ordinary = _compile(sfz, outputs=['left', 'right'], response='diagnose')
    assert not ordinary.complete and ordinary.instrument is not None
    paired = _compile(sfz, outputs=['left', 'right'])
    assert paired.complete and paired.instrument is not None
    assert paired.instrument.body == ordinary.instrument.body
    slot = paired.instrument.body.slots[0]
    assert slot.playback.direction == Direction.backward
    assert slot.processing.pan == 0.6


@pytest.mark.parametrize('spatial', ['width=50', 'position=25'])
def test_stereo_pairs_diagnose_effect_sends_with_live_spatial_controls(
    spatial: str,
) -> None:
    compiled = _compile(
        f'<region> sample=sample.wav output=1 amp_veltrack=0 {spatial} pan_oncc1=20 '
        'lfo1_freq=8 lfo1_pan=10 effect1=50',
        sample_channels=2,
        midi_binding=MIDI,
    )
    assert not compiled.complete and compiled.instrument is not None
    assert {
        i.location.opcode
        for i in compiled.unimplemented
        if isinstance(i.location, SfzLocation)
    } == {'effect1'}
    assert {
        r.target.parameter for r in compiled.instrument.body.slots[0].modulation.routes
    } == {'stereo_balance'}


@pytest.mark.parametrize('target', ['position', 'width'])
def test_stereo_only_cc_reports_mono_source(target: str) -> None:
    opcode = f'{target}_oncc1'
    compiled = _compile(
        f'<region> sample=sample.wav output=1 amp_veltrack=0 {opcode}=30',
        midi_binding=MIDI,
    )
    assert compiled.instrument and not compiled.complete
    assert any(
        isinstance(i.location, SfzLocation)
        and i.location.opcode == opcode
        and 'source layout' in i.reason
        for i in compiled.unimplemented
    )
    slot = compiled.instrument.body.slots[0]
    assert slot.modulation.routes == []


@pytest.mark.parametrize(
    'generator',
    [
        'lfo1_freq=8 lfo1_position=30 lfo1_width=40 lfo1_pan=10',
        'eg1_time0=0 eg1_level0=1 eg1_time1=0.0625 eg1_level1=0 '
        'eg1_position=30 eg1_width=40 eg1_pan=10',
    ],
)
def test_shared_spatial_generator_round_trips_all_three_stages(generator: str) -> None:
    compiled = _compile(
        '<region> sample=sample.wav output=1 amp_veltrack=0 '
        'pan=-25 width=50 position=30 '
        f'pan_oncc1=20 width_oncc2=30 position_oncc3=-40 {generator}',
        sample_channels=2,
        midi_binding=MIDI,
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    slot = compiled.instrument.body.slots[0]
    assert {p.target.parameter: p.default for p in slot.modulation.parameters} == {
        'stereo_balance': -0.25,
        'stereo_width': 0.5,
        'stereo_position': 0.3,
    }
    assert len(slot.modulation.routes) == 6
    written = exporter.write(
        compiled.instrument,
        output_response='stereo_pairs',
        midi_binding=compiled.binding,
    )
    assert written.complete, written.unimplemented
    recovered = _compile(written.contents, midi_binding=MIDI, sample_channels=2)
    assert recovered.complete and recovered.instrument and recovered.binding, (
        recovered.unimplemented
    )
    assert recovered.instrument.body == compiled.instrument.body
    assert recovered.binding.body == compiled.binding.body


def test_legacy_output_position_exports_as_position() -> None:
    compiled = _compile(
        '<region> sample=sample.wav output=1 amp_veltrack=0 '
        'position=-25 position_oncc1=40',
        sample_channels=2,
        midi_binding=MIDI,
    )
    assert compiled.complete and compiled.instrument and compiled.binding
    score = compiled.instrument.model_dump(mode='json')
    (slot,) = score['body']['slots']
    slot['processing']['stereo_balance'] = slot['processing'].pop('stereo_position')
    for collection in ('parameters', 'routes'):
        (entry,) = slot['modulation'][collection]
        entry['target']['parameter'] = 'stereo_balance'
    legacy = type(compiled.instrument).model_validate(score)
    written = exporter.write(
        legacy, output_response='stereo_pairs', midi_binding=compiled.binding
    )
    assert written.complete, written.unimplemented
    assert 'position=-25\n' in written.contents
    assert 'position_oncc1=40\n' in written.contents
    recovered = _compile(written.contents, midi_binding=MIDI, sample_channels=2)
    assert recovered.complete and recovered.instrument
    assert recovered.instrument.body == compiled.instrument.body


@pytest.mark.parametrize('output', [0, 1], ids=['main', 'auxiliary'])
@pytest.mark.parametrize('stereo', [False, True], ids=['mono', 'stereo'])
def test_pan_cc_round_trips_on_the_selected_pair(output: int, stereo: bool) -> None:
    channels = 2 if stereo else 1
    result = _compile(
        '<control> set_cc1=0\n'
        '<region> sample=sample.wav key=60 output=0 pan=-100\n'
        f'<region> sample=sample.wav key=61 output={output} '
        'pan=-100 pan_oncc1=200 pan_smoothcc1=8',
        midi_binding=MIDI,
        sample_channels=channels,
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    document = result.instrument
    fixed, moving = document.body.slots
    target = 'stereo_balance' if stereo else 'pan'
    assert getattr(fixed.processing, target) == 0
    (channel,) = fixed.channels
    assert (channel.input, channel.output) == (
        'left' if stereo else 'mono',
        'main-left',
    )
    assert channel.gain == pytest.approx(
        pan_gains(-1, PanLaw.sfizz, stereo=stereo)[0], rel=1e-14, abs=0
    )
    assert getattr(moving.processing, target) == -1
    assert moving.channels == [
        ChannelRoute(input=i, output=o, gain=1 if stereo else sqrt(0.5))
        for i, o in zip(
            ('left', 'right') if stereo else ('mono', 'mono'),
            OUTPUTS[2 * output : 2 * output + 2],
            strict=True,
        )
    ]
    parameter = next(
        p for p in moving.modulation.parameters if p.target.parameter == target
    )
    assert (parameter.default, parameter.minimum, parameter.maximum) == (-1, -1, 1)
    route = next(r for r in moving.modulation.routes if r.target == parameter.target)
    assert [(p.input, p.amount) for p in route.points] == [(0, 0), (1, 2)]
    assert (
        ControlBinding(name=route.source, control='cc-1', smoothing=Fraction(1, 125))
        in moving.bindings
    )

    written = exporter.write(
        document, output_response='stereo_pairs', midi_binding=result.binding
    )
    assert written.complete, written.unimplemented
    assert written.contents.count('pan=-100\n') == 2
    assert 'pan_oncc1=200\npan_smoothcc1=8\n' in written.contents
    assert ('output=1\n' in written.contents) == bool(output)
    recovered = _compile(written.contents, midi_binding=MIDI, sample_channels=channels)
    assert recovered.complete and recovered.instrument and recovered.binding, (
        recovered.unimplemented
    )
    assert recovered.instrument.body == document.body
    assert recovered.binding.body == result.binding.body


def test_spatial_callback_controls_round_trip_on_an_auxiliary_pair() -> None:
    result = _compile(
        '<curve> curve_index=17 v000=-0.75 v064=0.25 v127=0.9\n'
        '<region> sample=sample.wav output=1 amp_veltrack=0 '
        'width=25 width_oncc21=63 width_curvecc21=17 width_stepcc21=8 '
        'position_oncc22=-40 position_smoothcc22=2',
        midi_binding=MIDI,
        sample_channels=2,
        callback_cc=True,
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    (slot,) = result.instrument.body.slots
    assert [r.output for r in slot.channels] == OUTPUTS[2:]
    assert {r.target.parameter for r in slot.modulation.routes} == {
        'stereo_width',
        'stereo_position',
    }
    assert all(isinstance(b, ControlBinding) and b.callback for b in slot.bindings)
    written = exporter.write(
        result.instrument, output_response='stereo_pairs', midi_binding=result.binding
    )
    assert written.complete, written.unimplemented
    recovered = _compile(
        written.contents, midi_binding=MIDI, sample_channels=2, callback_cc=True
    )
    assert recovered.complete and recovered.instrument, recovered.unimplemented
    assert recovered.instrument.body == result.instrument.body


def test_auxiliary_mono_pan_cc_preserves_unsupported_generator_diagnostics() -> None:
    result = _compile(
        '<region> sample=sample.wav output=1 pan=-100 pan_oncc1=200 '
        'lfo1_freq=8 lfo1_wave=99 lfo1_pan=10 eg1_pan=20 eg1_time0=0.1 eg1_level0=1',
        midi_binding=MIDI,
    )
    assert result.instrument is not None and not result.complete
    assert {'lfo1_wave', 'eg1_pan'} <= {
        i.location.opcode
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    }
    slot = result.instrument.body.slots[0]
    assert slot.processing.pan == -1
    assert [
        r.source for r in slot.modulation.routes if r.target.parameter == 'pan'
    ] == ['pan-cc-1']


def test_saturating_auxiliary_pan_cc_round_trips_the_authored_depths() -> None:
    result = _compile(
        '<region> sample=sample.wav output=1 pan=-75 pan_oncc1=-20 pan_oncc2=-20',
        midi_binding=MIDI,
    )
    assert result.complete and result.instrument is not None and result.binding
    slot = result.instrument.body.slots[0]
    assert slot.processing.pan == -0.75
    written = exporter.write(
        result.instrument, output_response='stereo_pairs', midi_binding=result.binding
    )
    assert written.complete, written.unimplemented
    assert 'pan_oncc1=-20\n' in written.contents
    assert 'pan_oncc2=-20\n' in written.contents
    recovered = _compile(written.contents, midi_binding=MIDI)
    assert recovered.complete and recovered.instrument is not None
    assert recovered.instrument.body == result.instrument.body


@pytest.mark.parametrize(
    ('opcodes', 'field'),
    [
        ('lfo1_freq=8 lfo1_pan=20', 'lfo1_pan'),
        ('eg1_pan=20 eg1_time0=0.1 eg1_level0=1 eg1_time1=0.1 eg1_level1=0', 'eg1_pan'),
    ],
)
def test_auxiliary_mono_exports_generator_pan(opcodes: str, field: str) -> None:
    result = _compile(
        f'<region> sample=sample.wav {opcodes}', outputs=['left', 'right']
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    document = result.instrument
    output = document.outputs[0]
    assert isinstance(output.stream, AudioType)
    slot = document.body.slots[0]
    aux = slot.model_copy(
        update={
            'channels': [
                r.model_copy(update={'output': c})
                for r, c in zip(slot.channels, OUTPUTS[2:], strict=True)
            ]
        }
    )
    updated = document.model_copy(
        update={
            'outputs': [
                output.model_copy(
                    update={
                        'stream': output.stream.model_copy(update={'channels': OUTPUTS})
                    }
                )
            ],
            'body': document.body.model_copy(update={'slots': [aux]}),
        }
    )
    written = exporter.write(updated, output_response='stereo_pairs')
    assert written.complete and f'{field}=' in written.contents, written.unimplemented
    recovered = _compile(written.contents)
    assert recovered.complete and recovered.instrument is not None
    restored = recovered.instrument.body.slots[0]
    assert (restored.channels, restored.envelfos, restored.modulation) == (
        aux.channels,
        aux.envelfos,
        aux.modulation,
    )


def test_stereo_pair_export_diagnoses_routes_spanning_two_pairs() -> None:
    compiled = _compile('<region> sample=sample.wav')
    assert compiled.complete and compiled.instrument is not None
    document = compiled.instrument
    first, second = document.body.slots[0].channels
    slot = document.body.slots[0].model_copy(
        update={'channels': [first, second.model_copy(update={'output': 'aux-right'})]}
    )
    modified = document.model_copy(
        update={'body': document.body.model_copy(update={'slots': [slot]})}
    )
    written = exporter.write(modified, output_response='stereo_pairs')
    assert not written.complete
    assert any('one pair' in i.reason for i in written.unimplemented)


def _compile(
    sfz: str,
    *,
    outputs: list[str] | None = None,
    sample_channels: int = 1,
    response: OutputResponse = 'stereo_pairs',
    midi_binding: SfzMidiBindingRequest | None = None,
    callback_cc: bool = False,
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(sfz),
        name='routing',
        title='Routing',
        assets={
            'sample.wav': AudioMetadata(
                channels=sample_channels,
                sample_rate=48000,
                encoding='pcm_s16le',
                byte_length=96000 * sample_channels,
                sha256='0' * 64,
                frames=48000,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=OUTPUTS if outputs is None else outputs,
        output_response=response,
        midi_binding=midi_binding,
        pan_cc_response='sfizz_callback' if callback_cc else 'portable_ramp',
        pan_lfo_response='sfizz_waveforms',
        flex_envelope_response='portable_linear',
    )
