from pathlib import Path

import harness
import mido
import numpy as np
import pytest
import soundfile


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
        ]
    )
    performance.save(folder / 'performance.mid')
    audio = harness.render_reference(executable, folder, 256)
    levels = ((0.15625, 0.125), after_quiet, after_last)
    for tick, expected in zip((300, 500, 700), levels, strict=True):
        # Measure after any stolen layers' release tails have ended.
        frames = audio[tick * 25 + 3000 : tick * 25 + 4000]
        np.testing.assert_allclose(
            np.mean(frames, axis=0),
            np.asarray(expected) * harness.MASTER_GAIN,
            rtol=0.005,
            atol=harness.PCM_ERROR,
        )
