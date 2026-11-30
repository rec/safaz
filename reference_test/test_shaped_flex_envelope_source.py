import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from ufor.events import PerformanceEvent, Release, Trigger
from ufor.segments import Segment

from safaz.reader import read


@pytest.mark.parametrize('shape', [16, -16], ids=['positive', 'negative'])
def test_sfizz_shaped_flex_amplifier_interpolates_and_captures_release_level(
    shape: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Shaped envelope qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'shaped-flex-envelope-{shape}'
    folder.mkdir()
    rate = harness.RATE
    amplitude = 1 / 8
    soundfile.write(
        folder / 'sample.wav',
        np.full(rate, amplitude),
        rate,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text('<control> set_cc7=127\n' + _region(shape))
    # Gate before either shape has reached its target, on a render boundary.
    onset = 512
    held = 5888 if shape > 0 else 256
    release = onset + held
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n{release} f 60 0\n')
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    # The stage clock adds one single-precision sample period before observing
    # the curve. Release starts from the last envelope value already emitted.
    attack_position = _stage_position(held, 0.125)
    attack = _table(attack_position, shape)
    tail = _table(_stage_position(rate // 16, 0.0625), -shape)
    expected = np.concatenate([attack, attack[-1] * (1 - tail)])
    gain = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    np.testing.assert_allclose(
        audio[onset : onset + len(expected), 0],
        gain * expected,
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    assert 0.3 < attack[-1] < 0.95
    assert (
        np.max(
            np.abs(
                audio[onset:release, 0] - gain * _power_curve(attack_position, shape)
            )
        )
        > 20 * harness.FLOAT_ERROR
    )
    np.testing.assert_array_equal(audio[release + rate // 16 + 64 :, 0], 0)

    portable = folder / 'portable.sfz'
    portable.write_text(_region(shape))
    compiled = read(portable, flex_envelope_response='portable_sampled')
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    envelope = compiled.instrument.body.slots[0].envelope
    assert envelope is not None
    knots = np.linspace(0, 1, 128, dtype=np.float32)
    for stage, coefficient in zip(
        [*envelope.segments, *envelope.release], [shape, -shape], strict=True
    ):
        assert isinstance(stage, Segment) and stage.progress_table is not None
        base = knots if coefficient > 0 else 1 - knots
        values = (base.astype(np.float64) ** (1 + abs(coefficient))).astype(np.float32)
        np.testing.assert_array_equal(
            stage.progress_table, values if coefficient > 0 else 1 - values
        )


@pytest.mark.parametrize('shape', [16, -16], ids=['positive', 'negative'])
def test_portable_shaped_flex_amplifier_captures_at_event_time(
    shape: int, tmp_path: Path, backend: Literal['numpy', 'native']
) -> None:
    rate = harness.RATE
    amplitude = 1 / 8
    sample = tmp_path / 'sample.wav'
    soundfile.write(sample, np.full(rate, amplitude), rate, subtype='PCM_16')
    sfz = tmp_path / 'portable.sfz'
    sfz.write_text(_region(shape))
    compiled = read(sfz, flex_envelope_response='portable_sampled')
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    decoded = soundfile.read(sample, always_2d=True)[0]
    prepared = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    onset = 512
    held = 5888 if shape > 0 else 256
    release = onset + held
    events: list[PerformanceEvent] = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60),
        Release(tick=release, ordinal=1, part='main', trigger_id='note'),
    ]
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    sampler = sample_instrument.OfflineSampler(prepared, backend)
    split = release + 17
    head = sampler.advance(actions, 0, split)
    snapshot = sampler.snapshot()
    sampler = sample_instrument.OfflineSampler(prepared, backend)
    sampler.restore(type(snapshot).model_validate_json(snapshot.model_dump_json()))
    tail = sampler.advance([], split, rate)
    audio = np.concatenate((head, tail))
    soundfile.write(tmp_path / f'{backend}.wav', audio, rate, subtype='FLOAT')

    gain = amplitude * 10 ** (3 / 20)
    attack_frames, release_frames = rate // 8, rate // 16
    attack = _table(np.arange(held + 1) / attack_frames, shape)
    decay = _table(np.arange(release_frames) / release_frames, -shape)
    expected = np.zeros((rate, 2))
    expected[onset:release, 0] = gain * attack[:-1]
    expected[release : release + release_frames, 0] = gain * attack[-1] * (1 - decay)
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
        live.advance_into({'sampler': []}, [], split, rate, replay)
        np.testing.assert_array_equal(replay, rendered[split:])
        soundfile.write(tmp_path / 'native-live.wav', rendered, rate, subtype='FLOAT')


def _region(shape: int) -> str:
    return (
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        'eg1_ampeg=1 eg1_sustain=0 '
        f'eg1_time0=0.125 eg1_level0=1 eg1_shape0={shape} '
        f'eg1_time1=0.0625 eg1_level1=0 eg1_shape1={-shape}\n'
    )


def _stage_position(frames: int, duration: float) -> np.ndarray:
    steps = np.full(frames, 1 / harness.RATE, dtype=np.float32)
    return np.cumsum(steps, dtype=np.float32) * np.float32(1 / duration)


def _table(position: np.ndarray, shape: int) -> np.ndarray:
    knots = np.linspace(0, 1, 128, dtype=np.float32)
    return np.interp(position, knots, _power_curve(knots, shape))


def _power_curve(position: np.ndarray, shape: int) -> np.ndarray:
    return position ** (1 + shape) if shape > 0 else 1 - (1 - position) ** (1 - shape)
