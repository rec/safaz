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


@pytest.mark.parametrize('source_rate', [24_000, 48_000])
@pytest.mark.parametrize('loop', [False, True], ids=['one-shot', 'loop'])
def test_reverse_stream_coordinates_match_sfizz_source_frames(
    source_rate: int,
    loop: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    folder = output / f'reverse-stream-{source_rate}-{loop}'
    folder.mkdir()
    sample = folder / 'a.wav'
    audio = np.zeros((source_rate, 2))
    audio[-2048:, 0] = np.linspace(0.2, 0.03, 2048)
    if loop:
        # Different plateaus expose the reflected loop range and traversal
        # without making the coordinate test depend on interpolation at edges.
        audio[-128:, 0] = np.repeat(
            [0.020, 0.042, 0.032, 0.056, 0.026, 0.058, 0.040, 0.048], 16
        )[::-1]
    soundfile.write(sample, audio, source_rate, subtype='PCM_16')
    path = folder / 'instrument.sfz'
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        'direction=reverse end=511 '
        + (
            'loop_mode=loop_continuous loop_end=127'
            if loop
            else 'offset=64 loop_mode=one_shot'
        )
        + '\n'
    )
    compiled = read(
        path,
        reverse_coordinates='sfizz_stream',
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
    onset = 256
    events = [Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60)]
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    stride = harness.RATE // source_rate
    indices = np.arange(384) % 128 if loop else np.arange(64, 192)
    window = slice(onset, onset + len(indices) * stride, stride)
    expected = decoded[source_rate - 1 - indices, 0] * harness.MASTER_GAIN
    event_path = folder / 'events.txt'
    event_path.write_text(f'{onset} n 60 127\n')
    raw_output = folder / 'reference.f32'
    subprocess.run(
        [probe, str(path), str(event_path), str(raw_output)], check=True, timeout=120
    )
    reference = np.fromfile(raw_output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', reference, harness.RATE, subtype='FLOAT')
    interior = (indices % 16 >= 3) & (indices % 16 < 13) if loop else slice(None)
    np.testing.assert_allclose(
        reference[window, 0][interior],
        expected[interior],
        rtol=0,
        atol=2 * harness.PCM_ERROR,
    )
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(definition, backend).advance(
            actions, 0, harness.RATE
        )
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        np.testing.assert_allclose(
            rendered[window, 0] * harness.MASTER_GAIN,
            expected,
            rtol=0,
            atol=harness.PCM_ERROR,
        )
