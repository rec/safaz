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


@pytest.mark.parametrize('engine', ['sfizz', 'numpy', 'native'])
@pytest.mark.parametrize(
    ('direction', 'rate', 'opcode', 'width'),
    [
        ('forward', 48_000, '', 48),
        ('reverse', 48_000, 'loop_crossfade=0.002', 96),
        ('reverse', 24_000, 'loop_crossfade=0.020', 192),
    ],
)
def test_pre_entry_crossfade_preserves_source_waveform_and_loop_period(
    engine: str,
    direction: str,
    rate: int,
    opcode: str,
    width: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    folder = output / f'pre-entry-{engine}-{direction}-{rate}-{width}'
    folder.mkdir()
    sample = folder / 'a.wav'
    offset, start, end = 128, 192, 384
    audio = np.zeros((rate, 2))
    audio[:start, 0] = 0.10
    audio[start:end, 0] = 0.04
    if direction == 'reverse':
        audio = audio[::-1]
    soundfile.write(sample, audio, rate, subtype='PCM_16')
    path = folder / 'instrument.sfz'
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} offset={offset} loop_mode=loop_continuous '
        f'loop_start={start} loop_end={end - 1} {opcode}\n'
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
    loop = document.body.slices[0].loop
    assert loop is not None and loop.crossfade_frames == width
    decoded = soundfile.read(sample, always_2d=True)[0]
    onset = 272
    period = end - start
    indices = np.arange(3 * period) + offset
    indices = np.where(indices < start, indices, start + (indices - start) % period)
    stride = harness.RATE // rate
    ticks = onset + np.arange(len(indices)) * stride
    stream = decoded if direction == 'forward' else decoded[::-1]
    progress = np.clip((indices - (end - width)) / width, 0, 1)
    weight = (1 - np.cos(np.pi * progress)) / 2
    weight[indices < start] = 0
    expected = stream[indices, 0] * (1 - weight) + stream[0, 0] * weight
    if engine == 'sfizz':
        probe = request.config.getoption('--sfizz-pressure-probe')
        if not probe:
            pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
        event_path = folder / 'events.txt'
        event_path.write_text(f'{onset} n 60 127\n')
        raw_output = folder / 'reference.f32'
        subprocess.run(
            [probe, str(path), str(event_path), str(raw_output)],
            check=True,
            timeout=120,
        )
        audio = np.fromfile(raw_output, dtype=np.float32).reshape(-1, 2)
        # The pinned player repeats the source position at its first subsequent
        # render block. Align source coordinates after this single held frame.
        ticks += ticks >= 512
        # sfizz linearly interpolates its 128-point cosine table.
        table_error = abs(stream[0, 0] - stream[start, 0]) * np.pi**2 / (16 * 127**2)
        nominal_gain = harness.MASTER_GAIN
        tolerance = table_error + harness.PCM_ERROR
    else:
        definition = sample_instrument.prepare(
            document, {document.assets[0].name: decoded}
        )
        events = [
            Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60)
        ]
        actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
        audio = sample_instrument.OfflineSampler(definition, engine).advance(
            actions, 0, harness.RATE
        )
        nominal_gain = 1.0
        tolerance = harness.PCM_ERROR
    # Isolate the fade from static stereo and controller gain.
    gain = float(audio[onset, 0] / stream[0, 0])
    assert gain == pytest.approx(nominal_gain, rel=0.003)
    soundfile.write(folder / 'rendered.wav', audio, harness.RATE, subtype='FLOAT')
    np.testing.assert_allclose(audio[ticks, 0] / gain, expected, rtol=0, atol=tolerance)
