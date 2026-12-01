import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize(
    ('dry', 'main1', 'mix1', 'main2', 'mix2'),
    [
        (30, 0, 0, 0, 0),
        (0, 40, 0, 0, 0),
        (0, 0, 25, 0, 0),
        (0, 0, 0, 70, 0),
        (0, 0, 0, 0, 15),
        (30, 40, 25, 70, 15),
    ],
    ids=['dry', 'fx1-main', 'fx1-mix', 'fx2-main', 'fx2-mix', 'combined'],
)
def test_pinned_parallel_fx_sends_and_returns_share_one_output_pair(
    dry: int,
    main1: int,
    mix1: int,
    main2: int,
    mix2: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Parallel effect buses require the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'parallel-fx-{dry}-{main1}-{mix1}-{main2}-{mix2}'
    settings = (
        '<effect> output=0 output=1 bus=fx1 directtomain=91 '
        f'fx1tomain=95 fx1tomix={mix1} fx2tomain={main2} fx2tomix=96\n'
        '<effect> output=1 bus=fx1 bus=fx2 type=gain gain=-6 '
        f'directtomain={dry} fx1tomain={main1} fx2tomix={mix2}\n'
        '<master> effect1=25 effect2=35\n'
        '<region> key=60 output=0 pan=-100\n'
        '<group> output=1 effect1=40\n'
        '<region> key=61 pan=-100\n'
        '<region> key=62 pan=100 effect1=10 effect2=65\n'
        '<region> key=63 pan=-100 effect1=0 effect2=80\n'
        '<region> key=64 pan=100 effect1=75 effect2=0\n'
    )
    voices = [(0, 0, 0), (2, 40, 35), (3, 10, 65), (2, 0, 80), (3, 75, 0)]
    onsets = range(256, 256 * (len(voices) + 1), 256)
    rendered = _render(
        probe,
        folder,
        settings,
        ''.join(f'{t} n {key} 127\n' for key, t in enumerate(onsets, 60)),
    )

    # Within an output, return numbers select buses independently of the
    # processor's bus selector. The later setters above replace earlier ones.
    # Each voice feeds dry output and the two independent post-pan sums.
    return1 = (main1 + mix1) / 100
    return2 = (main2 + mix2) / 100 * 10 ** (-6 / 20)
    levels = np.zeros(4)
    for onset, (channel, send1, send2) in zip(onsets, voices, strict=True):
        levels[channel] += (
            1 if channel == 0 else (dry + send1 * return1 + send2 * return2) / 100
        )
        _assert_held(rendered, onset, levels)


@pytest.mark.parametrize('index', [256, 257], ids=['last-bus', 'out-of-range'])
def test_pinned_effect_send_index_limit(
    index: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Effect bus limits require the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'effect-index-{index}'
    rendered = _render(
        probe,
        folder,
        f'<effect> output=1 bus=fx{index} directtomain=0 fx{index}tomain=100\n'
        f'<region> key=60 output=1 pan=-100 effect{index}=100\n',
        '256 n 60 127\n',
    )
    _assert_held(rendered, 256, np.array([0, 0, int(index == 256), 0]))


def _render(probe: str, folder: Path, settings: str, notes: str) -> np.ndarray:
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(
        folder / 'source.wav', np.full(rate, 1 / 32), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=source.wav end=4095 loop_mode=one_shot '
        'amp_veltrack=0 pitch_keytrack=0\n' + settings
    )
    events = folder / 'events.txt'
    events.write_text(notes)
    raw = folder / 'reference.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), '4'], check=True, timeout=120
    )
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)
    soundfile.write(raw.with_suffix('.wav'), rendered, rate, subtype='FLOAT')
    return rendered


def _assert_held(audio: np.ndarray, onset: int, levels: np.ndarray) -> None:
    voice_gain = (1 / 32) * 10 ** (3 / 20) * harness.MASTER_GAIN
    np.testing.assert_allclose(
        audio[onset + 64 : onset + 128],
        np.broadcast_to(levels * voice_gain, (64, 4)),
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
