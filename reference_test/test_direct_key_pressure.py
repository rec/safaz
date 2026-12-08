from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    prepare,
    prepare_trace,
)
from middy.messages import NoteOff, NoteOn, PolyPressure
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('modified_volume', [False, True])
def test_direct_key_pressure_follows_each_key_and_its_releasing_voices(
    tmp_path: Path, modified_volume: bool
) -> None:
    rate = harness.RATE
    source = ((4096 + np.minimum(np.arange(rate), 12000)) / 32768)[:, None]
    soundfile.write(tmp_path / 'ramp.wav', source, rate, subtype='PCM_16')
    sfz = tmp_path / 'instrument.sfz'
    volume_modifiers = (
        'volume_curvecc130=2 volume_stepcc130=2 volume_smoothcc130=2 '
        if modified_volume
        else ''
    )
    sfz.write_text(
        '<global> sample=ramp.wav pitch_keytrack=0 amp_veltrack=0 '
        'ampeg_release=0.25 pitch_oncc130=1200 volume_oncc130=6 amplitude_oncc130=100\n'
        f'{volume_modifiers}\n'
        '<region> key=60 pan=-100 pan_oncc130=200\n'
        '<region> key=61 pan=100 pan_oncc130=-200\n'
    )
    imported = read(
        sfz,
        direct_key_pressure_response='portable_step',
        pitch_cc_response='portable_ramp',
        volume_cc_response='portable_ramp',
        amplitude_cc_response='portable_ramp',
        pan_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    score = imported.instrument
    renderer = prepare(score, {score.assets[0].name: source})
    converter = MidiConverter(source='keys', binding=imported.binding, instrument=score)
    timeline = [
        (0, PolyPressure(channel=1, note=60, pressure=32)),
        (256, NoteOn(channel=1, note=60, velocity=127)),
        (768, NoteOn(channel=1, note=61, velocity=127)),
        (1801, PolyPressure(channel=1, note=61, pressure=96)),
        (2631, PolyPressure(channel=1, note=60, pressure=127)),
        (3500, NoteOff(channel=1, note=60, velocity=0)),
        (4000, NoteOn(channel=1, note=60, velocity=127)),
        (4201, PolyPressure(channel=1, note=60, pressure=48)),
        (5309, PolyPressure(channel=1, note=61, pressure=0)),
        (5601, PolyPressure(channel=1, note=60, pressure=96)),
        (6200, NoteOff(channel=1, note=61, velocity=0)),
        (6500, NoteOff(channel=1, note=60, velocity=0)),
    ]
    events = [
        e
        for i, (t, m) in enumerate(timeline)
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = prepare_trace(renderer, events, seed=0).actions

    frames = np.arange(6500)
    expected = np.zeros((len(frames), 2))
    for key, start, release in [(60, 256, 3500), (61, 768, 6200), (60, 4000, 6500)]:
        ticks = frames[start:]
        changes, levels = (
            ([0, 2631, 4201, 5601], [32, 127, 48, 96])
            if key == 60
            else ([0, 1801, 5309], [0, 96, 0])
        )
        value = (
            np.asarray(levels)[np.searchsorted(changes, ticks, side='right') - 1] / 127
        )
        steps = np.exp2(value)
        position = np.r_[0, np.cumsum(steps[:-1])]
        if modified_volume:
            smoothed = np.full(len(ticks), levels[0] / 127)
            for change, previous, current in zip(
                changes[1:], levels[:-1], levels[1:], strict=True
            ):
                ramp = (ticks[ticks >= change] - change) / (rate * 0.002)
                smoothed[ticks >= change] = (
                    previous + (current - previous) * np.minimum(ramp, 1)
                ) / 127
            midi_levels = np.arange(128)
            grid = midi_levels / 127
            stepped_gain = 10 ** ((2 * (3 * (127 - midi_levels) // 127)) / 20)
            volume_gain = np.exp(np.interp(smoothed, grid, np.log(stepped_gain)))
        else:
            volume_gain = 10 ** (6 * value / 20)
        level = (
            (4096 + np.minimum(position, 12000))
            / 32768
            * value
            * volume_gain
            * np.exp(-9 * np.maximum(ticks - release, 0) / (rate * 0.25))
            * 10 ** (3 / 20)
        )
        angle = np.pi / 2 * (value if key == 60 else 1 - value)
        expected[start:] += level[:, None] * np.column_stack(
            (np.cos(angle), np.sin(angle))
        )

    for backend in ('numpy', 'native'):
        actual = OfflineSampler(renderer, backend).advance(actions, 0, rate)
        np.testing.assert_allclose(actual[: len(frames)], expected, rtol=0, atol=2e-10)
        soundfile.write(tmp_path / f'{backend}.wav', actual, rate, subtype='FLOAT')

    live = NativeLiveEngine({'sampler': PersistentSampler(renderer, voices=3)}, rate)
    actual = np.empty((rate, 2))
    split = 4241
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': head}, [], 0, split, actual[:split])
    saved = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, actual[split:])
    np.testing.assert_allclose(actual[: len(frames)], expected, rtol=0, atol=2e-10)
    live.restore(saved)
    replay = np.empty_like(actual[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, actual[split:])
    soundfile.write(tmp_path / 'native-live.wav', actual, rate, subtype='FLOAT')
