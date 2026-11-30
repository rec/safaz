import subprocess
from pathlib import Path

import harness
import mido
import numpy as np
import pytest
import soundfile
from enge import live, midi, sample_instrument
from enge.performance import MidiConverter
from ufor.assets import RelativeFileLocation
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('trigger', ['attack', 'release_key', 'release'])
@pytest.mark.parametrize('polyaft', [False, True], ids=['channel', 'key'])
def test_pressure_selects_layers_at_the_trigger_boundary(
    trigger: str,
    polyaft: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Aftertouch requires the pinned sfizz pressure probe')
    family = 'polyaft' if polyaft else 'chanaft'
    folder = output / f'{family}-{trigger}'
    folder.mkdir()
    attack = (
        '<region> sample=silent.wav loop_mode=loop_continuous '
        'loop_start=0 loop_end=1023\n'
        if trigger == 'release'
        else ''
    )
    path = folder / 'instrument.sfz'
    path.write_text(
        '<control> set_cc7=127\n'
        '<global> key=60 amp_veltrack=0 pitch_keytrack=0\n'
        + attack
        + f'<region> sample=pulse.wav trigger={trigger} loop_mode=one_shot '
        f'lo{family}=64 hi{family}=95\n'
    )
    rate = harness.RATE
    silent = np.zeros((rate, 2))
    pulse = silent.copy()
    pulse[:1024, 0] = 0.125
    soundfile.write(folder / 'silent.wav', silent, rate, subtype='PCM_16')
    soundfile.write(folder / 'pulse.wav', pulse, rate, subtype='PCM_16')
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    track = performance.add_track()
    track.append(mido.MetaMessage('set_tempo', tempo=500_000))
    expected = []
    windows = []
    for pressure in (None, 63, 64, 95, 96, 127, 0):
        track.append(
            mido.Message(
                'control_change',
                control=64,
                value=127 if trigger == 'release' else 0,
                time=100,
            )
        )
        if trigger != 'attack':
            track.append(mido.Message('note_on', note=60, velocity=127, time=10))
        if polyaft:
            track.append(mido.Message('polytouch', note=61, value=80, time=0))
        if pressure is not None:
            track.append(
                mido.Message('polytouch', note=60, value=pressure, time=10)
                if polyaft
                else mido.Message('aftertouch', value=pressure, time=10)
            )
        if trigger == 'attack':
            track.append(mido.Message('note_on', note=60, velocity=127, time=10))
        else:
            track.append(mido.Message('note_off', note=60, time=40))
        if trigger == 'release':
            track.append(
                mido.Message('polytouch', note=60, value=0, time=10)
                if polyaft
                else mido.Message('aftertouch', value=0, time=10)
            )
            track.append(mido.Message('control_change', control=64, value=0, time=10))
        frame = 25 * sum(m.time for m in track)
        windows.append(slice(frame + 64, frame + 512))
        if pressure in (64, 95):
            expected.append(frame)
        if trigger == 'attack':
            track.append(mido.Message('note_off', note=60, time=60))
    track.append(mido.Message('control_change', control=1, value=0, time=200))
    midi_path = folder / 'performance.mid'
    performance.save(midi_path)
    compiled = read(
        path,
        release_key_response='sfizz_live',
        logical_release_response='sfizz_note_off',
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
        source='midi-pressure-test', binding=compiled.binding, instrument=document
    )
    events = midi.read_midi(midi_path, converters=[converter]).parts['main']
    actions = trace.prepare(document.body, events, seed=0).actions
    assert (
        sample_instrument.prepare_trace(document.body, events, seed=0).actions
        == actions
    )
    pulse_name = document.body.slots[-1].name
    assert [
        a.tick
        for a in actions
        if isinstance(a, trace.VoiceStart) and a.template == pulse_name
    ] == expected
    assets = {}
    for asset in document.assets:
        assert isinstance(asset.location, RelativeFileLocation)
        assets[asset.name] = soundfile.read(
            folder / asset.location.path, always_2d=True
        )[0]
    reference = _render_pressure(probe, path, track)
    assert [
        np.max(np.abs(reference[window])) > 100 * harness.PCM_ERROR
        for window in windows
    ] == [window.start - 64 in expected for window in windows]
    prepared = sample_instrument.prepare(document, assets)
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


@pytest.mark.parametrize('polyaft', [False, True], ids=['channel', 'key'])
@pytest.mark.parametrize(
    ('filters', 'direction'),
    [
        ('cutoff=900 cutoff_chanaft=1200 fil_type=lpf_2p', 1),
        (
            'cutoff=9000 fil_type=lpf_2p '
            'cutoff2=2200 cutoff2_chanaft=-1200 fil2_type=lpf_2p',
            -1,
        ),
    ],
    ids=['first-positive', 'second-negative'],
)
def test_pressure_changes_live_cutoff(
    filters: str,
    direction: int,
    polyaft: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    _, _, _, output = reference_paths
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Aftertouch requires the pinned sfizz pressure probe')
    folder = output / f'pressure-cutoff-{direction}-{polyaft}'
    folder.mkdir()
    rate = harness.RATE
    sample = folder / 'tone.wav'
    tone = 0.125 * np.sin(2 * np.pi * 1500 * np.arange(rate) / rate)
    soundfile.write(
        sample, np.column_stack([tone, np.zeros_like(tone)]), rate, subtype='PCM_16'
    )
    path = folder / 'instrument.sfz'
    if polyaft:
        filters = filters.replace('_chanaft', '_polyaft') + ' ampeg_release=0.2'
    path.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=tone.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        'loop_mode=loop_continuous loop_start=0 loop_end=1023 ' + filters + '\n'
    )
    performance = mido.MidiFile(type=0, ticks_per_beat=960)
    track = performance.add_track()
    track.append(mido.MetaMessage('set_tempo', tempo=500_000))
    if polyaft:
        track.append(mido.Message('polytouch', note=60, value=32))
    track.append(mido.Message('note_on', note=60, velocity=127))
    if polyaft:
        track.append(mido.Message('polytouch', note=61, value=127, time=160))
        track.append(mido.Message('polytouch', note=60, value=64, time=160))
        track.append(mido.Message('polytouch', note=60, value=127, time=320))
    else:
        track.append(mido.Message('aftertouch', value=64, time=320))
        track.append(mido.Message('aftertouch', value=127, time=320))
    track.append(mido.Message('note_off', note=60, time=640))
    if polyaft:
        track.append(mido.Message('polytouch', note=60, value=0, time=64))
    midi_path = folder / 'performance.mid'
    performance.save(midi_path)
    compiled = read(
        path,
        filter_response='sfizz_rbj',
        filter_pressure_response='portable_step',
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
        source='pressure-cutoff', binding=compiled.binding, instrument=document
    )
    events = midi.read_midi(midi_path, converters=[converter]).parts['main']
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    reference = _render_pressure(probe, path, track)
    windows = [slice(start, start + 1600) for start in (2048, 10048, 18048)]
    levels = [np.sqrt(np.mean(reference[w, 0] ** 2)) for w in windows]
    assert all(
        direction * (b - a) > 0.001 for a, b in zip(levels, levels[1:], strict=False)
    ), levels
    if polyaft:
        assert np.sqrt(np.mean(reference[4608:6208, 0] ** 2)) == pytest.approx(
            levels[0], abs=harness.PCM_ERROR
        )
    decoded = soundfile.read(sample, always_2d=True)[0]
    definition = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    for backend in ('numpy', 'native'):
        renderer = sample_instrument.OfflineSampler(definition, backend)
        audio = renderer.advance(actions, 0, rate)
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        for window, level in zip(windows, levels, strict=True):
            assert np.sqrt(np.mean(audio[window, 0] ** 2)) * harness.MASTER_GAIN == (
                pytest.approx(level, abs=2 * harness.PCM_ERROR)
            )
        renderer = sample_instrument.OfflineSampler(definition, backend)
        split = 8021
        first = renderer.advance([a for a in actions if a.tick < split], 0, split)
        saved = sample_instrument.SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        renderer = sample_instrument.OfflineSampler(definition, backend)
        renderer.restore(saved)
        np.testing.assert_array_equal(
            np.concatenate(
                [
                    first,
                    renderer.advance(
                        [a for a in actions if a.tick >= split], split, rate
                    ),
                ]
            ),
            audio,
        )
    if polyaft:
        renderer = sample_instrument.OfflineSampler(definition, 'native')
        held = renderer.advance([a for a in actions if a.tick < 33600], 0, rate)
        assert np.max(np.abs(audio[33600:35200] - held[33600:35200])) > 0.001
        engine = live.NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(definition, voices=2)}, rate
        )
        rendered = np.empty_like(audio)
        engine.advance_into(
            {'sampler': [a for a in actions if a.tick < split]},
            [],
            0,
            split,
            rendered[:split],
        )
        snapshot = engine.snapshot()
        pending = [a for a in actions if a.tick >= split]
        engine.advance_into({'sampler': pending}, [], split, rate, rendered[split:])
        np.testing.assert_allclose(rendered, audio, rtol=0, atol=2e-12)
        engine.restore(snapshot)
        replay = np.empty_like(rendered[split:])
        for start in range(split, rate, 997):
            end = min(start + 997, rate)
            engine.advance_into(
                {'sampler': [a for a in pending if start <= a.tick < end]},
                [],
                start,
                end,
                replay[start - split : end - split],
            )
        np.testing.assert_array_equal(replay, rendered[split:])
        soundfile.write(folder / 'native-live.wav', rendered, rate, subtype='FLOAT')


def _render_pressure(probe: str, path: Path, track: mido.MidiTrack) -> np.ndarray:
    folder = path.parent
    direct_events = []
    tick = 0
    for message in track:
        tick += message.time
        if message.type in ('note_on', 'note_off'):
            kind = 'n' if message.type == 'note_on' else 'f'
            direct_events.append(
                f'{25 * tick} {kind} {message.note} {message.velocity}'
            )
        elif message.type == 'control_change':
            direct_events.append(f'{25 * tick} c {message.control} {message.value}')
        elif message.type == 'aftertouch':
            direct_events.append(f'{25 * tick} p {message.value} 0')
        elif message.type == 'polytouch':
            direct_events.append(f'{25 * tick} k {message.note} {message.value}')
    events_path = folder / 'events.txt'
    events_path.write_text('\n'.join(direct_events) + '\n')
    reference_path = folder / 'stereo.f32'
    subprocess.run(
        [str(Path(probe).resolve()), str(path), str(events_path), str(reference_path)],
        check=True,
        timeout=120,
    )
    reference = np.fromfile(reference_path, dtype=np.float32).reshape(-1, 2)
    assert reference.shape == (2 * harness.RATE, 2)
    soundfile.write(folder / 'reference.wav', reference, harness.RATE, subtype='FLOAT')
    return reference
