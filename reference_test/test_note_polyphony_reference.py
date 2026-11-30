import subprocess
from pathlib import Path

import harness
import mido
import numpy as np
import pytest
import soundfile
from enge import midi, sample_instrument
from enge.performance import MidiConverter
from middy.messages import NoteOn
from ufor.assets import RelativeFileLocation
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('selfmask', 'limit', 'last_velocity', 'after_quiet', 'after_last'),
    [
        ('default', 1, 72, (0.15625, 0.1875), (0.15625, 0.375)),
        ('on', 1, 72, (0.15625, 0.1875), (0.15625, 0.375)),
        ('off', 1, 72, (0.03125, 0.0625), (0.03125, 0.25)),
        ('on', 2, 127, (0.15625, 0.1875), (0.28125, 0.25)),
        ('off', 2, 127, (0.15625, 0.1875), (0.15625, 0.1875)),
    ],
    ids=['default', 'mask', 'oldest', 'quietest-victim', 'oldest-victim'],
)
def test_sfizz_note_polyphony_masks_by_velocity_or_age(
    selfmask: str,
    limit: int,
    last_velocity: int,
    after_quiet: tuple[float, float],
    after_last: tuple[float, float],
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    folder = output / f'note-polyphony-{selfmask}-{limit}'
    folder.mkdir()
    mask = '' if selfmask == 'default' else f' note_selfmask={selfmask}'
    (folder / 'instrument.sfz').write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0 loop_mode=loop_continuous '
        'loop_start=0 loop_end=1023 off_mode=normal ampeg_release=0\n'
        f'<group> group=1 note_polyphony={limit}{mask}\n'
        '<region> sample=other.wav key=61\n'
        '<region> sample=high.wav key=60 lovel=100\n'
        '<region> sample=low.wav key=60 hivel=40\n'
        '<region> sample=middle.wav key=60 lovel=41 hivel=99\n'
        '<group> group=2\n'
        '<region> sample=sister.wav key=60 lovel=100\n'
    )
    for name, levels in (
        ('other', (0.03125, 0)),
        ('high', (0.125, 0)),
        ('low', (0, 0.0625)),
        ('middle', (0, 0.25)),
        ('sister', (0, 0.125)),
    ):
        soundfile.write(
            folder / f'{name}.wav',
            np.tile(levels, (harness.RATE, 1)),
            harness.RATE,
            subtype='PCM_16',
        )
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    performance.add_track().extend(
        [
            mido.MetaMessage('set_tempo', tempo=500_000),
            mido.Message('note_on', note=61, velocity=127, time=100),
            mido.Message('note_on', note=60, velocity=127, time=200),
            mido.Message('note_on', note=60, velocity=32, time=200),
            mido.Message('note_on', note=60, velocity=last_velocity, time=200),
            mido.Message('control_change', control=1, value=127, time=200),
            mido.Message('note_off', note=61),
            mido.Message('note_off', note=60),
            mido.Message('note_off', note=60),
            mido.Message('note_off', note=60),
        ]
    )
    performance.save(folder / 'performance.mid')
    audio = harness.render_reference(executable, folder, 256)
    compiled = read(
        folder / 'instrument.sfz',
        note_polyphony_response='portable_release',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    assert compiled.binding is not None
    document = compiled.instrument
    converter = MidiConverter(
        source='note-polyphony-test', binding=compiled.binding, instrument=document
    )
    events = midi.read_midi(folder / 'performance.mid', converters=[converter]).parts[
        'main'
    ]
    actions = trace.prepare(document.body, events, seed=0).actions
    assert (
        sample_instrument.prepare_trace(document.body, events, seed=0).actions
        == actions
    )
    assets = {}
    for asset in document.assets:
        location = asset.location
        assert isinstance(location, RelativeFileLocation)
        assets[asset.name] = soundfile.read(folder / location.path, always_2d=True)[0]
    prepared = sample_instrument.prepare(document, assets)
    levels = ((0.15625, 0.125), after_quiet, after_last)
    windows = [slice(t * 25 + 3000, t * 25 + 4000) for t in (300, 500, 700)]
    # Measure after any stolen layers' release tails have ended.
    for window, expected in zip(windows, levels, strict=True):
        np.testing.assert_allclose(
            np.mean(audio[window], axis=0),
            np.asarray(expected) * harness.MASTER_GAIN,
            rtol=0.005,
            atol=harness.PCM_ERROR,
        )
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, harness.RATE
        )
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        for window in windows:
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                audio[window],
                rtol=0.005,
                atol=harness.PCM_ERROR,
            )


@pytest.mark.parametrize('selfmask', ['default', 'on', 'off'])
@pytest.mark.parametrize('other_ends', [False, True], ids=['ordered', 'reordered'])
def test_equal_velocity_mask_follows_player_storage_order_or_voice_age(
    selfmask: str,
    other_ends: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Equal-velocity note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'note-polyphony-tie-{request.node.callspec.id}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    mask = '' if selfmask == 'default' else f' note_selfmask={selfmask}'
    other_playback = 'end=1250' if other_ends else ''
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> amp_veltrack=0 pitch_keytrack=0 loop_mode=no_loop '
        'off_mode=normal ampeg_release=0\n'
        f'<region> sample=other.wav key=61 {other_playback}\n'
        f'<group> group=1 note_polyphony=2{mask}\n'
        '<region> sample=repeated.wav key=60\n'
    )
    first = np.array([0.125, 0])
    second = np.array([0, 0.125])
    third = np.array([0.0625, 0.0625])
    other = np.array([0.03125, -0.03125])
    held = np.array([0.03125, 0.03125])
    # One sample distinguishes the three simultaneous notes by their age.
    repeated = np.tile(held, (harness.RATE, 1))
    repeated[2600:2950] = third
    repeated[6700:7050] = second
    repeated[7200:7550] = first
    soundfile.write(folder / 'repeated.wav', repeated, harness.RATE, subtype='PCM_16')
    soundfile.write(
        folder / 'other.wav',
        np.tile(other, (harness.RATE, 1)),
        harness.RATE,
        subtype='PCM_16',
    )
    events = folder / 'events.txt'
    timeline = [(256, 61), (512, 60), (1024, 60), (5120, 60)]
    events.write_text(''.join(f'{t} n {k} 80\n' for t, k in timeline))
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')

    # Removing the earlier unrelated voice swaps the second eligible voice
    # forward in sfizz's active list. Masking sorts on velocity alone.
    differs = other_ends and selfmask != 'off'
    survivor = first if differs else second
    other_level = np.zeros(2) if other_ends else other
    gain = 10 ** (6 / 20) / 2
    # Settle the retiring level while all surviving source positions are
    # still inside the pinned player's preload.
    windows = [slice(1100, 1250), slice(2600, 2800), slice(7800, 8000)]
    early = [2 * held + other, 2 * held + other_level]
    for window, markers in zip(
        windows, [*early, survivor + third + other_level], strict=True
    ):
        np.testing.assert_allclose(
            np.mean(audio[window], axis=0),
            markers * gain * harness.MASTER_GAIN,
            rtol=0.005,
            atol=harness.PCM_ERROR,
        )

    compiled = read(
        sfz,
        note_polyphony_response='portable_release',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    assert compiled.binding is not None
    document = compiled.instrument
    converter = MidiConverter(
        source='note-polyphony-tie', binding=compiled.binding, instrument=document
    )
    actions = sample_instrument.prepare_trace(
        document.body,
        [
            e
            for i, (t, k) in enumerate(timeline)
            for e in converter.feed(
                NoteOn(channel=1, note=k, velocity=80), tick=t, ordinal=i
            )
        ],
        seed=0,
    ).actions
    assets = {}
    for asset in document.assets:
        location = asset.location
        assert isinstance(location, RelativeFileLocation)
        assets[asset.name] = soundfile.read(folder / location.path, always_2d=True)[0]
    prepared = sample_instrument.prepare(document, assets)
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, harness.RATE
        )
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        # A portable velocity tie always preserves onset ordering.
        for window, markers in zip(
            windows, [*early, second + third + other_level], strict=True
        ):
            np.testing.assert_allclose(
                np.mean(rendered[window], axis=0),
                markers * gain,
                rtol=0,
                atol=harness.PCM_ERROR,
            )
