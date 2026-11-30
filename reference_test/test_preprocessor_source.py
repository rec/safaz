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


def test_sfizz_reads_directives_after_opcodes_and_in_sequence(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Inline directive qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'inline-directive-sequences'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source#define.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    instrument = folder / 'instrument.sfz'
    instrument.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=source#define.wav loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '#define $KEY 60\n'
        '<region> key=$KEY pan=-100\t#define $KEY 61 #define $CHILD_KEY 62\n'
        '<region> key=$KEY pan=100 #include "child.sfzh"#define $LAST 65 '
        '<region> key=$LAST pan=100\n'
    )
    (folder / 'child.sfzh').write_text(
        '<region> key=$CHILD_KEY pan=-100 #include "nested.sfzh" '
        '<region> key=$RETURN pan=-100\n'
    )
    (folder / 'nested.sfzh').write_text('#define $RETURN 64 <region> key=63 pan=100\n')
    keys = range(60, 66)
    onsets = [256 * i for i in range(1, 7)]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{tick} n {key} 127\n' for tick, key in zip(onsets, keys, strict=True))
    )
    output = folder / 'output.f32'
    subprocess.run(
        [probe, str(instrument), str(events), str(output)], check=True, timeout=120
    )
    audio = np.fromfile(output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(output.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')

    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    for i, tick in enumerate(onsets, 1):
        np.testing.assert_allclose(
            audio[tick + 64 : tick + 128],
            np.broadcast_to(level * np.asarray(((i + 1) // 2, i // 2)), (64, 2)),
            rtol=0,
            atol=2 * harness.PCM_ERROR,
        )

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
    assert [s.mapping.lowest_key for s in compiled.instrument.body.slots] == list(keys)
    assert [s.processing.pan for s in compiled.instrument.body.slots] == [-1, 1] * 3


def test_sfizz_uses_the_shortest_defined_macro_in_names_and_paths(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Macro qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'macro-opcode-names'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'tone1.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    instrument = folder / 'instrument.sfz'
    instrument.write_text(
        '#define $I child #define $I1 absent\n'
        '#define $A a #define $An wrong\n'
        '#define $STEM tone #define $STEM1 absent\n'
        '<control> set_cc7=127\n'
        '#include "$I1.sfzh"\n'
    )
    (folder / 'child1.sfzh').write_text(
        '<region> sample=$STEM1.wav key=60 p$An=-100 amp_veltrack=0 pitch_keytrack=0\n'
    )
    events = folder / 'events.txt'
    events.write_text('256 n 60 127\n')
    output = folder / 'output.f32'
    subprocess.run(
        [probe, str(instrument), str(events), str(output)], check=True, timeout=120
    )
    audio = np.fromfile(output, dtype=np.float32).reshape(-1, 2)
    soundfile.write(output.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    np.testing.assert_allclose(audio[320:384, 0], level, rtol=0, atol=harness.PCM_ERROR)
    np.testing.assert_allclose(audio[320:384, 1], 0, rtol=0, atol=harness.FLOAT_ERROR)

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
    (slot,) = compiled.instrument.body.slots
    assert slot.mapping.lowest_key == 60
    assert slot.processing.pan == -1
