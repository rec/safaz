import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from filter_oracle import FilterSpec, apply_filters
from test_shaped_flex_envelope_source import _table
from ufor.events import Release, Trigger

from safaz.reader import read


def test_sfizz_shaped_filter_envelope_matches_settled_cutoff_and_resonance(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Shaped filter envelope qualification requires the pinned sfizz probe'
        )
    folder = reference_paths[3] / 'shaped-filter-envelope-held'
    folder.mkdir()
    _write_tone(folder)
    release = ONSET + 8192
    events = folder / 'events.txt'
    events.write_text(f'{ONSET} n 60 127\n{release} f 60 0\n')
    rendered = {}
    variants = {
        'shaped': _shaped_filter(),
        'held': _region(1200 * np.sqrt(2), 6),
        'released': _region(1200, 0),
    }
    for name, text in variants.items():
        sfz = folder / f'{name}.sfz'
        sfz.write_text(
            '<control> set_cc7=127 hint_ram_based=1\n' + text + 'ampeg_release=0.5\n'
        )
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
        rendered[name] = audio
    for name, frames in (
        ('held', slice(release - 1024, release - 512)),
        ('released', slice(release + 4096, release + 4608)),
    ):
        assert np.max(np.abs(rendered[name][frames])) > 0.005, name
        assert (
            np.max(np.abs(rendered['held'][frames] - rendered['released'][frames]))
            > 0.005
        )
        np.testing.assert_allclose(
            rendered['shaped'][frames],
            rendered[name][frames],
            rtol=0,
            atol=harness.PCM_ERROR,
        )


@pytest.mark.parametrize('held', [4096, 8192], ids=['before-sustain', 'held'])
def test_portable_sampled_filter_shape_matches_independent_cutoff_and_q_trajectories(
    held: int, backend: Literal['numpy', 'native'], tmp_path: Path
) -> None:
    rate = harness.RATE
    sample = _write_tone(tmp_path)
    sfz = tmp_path / 'instrument.sfz'
    sfz.write_text(
        _shaped_filter() + 'eg2_ampeg=1 eg2_sustain=0 eg2_time0=0 eg2_level0=1 '
        'eg2_time1=0.25 eg2_level1=0\n'
    )
    compiled = read(
        sfz, filter_response='sfizz_rbj', flex_envelope_response='portable_sampled'
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    decoded, _ = soundfile.read(sample, always_2d=True)
    prepared = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    release = ONSET + held
    actions = sample_instrument.prepare_trace(
        document.body,
        [
            Trigger(tick=ONSET, ordinal=0, part='main', trigger_id='note', key=60),
            Release(tick=release, ordinal=1, part='main', trigger_id='note'),
        ],
        seed=0,
    ).actions
    split = release + 901
    sampler = sample_instrument.OfflineSampler(prepared, backend)
    head = sampler.advance(actions, 0, split)
    state = sample_instrument.SamplerSnapshot.model_validate_json(
        sampler.snapshot().model_dump_json()
    )
    tail = sampler.advance([], split, rate)
    restored = sample_instrument.OfflineSampler(prepared, backend)
    restored.restore(state)
    replay = np.concatenate(
        [
            restored.advance([], split, split + 773),
            restored.advance([], split + 773, rate),
        ]
    )
    np.testing.assert_allclose(replay, tail, rtol=0, atol=1e-14)
    audio = np.concatenate([head, replay])
    soundfile.write(tmp_path / f'{backend}.wav', audio, rate, subtype='FLOAT')

    attack = _table(np.arange(held + 1) / (rate // 8), 4)
    release_clock = np.arange(rate // 4)
    decay = _table(release_clock / (rate // 16), -4)
    envelope = np.concatenate([attack[:-1], attack[-1] * (1 - decay)])
    amplitude = np.concatenate([np.ones(held), 1 - release_clock / (rate // 4)])
    filtered = apply_filters(
        decoded[: len(envelope)] * amplitude[:, None],
        [FilterSpec(response='lpf_2p')],
        [1200 * np.exp2(envelope / 2)],
        rate,
        q_trajectories=[10 ** (6 * envelope / 20)],
    )
    expected = np.zeros_like(audio)
    expected[ONSET : ONSET + len(envelope), 0] = filtered[:, 0] * 10 ** (3 / 20)
    np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)

    if backend == 'native':
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        rendered = np.empty_like(expected)
        live.advance_into({'sampler': actions}, [], 0, split, rendered[:split])
        saved = live.snapshot()
        live.advance_into({'sampler': []}, [], split, rate, rendered[split:])
        np.testing.assert_allclose(rendered, expected, rtol=0, atol=harness.FLOAT_ERROR)
        live.restore(saved)
        replay = np.empty_like(rendered[split:])
        live.advance_into({'sampler': []}, [], split, split + 773, replay[:773])
        live.advance_into({'sampler': []}, [], split + 773, rate, replay[773:])
        np.testing.assert_array_equal(replay, rendered[split:])
        soundfile.write(tmp_path / 'native-live.wav', rendered, rate, subtype='FLOAT')


def _write_tone(folder: Path) -> Path:
    rate = harness.RATE
    tone = 0.125 * np.sin(2 * np.pi * 1500 * np.arange(rate) / rate)
    sample = folder / 'tone.wav'
    soundfile.write(sample, tone, rate, subtype='PCM_16')
    return sample


def _region(cutoff: float, resonance: float) -> str:
    return (
        '<region> sample=tone.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        f'fil_type=lpf_2p cutoff={cutoff} resonance={resonance}\n'
    )


def _shaped_filter() -> str:
    return _region(1200, 0) + (
        'eg1_sustain=0 eg1_time0=0.125 eg1_level0=1 eg1_shape0=4 '
        'eg1_time1=0.0625 eg1_level1=0 eg1_shape1=-4 '
        'eg1_cutoff=600 eg1_resonance=6\n'
    )


ONSET = 512
