import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile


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


def _render(probe: str, instrument: Path, events: Path) -> np.ndarray:
    raw = instrument.with_suffix('.f32')
    subprocess.run(
        [probe, str(instrument), str(events), str(raw)], check=True, timeout=120
    )
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    return audio
