import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from middy.messages import ControlChange, NoteOff, NoteOn
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('source', 'wave'),
    [('cc', 0), ('lfo', 0), ('lfo-depth', 0), ('lfo', 1), ('lfo-depth', 1)],
)
def test_sfizz_signed_amplitude_multiplies_an_independent_release_level(
    source: Literal['cc', 'lfo', 'lfo-depth'],
    wave: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Signed amplitude qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / f'signed-amplitude-{source}-{wave}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 1 / 8), rate, subtype='PCM_16')
    onset = 512
    period = 16_384
    release = onset + 3 * period // 4
    notes = f'{onset} n 60 127\n{release} f 60 0\n'
    baseline = _render(probe, folder, 'neutral', '', notes)
    held = baseline[release - 256, 0]
    assert held > 0.02
    assert 0 < baseline[release + period // 2, 0] < held

    if source == 'cc':
        for name, opcodes, start, end in (
            ('linear', 'amplitude_oncc1=-50', 0, -0.5),
            ('reverse', 'amplitude_oncc1=-50 amplitude_curvecc1=2', -0.5, 0),
            ('bipolar', 'amplitude_oncc1=50 amplitude_curvecc1=1', -0.5, 0.5),
            ('negative-step', 'amplitude_oncc1=-50 amplitude_stepcc1=25', 0, -0.5),
        ):
            for value in (0, 64, 127):
                audio = _render(
                    probe,
                    folder,
                    f'{name}-{value}',
                    opcodes,
                    f'0 c 1 {value}\n' + notes,
                )
                factor = start + (end - start) * value / 127
                np.testing.assert_allclose(
                    audio, baseline * factor, rtol=0, atol=harness.PCM_ERROR
                )
                if factor < -0.1:
                    assert audio[release + period // 2, 0] < -4 * harness.PCM_ERROR
    else:
        offset = 0.125 if wave == 1 else 0
        phase = ((np.arange(len(baseline)) - onset) % period) / period + offset
        signal = _signed_wave(wave, phase)
        positive = onset + period // 4
        cases = [('', 'lfo1_amplitude=50', 1.0)]
        if source == 'lfo-depth':
            cases = [('0 c 1 127\n', 'lfo1_amplitude_oncc1=50', 0.0)]
            cases.extend(
                (f'0 c 1 {v}\n', 'lfo1_amplitude=50 lfo1_amplitude_oncc1=50', v / 254)
                for v in (0, 64, 127)
            )
            cases.append(
                (
                    '0 c 1 64\n0 c 2 64\n',
                    'lfo1_amplitude=50 lfo1_amplitude_oncc1=50 '
                    'lfo1_amplitude_oncc2=100',
                    (64 / 254) * (64 / 127),
                )
            )
        for index, (control, amplitude, depth) in enumerate(cases):
            audio = _render(
                probe,
                folder,
                f'wave-{index}',
                f'lfo1_freq={rate / period} lfo1_wave={wave} '
                f'lfo1_phase={offset} {amplitude}',
                control + notes,
            )
            expected = baseline * (0.5 * depth * signal[:, None])
            np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.PCM_ERROR)
            if depth:
                threshold = 4 * depth * harness.PCM_ERROR
                assert audio[positive, 0] > threshold
                assert audio[release, 0] < -threshold
                assert audio[release + period // 2, 0] > threshold


@pytest.mark.parametrize(
    ('source', 'wave'),
    [
        ('cc', 0),
        ('cc-ramp', 0),
        ('lfo', 0),
        ('lfo', 1),
        ('lfo-depth', 0),
        ('lfo-depth', 1),
        ('lfo-depth', 6),
        ('lfo-depth', 7),
    ],
)
def test_converted_signed_amplitude_survives_release_and_live_restore(
    source: Literal['cc', 'cc-ramp', 'lfo', 'lfo-depth'], wave: int, tmp_path: Path
) -> None:
    rate = harness.RATE
    period = 16_384
    onset = 512
    release = onset + 3 * period // 4
    sample = np.full((rate, 1), 0.125)
    soundfile.write(tmp_path / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = tmp_path / 'amplitude.sfz'
    cc_change = 4096
    changes_cc = source in ('cc-ramp', 'lfo-depth')
    initial_cc = 0 if changes_cc else 64
    factor: float | np.ndarray
    if source == 'cc':
        opcodes = 'amplitude_oncc1=-50'
        factor = -0.5 * initial_cc / 127
    elif source == 'cc-ramp':
        opcodes = 'amplitude_oncc1=50 amplitude_curvecc1=1 amplitude_smoothcc1=10'
        progress = np.clip((np.arange(rate) - cc_change) / (rate // 100), 0, 1)
        factor = progress[:, None] - 0.5
    else:
        offset = 0.125 if wave == 1 else 0
        opcodes = (
            f'lfo1_freq={rate / period} lfo1_wave={wave} '
            f'lfo1_phase={offset} lfo1_amplitude=50'
        )
        phases = ((np.arange(rate) - onset) % period) / period + offset
        signal = _signed_wave(wave, phases)
        factor = (0.5 * signal)[:, None]
        if source == 'lfo-depth':
            opcodes += ' lfo1_amplitude_oncc1=50 lfo1_amplitude_oncc2=100'
            factor *= (0.5 * 64 / 127) * (np.arange(rate) >= cc_change)[:, None]
    baseline: dict[str, np.ndarray] = {}
    for label, amplitude in (('neutral', ''), ('signed', opcodes)):
        _write_sfz(sfz, amplitude)
        imported = read(
            sfz,
            amplitude_cc_response='portable_ramp',
            amplitude_lfo_response='sfizz_waveforms',
            lfo_depth_response='portable_step',
            midi_binding=SfzMidiBindingRequest(
                instrument=ScoreReference(path='instrument.toml'),
                part='main',
                repeated_key_release='oldest',
            ),
        )
        assert imported.complete and imported.instrument and imported.binding, (
            imported.unimplemented
        )
        score = imported.instrument
        if label == 'signed' and wave == 1:
            exported = write(
                score,
                midi_binding=imported.binding,
                lfo_depth_response='portable_step',
            )
            assert exported.complete, exported.unimplemented
            assert 'lfo1_wave=1' in exported.contents
            roundtrip = tmp_path / 'roundtrip.sfz'
            roundtrip.write_text(exported.contents)
            restored = read(
                roundtrip,
                amplitude_lfo_response='sfizz_waveforms',
                lfo_depth_response='portable_step',
                midi_binding=SfzMidiBindingRequest(
                    instrument=ScoreReference(path='instrument.toml'),
                    part='main',
                    repeated_key_release='oldest',
                ),
            )
            assert restored.complete and restored.instrument, restored.unimplemented
            assert restored.instrument.body == score.body
        prepared = sample_instrument.prepare(score, {score.assets[0].name: sample})
        converter = MidiConverter(
            source='keys', binding=imported.binding, instrument=score
        )
        events = [
            e
            for ordinal, (tick, message) in enumerate(
                (
                    (0, ControlChange(channel=1, controller=1, value=initial_cc)),
                    (0, ControlChange(channel=1, controller=2, value=64)),
                    (onset, NoteOn(channel=1, note=60, velocity=127)),
                    (
                        cc_change,
                        ControlChange(
                            channel=1,
                            controller=1,
                            value=127 if changes_cc else initial_cc,
                        ),
                    ),
                    (release, NoteOff(channel=1, note=60, velocity=0)),
                )
            )
            for e in converter.feed(message, tick=tick, ordinal=ordinal)
        ]
        actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        live_audio = np.empty((rate, 2))
        split = release + 61
        live.advance_into({'sampler': actions}, [], 0, split, live_audio[:split])
        saved = live.snapshot()
        live.advance_into({'sampler': []}, [], split, rate, live_audio[split:])
        if label == 'signed':
            live.restore(saved)
            replay = np.empty_like(live_audio[split:])
            live.advance_into({'sampler': []}, [], split, rate, replay)
            np.testing.assert_array_equal(replay, live_audio[split:])
        for backend, audio in (
            (
                'numpy',
                sample_instrument.OfflineSampler(prepared, 'numpy').advance(
                    actions, 0, rate
                ),
            ),
            (
                'native',
                sample_instrument.OfflineSampler(prepared, 'native').advance(
                    actions, 0, rate
                ),
            ),
            ('live', live_audio),
        ):
            if label == 'neutral':
                assert audio[release + period // 2, 0] > 4 * harness.PCM_ERROR
                baseline[backend] = audio
            else:
                np.testing.assert_allclose(
                    audio, baseline[backend] * factor, rtol=0, atol=harness.FLOAT_ERROR
                )
            soundfile.write(
                tmp_path / f'{label}-{backend}.wav', audio, rate, subtype='FLOAT'
            )


@pytest.mark.parametrize(
    ('shape', 'controlled'),
    [
        ('triangle', False),
        ('parabolic', False),
        ('composite', False),
        ('composite', True),
        ('steps', False),
    ],
    ids=['triangle', 'parabolic', 'composite', 'composite-depth', 'steps'],
)
def test_timed_numbered_amplitude_uses_the_signed_waveform_through_release(
    shape: str,
    controlled: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Signed amplitude qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / f'signed-amplitude-timed-{shape}-{controlled}'
    folder.mkdir()
    rate = harness.RATE
    sample = np.full((rate, 1), 0.125)
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    onset, note_off = 512, 12288
    delay, fade, period = 750, 3000, 16384
    offset = 0.125
    notes = f'{onset} n 60 127\n{note_off} f 60 0\n'
    if controlled:
        notes = '0 c 1 64\n' + notes
    envelope = 'ampeg_sustain=100 ampeg_decay=0'
    baseline = _render(probe, folder, 'neutral', envelope, notes)
    oscillator = {
        'triangle': 'lfo1_wave=0',
        'parabolic': 'lfo1_wave=1',
        'composite': (
            'lfo1_wave=0 lfo1_scale=0.75 lfo1_offset=0.125 '
            'lfo1_wave2=1 lfo1_ratio2=0.5 lfo1_scale2=0.5 lfo1_offset2=-0.125'
        ),
        'steps': (
            'lfo1_steps=4 lfo1_step1=75 lfo1_step2=-50 lfo1_step3=25 lfo1_step4=-100'
        ),
    }[shape]
    opcodes = (
        f'lfo1_freq={rate / period} lfo1_phase={offset} '
        f'lfo1_delay={delay / rate} lfo1_fade={fade / rate} lfo1_amplitude=50 '
        f'{oscillator}'
    )
    if controlled:
        opcodes += ' lfo1_amplitude_oncc1=50'
    reference = _render(probe, folder, 'signed', f'{envelope} {opcodes}', notes)
    frames = np.arange(len(reference))
    turns = np.maximum(0, frames - onset - delay) / period
    signal = _signed_wave(1 if shape == 'parabolic' else 0, turns + offset)
    if shape == 'composite':
        signal = 0.75 * signal + 0.5 * _signed_wave(1, turns / 2 + offset)
    if shape == 'steps':
        signal = np.array([0.75, -0.5, 0.25, -1])[
            (4 * ((turns + offset) % 1)).astype(int)
        ]
    gain = 0.5 * signal * np.minimum(1, (turns * period) / fade)
    if controlled:
        gain *= 0.5 * 64 / 127
    np.testing.assert_allclose(
        reference, baseline * gain[:, None], rtol=0, atol=harness.PCM_ERROR
    )
    assert np.min(reference[note_off:, 0]) < -4 * harness.PCM_ERROR

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    sfz = folder / 'signed.sfz'
    compiled = read(
        sfz,
        amplitude_lfo_response='sfizz_waveforms',
        lfo_depth_response='portable_step',
        midi_binding=binding,
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    score = compiled.instrument
    exported = write(
        score, midi_binding=compiled.binding, lfo_depth_response='portable_step'
    )
    assert exported.complete, exported.unimplemented
    roundtrip = folder / 'roundtrip.sfz'
    roundtrip.write_text(exported.contents)
    restored = read(
        roundtrip,
        amplitude_lfo_response='sfizz_waveforms',
        lfo_depth_response='portable_step',
        midi_binding=binding,
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == score.body
    converter = MidiConverter(source='keys', binding=compiled.binding, instrument=score)
    change = onset + delay + 1700
    change_in_release = note_off + 512
    performance = (
        list(
            converter.feed(
                ControlChange(channel=1, controller=1, value=64), tick=0, ordinal=0
            )
        )
        if controlled
        else []
    )
    performance.extend(
        converter.feed(NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0)
    )
    if controlled:
        performance.extend(
            converter.feed(
                ControlChange(channel=1, controller=1, value=127),
                tick=change,
                ordinal=0,
            )
        )
    performance.extend(
        converter.feed(
            NoteOff(channel=1, note=60, velocity=0), tick=note_off, ordinal=1
        )
    )
    if controlled:
        performance.extend(
            converter.feed(
                ControlChange(channel=1, controller=1, value=32),
                tick=change_in_release,
                ordinal=0,
            )
        )
    prepared = sample_instrument.prepare(score, {score.assets[0].name: sample})
    actions = sample_instrument.prepare_trace(prepared, performance, seed=0).actions
    live = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared)}, rate
    )
    audio = np.empty((rate, 2))
    split = note_off + 61
    before = [a for a in actions if a.tick < split]
    after = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': before}, [], 0, split, audio[:split])
    saved = live.snapshot()
    live.advance_into({'sampler': after}, [], split, rate, audio[split:])
    live.restore(saved)
    replay = np.empty_like(audio[split:])
    live.advance_into({'sampler': after}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, audio[split:])
    for backend in ('numpy', 'native'):
        offline = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, rate
        )
        np.testing.assert_allclose(offline, audio, rtol=0, atol=harness.FLOAT_ERROR)
    soundfile.write(folder / 'portable.wav', audio, rate, subtype='FLOAT')
    expected = reference[:rate]
    if controlled:
        # The pinned render holds CC1 at 64. Verify event-timed portable changes
        # independently of the player's controller interpolation.
        times = np.arange(rate)
        factor = np.where(
            times >= change_in_release, 32, np.where(times >= change, 127, 64)
        )
        expected = expected * (factor / 64)[:, None]
    np.testing.assert_allclose(
        audio * harness.MASTER_GAIN,
        expected,
        rtol=0,
        atol=3 * harness.PCM_ERROR,
    )


def test_pinned_seeded_wave_has_signed_amplitude(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Signed sample-and-hold qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / 'signed-amplitude-sample-hold'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    notes = '512 n 60 127\n32768 f 60 0\n'
    envelope = 'ampeg_sustain=100 ampeg_decay=0'
    neutral = _render(probe, folder, 'neutral', envelope, notes)
    held = _render(
        probe,
        folder,
        'sample-hold',
        f'{envelope} lfo1_freq=93.75 lfo1_wave=12 lfo1_amplitude=50',
        notes,
    )
    signal = held[1024:32768, 0] / neutral[1024:32768, 0]
    assert np.min(signal) < -0.1
    assert np.max(signal) > 0.1
    assert np.max(np.abs(signal)) <= 0.5 + harness.FLOAT_ERROR


def _signed_wave(wave: int, phase: np.ndarray) -> np.ndarray:
    if wave == 6:
        return 2 * phase - 1
    if wave == 7:
        return 1 - 2 * phase
    triangle = 1 - 4 * np.abs((phase + 0.25) % 1 - 0.5)
    return triangle * (2 - np.abs(triangle)) if wave == 1 else triangle


def _render(
    probe: str, folder: Path, name: str, opcodes: str, events_text: str
) -> np.ndarray:
    sfz = folder / f'{name}.sfz'
    _write_sfz(sfz, opcodes)
    events = folder / f'{name}.txt'
    events.write_text(events_text)
    raw = folder / f'{name}.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    return audio


def _write_sfz(path: Path, opcodes: str) -> None:
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        'loop_mode=loop_continuous loop_start=16 loop_end=4095 end=4095 '
        'ampeg_sustain=40 ampeg_decay=0.1 ampeg_release=0.45 '
        f'{opcodes}\n'
    )
