import subprocess
from collections.abc import Callable
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_pre_entry_loop_interpolates_both_taps_before_wrapping(
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    record_property: Callable[[str, float], None],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Fractional loop qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'fractional-loop-seam-{direction}'
    folder.mkdir()
    rate = harness.RATE
    offset, start, end, fade = 120, 128, 192, 48
    source = np.zeros((rate, 2))
    source[offset] = 0.125
    # Left marks the outgoing tap and its lookahead past the loop. Right
    # marks the incoming tap and its lookahead into the loop.
    source[end - 2 : end + 1, 0] = [0.25, -0.5, 0.75]
    source[start - 2 : start + 2, 1] = [0.125, -0.25, 0.625, 0.125]
    path = folder / 'source.wav'
    soundfile.write(
        path, source if direction == 'forward' else source[::-1], rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} transpose=-12 offset={offset} '
        f'loop_mode=loop_continuous loop_start={start} loop_end={end - 1} '
        'loop_crossfade=0.001\n'
    )
    # Start on a block boundary. The half-rate source wraps inside that
    # block, before the separate issue of a held source position at its end.
    onset = 256
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n')
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    pinned = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), pinned, rate, subtype='FLOAT')

    wrap = onset + 2 * (end - offset)
    seam = slice(wrap - 4, wrap + 4)
    pre = np.asarray([end - 2, end - 1.5, end - 1, end - 0.5])
    post = np.asarray([start, start + 0.5, start + 1, start + 1.5])
    phase = (pre - (end - fade)) / fade
    knots = np.linspace(0, 1, 128)
    cosine = (1 - np.cos(np.pi * knots)) / 2
    outgoing_weight = np.interp(1 - phase, knots, cosine)
    incoming_weight = np.interp(phase, knots, cosine)
    outgoing = np.interp(pre, np.arange(rate), source[:, 0])
    incoming = np.interp(pre - (end - start), np.arange(rate), source[:, 1])
    after_wrap = np.column_stack(
        (np.zeros(4), np.interp(post, np.arange(rate), source[:, 1]))
    )
    expected_pinned = np.vstack(
        (
            np.column_stack((outgoing * outgoing_weight, incoming * incoming_weight)),
            after_wrap,
        )
    )
    # Isolate the source taps from sfizz's static stereo centre gains.
    center_gain = 10 ** (6 / 20) / 2
    gain = pinned[onset] / source[offset]
    np.testing.assert_allclose(
        gain, center_gain * harness.MASTER_GAIN, rtol=0.001, atol=0
    )
    np.testing.assert_allclose(
        pinned[seam], expected_pinned * gain, rtol=0, atol=harness.FLOAT_ERROR
    )

    compiled = read(
        sfz,
        reverse_coordinates='sfizz_stream',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    decoded = soundfile.read(path, always_2d=True)[0]
    prepared = sample_instrument.prepare(document, {document.assets[0].name: decoded})
    actions = sample_instrument.prepare_trace(
        document.body,
        [Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60)],
        seed=0,
    ).actions
    incoming_cosine = (1 - np.cos(np.pi * phase)) / 2
    expected_portable = np.vstack(
        (
            np.column_stack(
                (outgoing * (1 - incoming_cosine), incoming * incoming_cosine)
            ),
            after_wrap,
        )
    )
    table_difference = expected_pinned - expected_portable
    record_property('table_max_difference', float(np.max(np.abs(table_difference))))
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, rate
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='DOUBLE')
        portable_gain = rendered[onset] / source[offset]
        np.testing.assert_allclose(portable_gain, center_gain, rtol=0.001, atol=0)
        portable_seam = rendered[seam] / portable_gain
        np.testing.assert_allclose(portable_seam, expected_portable, rtol=0, atol=2e-12)
        measured = pinned[seam] / gain - portable_seam
        record_property(
            f'pinned_{backend}_max_difference', float(np.max(np.abs(measured)))
        )
        np.testing.assert_allclose(
            measured, table_difference, rtol=0, atol=harness.FLOAT_ERROR / np.min(gain)
        )
