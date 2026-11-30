from typing import Literal

import pytest
from ufor.samples.enums import Direction
from ufor.samples.metadata import AudioMetadata, EmbeddedLoop
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult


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
    assert result.unimplemented[0].reason == 'WAV smpl loop type 3 is not implemented'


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


def test_sfizz_reverse_nonzero_loop_start_reports_the_crossfade() -> None:
    result = _compile(
        '<region> sample=loop.wav direction=reverse offset=64 end=511 '
        'loop_mode=loop_continuous loop_start=96 loop_end=127',
        reverse_coordinates='sfizz_stream',
    )
    assert result.instrument is not None and not result.complete
    assert result.unimplemented[0].location.opcode == 'loop_start'
    loop = result.instrument.body.slices[0].loop
    assert loop is not None
    assert (loop.start_frame, loop.end_frame) == (47872, 47904)
    exported = exporter.write(result.instrument, reverse_coordinates='sfizz_stream')
    assert not exported.complete
    assert any('pre-loop audio' in d.reason for d in exported.unimplemented)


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


def _compile(
    text: str,
    embedded_loop: EmbeddedLoop | None = None,
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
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
    )
