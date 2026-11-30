import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize(
    ('direct', 'to_main', 'to_mix', 'gain_db'),
    [
        (0, 50, 0, None),
        (0, 0, 25, None),
        (0, 50, 25, None),
        (30, 50, 25, None),
        (30, 50, 25, -6),
        (30, 50, 25, 6),
    ],
    ids=[
        'main-return',
        'mix-return',
        'combined-returns',
        'dry-and-returns',
        'gain-cut',
        'gain-boost',
    ],
)
def test_sfizz_sums_dry_and_effect_returns_within_the_selected_pair(
    direct: int,
    to_main: int,
    to_mix: int,
    gain_db: int | None,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Effect-send routing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'effect-send-{direct}-{to_main}-{to_mix}-{gain_db}'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    effect = '' if gain_db is None else f' type=gain gain={gain_db}'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<effect> output=1 bus=fx1 directtomain={direct} '
        f'fx1tomain={to_main} fx1tomix={to_mix}{effect}\n'
        '<global> sample=source.wav loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '<region> key=60 output=0 pan=-100 effect1=100\n'
        '<group> output=1 effect1=40\n'
        '<region> key=61 pan=-100\n'
        '<region> key=62 pan=100 effect1=0\n'
        '<region> key=63 pan=-100 effect1=65\n'
    )
    onsets = [256, 512, 768, 1024]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{onset} n {key} 127\n' for key, onset in enumerate(onsets, 60))
    )
    raw = folder / 'output.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), '4'], check=True, timeout=120
    )
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)
    soundfile.write(raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT')

    # Both left-panned voices feed the same bus. Its gain applies to both returns.
    dry = direct / 100
    effect_gain = 10 ** ((gain_db or 0) / 20)
    wet = effect_gain * (to_main + to_mix) / 100
    voice_gain = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    levels = [
        (1, 0, 0, 0),
        (1, 0, dry + 0.4 * wet, 0),
        (1, 0, dry + 0.4 * wet, dry),
        (1, 0, 2 * dry + (0.4 + 0.65) * wet, dry),
    ]
    for onset, expected in zip(onsets, levels, strict=True):
        np.testing.assert_allclose(
            rendered[onset + 64 : onset + 128],
            np.broadcast_to(np.asarray(expected) * voice_gain, (64, 4)),
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
