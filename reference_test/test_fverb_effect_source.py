import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


def test_fverb_separates_dry_input_and_wet_controls(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Fverb requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / 'fverb-controls'
    folder.mkdir()
    events = folder / 'events.txt'
    events.write_text('8192 n 60 127\n')
    rate = harness.RATE
    excitation = np.zeros(rate)
    excitation[:240] = 0.3 * np.sin(2 * np.pi * 550 * np.arange(240) / rate)
    soundfile.write(folder / 'source.wav', excitation, rate, subtype='PCM_16')
    effects = {
        'identity': 'type=gain gain=0',
        'default': 'type=fverb',
        'dry': 'type=fverb reverb_dry=37.5',
        'no-input': 'type=fverb reverb_wet=100',
        'hall': 'type=fverb reverb_input=100 reverb_wet=100',
        'room': 'type=fverb reverb_type=small_room reverb_input=100 reverb_wet=100',
        'predelay': 'type=fverb reverb_input=100 reverb_wet=100 reverb_predelay=0.1',
    }
    rendered = {}
    for name, effect in effects.items():
        instrument = folder / f'{name}.sfz'
        instrument.write_text(
            '<control> set_cc7=127 hint_ram_based=1\n'
            f'<effect> bus=main {effect}\n'
            '<region> sample=source.wav key=60 end=4095 '
            'pan=-100 loop_mode=one_shot amp_veltrack=0\n'
        )
        raw = instrument.with_suffix('.f32')
        subprocess.run(
            [probe, str(instrument), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)[:rate]
        assert len(audio) == rate
        soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        rendered[name] = audio

    tolerance = harness.FLOAT_ERROR
    np.testing.assert_array_equal(rendered['default'], 0)
    np.testing.assert_array_equal(rendered['no-input'], 0)
    retention = float(np.float32(0.999))
    dry = float(np.float32(1e-5) * np.float32(37.5))
    # The dry gain is smoothed from zero on every sample, including silence.
    dry_steps = dry * (1 - retention ** np.arange(1, rate + 1)) / (1 - retention)
    np.testing.assert_allclose(
        rendered['dry'],
        dry_steps[:, None] * rendered['identity'],
        rtol=0,
        atol=tolerance,
    )
    hall = rendered['hall']
    assert np.max(np.abs(hall), axis=0).min() > 5 * tolerance
    assert np.max(np.abs(hall[:, 0] - hall[:, 1])) > 5 * tolerance
    assert np.max(np.abs(hall - rendered['room'])) > 5 * tolerance
    hall_start = np.flatnonzero(np.max(np.abs(hall), axis=1) > tolerance)[0]
    delayed = np.flatnonzero(np.max(np.abs(rendered['predelay']), axis=1) > tolerance)
    assert delayed[0] > hall_start + 2000


def test_fverb_clamps_long_predelays_to_the_same_buffer_length(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-effect-probe')
    if not probe:
        pytest.skip('Long Fverb predelay requires the pinned sfizz effect probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / 'fverb-predelay-limit'
    folder.mkdir()
    rate = harness.RATE
    excitation = np.zeros((2 * rate, 2), dtype=np.float32)
    excitation[8192, 0] = 0.75
    input_path = folder / 'source.f32'
    excitation.tofile(input_path)
    rendered = {}
    for seconds in (1, 2, 10):
        raw = folder / f'predelay-{seconds}.f32'
        subprocess.run(
            [
                probe,
                str(input_path),
                str(raw),
                'type=fverb',
                'reverb_input=100',
                'reverb_wet=100',
                f'reverb_predelay={seconds}',
            ],
            check=True,
            timeout=120,
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        assert len(audio) == 2 * rate
        soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        rendered[seconds] = audio
    np.testing.assert_array_equal(rendered[10], rendered[2])
    first = np.flatnonzero(np.max(np.abs(rendered[1]), axis=1) > harness.FLOAT_ERROR)
    capped = np.flatnonzero(np.max(np.abs(rendered[2]), axis=1) > harness.FLOAT_ERROR)
    # Float smoothing followed by truncation leaves the one-second tap at 47,999.
    assert capped[0] - first[0] == 65536 - (rate - 1)
