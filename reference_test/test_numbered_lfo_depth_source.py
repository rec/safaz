import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize(
    ('pitch_cc', 'volume_cc'),
    [(0, 0), (127, 0), (127, 127), (0, 127)],
    ids=['base', 'pitch', 'pitch-and-volume', 'volume'],
)
def test_sfizz_numbered_lfo_has_independent_pitch_and_volume_depths(
    pitch_cc: int,
    volume_cc: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Numbered LFO depth qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'numbered-lfo-depth-{pitch_cc}-{volume_cc}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2))
    source[:, 0] = 0.0625 + np.arange(rate) / (4 * rate)
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')

    onset = 512
    events = folder / 'events.txt'
    events.write_text(
        f'0 c 20 0\n0 c 21 {pitch_cc}\n0 c 22 {volume_cc}\n{onset} n 60 127\n'
    )
    # With rate zero, wave 6 sits at -1. Pitch depth crosses zero while
    # the omitted volume base contributes zero at its own CC's low endpoint.
    pitch = 75 - 150 * pitch_cc / 127
    volume = -6 * volume_cc / 127
    waveforms = []
    for variant, opcodes in (
        (
            'lfo',
            'lfo1_wave=6 lfo1_freq_oncc20=12 lfo1_pitch=-75 '
            'lfo1_pitch_oncc21=150 lfo1_volume_oncc22=6',
        ),
        ('static', f'tune={pitch:g} volume={volume:g}'),
    ):
        sfz = folder / f'{variant}.sfz'
        sfz.write_text(
            '<control> set_cc7=127\n'
            '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
            f'{opcodes}\n'
        )
        raw = folder / f'{variant}.f32'
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(folder / f'{variant}.wav', audio, rate, subtype='FLOAT')
        waveforms.append(audio[onset + 1024 : onset + 6144])
    actual, expected = waveforms
    assert np.min(expected[:, 0]) > 100 * harness.PCM_ERROR
    np.testing.assert_allclose(actual, expected, rtol=0, atol=harness.PCM_ERROR)
