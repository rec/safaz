from fractions import Fraction
from pathlib import Path
from typing import Literal

import harness
import mido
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
from ufor.control import TempoMap, TempoPoint
from ufor.events import ControlChange, Release, Trigger
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzCompileResult, SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('gain_db', [-12, 0, 9])
@pytest.mark.parametrize('response_type', ['peak', 'lshelf', 'hshelf'])
@pytest.mark.parametrize(
    ('velocity', 'modulator'),
    [(127, 'static'), (64, 'static'), (64, 'cc'), (64, 'lfo')],
)
def test_eq_matches_pinned_reference_at_center_and_both_sides(
    gain_db: int,
    response_type: str,
    velocity: int,
    modulator: Literal['static', 'cc', 'lfo'],
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    case = harness.Case(
        name='unity', notes=[harness.Note(tick=11, velocity=velocity)], end_tick=6000
    )
    folder = output / f'eq-{response_type}-{gain_db}-{velocity}-{modulator}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    settings = f'eq1_freq=2500 eq1_bw=1.5 eq1_gain={gain_db} eq1_type={response_type}'
    effective_center, effective_gain = 2500.0, float(gain_db)
    effective_width = 1.5
    if velocity == 64:
        settings += ' eq1_veltofreq=1800 eq1_veltogain=-6 amp_veltrack=0'
        effective_center += 1800 * velocity / 127
        effective_gain -= 6 * velocity / 127
    if modulator == 'cc':
        settings += (
            ' eq1_freq_oncc1=900 eq1_gain_oncc1=15 eq1_bw_oncc1=0.75'
            ' eq1_bw_curvecc1=2 eq1_freq_smoothcc1=8 eq1_gain_smoothcc1=8'
            ' eq1_bw_smoothcc1=8\n<control> set_cc1=63'
        )
        effective_center += 900 * 63 / 127
        effective_gain += 15 * 63 / 127
        effective_width += 0.75 * 64 / 127
    if modulator == 'lfo':
        settings += (
            ' lfo1_freq=0 lfo1_phase=0.25 lfo1_eq1freq=900'
            ' lfo1_eq1gain=15 lfo1_eq1bw=0.75'
        )
        effective_center += 900
        effective_gain += 15
        effective_width += 0.75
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
        eq_cc_response='portable_ramp' if modulator == 'cc' else 'diagnose',
        eq_lfo_response='sfizz_waveforms' if modulator == 'lfo' else 'diagnose',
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
    if modulator == 'cc':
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
        if modulator == 'cc':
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


@pytest.mark.parametrize(
    'wave', [None, 0, 1, 3], ids=['elapsed', 'triangle', 'parabolic', 'pulse']
)
def test_moving_numbered_eq_lfo_tracks_reference_and_restores(
    reference_paths: tuple[Path, Path, Path, Path],
    wave: int | None,
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=2500)
    folder = output / (
        'eq-lfo-moving' if wave is None else f'eq-lfo-moving-transport-{wave}'
    )
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        sfz.read_text().replace('loop_mode=one_shot', 'loop_mode=loop_continuous')
        + '\nloop_start=0 loop_end=959 eq1_freq=2500 eq1_bw=1.5 '
        f'lfo1_freq=2 lfo1_wave={wave or 0} lfo1_eq1freq=900 '
        'lfo1_eq1gain=12 lfo1_eq1bw=0.75\n'
    )
    sample = folder / 'a.wav'
    source = 0.05 * np.sin(2 * np.pi * 2300 * np.arange(rate) / rate)
    soundfile.write(
        sample, np.column_stack([source, np.zeros(rate)]), rate, subtype='PCM_16'
    )
    decoded = soundfile.read(sample, always_2d=True)[0]
    onset = note.tick * 25
    tempo_map = None
    if wave is not None:
        # A beat at 120 BPM is the same period as the pinned 2 Hz source.
        tempo_map = TempoMap(
            points=[
                TempoPoint(at_seconds=0, beat=0, bpm=120, running=False),
                TempoPoint(at_seconds=Fraction(onset, rate), beat=0, bpm=120),
            ]
        )
        portable = folder / 'transport.sfz'
        portable.write_text(sfz.read_text() + 'lfo1_beats=1\n')
    else:
        portable = sfz
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    compiled = read(
        portable,
        eq_response='sfizz_rbj',
        eq_lfo_response='sfizz_waveforms',
        lfo_beat_response='portable_transport' if wave is not None else 'diagnose',
        midi_binding=binding,
    )
    assert compiled.complete and compiled.instrument is not None
    document = compiled.instrument
    prepared = prepare(document, {document.assets[0].name: decoded})
    events = [
        Trigger(
            tick=onset,
            ordinal=0,
            part='main',
            trigger_id='note',
            key=note.key,
            pitch_hz=440 * 2 ** ((note.key - 69) / 12),
        )
    ]
    actions = prepare_trace(document.body, events, seed=0).actions

    def rms(audio: np.ndarray) -> np.ndarray:
        windows = audio[onset + 2048 : onset + 43_008, 0].reshape(-1, 1024)
        return np.sqrt(np.mean(windows**2, axis=1))

    reference = rms(harness.render_reference(executable, folder, 256))
    assert max(reference) > (2 if wave == 3 else 3) * min(reference)
    settled = np.ones(len(reference), dtype=bool)
    elapsed = None
    elapsed_actions = []
    if wave == 3:
        # The pinned EQ interpolates coefficients across an audio block at a pulse edge.
        half_period = rate // 4
        starts = (2048 + np.arange(len(reference)) * 1024) % half_period
        settled = (starts >= 256) & (starts + 1024 <= half_period - 256)
        elapsed_source = read(
            sfz,
            eq_response='sfizz_rbj',
            eq_lfo_response='sfizz_waveforms',
            midi_binding=binding,
        )
        assert elapsed_source.complete and elapsed_source.instrument is not None
        elapsed_score = elapsed_source.instrument
        elapsed = prepare(elapsed_score, {elapsed_score.assets[0].name: decoded})
        elapsed_actions = prepare_trace(elapsed_score.body, events, seed=0).actions
    for backend in ('numpy', 'native'):
        rendered = OfflineSampler(prepared, backend, tempo_map=tempo_map).advance(
            actions, 0, rate
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rms(rendered * harness.MASTER_GAIN)[settled],
            reference[settled],
            rtol=0.03,
            atol=0.0003,
        )
        if elapsed is not None:
            np.testing.assert_array_equal(
                rendered,
                OfflineSampler(elapsed, backend).advance(elapsed_actions, 0, rate),
            )
        split = 17_321
        sampler = OfflineSampler(prepared, backend, tempo_map=tempo_map)
        first = sampler.advance(actions, 0, split)
        snapshot = SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        second = sampler.advance([], split, rate)
        restored = OfflineSampler(prepared, backend, tempo_map=tempo_map)
        restored.restore(snapshot)
        np.testing.assert_array_equal(restored.advance([], split, rate), second)
        np.testing.assert_allclose(
            np.concatenate([first, second]), rendered, rtol=0, atol=1e-12
        )
        if backend == 'native' and tempo_map is not None:
            live = NativeLiveEngine(
                {'sampler': PersistentSampler(prepared, voices=1, tempo_map=tempo_map)},
                rate,
            )
            audio = np.empty_like(rendered)
            live.advance_into({'sampler': actions}, [], 0, split, audio[:split])
            saved = live.snapshot()
            live.advance_into({'sampler': []}, [], split, rate, audio[split:])
            soundfile.write(folder / 'native-live.wav', audio, rate, subtype='FLOAT')
            np.testing.assert_allclose(
                audio, rendered, rtol=0, atol=harness.FLOAT_ERROR
            )
            np.testing.assert_allclose(
                rms(audio * harness.MASTER_GAIN)[settled],
                reference[settled],
                rtol=0.03,
                atol=0.0003,
            )
            live.restore(saved)
            replay = np.empty_like(audio[split:])
            live.advance_into({'sampler': []}, [], split, split + 773, replay[:773])
            live.advance_into({'sampler': []}, [], split + 773, rate, replay[773:])
            np.testing.assert_array_equal(replay, audio[split:])


@pytest.mark.parametrize('gate', [240, 960], ids=['before-sustain', 'held'])
@pytest.mark.parametrize(
    'destinations',
    [
        'eq',
        'eq-depth',
        'eq-shaped',
        'filter-depth',
        'filter-pitch-volume',
        'zero-amplitude',
        'ampeg',
        'ampeg-instant',
        'ampeg-choke',
        'ampeg-time-choke',
        'time-match',
        'time-fade',
    ],
)
def test_flexible_envelope_releases_from_current_level(
    gate: int,
    destinations: Literal[
        'eq',
        'eq-depth',
        'eq-shaped',
        'filter-depth',
        'filter-pitch-volume',
        'zero-amplitude',
        'ampeg',
        'ampeg-instant',
        'ampeg-choke',
        'ampeg-time-choke',
        'time-match',
        'time-fade',
    ],
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=2500)
    folder = output / f'flex-envelope-{destinations}-{gate}'
    harness.create_inputs(case, folder)
    performance = folder / 'performance.mid'
    midi = mido.MidiFile(performance)
    track = midi.tracks[0]
    note_off = next(i for i, m in enumerate(track) if m.type == 'note_off')
    ampeg = destinations.startswith('ampeg')
    live_depth = destinations.endswith('-depth')
    shaped = destinations == 'eq-shaped'
    portable_fade = destinations == 'time-fade'
    choke = destinations in (
        'ampeg-choke',
        'ampeg-time-choke',
        'time-match',
        'time-fade',
    )
    pedal = ampeg and not choke and gate == 960
    note_gate = gate // 2 if pedal else gate
    track[note_off].time = note_gate
    depth_steps = ((gate - 120, 110), (gate + 48, 32)) if live_depth else ()
    if live_depth:
        (before, before_value), (after, after_value) = depth_steps
        track.insert(
            note_off,
            mido.Message('control_change', control=23, value=before_value, time=before),
        )
        track[note_off + 1].time = gate - before
        track.insert(
            note_off + 2,
            mido.Message(
                'control_change', control=23, value=after_value, time=after - gate
            ),
        )
        track[note_off + 3].time -= after - gate
    if choke:
        track[note_off] = mido.Message('note_on', note=61, velocity=127, time=gate)
    if pedal:
        track.insert(
            note_off + 1,
            mido.Message('control_change', control=64, value=0, time=gate - note_gate),
        )
        track.insert(1, mido.Message('control_change', control=64, value=127))
    midi.save(performance)
    sfz = folder / 'instrument.sfz'
    mapping = {
        'eq': 'eq1_freq=2300 eq1_bw=1 eg1_eq1freq=300 eg1_eq1bw=0.5 eg1_eq1gain=12',
        'eq-depth': (
            'eq1_freq=2300 eq1_bw=1 eg1_eq1freq=300 eg1_eq1bw=0.5 eg1_eq1gain=8 '
            'eg1_eq1freq_oncc23=-500 eg1_eq1bw_oncc23=-0.75 eg1_eq1gain_oncc23=8'
        ),
        'filter-depth': (
            'cutoff=3000 cutoff2=4300 resonance=6 resonance2=3 '
            'eg1_cutoff=-500 eg1_cutoff_oncc23=1250 '
            'eg1_cutoff2=-300 eg1_cutoff2_oncc23=700 '
            'eg1_resonance=3 eg1_resonance_oncc23=10 eg1_resonance2_oncc23=6'
        ),
        'filter-pitch-volume': (
            'cutoff=1200 cutoff2=4600 eg1_cutoff=700 eg1_cutoff2=-400 '
            'eg1_resonance=3 eg1_resonance2=8 eg1_pitch=120 eg1_volume=18 '
            'eg1_amplitude=80'
        ),
        'zero-amplitude': 'eg1_amplitude=0',
        'ampeg': 'eg1_ampeg=on eg1_pitch=100 ampeg_attack=4',
        'ampeg-instant': (
            'eg1_ampeg=1 eg1_sustain=0 eg1_time0=0 eg1_time1=0.08 eg1_level1=0 '
            'eg1_time2=0 ampeg_attack=4'
        ),
        'ampeg-choke': (
            'eg1_ampeg=1 eg1_pitch=100 off_by=7 '
            f'off_mode={"fast" if gate == 240 else "normal"}'
            '\n<region> sample=b.wav key=61 group=7 loop_mode=no_loop'
        ),
        'ampeg-time-choke': (
            'eg1_ampeg=1 eg1_pitch=100 off_by=7 off_time=0.5'
            '\n<region> sample=b.wav key=61 group=7 loop_mode=no_loop'
        ),
        'time-match': (
            (
                'ampeg_release=0.08 off_by=7 off_time=0.08'
                if gate == 240
                else 'ampeg_release=0.002 off_by=7 off_time=0.004'
            )
            + '\n<region> sample=b.wav key=61 group=7 loop_mode=no_loop'
        ),
        'time-fade': (
            'off_by=7 off_time=0.08'
            '\n<region> sample=b.wav key=61 group=7 loop_mode=no_loop'
        ),
    }['eq' if shaped else destinations]
    stages = (
        'eg1_time0=0.08 eg1_level0=1 eg1_time1=0.2 eg1_level1=0.65 '
        'eg1_sustain=1 eg1_time2=0.08 eg1_level2=0 '
    )
    if shaped:
        stages += 'eg1_shape0=2 eg1_shape1=-3 eg1_shape2=-2 '
    sfz.write_text(
        sfz.read_text()
        # An integer number of 2300 Hz cycles fits inside sfizz's preload.
        + '\nloop_mode=loop_continuous loop_start=0 loop_end=7679 ampeg_release=0.4 '
        + ('' if destinations.startswith('time-') else stages)
        + mapping
        + '\n'
    )
    sample = folder / 'a.wav'
    source = 0.035 * np.sin(2 * np.pi * 2300 * np.arange(rate) / rate)
    soundfile.write(
        sample, np.column_stack([source, np.zeros(rate)]), rate, subtype='PCM_16'
    )
    decoded = soundfile.read(sample, always_2d=True)[0]
    if choke:
        soundfile.write(
            folder / 'b.wav', np.zeros_like(decoded), rate, subtype='PCM_16'
        )
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )

    def compile_profile(path: Path) -> SfzCompileResult:
        return read(
            path,
            eq_response='sfizz_rbj',
            filter_response='sfizz_rbj',
            flex_envelope_response='portable_sampled' if shaped else 'portable_linear',
            timed_choke_response='portable_fade' if portable_fade else 'diagnose',
            midi_binding=binding,
        )

    compiled = compile_profile(sfz)
    assert compiled.complete and compiled.instrument is not None
    document = compiled.instrument
    if live_depth:
        assert compiled.binding is not None
        exported = write(document, midi_binding=compiled.binding)
        assert exported.complete, exported.unimplemented
        round_trip = folder / 'exported.sfz'
        round_trip.write_text(exported.contents)
        recovered = compile_profile(round_trip)
        assert recovered.complete and recovered.instrument, recovered.unimplemented
        assert recovered.instrument.body == document.body
        assert recovered.binding and recovered.binding.body == compiled.binding.body
    assets = {document.assets[0].name: decoded}
    if choke:
        assets[document.assets[1].name] = np.zeros_like(decoded)
    prepared = prepare(document, assets)
    onset = note.tick * 25
    release = onset + gate * 25
    events: list[Trigger | Release | ControlChange] = [
        Trigger(
            tick=onset,
            ordinal=1,
            part='main',
            trigger_id='note',
            key=note.key,
            pitch_hz=440 * 2 ** ((note.key - 69) / 12),
        ),
    ]
    if choke:
        events.append(
            Trigger(
                tick=release,
                ordinal=2,
                part='main',
                trigger_id='choke',
                key=61,
                pitch_hz=440 * 2 ** ((61 - 69) / 12),
            )
        )
    else:
        events.append(
            Release(
                tick=onset + note_gate * 25, ordinal=2, part='main', trigger_id='note'
            )
        )
    if pedal:
        events.extend(
            ControlChange(
                tick=tick,
                ordinal=ordinal,
                part='main',
                scope='part',
                control='sustain',
                value=value,
            )
            for tick, ordinal, value in ((0, 0, 1.0), (release, 3, 0.0))
        )
    events.extend(
        ControlChange(
            tick=onset + 25 * tick,
            ordinal=0,
            part='main',
            scope='part',
            control='cc-23',
            value=value / 127,
        )
        for tick, value in depth_steps
    )
    actions = prepare_trace(document.body, events, seed=0).actions

    block = 256
    frames = np.arange(release - 4096, release + 4096).reshape(-1, 1024)
    compared = np.ones_like(frames, dtype=bool)
    # sfizz interpolates CC input within a callback and updates filter
    # coefficients in 16-frame intervals. Compare moving stages on both sides
    # of each CC change without requiring the same transition timing.
    for tick, _ in depth_steps:
        compared &= np.abs(frames - (onset + 25 * tick)) >= block

    def rms(audio: np.ndarray) -> np.ndarray:
        return np.sqrt(np.mean(audio[frames, 0] ** 2, axis=1, where=compared))

    reference_audio = harness.render_reference(executable, folder, block)
    reference = rms(reference_audio)
    if destinations == 'zero-amplitude':
        assert np.max(reference) <= harness.PCM_ERROR
    else:
        assert reference[3] > 2 * reference[-1]
    if ampeg:
        assert (
            np.max(np.abs(reference_audio[release + 6000 : rate])) <= harness.PCM_ERROR
        )
    split = release + (917 if live_depth else 1513)
    head_actions = [a for a in actions if a.tick < split]
    tail_actions = [a for a in actions if a.tick >= split]
    for backend in ('numpy', 'native'):
        full = OfflineSampler(prepared, backend)
        rendered = full.advance(actions, 0, rate)
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        if destinations == 'zero-amplitude':
            np.testing.assert_array_equal(rendered, 0)
        if ampeg:
            np.testing.assert_array_equal(rendered[release + 6000 :], 0)
            assert all(v.trigger_id != 'note' for v in full.snapshot().voices)
        if portable_fade:
            tail_gain = np.clip(1 - (np.arange(rate) - release) / (0.08 * rate), 0, 1)
            unchoked = OfflineSampler(prepared, backend).advance(
                [a for a in actions if a.tick < release], 0, rate
            )
            np.testing.assert_allclose(
                rendered, unchoked * tail_gain[:, None], atol=1e-12
            )
        else:
            np.testing.assert_allclose(
                rms(rendered * harness.MASTER_GAIN), reference, rtol=0.03, atol=0.0003
            )
        sampler = OfflineSampler(prepared, backend)
        sampler.advance(head_actions, 0, split)
        snapshot = SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        second = sampler.advance(tail_actions, split, rate)
        restored = OfflineSampler(prepared, backend)
        restored.restore(snapshot)
        np.testing.assert_array_equal(
            restored.advance(tail_actions, split, rate), second
        )
    if live_depth:
        engine = NativeLiveEngine(
            {'sampler': PersistentSampler(prepared, voices=1)}, rate
        )
        live = np.empty_like(rendered)
        engine.advance_into({'sampler': head_actions}, [], 0, split, live[:split])
        saved = engine.snapshot()
        engine.advance_into({'sampler': tail_actions}, [], split, rate, live[split:])
        np.testing.assert_allclose(live, rendered, rtol=0, atol=harness.FLOAT_ERROR)
        engine.restore(saved)
        replay = np.empty_like(live[split:])
        engine.advance_into({'sampler': tail_actions}, [], split, rate, replay)
        np.testing.assert_array_equal(replay, live[split:])
        soundfile.write(folder / 'native-live.wav', live, rate, subtype='FLOAT')
