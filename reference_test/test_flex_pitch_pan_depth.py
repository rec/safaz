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
from middy.messages import ControlChange, NoteOff, NoteOn
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('block_size', [256, 257])
@pytest.mark.parametrize('target', ['pitch', 'mono-pan', 'stereo-pan'])
def test_moving_envelope_depth_matches_pinned_pitch_and_pan(
    target: Literal['pitch', 'mono-pan', 'stereo-pan'],
    block_size: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'flex-moving-depth-{target}-{block_size}'
    folder.mkdir()
    rate = harness.RATE
    pitch = target == 'pitch'
    stereo = target == 'stereo-pan'
    source = np.full((rate, 2 if stereo else 1), 0.125)
    ramp_offset = 8192
    if pitch:
        source[:, 0] = (ramp_offset + np.arange(rate)) / 65536
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_24')
    timeline = folder / 'events.txt'
    onset, note_off = 512, 4200
    attack_cc, release_cc = 1533, 5030
    timeline.write_text(
        f'{onset} n 60 127\n{attack_cc} c 1 127\n'
        f'{note_off} f 60 0\n{release_cc} c 1 64\n'
    )
    opcode = 'eg1_pitch' if pitch else 'eg1_pan'
    modulation = (
        'eg1_time0=0 eg1_level0=0.125 eg1_time1=0.0625 eg1_level1=0.875 '
        'eg1_sustain=1 eg1_time2=0.0625 eg1_level2=0 '
        f' {opcode}={-40 if pitch else -10} {opcode}_oncc1={600 if pitch else 65}'
        f' {opcode}_curvecc1=4 {opcode}_smoothcc1=1'
    )
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    audio = {}
    versions = {'moving': modulation}
    if pitch:
        versions['dry'] = ''
    for label, lane in versions.items():
        path = folder / f'{label}.sfz'
        path.write_text(
            '<control> set_cc7=127 set_cc1=32\n'
            '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
            'loop_mode=no_loop ampeg_sustain=100 ampeg_release=0.25 '
            f'pan={-100 if pitch else -15} {lane}\n'
        )
        raw = path.with_suffix('.f32')
        subprocess.run(
            [probe, str(path), str(timeline), str(raw), '2', str(block_size)],
            check=True,
            timeout=120,
        )
        recorded = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)[:rate]
        soundfile.write(path.with_suffix('.wav'), recorded, rate, subtype='FLOAT')
        loaded = read(
            path, flex_envelope_response='sfizz_callback', midi_binding=binding
        )
        assert loaded.complete and loaded.instrument and loaded.binding, (
            loaded.unimplemented
        )
        score = loaded.instrument
        if lane:
            exported = write(score, midi_binding=loaded.binding)
            assert exported.complete, exported.unimplemented
            canonical = folder / 'canonical.sfz'
            canonical.write_text(exported.contents)
            restored = read(
                canonical, flex_envelope_response='sfizz_callback', midi_binding=binding
            )
            assert restored.complete and restored.instrument, restored.unimplemented
            assert restored.instrument.body.slots == score.body.slots
        midi = MidiConverter(source='keys', binding=loaded.binding, instrument=score)
        events = [
            e
            for i, (frame, message) in enumerate(
                (
                    (onset, NoteOn(channel=1, note=60, velocity=127)),
                    (attack_cc, ControlChange(channel=1, controller=1, value=127)),
                    (note_off, NoteOff(channel=1, note=60, velocity=0)),
                    (release_cc, ControlChange(channel=1, controller=1, value=64)),
                )
            )
            for e in midi.feed(message, tick=frame, ordinal=i)
        ]
        prepared = prepare(score, {score.assets[0].name: source})
        actions = prepare_trace(prepared, events, seed=0).actions
        offline = {b: OfflineSampler(prepared, b) for b in ('numpy', 'native')}
        live = NativeLiveEngine({'sampler': PersistentSampler(prepared)}, block_size)
        outputs = {b: np.empty((rate, 2)) for b in (*offline, 'live')}
        for start in range(0, rate, block_size):
            end = min(start + block_size, rate)
            batch = [a for a in actions if start <= a.tick < end]
            replay = bool(lane and start <= release_cc < end)
            for backend, player in offline.items():
                saved = player.snapshot() if replay else None
                outputs[backend][start:end] = player.advance(
                    batch, start, end, callback_end=end if lane else None
                )
                if saved is not None:
                    player.restore(saved)
                    np.testing.assert_array_equal(
                        player.advance(batch, start, end, callback_end=end),
                        outputs[backend][start:end],
                    )
            saved_live = live.snapshot() if replay else None
            live.advance_into(
                {'sampler': batch}, [], start, end, outputs['live'][start:end]
            )
            if saved_live is not None:
                live.restore(saved_live)
                replayed = np.empty_like(outputs['live'][start:end])
                live.advance_into({'sampler': batch}, [], start, end, replayed)
                np.testing.assert_array_equal(replayed, outputs['live'][start:end])
        for backend, samples in outputs.items():
            soundfile.write(
                folder / f'{label}-{backend}.wav', samples, rate, subtype='FLOAT'
            )
        audio[label] = outputs | {'sfizz': recorded}

    for window in (slice(1024, 3600), slice(note_off + 16, 6850)):
        traces = {}
        for backend, waveform in audio['moving'].items():
            if pitch:
                dry = audio['dry'][backend][window, 0]
                assert np.min(dry) > 8 * harness.PCM_ERROR
                dry_position = np.arange(rate)[window] - onset
                # The dry affine sample cancels the voice gain. Recover the
                # deviation from its position in fractional source frames.
                traces[backend] = (waveform[window, 0] / dry - 1) * (
                    ramp_offset + dry_position
                )
            else:
                left, right = waveform[window].T
                assert np.min(np.hypot(left, right)) > 8 * harness.PCM_ERROR
                traces[backend] = np.arctan2(right, left)
        assert np.ptp(traces['sfizz']) > (32 if pitch else 0.005)
        # sfizz advances with the current pitch value before reading the
        # sample. enge uses it to advance after reading. Pan uses a 4095-entry
        # cosine table in sfizz, with a second lookup for stereo position.
        tolerance = 1.0 if pitch else (3 if stereo else 2) * np.pi / (2 * 4094)
        for backend in ('numpy', 'native', 'live'):
            np.testing.assert_allclose(
                traces[backend],
                traces['sfizz'],
                rtol=0,
                atol=tolerance,
                err_msg=backend,
            )
