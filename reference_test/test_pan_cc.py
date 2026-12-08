import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, PersistentSampler, prepare
from middy.messages import ControlChange, NoteOff, NoteOn
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('stereo', 'stepped', 'modulator', 'auxiliary', 'target'),
    [
        *(
            (stereo, s, m, False, 'pan')
            for stereo in (False, True)
            for s in (False, True)
            for m in ('cc', 'cc-and-lfo', 'cc-and-envelope')
        ),
        *(
            (stereo, s, m, True, 'pan')
            for stereo in (False, True)
            for s, m in ((False, 'cc-and-lfo'), (True, 'cc-and-envelope'))
        ),
        pytest.param(True, False, 'cc', False, 'position', id='position-custom-curve'),
        pytest.param(True, True, 'cc', True, 'position', id='auxiliary-position-step'),
        pytest.param(True, False, 'cc-and-lfo', False, 'position', id='position-lfo'),
        pytest.param(
            True,
            True,
            'cc-and-envelope',
            True,
            'position',
            id='auxiliary-position-envelope',
        ),
        pytest.param(
            True, False, 'cc-and-lfo', True, 'width', id='combined-stereo-stages'
        ),
    ],
)
def test_pan_modulation_matches_sfizz_and_restores_portable_ramp(
    stereo: bool,
    stepped: bool,
    modulator: Literal['cc', 'cc-and-lfo', 'cc-and-envelope'],
    auxiliary: bool,
    target: Literal['pan', 'position', 'width'],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    folder = output / f'{target}-cc-{stereo}-{stepped}-{modulator}-{auxiliary}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2 if stereo else 1))
    source[:8192] = [0.125, -0.0625] if stereo else [0.125]
    soundfile.write(folder / 'a.wav', source, rate, subtype='PCM_16')
    path = folder / 'instrument.sfz'
    depth = 100 if stepped else -70
    envelope = modulator == 'cc-and-envelope'
    sustain_level = -1 if stepped else 1
    channels = (
        ['main-left', 'main-right', 'aux-left', 'aux-right']
        if auxiliary
        else ['left', 'right']
    )
    pair = slice(2, 4) if auxiliary else slice(0, 2)
    path.write_text(
        '<control> set_cc7=127 set_cc1=20\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'{target}=-25 {target}_oncc1={depth} {target}_smoothcc1=8 '
        + (
            'pan=-25 pan_oncc1=40 pan_smoothcc1=8 '
            'position=30 position_oncc1=-50 position_smoothcc1=8 '
            if target == 'width'
            else ''
        )
        + ('output=1 ' if auxiliary else '')
        + (
            f'lfo1_freq=8 lfo1_wave=0 lfo1_phase=0.25 lfo1_{target}=20 '
            'lfo1_delay=0.015625 lfo1_fade=0.0625 '
            if modulator == 'cc-and-lfo'
            else ''
        )
        + (
            f'eg1_{target}=20 eg1_time0=0.03125 eg1_level0={sustain_level} '
            'eg1_sustain=0 eg1_time1=0.03125 eg1_level1=0 ampeg_release=0.4 '
            if envelope
            else ''
        )
        + (
            f'{target}_curvecc1=4 {target}_stepcc1=12.5\n'
            if stepped
            else f'{target}_curvecc1=7\n'
            '<curve> curve_index=7 v000=-0.3 v064=0.5 v127=0.1\n'
        )
    )
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    imported = read(
        path,
        pan_cc_response='portable_ramp',
        pan_lfo_response='sfizz_waveforms',
        flex_envelope_response='portable_linear',
        output_channels=channels,
        output_response='stereo_pairs' if auxiliary else 'diagnose',
        midi_binding=binding,
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    assert imported.binding is not None
    document = imported.instrument
    converter = MidiConverter(
        source='keys', binding=imported.binding, instrument=document
    )
    onset, change, release = 256, 1700, 4937
    events = [
        *converter.feed(
            NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0
        ),
        *converter.feed(
            ControlChange(channel=1, controller=1, value=96), tick=change, ordinal=1
        ),
    ]
    if envelope:
        events.extend(
            converter.feed(
                NoteOff(channel=1, note=60, velocity=0), tick=release, ordinal=2
            )
        )
    actions = trace.prepare(document.body, events, seed=0).actions
    wheel = 20 + 76 * np.clip((np.arange(rate) - change) / 384, 0, 1)
    midi = np.arange(128)
    levels = (
        np.trunc(depth * (midi / 127) ** 2 / 12.5) * 12.5
        if stepped
        else depth * np.interp(midi, [0, 64, 127], [-0.3, 0.5, 0.1])
    )
    position = (-25 + np.interp(wheel, midi, levels)) / 100
    if modulator == 'cc-and-lfo':
        elapsed = np.maximum(0, np.arange(rate) - onset - 750)
        phase = (0.5 + 8 * elapsed / rate) % 1
        triangle = 1 - 4 * np.abs(phase - 0.5)
        position += 0.2 * triangle * np.minimum(1, elapsed / 3000)
    elif envelope:
        age = np.arange(rate) - onset
        level = np.clip(age / 1500, 0, 1)
        level *= np.clip((release + 1500 - np.arange(rate)) / 1500, 0, 1)
        position += 0.2 * sustain_level * level
    angle = (position + 1) * np.pi / 4
    compensation = 10 ** (6 / 20) / 2**0.5 if stereo else 10 ** (3 / 20)
    expected = np.zeros((rate, len(channels)))
    samples = source[: rate - onset]
    if target == 'width':
        balance = (1 + (-25 + 40 * wheel[onset:] / 127) / 100) * np.pi / 4
        output_position = (1 + (30 - 50 * wheel[onset:] / 127) / 100) * np.pi / 4
        left = samples[:, 0] * np.cos(balance)
        right = samples[:, 1] * np.sin(balance)
        direct, cross = np.sin(angle[onset:]), np.cos(angle[onset:])
        samples = (
            np.column_stack(
                (
                    (left * direct + right * cross) * np.cos(output_position),
                    (left * cross + right * direct) * np.sin(output_position),
                )
            )
            * 2**0.5
        )
    else:
        samples = samples * np.column_stack(
            (np.cos(angle[onset:]), np.sin(angle[onset:]))
        )
    expected[onset:, pair] = samples * compensation * harness.MASTER_GAIN
    soundfile.write(folder / 'expected.wav', expected, rate, subtype='FLOAT')
    exported = write(
        document,
        midi_binding=imported.binding,
        output_response='stereo_pairs' if auxiliary else 'diagnose',
    )
    assert exported.complete, exported.unimplemented
    assert f'{target}=-25\n' in exported.contents
    assert f'{target}_oncc1=' in exported.contents
    event_path = folder / 'events.txt'
    event_path.write_text(
        f'{onset} n 60 127\n{change} c 1 96\n'
        + (f'{release} f 60 0\n' if envelope else '')
    )
    exported_path = folder / 'exported.sfz'
    exported_path.write_text(exported.contents)
    rebuilt = read(
        exported_path,
        pan_cc_response='portable_ramp',
        pan_lfo_response='sfizz_waveforms',
        flex_envelope_response='portable_linear',
        output_channels=channels,
        output_response='stereo_pairs' if auxiliary else 'diagnose',
        midi_binding=binding,
    )
    assert rebuilt.complete and rebuilt.instrument is not None, rebuilt.unimplemented
    assert (
        rebuilt.instrument.body.slots[0].modulation == document.body.slots[0].modulation
    )
    for sfz in (path, exported_path):
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(event_path), str(raw), str(len(channels))],
            check=True,
            timeout=120,
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, len(channels))
        soundfile.write(sfz.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        for window in (slice(1024, 1400), slice(4096, release if envelope else 7200)):
            np.testing.assert_allclose(
                audio[window],
                expected[window],
                rtol=0,
                atol=2 * harness.PCM_ERROR,
            )
        if envelope:
            window = slice(release + 16, 7200)
            # Allow two intervals of sfizz's cosine table for pan and stereo position.
            np.testing.assert_allclose(
                _pan_direction(audio[window, pair], stereo),
                _pan_direction(expected[window, pair], stereo),
                rtol=0,
                atol=np.pi / 4094,
            )
    prepared = prepare(document, {document.assets[0].name: source})
    split = (release if envelope else change) + 137
    for backend in ('numpy', 'native'):
        renderer = OfflineSampler(prepared, backend)
        initial = renderer.advance(actions, 0, split)
        saved = renderer.snapshot()
        renderer = OfflineSampler(prepared, backend)
        renderer.restore(saved)
        audio = np.concatenate([initial, renderer.advance([], split, rate)])
        audio *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        stop = release if envelope else rate
        measurement = harness.compare(audio[:stop], expected[:stop])
        assert measurement['passed'], measurement
        if envelope:
            window = slice(release, 7200)
            np.testing.assert_allclose(
                _pan_direction(audio[window, pair], stereo),
                _pan_direction(expected[window, pair], stereo),
                rtol=0,
                atol=1e-10,
            )
    if auxiliary or target == 'position':
        engine = NativeLiveEngine({'pan': PersistentSampler(prepared, voices=1)}, rate)
        live = np.empty((rate, len(channels)))
        engine.advance_into({'pan': actions}, [], 0, split, live[:split])
        saved = engine.snapshot()
        engine.advance_into({'pan': []}, [], split, rate, live[split:])
        replay = np.empty_like(live[split:])
        engine.restore(saved)
        engine.advance_into({'pan': []}, [], split, rate, replay)
        np.testing.assert_array_equal(replay, live[split:])
        np.testing.assert_allclose(
            live * harness.MASTER_GAIN, audio, rtol=0, atol=harness.FLOAT_ERROR
        )
        soundfile.write(folder / 'native-live.wav', live, rate, subtype='FLOAT')


def _pan_direction(audio: np.ndarray, stereo: bool) -> np.ndarray:
    weighted = audio * [1, -2] if stereo else audio
    return weighted / np.linalg.norm(weighted, axis=1, keepdims=True)
