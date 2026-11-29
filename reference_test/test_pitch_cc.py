from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, SamplerSnapshot, prepare
from middy.messages import ControlChange, NoteOn
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


def test_pitch_cc_curve_matches_held_sfizz_and_resumes_a_portable_ramp(
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    folder = output / 'pitch-cc-curve'
    note = harness.Note(tick=11)
    case = harness.Case(name='unity', notes=[note], end_tick=2500, source_channels=1)
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        sfz.read_text()
        + '\npitch_oncc1=800 pitch_curvecc1=4 pitch_smoothcc1=8\n'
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
        pitch_cc_response='portable_ramp',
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
    cents = np.interp(wheel, np.arange(128), 800 * (np.arange(128) / 127) ** 2)
    position = np.concatenate(([0.0], np.cumsum(2 ** (cents[:-1] / 1200))))
    expected = np.zeros((rate, 2))
    expected[onset:] = (
        np.interp(position, np.arange(rate), source[:, 0], right=0)[:, None]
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
