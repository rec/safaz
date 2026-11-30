import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


def test_sfizz_pre_entry_loop_interpolates_both_taps_before_wrapping(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Fractional loop qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / 'fractional-loop-seam'
    folder.mkdir()
    rate = harness.RATE
    offset, start, end, fade = 120, 128, 192, 48
    source = np.zeros((rate, 2))
    source[offset] = 0.125
    # Left marks the outgoing tap and its lookahead past the loop. Right
    # marks the incoming tap and its lookahead into the loop.
    source[end - 2 : end + 1, 0] = [0.25, -0.5, 0.75]
    source[start - 2 : start + 2, 1] = [0.125, -0.25, 0.625, 0.125]
    soundfile.write(folder / 'source.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'transpose=-12 offset={offset} loop_mode=loop_continuous '
        f'loop_start={start} loop_end={end - 1} loop_crossfade=0.001\n'
    )
    # Start on a block boundary. The half-rate source wraps inside that
    # block, before the separate issue of a held source position at its end.
    onset = 256
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n')
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    wrap = onset + 2 * (end - offset)
    pre = np.asarray([end - 2, end - 1.5, end - 1, end - 0.5])
    post = np.asarray([start, start + 0.5, start + 1, start + 1.5])
    phase = (pre - (end - fade)) / fade
    knots = np.linspace(0, 1, 128)
    cosine = (1 - np.cos(np.pi * knots)) / 2
    outgoing_weight = np.interp(1 - phase, knots, cosine)
    incoming_weight = np.interp(phase, knots, cosine)
    outgoing = np.interp(pre, np.arange(rate), source[:, 0])
    incoming = np.interp(pre - (end - start), np.arange(rate), source[:, 1])
    expected = np.concatenate(
        (
            np.column_stack((outgoing * outgoing_weight, incoming * incoming_weight)),
            np.column_stack(
                (np.zeros(4), np.interp(post, np.arange(rate), source[:, 1]))
            ),
        )
    )
    # Isolate the source taps from sfizz's static stereo centre gains.
    gain = audio[onset] / source[offset]
    np.testing.assert_allclose(
        gain, 10 ** (6 / 20) / 2 * harness.MASTER_GAIN, rtol=0.001, atol=0
    )
    np.testing.assert_allclose(
        audio[wrap - 4 : wrap + 4], expected * gain, rtol=0, atol=harness.FLOAT_ERROR
    )
