import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


def test_sfizz_fixed_beat_lfo_seeks_leave_the_stopped_fallback_phase_intact(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Beat LFO seek qualification requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / 'beat-lfo-seeks'
    folder.mkdir()
    rate = harness.RATE
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav', np.full(rate, amplitude), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 loop_mode=loop_continuous '
        'loop_start=0 loop_end=1023 amp_veltrack=0 pitch_keytrack=0 pan=-100 '
        'lfo1_freq=3 lfo1_beats=2 lfo1_wave=0 lfo1_volume=6\n'
    )
    # Every transport event is at the first frame of a probe render block.
    onset, play, seek_playing, stop, seek_stopped, resume = (
        256,
        8192,
        16384,
        24576,
        32768,
        40960,
    )
    events = folder / 'events.txt'
    events.write_text(
        '0 T 120 0\n0 B 0 0.125\n0 S 0 0\n'
        f'{onset} n 60 127\n{play} S 1 0\n{seek_playing} B 1 2.75\n'
        f'{stop} S 0 0\n{seek_stopped} B 2 1.5\n{resume} S 1 0\n'
    )
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    frames = np.arange(onset + 256, resume + 8192)
    playing = ((frames >= play) & (frames < stop)) | (frames >= resume)
    stopped_frames = (
        np.minimum(frames, play) - onset + np.clip(frames - stop, 0, resume - stop)
    )
    # Host seeks go to absolute quarter-note positions in 4/4.
    beat = np.select(
        [frames < seek_playing, frames < resume],
        [0.125 + 2 * (frames - play) / rate, 6.75 + 2 * (frames - seek_playing) / rate],
        9.5 + 2 * (frames - resume) / rate,
    )
    phase = np.where(playing, beat / 2, 3 * stopped_frames / rate)
    triangle = 1 - 4 * np.abs((phase + 0.25) % 1 - 0.5)
    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    expected = level * 10 ** (6 * triangle / 20)
    np.testing.assert_allclose(
        audio[frames, 0], expected, rtol=0, atol=harness.PCM_ERROR
    )
    np.testing.assert_allclose(audio[frames, 1], 0, rtol=0, atol=harness.FLOAT_ERROR)
    assert (
        abs(audio[seek_playing, 0] - audio[seek_playing - 1, 0])
        > 100 * harness.PCM_ERROR
    )
    assert abs(audio[seek_stopped, 0] - audio[seek_stopped - 1, 0]) < harness.PCM_ERROR
    assert abs(audio[resume, 0] - audio[resume - 1, 0]) > 100 * harness.PCM_ERROR
