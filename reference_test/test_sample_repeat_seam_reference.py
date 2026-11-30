import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from ufor.events import Release, Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
@pytest.mark.parametrize(
    ('source_rate', 'onset', 'period', 'note_off'),
    [
        pytest.param(48_000, 257, 255, None, id='restart-at-block-boundary'),
        pytest.param(36_000, 256, 257, None, id='fractional-restart'),
        pytest.param(48_000, 256, 257, 600, id='no-loop-repeats-during-release'),
    ],
)
def test_finite_sample_repeat_preserves_the_fractional_source_position(
    source_rate: int,
    onset: int,
    period: int,
    note_off: int | None,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'repeat-seam-{request.node.callspec.id}'
    folder.mkdir()

    offset, count = 64, 3
    terminal = offset + period
    end = terminal + 1
    audio = np.zeros((source_rate, 2))
    audio[:, 0] = 0.09375
    audio[:, 1] = 0.25
    audio[offset - 1 : offset + 3, 0] = [-0.125, 0.375, 0.125, -0.25]
    audio[terminal - 2 : terminal + 3, 0] = [-0.125, -0.375, 0.25, 0.625, -0.625]
    soundfile.write(
        folder / 'source.wav',
        audio if direction == 'forward' else audio[::-1],
        source_rate,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} offset={offset} end={end} ampeg_release=2 count={count}'
        + (' loop_mode=no_loop\n' if note_off is not None else '\n')
    )
    events = folder / 'events.txt'
    events.write_text(
        f'{onset} n 60 127\n' + (f'{note_off} f 60 0\n' if note_off is not None else '')
    )
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    reference = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', reference, harness.RATE, subtype='FLOAT')

    stride = source_rate / harness.RATE
    # The pinned probe repeats one source position at its first block
    # transition. Use the stream position clock after that held tick.
    next_block = (onset // 256 + 1) * 256
    hold = onset + int(np.ceil(count * period / stride)) + 1
    ticks = np.arange(onset, hold + 64)
    travelled = (ticks - onset - (ticks >= next_block)) * stride
    restarts = np.minimum(np.floor(travelled / period), count - 1)
    positions = offset + travelled - restarts * period
    expected = np.interp(positions, np.arange(source_rate), audio[:, 0])
    expected[ticks >= hold] = audio[end, 0]

    # The right channel is a constant source. It removes the current envelope
    # gain from the source-position comparison while the voice is audible.
    gain = reference[onset] / audio[offset]
    np.testing.assert_allclose(gain, harness.MASTER_GAIN, rtol=0, atol=0.002)
    assert np.min(reference[ticks, 1]) > 10 * harness.PCM_ERROR
    position_values = reference[ticks, 0] / reference[ticks, 1]
    position_values *= audio[offset, 1] * gain[1] / gain[0]
    np.testing.assert_allclose(
        position_values, expected, rtol=0, atol=harness.PCM_ERROR
    )
    if note_off is None:
        elapsed = np.arange(1, 65)
        expected_tail = reference[hold - 1, 1] * np.exp(-elapsed / 32)
        np.testing.assert_allclose(
            reference[hold : hold + 64, 1],
            expected_tail,
            rtol=0,
            atol=harness.PCM_ERROR,
        )
    else:
        assert reference[note_off + 24, 1] < reference[note_off - 1, 1]

    compiled = read(
        sfz,
        reverse_coordinates='sfizz_stream',
        sample_count_response='sfizz_repeat',
        sample_end_response='portable_hold',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    source = soundfile.read(folder / 'source.wav', always_2d=True)[0]
    prepared = sample_instrument.prepare(document, {document.assets[0].name: source})
    trace: list[Trigger | Release] = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60)
    ]
    if note_off is not None:
        trace.append(Release(tick=note_off, ordinal=1, part='main', trigger_id='note'))
    actions = sample_instrument.prepare_trace(document.body, trace, seed=0).actions
    portable_hold = hold - 1
    blocks = [0, next_block, portable_hold, harness.RATE]
    for backend in ('numpy', 'native'):
        renderer = sample_instrument.OfflineSampler(prepared, backend)
        parts = [
            renderer.advance([a for a in actions if lo <= a.tick < hi], lo, hi)
            for lo, hi in zip(blocks[:-1], blocks[1:], strict=True)
        ]
        rendered = np.concatenate(parts)
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        # The portable cursor advances through the block boundary. Align
        # source coordinates before comparing them with the pinned fixture.
        aligned = rendered[ticks - (ticks >= next_block)]
        gain = rendered[onset] / audio[offset]
        assert np.min(aligned[:, 1]) > 10 * harness.PCM_ERROR
        position_values = aligned[:, 0] / aligned[:, 1]
        position_values *= audio[offset, 1] * gain[1] / gain[0]
        np.testing.assert_allclose(
            position_values, expected, rtol=0, atol=harness.PCM_ERROR
        )
        if note_off is None:
            expected_tail = rendered[portable_hold - 1, 1] * np.exp(-np.arange(64) / 32)
            np.testing.assert_allclose(
                rendered[portable_hold : portable_hold + 64, 1],
                expected_tail,
                rtol=0,
                atol=harness.PCM_ERROR,
            )
        assert not np.any(rendered[portable_hold + 3000 :])
