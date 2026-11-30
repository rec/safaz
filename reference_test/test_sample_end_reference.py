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
from safaz.release import SampleEndResponse


@pytest.mark.parametrize(
    'sample_end_response',
    ['source_exhaustion', 'portable_hold'],
    ids=['ordinary', 'held'],
)
@pytest.mark.parametrize(
    ('onset', 'source_rate', 'cancelled'),
    [
        pytest.param(256, 24_000, False, id='block-start-24k'),
        pytest.param(256, 48_000, False, id='block-start-48k'),
        pytest.param(416, 24_000, False, id='next-block-24k'),
        pytest.param(416, 48_000, True, id='late-short-note-48k'),
    ],
)
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
@pytest.mark.parametrize('authored_end', [False, True], ids=['eof', 'end-opcode'])
def test_sample_end_release_timing_and_held_source_frame(
    source_rate: int,
    direction: str,
    authored_end: bool,
    onset: int,
    cancelled: bool,
    sample_end_response: SampleEndResponse,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    held = sample_end_response == 'portable_hold'
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'sample-end-{request.node.callspec.id}'
    folder.mkdir()
    sample = folder / 'source.wav'
    end = 191 if authored_end else source_rate - 1
    offset = end - 61
    stream = np.zeros((source_rate, 2))
    stream[offset : end - 1] = (0.25, 0.0625)
    stream[end - 1] = (0.125, 0.125)
    stream[end] = (0.0, 0.25)
    stream[end + 1 :] = (-0.125, -0.25)
    soundfile.write(
        sample,
        stream if direction == 'forward' else stream[::-1],
        source_rate,
        subtype='PCM_16',
    )
    path = folder / 'instrument.sfz'
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} offset={offset} loop_mode=one_shot ampeg_release=0.5 '
        + (f'end={end}\n' if authored_end else '\n')
    )
    event_path = folder / 'events.txt'
    event_path.write_text(f'{onset} n 60 127\n')
    raw_output = folder / 'reference.f32'
    subprocess.run(
        [probe, str(path), str(event_path), str(raw_output)], check=True, timeout=120
    )
    reference = np.fromfile(raw_output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', reference, harness.RATE, subtype='FLOAT')

    stride = harness.RATE // source_rate
    hold = onset + (end - 1 - offset) * stride
    if cancelled:
        # sfizz compares the local sample end (60) with the pending position
        # of the ADSR onset in the same block (160) and cancels the voice.
        assert not np.any(reference)
    else:
        # This probe renders 256 frames per block. sfizz repeats one source
        # position at the first block transition after onset.
        next_block = 512
        reference_hold = hold + (hold >= next_block)
        gain = reference[onset] / stream[offset]
        np.testing.assert_allclose(gain, harness.MASTER_GAIN, rtol=0, atol=0.002)
        ticks = np.arange(onset, reference_hold)
        positions = offset + (ticks - onset - (ticks >= next_block)) / stride
        np.testing.assert_allclose(
            reference[onset:reference_hold],
            np.column_stack(
                [np.interp(positions, np.arange(source_rate), c) for c in stream.T]
            )
            * gain,
            rtol=0,
            atol=harness.PCM_ERROR,
        )
        np.testing.assert_allclose(
            reference[reference_hold : reference_hold + 64, 1],
            gain[1]
            * stream[end, 1]
            * np.exp(-9 * np.arange(1, 65) / (0.006 * harness.RATE)),
            rtol=0,
            atol=harness.PCM_ERROR,
        )
        np.testing.assert_allclose(
            reference[reference_hold:, 0], 0, rtol=0, atol=harness.PCM_ERROR
        )
        # The ADSR adds a low-level linear transition after its exponential stage.
        assert 2700 <= np.flatnonzero(reference[reference_hold:, 1])[-1] < 2800

    compiled = read(
        path,
        reverse_coordinates='sfizz_stream',
        sample_end_response=sample_end_response,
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
    retire = onset + (end + 1 - offset) * stride
    tail = np.column_stack(
        [
            np.interp(np.arange(retire - hold) / stride, [0, 1], c)
            for c in stream[end - 1 : end + 1].T
        ]
    )
    for backend in ('numpy', 'native'):
        renderer = sample_instrument.OfflineSampler(definition, backend)
        first = renderer.advance(actions, 0, hold)
        before_hold = renderer.snapshot()
        release = renderer.advance([], hold, harness.RATE)
        rendered = np.concatenate((first, release))
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        native_gain = rendered[onset] / stream[offset]
        assert np.all(native_gain > 0.9)
        if held:
            positions = offset + np.arange(hold - onset) / stride
            np.testing.assert_allclose(
                first[onset:hold],
                np.column_stack(
                    [np.interp(positions, np.arange(source_rate), c) for c in stream.T]
                )
                * native_gain,
                rtol=0,
                atol=harness.PCM_ERROR,
            )
            expected = (
                stream[end]
                * native_gain
                * np.exp(-9 * np.arange(64) / (0.006 * harness.RATE))[:, None]
            )
            np.testing.assert_allclose(
                release[:64], expected, rtol=0, atol=harness.PCM_ERROR
            )
            assert not np.any(release[:, 0])
            assert not np.any(release[3000:])
            renderer.restore(before_hold)
            np.testing.assert_array_equal(
                renderer.advance([], hold, harness.RATE), release
            )
            renderer.restore(before_hold)
            replay = np.concatenate(
                (
                    renderer.advance([], hold, hold + 39),
                    renderer.advance([], hold + 39, harness.RATE),
                )
            )
            np.testing.assert_allclose(
                replay, release, rtol=0, atol=4 * np.finfo(np.float64).eps
            )
            continue
        np.testing.assert_allclose(
            rendered[hold:retire], tail * native_gain, rtol=0, atol=harness.PCM_ERROR
        )
        assert not np.any(rendered[retire:])
