import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


def test_sfizz_generated_sine_tracks_note_pitch_and_releases_independently(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated-source note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / 'generated-source'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=*sine oscillator_phase=0 amp_veltrack=0 volume=-24 '
        'pitch_keycenter=69 ampeg_release=0.02\n'
        '<region> lokey=69 hikey=69 pan=-100\n'
        '<region> lokey=81 hikey=81 pan=100\n'
        '<region> sample=*silence lokey=60 hikey=60\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 n 60 127\n512 n 69 127\n512 n 81 127\n8192 f 69 0\n16384 f 81 0\n'
    )
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', rendered, harness.RATE, subtype='FLOAT')

    assert not np.any(rendered[:512])
    frames = np.arange(1200, 3600)
    for channel, frequency in enumerate((440, 880)):
        signal = rendered[frames, channel]
        phase = 2 * np.pi * frequency * (frames - 512) / harness.RATE
        basis = np.column_stack((np.sin(phase), np.cos(phase)))
        coefficients = 2 * basis.T @ signal / len(frames)
        assert coefficients[0] < -0.001
        assert abs(coefficients[1]) < 0.15 * abs(coefficients[0])
        np.testing.assert_allclose(
            signal, basis @ coefficients, rtol=0, atol=2 * harness.PCM_ERROR
        )

    assert np.max(np.abs(rendered[11000:14000, 0])) < harness.PCM_ERROR
    assert np.max(np.abs(rendered[11000:14000, 1])) > 0.001
    assert np.max(np.abs(rendered[19000:])) < harness.PCM_ERROR
