from pathlib import Path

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


@pytest.mark.parametrize(
    ('trigger', 'with_attack', 'held', 'switch_key', 'sticky'),
    [
        pytest.param('release_key', True, True, 24, '', id='physical-down'),
        pytest.param('release_key', True, False, 24, '', id='physical-up'),
        pytest.param('release', True, True, 24, '', id='logical-down'),
        pytest.param('release', True, False, 24, '', id='logical-up'),
        pytest.param('release_key', False, True, 24, '', id='attack-free-down'),
        pytest.param('release_key', False, False, 24, '', id='attack-free-up'),
        pytest.param(
            'release_key', True, True, 25, 'sw_last=24', id='physical-sticky-down'
        ),
        pytest.param('release', True, True, 25, 'sw_last=24', id='logical-sticky-down'),
        pytest.param(
            'release_key',
            True,
            True,
            26,
            'sw_lolast=24 sw_hilast=25',
            id='physical-range',
        ),
        pytest.param(
            'release', True, True, 26, 'sw_lolast=24 sw_hilast=25', id='logical-range'
        ),
    ],
)
def test_release_checks_physical_note_off_state(
    held: bool,
    trigger: str,
    with_attack: bool,
    switch_key: int,
    sticky: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    switch = 'sw_down' if held else 'sw_up'
    folder = output / f'release-switch-{request.node.callspec.id}'
    harness.create_inputs(
        harness.Case(name='unity', notes=[harness.Note(tick=100)], end_tick=2500),
        folder,
    )
    sfz = folder / 'instrument.sfz'
    attack_keys = 'lokey=60 hikey=63' if with_attack else 'key=59'
    other_switch = (
        f'<region> sample=a.wav key=59 sw_last={switch_key} loop_mode=no_loop\n'
    )
    # Keep the attack active through pedal-up with preloaded frames.
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<global> sw_lokey=24 sw_hikey={switch_key} amp_veltrack=0 pitch_keytrack=0\n'
        f'<region> sample=a.wav {attack_keys} '
        'loop_mode=loop_continuous loop_start=0 loop_end=3999\n'
        f'<region> sample=b.wav lokey=60 hikey=63 trigger={trigger} '
        f'{switch}={switch_key} {sticky} sw_previous={switch_key} locc1=64 '
        'loop_mode=one_shot\n' + (other_switch if sticky else '')
    )
    attack = np.zeros((rate, 2))
    tail = attack.copy()
    tail[:1000, 0] = 0.125
    for name, audio in [('a.wav', attack), ('b.wav', tail)]:
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
    track = mido.MidiTrack()
    track.append(mido.MetaMessage('set_tempo', tempo=500_000))
    track.append(mido.Message('control_change', control=64, value=127))
    release_ticks = []
    for i in range(4):
        key = 60 + i
        track.append(mido.Message('note_on', note=key, velocity=127, time=100))
        track.append(mido.Message('note_on', note=switch_key, velocity=127, time=10))
        release_switch_first = held if i == 2 else not held
        if release_switch_first:
            track.append(mido.Message('note_off', note=switch_key, time=5))
        track.append(
            mido.Message('control_change', control=1, value=(0 if i == 1 else 127))
        )
        if i == 3:
            track.append(mido.Message('note_on', note=23, velocity=127))
            track.append(mido.Message('note_off', note=23, time=5))
        track.append(mido.Message('note_off', note=key, time=60))
        release_ticks.append(sum(m.time for m in track))
        if not release_switch_first:
            track.append(mido.Message('note_off', note=switch_key, time=5))
    track.append(mido.Message('control_change', control=64, value=0, time=500))
    pedal_up_tick = sum(m.time for m in track)
    # sfizz rounds the render length from the last playable MIDI event.
    track.append(mido.Message('control_change', control=1, value=127, time=200))
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    performance.tracks.append(track)
    path = folder / 'performance.mid'
    performance.save(path)
    reference = harness.render_reference(executable, folder, 256)
    if sticky:
        start = (pedal_up_tick if trigger == 'release' else release_ticks[0]) * 25
        assert np.min(reference[start + 64 : start + 512, 0]) > 100 * harness.PCM_ERROR
    logical_profile = 'sfizz_note_off' if trigger == 'release' else 'diagnose'
    compiled = read(
        sfz,
        release_key_response='sfizz_live',
        logical_release_response=logical_profile,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    assert compiled.binding is not None
    document = compiled.instrument
    if sticky:
        exported = write(
            document,
            midi_binding=compiled.binding,
            release_key_response='sfizz_live',
            logical_release_response=logical_profile,
        )
        assert exported.complete, exported.unimplemented
        roundtrip = folder / 'roundtrip.sfz'
        roundtrip.write_text(exported.contents)
        np.testing.assert_array_equal(
            harness.render_reference(executable, folder, 256, instrument=roundtrip),
            reference,
        )
    converter = MidiConverter(
        source='reference-test', binding=compiled.binding, instrument=document
    )
    events = midi.read_midi(path, converters=[converter]).parts['main']
    actions = trace.prepare(document.body, events, seed=0).actions
    assert (
        sample_instrument.prepare_trace(document.body, events, seed=0).actions
        == actions
    )
    if not with_attack:
        assert all(
            a.template != 'region-1' for a in actions if isinstance(a, trace.VoiceStart)
        )
    starts = [
        a
        for a in actions
        if isinstance(a, trace.VoiceStart) and a.template == 'region-2'
    ]
    start_tick = pedal_up_tick if trigger == 'release' else release_ticks[0]
    assert [a.tick for a in starts] == [start_tick * 25]
    assets = {
        a.name: soundfile.read(folder / file, always_2d=True)[0]
        for a, file in zip(document.assets, ('a.wav', 'b.wav'), strict=True)
    }
    prepared = sample_instrument.prepare(document, assets)
    silent_ticks = release_ticks if trigger == 'release' else release_ticks[1:]
    windows = [slice(t * 25 + 64, t * 25 + 512) for t in [start_tick, *silent_ticks]]
    assert np.max(np.abs(reference[windows[0]])) > 100 * harness.PCM_ERROR
    assert all(np.max(np.abs(reference[w])) <= harness.PCM_ERROR for w in windows[1:])
    before = slice(start_tick * 25 - 64, start_tick * 25 - 8)
    assert np.max(np.abs(reference[before])) <= harness.PCM_ERROR
    for backend in ('numpy', 'native'):
        audio = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, 2 * rate
        )
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        for window in windows:
            np.testing.assert_allclose(
                audio[window] * harness.MASTER_GAIN,
                reference[window],
                rtol=0,
                atol=2 * harness.PCM_ERROR,
            )
    if sticky:
        sampler = sample_instrument.PersistentSampler(prepared)
        engine = NativeLiveEngine({'sampler': sampler}, rate)
        live = np.empty((2 * rate, 2))
        for start in range(0, 2 * rate, rate):
            end = start + rate
            block_actions = [a for a in actions if start <= a.tick < end]
            engine.advance_into(
                {'sampler': block_actions}, [], start, end, live[start:end]
            )
        soundfile.write(folder / 'live.wav', live, rate, subtype='FLOAT')
        np.testing.assert_allclose(live, audio, rtol=0, atol=harness.FLOAT_ERROR)


def test_overlapping_release_key_velocities(
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    folder = output / 'release-key-overlapping-velocities'
    harness.create_inputs(
        harness.Case(name='unity', notes=[harness.Note(tick=100)], end_tick=2500),
        folder,
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> key=60 amp_veltrack=0 pitch_keytrack=0 '
        'trigger=release_key loop_mode=one_shot\n'
        '<region> sample=a.wav hivel=63\n'
        '<region> sample=b.wav lovel=64\n'
    )
    files = ('a.wav', 'b.wav')
    samples = []
    for channel, name in enumerate(files):
        audio = np.zeros((rate, 2))
        audio[:1000, channel] = 0.125
        soundfile.write(folder / name, audio, rate, subtype='PCM_16')
        samples.append(soundfile.read(folder / name, always_2d=True)[0])
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    track = performance.add_track()
    track.extend(
        [
            mido.MetaMessage('set_tempo', tempo=500_000),
            mido.Message('note_on', note=60, velocity=32, time=100),
            mido.Message('note_on', note=60, velocity=127, time=100),
            mido.Message('note_off', note=60, velocity=1, time=100),
            mido.Message('note_off', note=60, velocity=2, time=100),
            mido.Message('control_change', control=1, value=0, time=200),
        ]
    )
    path = folder / 'performance.mid'
    performance.save(path)
    release_frames = (300 * 25, 400 * 25)
    windows = [slice(frame + 64, frame + 512) for frame in release_frames]
    reference = harness.render_reference(executable, folder, 256)
    for window in windows:
        assert np.max(np.abs(reference[window, 0])) <= harness.PCM_ERROR
        assert np.min(reference[window, 1]) > 100 * harness.PCM_ERROR
    for ordering, response, channels in (
        ('oldest', 'paired_onset', (0, 1)),
        ('newest', 'paired_onset', (1, 0)),
        ('oldest', 'sfizz_latest_key', (1, 1)),
        ('newest', 'sfizz_latest_key', (1, 1)),
    ):
        compiled = read(
            sfz,
            release_key_response='sfizz_live',
            release_velocity_response=response,
            midi_binding=SfzMidiBindingRequest(
                instrument=ScoreReference(path='instrument.toml'),
                part='main',
                repeated_key_release=ordering,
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
        assert sample_instrument.prepare_trace(
            document.body, events, seed=0
        ).actions == (actions)
        starts = [a for a in actions if isinstance(a, trace.VoiceStart)]
        assert [(a.tick, a.template) for a in starts] == [
            (frame, f'region-{channel + 1}')
            for frame, channel in zip(release_frames, channels, strict=True)
        ]
        prepared = sample_instrument.prepare(
            document,
            {a.name: s for a, s in zip(document.assets, samples, strict=True)},
        )
        for backend in ('numpy', 'native'):
            audio = sample_instrument.OfflineSampler(prepared, backend).advance(
                actions, 0, rate
            )
            soundfile.write(
                folder / f'{ordering}-{response}-{backend}.wav',
                audio,
                rate,
                subtype='FLOAT',
            )
            for window, channel in zip(windows, channels, strict=True):
                assert np.all(audio[window, 1 - channel] == 0)
                assert np.min(audio[window, channel]) > 100 * harness.PCM_ERROR
                if response == 'sfizz_latest_key':
                    np.testing.assert_allclose(
                        audio[window] * harness.MASTER_GAIN,
                        reference[window],
                        rtol=0,
                        atol=2 * harness.PCM_ERROR,
                    )
