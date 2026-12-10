from pathlib import Path

import numpy as np
import pytest
import soundfile
from enge import live, sample_instrument
from enge.performance import MidiConverter
from middy.messages import ControlChange, NoteOff, NoteOn
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('numbered', [False, True], ids=['legacy', 'numbered'])
def test_seeded_sample_hold_preserves_timing_and_resumes_after_snapshot(
    tmp_path: Path,
    numbered: bool,
) -> None:
    rate = 48_000
    asset = tmp_path / 'sample.wav'
    source = np.full((rate, 2), 0.125)
    soundfile.write(asset, source, rate, subtype='PCM_16')
    sfz = tmp_path / 'instrument.sfz'
    settings = (
        'lfo1_freq=5 lfo1_volume=6 lfo1_wave=12 lfo1_wave2=12 '
        'lfo1_ratio2=0.5 lfo1_phase=0.25 lfo1_delay=0.23 lfo1_fade=0.25'
        if numbered
        else 'amplfo_freq=5 amplfo_depth=6 amplfo_wave=12 '
        'amplfo_delay=0.03 amplfo_fade=0.25'
    )
    sfz.write_text(f'<region> sample=sample.wav key=60 {settings}\n')
    imported = read(sfz, amplitude_lfo_response='portable_seeded')
    assert imported.complete and imported.instrument is not None
    document = imported.instrument
    exported = write(document)
    assert exported.complete, exported.unimplemented
    assert ('lfo1_wave2=12' if numbered else 'amplfo_wave=12') in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, amplitude_lfo_response='portable_seeded')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == document.body.slots[0].envelfos

    definition = sample_instrument.prepare(document, {document.assets[0].name: source})
    trigger = Trigger(
        tick=0,
        ordinal=0,
        part='main',
        trigger_id='note',
        key=60,
        pitch_hz=440 * 2 ** ((60 - 69) / 12),
    )
    actions = sample_instrument.prepare_trace(document.body, [trigger], seed=19).actions
    expected = sample_instrument.OfflineSampler(definition).advance(actions, 0, rate)
    first = 13440 if numbered else 6240
    plateau = 27840 if numbered else 15840
    np.testing.assert_allclose(
        expected[:first], np.broadcast_to(expected[0], (first, 2)), rtol=0, atol=1e-14
    )
    assert np.max(np.abs(expected[first] - expected[0])) > 1e-6
    assert not np.allclose(expected[plateau], expected[plateau - 1])
    if numbered:
        assert not np.allclose(expected[15840], expected[15839])
    np.testing.assert_allclose(
        expected[plateau : plateau + 4800],
        np.broadcast_to(expected[plateau], (4800, 2)),
        rtol=0,
        atol=1e-14,
    )

    changed = sample_instrument.prepare_trace(document.body, [trigger], seed=20).actions
    different = sample_instrument.OfflineSampler(definition).advance(changed, 0, rate)
    assert not np.array_equal(expected, different)

    native = sample_instrument.OfflineSampler(definition, 'native').advance(
        actions, 0, rate
    )
    np.testing.assert_allclose(native, expected, rtol=0, atol=2e-12)
    engine = live.NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(definition, voices=2)}, rate
    )
    rendered = np.empty_like(expected)
    split = 14803 if numbered else 8003
    engine.advance_into({'sampler': actions}, [], 0, split, rendered[:split])
    snapshot = engine.snapshot()
    engine.advance_into({'sampler': []}, [], split, rate, rendered[split:])
    np.testing.assert_allclose(rendered, expected, rtol=0, atol=2e-12)
    engine.restore(snapshot)
    replay = np.empty_like(rendered[split:])
    for start in range(split, rate, 997):
        end = min(start + 997, rate)
        engine.advance_into(
            {'sampler': []}, [], start, end, replay[start - split : end - split]
        )
    np.testing.assert_array_equal(replay, rendered[split:])
    soundfile.write(tmp_path / 'seeded-lfo.wav', rendered, rate, subtype='FLOAT')


@pytest.mark.parametrize(
    'composite', [False, True], ids=['sample-hold', 'composite-depth']
)
def test_seeded_amplitude_and_volume_share_the_signed_draws(
    tmp_path: Path, composite: bool
) -> None:
    rate = 48_000
    source = np.full((rate, 2), 0.125)
    soundfile.write(tmp_path / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = tmp_path / 'instrument.sfz'
    form = (
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        'loop_mode=loop_continuous loop_start=16 loop_end=4095 end=4095 '
        'ampeg_release=0.45'
    )
    oscillator = (
        'lfo1_freq=8 lfo1_wave=12 lfo1_phase=0.25 lfo1_delay=0.0625 lfo1_fade=0.125'
    )
    if composite:
        oscillator += ' lfo1_wave2=0 lfo1_scale2=0.5 lfo1_offset2=0.125'
    amplitude = 'lfo1_amplitude=50'
    if composite:
        amplitude += ' lfo1_amplitude_oncc1=50'
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    release = 24576
    change = release + 512
    audio: dict[str, np.ndarray] = {}
    for label, opcodes in (
        ('neutral', ''),
        ('volume', f'{oscillator} lfo1_volume=6'),
        ('signed', f'{oscillator} lfo1_volume=6 {amplitude}'),
    ):
        sfz.write_text(f'{form} {opcodes}\n')
        compiled = read(
            sfz,
            amplitude_lfo_response='portable_seeded',
            lfo_depth_response='portable_step',
            midi_binding=binding,
        )
        assert compiled.complete and compiled.instrument and compiled.binding, (
            compiled.unimplemented
        )
        score = compiled.instrument
        converter = MidiConverter(
            source='keys', binding=compiled.binding, instrument=score
        )
        performance = [
            e
            for tick, message in (
                (0, ControlChange(channel=1, controller=1, value=64)),
                (512, NoteOn(channel=1, note=60, velocity=127)),
                (release, NoteOff(channel=1, note=60, velocity=0)),
                (change, ControlChange(channel=1, controller=1, value=127)),
            )
            for e in converter.feed(message, tick=tick, ordinal=0)
        ]
        prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
        actions = sample_instrument.prepare_trace(
            prepared, performance, seed=19
        ).actions
        rendered = sample_instrument.OfflineSampler(prepared).advance(actions, 0, rate)
        audio[label] = rendered
        if label != 'signed':
            continue
        exported = write(
            score, midi_binding=compiled.binding, lfo_depth_response='portable_step'
        )
        assert exported.complete, exported.unimplemented
        sfz.write_text(exported.contents)
        restored = read(
            sfz,
            amplitude_lfo_response='portable_seeded',
            lfo_depth_response='portable_step',
            midi_binding=binding,
        )
        assert restored.complete and restored.instrument, restored.unimplemented
        assert restored.instrument.body == score.body
        native = sample_instrument.OfflineSampler(prepared, 'native').advance(
            actions, 0, rate
        )
        np.testing.assert_allclose(native, rendered, rtol=0, atol=2e-12)
        engine = live.NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        start = release + 61
        observed = np.empty_like(rendered)
        before = [a for a in actions if a.tick < start]
        after = [a for a in actions if a.tick >= start]
        engine.advance_into({'sampler': before}, [], 0, start, observed[:start])
        snapshot = engine.snapshot()
        engine.advance_into({'sampler': after}, [], start, rate, observed[start:])
        np.testing.assert_allclose(observed, rendered, rtol=0, atol=2e-12)
        engine.restore(snapshot)
        replay = np.empty_like(observed[start:])
        engine.advance_into({'sampler': after}, [], start, rate, replay)
        np.testing.assert_array_equal(replay, observed[start:])
        soundfile.write(
            tmp_path / 'signed-seeded-lfo.wav', rendered, rate, subtype='FLOAT'
        )

    neutral = audio['neutral']
    ratio = np.divide(
        audio['volume'], neutral, out=np.ones_like(neutral), where=neutral > 0
    )
    gain = 0.5 * (20 / 6) * np.log10(ratio)
    if composite:
        gain *= 0.5 * np.where(np.arange(rate) < change, 64 / 127, 1)[:, None]
    np.testing.assert_allclose(
        audio['signed'], gain * audio['volume'], rtol=0, atol=2e-12
    )
    assert np.max(audio['signed'][release:]) > 1e-4
    assert np.min(audio['signed'][release:]) < -1e-4
