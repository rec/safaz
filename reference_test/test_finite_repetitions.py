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
    ('loop', 'count'),
    [(False, 1), (False, 2), (False, 3), (True, 0), (True, 1), (True, 2), (True, 3)],
    ids=['plays-1', 'plays-2', 'plays-3', 'wraps-0', 'wraps-1', 'wraps-2', 'wraps-3'],
)
def test_finite_repetition_marker_timing(
    count: int,
    loop: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    folder = output / f'finite-repetition-{count}-{loop}'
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
    repetition = (
        f'loop_mode=loop_continuous loop_start=0 loop_end={loop_length - 1} '
        f'loop_count={count}'
        if loop
        else f'count={count}'
    )
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'offset={offset} end={end} {repetition}\n'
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
