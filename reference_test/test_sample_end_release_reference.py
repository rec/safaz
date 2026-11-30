import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize(
    ('note_off', 'release_seconds'),
    [
        pytest.param(701, 0.5, id='before-in-previous-block'),
        pytest.param(829, 0.5, id='before-in-terminal-block'),
        pytest.param(877, 0.5, id='at-sample-end'),
        pytest.param(925, 0.5, id='after-in-terminal-block'),
        pytest.param(1197, 0.5, id='after-in-next-block'),
        pytest.param(701, 0, id='already-in-linear-fadeout'),
    ],
)
def test_no_loop_note_off_and_sample_end_release(
    note_off: int,
    release_seconds: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'sample-end-release-{request.node.callspec.id}'
    onset = 256
    offset = 64
    end = offset + 621
    terminal_block = 768
    # At 48 kHz the source reaches end-1 after 620 ticks. The pinned probe
    # repeats one source frame at its first block transition after onset.
    hold = onset + end - 1 - offset + 1
    audio = np.zeros((harness.RATE, 2))
    audio[offset : end - 1] = (0.25, 0.125)
    audio[end - 1] = (0.125, 0.125)
    audio[end] = (0, 0.25)
    audio[end + 1 :] = (-0.25, -0.25)
    reference = _render(
        probe,
        folder,
        audio,
        f'offset={offset} end={end} ampeg_release={release_seconds}',
        f'{onset} n 60 127\n{note_off} f 60 0\n',
    )

    gain = reference[onset] / audio[offset]
    np.testing.assert_allclose(gain, harness.MASTER_GAIN, rtol=0, atol=0.002)
    ticks = np.arange(onset, hold + 80)
    fast = 0.006 * harness.RATE / 9
    if note_off >= terminal_block:
        envelope = np.exp(-np.maximum(0, ticks - hold + 1) / fast)
    elif release_seconds:
        slow = release_seconds * harness.RATE / 9
        slow_ticks = np.clip(ticks - note_off + 1, 0, terminal_block - note_off)
        fast_ticks = np.maximum(0, ticks - terminal_block + 1)
        envelope = np.exp(-slow_ticks / slow - fast_ticks / fast)
    else:
        fade_frames = 0.05 * harness.RATE
        linear_ticks = np.clip(ticks - note_off + 1, 0, hold - note_off)
        envelope = (1 - linear_ticks / fade_frames) * np.exp(
            -np.maximum(0, ticks - hold + 1) / fast
        )
    expected = np.where((ticks < hold)[:, None], audio[offset], audio[end])
    np.testing.assert_allclose(
        reference[ticks],
        expected * (gain * envelope[:, None]),
        rtol=0,
        atol=harness.PCM_ERROR,
    )


def test_sample_end_release_feeds_the_filter(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / 'sample-end-release-filter'
    onset, end = 256, 621
    hold = onset + end
    count = 128
    decay = np.exp(-9 * np.arange(1, count + 1) / (0.006 * harness.RATE))
    audio = np.zeros((harness.RATE, 2))
    audio[: end - 1, 0] = 0.25
    audio[end, 1] = 0.25
    opcodes = 'fil_type=lpf_1p cutoff=200 ampeg_release=0.5'
    event = f'{onset} n 60 127\n'
    window = slice(hold, hold + count)
    actual = _render(probe, folder / 'terminal', audio, f'end={end} {opcodes}', event)

    # Keep the filter and its source input history fixed. The longer region
    # plays a baked decay before its own release can change the filter input.
    baked = audio.copy()
    baked[end - 1 : end - 1 + count] = audio[end] * decay[:, None]
    pre_filter = _render(
        probe, folder / 'pre-filter', baked, f'end=4096 {opcodes}', event
    )
    held = audio.copy()
    held[end - 1 : end - 1 + count] = audio[end]
    post_filter = (
        _render(probe, folder / 'post-filter', held, f'end=4096 {opcodes}', event)[
            window
        ]
        * decay[:, None]
    )

    np.testing.assert_allclose(
        actual[window], pre_filter[window], rtol=0, atol=harness.PCM_ERROR
    )
    assert np.max(np.abs(actual[window] - post_filter)) > 10 * harness.PCM_ERROR


def _render(
    probe: str,
    folder: Path,
    audio: np.ndarray,
    opcodes: str,
    event_text: str,
) -> np.ndarray:
    folder.mkdir(parents=True)
    soundfile.write(folder / 'source.wav', audio, harness.RATE, subtype='FLOAT')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'loop_mode=no_loop {opcodes}\n'
    )
    events = folder / 'events.txt'
    events.write_text(event_text)
    raw_output = folder / 'reference.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(raw_output)], check=True, timeout=120
    )
    reference = np.fromfile(raw_output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', reference, harness.RATE, subtype='FLOAT')
    return reference
