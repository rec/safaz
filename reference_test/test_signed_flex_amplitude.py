import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from ufor.events import Release, Trigger
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('entry', 'target', 'depth'),
    [
        pytest.param(0.75, -0.5, 50, id='bipolar-positive-depth'),
        pytest.param(0.25, 1, -50, id='unipolar-negative-depth'),
        pytest.param(-0.5, 0.75, -50, id='bipolar-negative-depth'),
    ],
)
@pytest.mark.parametrize('shape', [0, -2], ids=['linear', 'sampled'])
def test_pinned_signed_flex_amplitude_multiplies_independent_release(
    entry: float,
    target: float,
    depth: int,
    shape: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Signed flexible amplitude requires the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'signed-flex-amplitude-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    onset = 512
    release = 5120
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n{release} f 60 0\n')
    audio = {}
    for label, amount in [
        ('neutral', ''),
        ('signed', _flex(entry, target, depth, shape)),
    ]:
        path = folder / f'{label}.sfz'
        path.write_text('<control> set_cc7=127\n' + _REGION + amount + '\n')
        raw = path.with_suffix('.f32')
        subprocess.run(
            [probe, str(path), str(events), str(raw)], check=True, timeout=120
        )
        audio[label] = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(path.with_suffix('.wav'), audio[label], rate, subtype='FLOAT')

    attack_duration, release_duration = 0.125, 0.0625
    held = release - onset
    tail = int(rate * release_duration)
    sample_period = np.float32(1 / rate)
    attack_position = np.cumsum(np.full(held, sample_period), dtype=np.float32)
    tail_position = np.cumsum(np.full(tail, sample_period), dtype=np.float32)
    attack = entry + (target - entry) * _curve(attack_position / attack_duration, shape)
    decay = attack[-1] * (1 - _curve(tail_position / release_duration, -shape))
    expected = np.zeros(len(audio['neutral']))
    expected[onset:release] = attack * depth / 100
    expected[release : release + tail] = decay * depth / 100
    assert audio['neutral'][release + tail, 0] > 4 * harness.PCM_ERROR
    assert audio['signed'][release + tail // 2, 0] < -4 * harness.PCM_ERROR
    np.testing.assert_allclose(
        audio['signed'],
        audio['neutral'] * expected[:, None],
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    _assert_portable(folder, entry, target, depth, shape, onset, release)
    canonical = folder / 'canonical.sfz'
    canonical_audio = canonical.with_suffix('.f32')
    subprocess.run(
        [probe, str(canonical), str(events), str(canonical_audio)],
        check=True,
        timeout=120,
    )
    np.testing.assert_array_equal(
        np.fromfile(canonical_audio, dtype=np.float32), audio['signed'].ravel()
    )


def _assert_portable(
    folder: Path,
    entry: float,
    target: float,
    depth: int,
    shape: int,
    onset: int,
    release: int,
) -> None:
    rate = harness.RATE
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    profile = 'portable_sampled' if shape else 'portable_linear'
    source = soundfile.read(folder / 'sample.wav', always_2d=True)[0]
    events = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60),
        Release(tick=release, ordinal=1, part='main', trigger_id='note'),
    ]
    rendered = {}
    for label in ('neutral', 'signed'):
        imported = read(
            folder / f'{label}.sfz',
            flex_envelope_response=profile,
            midi_binding=binding,
        )
        assert imported.complete and imported.instrument and imported.binding, (
            imported.unimplemented
        )
        score = imported.instrument
        if label == 'signed':
            exported = write(score, midi_binding=imported.binding)
            assert exported.complete, exported.unimplemented
            canonical = folder / 'canonical.sfz'
            canonical.write_text(exported.contents)
            recovered = read(
                canonical, flex_envelope_response=profile, midi_binding=binding
            )
            assert recovered.complete and recovered.instrument is not None, (
                recovered.unimplemented
            )
            assert recovered.instrument.body.slots == score.body.slots
            score = recovered.instrument
        prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
        actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
        offline = {
            backend: sample_instrument.OfflineSampler(prepared, backend).advance(
                actions, 0, rate
            )
            for backend in ('numpy', 'native')
        }
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        block = np.empty((rate, 2))
        split = release + 193
        live.advance_into({'sampler': actions}, [], 0, split, block[:split])
        state = live.snapshot()
        live.advance_into({'sampler': []}, [], split, rate, block[split:])
        if label == 'signed':
            live.restore(state)
            replay = np.empty_like(block[split:])
            live.advance_into({'sampler': []}, [], split, rate, replay)
            np.testing.assert_array_equal(replay, block[split:])
        rendered[label] = offline | {'live': block}

    held, tail = release - onset, rate // 16
    attack = entry + (target - entry) * _curve(np.arange(held + 1) / (rate // 8), shape)
    decay = attack[-1] * (1 - _curve(np.arange(tail) / tail, -shape))
    expected = np.zeros(rate)
    expected[onset:release] = attack[:-1] * depth / 100
    expected[release : release + tail] = decay * depth / 100
    for backend, actual in rendered['signed'].items():
        neutral = rendered['neutral'][backend]
        assert neutral[release + tail, 0] > 4 * harness.PCM_ERROR
        assert actual[release + tail // 2, 0] < -4 * harness.PCM_ERROR
        np.testing.assert_allclose(
            actual,
            neutral * expected[:, None],
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
        soundfile.write(folder / f'{backend}.wav', actual, rate, subtype='FLOAT')


def _curve(position: np.ndarray, shape: int) -> np.ndarray:
    if not shape:
        return np.minimum(position, 1)
    knots = np.linspace(0, 1, 128, dtype=np.float32)
    levels = knots ** (1 + shape) if shape > 0 else 1 - (1 - knots) ** (1 - shape)
    return np.interp(position, knots, levels)


def _flex(entry: float, target: float, depth: int, shape: int) -> str:
    return (
        f' eg1_amplitude={depth} eg1_sustain=1 eg1_time0=0 eg1_level0={entry} '
        f'eg1_time1=0.125 eg1_level1={target} eg1_shape1={shape} '
        f'eg1_time2=0.0625 eg1_level2=0 eg1_shape2={-shape}'
    )


_REGION = (
    '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
    'end=4095 loop_mode=loop_continuous loop_start=16 loop_end=4095 '
    'ampeg_sustain=40 ampeg_decay=0.1 ampeg_release=0.45'
)
