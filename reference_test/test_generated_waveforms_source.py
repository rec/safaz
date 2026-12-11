import subprocess
from itertools import pairwise
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    prepare,
    prepare_trace,
)
from middy.messages import ControlChange, NoteOn
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('shape', ['triangle', 'square', 'saw'])
@pytest.mark.parametrize('key', [69, 117], ids=['440hz', '7040hz'])
def test_pinned_generated_waves_have_pitch_dependent_bandwidth(
    shape: Literal['triangle', 'square', 'saw'],
    key: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator spectra require the pinned sfizz probe')
    folder = reference_paths[3] / f'generated-{shape}-{key}'
    folder.mkdir()
    names = ('triangle', 'tri') if shape == 'triangle' else (shape,)
    audio = [_render(probe, folder, n, key) for n in names]
    if len(audio) == 2:
        np.testing.assert_array_equal(audio[0], audio[1])

    frames = 2400
    frequency = 440 if key == 69 else 7040
    first = frequency * frames // harness.RATE
    spectrum = np.fft.rfft(audio[0][4096 : 4096 + frames, 0])
    assert np.argmax(abs(spectrum)) == first
    normalized = abs(spectrum / spectrum[first])
    if key == 69:
        second, third, fifth = {
            'triangle': (0, 1 / 9, 1 / 25),
            'square': (0, 1 / 3, 1 / 5),
            'saw': (1 / 2, 1 / 3, 1 / 5),
        }[shape]
        np.testing.assert_allclose(
            normalized[first * np.array([2, 3, 5])],
            [second, third, fifth],
            rtol=0,
            atol=0.005,
        )
    else:
        # The fifth harmonic at 35.2 kHz would fold to 12.8 kHz.
        folded = (harness.RATE - 5 * frequency) * frames // harness.RATE
        assert normalized[folded] < 0.005


def test_pinned_generated_waves_have_signed_levels_relative_to_sine(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator spectra require the pinned sfizz probe')
    folder = reference_paths[3] / 'generated-signed-harmonics-440hz'
    folder.mkdir()
    harmonics = (1, 2, 3, 5)
    sine = _coefficients(_render(probe, folder, 'sine', 69), 440, (1,))[0]
    assert sine.imag > 0.02
    assert abs(sine.real) < 0.005 * sine.imag

    # Pinned HarmonicProfile::generate rotates every frequency bin by pi/2.
    # The unnormalized IFFT's common scale and pan cancel against *sine.
    # The source supplies a distinct amplitude multiplier for saw and square.
    rms_scale = np.sqrt(2 / 3)
    for name, fundamental, partials in (
        ('triangle', -8 / np.pi**2, (0, -1 / 9, 1 / 25)),
        ('square', -4 * rms_scale / np.pi, (0, 1 / 3, 1 / 5)),
        ('saw', 2 * rms_scale / np.pi, (-1 / 2, 1 / 3, 1 / 5)),
    ):
        measured = _coefficients(_render(probe, folder, name, 69), 440, harmonics)
        expected = fundamental * np.array([1, *partials])
        np.testing.assert_allclose(measured / sine, expected, rtol=0, atol=0.005)


@pytest.mark.parametrize(
    ('waveform', 'harmonic'), [('triangle', 3), ('square', 3), ('saw', 2)]
)
def test_pinned_band_limited_phase_shifts_each_harmonic(
    waveform: str,
    harmonic: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator phase requires the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    parent = output / f'generated-phase-{waveform}'
    parent.mkdir()
    baseline = parent / 'zero'
    baseline.mkdir()
    harmonics = (1, harmonic)
    unshifted = _coefficients(_render(probe, baseline, waveform, 69), 440, harmonics)
    assert min(abs(unshifted)) > 0.001
    for phase in (0.125, 0.375, 1.0):
        case = parent / str(phase)
        case.mkdir()
        audio = _render(probe, case, waveform, 69, f'oscillator_phase={phase}')
        shifted = _coefficients(audio, 440, harmonics)
        np.testing.assert_allclose(
            shifted / unshifted,
            np.exp(2j * np.pi * phase * np.asarray(harmonics)),
            rtol=0,
            atol=0.005,
        )


def test_pinned_negative_oscillator_phase_is_drawn_at_each_note_start(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator phase requires the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    onsets = range(256, 44000, 3840)
    midi = ''.join(f'{t} n 69 127\n{t + 2880} f 69 0\n' for t in onsets)
    count = 1200  # Eleven cycles at 440 Hz and 48 kHz.
    basis = np.exp(-2j * np.pi * 440 * np.arange(count) / harness.RATE)
    for phase in (0, -1):
        folder = output / f'generated-note-phase-{phase}'
        folder.mkdir()
        audio = _render(
            probe, folder, 'sine', 69, f'oscillator_phase={phase}', midi=midi
        )
        starts = np.array([audio[t + 400 : t + 1600, 0] @ basis for t in onsets])
        later = np.array([audio[t + 1600 : t + 2800, 0] @ basis for t in onsets])
        assert min(abs(starts)) > 1
        np.testing.assert_allclose(later / starts, 1, rtol=0, atol=0.005)
        np.testing.assert_allclose(abs(starts / starts[0]), 1, rtol=0, atol=0.005)
        spread = np.max(abs(starts / starts[0] - 1))
        if phase == 0:
            assert spread < 0.005
        else:
            assert spread > 0.6


@pytest.mark.parametrize(
    ('name', 'deviation', 'kurtosis', 'peak'),
    [('noise', 1 / np.sqrt(3), 9 / 5, 1), ('gnoise', 0.25, 2.7, np.sqrt(3) / 2)],
)
def test_pinned_generated_noise_has_its_authored_distribution(
    name: str,
    deviation: float,
    kurtosis: float,
    peak: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated noise needs the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'generated-distribution-{name}'
    folder.mkdir()
    sine = abs(_coefficients(_render(probe, folder, 'sine', 69), 440, (1,))[0])
    rendered = _render(probe, folder, name, 69)[4096 : harness.RATE]
    np.testing.assert_allclose(rendered[:, 1], 0, rtol=0, atol=harness.FLOAT_ERROR)
    samples = rendered[:, 0].astype(np.float64) / sine
    assert abs(np.mean(samples)) < 0.015
    assert np.std(samples) == pytest.approx(deviation, rel=0.035)
    assert np.max(abs(samples)) <= 1.001 * peak
    centered = (samples - np.mean(samples)) / np.std(samples)
    # The pinned Gaussian approximation sums four uniforms, giving a
    # fourth standardized moment of 3 - (6/5)/4.
    assert np.mean(centered**4) == pytest.approx(kurtosis, abs=0.1)
    assert abs(np.mean(centered[1:] * centered[:-1])) < 0.025


@pytest.mark.parametrize('name', ['noise', 'gnoise'])
@pytest.mark.parametrize('pan', [0, 25])
def test_pinned_noise_uses_independent_stereo_draws_at_three_oscillators(
    name: str,
    pan: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated stereo noise requires the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    deviations = []
    for count in (2, 3):
        folder = output / f'generated-{name}-channels-{count}-pan-{pan}'
        folder.mkdir()
        placement = pan if count == 3 else 0
        audio = _render(
            probe, folder, name, 69, f'pan={placement} oscillator_multi={count}'
        )
        samples = audio[4096 : harness.RATE]
        left, right = samples.T
        levels = np.std(samples.astype(np.float64), axis=0)
        assert min(levels) > 0.02
        if placement == 0:
            assert levels[0] == pytest.approx(levels[1], rel=0.035)
        deviations.append(levels.mean())
        if count == 2:
            np.testing.assert_allclose(left, right, rtol=0, atol=harness.FLOAT_ERROR)
        else:
            assert abs(np.corrcoef(left, right)[0, 1]) < 0.025
            imported = read(
                folder / f'{name}.sfz',
                generated_source_response='portable_noise',
                midi_binding=SfzMidiBindingRequest(
                    instrument=ScoreReference(path='instrument.toml'),
                    part='main',
                    repeated_key_release='oldest',
                ),
            )
            assert imported.complete and imported.instrument is not None, (
                imported.unimplemented
            )
            exported = write(
                imported.instrument,
                generated_source_response='portable_noise',
                midi_binding=imported.binding,
            )
            assert exported.complete and 'oscillator_multi=3\n' in exported.contents
            prepared = prepare(imported.instrument, {})
            actions = prepare_trace(
                prepared,
                [
                    Trigger(
                        tick=256,
                        ordinal=0,
                        part='main',
                        trigger_id='note',
                        key=69,
                        pitch_hz=440,
                    )
                ],
                seed=1,
            ).actions
            portable = (
                OfflineSampler(prepared, 'native').advance(actions, 0, harness.RATE)
                * harness.MASTER_GAIN
            )
            soundfile.write(
                folder / 'portable.wav', portable, harness.RATE, subtype='FLOAT'
            )
            samples = portable[4096:]
            assert abs(np.corrcoef(samples.T)[0, 1]) < 0.025
            np.testing.assert_allclose(
                np.std(samples, axis=0), levels, rtol=0.035, atol=0
            )
    if pan == 0:
        assert deviations[1] == pytest.approx(deviations[0], rel=0.035)


@pytest.mark.parametrize('cents', [(0, -100, 100), (0, -100, 100, -25, 25)])
def test_pinned_oscillator_unison_spreads_detuned_sines_across_stereo(
    cents: tuple[int, ...],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator unison requires the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    count = len(cents)
    folder = output / f'generated-unison-{count}'
    folder.mkdir()
    audio = _render(
        probe,
        folder,
        'sine',
        69,
        f'pan=0 oscillator_multi={count} oscillator_detune=100',
    )
    imported = read(
        folder / 'sine.sfz',
        generated_source_response='portable_band_limited',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = write(
        imported.instrument,
        generated_source_response='portable_band_limited',
        midi_binding=imported.binding,
    )
    assert exported.complete, exported.unimplemented
    exported_path = folder / 'exported.sfz'
    exported_path.write_text(exported.contents)
    raw = folder / 'exported.f32'
    subprocess.run(
        [probe, str(exported_path), str(folder / 'events.txt'), str(raw)],
        check=True,
        timeout=120,
    )
    reexported = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    np.testing.assert_array_equal(reexported, audio)
    prepared = prepare(imported.instrument, {})
    actions = prepare_trace(
        prepared,
        [
            Trigger(
                tick=256,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=69,
                pitch_hz=440,
            )
        ],
        seed=1,
    ).actions
    portable = (
        OfflineSampler(prepared, 'native').advance(actions, 0, harness.RATE)
        * harness.MASTER_GAIN
    )
    soundfile.write(folder / 'portable.wav', portable, harness.RATE, subtype='FLOAT')
    age = np.arange(4096, 46080)
    frequencies = 440 * 2 ** (np.array(cents) / 1200)
    angles = 2 * np.pi * age[:, None] * frequencies / harness.RATE
    basis = np.concatenate((np.sin(angles), np.cos(angles)), axis=1)
    left = np.linspace(0, 1, count)
    for rendered in (audio, portable):
        coeff, _, _, _ = np.linalg.lstsq(basis, rendered[age + 256], rcond=None)
        levels = np.hypot(coeff[:count], coeff[count:])
        assert levels[-1, 0] > 0.02 and levels[0, 1] > 0.02
        assert levels[-1, 0] == pytest.approx(levels[0, 1], rel=0.005)
        np.testing.assert_allclose(
            levels / np.max(levels, axis=0),
            np.column_stack((left, 1 - left)),
            rtol=0,
            atol=0.005,
        )


def test_unison_detune_cc_shifts_the_stack_alongside_pitch_cc(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator detune requires the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / 'generated-unison-live-detune'
    folder.mkdir()
    rate = harness.RATE
    onset, change = 256, 16384
    pinned = _render(
        probe,
        folder,
        'sine',
        69,
        'pan=0 oscillator_multi=3 oscillator_detune=100 '
        'oscillator_detune_oncc1=320 oscillator_detune_stepcc1=40 '
        'oscillator_detune_curvecc1=4 oscillator_detune_smoothcc1=50 pitch_oncc1=-120',
        midi=f'{onset} n 69 127\n{change} c 1 127\n',
    )
    imported = read(
        folder / 'sine.sfz',
        generated_source_response='portable_band_limited',
        pitch_cc_response='sfizz_callback',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    exported = write(
        imported.instrument,
        generated_source_response='portable_band_limited',
        midi_binding=imported.binding,
    )
    assert exported.complete, exported.unimplemented
    assert 'oscillator_detune_oncc1=320\n' in exported.contents
    assert 'pitch_oncc1=-120\n' in exported.contents
    exported_path = folder / 'exported.sfz'
    exported_path.write_text(exported.contents)
    raw = folder / 'exported.f32'
    subprocess.run(
        [probe, str(exported_path), str(folder / 'events.txt'), str(raw)],
        check=True,
        timeout=120,
    )
    np.testing.assert_array_equal(
        np.fromfile(raw, dtype=np.float32).reshape(-1, 2), pinned
    )
    prepared = prepare(imported.instrument, {})
    converter = MidiConverter(
        source='keys', binding=imported.binding, instrument=imported.instrument
    )
    events = [
        *converter.feed(
            NoteOn(channel=1, note=69, velocity=127), tick=onset, ordinal=0
        ),
        *converter.feed(
            ControlChange(channel=1, controller=1, value=127), tick=change, ordinal=1
        ),
    ]
    actions = prepare_trace(prepared, events, seed=1).actions
    # Snapshot after the controller starts its ramp, at a callback boundary.
    split = change + 256
    blocks = [
        (first, last, [a for a in actions if first <= a.tick < last])
        for first, last in pairwise([*range(0, rate, 256), rate])
    ]
    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=1)}, rate)
    live = np.empty((rate, 2))
    for first, last, batch in blocks:
        snapshot = engine.snapshot() if first == split else None
        engine.advance_into({'sampler': batch}, [], first, last, live[first:last])
        if snapshot is not None:
            engine.restore(snapshot)
            replay = np.empty_like(live[first:last])
            engine.advance_into({'sampler': batch}, [], first, last, replay)
            np.testing.assert_array_equal(replay, live[first:last])
    soundfile.write(folder / 'native-live.wav', live, rate, subtype='FLOAT')
    for backend in ('native', 'numpy'):
        sampler = OfflineSampler(prepared, backend)
        audio = np.concatenate(
            [
                sampler.advance(batch, first, last, callback_end=last)
                for first, last, batch in blocks
            ]
        )
        np.testing.assert_allclose(audio, live, rtol=0, atol=harness.FLOAT_ERROR)
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
    np.testing.assert_allclose(
        live[512:] * harness.MASTER_GAIN, pinned[512:rate], rtol=0, atol=0.0015
    )
    for rendered in (pinned, live * harness.MASTER_GAIN):
        for first, last, shift in ((4096, 14336, 0), (24576, 46080, 200)):
            window = rendered[first:last]
            cents = np.array([0, -100, 100]) + shift
            frequencies = 440 * 2 ** (cents / 1200)
            angles = 2 * np.pi * np.arange(len(window))[:, None] * frequencies / rate
            basis = np.concatenate((np.sin(angles), np.cos(angles)), axis=1)
            coeff, _, _, _ = np.linalg.lstsq(basis, window, rcond=None)
            levels = np.hypot(coeff[:3], coeff[3:])
            assert np.max(levels) > 0.02
            np.testing.assert_allclose(window, basis @ coeff, rtol=0, atol=0.005)
            np.testing.assert_allclose(
                levels / np.max(levels, axis=0),
                [[0, 1], [0.5, 0.5], [1, 0]],
                rtol=0,
                atol=0.005,
            )


@pytest.mark.parametrize(
    ('mode', 'count', 'depth'),
    [(0, 2, None), (0, 2, 60), (1, 1, 60), (2, 2, 60), (2, 5, 125)],
    ids=['ring-default', 'ring', 'pm-spelling', 'fm', 'through-zero-fm'],
)
def test_pinned_two_oscillator_modes_follow_sampled_modulation(
    mode: int,
    count: int,
    depth: int | None,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Two-oscillator synthesis requires the pinned sfizz probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'generated-two-oscillators-{mode}-{count}-{depth}'
    folder.mkdir()
    rate = harness.RATE
    onset = 256
    phase = 0.125
    audio = _render(
        probe,
        folder,
        'sine',
        69,
        f'volume=-24 oscillator_mode={mode} oscillator_multi={count} '
        f'oscillator_phase={phase} oscillator_detune=1200 '
        + (f'oscillator_mod_depth={depth}' if depth is not None else ''),
    )
    imported = read(
        folder / 'sine.sfz',
        generated_source_response='portable_band_limited',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = write(
        imported.instrument,
        generated_source_response='portable_band_limited',
        midi_binding=imported.binding,
    )
    assert exported.complete, exported.unimplemented
    exported_path = folder / 'exported.sfz'
    exported_path.write_text(exported.contents)
    raw = folder / 'exported.f32'
    subprocess.run(
        [probe, str(exported_path), str(folder / 'events.txt'), str(raw)],
        check=True,
        timeout=120,
    )
    np.testing.assert_array_equal(
        np.fromfile(raw, dtype=np.float32).reshape(-1, 2), audio
    )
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
        seed=1,
    ).actions
    portable = (
        OfflineSampler(prepared, 'native').advance(actions, 0, rate)
        * harness.MASTER_GAIN
    )
    soundfile.write(folder / 'portable.wav', portable, rate, subtype='FLOAT')
    if depth is None:
        assert not np.any(audio) and not np.any(portable)
        return
    # Both oscillators start on the same negative-going sine table. The
    # modulator runs an octave above the carrier for a +1200-cent detune.
    frames = np.arange(rate - onset)
    modulator = -(depth / 100) * np.sin(2 * np.pi * (880 * frames / rate + phase))
    if mode == 0:
        expected = -np.sin(2 * np.pi * (440 * frames / rate + phase)) * modulator
    else:
        step = 440 / rate * (1 + modulator[:-1])
        position = phase + np.r_[0, np.cumsum(step)]
        expected = -np.sin(2 * np.pi * position)
    window = slice(128, 8192)
    rendered = audio[onset:, 0]
    gain = (rendered[window] @ expected[window]) / np.sum(expected[window] ** 2)
    assert gain > 0.01
    np.testing.assert_allclose(
        rendered[window], expected[window] * gain, rtol=0, atol=2 * harness.PCM_ERROR
    )
    np.testing.assert_allclose(
        portable[onset:, 0][window],
        expected[window] * gain,
        rtol=0,
        atol=2 * harness.PCM_ERROR,
    )
    if mode == 1:
        fm_folder = folder / 'mode-2'
        fm_folder.mkdir()
        fm = _render(
            probe,
            fm_folder,
            'sine',
            69,
            f'volume=-24 oscillator_mode=2 oscillator_multi={count} '
            f'oscillator_phase={phase} oscillator_detune=1200 '
            f'oscillator_mod_depth={depth}',
        )
        np.testing.assert_array_equal(audio, fm)


def test_pinned_fm_keeps_stereo_routing_when_the_authored_count_exceeds_two(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Two-oscillator synthesis requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    for count in (2, 3):
        folder = output / f'generated-fm-routing-{count}'
        folder.mkdir()
        audio = _render(
            probe,
            folder,
            'sine',
            69,
            'volume=-24 oscillator_mode=2 oscillator_mod_depth=60 '
            f'oscillator_multi={count} pan=0 position=100',
        )
        assert np.max(np.abs(audio[:, 1])) > 0.02
        if count == 2:
            np.testing.assert_allclose(
                audio[:, 0], audio[:, 1], atol=harness.FLOAT_ERROR
            )
        else:
            assert np.max(np.abs(audio[:, 0])) < harness.FLOAT_ERROR


@pytest.mark.parametrize('mode', [0, 2], ids=['ring', 'fm'])
@pytest.mark.parametrize('shaped', [False, True], ids=['plain', 'stepped-smoothed'])
def test_pinned_oscillator_pair_ccs_scale_depth_and_tune_only_the_modulator(
    mode: int,
    shaped: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Two-oscillator synthesis requires the pinned sfizz probe')
    folder = reference_paths[3] / f'generated-pair-controller-{mode}-{shaped}'
    folder.mkdir()
    common = (
        f'volume=-24 oscillator_mode={mode} oscillator_multi=2 oscillator_phase=0.125 '
    )
    reference = _render(
        probe,
        folder,
        'sine',
        69,
        common + 'oscillator_mod_depth=15 oscillator_detune=1200',
    )
    controlled = folder / 'controlled'
    controlled.mkdir()
    midi = '0 c 1 127\n0 c 2 127\n0 c 3 127\n256 n 69 127\n'
    audio = _render(
        probe,
        controlled,
        'sine',
        69,
        common + 'oscillator_mod_depth=60 oscillator_mod_depth_oncc1=50 '
        'oscillator_mod_depth_oncc2=50 oscillator_detune_oncc3=1200',
        midi=midi,
    )
    assert np.max(np.abs(reference)) > 0.001
    np.testing.assert_array_equal(audio, reference)

    authored = controlled / 'sine.sfz'
    if shaped:
        contents = authored.read_text().replace(
            '<control> set_cc7=127',
            '<control> set_cc7=127 set_cc1=127 set_cc2=127 set_cc3=127',
        )
        authored.write_text(
            contents + 'oscillator_mod_depth_stepcc1=2 oscillator_mod_depth_curvecc1=4 '
            'oscillator_mod_depth_smoothcc1=15 oscillator_detune_stepcc3=100 '
            'oscillator_detune_smoothcc3=20\n'
        )
    original = read(
        authored,
        generated_source_response='portable_band_limited',
        pitch_cc_response='sfizz_callback',
        amplitude_cc_response='sfizz_callback',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert original.complete and original.instrument and original.binding, (
        original.unimplemented
    )
    exported = write(
        original.instrument,
        generated_source_response='portable_band_limited',
        midi_binding=original.binding,
    )
    assert exported.complete, exported.unimplemented
    sfz = folder / 'exported.sfz'
    sfz.write_text(exported.contents)
    ramp = '16384 c 1 64\n24576 c 2 96\n32768 c 3 64\n'
    events_path = controlled / 'events.txt'
    events_path.write_text(midi + ramp)
    for source in (authored, sfz):
        raw = source.with_name('moving.f32')
        subprocess.run(
            [probe, str(source), str(events_path), str(raw)],
            check=True,
            timeout=120,
        )
    pinned = np.fromfile(controlled / 'moving.f32', dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'pinned.wav', pinned, harness.RATE, subtype='FLOAT')
    np.testing.assert_array_equal(
        np.fromfile(folder / 'moving.f32', dtype=np.float32).reshape(-1, 2), pinned
    )

    prepared = prepare(original.instrument, {})
    converter = MidiConverter(
        source='keys', binding=original.binding, instrument=original.instrument
    )
    messages = [
        (0, ControlChange(channel=1, controller=1, value=127)),
        (0, ControlChange(channel=1, controller=2, value=127)),
        (0, ControlChange(channel=1, controller=3, value=127)),
        (256, NoteOn(channel=1, note=69, velocity=127)),
        (16384, ControlChange(channel=1, controller=1, value=64)),
        (24576, ControlChange(channel=1, controller=2, value=96)),
        (32768, ControlChange(channel=1, controller=3, value=64)),
    ]
    events = [
        event
        for i, (frame, message) in enumerate(messages)
        for event in converter.feed(message, tick=frame, ordinal=i)
    ]
    actions = prepare_trace(prepared, events, seed=1).actions
    blocks = [
        (first, last, [a for a in actions if first <= a.tick < last])
        for first, last in pairwise([*range(0, len(pinned), 256), len(pinned)])
    ]
    renderings = []
    for backend in ('numpy', 'native'):
        sampler = OfflineSampler(prepared, backend)
        rendered = np.concatenate(
            [
                sampler.advance(batch, start, end, callback_end=end)
                for start, end, batch in blocks
            ]
        )
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        renderings.append(rendered)
    np.testing.assert_allclose(renderings[0], renderings[1], rtol=0, atol=1e-10)
    engine = NativeLiveEngine(
        {'pair': PersistentSampler(prepared, voices=1)}, harness.RATE
    )
    live = np.empty_like(renderings[0])
    for start, end, batch in blocks:
        snapshot = engine.snapshot() if start == 16640 else None
        engine.advance_into({'pair': batch}, [], start, end, live[start:end])
        if snapshot is not None:
            replay = np.empty_like(live[start:end])
            engine.restore(snapshot)
            engine.advance_into({'pair': batch}, [], start, end, replay)
            np.testing.assert_array_equal(replay, live[start:end])
    soundfile.write(folder / 'live.wav', live, harness.RATE, subtype='FLOAT')
    np.testing.assert_allclose(live, renderings[1], rtol=0, atol=1e-10)
    np.testing.assert_allclose(
        live[512:] * harness.MASTER_GAIN,
        pinned[512:],
        rtol=0,
        atol=2 * harness.PCM_ERROR,
    )


def test_pinned_generated_saw_drops_its_fourth_harmonic_at_one_table_boundary(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated oscillator spectra require the pinned sfizz probe')
    folder = reference_paths[3] / 'generated-table-boundary-20'
    folder.mkdir()
    # Quality 1 interpolates within one table. Its mipmap index is rounded
    # down. The index-20 boundary is about 5209.7 Hz and the cutoff uses the
    # next table's start frequency, so the neighboring tables retain four
    # and three harmonics at the 48,510 Hz reference rate.
    boundary = 20 * (12_000 / 20) ** (20 / 23)
    next_boundary = 20 * (12_000 / 20) ** (21 / 23)
    assert (int(24_255 / boundary), int(24_255 / next_boundary)) == (4, 3)
    key = 112
    key_frequency = 440 * 2 ** ((key - 69) / 12)
    for frequency, fourth in ((5190, -0.25), (5230, 0)):
        tuning = 1200 * np.log2(frequency / key_frequency)
        case = folder / str(frequency)
        case.mkdir()
        audio = _render(probe, case, 'saw', key, f'oscillator_quality=1 tune={tuning}')
        coefficients = _coefficients(audio, frequency, (1, 3, 4))
        assert abs(coefficients[0]) > 0.02
        np.testing.assert_allclose(
            coefficients[1:] / coefficients[0], [1 / 3, fourth], rtol=0, atol=0.005
        )


def _render(
    probe: str,
    folder: Path,
    name: str,
    key: int,
    modifiers: str = '',
    *,
    midi: str | None = None,
) -> np.ndarray:
    events = folder / 'events.txt'
    events.write_text(midi if midi is not None else f'256 n {key} 127\n')
    sfz = folder / f'{name}.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<region> sample=*{name} key={key} amp_veltrack=0 '
        f'oscillator_phase=0 pan=-100 {modifiers}\n'
    )
    raw = sfz.with_suffix('.f32')
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT')
    return rendered


def _coefficients(
    audio: np.ndarray, frequency: int, harmonics: tuple[int, ...]
) -> np.ndarray:
    start, count = 4096, 4800
    elapsed = np.arange(start - 256, start - 256 + count) / harness.RATE
    phase = 2 * np.pi * frequency * elapsed[:, None] * np.array(harmonics)
    return (2 / count) * (audio[start : start + count, 0] @ np.exp(-1j * phase))
