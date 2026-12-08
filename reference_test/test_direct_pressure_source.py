import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, prepare, prepare_trace
from middy.messages import ChannelPressure, NoteOn
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('suffix', 'first_key', 'boosted'),
    [
        pytest.param('chanaft', 60, (False, False), id='named-channel-ignored'),
        pytest.param('polyaft', 60, (False, False), id='named-poly-ignored'),
        pytest.param('oncc129', 60, (True, False), id='extended-channel'),
        pytest.param('oncc130', 60, (True, False), id='extended-poly-low-first'),
        pytest.param('oncc130', 61, (False, True), id='extended-poly-high-first'),
    ],
)
def test_sfizz_direct_pitch_and_volume_pressure_follow_extended_controllers(
    suffix: str,
    first_key: int,
    boosted: tuple[bool, bool],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct pressure qualification requires the pinned sfizz MIDI probe'
        )
    _, _, _, output = reference_paths
    folder = output / f'direct-pressure-{request.node.callspec.id}'
    folder.mkdir()

    rate = harness.RATE
    frequency = 500
    peak = 0.125
    sample = peak * np.sin(2 * np.pi * frequency * np.arange(rate) / rate)
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav pitch_keytrack=0 amp_veltrack=0 '
        'loop_mode=loop_continuous loop_start=0 loop_end=4799 '
        f'pitch_{suffix}=1200 volume_{suffix}=6\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    messages = (
        '2048 p 127 0\n5120 p 0 0\n'
        if suffix in ('chanaft', 'oncc129')
        else '2048 k 60 127\n5120 k 60 0\n5120 k 61 127\n'
    )
    events = folder / 'events.txt'
    second_key = 61 if first_key == 60 else 60
    events.write_text(f'256 n {first_key} 127\n512 n {second_key} 127\n' + messages)
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    # Both destinations share the same generic pressure controller. For CC130
    # the first voice requesting it selects the key for the whole render block.
    _assert_held_pressure(audio, frequency, peak, boosted)
    if suffix == 'oncc129':
        for backend, rendered in _render_portable_pressure(sfz).items():
            soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
            _assert_held_pressure(rendered, frequency, peak, boosted)


@pytest.mark.parametrize(
    ('right_step', 'right_targets'),
    [
        pytest.param(3, (0.25, 0.75, 0), id='shared-normalized-step'),
        pytest.param(6, (0.5, 0, 0.5), id='separate-normalized-step'),
    ],
)
@pytest.mark.parametrize('smooth_ms', [0, 2])
def test_sfizz_poly_pressure_maps_the_last_event_before_shared_callback_smoothing(
    right_step: int,
    right_targets: tuple[float, float, float],
    smooth_ms: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct pressure qualification requires the pinned sfizz MIDI probe'
        )
    _, _, _, output = reference_paths
    folder = output / f'poly-pressure-callback-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    peak = 0.0625
    soundfile.write(folder / 'sample.wav', np.full(rate, peak), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<curve> curve_index=7 v000=0.875 v127=0\n'
        '<global> sample=sample.wav amp_veltrack=0 ampeg_release=0.002 '
        f'volume_curvecc130=7 volume_smoothcc130={smooth_ms}\n'
        '<region> key=60 pan=-100 volume_oncc130=6 volume_stepcc130=1.5\n'
        f'<region> key=61 pan=100 volume_oncc130=12 volume_stepcc130={right_step}\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 n 60 127\n320 n 61 127\n'
        '352 k 60 127\n384 k 60 64\n448 k 61 32\n'
        '640 k 60 16\n700 k 61 127\n'
        '900 k 60 127\n960 k 61 0\n1024 f 60 0\n'
        '4160 n 60 127\n4224 k 60 127\n'
    )
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')

    block = 256
    ramp = np.minimum(np.arange(1, block + 1) / max(1, rate * smooth_ms / 1000), 1)
    # A callback without voices already maps and quantizes zero pressure.
    right_at_zero = 0.75 if right_step == 3 else 0.5
    previous = np.array([0.75, right_at_zero])
    gain = peak * 10 ** (3 / 20) * harness.MASTER_GAIN
    for index, (left, right) in enumerate(
        zip((0.25, 0.75, 0), right_targets, strict=True), start=1
    ):
        start = index * block
        target = np.array([left, right])
        mapped = previous + ramp[:, None] * (target - previous)
        expected = gain * 10 ** (mapped * np.array([6, 12]) / 20)
        if start == 256:
            expected[:64, 1] = 0
        np.testing.assert_allclose(
            audio[start : start + block], expected, rtol=0, atol=3e-6
        )
        previous = target
    # The first voice still owns the controller during its release and terminal fade.
    handover = 3840
    expected_right = gain * 10 ** (previous[1] * 12 / 20)
    np.testing.assert_allclose(
        audio[1024:handover, 1], expected_right, rtol=0, atol=3e-6
    )
    right = previous[1] + ramp * (right_at_zero - previous[1])
    expected_right = gain * 10 ** (right * 12 / 20)
    np.testing.assert_allclose(
        audio[handover : handover + block, 1], expected_right, rtol=0, atol=3e-6
    )
    np.testing.assert_allclose(
        audio[handover : handover + block, 0], 0, rtol=0, atol=3e-6
    )
    # The new note reuses the first render slot. Its queued pressure controls
    # the shared route from the callback boundary, before the note starts.
    reuse = handover + block
    right = right_at_zero * (1 - ramp) if right_step == 3 else right_at_zero
    np.testing.assert_allclose(
        audio[reuse : reuse + block, 1],
        gain * 10 ** (right * 12 / 20),
        rtol=0,
        atol=3e-6,
    )
    np.testing.assert_allclose(audio[reuse:4160, 0], 0, rtol=0, atol=3e-6)


def _render_portable_pressure(sfz: Path) -> dict[str, np.ndarray]:
    imported = read(
        sfz,
        pitch_cc_response='portable_ramp',
        volume_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    assert imported.binding is not None
    score = imported.instrument
    (asset,) = score.assets
    decoded = soundfile.read(sfz.with_name('sample.wav'), always_2d=True)[0]
    definition = prepare(score, {asset.name: decoded})
    converter = MidiConverter(
        source='direct-pressure', binding=imported.binding, instrument=score
    )
    timeline = [
        (256, NoteOn(channel=1, note=60, velocity=127)),
        (512, NoteOn(channel=1, note=61, velocity=127)),
        (2048, ChannelPressure(channel=1, pressure=127)),
        (5120, ChannelPressure(channel=1, pressure=0)),
    ]
    events = [
        e
        for i, (t, m) in enumerate(timeline)
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = prepare_trace(score.body, events, seed=0).actions
    return {
        backend: OfflineSampler(definition, backend).advance(actions, 0, harness.RATE)
        * harness.MASTER_GAIN
        for backend in ('numpy', 'native')
    }


def _assert_held_pressure(
    audio: np.ndarray, frequency: int, peak: float, boosted: tuple[bool, bool]
) -> None:
    gain = 10 ** (3 / 20) * harness.MASTER_GAIN
    for start, active in zip((896, 3328, 6912), (False, *boosted), strict=True):
        ticks = np.arange(start, start + 960)
        angle = 2 * np.pi * frequency * (2 if active else 1) * ticks / harness.RATE
        basis = np.column_stack((np.sin(angle), np.cos(angle)))
        coefficients = 2 * basis.T @ audio[ticks] / len(ticks)
        np.testing.assert_allclose(
            audio[ticks], basis @ coefficients, rtol=0, atol=harness.PCM_ERROR
        )
        np.testing.assert_allclose(
            np.linalg.norm(coefficients, axis=0),
            peak * gain * (10 ** (6 / 20) if active else 1),
            rtol=0.002,
            atol=harness.PCM_ERROR,
        )
