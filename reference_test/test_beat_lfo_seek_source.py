import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Literal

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
from enge.synth import EngineError
from filter_oracle import FilterSpec, apply_filters
from ufor.control import TempoMap, TempoPoint
from ufor.events import Trigger

from safaz.exporter import write
from safaz.reader import read

ONSET, PLAY, SEEK_PLAYING, STOP, SEEK_STOPPED, RESUME = (
    256,
    8192,
    16384,
    24576,
    32768,
    40960,
)


@pytest.mark.parametrize('destination', ['volume', 'pan'])
def test_sfizz_fixed_beat_lfo_seeks_leave_the_stopped_fallback_phase_intact(
    destination: Literal['volume', 'pan'],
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
        folder / 'source.wav', np.full(rate, amplitude), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 loop_mode=loop_continuous '
        'loop_start=0 loop_end=1023 amp_veltrack=0 pitch_keytrack=0 '
        'lfo1_freq=3 lfo1_beats=2 lfo1_wave=0 '
        + ('pan=-100 lfo1_volume=6\n' if destination == 'volume' else 'lfo1_pan=50\n')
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
    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    triangle = _seek_triangle(frames)
    if destination == 'volume':
        expected = np.column_stack((10 ** (6 * triangle / 20), np.zeros(len(frames))))
        np.testing.assert_allclose(
            audio[frames, 1], 0, rtol=0, atol=harness.FLOAT_ERROR
        )
    else:
        angle = np.pi * (1 + triangle / 2) / 4
        expected = np.column_stack((np.cos(angle), np.sin(angle)))
    np.testing.assert_allclose(
        audio[frames], expected * level, rtol=0, atol=harness.PCM_ERROR
    )
    assert (
        abs(audio[SEEK_PLAYING, 0] - audio[SEEK_PLAYING - 1, 0])
        > 20 * harness.PCM_ERROR
    )
    assert abs(audio[SEEK_STOPPED, 0] - audio[SEEK_STOPPED - 1, 0]) < harness.PCM_ERROR
    assert abs(audio[RESUME, 0] - audio[RESUME - 1, 0]) > 20 * harness.PCM_ERROR


def test_offline_fixed_beat_lfo_shares_seeks_across_pitch_volume_and_pan(
    reference_output: Path,
) -> None:
    folder = reference_output / 'portable-beat-lfo-seeks'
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
    sfz.write_text(
        '<region> sample=stereo.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        'lfo1_freq=3 lfo1_beats=2 lfo1_wave=0 lfo1_pitch=75 lfo1_volume=6 lfo1_pan=50\n'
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
    assert 'lfo1_pan=50' in exported.contents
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
    triangle = _seek_triangle(np.arange(ONSET, end))
    step = 2 ** (75 * triangle / 1200)
    position = np.r_[0, np.cumsum(step[:-1])]
    center_gain = 10 ** (6 / 20) / 2
    gain = center_gain * 10 ** (6 * triangle / 20)
    angle = np.pi * (1 + triangle / 2) / 4
    balance = np.sqrt(2) * np.column_stack((np.cos(angle), np.sin(angle)))
    expected = (
        np.column_stack(
            [
                gain * np.interp(position, np.arange(len(decoded)), decoded[:, c])
                for c in (0, 1)
            ]
        )
        * balance
    )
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


def test_fixed_beat_lfo_routes_to_both_filters(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    if not (probe := request.config.getoption('--sfizz-pressure-probe')):
        pytest.skip(
            'Beat LFO filter qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / 'beat-lfo-filters'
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
    timing = 'lfo1_freq=3 lfo1_beats=2 lfo1_wave=0\n'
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

    onset = Trigger(tick=ONSET, ordinal=0, part='main', trigger_id='note', key=60)
    actions = prepare_trace(document.body, [onset], seed=0).actions
    decoded, _ = soundfile.read(sample, always_2d=True)
    prepared = prepare(document, {document.assets[0].name: decoded})
    end = RESUME + 8192
    signal = _seek_triangle(np.arange(ONSET, end))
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

    # A zero stopped rate and a quarter-turn phase hold the two filter targets
    # at the positive triangle peak. This avoids pinned coefficient smoothing.
    held = folder / 'held.sfz'
    held.write_text(region + filters + 'lfo1_beats=2 lfo1_wave=0 lfo1_phase=0.25\n')
    static = folder / 'static.sfz'
    static.write_text(
        region + f'cutoff={1200 * np.sqrt(2)} cutoff2=2000 resonance=3 resonance2=6\n'
    )
    events = folder / 'held.txt'
    events.write_text(f'0 S 0 0\n{ONSET} n 60 127\n')
    rendered = []
    for path in (held, static):
        raw = path.with_suffix('.f32')
        subprocess.run(
            [probe, str(path), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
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
    rate = harness.RATE
    playing = ((frames >= PLAY) & (frames < STOP)) | (frames >= RESUME)
    stopped_frames = (
        np.minimum(frames, PLAY) - ONSET + np.clip(frames - STOP, 0, RESUME - STOP)
    )
    # Host seeks go to absolute quarter-note positions in 4/4.
    beat = np.select(
        [frames < SEEK_PLAYING, frames < RESUME],
        [0.125 + 2 * (frames - PLAY) / rate, 6.75 + 2 * (frames - SEEK_PLAYING) / rate],
        9.5 + 2 * (frames - RESUME) / rate,
    )
    phase = np.where(playing, beat / 2, 3 * stopped_frames / rate)
    return 1 - 4 * np.abs((phase + 0.25) % 1 - 0.5)
