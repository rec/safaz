import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


def test_sfizz_resumes_the_opcode_stream_after_inline_directives(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Inline directive qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'inline-preprocessor'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    instrument = folder / 'instrument.sfz'
    instrument.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=source.wav loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '#define $CHILD child.sfzh\n'
        '#define $KEY 60 <region> key=$KEY pan=-100\n'
        '#include "$CHILD" <region> key=$AFTER pan=-100\n'
    )
    (folder / 'child.sfzh').write_text('#define $AFTER 62 <region> key=61 pan=100\n')

    compiled = read(
        instrument,
        resolve_includes=True,
        preprocessor_response='sfizz_inline',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    assert [s.mapping.lowest_key for s in compiled.instrument.body.slots] == [
        60,
        61,
        62,
    ]
    assert [s.processing.pan for s in compiled.instrument.body.slots] == [-1, 1, -1]

    events = folder / 'events.txt'
    events.write_text('256 n 60 127\n512 n 61 127\n768 n 62 127\n')
    output = folder / 'output.f32'
    subprocess.run(
        [probe, str(instrument), str(events), str(output)], check=True, timeout=120
    )
    audio = np.fromfile(output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(output.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')

    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    for onset, expected in ((256, (1, 0)), (512, (1, 1)), (768, (2, 1))):
        np.testing.assert_allclose(
            audio[onset + 64 : onset + 128],
            np.broadcast_to(level * np.asarray(expected), (64, 2)),
            rtol=0,
            atol=2 * harness.PCM_ERROR,
        )
