from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.sample_instrument import (
    OfflineSampler,
    SamplerSnapshot,
    prepare,
    prepare_trace,
)
from ufor.events import ControlChange, Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('gain_db', [-12, 0, 9])
@pytest.mark.parametrize('response_type', ['peak', 'lshelf', 'hshelf'])
@pytest.mark.parametrize(
    ('velocity', 'use_cc'), [(127, False), (64, False), (64, True)]
)
def test_eq_matches_pinned_reference_at_center_and_both_sides(
    gain_db: int,
    response_type: str,
    velocity: int,
    use_cc: bool,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    case = harness.Case(
        name='unity', notes=[harness.Note(tick=11, velocity=velocity)], end_tick=6000
    )
    folder = output / f'eq-{response_type}-{gain_db}-{velocity}-cc-{use_cc}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    settings = f'eq1_freq=2500 eq1_bw=1.5 eq1_gain={gain_db} eq1_type={response_type}'
    effective_center, effective_gain = 2500.0, float(gain_db)
    effective_width = 1.5
    if velocity == 64:
        settings += ' eq1_veltofreq=1800 eq1_veltogain=-6 amp_veltrack=0'
        effective_center += 1800 * velocity / 127
        effective_gain -= 6 * velocity / 127
    if use_cc:
        settings += (
            ' eq1_freq_oncc1=900 eq1_gain_oncc1=15 eq1_bw_oncc1=0.75'
            ' eq1_bw_curvecc1=2 eq1_freq_smoothcc1=8 eq1_gain_smoothcc1=8'
            ' eq1_bw_smoothcc1=8\n<control> set_cc1=63'
        )
        effective_center += 900 * 63 / 127
        effective_gain += 15 * 63 / 127
        effective_width += 0.75 * 64 / 127
    sfz.write_text(sfz.read_text() + f'\n{settings}\n')
    center = 2 * np.pi * effective_center / rate
    half_inverse_q = np.sinh(
        np.log(2) * effective_width * center / (2 * np.sin(center))
    )
    edge_ratio = np.hypot(1, half_inverse_q) + half_inverse_q
    phases = 2 * np.arctan(
        np.tan(center / 2) * np.array([1 / edge_ratio, 1, edge_ratio])
    )
    frequencies = phases * rate / (2 * np.pi)
    inputs = 0.04 * np.sin(np.arange(rate)[:, None] * phases).sum(axis=1)
    sample = folder / 'a.wav'
    soundfile.write(
        sample, np.column_stack([inputs, np.zeros(rate)]), rate, subtype='PCM_16'
    )
    decoded, _ = soundfile.read(sample, always_2d=True)
    compiled = read(
        sfz,
        eq_response='sfizz_rbj',
        eq_cc_response='portable_ramp' if use_cc else 'diagnose',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None
    document = compiled.instrument
    prepared = prepare(document, {'asset-1': decoded})
    onset = 11 * 25
    events: list[Trigger | ControlChange] = [
        Trigger(
            tick=onset,
            ordinal=0,
            part='main',
            trigger_id='note',
            key=60,
            velocity=velocity / 127,
            pitch_hz=440 * 2 ** ((60 - 69) / 12),
        )
    ]
    if use_cc:
        events.append(
            ControlChange(
                tick=16_000,
                ordinal=1,
                control='cc-1',
                part='main',
                scope='part',
                value=0.0,
            )
        )
    actions = prepare_trace(document.body, events, seed=0).actions
    response_window = slice(4096, 7936)
    window_phases = np.arange(3840)[:, None] * phases
    basis = np.column_stack(
        [np.sin(window_phases), np.cos(window_phases), np.ones(len(window_phases))]
    )

    def amplitudes(audio: np.ndarray) -> np.ndarray:
        weights = np.linalg.lstsq(basis, audio, rcond=None)[0]
        return np.hypot(weights[:3], weights[3:6])

    if response_type == 'peak':
        response = 10 ** (effective_gain / np.array([40, 20, 40]))
    else:
        # Prewarped analog shelf transfer, evaluated without digital coefficients.
        ratios = np.array([1 / edge_ratio, 1, edge_ratio])
        if response_type == 'hshelf':
            ratios = 1 / ratios
        gain = 10 ** (effective_gain / 40)
        damping = 2j * np.sqrt(gain) * half_inverse_q * ratios
        response = gain * np.abs(
            (gain - ratios**2 + damping) / (1 - gain * ratios**2 + damping)
        )
    expected = (
        amplitudes(decoded[response_window, 0])
        * response
        * harness.MASTER_GAIN
        * harness.authored_pan_gains(case)[0]
    )
    window = slice(onset + 4096, onset + 7936)
    for backend in ('native', 'numpy'):
        rendered = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        if use_cc:
            split = 16_107
            sampler = OfflineSampler(prepared, backend)
            first = sampler.advance(actions, 0, split)
            saved = SamplerSnapshot.model_validate_json(
                sampler.snapshot().model_dump_json()
            )
            sampler = OfflineSampler(prepared, backend)
            sampler.restore(saved)
            recovered = np.concatenate([first, sampler.advance([], split, rate)])
            np.testing.assert_array_equal(recovered, rendered)
            assert (
                np.max(
                    np.abs(
                        amplitudes(rendered[20_000:23_840, 0])
                        - amplitudes(rendered[window, 0])
                    )
                )
                > harness.PCM_ERROR
            )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            amplitudes(rendered[window, 0] * harness.MASTER_GAIN),
            expected,
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
    reference = harness.render_reference(executable, folder, 256)
    reference_amplitudes = amplitudes(reference[window, 0])
    harness.write_json(
        folder / 'eq-response.json',
        {
            'frequencies': frequencies.tolist(),
            'expected': expected.tolist(),
            'reference': reference_amplitudes.tolist(),
        },
    )
    np.testing.assert_allclose(
        reference_amplitudes, expected, rtol=0, atol=2 * harness.PCM_ERROR
    )


@pytest.mark.parametrize(
    ('authored_band', 'effective_band', 'frequency', 'amplitude'),
    [
        ('eq1_gain=96 eq1_bw=0.001', 'eq1_gain=60 eq1_bw=0.01', 2500, 0.0004),
        ('eq1_gain=-9 eq1_bw=4', 'eq1_gain=-9 eq1_bw=3.99', 20000, 0.25),
    ],
)
def test_pinned_eq_clamps_gain_bandwidth_and_q(
    authored_band: str,
    effective_band: str,
    frequency: int,
    amplitude: float,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=6000, source_channels=1)
    source = amplitude * np.sin(np.arange(rate) * (2 * np.pi * frequency / rate))
    rendered: list[np.ndarray] = []
    for name, band in (('authored', authored_band), ('effective', effective_band)):
        folder = output / f'eq-dsp-limits-{frequency}-{name}'
        harness.create_inputs(case, folder)
        soundfile.write(folder / 'a.wav', source, rate, subtype='PCM_16')
        sfz = folder / 'instrument.sfz'
        sfz.write_text(sfz.read_text() + f'\neq1_freq={frequency} {band}\n')
        audio = harness.render_reference(executable, folder, 256)
        onset = note.tick * 25
        rendered.append(audio[onset : onset + 8000])
    assert np.max(np.abs(rendered[0])) > 2 * harness.PCM_ERROR
    np.testing.assert_array_equal(*rendered)
