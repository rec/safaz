import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, prepare
from middy.messages import ControlChange, NoteOn
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('stereo', [False, True], ids=['mono', 'stereo'])
@pytest.mark.parametrize('stepped', [False, True], ids=['custom', 'stepped'])
@pytest.mark.parametrize('lfo', [False, True], ids=['cc', 'cc-and-lfo'])
def test_pan_cc_matches_held_sfizz_and_restores_portable_ramp(
    stereo: bool,
    stepped: bool,
    lfo: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    folder = output / f'pan-cc-{stereo}-{stepped}-{lfo}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2 if stereo else 1))
    source[:8192] = [0.125, -0.0625] if stereo else [0.125]
    soundfile.write(folder / 'a.wav', source, rate, subtype='PCM_16')
    path = folder / 'instrument.sfz'
    depth = 100 if stepped else -70
    path.write_text(
        '<control> set_cc7=127 set_cc1=20\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-25 '
        f'pan_oncc1={depth} pan_smoothcc1=8 '
        + (
            'lfo1_freq=8 lfo1_wave=0 lfo1_phase=0.25 lfo1_pan=20 '
            'lfo1_delay=0.015625 lfo1_fade=0.0625 '
            if lfo
            else ''
        )
        + (
            'pan_curvecc1=4 pan_stepcc1=12.5\n'
            if stepped
            else 'pan_curvecc1=7\n<curve> curve_index=7 v000=-0.3 v064=0.5 v127=0.1\n'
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
        midi_binding=binding,
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    assert imported.binding is not None
    document = imported.instrument
    converter = MidiConverter(
        source='keys', binding=imported.binding, instrument=document
    )
    onset, change = 256, 1700
    events = [
        *converter.feed(
            NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0
        ),
        *converter.feed(
            ControlChange(channel=1, controller=1, value=96), tick=change, ordinal=1
        ),
    ]
    actions = trace.prepare(document.body, events, seed=0).actions
    wheel = 20 + 76 * np.clip((np.arange(rate) - change) / 384, 0, 1)
    midi = np.arange(128)
    levels = (
        np.trunc(depth * (midi / 127) ** 2 / 12.5) * 12.5
        if stepped
        else depth * np.interp(midi, [0, 64, 127], [-0.3, 0.5, 0.1])
    )
    position = (-25 + np.interp(wheel, midi, levels)) / 100
    if lfo:
        elapsed = np.maximum(0, np.arange(rate) - onset - 750)
        phase = (0.5 + 8 * elapsed / rate) % 1
        triangle = 1 - 4 * np.abs(phase - 0.5)
        position += 0.2 * triangle * np.minimum(1, elapsed / 3000)
    angle = (position + 1) * np.pi / 4
    compensation = 10 ** (6 / 20) / 2**0.5 if stereo else 10 ** (3 / 20)
    expected = np.zeros((rate, 2))
    expected[onset:] = (
        source[: rate - onset]
        * np.column_stack((np.cos(angle[onset:]), np.sin(angle[onset:])))
        * compensation
        * harness.MASTER_GAIN
    )
    soundfile.write(folder / 'expected.wav', expected, rate, subtype='FLOAT')
    exported = write(document, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    event_path = folder / 'events.txt'
    event_path.write_text(f'{onset} n 60 127\n{change} c 1 96\n')
    exported_path = folder / 'exported.sfz'
    exported_path.write_text(exported.contents)
    rebuilt = read(
        exported_path,
        pan_cc_response='portable_ramp',
        pan_lfo_response='sfizz_waveforms',
        midi_binding=binding,
    )
    assert rebuilt.complete and rebuilt.instrument is not None, rebuilt.unimplemented
    assert (
        rebuilt.instrument.body.slots[0].modulation == document.body.slots[0].modulation
    )
    for sfz in (path, exported_path):
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(event_path), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(sfz.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        for window in (slice(1024, 1400), slice(4096, 7200)):
            np.testing.assert_allclose(
                audio[window],
                expected[window],
                rtol=0,
                atol=2 * harness.PCM_ERROR,
            )
    prepared = prepare(document, {document.assets[0].name: source})
    split = change + 137
    for backend in ('numpy', 'native'):
        renderer = OfflineSampler(prepared, backend)
        initial = renderer.advance(actions, 0, split)
        saved = renderer.snapshot()
        renderer = OfflineSampler(prepared, backend)
        renderer.restore(saved)
        audio = np.concatenate([initial, renderer.advance([], split, rate)])
        audio *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        measurement = harness.compare(audio, expected)
        assert measurement['passed'], measurement
