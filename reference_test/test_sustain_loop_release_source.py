import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.sample_instrument import OfflineSampler, prepare, prepare_trace
from ufor.events import Release, Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    'note_off',
    [
        pytest.param(None, id='held'),
        pytest.param(1008, id='mid-block-during-fade'),
        pytest.param(1024, id='block-start-during-fade'),
        pytest.param(1089, id='at-prospective-wrap'),
        pytest.param(1120, id='after-prospective-wrap-in-same-block'),
    ],
)
def test_sfizz_sustain_loop_leaves_the_loop_before_sample_timed_release(
    note_off: int | None,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Sustain-loop release qualification requires the pinned sfizz probe'
        )
    _, _, _, output = reference_paths
    folder = output / f'sustain-loop-release-{request.node.callspec.id}'
    sfz, source = _write_sustain_loop(folder)
    rate = harness.RATE
    block = onset = ONSET
    start, end, fade = LOOP_START, LOOP_END, FADE
    fade_start = end - fade
    events = folder / 'events.txt'
    events.write_text(
        f'{onset} n 60 127\n' + (f'{note_off} f 60 0\n' if note_off is not None else '')
    )
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    frames = np.arange(onset + fade_start - 32, onset + end + 128)
    # sfizz repeats one source frame at the first block transition after onset.
    position = frames - onset - 1
    looping = np.ones(len(frames), dtype=bool)
    envelope = np.ones(len(frames))
    if note_off is not None:
        looping = frames < note_off // block * block
        envelope = np.exp(
            -9 * np.maximum(0, frames - note_off + 1) / (RELEASE_SECONDS * rate)
        )
    # The only possible wrap in the measured interval goes back to loop_start.
    position[looping & (position >= end)] -= end - start
    expected = source[position].copy()
    overlap = looping & (position >= fade_start)
    phase = (position[overlap] - fade_start) / fade
    knots = np.linspace(0, 1, 128)
    cosine = (1 - np.cos(np.pi * knots)) / 2
    expected[overlap] = (
        expected[overlap] * np.interp(1 - phase, knots, cosine)[:, None]
        + source[position[overlap] - (end - start)]
        * np.interp(phase, knots, cosine)[:, None]
    )
    # The loop exits at the render boundary. Gain moves at the MIDI frame.
    gain = 10 ** (6 / 20) / 2 * harness.MASTER_GAIN
    np.testing.assert_allclose(
        audio[frames],
        expected * (gain * envelope[:, None]),
        rtol=0,
        atol=harness.PCM_ERROR,
    )


@pytest.mark.parametrize(
    'note_off',
    [
        pytest.param(None, id='held'),
        pytest.param(1008, id='during-fade'),
        pytest.param(1024, id='on-alternate-partition-boundary'),
        pytest.param(1088, id='at-prospective-wrap'),
        pytest.param(1120, id='after-wrap'),
    ],
)
def test_portable_sustain_loop_releases_on_the_event_independent_of_partition(
    note_off: int | None, tmp_path: Path
) -> None:
    sfz, source = _write_sustain_loop(tmp_path / 'sustain-loop')
    compiled = read(
        sfz,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    path = sfz.with_name('source.wav')
    decoded = soundfile.read(path, always_2d=True)[0]
    prepared = prepare(document, {document.assets[0].name: decoded})
    events: list[Trigger | Release] = [
        Trigger(tick=ONSET, ordinal=0, part='main', trigger_id='note', key=60)
    ]
    if note_off is not None:
        events.append(Release(tick=note_off, ordinal=1, part='main', trigger_id='note'))
    actions = prepare_trace(document.body, events, seed=0).actions

    wrap = ONSET + LOOP_END
    window = slice(ONSET + LOOP_END - FADE - 32, wrap + 128)
    ticks = np.arange(window.start, window.stop)
    position = ticks - ONSET
    span = LOOP_END - LOOP_START
    # Release at the wrap frame wins, but an earlier wrap remains in the
    # cursor after release. A release in the overlap cuts the incoming tap.
    if note_off is None or note_off > wrap:
        position[ticks >= wrap] -= span
    expected = source[position].copy()
    overlap = (position >= LOOP_END - FADE) & (position < LOOP_END)
    if note_off is not None:
        overlap &= ticks < note_off
    angle = np.pi * (position[overlap] - (LOOP_END - FADE)) / FADE
    incoming = ((1 - np.cos(angle)) / 2)[:, None]
    expected[overlap] = (
        expected[overlap] * (1 - incoming) + source[position[overlap] - span] * incoming
    )
    if note_off is not None:
        expected *= np.exp(
            -9 * np.maximum(ticks - note_off, 0) / (RELEASE_SECONDS * harness.RATE)
        )[:, None]
    expected *= 10 ** (6 / 20) / 2

    boundaries = [0, 512, 967, 1024, wrap, 1115, harness.RATE]
    for backend in ('numpy', 'native'):
        renderer = OfflineSampler(prepared, backend)
        rendered = renderer.advance(actions, 0, harness.RATE)
        renderer = OfflineSampler(prepared, backend)
        partitioned = np.concatenate(
            [
                renderer.advance([a for a in actions if lo <= a.tick < hi], lo, hi)
                for lo, hi in zip(boundaries[:-1], boundaries[1:], strict=True)
            ]
        )
        soundfile.write(
            path.with_name(f'{backend}.wav'), rendered, harness.RATE, subtype='DOUBLE'
        )
        np.testing.assert_allclose(rendered[window], expected, rtol=0, atol=5e-10)
        np.testing.assert_allclose(partitioned, rendered, rtol=0, atol=2e-12)


def _write_sustain_loop(folder: Path) -> tuple[Path, np.ndarray]:
    folder.mkdir()
    source = np.zeros((harness.RATE, 2))
    fade_start = LOOP_END - FADE
    source[: LOOP_START - FADE] = (0.125, 0.0625)
    source[LOOP_START - FADE : LOOP_START] = (0, 0.25)
    source[LOOP_START:fade_start] = (0.125, 0.0625)
    source[fade_start:LOOP_END] = (0.25, 0)
    source[LOOP_END:] = (-0.125, -0.25)
    soundfile.write(folder / 'source.wav', source, harness.RATE, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'loop_mode=loop_sustain loop_start={LOOP_START} loop_end={LOOP_END - 1} '
        f'loop_crossfade={FADE / harness.RATE:.12f} ampeg_release={RELEASE_SECONDS}\n'
    )
    return sfz, source


ONSET = LOOP_START = 256
LOOP_END = 832
FADE = 128
RELEASE_SECONDS = 0.04
