import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


@pytest.mark.parametrize(
    ('processor', 'settings', 'direction'),
    [
        ('gate', 'gate_attack=0 gate_release=0.005 gate_threshold=-18', 1),
        (
            'comp',
            'comp_attack=0.0001 comp_release=0.005 comp_threshold=-24 comp_ratio=12',
            -1,
        ),
    ],
)
def test_linked_detector_depends_on_block_boundaries(
    processor: str,
    settings: str,
    direction: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Linked bus dynamics require the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'linked-detector-{processor}'
    folder.mkdir()
    audio = np.zeros((harness.RATE, 2))
    audio[:4096, 0] = 0.03125
    # The right input is high across a 128-frame boundary that the
    # 256-frame render passes without starting a callback.
    audio[2112:2260, 1] = 0.75
    soundfile.write(folder / 'source.wav', audio, harness.RATE, subtype='PCM_16')
    events = folder / 'events.txt'
    events.write_text('256 n 60 127\n')

    left = {}
    for linked in (0, 1):
        instrument = folder / f'link-{linked}.sfz'
        instrument.write_text(
            '<control> set_cc7=127\n'
            f'<effect> bus=main type={processor} {settings} '
            f'{processor}_stlink={linked}\n'
            '<region> sample=source.wav key=60 end=4095 hint_ram_based=1 '
            'loop_mode=one_shot amp_veltrack=0\n'
        )
        for block in (128, 256):
            raw = folder / f'link-{linked}-{block}.f32'
            subprocess.run(
                [probe, str(instrument), str(events), str(raw), '2', str(block)],
                check=True,
                timeout=120,
            )
            samples = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)[: harness.RATE]
            assert len(samples) == harness.RATE
            soundfile.write(
                raw.with_suffix('.wav'), samples, harness.RATE, subtype='FLOAT'
            )
            left[linked, block] = samples[:, 0]

    plateau = slice(2456, 2500)
    np.testing.assert_allclose(
        left[0, 128][plateau], left[0, 256][plateau], rtol=0, atol=harness.FLOAT_ERROR
    )
    difference = np.mean(left[1, 128][plateau] - left[1, 256][plateau])
    assert direction * difference > 0.002


@pytest.mark.parametrize(
    ('processor', 'settings', 'direction'),
    [
        ('gate', ['gate_attack=0', 'gate_release=0'], 1),
        ('comp', ['comp_attack=0.0001', 'comp_release=0', 'comp_ratio=12'], -1),
    ],
)
def test_linked_detector_holds_the_second_right_oversample(
    processor: str,
    settings: list[str],
    direction: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-effect-probe')
    if not probe:
        pytest.skip('Right-oversample isolation requires the pinned sfizz effect probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'linked-held-oversample-{processor}'
    folder.mkdir()
    rate = harness.RATE
    left = {}
    for frame in (511, 512):
        samples = np.zeros((rate, 2), dtype=np.float32)
        samples[:4096, 0] = 1 / 128
        samples[frame, 1] = 1
        raw = folder / f'input-{frame}.f32'
        rendered = folder / f'output-{frame}.f32'
        samples.tofile(raw)
        soundfile.write(raw.with_suffix('.wav'), samples, rate, subtype='FLOAT')
        subprocess.run(
            [
                probe,
                str(raw),
                str(rendered),
                f'type={processor}',
                f'{processor}_stlink=1',
                f'{processor}_threshold=-35',
                *settings,
            ],
            check=True,
            timeout=120,
        )
        audio = np.fromfile(rendered, dtype=np.float32).reshape(-1, 2)
        assert len(audio) == rate
        soundfile.write(rendered.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        left[frame] = audio[700:740, 0]

    # At callback start the first and second taps of a unit right impulse
    # from the preceding frame are about 0.00374 and 0.03026. The threshold
    # lies between the resulting left-plus-right magnitudes.
    assert direction * np.mean(left[511] - left[512]) > 0.002
