import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import effects
from ufor import audio_effects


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
        prepared = _prepared_plate(
            audio_effects.PlateReverb(
                name='room', predelay_seconds=seconds, dry_gain=0, wet_gain=0.6
            ),
            len(excitation),
        )
        portable = effects.OfflineEffects(prepared, 'native').advance(
            {'main': excitation.astype(np.float64)}, [], 0, len(excitation)
        )
        soundfile.write(
            folder / f'enge-predelay-{seconds}.wav', portable, rate, subtype='FLOAT'
        )
        np.testing.assert_allclose(portable, audio, rtol=0, atol=harness.FLOAT_ERROR)
    np.testing.assert_array_equal(rendered[10], rendered[2])
    first = np.flatnonzero(np.max(np.abs(rendered[1]), axis=1) > harness.FLOAT_ERROR)
    capped = np.flatnonzero(np.max(np.abs(rendered[2]), axis=1) > harness.FLOAT_ERROR)
    # Float smoothing followed by truncation leaves the one-second tap at 47,999.
    assert capped[0] - first[0] == 65536 - (rate - 1)


@pytest.mark.parametrize(
    ('profile', 'depth', 'frequency', 'decay', 'density', 'predelay'),
    [
        ('large_room', 0.0005, 0.6, 0.40625, 0.8, 0.02),
        ('mid_room', 0.0005, 1.25, 0.3125, 0.5, 0.0075),
        ('small_room', 0.0005, 1.5, 0.03125, 0.2, 0.1),
        ('large_hall', 0.0015, 0.275, 0.5625, 0.8, 0),
        ('mid_hall', 0.0015, 0.5, 0.46875, 0.5, 0.025),
        ('small_hall', 0.0015, 0.65, 0.3125, 0.2, 0.015),
        ('chamber', 0.0015, 0.85, 0.59375, 0.8, 0.0125),
    ],
)
def test_fverb_tank_matches_pinned_render_from_identical_stereo_input(
    profile: str,
    depth: float,
    frequency: float,
    decay: float,
    density: float,
    predelay: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-effect-probe')
    if not probe:
        pytest.skip('Identical-input Fverb requires the pinned sfizz effect probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'fverb-tank-{profile}'
    folder.mkdir()
    rate = harness.RATE
    signal = np.zeros((rate, 2), dtype=np.float32)
    clock = np.arange(240) / rate
    signal[256:496, 0] = 0.35 * np.sin(2 * np.pi * 710 * clock)
    signal[6179:6419, 1] = -0.3 * np.cos(2 * np.pi * 2300 * clock)
    input_path = folder / 'source.f32'
    signal.tofile(input_path)
    raw = folder / 'sfizz.f32'
    subprocess.run(
        [
            probe,
            str(input_path),
            str(raw),
            'type=fverb',
            f'reverb_type={profile}',
            'reverb_size=25',
            f'reverb_predelay={predelay}',
            'reverb_tone=87.5',
            'reverb_damp=25',
            'reverb_input=92.5',
            'reverb_dry=37.5',
            'reverb_wet=50',
        ],
        check=True,
        timeout=120,
    )
    expected = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    cutoff = 440 * 2 ** ((21 + 87.5 * 1.08 - 69) / 12)
    prepared = _prepared_plate(
        audio_effects.PlateReverb(
            name='room',
            input_gain=0.925,
            dry_gain=0.375,
            wet_gain=0.3,
            tone_hz=cutoff,
            damping_hz=cutoff,
            predelay_seconds=predelay,
            tail_density=density,
            decay=decay,
            modulation_hz=frequency,
            modulation_seconds=depth,
        ),
        rate,
    )
    soundfile.write(folder / 'source.wav', signal, rate, subtype='FLOAT')
    soundfile.write(raw.with_suffix('.wav'), expected, rate, subtype='FLOAT')
    for backend in ('numpy', 'native'):
        rendered = effects.OfflineEffects(prepared, backend).advance(
            {'main': signal.astype(np.float64)}, [], 0, rate
        )
        soundfile.write(folder / f'enge-{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(rendered, expected, rtol=0, atol=harness.FLOAT_ERROR)


def _prepared_plate(
    processor: audio_effects.PlateReverb, frames: int
) -> effects.PreparedEffects:
    graph = effects.serial_graph(
        audio_effects.AttachmentScope.master,
        audio_effects.GraphInput(
            name='main', channels=['left', 'right'], source=audio_effects.MainStream()
        ),
        [processor],
        frames,
    )
    return effects.prepare(graph, harness.RATE)
