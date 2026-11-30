import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize('shape', [16, -16], ids=['positive', 'negative'])
def test_sfizz_shaped_flex_amplifier_interpolates_and_captures_release_level(
    shape: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Shaped envelope qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'shaped-flex-envelope-{shape}'
    folder.mkdir()
    rate = harness.RATE
    amplitude = 1 / 8
    soundfile.write(
        folder / 'sample.wav',
        np.full(rate, amplitude),
        rate,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        'eg1_ampeg=1 eg1_sustain=0 '
        f'eg1_time0=0.125 eg1_level0=1 eg1_shape0={shape} '
        f'eg1_time1=0.0625 eg1_level1=0 eg1_shape1={-shape}\n'
    )
    # Gate before either shape has reached its target, on a render boundary.
    onset = 512
    held = 5888 if shape > 0 else 256
    release = onset + held
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n{release} f 60 0\n')
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    # The stage clock adds one single-precision sample period before observing
    # the curve. Release starts from the last envelope value already emitted.
    attack_position = _stage_position(held, 0.125)
    attack = _table(attack_position, shape)
    tail = _table(_stage_position(rate // 16, 0.0625), -shape)
    expected = np.concatenate([attack, attack[-1] * (1 - tail)])
    gain = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    np.testing.assert_allclose(
        audio[onset : onset + len(expected), 0],
        gain * expected,
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    assert 0.3 < attack[-1] < 0.95
    assert (
        np.max(
            np.abs(
                audio[onset:release, 0] - gain * _power_curve(attack_position, shape)
            )
        )
        > 20 * harness.FLOAT_ERROR
    )
    np.testing.assert_array_equal(audio[release + rate // 16 + 64 :, 0], 0)


def _stage_position(frames: int, duration: float) -> np.ndarray:
    steps = np.full(frames, 1 / harness.RATE, dtype=np.float32)
    return np.cumsum(steps, dtype=np.float32) * np.float32(1 / duration)


def _table(position: np.ndarray, shape: int) -> np.ndarray:
    knots = np.linspace(0, 1, 128, dtype=np.float32)
    return np.interp(position, knots, _power_curve(knots, shape))


def _power_curve(position: np.ndarray, shape: int) -> np.ndarray:
    return position ** (1 + shape) if shape > 0 else 1 - (1 - position) ** (1 - shape)
