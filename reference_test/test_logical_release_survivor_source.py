import subprocess
from itertools import pairwise
from pathlib import Path
from shutil import copyfile
from typing import Literal

import harness
import mido
import numpy as np
import pytest
import soundfile
from enge import midi, sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from middy.messages import ControlChange, NoteOff, NoteOn
from ufor.events import PerformanceEvent
from ufor.interface import ScoreReference
from ufor.samples import trace
from ufor.samples.enums import TriggerKind

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.polyphony import PolyphonyOverflow
from safaz.reader import read


@pytest.mark.parametrize(
    ('timeline', 'starts', 'pedal_opcodes'),
    [
        pytest.param(
            [
                (512, 'n', 60, 127),
                (768, 'c', 66, 127),
                (1024, 'n', 61, 127),
                (1280, 'f', 60, 0),
                (1536, 'f', 61, 0),
                (1792, 'c', 66, 0),
            ],
            ([1792], [1536]),
            '',
            id='captures-only-keys-down-at-press',
        ),
        pytest.param(
            [
                (512, 'n', 60, 127),
                (768, 'c', 66, 127),
                (1024, 'c', 66, 0),
                (2560, 'f', 60, 0),
            ],
            ([1024, 2560], []),
            '',
            id='pedal-up-dispatches-captured-key-still-down',
        ),
        pytest.param(
            [
                (512, 'n', 60, 127),
                (768, 'c', 66, 1),
                (1024, 'f', 60, 0),
                (1280, 'c', 66, 0),
            ],
            ([1280], []),
            '',
            id='default-threshold-is-one',
        ),
        pytest.param(
            [
                (512, 'n', 60, 127),
                (768, 'c', 66, 127),
                (1024, 'f', 60, 0),
                (1280, 'c', 64, 127),
                (1536, 'c', 66, 0),
                (1792, 'c', 64, 0),
            ],
            ([1792], []),
            '',
            id='sostenuto-up-transfers-release-to-sustain',
        ),
        pytest.param(
            [
                (512, 'n', 60, 127),
                (768, 'c', 66, 127),
                (1024, 'c', 64, 127),
                (1280, 'f', 60, 0),
                (1536, 'c', 64, 0),
                (1792, 'c', 66, 0),
            ],
            ([1792], []),
            '',
            id='sustain-up-leaves-sostenuto-capture',
        ),
        pytest.param(
            [
                (512, 'n', 60, 32),
                (768, 'c', 66, 127),
                (1024, 'f', 60, 0),
                (1280, 'c', 66, 0),
            ],
            ([1280], []),
            '',
            id='capture-includes-velocity-outside-release-range',
        ),
        pytest.param(
            [
                (512, 'n', 60, 127),
                (768, 'c', 66, 127),
                (1024, 'c', 67, 49),
                (1280, 'f', 60, 0),
                (2816, 'n', 60, 127),
                (3072, 'c', 67, 50),
                (3328, 'f', 60, 0),
                (3456, 'c', 64, 127),
                (3584, 'c', 65, 79),
                (3840, 'c', 67, 0),
                (4096, 'c', 64, 0),
                (4352, 'c', 65, 0),
                (5376, 'n', 60, 127),
                (5632, 'c', 67, 50),
                (5888, 'f', 60, 0),
                (6144, 'c', 65, 80),
                (6400, 'c', 67, 0),
                (6656, 'c', 65, 0),
            ],
            ([1280, 3840, 6656], []),
            'sostenuto_cc=67 sostenuto_lo=49.5 sustain_cc=65 sustain_lo=80.0000001 '
            'sostenuto_sw=on sustain_sw=on',
            id='shared-controller-and-pedal-thresholds',
        ),
    ],
)
def test_sostenuto_captures_release_keys_at_pedal_down(
    timeline: list[tuple[int, str, int, int]],
    starts: tuple[list[int], list[int]],
    pedal_opcodes: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / request.node.name
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0 trigger=release '
        f'loop_mode=one_shot rt_dead=on end=767 lovel=64 {pedal_opcodes}\n'
        '<region> sample=left.wav key=60\n'
        '<region> sample=right.wav key=61\n'
    )
    for channel, name in enumerate(('left.wav', 'right.wav')):
        audio = np.zeros((rate, 2))
        audio[:, channel] = 0.125
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    changes = np.diff(reference, axis=0, prepend=0)
    assert (
        tuple(np.flatnonzero(c > 100 * harness.PCM_ERROR).tolist() for c in changes.T)
        == starts
    )
    prepared, performance, reexport = _prepare_callback_sampler(sfz, timeline)
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    for backend in ('numpy', 'native', 'live'):
        rendered, _ = _render_release_callbacks(
            prepared, performance, backend, 256, timeline[-1][0]
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        changes = np.diff(rendered, axis=0, prepend=0)
        assert (
            tuple(
                np.flatnonzero(c > 100 * harness.PCM_ERROR).tolist() for c in changes.T
            )
            == starts
        )


@pytest.mark.parametrize(
    ('press', 'sustain', 'holds'),
    [
        pytest.param(1024, 'on', True, id='press-captures-started-attack'),
        pytest.param(256, 'on', False, id='attack-starts-after-press'),
        pytest.param(1024, 'off', False, id='attack-capture-depends-on-sustain-switch'),
    ],
)
def test_sostenuto_holds_only_a_captured_attack(
    press: int,
    sustain: str,
    holds: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / request.node.name
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    switch = ' sustain_sw=off' if sustain == 'off' else ''
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=attack.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        f'loop_mode=loop_continuous loop_start=0 loop_end=3999{switch}\n'
    )
    soundfile.write(folder / 'attack.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    released, pedal_up = 4096, 8192
    timeline = sorted(
        [
            (512, 'n', 60, 127),
            (press, 'c', 66, 127),
            (released, 'f', 60, 0),
            (pedal_up, 'c', 66, 0),
        ]
    )
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    assert np.min(reference[1024:released, 0]) > 100 * harness.PCM_ERROR
    held = reference[released + 3072 : pedal_up, 0]
    if holds:
        assert np.min(held) > 100 * harness.PCM_ERROR
    else:
        assert np.max(np.abs(held)) <= harness.PCM_ERROR
    assert np.max(np.abs(reference[pedal_up + 4096 :, 0])) <= harness.PCM_ERROR
    if sustain == 'off':
        disabled = read(
            sfz,
            logical_release_response='sfizz_callback',
            sostenuto_response='sfizz_default',
            midi_binding=SfzMidiBindingRequest(
                instrument=ScoreReference(path='instrument.toml'),
                part='main',
                repeated_key_release='oldest',
            ),
        )
        assert any(i.location.opcode == 'sustain_sw' for i in disabled.unimplemented)
        return
    prepared, performance, reexport = _prepare_callback_sampler(sfz, timeline)
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    window = slice(released + 3072, pedal_up)
    for backend in ('numpy', 'native', 'live'):
        rendered, _ = _render_release_callbacks(
            prepared, performance, backend, 256, pedal_up
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rendered[window] * harness.MASTER_GAIN,
            reference[window],
            atol=2 * harness.PCM_ERROR,
            rtol=0,
        )
        assert np.max(np.abs(rendered[pedal_up + 4096 :, 0])) <= harness.PCM_ERROR


def test_sostenuto_retains_the_velocity_captured_before_a_same_key_retrigger(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / 'sostenuto-retriggered-key'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=release.wav key=60 pitch_keytrack=0 amp_veltrack=100 '
        'trigger=release rt_dead=on loop_mode=one_shot end=767\n'
    )
    soundfile.write(
        folder / 'release.wav', np.full(rate, 0.125), rate, subtype='PCM_16'
    )
    timeline = [
        (512, 'n', 60, 64),
        (768, 'f', 60, 0),
        (2560, 'n', 60, 112),
        (2816, 'f', 60, 0),
        (4352, 'n', 60, 64),
        (4608, 'c', 66, 127),
        (4864, 'n', 60, 112),
        (5120, 'f', 60, 0),
        (5376, 'c', 66, 0),
        (6656, 'f', 60, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    starts = [768, 2816, 5376, 6656]
    signal = reference[:, 0]
    assert (
        np.flatnonzero(np.diff(signal, prepend=0) > 100 * harness.PCM_ERROR).tolist()
        == starts
    )
    windows = [slice(t + 64, t + 256) for t in starts]
    levels = [float(np.mean(signal[w])) for w in windows]
    assert levels[1] > 2 * levels[0]
    np.testing.assert_allclose(levels[2:], levels[:2], atol=harness.PCM_ERROR, rtol=0)

    prepared, performance, reexport = _prepare_callback_sampler(sfz, timeline)
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    for backend in ('numpy', 'native', 'live'):
        rendered, releases = _render_release_callbacks(
            prepared, performance, backend, 256, starts[-1]
        )
        assert releases == starts
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        for window in windows:
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                reference[window],
                atol=2 * harness.PCM_ERROR,
                rtol=0,
            )


@pytest.mark.parametrize('pairing', ['oldest', 'newest'])
@pytest.mark.parametrize(
    ('pedal_cc', 'held'),
    [(None, (False, False)), (64, (True, True)), (66, (True, False))],
    ids=['unheld', 'sustain', 'sostenuto'],
)
def test_sostenuto_latch_is_per_attack_for_retriggered_keys(
    pairing: Literal['oldest', 'newest'],
    pedal_cc: int | None,
    held: tuple[bool, bool],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'pedal-retriggered-attacks-{pedal_cc}-{pairing}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> key=60 amp_veltrack=0 pitch_keytrack=0 '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        '<region> sample=left.wav hivel=63\n'
        '<region> sample=right.wav lovel=64\n'
    )
    for channel, name in enumerate(('left.wav', 'right.wav')):
        audio = np.zeros((rate, 2))
        audio[:, channel] = 0.125
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    events = folder / 'events.txt'
    timeline = [
        (512, 'n', 60, 32),
        (1536, 'n', 60, 96),
        (4096, 'f', 60, 0),
        (12288, 'f', 60, 0),
    ]
    if pedal_cc is not None:
        timeline.extend([(1024, 'c', pedal_cc, 127), (8192, 'c', pedal_cc, 0)])
        timeline.sort()
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    assert np.min(reference[2048:4096]) > 100 * harness.PCM_ERROR
    available = np.max(np.abs(reference[7168:8192]), axis=0)
    np.testing.assert_array_equal(available > harness.PCM_ERROR, held)
    assert np.max(np.abs(reference[11264:12288])) <= harness.PCM_ERROR

    prepared, performance, reexport = _prepare_callback_sampler(
        sfz,
        timeline,
        release_pairing=pairing,
        sostenuto_response='sfizz_default' if pedal_cc == 66 else 'diagnose',
    )
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    window = slice(7168, 8192)
    for backend in ('numpy', 'native', 'live'):
        rendered, _ = _render_release_callbacks(
            prepared, performance, backend, 256, timeline[-1][0]
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rendered[window] * harness.MASTER_GAIN,
            reference[window],
            atol=2 * harness.PCM_ERROR,
            rtol=0,
        )
        assert np.max(np.abs(rendered[11264:12288])) <= harness.PCM_ERROR


@pytest.mark.parametrize(
    ('pedal', 'eligible'), [('none', True), ('sustain', True), ('none', False)]
)
def test_logical_release_dispatches_chokes_at_physical_note_off(
    pedal: str,
    eligible: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'release-choke-{pedal}-{eligible}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        f'<region> sample=attack.wav key={60 if eligible else 61} '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        '<region> sample=witness.wav key=67 off_by=10 off_mode=fast '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        '<region> sample=release.wav key=60 end=1999 '
        'trigger=release loop_mode=one_shot group=10\n'
    )
    samples = {
        'attack.wav': np.zeros((rate, 2)),
        'witness.wav': np.column_stack((np.zeros(rate), np.full(rate, 0.125))),
        'release.wav': np.column_stack((np.full(rate, 0.125), np.zeros(rate))),
    }
    for name, audio in samples.items():
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    tick = 8192
    timeline = [(0, 'c', 64, 127)] if pedal == 'sustain' else []
    timeline.extend([(512, 'n', 67, 100), (768, 'n', 60, 100)])
    if pedal == 'sustain':
        timeline.extend([(4096, 'f', 60, 0), (tick, 'c', 64, 0)])
    else:
        timeline.append((tick, 'f', 60, 0))
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    assert np.min(reference[1024:tick, 1]) > 100 * harness.PCM_ERROR
    tail = reference[tick + 128 : tick + 1024, 0]
    witness = reference[tick + 4096 :, 1]
    if eligible:
        assert np.min(tail) > 100 * harness.PCM_ERROR
    else:
        assert np.max(np.abs(tail)) <= harness.PCM_ERROR
    if eligible and pedal == 'none':
        assert np.max(np.abs(witness)) <= harness.PCM_ERROR
    else:
        assert np.min(witness) > 100 * harness.PCM_ERROR

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    compiled = read(
        sfz,
        logical_release_response='sfizz_callback',
        timed_choke_response='portable_captured',
        midi_binding=binding,
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    assert compiled.instrument.body.suppress_delayed_release_chokes
    exported = write(
        compiled.instrument,
        midi_binding=compiled.binding,
        logical_release_response='sfizz_callback',
        timed_choke_response='portable_captured',
    )
    assert exported.complete, exported.unimplemented
    reexport = folder / 'roundtrip.sfz'
    reexport.write_text(exported.contents)
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    converter = MidiConverter(
        source='reference-test',
        binding=compiled.binding,
        instrument=compiled.instrument,
    )
    performance = _convert_timeline(converter, timeline)
    prepared = sample_instrument.prepare(
        compiled.instrument,
        {
            a.name: samples[Path(a.location.path).name]
            for a in compiled.instrument.assets
        },
    )
    for backend in ('numpy', 'native', 'live'):
        rendered, releases = _render_release_callbacks(
            prepared, performance, backend, 256, tick
        )
        assert releases == ([tick] if eligible else [])
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        for window in (
            (slice(tick + 128, tick + 1024), 0),
            (slice(tick + 4096, rate), 1),
        ):
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                reference[:rate][window],
                atol=2 * harness.PCM_ERROR,
                rtol=0,
            )


@pytest.mark.parametrize(
    ('choke_message', 'pedal'),
    [
        ('n', 'none'),
        ('c', 'none'),
        ('n', 'sustain'),
        ('n', 'sostenuto'),
        ('n', 'transfer'),
    ],
    ids=['note', 'controller', 'sustained-note', 'sostenuto-note', 'pedal-transfer'],
)
def test_choke_dispatches_release_without_releasing_the_key(
    choke_message: str,
    pedal: Literal['none', 'sustain', 'sostenuto', 'transfer'],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'attack-choke-release-{choke_message}-{pedal}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    trigger = 'key=67' if choke_message == 'n' else 'key=-1 on_locc20=64 on_hicc20=127'
    pedal_held = pedal != 'none'
    release_mode = 'rt_dead=on' if pedal_held else ''
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=attack.wav key=60 off_by=10 off_mode=fast '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        f'<region> sample=choke.wav {trigger} group=10 loop_mode=one_shot\n'
        '<region> sample=release.wav key=60 lovel=90 hivel=99 end=511 '
        f'trigger=release loop_mode=one_shot {release_mode}\n'
        '<region> sample=release_key.wav key=60 lovel=90 hivel=99 end=511 '
        'trigger=release_key loop_mode=one_shot\n'
    )
    silent = np.zeros(rate)
    signal = np.full(rate, 0.125)
    samples = {
        'attack.wav': np.column_stack((silent, signal)),
        'choke.wav': np.column_stack((silent, silent)),
        'release.wav': np.column_stack((signal, silent)),
        'release_key.wav': np.column_stack((silent, -2 * signal)),
    }
    for name, audio in samples.items():
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    choke_tick = 4096
    pedal_up = 8192
    note_off = 12288
    choke_number = 67 if choke_message == 'n' else 20
    timeline = [(512, 'n', 60, 93)]
    control = 64 if pedal == 'sustain' else 66
    if pedal_held:
        timeline.append((1024, 'c', control, 127))
    timeline.append((choke_tick, choke_message, choke_number, 100))
    if pedal == 'transfer':
        timeline.extend(
            [(5120, 'c', 64, 127), (6144, 'c', 66, 0), (pedal_up, 'c', 64, 0)]
        )
    elif pedal_held:
        timeline.append((pedal_up, 'c', control, 0))
    timeline.append((note_off, 'f', 60, 5))
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    audible = 100 * harness.PCM_ERROR
    assert np.min(reference[1024:choke_tick, 1]) > audible
    assert np.max(np.abs(reference[:choke_tick, 0])) <= harness.PCM_ERROR
    tails = reference[choke_tick + 128 : choke_tick + 384]
    if choke_message == 'n' and not pedal_held:
        assert np.min(tails[:, 0]) > audible
    else:
        assert np.max(np.abs(tails[:, 0])) <= harness.PCM_ERROR
    if choke_message == 'n':
        assert np.max(tails[:, 1]) < -audible
    else:
        assert np.min(tails[:, 1]) >= -harness.PCM_ERROR
    delayed = reference[pedal_up + 128 : pedal_up + 384]
    later = reference[note_off + 128 : note_off + 384]
    if pedal_held:
        assert np.min(delayed[:, 0]) > audible
        assert np.min(later[:, 0]) > audible
    else:
        assert np.max(np.abs(delayed)) <= harness.PCM_ERROR
        assert np.max(np.abs(later[:, 0])) <= harness.PCM_ERROR
    assert np.max(np.abs(reference[pedal_up + 1024 : note_off])) <= harness.PCM_ERROR
    assert np.max(later[:, 1]) < -audible

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    sostenuto_response: Literal['diagnose', 'sfizz_default'] = (
        'sfizz_default' if control == 66 and pedal_held else 'diagnose'
    )
    compiled = read(
        sfz,
        logical_release_response='sfizz_callback',
        release_key_response='sfizz_live',
        controller_trigger_response='sfizz_changes',
        timed_choke_response='portable_captured',
        sostenuto_response=sostenuto_response,
        midi_binding=binding,
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    exported = write(
        compiled.instrument,
        logical_release_response='sfizz_callback',
        release_key_response='sfizz_live',
        controller_trigger_response='sfizz_changes',
        timed_choke_response='portable_captured',
        sostenuto_response=sostenuto_response,
        midi_binding=compiled.binding,
    )
    assert exported.complete, exported.unimplemented
    reexport = folder / 'roundtrip.sfz'
    reexport.write_text(exported.contents)
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )

    converter = MidiConverter(
        source='reference-test',
        binding=compiled.binding,
        instrument=compiled.instrument,
    )
    performance = _convert_timeline(converter, timeline)
    prepared = sample_instrument.prepare(
        compiled.instrument,
        {
            a.name: samples[Path(a.location.path).name]
            for a in compiled.instrument.assets
        },
    )
    expected = [choke_tick] if choke_message == 'n' else []
    if pedal_held:
        expected = [pedal_up, note_off]
    for backend in ('numpy', 'native', 'live'):
        rendered, releases = _render_release_callbacks(
            prepared, performance, backend, 256, pedal_up if pedal_held else note_off
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        assert releases == expected
        for window in (
            (slice(choke_tick + 128, choke_tick + 384), 0),
            (slice(choke_tick + 384, choke_tick + 480), 1),
            slice(pedal_up + 128, pedal_up + 384),
            slice(note_off + 128, note_off + 384),
        ):
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                reference[window],
                atol=2 * harness.PCM_ERROR,
                rtol=0,
            )


def test_note_choke_dispatches_chained_release_layers(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / 'chained-note-chokes'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=left.wav key=60 off_by=1 off_mode=fast '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        '<region> sample=right.wav key=61 off_by=2 off_mode=fast '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        '<region> sample=silent.wav key=67 group=1 loop_mode=one_shot\n'
        '<region> sample=silent.wav key=60 group=2 trigger=release '
        'end=511 loop_mode=one_shot\n'
        '<region> sample=tail.wav key=61 group=1 trigger=release '
        'end=511 loop_mode=one_shot\n'
    )
    silent = np.zeros(rate)
    signal = np.full(rate, 0.125)
    for name, audio in (
        ('left.wav', np.column_stack((signal, silent))),
        ('right.wav', np.column_stack((silent, signal))),
        ('silent.wav', np.column_stack((silent, silent))),
        ('tail.wav', np.column_stack((-signal, -signal))),
    ):
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    tick = 4096
    timeline = [(512, 'n', 60, 100), (768, 'n', 61, 110), (tick, 'n', 67, 120)]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    audible = 100 * harness.PCM_ERROR
    window = slice(tick + 384, tick + 480)
    assert np.min(reference[1024:tick]) > audible
    assert np.max(reference[window]) < -audible
    assert np.max(np.abs(reference[tick + 1024 :])) <= harness.PCM_ERROR

    prepared, performance, reexport = _prepare_callback_sampler(
        sfz, timeline, timed_choke_response='portable_captured'
    )
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    for backend in ('numpy', 'native', 'live'):
        rendered, releases = _render_release_callbacks(
            prepared, performance, backend, 256, tick
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        assert releases == [tick, tick]
        np.testing.assert_allclose(
            rendered[window] * harness.MASTER_GAIN,
            reference[window],
            atol=2 * harness.PCM_ERROR,
            rtol=0,
        )
        assert np.max(np.abs(rendered[tick + 1024 :])) <= harness.PCM_ERROR


@pytest.mark.parametrize(
    ('still_allocated', 'choke_message'),
    [(True, 'n'), (False, 'n'), (True, 'c')],
    ids=['still-fading', 'already-finished', 'controller-still-fading'],
)
def test_choke_reaches_only_allocated_attacks_in_release(
    still_allocated: bool,
    choke_message: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'choke-during-release-{still_allocated}-{choke_message}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    playback = (
        'loop_mode=loop_continuous loop_start=0 loop_end=3999'
        if still_allocated
        else 'end=2047 loop_mode=no_loop'
    )
    trigger = 'key=67' if choke_message == 'n' else 'key=-1 on_locc20=64 on_hicc20=127'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=attack.wav key=60 off_by=1 off_mode=fast ampeg_release=2 '
        f'{playback}\n'
        f'<region> sample=silent.wav {trigger} group=1 loop_mode=one_shot\n'
        '<region> sample=tail.wav key=60 trigger=release end=511 loop_mode=one_shot\n'
    )
    silent = np.zeros(rate)
    signal = np.full(rate, 0.125)
    for name, audio in (
        ('attack.wav', np.column_stack((silent, signal))),
        ('silent.wav', np.column_stack((silent, silent))),
        ('tail.wav', np.column_stack((signal, silent))),
    ):
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    note_off = 2048
    choke = 4096
    choke_number = 67 if choke_message == 'n' else 20
    timeline = [
        (512, 'n', 60, 100),
        (note_off, 'f', 60, 0),
        (choke, choke_message, choke_number, 110),
    ]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    audible = 100 * harness.PCM_ERROR
    natural_tail = slice(3072, choke)
    original_release = slice(note_off + 128, note_off + 384)
    choke_release = slice(choke + 128, choke + 384)
    assert np.min(reference[original_release, 0]) > audible
    if still_allocated:
        assert np.min(reference[natural_tail, 1]) > audible
    else:
        assert np.max(np.abs(reference[natural_tail, 1])) <= harness.PCM_ERROR
    dispatches_release = still_allocated and choke_message == 'n'
    if dispatches_release:
        assert np.min(reference[choke_release, 0]) > audible
    else:
        assert np.max(np.abs(reference[choke_release, 0])) <= harness.PCM_ERROR
    assert np.max(np.abs(reference[choke + 1024 :, 1])) <= harness.PCM_ERROR

    prepared, performance, reexport = _prepare_callback_sampler(
        sfz,
        timeline,
        timed_choke_response='portable_captured',
        controller_trigger_response='sfizz_changes',
    )
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    for backend in ('numpy', 'native', 'live'):
        rendered, releases = _render_release_callbacks(
            prepared, performance, backend, 256, choke
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        assert releases == ([note_off, choke] if dispatches_release else [note_off])
        for window in (original_release, choke_release):
            np.testing.assert_allclose(
                rendered[window, 0] * harness.MASTER_GAIN,
                reference[window, 0],
                atol=2 * harness.PCM_ERROR,
                rtol=0,
            )
        assert np.max(np.abs(rendered[choke + 1024 :, 1])) <= harness.PCM_ERROR


@pytest.mark.parametrize(
    ('trigger', 'sustain'),
    [('release', False), ('release_key', False), ('release', True)],
    ids=['release', 'release-key', 'release-at-pedal-up'],
)
def test_release_layer_pool_keeps_the_evicted_layers_envelope(
    trigger: str,
    sustain: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'release-pool-{trigger}-{sustain}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=silent.wav lokey=60 hikey=62 ampeg_release=0\n'
        f'<group> group=1 polyphony=1 off_mode=normal trigger={trigger} '
        'loop_mode=one_shot ampeg_release=0.1\n'
        '<region> sample=left.wav key=60\n'
        '<region> sample=right.wav key=61\n'
        '<region> sample=left.wav key=62\n'
    )
    silent = np.zeros(rate)
    signal = np.full(rate, 0.125)
    for name, audio in (
        ('silent.wav', np.column_stack((silent, silent))),
        ('left.wav', np.column_stack((signal, silent))),
        ('right.wav', np.column_stack((silent, signal))),
    ):
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    releases = [2048, 4096, 6144]
    timeline = [
        (512, 'n', 60, 100),
        (768, 'n', 61, 100),
        (1024, 'n', 62, 100),
        (releases[0], 'f', 60, 0),
    ]
    if sustain:
        timeline.extend(
            [(3072, 'c', 64, 127), (3584, 'f', 61, 0), (releases[1], 'c', 64, 0)]
        )
    else:
        timeline.append((releases[1], 'f', 61, 0))
    timeline.append((releases[2], 'f', 62, 0))
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, 256)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    audible = 100 * harness.PCM_ERROR
    for cut, old_channel in zip(releases[1:], (0, 1), strict=True):
        fading = reference[cut + 128 : cut + 512, old_channel]
        assert fading[0] > fading[-1] > audible
        assert np.min(reference[cut + 128 : cut + 512, 1 - old_channel]) > audible

    prepared, performance, reexport = _prepare_callback_sampler(
        sfz,
        timeline,
        release_key_response='sfizz_live',
        polyphony_overflow='oldest_release',
    )
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, 256), reference
    )
    windows = (slice(4224, 4608), slice(6272, 6656), slice(12288, 13312))
    for backend in ('numpy', 'native', 'live'):
        rendered, _ = _render_release_callbacks(
            prepared, performance, backend, 256, releases[-1]
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        for window in windows:
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                reference[window],
                atol=3 * harness.PCM_ERROR,
                rtol=0,
            )


@pytest.mark.parametrize('pedal', ['none', 'sustain'])
@pytest.mark.parametrize(
    ('block', 'pitch_cc', 'sounds'),
    [
        pytest.param(64, None, False, id='short-callback'),
        pytest.param(2048, None, True, id='long-callback'),
        pytest.param(256, 0, True, id='unmodulated-traversal'),
        pytest.param(256, 127, False, id='accelerated-traversal'),
    ],
)
def test_logical_release_checks_attack_retirement_at_callback_boundary(
    block: int,
    pitch_cc: int | None,
    sounds: bool,
    pedal: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact event timing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'release-attack-retirement-{block}-{pitch_cc}-{pedal}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    end = 621 if pitch_cc is None else 2047
    modulation = '' if pitch_cc is None else ' pitch_oncc1=1200'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        f'<region> sample=attack.wav key=60 end={end} loop_mode=one_shot{modulation}\n'
        '<region> sample=release.wav key=60 end=1999 '
        'trigger=release loop_mode=one_shot rt_dead=off\n'
    )
    for name, channel in [('attack', 0), ('release', 1)]:
        audio = np.zeros((rate, 2))
        audio[:, channel] = 0.125
        soundfile.write(folder / f'{name}.wav', audio, rate, subtype='PCM_16')
    # The attack's terminal fade includes sfizz's 50 ms fade below -80 dB.
    # The short callbacks finish it before the event. The long callback
    # spans both the end of that fade and the release event.
    onset = 4096
    tick = 7680 if pitch_cc is None else 8448
    events = folder / 'events.txt'
    timeline = (
        [
            (0, 'c', 64, 127),
            (onset, 'n', 60, 100),
            (onset + 256, 'f', 60, 0),
            (tick, 'c', 64, 0),
        ]
        if pedal == 'sustain'
        else [(onset, 'n', 60, 100), (tick, 'f', 60, 0)]
    )
    if pitch_cc is not None:
        timeline.append((onset + 512, 'c', 1, pitch_cc))
        timeline.sort()
    events.write_text(
        ''.join(f'{t} {m} {number} {value}\n' for t, m, number, value in timeline)
    )
    reference = _release_probe(probe, sfz, events, block)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    assert np.min(reference[onset + 32 : onset + 256, 0]) > 100 * harness.PCM_ERROR
    assert np.max(np.abs(reference[tick:, 0])) <= harness.PCM_ERROR
    assert np.max(np.abs(reference[:tick, 1])) <= harness.PCM_ERROR
    if sounds:
        assert np.min(reference[tick : tick + 256, 1]) > 100 * harness.PCM_ERROR
    else:
        assert np.max(np.abs(reference[tick:, 1])) <= harness.PCM_ERROR

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    compiled = read(
        sfz,
        logical_release_response='sfizz_callback',
        pitch_cc_response='portable_ramp',
        sample_end_response='portable_hold',
        midi_binding=binding,
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    exported = write(
        compiled.instrument,
        midi_binding=compiled.binding,
        logical_release_response='sfizz_callback',
        sample_end_response='portable_hold',
    )
    assert exported.complete, exported.unimplemented
    reexport = folder / 'roundtrip.sfz'
    reexport.write_text(exported.contents)
    restored = read(
        reexport,
        logical_release_response='sfizz_callback',
        pitch_cc_response='portable_ramp',
        sample_end_response='portable_hold',
        midi_binding=binding,
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == compiled.instrument.body
    np.testing.assert_array_equal(
        _release_probe(probe, reexport, events, block), reference
    )
    converter = MidiConverter(
        source='reference-test',
        binding=restored.binding,
        instrument=restored.instrument,
    )
    performance = _convert_timeline(converter, timeline)
    prepared = sample_instrument.prepare(
        restored.instrument,
        {
            a.name: soundfile.read(folder / Path(a.location.path).name, always_2d=True)[
                0
            ]
            for a in restored.instrument.assets
        },
    )
    for backend in ('numpy', 'native', 'live'):
        rendered, releases = _render_release_callbacks(
            prepared, performance, backend, block, tick
        )
        assert releases == ([tick] if sounds else [])
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rendered[tick : tick + 256, 1] * harness.MASTER_GAIN,
            reference[tick : tick + 256, 1],
            atol=2 * harness.PCM_ERROR,
            rtol=0,
        )


@pytest.mark.parametrize('pedal', ['none', 'sustain'])
@pytest.mark.parametrize('dead', ['off', 'on'])
def test_logical_release_rt_dead_without_an_attack(
    dead: str,
    pedal: str,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    source, executable, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'logical-release-rt-dead-{dead}-{pedal}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=release.wav key=60 end=1999 '
        f'trigger=release loop_mode=one_shot rt_dead={dead}\n'
    )
    audio = np.zeros((rate, 2))
    audio[:2000, 0] = 0.125
    soundfile.write(folder / 'release.wav', audio, rate, subtype='PCM_16')
    sustain = 127 if pedal == 'sustain' else 0
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    performance.add_track().extend(
        [
            mido.MetaMessage('set_tempo', tempo=500_000),
            mido.Message('control_change', control=64, value=sustain),
            mido.Message('note_on', note=60, velocity=100, time=100),
            mido.Message('note_off', note=60, time=400),
            mido.Message('control_change', control=64, value=0, time=300),
            mido.Message('control_change', control=1, value=0, time=1200),
        ]
    )
    performance.save(folder / 'performance.mid')
    reference = harness.render_reference(executable, folder, 256)
    assert len(reference) >= rate
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    compiled = read(
        sfz, logical_release_response='sfizz_note_off', midi_binding=binding
    )
    if dead == 'off':
        assert np.max(np.abs(reference)) <= harness.PCM_ERROR
        assert [i.location.opcode for i in compiled.unimplemented] == ['rt_dead']
        return

    tick = (800 if sustain else 500) * 25
    window = slice(tick + 64, tick + 512)
    assert np.max(np.abs(reference[: tick - 64])) <= harness.PCM_ERROR
    assert np.min(reference[window, 0]) > 100 * harness.PCM_ERROR
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    document = compiled.instrument
    assert document.body.slots[0].logical_release_without_attack
    assert not write(document, midi_binding=compiled.binding).complete
    exported = write(
        document,
        midi_binding=compiled.binding,
        logical_release_response='sfizz_note_off',
    )
    assert exported.complete, exported.unimplemented
    roundtrip = folder / 'roundtrip'
    roundtrip.mkdir()
    reexport = roundtrip / 'instrument.sfz'
    reexport.write_text(exported.contents)
    copyfile(folder / 'release.wav', roundtrip / 'release.wav')
    copyfile(folder / 'performance.mid', roundtrip / 'performance.mid')
    restored = read(
        reexport, logical_release_response='sfizz_note_off', midi_binding=binding
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == document.body
    np.testing.assert_allclose(
        harness.render_reference(executable, roundtrip, 256),
        reference,
        atol=2 * harness.PCM_ERROR,
        rtol=0,
    )
    converter = MidiConverter(
        source='reference-test',
        binding=restored.binding,
        instrument=restored.instrument,
    )
    events = midi.read_midi(
        roundtrip / 'performance.mid', converters=[converter]
    ).parts['main']
    prepared = sample_instrument.prepare(
        restored.instrument, {restored.instrument.assets[0].name: audio}
    )
    actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
    assert actions == trace.prepare(restored.instrument.body, events, seed=0).actions
    assert [a.tick for a in actions if isinstance(a, trace.VoiceStart)] == [tick]
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, rate
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        assert np.max(np.abs(rendered[:tick])) <= harness.PCM_ERROR
        np.testing.assert_allclose(
            rendered[window] * harness.MASTER_GAIN,
            reference[window],
            atol=2 * harness.PCM_ERROR,
            rtol=0,
        )
    engine = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared)}, rate
    )
    live = np.empty((rate, 2))
    split = tick - 64
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    engine.advance_into({'sampler': head}, [], 0, split, live[:split])
    snapshot = engine.snapshot()
    engine.advance_into({'sampler': tail}, [], split, rate, live[split:])
    np.testing.assert_allclose(live, rendered, atol=harness.FLOAT_ERROR, rtol=0)
    engine.restore(snapshot)
    replay = np.empty_like(live[split:])
    engine.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, live[split:])
    soundfile.write(folder / 'live.wav', live, rate, subtype='FLOAT')


@pytest.mark.parametrize(
    ('key', 'velocity', 'compatible'),
    [(61, 127, True), (62, 127, False), (61, 32, False)],
    ids=['compatible', 'outside-key-range', 'outside-velocity-range'],
)
@pytest.mark.parametrize('pedal', ['sustain', 'sostenuto', 'transferred'])
def test_logical_release_checks_another_surviving_attack(
    key: int,
    velocity: int,
    compatible: bool,
    pedal: str,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    source, executable, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'logical-release-survivor-{pedal}-{key}-{velocity}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=attack.wav key=60 end=3999 loop_mode=no_loop\n'
        '<region> sample=survivor.wav lokey=61 hikey=62 '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        '<region> sample=release.wav lokey=60 hikey=61 lovel=64 '
        'end=1999 trigger=release loop_mode=one_shot\n'
    )
    # Each active sample window fits entirely within the sfizz preload.
    samples = {}
    for name, channel, frames in (
        ('attack.wav', 0, 4000),
        ('survivor.wav', 1, 4000),
        ('release.wav', 0, 2000),
    ):
        audio = np.zeros((rate, 2))
        audio[:frames, channel] = 0.125
        path = folder / name
        soundfile.write(path, audio, rate, subtype='PCM_16')
        samples[name] = soundfile.read(path, always_2d=True)[0]

    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    track = performance.add_track()
    track.append(mido.MetaMessage('set_tempo', tempo=500_000))
    timeline = [
        (100, mido.Message('note_on', note=60, velocity=127)),
        (400, mido.Message('note_on', note=key, velocity=velocity)),
        (600, mido.Message('note_off', note=60)),
        (2400, mido.Message('note_off', note=key)),
        (2500, mido.Message('control_change', control=1, value=0)),
    ]
    if pedal == 'sustain':
        timeline.append((0, mido.Message('control_change', control=64, value=127)))
    else:
        timeline.append((200, mido.Message('control_change', control=66, value=127)))
    if pedal == 'transferred':
        timeline.extend(
            [
                (650, mido.Message('control_change', control=64, value=127)),
                (700, mido.Message('control_change', control=66, value=0)),
            ]
        )
    timeline.append(
        (
            800,
            mido.Message(
                'control_change', control=66 if pedal == 'sostenuto' else 64, value=0
            ),
        )
    )
    previous = 0
    for tick, message in sorted(timeline, key=lambda event: event[0]):
        track.append(message.copy(time=tick - previous))
        previous = tick
    path = folder / 'performance.mid'
    performance.save(path)
    pedal_up = 800 * 25
    attack = slice(100 * 25 + 64, 100 * 25 + 512)
    exhausted = slice(400 * 25 + 64, pedal_up - 64)
    release = slice(pedal_up + 64, pedal_up + 512)
    reference = harness.render_reference(executable, folder, 256)
    assert len(reference) >= rate
    assert np.min(reference[attack, 0]) > 100 * harness.PCM_ERROR
    assert np.max(np.abs(reference[exhausted, 0])) <= harness.PCM_ERROR
    assert np.min(reference[exhausted, 1]) > 100 * harness.PCM_ERROR
    assert np.min(reference[release, 1]) > 100 * harness.PCM_ERROR
    if compatible:
        assert np.min(reference[release, 0]) > 100 * harness.PCM_ERROR
    else:
        assert np.max(np.abs(reference[release, 0])) <= harness.PCM_ERROR

    compiled = read(
        sfz,
        logical_release_response='sfizz_callback',
        sostenuto_response='diagnose' if pedal == 'sustain' else 'sfizz_default',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None
    assert compiled.binding is not None
    document = compiled.instrument
    converter = MidiConverter(
        source='reference-test', binding=compiled.binding, instrument=document
    )
    events = midi.read_midi(path, converters=[converter]).parts['main']
    with pytest.raises(ValueError, match='requires renderer callback voice state'):
        sample_instrument.prepare_trace(document.body, events, seed=0)
    prepared = sample_instrument.prepare(
        document, {a.name: samples[Path(a.location.path).name] for a in document.assets}
    )
    for backend in ('numpy', 'native', 'live'):
        audio, releases = _render_release_callbacks(
            prepared, events, backend, 256, pedal_up
        )
        assert releases == ([pedal_up] if compatible else [])
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        assert np.max(np.abs(audio[exhausted, 0])) <= harness.PCM_ERROR
        np.testing.assert_allclose(
            audio[release] * harness.MASTER_GAIN,
            reference[release],
            rtol=0,
            atol=2 * harness.PCM_ERROR,
        )


def _prepare_callback_sampler(
    sfz: Path,
    timeline: list[tuple[int, str, int, int]],
    *,
    release_pairing: Literal['oldest', 'newest'] = 'oldest',
    sostenuto_response: Literal['diagnose', 'sfizz_default'] = 'sfizz_default',
    timed_choke_response: Literal['diagnose', 'portable_captured'] = 'diagnose',
    controller_trigger_response: Literal[
        'portable_message', 'sfizz_changes'
    ] = 'portable_message',
    release_key_response: Literal['diagnose', 'sfizz_live'] = 'diagnose',
    polyphony_overflow: PolyphonyOverflow = 'diagnose',
) -> tuple[sample_instrument.PreparedSampler, list[PerformanceEvent], Path]:
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release=release_pairing,
    )
    compiled = read(
        sfz,
        logical_release_response='sfizz_callback',
        sostenuto_response=sostenuto_response,
        timed_choke_response=timed_choke_response,
        controller_trigger_response=controller_trigger_response,
        release_key_response=release_key_response,
        polyphony_overflow=polyphony_overflow,
        midi_binding=binding,
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    exported = write(
        compiled.instrument,
        midi_binding=compiled.binding,
        logical_release_response='sfizz_callback',
        sostenuto_response=sostenuto_response,
        timed_choke_response=timed_choke_response,
        controller_trigger_response=controller_trigger_response,
        release_key_response=release_key_response,
        polyphony_overflow=polyphony_overflow,
    )
    assert exported.complete, exported.unimplemented
    reexport = sfz.with_name('roundtrip.sfz')
    reexport.write_text(exported.contents)
    restored = read(
        reexport,
        logical_release_response='sfizz_callback',
        sostenuto_response=sostenuto_response,
        timed_choke_response=timed_choke_response,
        controller_trigger_response=controller_trigger_response,
        release_key_response=release_key_response,
        polyphony_overflow=polyphony_overflow,
        midi_binding=binding,
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == compiled.instrument.body
    converter = MidiConverter(
        source='reference-test',
        binding=restored.binding,
        instrument=restored.instrument,
    )
    prepared = sample_instrument.prepare(
        restored.instrument,
        {
            a.name: soundfile.read(
                sfz.parent / Path(a.location.path).name, always_2d=True
            )[0]
            for a in restored.instrument.assets
        },
    )
    return prepared, _convert_timeline(converter, timeline), reexport


def _convert_timeline(
    converter: MidiConverter, timeline: list[tuple[int, str, int, int]]
) -> list[PerformanceEvent]:
    performance: list[PerformanceEvent] = []
    for frame, kind, number, value in timeline:
        message = (
            ControlChange(channel=1, controller=number, value=value)
            if kind == 'c'
            else NoteOn(channel=1, note=number, velocity=value)
            if kind == 'n'
            else NoteOff(channel=1, note=number, velocity=value)
        )
        performance.extend(converter.feed(message, tick=frame, ordinal=0))
    return performance


def _release_probe(probe: str, sfz: Path, events: Path, block: int) -> np.ndarray:
    preloaded = sfz.with_stem(f'{sfz.stem}-preloaded')
    preloaded.write_text(
        sfz.read_text().replace('<control>', '<control> hint_ram_based=1', 1)
    )
    path = sfz.with_suffix('.f32')
    subprocess.run(
        [probe, str(preloaded), str(events), str(path), '2', str(block)],
        check=True,
        timeout=120,
    )
    return np.fromfile(path, dtype=np.float32).reshape(-1, 2)


def _render_release_callbacks(
    prepared: sample_instrument.PreparedSampler,
    events: list[PerformanceEvent],
    backend: Literal['numpy', 'native', 'live'],
    block: int,
    release: int,
) -> tuple[np.ndarray, list[int]]:
    rate = harness.RATE
    engine = None
    if backend == 'live':
        source = sample_instrument.PersistentSampler(prepared)
        engine = NativeLiveEngine({'sampler': source}, rate)
    else:
        source = sample_instrument.OfflineSampler(prepared, backend)
    output = np.empty((rate, 2))
    checkpoint = None
    releases = []
    release_slots = {
        s.name
        for s in prepared.document.body.slots
        if s.trigger == TriggerKind.logical_release
    }
    boundaries = [*range(0, release + block, block), rate]
    for start, end in pairwise(boundaries):
        window = [e for e in events if start <= e.tick < end]
        prior = checkpoint
        actions, checkpoint = sample_instrument.prepare_trace_window(
            prepared,
            window,
            0,
            start,
            end,
            checkpoint=prior,
            callback_voices=source.callback_voices(),
        )
        releases.extend(
            a.tick
            for a in actions
            if isinstance(a, trace.VoiceStart) and a.template in release_slots
        )
        if engine is None:
            output[start:end] = source.advance([*actions], start, end)
        else:
            snapshot = engine.snapshot() if start <= release < end else None
            engine.advance_into({'sampler': actions}, [], start, end, output[start:end])
            if snapshot is not None:
                engine.restore(snapshot)
                replay, saved = sample_instrument.prepare_trace_window(
                    prepared,
                    window,
                    0,
                    start,
                    end,
                    checkpoint=prior,
                    callback_voices=source.callback_voices(),
                )
                assert replay == actions and saved == checkpoint
                audio = np.empty_like(output[start:end])
                engine.advance_into({'sampler': replay}, [], start, end, audio)
                np.testing.assert_array_equal(audio, output[start:end])
    return output, releases
