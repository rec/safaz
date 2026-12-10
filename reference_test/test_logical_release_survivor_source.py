import subprocess
from pathlib import Path
from shutil import copyfile

import harness
import mido
import numpy as np
import pytest
import soundfile
from enge import midi, sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('pedal', ['none', 'sustain'])
@pytest.mark.parametrize(('block', 'sounds'), [(64, False), (2048, True)])
def test_logical_release_checks_attack_retirement_at_callback_boundary(
    block: int,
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
    folder = output / f'release-attack-retirement-{block}-{pedal}'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<global> amp_veltrack=0 pitch_keytrack=0\n'
        '<region> sample=attack.wav key=60 end=621 loop_mode=one_shot\n'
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
    onset, tick = 4096, 7680
    events = folder / 'events.txt'
    events.write_text(
        f'0 c 64 127\n{onset} n 60 100\n{onset + 256} f 60 0\n{tick} c 64 0\n'
        if pedal == 'sustain'
        else f'{onset} n 60 100\n{tick} f 60 0\n'
    )
    path = folder / 'reference.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(path), '2', str(block)],
        check=True,
        timeout=120,
    )
    reference = np.fromfile(path, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', reference, rate, subtype='FLOAT')
    assert np.min(reference[onset + 32 : onset + 256, 0]) > 100 * harness.PCM_ERROR
    assert np.max(np.abs(reference[tick:, 0])) <= harness.PCM_ERROR
    assert np.max(np.abs(reference[:tick, 1])) <= harness.PCM_ERROR
    if sounds:
        assert np.min(reference[tick : tick + 256, 1]) > 100 * harness.PCM_ERROR
    else:
        assert np.max(np.abs(reference[tick:, 1])) <= harness.PCM_ERROR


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
