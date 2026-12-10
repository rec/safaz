import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


def test_strings_sums_stereo_excitation_and_returns_a_mono_tail(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('The strings effect requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / 'strings-excitation'
    folder.mkdir()
    events = folder / 'events.txt'
    events.write_text('256 n 60 127\n')

    rate = harness.RATE
    samples = np.zeros(rate)
    second_note_hz = 440 * 2 ** ((25 - 69) / 12)
    samples[:4608] = 0.375 * np.sin(2 * np.pi * second_note_hz * np.arange(4608) / rate)
    pcm = np.rint(samples * 32768).astype(np.int16)
    rendered = {}
    for polarity in (1, -1):
        soundfile.write(
            folder / f'source-{polarity}.wav',
            np.column_stack((pcm, polarity * pcm)),
            rate,
            subtype='PCM_16',
        )
        for strings, wet in [(1, 0), (1, 100), (2, 100)]:
            instrument = folder / f'strings-{polarity}-{strings}-{wet}.sfz'
            instrument.write_text(
                '<control> set_cc7=127 hint_ram_based=1\n'
                f'<effect> bus=main type=strings strings_number={strings} '
                f'strings_wet={wet}\n'
                f'<region> sample=source-{polarity}.wav key=60 end=7000 '
                'loop_mode=one_shot amp_veltrack=0\n'
            )
            raw = instrument.with_suffix('.f32')
            subprocess.run(
                [probe, str(instrument), str(events), str(raw)],
                check=True,
                timeout=120,
            )
            audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)[:rate]
            assert len(audio) == rate
            soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
            rendered[polarity, strings, wet] = audio

    # The source and its cancellation have settled by this point.
    tail = slice(5000, 6200)
    added = rendered[1, 2, 100] - rendered[1, 1, 0]
    np.testing.assert_allclose(
        added[:, 0], added[:, 1], rtol=0, atol=harness.FLOAT_ERROR
    )
    assert np.max(np.abs(added[tail])) > 5 * harness.FLOAT_ERROR
    assert np.max(np.abs(added[14000:16000])) > 5 * harness.FLOAT_ERROR
    assert np.max(np.abs((rendered[1, 2, 100] - rendered[1, 1, 100])[tail])) > (
        5 * harness.FLOAT_ERROR
    )
    opposed = rendered[-1, 2, 100] - rendered[-1, 1, 0]
    np.testing.assert_allclose(
        opposed[:, 0], opposed[:, 1], rtol=0, atol=harness.FLOAT_ERROR
    )
    assert np.max(np.abs(opposed)) < 0.01 * np.max(np.abs(added))
