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
    SamplerSnapshot,
    prepare,
)
from middy.messages import ControlChange, NoteOn
from ufor.interface import ScoreReference
from ufor.samples.trace import prepare as prepare_trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('direction', 'first_cc', 'next_cc', 'end_depth'),
    [
        ('forward', 64, 127, -513),
        ('reverse', 127, 0, -513),
        ('forward', 127, 0, 513),
    ],
    ids=['forward-truncation', 'reverse-stream', 'positive-end-clamp'],
)
def test_sample_offset_and_end_ccs_are_captured_per_note_in_source_frames(
    direction: Literal['forward', 'reverse'],
    first_cc: int,
    next_cc: int,
    end_depth: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller-dependent sample bounds require the pinned sfizz probe')
    folder = reference_paths[3] / f'sample-cc-bounds-{direction}-{first_cc}-{end_depth}'
    folder.mkdir()

    rate = harness.RATE
    indices = np.arange(rate)
    source = ((indices * 257) % 3072 + 1024) / 32768
    soundfile.write(
        folder / 'source.wav',
        np.column_stack((source, np.zeros_like(source))),
        rate,
        subtype='PCM_16',
    )
    common = (
        '<control> set_cc7=127\n'
        '<global> sample=source.wav loop_mode=one_shot pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction}\n'
    )
    static_offset, offset_depth, static_end = 1024, 129, 4096
    dynamic = folder / 'dynamic.sfz'
    dynamic.write_text(
        common + f'<region> key=60 offset={static_offset} offset_cc21={offset_depth} '
        f'end={static_end} end_cc22={end_depth}\n'
    )
    captures = [
        (
            static_offset + int(offset_depth * c / 127),
            max(0, min(static_end, static_end + int(end_depth * c / 127))),
        )
        for c in (first_cc, next_cc)
    ]
    fixed = folder / 'fixed.sfz'
    fixed.write_text(
        common
        + ''.join(
            f'<region> key={k} offset={a} end={b}\n'
            for k, (a, b) in enumerate(captures, 60)
        )
    )

    onset, change, retrigger = 256, 1024, 8192
    events = folder / 'dynamic.txt'
    events.write_text(
        f'0 c 21 {first_cc}\n0 c 22 {first_cc}\n{onset} n 60 127\n'
        f'{change} c 21 {next_cc}\n{change} c 22 {next_cc}\n'
        f'{retrigger} n 60 127\n'
    )
    fixed_events = folder / 'fixed.txt'
    fixed_events.write_text(f'{onset} n 60 127\n{retrigger} n 61 127\n')

    actual = _render(probe, dynamic, events)
    expected = _render(probe, fixed, fixed_events)
    np.testing.assert_allclose(actual, expected, rtol=0, atol=harness.FLOAT_ERROR)
    for tick, (start, _) in zip((onset, retrigger), captures, strict=True):
        frames = np.arange(start, start + 128)
        if direction == 'reverse':
            frames = rate - 1 - frames
        observed = actual[tick : tick + len(frames), 0]
        target = source[frames]
        # The frame pattern identifies the start independently of stereo gains.
        np.testing.assert_allclose(
            observed / observed[0],
            target / target[0],
            rtol=0,
            atol=1e-6,
        )

    _verify_portable_playback(
        dynamic,
        actual,
        captures,
        (onset, change, retrigger),
        first_cc,
        next_cc,
        reverse=direction == 'reverse',
    )


def _verify_portable_playback(
    sfz: Path,
    pinned: np.ndarray,
    captures: list[tuple[int, int]],
    event_ticks: tuple[int, int, int],
    first_cc: int,
    next_cc: int,
    *,
    reverse: bool,
) -> None:
    compiled = read(
        sfz,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    document = compiled.instrument
    converter = MidiConverter(
        source='bounds', binding=compiled.binding, instrument=document
    )
    onset, change, retrigger = event_ticks
    events = [
        e
        for tick, ordinal, message in (
            (0, 0, ControlChange(channel=1, controller=21, value=first_cc)),
            (0, 1, ControlChange(channel=1, controller=22, value=first_cc)),
            (onset, 0, NoteOn(channel=1, note=60, velocity=127)),
            (change, 0, ControlChange(channel=1, controller=21, value=next_cc)),
            (change, 1, ControlChange(channel=1, controller=22, value=next_cc)),
            (retrigger, 0, NoteOn(channel=1, note=60, velocity=127)),
        )
        for e in converter.feed(message, tick=tick, ordinal=ordinal)
    ]
    actions = prepare_trace(document.body, events, seed=0).actions
    source, rate = soundfile.read(sfz.parent / 'source.wav', always_2d=True)
    prepared = prepare(document, {document.assets[0].name: source})
    split = change + 137
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]

    for backend in ('numpy', 'native'):
        full = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        renderer = OfflineSampler(prepared, backend)
        first = renderer.advance(head, 0, split)
        saved = SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        renderer = OfflineSampler(prepared, backend)
        renderer.restore(saved)
        restored = np.concatenate((first, renderer.advance(tail, split, rate)))
        np.testing.assert_array_equal(restored, full)
        _assert_portable_window(
            full, source, pinned, captures, (onset, retrigger), reverse
        )
        soundfile.write(sfz.parent / f'{backend}.wav', full, rate, subtype='FLOAT')

    live = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=2)}, rate)
    rendered = np.empty_like(full)
    live.advance_into({'sampler': head}, [], 0, split, rendered[:split])
    snapshot = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, rendered[split:])
    np.testing.assert_allclose(rendered, full, rtol=0, atol=1e-12)
    live.restore(snapshot)
    replay = np.empty_like(rendered[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, rendered[split:])
    soundfile.write(sfz.parent / 'native-live.wav', rendered, rate, subtype='FLOAT')


def _assert_portable_window(
    audio: np.ndarray,
    source: np.ndarray,
    pinned: np.ndarray,
    captures: list[tuple[int, int]],
    note_ticks: tuple[int, int],
    reverse: bool,
) -> None:
    heard = np.zeros(len(audio), dtype=bool)
    for tick, (start, end) in zip(note_ticks, captures, strict=True):
        length = end - start + 1
        frames = np.arange(start, end + 1)
        if reverse:
            frames = len(source) - 1 - frames
        rendered = audio[tick : tick + length, 0]
        expected = source[frames, 0]
        np.testing.assert_allclose(
            rendered / rendered[0], expected / expected[0], rtol=0, atol=1e-12
        )
        heard[tick : tick + length] = True
    np.testing.assert_array_equal(audio[~heard], 0)
    # Compare phase at each shared onset. The pinned dynamic/static render above
    # also covers the intervening CC edit with sfizz's source stepping.
    for tick in note_ticks:
        authored = pinned[tick : tick + 128, 0]
        portable = audio[tick : tick + 128, 0]
        np.testing.assert_allclose(
            portable / portable[0], authored / authored[0], rtol=0, atol=1e-6
        )


def _render(probe: str, instrument: Path, events: Path) -> np.ndarray:
    raw = instrument.with_suffix('.f32')
    subprocess.run(
        [probe, str(instrument), str(events), str(raw)], check=True, timeout=120
    )
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    return audio
