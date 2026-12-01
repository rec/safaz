from fractions import Fraction
from pathlib import Path

import harness
import numpy as np
import soundfile
from enge.live import NativeLiveEngine
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    prepare,
    prepare_trace,
)
from ufor.control import TempoMap, TempoPoint
from ufor.events import PerformanceEvent, Release, Trigger
from ufor.instrument_trace import VoiceStart

from safaz.reader import read


def test_portable_onset_grid_follows_resume_and_cancels_waiting_notes(
    tmp_path: Path,
) -> None:
    rate = harness.RATE
    source = np.full((rate, 1), 0.125)
    soundfile.write(tmp_path / 'source.wav', source, rate, subtype='PCM_16')
    sfz = tmp_path / 'grid.sfz'
    sfz.write_text(
        '<global> sample=source.wav amp_veltrack=0 pitch_keytrack=0 pan=-100 '
        'loop_mode=no_loop end=127 sync_beats=1 sync_offset=0.25\n'
        '<region> key=60\n<region> key=62\n<region> key=64\n'
    )
    result = read(sfz, sample_sync_response='portable_grid')
    assert result.complete and result.instrument is not None, result.unimplemented
    score = result.instrument
    prepared = prepare(score, {score.assets[0].name: source})
    tempo_map = TempoMap(
        points=[
            TempoPoint(at_seconds=0, beat=0, bpm=120, running=False),
            TempoPoint(at_seconds=Fraction(1, 8), beat=0, bpm=120),
            TempoPoint(at_seconds=Fraction(1, 2), beat=2, bpm=120),
        ]
    )
    events: list[PerformanceEvent] = [
        Trigger(tick=1000, ordinal=0, part='main', trigger_id='early', key=60),
        Release(tick=2000, ordinal=0, part='main', trigger_id='early'),
        Trigger(tick=3000, ordinal=0, part='main', trigger_id='resume', key=60),
        Trigger(tick=23500, ordinal=0, part='main', trigger_id='seek', key=62),
        Trigger(tick=24400, ordinal=0, part='main', trigger_id='new-grid', key=64),
    ]
    actions = prepare_trace(prepared, events, seed=0, tempo_map=tempo_map).actions
    assert [a.tick for a in actions if isinstance(a, VoiceStart)] == [12000, 30000]
    expected = np.zeros((rate, 2))
    for frame in (12000, 30000):
        expected[frame : frame + 128, 0] = 0.125 * 10 ** (3 / 20)
    for backend in ('numpy', 'native'):
        audio = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)
        soundfile.write(tmp_path / f'{backend}.wav', audio, rate, subtype='FLOAT')

    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=3)}, rate)
    audio = np.empty_like(expected)
    split = 12040
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    engine.advance_into({'sampler': head}, [], 0, split, audio[:split])
    saved = engine.snapshot()
    engine.advance_into({'sampler': tail}, [], split, rate, audio[split:])
    np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)
    engine.restore(saved)
    replay = np.empty_like(audio[split:])
    engine.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, audio[split:])
    soundfile.write(tmp_path / 'native-live.wav', audio, rate, subtype='FLOAT')
