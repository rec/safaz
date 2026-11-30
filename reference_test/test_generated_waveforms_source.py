import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize('shape', ['triangle', 'square', 'saw'])
@pytest.mark.parametrize('key', [69, 117], ids=['440hz', '7040hz'])
def test_pinned_generated_waves_have_pitch_dependent_bandwidth(
    shape: Literal['triangle', 'square', 'saw'],
    key: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator spectra require the pinned sfizz probe')
    folder = reference_paths[3] / f'generated-{shape}-{key}'
    folder.mkdir()
    events = folder / 'events.txt'
    events.write_text(f'256 n {key} 127\n')
    names = ('triangle', 'tri') if shape == 'triangle' else (shape,)
    audio: list[np.ndarray] = []
    for name in names:
        sfz = folder / f'{name}.sfz'
        sfz.write_text(
            '<control> set_cc7=127\n'
            f'<region> sample=*{name} key={key} amp_veltrack=0 '
            'oscillator_phase=0 pan=-100\n'
        )
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(
            raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT'
        )
        audio.append(rendered)
    if len(audio) == 2:
        np.testing.assert_array_equal(audio[0], audio[1])

    frames = 2400
    frequency = 440 if key == 69 else 7040
    first = frequency * frames // harness.RATE
    spectrum = np.fft.rfft(audio[0][4096 : 4096 + frames, 0])
    assert np.argmax(abs(spectrum)) == first
    normalized = abs(spectrum / spectrum[first])
    if key == 69:
        second, third, fifth = {
            'triangle': (0, 1 / 9, 1 / 25),
            'square': (0, 1 / 3, 1 / 5),
            'saw': (1 / 2, 1 / 3, 1 / 5),
        }[shape]
        np.testing.assert_allclose(
            normalized[first * np.array([2, 3, 5])],
            [second, third, fifth],
            rtol=0,
            atol=0.005,
        )
    else:
        # The fifth harmonic at 35.2 kHz would fold to 12.8 kHz.
        folded = (harness.RATE - 5 * frequency) * frames // harness.RATE
        assert normalized[folded] < 0.005
