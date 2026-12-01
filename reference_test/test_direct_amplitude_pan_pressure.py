import subprocess
from pathlib import Path
from typing import Literal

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
from middy.messages import ChannelPressure, NoteOn
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('target', ['amplitude', 'pan'])
def test_direct_channel_pressure_updates_overlapping_sampler_voices(
    target: Literal['amplitude', 'pan'],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct pressure qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / f'direct-{target}-pressure'
    folder.mkdir()
    rate = harness.RATE
    for key, level in [(60, 0.125), (61, 0.0625)]:
        soundfile.write(
            folder / f'{key}.wav', np.full(rate, level), rate, subtype='PCM_16'
        )
    first, second = (125, 50) if target == 'amplitude' else (200, -200)
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> pitch_keytrack=0 amp_veltrack=0 '
        'loop_mode=loop_continuous loop_start=16 loop_end=4095 end=4095\n'
        f'<region> sample=60.wav key=60 pan=-100 {target}_oncc129={first}\n'
        f'<region> sample=61.wav key=61 pan=100 {target}_oncc129={second}\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 n 60 127\n2048 p 127 0\n3072 n 61 127\n5120 p 64 0\n7168 p 0 0\n'
    )
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    _assert_held_levels(audio, target)
    _assert_converted_pressure(sfz, target)


def _assert_converted_pressure(sfz: Path, target: Literal['amplitude', 'pan']) -> None:
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    imported = read(
        sfz,
        midi_binding=binding,
        amplitude_cc_response='portable_ramp',
        pan_cc_response='portable_ramp',
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    exported = write(imported.instrument, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    assert f'{target}_oncc129=' in exported.contents
    assert 'set_cc129=' not in exported.contents
    restored_path = sfz.with_name('canonical.sfz')
    restored_path.write_text(exported.contents)
    restored = read(
        restored_path,
        midi_binding=binding,
        amplitude_cc_response='portable_ramp',
        pan_cc_response='portable_ramp',
    )
    assert restored.complete and restored.instrument and restored.binding, (
        restored.unimplemented
    )
    assert restored.binding.body == imported.binding.body
    for before, after in zip(
        imported.instrument.body.slots, restored.instrument.body.slots, strict=True
    ):
        assert before.bindings == after.bindings
        assert before.modulation == after.modulation

    score = restored.instrument
    prepared = prepare(
        score,
        {
            a.name: soundfile.read(sfz.parent / a.location.path, always_2d=True)[0]
            for a in score.assets
        },
    )
    converter = MidiConverter(
        source='pressure', binding=restored.binding, instrument=score
    )
    timeline = [
        (256, NoteOn(channel=1, note=60, velocity=127)),
        (2048, ChannelPressure(channel=1, pressure=127)),
        (3072, NoteOn(channel=1, note=61, velocity=127)),
        (5120, ChannelPressure(channel=1, pressure=64)),
        (7168, ChannelPressure(channel=1, pressure=0)),
    ]
    events = [
        e
        for i, (t, m) in enumerate(timeline)
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = prepare_trace(prepared, events, seed=0).actions
    rate = harness.RATE
    live = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=2)}, rate)
    live_audio = np.empty((rate, 2))
    split = 2901
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': head}, [], 0, split, live_audio[:split])
    saved = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, live_audio[split:])
    live.restore(saved)
    replay = np.empty_like(live_audio[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, live_audio[split:])
    converted_live = live_audio * harness.MASTER_GAIN
    soundfile.write(
        sfz.with_name('native-live.wav'), converted_live, rate, subtype='FLOAT'
    )
    _assert_held_levels(converted_live, target)

    for backend in ('numpy', 'native'):
        audio = (
            OfflineSampler(prepared, backend).advance(actions, 0, harness.RATE)
            * harness.MASTER_GAIN
        )
        soundfile.write(
            sfz.with_name(f'{backend}.wav'), audio, harness.RATE, subtype='FLOAT'
        )
        _assert_held_levels(audio, target)


def _assert_held_levels(audio: np.ndarray, target: Literal['amplitude', 'pan']) -> None:
    for at, pressure, second_active in [
        (1024, 0, False),
        (2560, 127, False),
        (4096, 127, True),
        (6144, 64, True),
        (8192, 0, True),
    ]:
        value = pressure / 127
        left, right = 0.125, 0.0625 if second_active else 0
        if target == 'amplitude':
            expected = value * np.array([1.25 * left, 0.5 * right])
        else:
            angle = value * np.pi / 2
            expected = np.array(
                [
                    left * np.cos(angle) + right * np.sin(angle),
                    left * np.sin(angle) + right * np.cos(angle),
                ]
            )
        expected *= 10 ** (3 / 20) * harness.MASTER_GAIN
        np.testing.assert_allclose(
            audio[at : at + 256],
            np.broadcast_to(expected, (256, 2)),
            rtol=0,
            atol=harness.PCM_ERROR,
        )
