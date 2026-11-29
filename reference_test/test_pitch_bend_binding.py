from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, SamplerSnapshot, prepare
from middy.messages import NoteOn, PitchBend
from modulation_oracle import ModulationProfile
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('milliseconds', [0, 10], ids=['immediate', 'ramped'])
def test_held_pitch_bends_are_part_local_and_survive_restore(
    backend: Literal['numpy', 'native'], reference_output: Path, milliseconds: int
) -> None:
    case = harness.Case(
        name='bend-parts',
        notes=[harness.Note(tick=11)],
        end_tick=6000,
        source_channels=1,
        modulation_profile=ModulationProfile(bend_up=1200, bend_down=-300),
    )
    folder = reference_output / f'bend-parts-{backend}-{milliseconds}'
    harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    sfz.write_text(sfz.read_text() + f'\nbend_smooth={milliseconds}\n')
    compiled = read(
        folder / 'instrument.sfz',
        pitch_bend_response='portable_ramp' if milliseconds else 'sfizz_symmetric',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='first',
            repeated_key_release='oldest',
        ),
    )
    assert (
        compiled.complete
        and compiled.instrument is not None
        and compiled.binding is not None
    )
    document = compiled.instrument
    entry = compiled.binding.body.midi[0]
    binding = compiled.binding.model_copy(
        update={
            'body': compiled.binding.body.model_copy(
                update={
                    'midi': [
                        entry.model_copy(update={'channels': [1], 'part': 'first'}),
                        entry.model_copy(update={'channels': [2], 'part': 'second'}),
                    ]
                }
            )
        }
    )
    converter = MidiConverter(source='keys', binding=binding, instrument=document)
    events = []
    for ordinal, (tick, message) in enumerate(
        [
            (0, PitchBend(channel=1, value=8191)),
            (1, NoteOn(channel=1, note=60, velocity=127)),
            (1, NoteOn(channel=2, note=60, velocity=64)),
            (4800, PitchBend(channel=1, value=-8192)),
            (9600, PitchBend(channel=2, value=-8192)),
        ]
    ):
        events.extend(converter.feed(message, tick=tick, ordinal=ordinal))
    actions = trace.prepare(document.body, events, seed=0).actions
    source = soundfile.read(folder / 'a.wav', always_2d=True)[0]
    prepared = prepare(document, {'asset-1': source})
    renderer = OfflineSampler(prepared, backend=backend)
    chunks = []
    for start, end in [(0, 4901), (4901, 9733), (9733, 24000), (24000, 96000)]:
        chunks.append(
            renderer.advance([a for a in actions if start <= a.tick < end], start, end)
        )
        snapshot = SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        renderer = OfflineSampler(prepared, backend=backend)
        renderer.restore(snapshot)
    expected = np.zeros((96000, 2))
    frames = np.arange(1, 96000)
    if milliseconds:
        duration = milliseconds * harness.RATE / 1000
        first = np.where(
            frames < 4800,
            np.minimum(1, frames / duration),
            1 - 2 * np.clip((frames - 4800) / duration, 0, 1),
        )
        second = -np.clip((frames - 9600) / duration, 0, 1)
    else:
        first = np.where(frames < 4800, 1, -1)
        second = np.where(frames < 9600, 0, -1)
    for wheel, velocity in [
        (first, 127),
        (second, 64),
    ]:
        cents = np.where(
            wheel > 0, 1200 * wheel, 300 * np.maximum(-1, wheel * 8192 / 8191)
        )
        positions = np.concatenate(([0], np.cumsum(2 ** (cents[:-1] / 1200))))
        audio = np.interp(positions, np.arange(len(source)), source[:, 0], right=0)
        expected[1:] += (
            audio[:, None]
            * harness.MASTER_GAIN
            * (velocity / 127) ** 2
            * np.array(harness.authored_pan_gains(case))
        )
    actual = np.concatenate(chunks) * harness.MASTER_GAIN
    soundfile.write(folder / 'parts-native.wav', actual, harness.RATE, subtype='FLOAT')
    soundfile.write(
        folder / 'parts-expected.wav', expected, harness.RATE, subtype='FLOAT'
    )
    measurement = harness.compare(actual, expected)
    harness.write_json(folder / 'parts-report.json', measurement)
    assert measurement['passed'], measurement
