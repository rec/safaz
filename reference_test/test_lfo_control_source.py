import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize(
    ('rate_cc', 'depth_cc'),
    [(0, 0), (127, 0), (0, 127), (127, 127)],
    ids=['base', 'rate', 'depth', 'rate-and-depth'],
)
@pytest.mark.parametrize(
    ('prefix', 'depth_name'),
    [('amplfo', 'depth'), ('lfo1', 'volume')],
    ids=['legacy', 'numbered'],
)
def test_sfizz_held_cc_adds_to_lfo_frequency_and_volume_depth(
    rate_cc: int,
    depth_cc: int,
    prefix: str,
    depth_name: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Held LFO CCs require the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'held-lfo-cc-{prefix}-{rate_cc}-{depth_cc}'
    rate = harness.RATE / 4096
    _assert_held_gain(
        probe,
        folder,
        f'{prefix}_wave=0 {prefix}_freq={rate} {prefix}_freq_oncc20={rate} '
        f'{prefix}_{depth_name}=2 {prefix}_{depth_name}_oncc21=4',
        f'0 c 20 {rate_cc}\n0 c 21 {depth_cc}\n',
        rate * (1 + rate_cc / 127),
        2 + 4 * depth_cc / 127,
    )


@pytest.mark.parametrize('suffix', ['chanaft', 'polyaft'])
@pytest.mark.parametrize('pressure', [0, 127])
def test_sfizz_held_pressure_adds_to_legacy_lfo_frequency_and_volume_depth(
    pressure: int,
    suffix: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Held LFO pressure requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'held-lfo-{suffix}-{pressure}'
    rate = harness.RATE / 4096
    event = (
        f'0 p {pressure} 0\n'
        if suffix == 'chanaft'
        else f'0 k 60 {pressure}\n0 k 61 {127 - pressure}\n'
    )
    _assert_held_gain(
        probe,
        folder,
        f'amplfo_wave=0 amplfo_freq={rate} amplfo_freq{suffix}={rate} '
        f'amplfo_depth=2 amplfo_depth{suffix}=4',
        event,
        rate * (1 + pressure / 127),
        2 + 4 * pressure / 127,
    )


def _assert_held_gain(
    probe: str,
    folder: Path,
    opcodes: str,
    controls: str,
    frequency: float,
    depth: float,
) -> None:
    folder.mkdir()
    source = np.zeros((harness.RATE, 2))
    source[:, 0] = 1 / 16
    soundfile.write(folder / 'sample.wav', source, harness.RATE, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav loop_mode=one_shot '
        'key=60 amp_veltrack=0 pitch_keytrack=0 '
        f'{opcodes}\n'
    )
    onset = 512
    events = folder / 'events.txt'
    events.write_text(f'{controls}{onset} n 60 127\n')
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', audio, harness.RATE, subtype='FLOAT')
    # The held controls give an exact power-of-two period. The LFO applies
    # the resulting depth to the zero-start triangle in dB.
    frames = np.arange(6144)
    phase = (frequency * frames / harness.RATE + 0.25) % 1
    triangle = 1 - 4 * np.abs(phase - 0.5)
    gain_at_zero = float(audio[onset, 0])
    assert gain_at_zero == pytest.approx(
        source[0, 0] * harness.MASTER_GAIN, abs=2 * harness.PCM_ERROR
    )
    expected = gain_at_zero * 10 ** (triangle * depth / 20)
    np.testing.assert_allclose(
        audio[onset + frames, 0], expected, rtol=0, atol=harness.PCM_ERROR
    )
