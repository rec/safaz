import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from middy import messages
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


def test_program_change_selects_the_same_layers_as_sfizz(
    reference_paths: tuple[Path, Path, Path, Path], pytestconfig: pytest.Config
) -> None:
    probe = harness.require_probe(pytestconfig, 'pressure')
    folder = reference_paths[3] / 'program-change'
    folder.mkdir()
    source = np.zeros(harness.RATE)
    source[:512] = 0.125
    soundfile.write(folder / 'positive.wav', source, harness.RATE)
    soundfile.write(folder / 'negative.wav', -source, harness.RATE)
    patch = folder / 'program.sfz'
    patch.write_text(
        '<global> loprog=0 hiprog=0 <region> sample=positive.wav key=60\n'
        '<global> loprog=1 hiprog=1 <region> sample=negative.wav key=60\n'
    )
    result = read(
        patch,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.json'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.complete and result.binding and result.instrument
    converter = MidiConverter(
        source='keys', binding=result.binding, instrument=result.instrument
    )
    events = []
    lines = []
    for index, program in enumerate([None, 1, 2, 0]):
        tick = 256 + 2048 * index
        if program is not None:
            lines.append(f'{tick} P {program} 0')
            events.extend(
                converter.feed(
                    messages.ProgramChange(channel=1, program=program + 1),
                    tick=tick,
                    ordinal=2 * index,
                )
            )
        lines.append(f'{tick} n 60 127')
        events.extend(
            converter.feed(
                messages.NoteOn(channel=1, note=60, velocity=127),
                tick=tick,
                ordinal=2 * index + 1,
            )
        )
    prepared = trace.prepare(result.instrument.body, events, seed=1)
    starts = [a for a in prepared.actions if isinstance(a, trace.VoiceStart)]
    assert [(a.tick, a.template) for a in starts] == [
        (256, 'region-1'),
        (2304, 'region-2'),
        (6400, 'region-1'),
    ]
    schedule = folder / 'events.txt'
    schedule.write_text('\n'.join(lines))
    output = folder / 'sfizz.f32'
    subprocess.run([probe, patch, schedule, output], check=True, timeout=30)
    audio = np.fromfile(output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'sfizz.wav', audio, harness.RATE, subtype='FLOAT')
    assert np.sign(audio[384:8192:2048, 0]).tolist() == [1, -1, 0, 1]
