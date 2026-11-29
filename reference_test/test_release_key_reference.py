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


@pytest.mark.parametrize('held', [True, False], ids=['sw_down', 'sw_up'])
@pytest.mark.parametrize(
    ('trigger', 'with_attack'),
    [('release_key', True), ('release', True), ('release_key', False)],
    ids=['physical', 'logical', 'attack-free'],
)
def test_release_checks_physical_note_off_state(
    held: bool,
    trigger: str,
    with_attack: bool,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    rate = harness.RATE
    switch = 'sw_down' if held else 'sw_up'
    folder = (
        output / f'{trigger}-{switch}-{"with-attack" if with_attack else "tail-only"}'
    )
    harness.create_inputs(
        harness.Case(name='unity', notes=[harness.Note(tick=100)], end_tick=2500),
        folder,
    )
    sfz = folder / 'instrument.sfz'
    attack_keys = 'lokey=60 hikey=63' if with_attack else 'key=59'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sw_lokey=24 sw_hikey=24 amp_veltrack=0 pitch_keytrack=0\n'
        f'<region> sample=a.wav {attack_keys}\n'
        f'<region> sample=b.wav lokey=60 hikey=63 trigger={trigger} '
        f'{switch}=24 sw_previous=24 locc1=64 loop_mode=one_shot\n'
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
        track.append(mido.Message('note_on', note=24, velocity=127, time=10))
        release_switch_first = held if i == 2 else not held
        if release_switch_first:
            track.append(mido.Message('note_off', note=24, time=5))
        track.append(
            mido.Message('control_change', control=1, value=(0 if i == 1 else 127))
        )
        if i == 3:
            track.append(mido.Message('note_on', note=23, velocity=127))
            track.append(mido.Message('note_off', note=23, time=5))
        track.append(mido.Message('note_off', note=key, time=60))
        release_ticks.append(sum(m.time for m in track))
        if not release_switch_first:
            track.append(mido.Message('note_off', note=24, time=5))
    track.append(mido.Message('control_change', control=64, value=0, time=500))
    pedal_up_tick = sum(m.time for m in track)
    # sfizz rounds the render length from the last playable MIDI event.
    track.append(mido.Message('control_change', control=1, value=127, time=200))
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    performance.tracks.append(track)
    path = folder / 'performance.mid'
    performance.save(path)
    compiled = read(
        sfz,
        release_key_response='sfizz_live',
        logical_release_response=(
            'sfizz_note_off' if trigger == 'release' else 'diagnose'
        ),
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
    reference = harness.render_reference(executable, folder, 256)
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
