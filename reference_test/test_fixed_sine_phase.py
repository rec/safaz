import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    prepare,
    prepare_trace,
)
from ufor.events import Trigger
from ufor.interface import ScoreReference
from ufor.samples.trace import VoiceStart

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('authored', [0, 0.125, 0.25, 0.5, 1, -1])
def test_pinned_sine_phase_is_relative_to_note_onset(
    authored: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact generated sine phase requires the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'fixed-sine-phase-{authored}'
    folder.mkdir()
    onset = 777
    rate = harness.RATE
    random_phase = authored < 0
    profile = 'portable_band_limited' if random_phase else 'sfizz_fixed_phase'
    path = folder / 'instrument.sfz'
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=*sine key=69 amp_veltrack=0 pan=-100 volume=-24 '
        f'oscillator_phase={authored}\n'
    )
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 69 127\n')
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(path), str(events), str(raw)], check=True, timeout=120)
    pinned = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', pinned, rate, subtype='FLOAT')
    assert not np.any(pinned[:onset])
    assert np.max(np.abs(pinned[onset : onset + 128, 0])) > 0.001
    assert np.max(np.abs(pinned[:, 1])) < harness.PCM_ERROR
    age = np.arange(1200, 3600)
    angle = 2 * np.pi * (440 * age / rate + authored + 0.5)
    basis = np.column_stack((np.sin(angle), np.cos(angle)))
    measured = pinned[onset + age, 0]
    coefficients = 2 * basis.T @ measured / len(age)
    if random_phase:
        assert np.linalg.norm(coefficients) > 0.001
    else:
        assert coefficients[0] > 0.001
        assert abs(coefficients[1]) < 0.08 * coefficients[0], coefficients
    np.testing.assert_allclose(
        measured, basis @ coefficients, rtol=0, atol=2 * harness.PCM_ERROR
    )

    imported = read(
        path,
        generated_source_response=profile,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = write(
        imported.instrument,
        generated_source_response=profile,
        midi_binding=imported.binding,
    )
    assert exported.complete, exported.unimplemented
    canonical = folder / 'canonical.sfz'
    canonical.write_text(exported.contents)
    canonical_raw = folder / 'canonical.f32'
    subprocess.run(
        [probe, str(canonical), str(events), str(canonical_raw)],
        check=True,
        timeout=120,
    )
    reexported = np.fromfile(canonical_raw, dtype=np.float32).reshape(-1, 2)
    if random_phase:
        assert 'oscillator_phase=-1\n' in exported.contents
        other = 2 * basis.T @ reexported[onset + age, 0] / len(age)
        assert np.linalg.norm(other) == pytest.approx(
            np.linalg.norm(coefficients), rel=0.005
        )
    else:
        np.testing.assert_array_equal(reexported, pinned)

    prepared = prepare(imported.instrument, {})
    actions = prepare_trace(
        prepared,
        [
            Trigger(
                tick=onset,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=69,
                pitch_hz=440,
            )
        ],
        seed=0,
    ).actions
    expected = np.zeros((rate, 2))
    start = next(a for a in actions if isinstance(a, VoiceStart))
    if random_phase:
        assert start.oscillator_phase_cycles is not None
        portable_phase = start.oscillator_phase_cycles
    else:
        portable_phase = authored + 0.5
    angle = 2 * np.pi * (440 * np.arange(rate - onset) / rate + portable_phase)
    expected[onset:, 0] = 10 ** ((-24 + 3) / 20) * np.sin(angle)
    live = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=1)}, rate)
    live_audio = np.empty_like(expected)
    live.advance_into({'sampler': actions}, [], 0, rate, live_audio)
    for backend, audio in (
        ('numpy', OfflineSampler(prepared, 'numpy').advance(actions, 0, rate)),
        ('native', OfflineSampler(prepared, 'native').advance(actions, 0, rate)),
        ('native-live', live_audio),
    ):
        np.testing.assert_allclose(audio, expected, rtol=0, atol=2e-12)
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
