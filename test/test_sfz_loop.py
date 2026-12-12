from typing import Literal

import pytest
from ufor.samples.enums import Direction, LoopCrossfadeMode
from ufor.samples.metadata import AudioMetadata, EmbeddedLoop
from ufor.samples.playback import Loop
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import InstrumentLocation, SfzCompileResult
from safaz.release import SampleEndResponse


@pytest.mark.parametrize(
    ('loop_type', 'direction'),
    [
        ('forward', Direction.forward),
        ('backward', Direction.backward),
        ('alternate', Direction.mirror),
    ],
)
def test_sfz_loop_direction_is_independent_of_sample_direction(
    loop_type: str, direction: Direction
) -> None:
    result = _compile(
        '<region> sample=loop.wav loop_mode=loop_continuous '
        f'loop_start=10 loop_end=99 loop_type={loop_type} direction=reverse'
    )

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].playback.direction == Direction.backward
    assert result.instrument.body.slices[0].loop is not None
    assert result.instrument.body.slices[0].loop.direction == direction
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert ('loop_type=' in exported.contents) == (loop_type != 'forward')
    imported = _compile(exported.contents).instrument
    assert imported is not None
    assert imported.body.slices[0].loop is not None
    assert imported.body.slices[0].loop.direction == direction


def test_sfz_loop_direction_without_loop_is_diagnosed() -> None:
    result = _compile('<region> sample=loop.wav loop_mode=no_loop loop_type=alternate')

    assert not result.complete
    assert result.unimplemented[0].location.opcode == 'loop_type'
    assert result.unimplemented[0].reason == 'SFZ loop_type requires an active loop'


@pytest.mark.parametrize(
    ('loop_type', 'direction'),
    [(1, Direction.mirror), (2, Direction.backward)],
)
def test_embedded_wav_loop_direction_is_preserved(
    loop_type: int, direction: Direction
) -> None:
    result = _compile(
        '<region> sample=loop.wav',
        embedded_loop=EmbeddedLoop(start_frame=10, end_frame=100, loop_type=loop_type),
    )

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slices[0].loop is not None
    assert result.instrument.body.slices[0].loop.direction == direction


def test_unknown_embedded_wav_loop_type_is_diagnosed() -> None:
    result = _compile(
        '<region> sample=loop.wav',
        embedded_loop=EmbeddedLoop(start_frame=10, end_frame=100, loop_type=3),
    )

    assert not result.complete
    assert result.unimplemented[0].reason == 'RIFF smpl loop type 3 is not implemented'


def test_sfz_default_velocity_excludes_note_off() -> None:
    result = _compile('<region> sample=loop.wav')

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].mapping.minimum_velocity == 1 / 127


def test_sfizz_reverse_coordinates_reflect_slice_and_loop() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse end=511 '
        'loop_mode=loop_sustain loop_end=127',
        reverse_coordinates='sfizz_stream',
    )
    assert result.complete and result.instrument is not None
    sample = result.instrument.body.slices[0]
    assert (sample.start_frame, sample.end_frame) == (47488, 48000)
    assert sample.loop is not None
    assert (sample.loop.start_frame, sample.loop.end_frame) == (47872, 48000)
    assert sample.loop.direction == Direction.backward
    exported = exporter.write(result.instrument, reverse_coordinates='sfizz_stream')
    assert exported.complete, exported.unimplemented
    assert 'loop_type=' not in exported.contents
    restored = _compile(exported.contents, reverse_coordinates='sfizz_stream')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body


def test_sfizz_reverse_nonzero_loop_start_uses_the_crossfade() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse offset=64 end=511 '
        'loop_mode=loop_continuous loop_start=96 loop_end=127',
        reverse_coordinates='sfizz_stream',
    )
    assert result.complete and result.instrument is not None
    loop = result.instrument.body.slices[0].loop
    assert loop is not None
    assert (loop.start_frame, loop.end_frame) == (47872, 47904)
    assert loop.crossfade_mode == LoopCrossfadeMode.pre_entry
    assert loop.crossfade_frames == 48
    exported = exporter.write(result.instrument, reverse_coordinates='sfizz_stream')
    assert exported.complete
    restored = _compile(exported.contents, reverse_coordinates='sfizz_stream')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body


@pytest.mark.parametrize(
    ('start', 'seconds', 'frames'),
    [
        (0, '0.020', 0),
        (32, '0.020', 32),
        (200, '0', 48),
        (200, '0.0025', 120),
        (200, '0.002', 96),
        (200, '0.00103125', 49),
    ],
)
def test_forward_loop_crossfade_round_trips_clipped_source_frames(
    start: int, seconds: str, frames: int
) -> None:
    result = _compile(
        f'<group> loop_crossfade={seconds}\n'
        '<region> sample=loop.wav loop_mode=loop_sustain '
        f'loop_start={start} loop_end=299'
    )
    assert result.complete and result.instrument is not None
    loop = result.instrument.body.slices[0].loop
    assert loop is not None
    assert loop.crossfade_frames == frames
    if frames:
        assert loop.crossfade_mode == LoopCrossfadeMode.pre_entry
    exported = exporter.write(result.instrument)
    assert exported.complete
    restored = _compile(exported.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body


def test_loop_crossfade_without_stream_forward_loop_has_located_diagnostic() -> None:
    result = _compile(
        '<region> sample=loop.wav loop_mode=loop_sustain '
        'loop_start=200 loop_end=299 loop_type=alternate loop_crossfade=0.003'
    )
    assert result.instrument is not None and not result.complete
    assert result.unimplemented[0].location.opcode == 'loop_crossfade'


@pytest.mark.parametrize('width', [0, 48])
def test_export_diagnoses_native_overlap_at_a_nonzero_loop_start(width: int) -> None:
    result = _compile(
        '<region> sample=loop.wav loop_mode=loop_sustain loop_start=200 loop_end=299'
    )
    assert result.instrument is not None
    document = result.instrument
    sample = document.body.slices[0].model_copy(
        update={'loop': Loop(start_frame=200, end_frame=300, crossfade_frames=width)}
    )
    document = document.model_copy(
        update={'body': document.body.model_copy(update={'slices': [sample]})}
    )
    exported = exporter.write(document)
    assert not exported.complete
    assert exported.unimplemented[0].location == InstrumentLocation(
        path='body.slots[0].playback.loop.crossfade_frames'
    )


def test_sfizz_reverse_loop_defaults_to_the_authored_slice() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse end=511 loop_mode=loop_continuous',
        reverse_coordinates='sfizz_stream',
    )
    assert result.complete and result.instrument is not None
    sample = result.instrument.body.slices[0]
    assert sample.loop is not None
    assert (sample.loop.start_frame, sample.loop.end_frame) == (47488, 48000)


def test_sfizz_reverse_offset_with_earlier_loop_start_is_diagnosed() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse offset=64 '
        'loop_mode=loop_continuous',
        reverse_coordinates='sfizz_stream',
    )
    assert result.instrument is not None and not result.complete
    assert result.unimplemented[0].location.opcode == 'loop_mode'
    assert result.instrument.body.slices[0].loop is None


def test_sfizz_reverse_coordinates_ignore_embedded_loop() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse offset=64',
        embedded_loop=EmbeddedLoop(start_frame=10, end_frame=100, loop_type=0),
        reverse_coordinates='sfizz_stream',
    )
    assert result.complete and result.instrument is not None
    sample = result.instrument.body.slices[0]
    assert (sample.start_frame, sample.end_frame, sample.loop) == (0, 47936, None)
    exported = exporter.write(result.instrument, reverse_coordinates='sfizz_stream')
    assert exported.complete, exported.unimplemented
    assert 'offset=64' in exported.contents
    assert '\nend=' not in exported.contents


def test_sfizz_reverse_end_zero_reports_silent_region() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse end=0',
        reverse_coordinates='sfizz_stream',
    )
    assert result.instrument is None
    assert result.unimplemented[0].location.opcode == 'end'


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_one_shot_held_end_round_trips_with_the_profile(direction: str) -> None:
    reverse = 'direction=reverse ' if direction == 'reverse' else ''
    source = (
        f'<region> sample=loop.wav {reverse}loop_mode=one_shot '
        'offset=20 end=99 ampeg_release=0.8'
    )
    options = {
        'reverse_coordinates': 'sfizz_stream',
        'sample_end_response': 'portable_hold',
    }
    compiled = _compile(source, **options)
    assert compiled.complete and compiled.instrument is not None
    document = compiled.instrument
    slot = document.body.slots[0]
    assert slot.playback.end_hold_release_time_constant_seconds == 0.006 / 9
    ordinary = _compile(source, reverse_coordinates='sfizz_stream')
    assert ordinary.instrument is not None
    assert (
        ordinary.instrument.body.slots[
            0
        ].playback.end_hold_release_time_constant_seconds
        is None
    )
    assert not exporter.write(document, reverse_coordinates='sfizz_stream').complete
    assert not exporter.write(ordinary.instrument, **options).complete
    exported = exporter.write(document, **options)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, **options)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == document.body


@pytest.mark.parametrize(
    'opcodes',
    [
        'loop_mode=no_loop',
        'loop_mode=one_shot count=2',
        'loop_mode=one_shot end=2 offset=2',
        'loop_mode=one_shot sample_fadeout=0.1',
        'loop_mode=one_shot trigger=release_key',
    ],
)
def test_held_end_profile_leaves_other_traversal_contracts_in_place(
    opcodes: str,
) -> None:
    compiled = _compile(
        f'<region> sample=loop.wav {opcodes}', sample_end_response='portable_hold'
    )
    assert compiled.instrument is not None
    assert (
        compiled.instrument.body.slots[
            0
        ].playback.end_hold_release_time_constant_seconds
        is None
    )


def _compile(
    text: str,
    embedded_loop: EmbeddedLoop | None = None,
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
    sample_end_response: SampleEndResponse = 'source_exhaustion',
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(text),
        name='loop',
        title='Loop',
        assets={
            'loop.wav': AudioMetadata(
                channels=1,
                sample_rate=48000,
                encoding='pcm_s16le',
                byte_length=96000,
                sha256='0' * 64,
                frames=48000,
                embedded_loop=embedded_loop,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=['mono'],
        reverse_coordinates=reverse_coordinates,
        sample_end_response=sample_end_response,
    )
