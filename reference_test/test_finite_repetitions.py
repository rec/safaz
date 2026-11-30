import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('loop', 'count', 'authored'),
    [
        pytest.param(False, 1, None, id='plays-1'),
        pytest.param(False, 2, None, id='plays-2'),
        pytest.param(False, 3, None, id='plays-3'),
        pytest.param(True, 0, None, id='wraps-0'),
        pytest.param(True, 1, None, id='wraps-1'),
        pytest.param(True, 2, None, id='wraps-2'),
        pytest.param(True, 3, None, id='wraps-3'),
        pytest.param(
            True,
            2,
            'count=3 loopmode=loop_continuous loop_count=2',
            id='later-loopmode',
        ),
        pytest.param(
            False, 2, 'loop_mode=loop_continuous loop_count=4 count=2', id='later-count'
        ),
        pytest.param(
            False, 1, 'loop_mode=loop_continuous count=0', id='later-zero-count'
        ),
        pytest.param(False, 2, 'count=2 loop_mode=one_shot', id='later-one-shot'),
        pytest.param(
            True,
            1,
            'count=0 loop_mode=loop_continuous loop_count=1',
            id='loop-after-zero',
        ),
    ],
)
def test_finite_repetition_marker_timing(
    count: int,
    loop: bool,
    authored: str | None,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    folder = output / f'finite-repetition-{request.node.callspec.id}'
    folder.mkdir()
    sample = folder / 'a.wav'
    offset = 0 if loop else 19
    end = 511
    loop_length = 127
    marker = 32
    suffix = 200
    audio = np.zeros((harness.RATE, 2))
    audio[marker : marker + 16, 0] = 0.25
    audio[suffix : suffix + 16, 0] = -0.25
    soundfile.write(sample, audio, harness.RATE, subtype='PCM_16')
    path = folder / 'instrument.sfz'
    repetition = authored or (
        f'loop_mode=loop_continuous loop_count={count}' if loop else f'count={count}'
    )
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'offset={offset} end={end} loop_start=0 loop_end={loop_length - 1} '
        f'{repetition}\n'
    )
    onset = 256
    event_path = folder / 'events.txt'
    event_path.write_text(f'{onset} n 60 127\n')
    raw_output = folder / 'reference.f32'
    subprocess.run(
        [probe, str(path), str(event_path), str(raw_output)], check=True, timeout=120
    )
    reference = np.fromfile(raw_output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', reference, harness.RATE, subtype='FLOAT')
    _check_markers(
        reference[:, 0] / harness.MASTER_GAIN,
        onset,
        marker - offset,
        suffix - offset,
        count,
        loop,
        loop_length if loop else end - offset - 1,
        # The pinned float cursor can reach a marker one frame late.
        timing_tolerance=1,
    )

    compiled = read(
        path,
        sample_count_response='sfizz_order' if authored else 'portable_one_shot',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    decoded = soundfile.read(sample, always_2d=True)[0]
    definition = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    events = [Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60)]
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(definition, backend).advance(
            actions, 0, harness.RATE
        )
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        _check_markers(
            rendered[:, 0],
            onset,
            marker - offset,
            suffix - offset,
            count,
            loop,
            loop_length if loop else end - offset + 1,
            timing_tolerance=0,
        )


@pytest.mark.parametrize(('transpose', 'portable_wrap_frames'), [(36, 2), (48, 1)])
def test_finite_loop_limit_when_stride_reaches_a_whole_loop(
    transpose: int,
    portable_wrap_frames: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'finite-fast-loop-{transpose}'
    folder.mkdir()
    rate, onset = harness.RATE, 256
    start, end = 64, 72
    source = np.zeros((rate, 2))
    source[start:end] = 0.125
    source[end : end + 256] = -0.25
    sample = folder / 'source.wav'
    soundfile.write(sample, source, rate, subtype='PCM_16')
    path = folder / 'instrument.sfz'
    path.write_text(
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'transpose={transpose} offset={start} loop_start={start} loop_end={end - 1} '
        'loop_mode=loop_continuous loop_count=1 loop_crossfade=0\n'
    )
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n')
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(path), str(events), str(raw)], check=True, timeout=120)
    pinned = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', pinned, rate, subtype='FLOAT')
    # The wrapped index stays constant even as the wrap counter advances.
    # The pinned player checks the counter again at the next block boundary.
    pinned_start = pinned[onset]
    assert np.all(pinned_start > 10 * harness.PCM_ERROR)
    np.testing.assert_allclose(
        pinned[onset : onset + 256] / pinned_start, 1, atol=0.001, rtol=0
    )
    assert np.all(pinned[onset + 257] < -0.02)

    compiled = read(path)
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    prepared = sample_instrument.prepare(document, {document.assets[0].name: source})
    actions = sample_instrument.prepare_trace(
        document.body,
        [Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60)],
        seed=0,
    ).actions
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, rate
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        assert np.all(rendered[onset : onset + portable_wrap_frames] > 0.001)
        assert np.all(rendered[onset + portable_wrap_frames] < -0.2)


def _check_markers(
    rendered: np.ndarray,
    onset: int,
    marker: int,
    suffix: int,
    count: int,
    loop: bool,
    period: int,
    *,
    timing_tolerance: int,
) -> None:
    repeat_offsets = period * np.arange(count + 1 if loop else count)
    suffix_offsets = repeat_offsets[-1:] if loop else repeat_offsets
    for active, expected in (
        (rendered > 0.125, onset + marker + repeat_offsets),
        (rendered < -0.125, onset + suffix + suffix_offsets),
    ):
        starts = np.flatnonzero(active & ~np.concatenate(([False], active[:-1])))
        np.testing.assert_allclose(
            starts, expected, rtol=0, atol=timing_tolerance, strict=True
        )
