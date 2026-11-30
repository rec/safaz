from pathlib import Path
from shutil import copyfile

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, SamplerSnapshot, prepare
from middy.messages import ControlChange, NoteOn
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('custom', [False, True], ids=['predefined', 'custom'])
@pytest.mark.parametrize('target', ['pitch', 'volume', 'amplitude'])
@pytest.mark.parametrize('stepped', [False, True], ids=['continuous', 'stepped'])
def test_cc_curve_matches_held_sfizz_and_resumes_a_portable_ramp(
    reference_paths: tuple[Path, Path, Path, Path],
    custom: bool,
    target: str,
    stepped: bool,
) -> None:
    _, executable, _, output = reference_paths
    folder = output / f'{target}-cc-curve-{custom}-{stepped}'
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=2500, source_channels=1)
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    depth = {'pitch': 800, 'volume': 6 if stepped else -12, 'amplitude': 125}[target]
    step = {'pitch': 37.5, 'volume': 0.25, 'amplitude': 12.5}[target]
    curve_start = 0.125 if target == 'amplitude' else -0.5
    sfz.write_text(
        sfz.read_text()
        + f'\n{target}_oncc1={depth} {target}_curvecc1={7 if custom else 4} '
        + f'{target}_smoothcc1=8\n'
        + (f'{target}_stepcc1={step}\n' if stepped else '')
        + (
            f'<curve> curve_index=7 v000={curve_start} v064=0.75 v127=0.25\n'
            if custom
            else ''
        )
        + '<control> set_cc1=32\n'
    )
    rate = harness.RATE
    original = np.arange(rate, dtype=np.float64) / rate
    original[rate // 2 :] = 0
    sample = folder / 'a.wav'
    soundfile.write(sample, original, rate, subtype='PCM_16')
    source = soundfile.read(sample, always_2d=True)[0]
    imported = read(
        sfz,
        pitch_cc_response='portable_ramp' if target == 'pitch' else 'diagnose',
        volume_cc_response='portable_ramp' if target == 'volume' else 'diagnose',
        amplitude_cc_response='portable_ramp' if target == 'amplitude' else 'diagnose',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert (
        imported.complete
        and imported.instrument is not None
        and imported.binding is not None
    )
    document = imported.instrument
    converter = MidiConverter(
        source='keys', binding=imported.binding, instrument=document
    )
    onset = note.tick * 25
    changed = 2400
    events = [
        *converter.feed(
            NoteOn(channel=1, note=note.key, velocity=127), tick=onset, ordinal=0
        ),
        *converter.feed(
            ControlChange(channel=1, controller=1, value=96), tick=changed, ordinal=1
        ),
    ]
    actions = trace.prepare(document.body, events, seed=0).actions
    part = np.arange(onset, rate)
    # The curve is piecewise linear between the 128 MIDI levels.
    wheel = 32 + (96 - 32) * np.clip((part - changed) / 384, 0, 1)
    values = (
        np.interp(np.arange(128), [0, 64, 127], [curve_start, 0.75, 0.25])
        if custom
        else (np.arange(128) / 127) ** 2
    )
    levels = depth * values
    if stepped:
        levels = np.trunc(levels / step) * step
    amount = np.interp(wheel, np.arange(128), levels)
    if target == 'pitch':
        position = np.concatenate(([0.0], np.cumsum(2 ** (amount[:-1] / 1200))))
        gain = np.ones_like(amount)
    else:
        position = part - onset
        gain = amount / 100 if target == 'amplitude' else 10 ** (amount / 20)
    expected = np.zeros((rate, 2))
    expected[onset:] = (
        (np.interp(position, np.arange(rate), source[:, 0], right=0) * gain)[:, None]
        * np.array(harness.authored_pan_gains(case))
        * harness.MASTER_GAIN
    )
    prepared = prepare(document, {document.assets[0].name: source})
    split = changed + 137
    for backend in ('numpy', 'native'):
        renderer = OfflineSampler(prepared, backend)
        initial = renderer.advance(actions, 0, split)
        snapshot = SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        renderer = OfflineSampler(prepared, backend)
        renderer.restore(snapshot)
        audio = np.concatenate([initial, renderer.advance([], split, rate)])
        audio *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        measurement = harness.compare(audio, expected)
        assert measurement['passed'], measurement
    soundfile.write(folder / 'expected-ramp.wav', expected, rate, subtype='FLOAT')
    reference = harness.render_reference(executable, folder, 256)
    start, end = 512, 2048
    assert reference[end, 0] - reference[start, 0] == pytest.approx(
        expected[end, 0] - expected[start, 0], abs=harness.PCM_ERROR
    )
    if custom or stepped:
        exported = write(document, midi_binding=imported.binding)
        assert exported.complete, exported.unimplemented
        round_trip = output / f'{target}-cc-export-{custom}-{stepped}'
        round_trip.mkdir()
        for name in (sample.name, 'performance.mid'):
            copyfile(folder / name, round_trip / name)
        (round_trip / sfz.name).write_text(exported.contents)
        rendered = harness.render_reference(executable, round_trip, 256)
        assert rendered[end, 0] - rendered[start, 0] == pytest.approx(
            expected[end, 0] - expected[start, 0], abs=harness.PCM_ERROR
        )
