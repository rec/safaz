import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    SamplerSnapshot,
    prepare,
    prepare_trace,
)
from enge.synth import EngineError
from filter_oracle import FilterSpec, apply_filters
from ufor.control import TempoMap, TempoPoint
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read

ONSET, PLAY, SEEK_PLAYING, STOP, SEEK_STOPPED, RESUME = (
    256,
    8192,
    16384,
    24576,
    32768,
    40960,
)


@pytest.mark.parametrize(
    'destination',
    [
        'volume',
        'pan',
        'pulse',
        'position',
        'amplitude',
        'amplitude-pulse',
        'amplitude-ramp',
        'amplitude-saw',
        'volume-parabolic',
    ],
)
def test_sfizz_fixed_beat_lfo_seeks_leave_the_stopped_fallback_phase_intact(
    destination: Literal[
        'volume',
        'pan',
        'pulse',
        'position',
        'amplitude',
        'amplitude-pulse',
        'amplitude-ramp',
        'amplitude-saw',
        'volume-parabolic',
    ],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Beat LFO seek qualification requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'beat-lfo-seeks-{destination}'
    folder.mkdir()
    rate = harness.RATE
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full((rate, 2 if destination == 'position' else 1), amplitude),
        rate,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 loop_mode=loop_continuous '
        'loop_start=0 loop_end=1023 amp_veltrack=0 pitch_keytrack=0 '
        'lfo1_freq=3 lfo1_beats=2 '
        + {
            'volume': 'lfo1_wave=0 pan=-100 lfo1_volume=6\n',
            'pan': 'lfo1_wave=0 lfo1_pan=50\n',
            'position': 'lfo1_wave=0 lfo1_position=50\n',
            'pulse': 'lfo1_wave=3 pan=-100 lfo1_volume=6\n',
            'amplitude': 'lfo1_wave=0 pan=-100 lfo1_amplitude=50\n',
            'amplitude-pulse': 'lfo1_wave=3 pan=-100 lfo1_amplitude=50\n',
            'amplitude-ramp': 'lfo1_wave=6 pan=-100 lfo1_amplitude=50\n',
            'amplitude-saw': 'lfo1_wave=7 pan=-100 lfo1_amplitude=50\n',
            'volume-parabolic': 'lfo1_wave=1 pan=-100 lfo1_volume=6\n',
        }[destination]
    )
    # Every transport event is at the first frame of a probe render block.
    events = folder / 'events.txt'
    events.write_text(
        '0 T 120 0\n0 B 0 0.125\n0 S 0 0\n'
        f'{ONSET} n 60 127\n{PLAY} S 1 0\n{SEEK_PLAYING} B 1 2.75\n'
        f'{STOP} S 0 0\n{SEEK_STOPPED} B 2 1.5\n{RESUME} S 1 0\n'
    )
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    frames = np.arange(ONSET + 256, RESUME + 8192)
    compensation = (
        10 ** (6 / 20) / 2**0.5 if destination == 'position' else 10 ** (3 / 20)
    )
    level = amplitude * compensation * harness.MASTER_GAIN
    compare = np.ones(len(frames), dtype=bool)
    if destination in ('volume', 'volume-parabolic', 'pulse') or destination.startswith(
        'amplitude'
    ):
        wave = {'amplitude-ramp': 6, 'amplitude-saw': 7, 'volume-parabolic': 1}.get(
            destination, 0
        )
        shape = _seek_wave(frames, wave)
        if wave in (6, 7):
            # The pinned float accumulator can send a wrap a frame later.
            # Verify the wrap positions separately and compare both slopes.
            wraps = np.flatnonzero(np.abs(np.diff(shape)) > 1.8)
            actual_wraps = np.flatnonzero(
                np.abs(np.diff(audio[frames, 0])) > 0.9 * level
            )
            np.testing.assert_allclose(actual_wraps, wraps, rtol=0, atol=2)
            for wrap in wraps:
                compare[max(0, wrap - 1) : wrap + 3] = False
        if destination in ('pulse', 'amplitude-pulse'):
            pulse = _seek_pulse(frames)
            threshold = (
                0.25 if destination == 'amplitude-pulse' else (1 + 10 ** (6 / 20)) / 2
            )
            audible = audio[frames, 0] > level * threshold
            assert audible[0] == pulse[0]
            # The pinned float accumulator can move a discontinuity by up to
            # two frames in this schedule. Verify both the levels and edges.
            np.testing.assert_allclose(
                np.flatnonzero(np.diff(audible)),
                np.flatnonzero(np.diff(pulse)),
                rtol=0,
                atol=2,
            )
            shape = audible.astype(float)
        gain = (
            0.5 * shape
            if destination.startswith('amplitude')
            else 10 ** (6 * shape / 20)
        )
        expected = np.column_stack((gain, np.zeros(len(frames))))
        np.testing.assert_allclose(
            audio[frames, 1], 0, rtol=0, atol=harness.FLOAT_ERROR
        )
    else:
        angle = np.pi * (1 + _seek_triangle(frames) / 2) / 4
        expected = np.column_stack((np.cos(angle), np.sin(angle)))
    np.testing.assert_allclose(
        audio[frames[compare]],
        expected[compare] * level,
        rtol=0,
        atol=harness.PCM_ERROR,
    )
    if destination not in ('pulse', 'amplitude-pulse'):
        assert (
            abs(audio[SEEK_PLAYING, 0] - audio[SEEK_PLAYING - 1, 0])
            > 20 * harness.PCM_ERROR
        )
    assert abs(audio[SEEK_STOPPED, 0] - audio[SEEK_STOPPED - 1, 0]) < harness.PCM_ERROR
    if destination not in ('pulse', 'amplitude-pulse'):
        assert abs(audio[RESUME, 0] - audio[RESUME - 1, 0]) > 20 * harness.PCM_ERROR
    if destination.startswith('amplitude') or destination == 'volume-parabolic':
        imported = read(
            sfz,
            amplitude_lfo_response='sfizz_waveforms',
            lfo_beat_response='portable_transport',
            midi_binding=SfzMidiBindingRequest(
                instrument=ScoreReference(path='instrument.toml'),
                part='main',
                repeated_key_release='oldest',
            ),
        )
        assert imported.complete and imported.instrument, imported.unimplemented
        exported = write(
            imported.instrument,
            midi_binding=imported.binding,
            lfo_beat_response='portable_transport',
        )
        assert exported.complete, exported.unimplemented
        roundtrip = folder / 'roundtrip.sfz'
        roundtrip.write_text(exported.contents)
        roundtrip_raw = folder / 'roundtrip.f32'
        subprocess.run(
            [probe, str(roundtrip), str(events), str(roundtrip_raw)],
            check=True,
            timeout=120,
        )
        np.testing.assert_array_equal(
            np.fromfile(roundtrip_raw, dtype=np.float32), audio.ravel()
        )


@pytest.mark.parametrize(
    ('wave', 'target'),
    [(w, t) for w in (0, 1, 3) for t in ('pan', 'position', 'width', 'amplitude')]
    + [(6, 'amplitude'), (7, 'amplitude')],
)
def test_fixed_beat_lfo_shares_seeks_across_pitch_volume_and_spatial_stages(
    reference_output: Path,
    wave: int,
    target: str,
) -> None:
    folder = reference_output / f'portable-beat-lfo-seeks-{target}-{wave}'
    folder.mkdir()
    rate = harness.RATE
    sample = folder / 'stereo.wav'
    # The constant left channel observes gain. The ramp on the right also
    # observes how tuning changes the source frame on each output sample.
    source = np.column_stack(
        (np.full(2 * rate, 1 / 32), 1 / 16 + np.arange(2 * rate) / (8 * rate))
    )
    soundfile.write(sample, source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    base = 'width=0 ' if target == 'width' else ''
    sfz.write_text(
        '<region> sample=stereo.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        f'{base}lfo1_freq=3 lfo1_beats=2 lfo1_wave={wave} '
        f'lfo1_pitch=75 lfo1_volume=6 lfo1_{target}=50\n'
    )
    compiled = read(
        sfz,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
        pan_lfo_response='sfizz_waveforms',
        lfo_beat_response='portable_transport',
    )
    assert compiled.complete and compiled.instrument, compiled.unimplemented
    document = compiled.instrument
    exported = write(document, lfo_beat_response='portable_transport')
    assert exported.complete, exported.unimplemented
    assert 'lfo1_beats=2' in exported.contents
    assert f'lfo1_{target}=50' in exported.contents
    onset = Trigger(
        tick=ONSET, ordinal=0, part='main', trigger_id='note', key=60, velocity=1
    )
    actions = prepare_trace(document.body, [onset], seed=0).actions
    decoded, _ = soundfile.read(sample, always_2d=True)
    prepared = prepare(document, {document.assets[0].name: decoded})
    tempo = _seek_tempo()
    wrong_tempo = TempoMap(
        points=[
            *tempo.points[:-1],
            TempoPoint(at_seconds=Fraction(RESUME, rate), beat=10, bpm=120),
        ]
    )
    with pytest.raises(EngineError, match='tempo map'):
        OfflineSampler(prepared)

    end = RESUME + 8192
    frames = np.arange(ONSET, end)
    shape = _seek_wave(frames, wave)
    step = 2 ** (75 * shape / 1200)
    position = np.r_[0, np.cumsum(step[:-1])]
    center_gain = 10 ** (6 / 20) / 2
    gain = center_gain * 10 ** (6 * shape / 20)
    angle = np.pi * (1 + shape / 2) / 4
    expected = np.column_stack(
        [
            gain * np.interp(position, np.arange(len(decoded)), decoded[:, c])
            for c in (0, 1)
        ]
    )
    if target == 'width':
        expected = (
            expected * np.sin(angle)[:, None]
            + expected[:, ::-1] * np.cos(angle)[:, None]
        )
    elif target == 'amplitude':
        expected *= (0.5 * shape)[:, None]
    else:
        expected *= np.sqrt(2) * np.column_stack((np.cos(angle), np.sin(angle)))
    split = SEEK_STOPPED + 173
    boundary = RESUME - 41
    for backend in ('numpy', 'native'):
        sampler = OfflineSampler(prepared, backend, tempo_map=tempo)
        head = sampler.advance(actions, 0, split)
        saved = SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        tail = sampler.advance([], split, end)
        with pytest.raises(
            EngineError, match='Sampler snapshot tempo map does not match'
        ):
            OfflineSampler(prepared, backend, tempo_map=wrong_tempo).restore(saved)
        sampler.restore(saved)
        replay = np.concatenate(
            (sampler.advance([], split, boundary), sampler.advance([], boundary, end))
        )
        np.testing.assert_allclose(replay, tail, rtol=0, atol=harness.FLOAT_ERROR)
        audio = np.concatenate((head, replay))
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            audio[ONSET:], expected, rtol=0, atol=harness.FLOAT_ERROR
        )

    live = NativeLiveEngine(
        {'sampler': PersistentSampler(prepared, voices=1, tempo_map=tempo)}, end
    )
    rendered = np.empty((end, 2))
    live.advance_into({'sampler': actions}, [], 0, split, rendered[:split])
    saved = live.snapshot()
    live.advance_into({'sampler': []}, [], split, end, rendered[split:])
    np.testing.assert_allclose(
        rendered[ONSET:], expected, rtol=0, atol=harness.FLOAT_ERROR
    )
    live.restore(saved)
    replay = np.empty_like(rendered[split:])
    offset = boundary - split
    live.advance_into({'sampler': []}, [], split, boundary, replay[:offset])
    live.advance_into({'sampler': []}, [], boundary, end, replay[offset:])
    np.testing.assert_array_equal(replay, rendered[split:])
    soundfile.write(folder / 'native-live.wav', rendered, rate, subtype='FLOAT')


@pytest.mark.parametrize('wave', [0, 1, 3], ids=['triangle', 'parabolic', 'pulse'])
def test_fixed_beat_lfo_routes_to_both_filters(
    wave: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    if not (probe := request.config.getoption('--sfizz-pressure-probe')):
        pytest.skip(
            'Beat LFO filter qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / f'beat-lfo-filters-{wave}'
    folder.mkdir()
    rate = harness.RATE
    sample = folder / 'tone.wav'
    source = 0.125 * np.sin(2 * np.pi * 1500 * np.arange(2 * rate) / rate)
    soundfile.write(sample, source, rate, subtype='PCM_16')
    region = (
        '<region> sample=tone.wav key=60 amp_veltrack=0 pitch_keytrack=0 pan=-100 '
        'fil_type=hpf_2p fil2_type=lpf_2p '
    )
    filters = (
        'cutoff=1200 cutoff2=4000 lfo1_cutoff=600 lfo1_cutoff2=-1200 '
        'lfo1_resonance=3 lfo1_resonance2=6 '
    )
    timing = f'lfo1_freq=3 lfo1_beats=2 lfo1_wave={wave}\n'
    sfz = folder / 'dynamic.sfz'
    sfz.write_text(region + filters + timing)
    compiled = read(
        sfz,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        lfo_beat_response='portable_transport',
    )
    assert compiled.complete and compiled.instrument, compiled.unimplemented
    document = compiled.instrument
    exported = write(document, lfo_beat_response='portable_transport')
    assert exported.complete, exported.unimplemented
    sfz.write_text(exported.contents)
    restored = read(
        sfz,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        lfo_beat_response='portable_transport',
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == document.body

    _check_held_filters(probe, folder, region, filters, wave)

    onset = Trigger(tick=ONSET, ordinal=0, part='main', trigger_id='note', key=60)
    actions = prepare_trace(document.body, [onset], seed=0).actions
    decoded, _ = soundfile.read(sample, always_2d=True)
    prepared = prepare(document, {document.assets[0].name: decoded})
    end = RESUME + 8192
    frames = np.arange(ONSET, end)
    signal = _seek_wave(frames, wave)
    expected = apply_filters(
        decoded[: end - ONSET],
        [FilterSpec(response='hpf_2p'), FilterSpec(response='lpf_2p')],
        [1200 * np.exp2(signal / 2), 4000 * np.exp2(-signal)],
        rate,
        q_trajectories=[10 ** (3 * signal / 20), 10 ** (6 * signal / 20)],
    )[:, 0] * 10 ** (3 / 20)
    for backend in ('numpy', 'native'):
        sampler = OfflineSampler(prepared, backend, tempo_map=_seek_tempo())
        audio = sampler.advance(actions, 0, end)
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            audio[ONSET:, 0], expected, rtol=0, atol=harness.FLOAT_ERROR
        )
        np.testing.assert_allclose(audio[:, 1], 0, rtol=0, atol=harness.FLOAT_ERROR)

    native_live = NativeLiveEngine(
        {'sampler': PersistentSampler(prepared, voices=1, tempo_map=_seek_tempo())}, end
    )
    audio = np.empty((end, 2))
    native_live.advance_into({'sampler': actions}, [], 0, end, audio)
    soundfile.write(folder / 'native-live.wav', audio, rate, subtype='FLOAT')
    np.testing.assert_allclose(
        audio[ONSET:, 0], expected, rtol=0, atol=harness.FLOAT_ERROR
    )
    np.testing.assert_allclose(audio[:, 1], 0, rtol=0, atol=harness.FLOAT_ERROR)


def _check_held_filters(
    probe: str, folder: Path, region: str, filters: str, wave: int
) -> None:
    # Hold both targets at the maximum so pinned coefficient smoothing settles.
    phase = '0.25' if wave in (0, 1) else '0'
    _check_pinned_held(
        probe,
        folder,
        region + filters + f'lfo1_beats=2 lfo1_wave={wave} lfo1_phase={phase}\n',
        region + f'cutoff={1200 * np.sqrt(2)} cutoff2=2000 resonance=3 resonance2=6\n',
    )


@pytest.mark.parametrize('wave', [0, 1, 3], ids=['triangle', 'parabolic', 'pulse'])
def test_sfizz_held_beat_lfo_modulates_eq_frequency_gain_and_bandwidth(
    wave: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    if not (probe := request.config.getoption('--sfizz-pressure-probe')):
        pytest.skip('Beat LFO EQ qualification requires the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'beat-lfo-eq-{wave}'
    folder.mkdir()
    rate = harness.RATE
    source = 0.05 * np.sin(2 * np.pi * 2300 * np.arange(rate) / rate)
    soundfile.write(folder / 'tone.wav', source, rate, subtype='PCM_16')
    region = '<region> sample=tone.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
    phase = '0.25' if wave in (0, 1) else '0'
    _check_pinned_held(
        probe,
        folder,
        region + 'eq1_freq=2500 eq1_gain=3 eq1_bw=1.5 '
        f'lfo1_beats=2 lfo1_wave={wave} lfo1_phase={phase} '
        'lfo1_eq1freq=900 lfo1_eq1gain=12 lfo1_eq1bw=0.75\n',
        region + 'eq1_freq=3400 eq1_gain=15 eq1_bw=2.25\n',
    )


def _check_pinned_held(probe: str, folder: Path, dynamic: str, static: str) -> None:
    held = folder / 'held.sfz'
    held.write_text(dynamic)
    baseline = folder / 'static.sfz'
    baseline.write_text(static)
    events = folder / 'held.txt'
    events.write_text(f'0 S 0 0\n{ONSET} n 60 127\n')
    rendered = []
    for path in (held, baseline):
        raw = path.with_suffix('.f32')
        subprocess.run(
            [probe, str(path), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
        rendered.append(audio[2048:8192])
    assert np.max(np.abs(rendered[1])) > 0.005
    np.testing.assert_allclose(rendered[0], rendered[1], rtol=0, atol=harness.PCM_ERROR)


def _seek_tempo() -> TempoMap:
    rate = harness.RATE
    return TempoMap(
        points=[
            TempoPoint(at_seconds=0, beat=Fraction(1, 8), bpm=120, running=False),
            TempoPoint(at_seconds=Fraction(PLAY, rate), beat=Fraction(1, 8), bpm=120),
            TempoPoint(
                at_seconds=Fraction(SEEK_PLAYING, rate), beat=Fraction(27, 4), bpm=120
            ),
            TempoPoint(
                at_seconds=Fraction(STOP, rate),
                beat=Fraction(27, 4) + Fraction(2 * (STOP - SEEK_PLAYING), rate),
                bpm=120,
                running=False,
            ),
            TempoPoint(
                at_seconds=Fraction(SEEK_STOPPED, rate),
                beat=Fraction(19, 2),
                bpm=120,
                running=False,
            ),
            TempoPoint(
                at_seconds=Fraction(RESUME, rate), beat=Fraction(19, 2), bpm=120
            ),
        ]
    )


def _seek_triangle(frames: np.ndarray) -> np.ndarray:
    phase = _seek_phase_numerator(frames) / harness.RATE
    return 1 - 4 * np.abs((phase + 0.25) % 1 - 0.5)


def _seek_pulse(frames: np.ndarray) -> np.ndarray:
    return _seek_phase_numerator(frames) % harness.RATE < harness.RATE // 2


def _seek_wave(frames: np.ndarray, wave: int) -> np.ndarray:
    if wave == 0:
        return _seek_triangle(frames)
    if wave == 3:
        return _seek_pulse(frames).astype(float)
    phase = (_seek_phase_numerator(frames) % harness.RATE) / harness.RATE
    if wave == 1:
        centered = 2 * phase - 1
        return -4 * centered * (1 - np.abs(centered))
    ramp = 2 * phase - 1
    return ramp if wave == 6 else -ramp


def _seek_phase_numerator(frames: np.ndarray) -> np.ndarray:
    rate = harness.RATE
    playing = ((frames >= PLAY) & (frames < STOP)) | (frames >= RESUME)
    stopped_frames = (
        np.minimum(frames, PLAY) - ONSET + np.clip(frames - STOP, 0, RESUME - STOP)
    )
    # Period two beats at 120 BPM gives one phase cycle per second.
    phase = np.select(
        [frames < SEEK_PLAYING, frames < RESUME],
        [rate // 16 + frames - PLAY, 27 * rate // 8 + frames - SEEK_PLAYING],
        19 * rate // 4 + frames - RESUME,
    )
    return np.where(playing, phase, 3 * stopped_frames)
