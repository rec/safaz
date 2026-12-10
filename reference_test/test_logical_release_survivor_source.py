from pathlib import Path

import harness
import mido
import numpy as np
import pytest
import soundfile
from enge import midi, sample_instrument
from enge.performance import MidiConverter
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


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
    (folder / 'instrument.sfz').write_text(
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
    if dead == 'off':
        assert np.max(np.abs(reference)) <= harness.PCM_ERROR
    else:
        tick = (800 if sustain else 500) * 25
        assert np.max(np.abs(reference[: tick - 64])) <= harness.PCM_ERROR
        assert np.min(reference[tick + 64 : tick + 512, 0]) > 100 * harness.PCM_ERROR


@pytest.mark.parametrize(
    ('key', 'velocity', 'compatible'),
    [(61, 127, True), (62, 127, False), (61, 32, False)],
    ids=['compatible', 'outside-key-range', 'outside-velocity-range'],
)
def test_logical_release_checks_another_surviving_attack(
    key: int,
    velocity: int,
    compatible: bool,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    source, executable, _, output = reference_paths
    harness.verify_source(source)
    rate = harness.RATE
    folder = output / f'logical-release-survivor-{key}-{velocity}'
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
    performance.add_track().extend(
        [
            mido.MetaMessage('set_tempo', tempo=500_000),
            mido.Message('control_change', control=64, value=127),
            mido.Message('note_on', note=60, velocity=127, time=100),
            mido.Message('note_on', note=key, velocity=velocity, time=300),
            mido.Message('note_off', note=60, time=200),
            mido.Message('control_change', control=64, value=0, time=200),
            mido.Message('note_off', note=key, time=1600),
            mido.Message('control_change', control=1, value=0, time=100),
        ]
    )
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
        logical_release_response='sfizz_note_off',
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
    actions = trace.prepare(document.body, events, seed=0).actions
    assert sample_instrument.prepare_trace(document.body, events, seed=0).actions == (
        actions
    )
    observed_actions = [a for a in actions if a.tick < rate]
    starts = [
        a.tick
        for a in observed_actions
        if isinstance(a, trace.VoiceStart) and a.template == 'region-3'
    ]
    # The portable trace retains the exhausted paired attack, so it schedules
    # the tail regardless of the other voice's key and velocity.
    assert starts == [pedal_up]
    prepared = sample_instrument.prepare(
        document, {a.name: samples[Path(a.location.path).name] for a in document.assets}
    )
    for backend in ('numpy', 'native'):
        audio = sample_instrument.OfflineSampler(prepared, backend).advance(
            observed_actions, 0, rate
        )
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        assert np.max(np.abs(audio[exhausted, 0])) <= harness.PCM_ERROR
        assert np.min(audio[release, 0]) > 100 * harness.PCM_ERROR
        if compatible:
            np.testing.assert_allclose(
                audio[release] * harness.MASTER_GAIN,
                reference[release],
                rtol=0,
                atol=2 * harness.PCM_ERROR,
            )
