import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize('transport', ['stopped', 'playing', 'stop-resume'])
def test_sfizz_numbered_lfo_uses_voice_frequency_or_shared_transport_phase(
    transport: Literal['stopped', 'playing', 'stop-resume'],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Beat LFO qualification requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'beat-lfo-{transport}'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=source.wav loop_mode=loop_continuous loop_start=0 '
        'loop_end=1023 amp_veltrack=0 pitch_keytrack=0 pan=-100\n'
        '<group> lfo1_freq=3 lfo1_beats=2 lfo1_wave=0 lfo1_volume=6\n'
        '<region> key=60 output=0\n'
        '<region> key=61 output=1\n'
    )
    first, second, tempo_change = 256, 8448, 32768
    play, stop, resume = 16384, 32768, 49152
    clock_events = (
        f'{play} S 1 0\n{stop} S 0 0\n{resume} S 1 0\n'
        if transport == 'stop-resume'
        else f'{tempo_change} T 60 0\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        f'0 T 120 0\n0 B 1 1.25\n0 S {int(transport == "playing")} 0\n'
        f'{first} n 60 127\n{second} n 61 127\n{clock_events}'
    )
    raw = folder / 'output.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), '4'], check=True, timeout=120
    )
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')

    frames = np.arange(second + 256, 2 * harness.RATE - 256)
    if transport == 'stop-resume':
        # Each voice's Hz phase pauses during host playback and continues from
        # its own saved phase on stop. The host advances only while playing.
        host_frames = np.clip(frames - play, 0, stop - play)
        voice_frames = frames[:, None] - [first, second] - host_frames[:, None]
        play_frames = host_frames + np.maximum(frames - resume, 0)
        beats = 5.25 + 2 * play_frames / harness.RATE
        running = ((frames >= play) & (frames < stop)) | (frames >= resume)
        position = np.where(
            running[:, None], beats[:, None] / 2, 3 * voice_frames / harness.RATE
        )
    elif transport == 'playing':
        # 4/4 host position starts at bar one, beat 1.25. Tempo changes
        # from two beats per second to one at a rendering block boundary.
        beats = (
            5.25
            + (
                2 * np.minimum(frames, tempo_change)
                + np.maximum(frames - tempo_change, 0)
            )
            / harness.RATE
        )
        position = np.broadcast_to(beats[:, None] / 2, (len(frames), 2))
    else:
        position = 3 * (frames[:, None] - [first, second]) / harness.RATE
    shape = 1 - 4 * np.abs((position + 0.25) % 1 - 0.5)
    initial_gain = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    expected = initial_gain * 10 ** (6 * shape / 20)
    np.testing.assert_allclose(
        audio[frames][:, [0, 2]], expected, rtol=0, atol=2 * harness.PCM_ERROR
    )
    np.testing.assert_allclose(
        audio[frames][:, [1, 3]], 0, rtol=0, atol=harness.FLOAT_ERROR
    )
