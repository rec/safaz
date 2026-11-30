import pytest
from ufor.interface import ScoreReference
from ufor.samples.enums import Direction
from ufor.samples.metadata import AudioMetadata
from ufor.samples.processing import ChannelRoute, PanLaw, pan_gains
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest
from safaz.spatial import OutputResponse

OUTPUTS = ['main-left', 'main-right', 'aux-left', 'aux-right']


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


def test_stereo_pairs_diagnose_dynamic_pan_and_effect_sends() -> None:
    compiled = _compile(
        '<region> sample=sample.wav output=1 pan_oncc1=20 '
        'lfo1_freq=8 lfo1_pan=10 effect1=50',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert not compiled.complete and compiled.instrument is not None
    assert {
        i.location.opcode
        for i in compiled.unimplemented
        if isinstance(i.location, SfzLocation)
    } == {'effect1', 'pan_oncc1', 'lfo1_pan'}
    assert all(
        r.target.parameter not in ('pan', 'stereo_balance')
        for r in compiled.instrument.body.slots[0].modulation.routes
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
        pan_cc_response='portable_ramp',
        pan_lfo_response='sfizz_waveforms',
    )
