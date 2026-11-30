import json
from pathlib import Path
from shutil import copyfile

import expectations
import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from filter_oracle import FilterSpec, transfer
from modulation_oracle import ModulationProfile
from ufor.events import ControlChange, Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('resonance', [False, True], ids=['cutoff', 'cutoff-and-q'])
@pytest.mark.parametrize('use_cc', [False, True], ids=['numbered-lfo', 'cc'])
def test_modulation_of_both_filters_matches_held_sfizz(
    resonance: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    use_cc: bool,
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=2500)
    folder = output / f'filter-resonance-{resonance}-cc-{use_cc}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    base_sfz = sfz.read_text()
    fade = (
        'cutoff_oncc1=1200 cutoff2_oncc1=-1200 cutoff_smoothcc1=8 cutoff2_smoothcc1=8\n'
        + (
            'resonance_oncc1=6 resonance2_oncc1=12 '
            'resonance_smoothcc1=8 resonance2_smoothcc1=8\n'
            if resonance
            else ''
        )
        + '<control> set_cc1=127\n'
        if use_cc
        else 'lfo1_phase=0.25 lfo1_cutoff=1200 lfo1_cutoff2=-1200\n'
        + ('lfo1_resonance=6 lfo1_resonance2=12\n' if resonance else '')
    )
    sfz.write_text(
        base_sfz + '\ncutoff=900 cutoff2=3600 fil_type=lpf_2p fil2_type=lpf_2p ' + fade
    )
    sample = folder / 'a.wav'
    source = np.column_stack(
        [0.125 * np.sin(2 * np.pi * 1500 * np.arange(rate) / rate), np.zeros(rate)]
    )
    soundfile.write(sample, source, rate, subtype='PCM_16')
    result = read(
        sfz,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        filter_cc_response='portable_ramp' if use_cc else 'diagnose',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.complete and result.instrument is not None
    document = result.instrument
    decoded = soundfile.read(sample, always_2d=True)[0]
    definition = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    events: list[Trigger | ControlChange] = [
        Trigger(
            tick=note.tick * 25,
            ordinal=0,
            part='main',
            trigger_id='note',
            key=note.key,
            pitch_hz=440 * 2 ** ((note.key - 69) / 12),
        )
    ]
    if use_cc:
        events.append(
            ControlChange(
                tick=16000,
                ordinal=1,
                control='cc-1',
                part='main',
                scope='part',
                value=0.0,
            )
        )
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    response = np.prod(
        [
            abs(
                transfer(
                    FilterSpec(response='lpf_2p', resonance=d),
                    1800,
                    np.array([1500]),
                    rate,
                )[0]
            )
            for d in ((6, 12) if resonance else (0, 0))
        ]
    )
    expected = (
        0.125
        / np.sqrt(2)
        * response
        * harness.MASTER_GAIN
        * harness.authored_pan_gains(case)[0]
    )
    window = slice(4096, 7296)
    for backend in ('numpy', 'native'):
        audio = sample_instrument.OfflineSampler(definition, backend).advance(
            actions, 0, rate
        )
        if use_cc:
            split = 16107
            renderer = sample_instrument.OfflineSampler(definition, backend)
            first = renderer.advance(actions, 0, split)
            saved = sample_instrument.SamplerSnapshot.model_validate_json(
                renderer.snapshot().model_dump_json()
            )
            renderer = sample_instrument.OfflineSampler(definition, backend)
            renderer.restore(saved)
            recovered = np.concatenate([first, renderer.advance([], split, rate)])
            np.testing.assert_array_equal(recovered, audio)
            settled = np.prod(
                [
                    abs(
                        transfer(
                            FilterSpec(response='lpf_2p'), c, np.array([1500]), rate
                        )[0]
                    )
                    for c in (900, 3600)
                ]
            )
            assert np.sqrt(np.mean(audio[20000:23200, 0] ** 2)) == pytest.approx(
                0.125 / np.sqrt(2) * settled * harness.authored_pan_gains(case)[0],
                abs=harness.PCM_ERROR,
            )
        audio *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        assert np.sqrt(np.mean(audio[window, 0] ** 2)) == pytest.approx(
            expected, abs=harness.PCM_ERROR
        )
    reference = harness.render_reference(executable, folder, 256)
    if resonance:
        static = output / f'filter-static-control-{use_cc}'
        static.mkdir()
        copyfile(sample, static / sample.name)
        copyfile(folder / 'performance.mid', static / 'performance.mid')
        (static / sfz.name).write_text(
            base_sfz + '\ncutoff=1800 cutoff2=1800 fil_type=lpf_2p fil2_type=lpf_2p '
            'resonance=6 resonance2=12\n'
        )
        control = harness.render_reference(executable, static, 256)
        expected = float(np.sqrt(np.mean(control[window, 0] ** 2)))
    assert np.sqrt(np.mean(reference[window, 0] ** 2)) == pytest.approx(
        expected, abs=harness.PCM_ERROR
    )


@pytest.mark.parametrize(
    'scenario',
    [
        'pitch',
        'pitch-and-volume',
        'summed-subwaves',
        'moving-subwaves',
        'steps',
        'linear-amplitude',
        'zero-amplitude',
    ],
)
def test_numbered_pitch_and_volume_match_sfizz(
    scenario: str,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    volume = scenario != 'pitch'
    subwaves = scenario in ('summed-subwaves', 'moving-subwaves', 'steps')
    dynamic = scenario in ('moving-subwaves', 'steps')
    stepped = scenario == 'steps'
    amplitude = {'linear-amplitude': 50, 'zero-amplitude': 0}.get(scenario)
    frequency = 16 if stepped else 2
    note = harness.Note(tick=11, velocity=64 if volume else 127)
    case = harness.Case(name='unity', notes=[note], end_tick=2500)
    folder = output / f'numbered-lfo-{scenario}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        sfz.read_text()
        + f'\nlfo1_wave={7 if amplitude is None else 3} lfo1_phase=0.25 lfo1_pitch=120 '
        + 'lfo2_phase=0.125 lfo2_pitch=-40\n'
        + ('lfo2_volume=-4\n' if volume else '')
        + ('lfo1_volume=6\n' if volume and not stepped else '')
        + (
            f'lfo1_amplitude={amplitude} lfo2_amplitude=125\n'
            if amplitude is not None
            else ''
        )
        + (
            f'lfo1_scale=0.5 lfo1_offset=0.25 lfo1_wave3={1 if dynamic else 3} '
            'lfo1_offset3=0.125\n'
            if subwaves
            else ''
        )
        + (
            f'lfo1_freq={frequency} lfo1_ratio3=1.5 '
            'lfo1_delay=0.015625 lfo1_fade=0.0625\n'
            if dynamic
            else ''
        )
        + (
            'lfo1_steps=4 lfo1_step1=75 lfo1_step2=-50 lfo1_step3=25 lfo1_step4=-100\n'
            if stepped
            else ''
        )
    )
    sample = folder / 'a.wav'
    source = np.column_stack(
        [np.arange(harness.RATE) / harness.RATE, np.zeros(harness.RATE)]
    )
    soundfile.write(sample, source, harness.RATE, subtype='PCM_16')
    result = read(
        sfz,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.complete and result.instrument is not None
    document = result.instrument
    decoded = soundfile.read(sample, always_2d=True)[0]
    definition = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    onset = note.tick * 25
    actions = sample_instrument.prepare_trace(
        document.body,
        [
            Trigger(
                tick=onset,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=note.key,
                velocity=note.velocity / 127,
                pitch_hz=440 * 2 ** ((note.key - 69) / 12),
            )
        ],
        seed=0,
    ).actions
    # Static pitch can advance the source faster than the output clock.
    # Keep those measurements inside sfizz's 8192-frame source preload.
    start, end = 1024, 8192 if dynamic else 7000
    signal = (
        1
        if amplitude is not None
        else 0.5 * 0.5 + 0.25 + 1 + 1 + 0.125
        if subwaves
        else 0.5
    )
    step = 2 ** ((120 * signal - 40 * 0.5) / 1200)
    volume_db = 6 * signal - 4 * 0.5 if volume else 0
    base_gain = (
        harness.MASTER_GAIN
        * harness.authored_pan_gains(case)[0]
        * (note.velocity / 127) ** 2
    )
    expected_rise = (
        step * (end - start) * base_gain * 10 ** (volume_db / 20) / harness.RATE
    )
    if amplitude is not None:
        expected_rise *= (amplitude / 100 * signal) * (1.25 * 0.5)
    if dynamic:
        # The parabolic third wave moves 1.5 times as fast as the other two.
        frames = np.arange(end) - onset
        elapsed = np.maximum(0, frames - 750)
        turns = frequency * elapsed / harness.RATE
        phase = (0.25 + turns) % 1
        phase3 = (0.25 + 1.5 * turns) % 1
        x = 2 * phase3 - 1
        first = (
            np.array([0.75, -0.5, 0.25, -1])[(4 * phase).astype(int)]
            if stepped
            else 1 - 2 * phase
        )
        triangle = 1 - 4 * np.abs((phase + 0.25) % 1 - 0.5)
        mix = 0.25 + 0.5 * first + triangle
        mix += 0.125 - 4 * x * (1 - np.abs(x))
        signal = mix * np.minimum(1, elapsed / 3000)
        increments = 2 ** ((120 * signal - 20) / 1200)
        increments[frames < 0] = 0
        position = np.cumsum(increments) - increments
        gain_curve = base_gain * 10 ** (((0 if stepped else 6) * signal - 2) / 20)
        expected = (
            np.interp(position, np.arange(len(decoded)), decoded[:, 0]) * gain_curve
        )
    for backend in ('numpy', 'native'):
        audio = sample_instrument.OfflineSampler(definition, backend).advance(
            actions, 0, harness.RATE
        )
        soundfile.write(
            folder / f'{backend}.wav',
            audio * harness.MASTER_GAIN,
            harness.RATE,
            subtype='FLOAT',
        )
        if dynamic:
            assert (
                np.max(
                    np.abs(audio[start:end, 0] * harness.MASTER_GAIN - expected[start:])
                )
                <= harness.PCM_ERROR
            )
        else:
            rise = harness.MASTER_GAIN * (audio[end, 0] - audio[start, 0])
            assert rise == pytest.approx(expected_rise, abs=harness.PCM_ERROR)
    reference = harness.render_reference(executable, folder, 256)
    if dynamic:
        assert (
            np.max(np.abs(reference[start:end, 0] - expected[start:]))
            <= harness.PCM_ERROR
        )
    else:
        assert reference[end, 0] - reference[start, 0] == pytest.approx(
            expected_rise, abs=harness.PCM_ERROR
        )


@pytest.fixture(
    scope='module',
    params=[
        ModulationProfile(pitch_depth=d, delay=t, fade=f)
        for d, t, f in [(100, 0, 0), (-100, 0, 0), (600, 0.1, 0.2)]
    ]
    + [
        ModulationProfile(amplitude_depth=d, delay=t, fade=f)
        for d, t, f in [(6, 0, 0), (-6, 0, 0), (10, 0.1, 0.2)]
    ]
    + [ModulationProfile(pitch_depth=100, amplitude_depth=6, delay=0.1, fade=0.2)]
    + [
        ModulationProfile(bend_up=200),
        ModulationProfile(bend_up=1200, bend_down=-300),
        ModulationProfile(bend_up=200, pitch_depth=100, amplitude_depth=6),
    ],
    ids=[
        'pitch-positive',
        'pitch-negative',
        'pitch-delay-fade',
        'amplitude-positive',
        'amplitude-negative',
        'amplitude-delay-fade',
        'combined',
        'bend-symmetric',
        'bend-asymmetric',
        'bend-and-lfos',
    ],
)
def case(request: pytest.FixtureRequest) -> harness.Case:
    profile = request.param
    return harness.Case(
        name=f'modulation-{profile.pitch_depth}-{profile.amplitude_depth}-{profile.delay}-{profile.fade}-{profile.bend_up}',
        notes=[harness.Note(tick=11), harness.Note(tick=5001)],
        end_tick=10000,
        source_channels=1,
        modulation_profile=profile,
    )


def test_native_modulation_matches_authored(
    native_render: tuple[Path, np.ndarray, np.ndarray],
) -> None:
    folder, _, _ = native_render
    report = json.loads((folder / 'report.json').read_text())
    assert report['native_vs_authored']['passed'], report['native_vs_authored']


def test_native_modulation_selection_and_padding(
    native_render: tuple[Path, np.ndarray, np.ndarray],
) -> None:
    folder, _, _ = native_render
    report = json.loads((folder / 'report.json').read_text())
    assert report['selection']['passed']
    assert report['native_padding_silent']


def test_reference_modulation_matches_authored(
    case: harness.Case,
    reference_report: dict[str, object],
) -> None:
    expectations.check_waveform(case, reference_report, 'reference_vs_authored')


def test_reference_modulation_matches_native(
    case: harness.Case,
    reference_report: dict[str, object],
) -> None:
    expectations.check_waveform(case, reference_report, 'native_vs_reference')
