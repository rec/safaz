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
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('resonance', [False, True], ids=['cutoff', 'cutoff-and-q'])
def test_numbered_lfo_modulates_both_filters(
    resonance: bool,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=2500)
    folder = output / f'numbered-filter-resonance-{resonance}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    base_sfz = sfz.read_text()
    sfz.write_text(
        base_sfz + '\ncutoff=900 cutoff2=3600 fil_type=lpf_2p fil2_type=lpf_2p '
        'lfo1_phase=0.25 lfo1_cutoff=1200 lfo1_cutoff2=-1200\n'
        + ('lfo1_resonance=6 lfo1_resonance2=12\n' if resonance else '')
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
    actions = sample_instrument.prepare_trace(
        document.body,
        [
            Trigger(
                tick=note.tick * 25,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=note.key,
                pitch_hz=440 * 2 ** ((note.key - 69) / 12),
            )
        ],
        seed=0,
    ).actions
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
        audio *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        assert np.sqrt(np.mean(audio[window, 0] ** 2)) == pytest.approx(
            expected, abs=harness.PCM_ERROR
        )
    reference = harness.render_reference(executable, folder, 256)
    if resonance:
        static = output / 'numbered-filter-static-control'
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
    'volume,subwaves',
    [(False, False), (True, False), (True, True)],
    ids=['pitch', 'pitch-and-volume', 'summed-subwaves'],
)
def test_numbered_static_pitch_and_volume_match_sfizz(
    volume: bool,
    subwaves: bool,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    note = harness.Note(tick=11, velocity=64 if volume else 127)
    case = harness.Case(name='unity', notes=[note], end_tick=2500)
    folder = output / f'numbered-static-volume-{volume}-subwaves-{subwaves}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        sfz.read_text()
        + '\nlfo1_wave=7 lfo1_phase=0.25 lfo1_pitch=120 '
        + 'lfo2_phase=0.125 lfo2_pitch=-40\n'
        + ('lfo1_volume=6 lfo2_volume=-4\n' if volume else '')
        + (
            'lfo1_scale=0.5 lfo1_offset=0.25 lfo1_wave3=3 lfo1_offset3=0.125\n'
            if subwaves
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
    start, end = 1024, 8192
    signal = 0.5 * 0.5 + 0.25 + 1 + 1 + 0.125 if subwaves else 0.5
    step = 2 ** ((120 * signal - 40 * 0.5) / 1200)
    volume_db = 6 * signal - 4 * 0.5 if volume else 0
    gain = (
        harness.MASTER_GAIN
        * harness.authored_pan_gains(case)[0]
        * (note.velocity / 127) ** 2
        * 10 ** (volume_db / 20)
    )
    expected_rise = step * (end - start) * gain / harness.RATE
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
        rise = harness.MASTER_GAIN * (audio[end, 0] - audio[start, 0])
        assert rise == pytest.approx(expected_rise, abs=harness.PCM_ERROR)
    reference = harness.render_reference(executable, folder, 256)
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
