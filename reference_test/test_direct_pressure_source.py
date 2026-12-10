import subprocess
from pathlib import Path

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
from filter_oracle import FilterSpec, apply_filters
from middy.messages import ChannelPressure, ControlChange, NoteOff, NoteOn, PolyPressure
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.flex_envelope import FlexEnvelopeResponse
from safaz.model import SfzMidiBindingRequest
from safaz.modulators import LfoDepthResponse, LfoRateResponse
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
@pytest.mark.parametrize('curve_index', [0, 1, 4, 7])
def test_sfizz_poly_pressure_maps_the_last_event_before_shared_callback_smoothing(
    right_step: int,
    right_targets: tuple[float, float, float],
    smooth_ms: int,
    curve_index: int,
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
    defaults, explicit = {
        1: ('set_cc7=127 set_cc10=0', 'volume_oncc10=1 '),
        4: ('set_cc7=0 set_cc11=0', 'volume_oncc7=1 volume_oncc11=1 '),
    }.get(curve_index, ('set_cc7=127', ''))
    curve = f'volume_curvecc130={curve_index} ' if curve_index else ''
    sfz.write_text(
        f'<control> {defaults}\n'
        f'<curve> curve_index={curve_index} v000=0.875 v127=0\n'
        '<global> sample=sample.wav amp_veltrack=0 ampeg_release=0.002 '
        f'{explicit}{curve}volume_smoothcc130={smooth_ms}\n'
        '<region> key=60 pan=-100 volume_oncc130=6 volume_stepcc130=1.5\n'
        f'<region> key=61 pan=100 volume_oncc130=12 volume_stepcc130={right_step}\n'
    )
    timeline = [
        (256, 'n', 60, 127),
        (320, 'n', 61, 127),
        (352, 'k', 60, 127),
        (384, 'k', 60, 64),
        (448, 'k', 61, 32),
        (640, 'k', 60, 16),
        (700, 'k', 61, 127),
        (900, 'k', 60, 127),
        (960, 'k', 61, 0),
        (1024, 'f', 60, 0),
        (4160, 'n', 60, 127),
        (4224, 'k', 60, 127),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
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
    for actual in _render_callback_pressure(sfz, events, timeline, probe, audio):
        np.testing.assert_allclose(
            actual[: reuse + block, 1], audio[: reuse + block, 1], rtol=0, atol=3e-6
        )
        release = 1024
        # The portable amplitude envelope emits its captured level on note-off.
        np.testing.assert_allclose(
            actual[release + 1 : handover, 0],
            audio[release : handover - 1, 0],
            rtol=0,
            atol=3e-6,
        )
        for start, end in [(0, release), (handover, reuse + block)]:
            np.testing.assert_allclose(
                actual[start:end, 0], audio[start:end, 0], rtol=0, atol=3e-6
            )


def test_sfizz_callback_key_pressure_moves_pitch_amplitude_and_pan_together(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct pressure qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / 'poly-pressure-pitch-amplitude-pan'
    folder.mkdir()
    rate = harness.RATE
    sample = (2048 + np.minimum(np.arange(rate), 8192)) / 32768
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        'pitch_oncc130=1200 pitch_curvecc130=2 pitch_smoothcc130=2 pitch_stepcc130=300 '
        'amplitude_oncc130=100 amplitude_curvecc130=2 amplitude_smoothcc130=2 '
        'amplitude_stepcc130=25 pan_oncc130=200 pan_curvecc130=2 pan_smoothcc130=2 '
        'pan_stepcc130=50\n'
    )
    timeline = [
        (256, 'n', 60, 127),
        (384, 'k', 60, 64),
        (744, 'k', 60, 16),
        (920, 'k', 60, 96),
        (1130, 'k', 60, 32),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    for actual in _render_callback_pressure(sfz, events, timeline, probe, audio):
        np.testing.assert_allclose(actual[:1536], audio[:1536], rtol=0, atol=5e-4)


@pytest.mark.parametrize(
    'requester',
    [
        pytest.param('volume_oncc130=0', id='direct'),
        pytest.param('lfo1_freq=12 lfo1_volume=6 lfo1_freq_oncc130=0', id='lfo-rate'),
        pytest.param('lfo1_freq=12 lfo1_volume_oncc130=0', id='lfo-depth'),
        pytest.param(
            'eg1_time0=0 eg1_level0=1 eg1_time1=.01 eg1_level1=1 '
            'eg1_sustain=1 eg1_time2=.01 eg1_level2=0 eg1_volume_oncc130=0',
            id='envelope-depth',
        ),
    ],
)
def test_sfizz_callback_key_pressure_keeps_a_zero_depth_requester(
    requester: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct pressure qualification requires the pinned sfizz MIDI probe'
        )
    folder = reference_paths[3] / f'poly-pressure-zero-depth-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    peak = 0.0625
    soundfile.write(folder / 'sample.wav', np.full(rate, peak), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav amp_veltrack=0\n'
        f'<region> key=60 pan=-100 {requester}\n'
        '<region> key=61 pan=100 volume_oncc130=12\n'
    )
    timeline = [
        (256, 'n', 60, 127),
        (320, 'n', 61, 127),
        (384, 'k', 61, 127),
        (800, 'k', 60, 127),
        (1536, 'f', 60, 0),
        (1536, 'f', 61, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    gain = peak * 10 ** (3 / 20) * harness.MASTER_GAIN
    np.testing.assert_allclose(audio[320:768, 1], gain, rtol=0, atol=3e-6)
    np.testing.assert_allclose(
        audio[768:1024, 1], gain * 10 ** (12 / 20), rtol=0, atol=3e-6
    )
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
        flex_envelope_response='sfizz_callback',
        replay_from=768,
    ):
        np.testing.assert_allclose(actual[:1024], audio[:1024], rtol=0, atol=3e-6)


@pytest.mark.parametrize('curve', [3, 7], ids=['built-in', 'custom'])
def test_flex_volume_shares_the_direct_callback_pressure_source(
    curve: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Flexible envelope qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'flex-poly-pressure-{curve}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(
        folder / 'sample.wav', np.full(rate, 0.0625), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    custom_curve = '<curve> curve_index=7 v000=1 v127=0\n' if curve == 7 else ''
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'{custom_curve}'
        '<global> sample=sample.wav amp_veltrack=0\n'
        '<region> key=60 pan=-100 volume_oncc130=12 volume_stepcc130=3 '
        f'volume_curvecc130={curve} volume_smoothcc130=4\n'
        '<region> key=61 pan=100 eg1_time0=0 eg1_level0=1 eg1_time1=.01 '
        'eg1_level1=1 eg1_sustain=1 eg1_time2=.01 eg1_level2=0 '
        'eg1_volume_oncc130=12 eg1_volume_stepcc130=3 '
        f'eg1_volume_curvecc130={curve} eg1_volume_smoothcc130=4\n'
    )
    first, second = (60, 61) if curve == 3 else (61, 60)
    timeline = [
        (256, 'n', first, 127),
        (320, 'n', second, 127),
        (980, 'k', second, 127),
        (1180, 'k', first, 127),
        (1820, 'k', first, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    np.testing.assert_array_equal(audio[900:1100, 0], audio[900:1100, 1])
    assert audio[1760, 0] < audio[900, 0] / 2
    for actual in _render_callback_pressure(
        sfz, events, timeline, probe, audio, flex_envelope_response='sfizz_callback'
    ):
        np.testing.assert_allclose(actual[:4096], audio[:4096], rtol=0, atol=3e-6)


@pytest.mark.parametrize('depth_enabled', [False, True], ids=['rate', 'rate-and-depth'])
def test_numbered_lfo_rate_uses_the_first_requesting_key(
    depth_enabled: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Numbered LFO rate qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'lfo-rate-poly-pressure-{depth_enabled}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(
        folder / 'sample.wav', np.full(rate, 0.0625), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    lfo_depth_response: LfoDepthResponse = (
        'portable_step' if depth_enabled else 'diagnose'
    )
    depth = (
        'lfo1_volume_oncc130=12 lfo1_volume_stepcc130=3 '
        'lfo1_volume_curvecc130=7 lfo1_volume_smoothcc130=4'
        if depth_enabled
        else ''
    )
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<curve> curve_index=7 v000=0 v064=0.25 v127=1\n'
        '<global> sample=sample.wav amp_veltrack=0 lfo1_wave=0 lfo1_volume=6 '
        'lfo1_freq=0 lfo1_freq_oncc130=24 lfo1_freq_stepcc130=6 '
        f'lfo1_freq_curvecc130=7 lfo1_freq_smoothcc130=4 {depth}\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    timeline = [
        (256, 'n', 60, 127),
        (320, 'n', 61, 127),
        (700, 'k', 61, 127),
        (1180, 'k', 60, 96),
        (2390, 'k', 60, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    assert np.ptp(audio[400:1000, 0]) == 0
    assert np.ptp(audio[1400:2300, 0]) > 0.02
    np.testing.assert_array_equal(audio[400:4096, 0], audio[400:4096, 1])
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_rate_response='portable_step',
        lfo_depth_response=lfo_depth_response,
    ):
        np.testing.assert_allclose(actual[:4096], audio[:4096], rtol=0, atol=3e-6)


@pytest.mark.parametrize('generator', ['lfo1', 'eg1'])
@pytest.mark.parametrize(
    ('target', 'channels', 'base', 'depth', 'tolerance'),
    [
        pytest.param('pitch', 1, -75, 150, harness.PCM_ERROR, id='pitch'),
        pytest.param('amplitude', 1, 50, 100, 3e-6, id='signed-amplitude'),
        pytest.param('pan', 1, -30, 60, 5e-4, id='mono-pan'),
        pytest.param('pan', 2, -30, 60, 5e-4, id='stereo-balance'),
        pytest.param('position', 2, -30, 60, 5e-4, id='output-position'),
        pytest.param('width', 2, -30, 60, 5e-4, id='stereo-width'),
    ],
)
def test_generator_depth_uses_the_first_requesting_key(
    generator: str,
    target: str,
    channels: int,
    base: int,
    depth: int,
    tolerance: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generator depth qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'{generator}-depth-poly-pressure-{target}-{channels}'
    folder.mkdir()
    rate = harness.RATE
    sample = np.full((rate, channels), 1 / 8)
    if target == 'pitch':
        sample[:, 0] += np.minimum(np.arange(rate), 8192) / 32768
    if channels == 2:
        sample[:, 1] = 1 / 16
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    shape = (
        'lfo1_wave=0 lfo1_freq=12'
        if generator == 'lfo1'
        else 'eg1_time0=0 eg1_level0=0 eg1_time1=.025 eg1_level1=1 '
        'eg1_time2=.05 eg1_level2=-1 eg1_sustain=2 eg1_time3=.02 eg1_level3=0'
    )
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav pitch_keytrack=0 amp_veltrack=0 '
        f'{shape} {generator}_{target}={base} '
        f'{generator}_{target}_oncc130={depth} {generator}_{target}_smoothcc130=2\n'
        '<region> key=60\n'
        '<region> key=61\n'
    )
    notes = [(256, 'n', 60, 127), (320, 'n', 61, 127)]
    timeline = [
        *notes,
        (700, 'k', 61, 127),
        (1300, 'k', 60, 127),
        (2400, 'k', 60, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, 256, preload=True
    )
    neutral = folder / 'no-pressure.txt'
    neutral.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in notes))
    baseline = _probe_callback_pressure(
        sfz, neutral, folder / 'no-pressure.f32', probe, 256, preload=True
    )
    np.testing.assert_array_equal(audio[:1280], baseline[:1280])
    # Keep the tighter LFO amplitude bound and allow the small moving-envelope residual.
    limit = (
        harness.PCM_ERROR if generator == 'eg1' and target == 'amplitude' else tolerance
    )
    assert np.max(np.abs(audio[1536:2304] - baseline[1536:2304])) > 8 * limit
    rendered = _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_depth_response='portable_step',
        flex_envelope_response='sfizz_callback',
        replay_from=1280,
        preload=True,
    )
    for actual in rendered:
        np.testing.assert_allclose(actual[:4096], audio[:4096], rtol=0, atol=limit)
    for actual in rendered[1:]:
        np.testing.assert_allclose(
            actual[:4096], rendered[0][:4096], rtol=0, atol=harness.FLOAT_ERROR
        )


@pytest.mark.parametrize('generator', ['lfo1', 'eg1'])
@pytest.mark.parametrize(
    ('target', 'settings', 'depth'),
    [
        ('cutoff', 'fil_type=lpf_2p cutoff=2000', 1200),
        ('cutoff2', 'fil_type=lpf_2p cutoff=4500 fil2_type=lpf_2p cutoff2=2200', 1200),
        ('resonance', 'fil_type=lpf_2p cutoff=2000 resonance=12', 6),
        (
            'resonance2',
            'fil_type=lpf_2p cutoff=4500 fil2_type=lpf_2p cutoff2=2200 resonance2=12',
            6,
        ),
        ('eq1freq', 'eq1_freq=2200 eq1_gain=8 eq1_bw=0.5', 1200),
        ('eq1gain', 'eq1_freq=2200 eq1_gain=8 eq1_bw=0.5', 6),
        ('eq1bw', 'eq1_freq=1600 eq1_gain=8 eq1_bw=1', 0.5),
    ],
)
def test_filter_and_eq_depth_share_callback_key_pressure(
    generator: str,
    target: str,
    settings: str,
    depth: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Filter and EQ depth qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'{generator}-depth-poly-pressure-{target}'
    folder.mkdir()
    rate = harness.RATE
    sample = np.sin(2 * np.pi * 2000 * np.arange(rate) / rate) / 16
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    shape = (
        'lfo1_wave=6 lfo1_freq=0'
        if generator == 'lfo1'
        else 'eg1_time0=0 eg1_level0=-1 eg1_time1=.01 eg1_level1=-1 '
        'eg1_sustain=1 eg1_time2=.01 eg1_level2=0'
    )
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav pitch_keytrack=0 amp_veltrack=0 '
        f'{settings} {shape} {generator}_{target}_oncc130={depth}\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    timeline = [
        (512, 'n', 60, 127),
        (512, 'n', 61, 127),
        (1028, 'k', 61, 127),
        (2052, 'k', 60, 127),
        (4100, 'k', 60, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, 256, preload=True
    )
    np.testing.assert_array_equal(audio[:6000, 0], audio[:6000, 1])
    # Offset windows by multiples of the source period (24 frames) when
    # comparing samples, so their differences reflect only the filter.
    before, held, restored = slice(1344, 1728), slice(3072, 3456), slice(4800, 5184)
    assert np.max(np.abs(audio[held] - audio[before])) > 8 * harness.PCM_ERROR
    np.testing.assert_allclose(
        audio[restored], audio[before], atol=harness.PCM_ERROR, rtol=0
    )
    rendered = _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_depth_response='portable_step',
        flex_envelope_response='sfizz_callback',
        replay_from=2048,
        preload=True,
    )
    for actual in rendered:
        for window in (before, held, restored):
            # sfizz repeats one source frame at the first subsequent callback
            # of these notes. Use the same source phase in the settled windows.
            reference = audio[window.start + 1 : window.stop + 1]
            np.testing.assert_allclose(
                actual[window], reference, rtol=0, atol=2 * harness.PCM_ERROR
            )
    for actual in rendered[1:]:
        np.testing.assert_allclose(
            actual[:6000], rendered[0][:6000], rtol=0, atol=harness.FLOAT_ERROR
        )


@pytest.mark.parametrize(
    ('prefix', 'crosses_zero', 'cc'),
    [
        pytest.param('lfo1', False, 21, id='numbered-cc'),
        pytest.param('lfo1', False, 129, id='numbered-pressure'),
        pytest.param('amplfo', False, 21, id='legacy-cc'),
        pytest.param('amplfo', False, 129, id='legacy-pressure'),
        pytest.param('amplfo', True, 21, id='signed-volume-cc'),
        pytest.param('amplfo', True, 129, id='signed-volume-pressure'),
        pytest.param('pitchlfo', True, 21, id='signed-pitch-cc'),
        pytest.param('pitchlfo', True, 129, id='signed-pitch-pressure'),
        pytest.param('pitchlfo', True, 130, id='signed-pitch-key-pressure'),
        pytest.param('fillfo', True, 129, id='signed-filter-pressure'),
        pytest.param('fillfo', True, 130, id='signed-filter-key-pressure'),
    ],
)
def test_lfo_part_controls_preserve_callback_timing(
    cc: int,
    prefix: str,
    crosses_zero: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('LFO qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'{prefix}-rate-depth-cc{cc}-{crosses_zero}'
    folder.mkdir()
    rate = harness.RATE
    settings = ''
    source = np.full(rate, 0.0625)
    if prefix == 'pitchlfo':
        source = 0.0625 + np.arange(rate) / (8 * rate)
    elif prefix == 'fillfo':
        settings = 'cutoff=2000 fil_type=lpf_2p'
        source = 0.0625 * np.sin(2 * np.pi * 2000 * np.arange(rate) / rate)
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    controls = 'set_cc21=25' if cc == 21 else ''
    knots = (
        'v000=0.125 v064=0.625 v127=1'
        if cc == 21
        else 'v000=0.375 v064=0.125 v127=0.25'
    )
    depth = 'volume' if prefix == 'lfo1' else 'depth'
    base = 600 if prefix in ('pitchlfo', 'fillfo') else 6
    if prefix != 'lfo1' and cc in (129, 130):
        suffix = 'chanaft' if cc == 129 else 'polyaft'
        modulation = f'{prefix}_freq{suffix}=24 {prefix}_depth{suffix}={-2 * base}'
        if not crosses_zero:
            base = -base
    else:
        amount = -2 * base if crosses_zero else 2 * base
        curve = 0 if crosses_zero else 7
        modulation = (
            f'{prefix}_freq_oncc{cc}=24 {prefix}_freq_stepcc{cc}=6 '
            f'{prefix}_freq_curvecc{cc}={curve} {prefix}_freq_smoothcc{cc}=4 '
            f'{prefix}_{depth}_oncc{cc}={amount} '
            f'{prefix}_{depth}_curvecc{cc}={curve} {prefix}_{depth}_smoothcc{cc}=4'
        )
        if not crosses_zero:
            modulation += f' {prefix}_{depth}_stepcc{cc}=3'
    sfz.write_text(
        f'<control> set_cc7=127 {controls}\n'
        f'<curve> curve_index=7 {knots}\n'
        f'<global> sample=sample.wav amp_veltrack=0 pitch_keytrack=0 {settings} '
        f'{prefix}_wave=0 {prefix}_{depth}={base} {prefix}_freq=0 {modulation}\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    timeline = [
        (256, 'n', 60, 127),
        (256, 'n', 61, 127),
    ]
    for frame, value in [(639, 96), (716, 127), (1974, 0)]:
        if cc == 130:
            timeline.extend((frame, 'k', key, value) for key in (60, 61))
        else:
            timeline.append(
                (frame, 'p', value, 0) if cc == 129 else (frame, 'c', cc, value)
            )
    timeline.extend([(4608, 'f', 60, 0), (4608, 'f', 61, 0)])
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, 256, preload=True
    )
    if prefix != 'pitchlfo':
        assert np.ptp(audio[800:1900, 0]) > 0.02
    np.testing.assert_array_equal(audio[256:4096, 0], audio[256:4096, 1])
    expected = audio[:4096]
    if prefix == 'fillfo':
        # Compare moving filter coefficients against the portable filter topology.
        # The SFZ round-trip separately checks pinned sfizz's moving filter.
        frames = np.arange(256, 4096)
        pressure = np.interp(
            frames, [512, 639, 716, 1792, 1974], [0, 96 / 127, 1, 1, 0]
        )
        phase = (0.25 + np.r_[0, np.cumsum(24 * pressure[:-1]) / rate]) % 1
        triangle = 1 - 4 * np.abs(phase - 0.5)
        cutoffs = 2000 * 2 ** ((600 - 1200 * pressure) * triangle / 1200)
        decoded, _ = soundfile.read(
            folder / 'sample.wav', frames=len(frames), always_2d=True
        )
        filtered = apply_filters(
            decoded, [FilterSpec(response='lpf_2p')], [cutoffs], rate
        )
        expected = np.zeros_like(expected)
        expected[256:] = filtered * (10 ** (3 / 20) * harness.MASTER_GAIN)
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_rate_response='sfizz_callback',
        lfo_depth_response='sfizz_callback',
        replay_from=1792,
        preload=True,
    ):
        tolerance = (
            harness.PCM_ERROR
            if prefix in ('pitchlfo', 'fillfo')
            else 3 * harness.FLOAT_ERROR
        )
        np.testing.assert_allclose(actual[:4096], expected, rtol=0, atol=tolerance)


@pytest.mark.parametrize(
    ('rate_opcode', 'depth_opcode', 'base_rate', 'base_depth', 'rate_cc', 'depth_cc'),
    [
        pytest.param('amplfo_freqpolyaft=24', '', 0, 6, 24, 0, id='rate'),
        pytest.param('', 'amplfo_depthpolyaft=12', 12, 0, 0, 12, id='depth'),
        pytest.param(
            'amplfo_freqpolyaft=24', 'amplfo_depthpolyaft=-12', 0, 6, 24, -12, id='both'
        ),
    ],
)
@pytest.mark.parametrize('second_onset', [256, 940], ids=['held-keys', 'joining-key'])
@pytest.mark.parametrize('block', [128, 256])
def test_pinned_legacy_poly_pressure_interpolates_each_held_key(
    rate_opcode: str,
    depth_opcode: str,
    base_rate: int,
    base_depth: int,
    rate_cc: int,
    depth_cc: int,
    second_onset: int,
    block: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Legacy LFO qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'legacy-poly-pressure-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(
        folder / 'sample.wav', np.full(rate, 0.0625), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav amp_veltrack=0 pitch_keytrack=0 amplfo_wave=0 '
        f'amplfo_freq={base_rate} amplfo_depth={base_depth} '
        f'{rate_opcode} {depth_opcode}\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    timeline = [
        (256, 'n', 60, 127),
        (second_onset, 'n', 61, 127),
        (520, 'k', 62, 127),
        (639, 'k', 60, 96),
        (700, 'k', 61, 32),
        (716, 'k', 60, 127),
        (1019, 'k', 61, 64),
        (1974, 'k', 60, 0),
        (2300, 'k', 61, 127),
        (2390, 'k', 61, 0),
    ]
    events = folder / 'events.txt'
    timeline.sort(key=lambda e: e[0])
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    raw = folder / 'reference.f32'
    audio = _probe_callback_pressure(sfz, events, raw, probe, block, preload=True)
    for channel, (key, onset) in enumerate(((60, 256), (61, second_onset))):
        ticks = [0]
        values = [0]
        for frame, kind, event_key, value in timeline:
            if kind == 'k' and event_key == key:
                start = frame // block * block
                if start > ticks[-1]:
                    ticks.append(start)
                    values.append(values[-1])
                ticks.append(frame)
                values.append(value)
        np.testing.assert_allclose(audio[:onset, channel], 0, atol=1e-15, rtol=0)
        frames = np.arange(onset, 4096)
        norm = np.interp(frames, ticks, values) / 127
        # A joining oscillator reads rate from the start of the first callback
        # buffer. Its depth uses the pressure at the actual output frame.
        delay = onset % block
        rate_frames = np.where(frames < onset + block - delay, frames - delay, frames)
        rate_norm = np.interp(rate_frames, ticks, values) / 127
        step = (base_rate + rate_cc * rate_norm) / rate
        phase = (0.25 + np.r_[0, np.cumsum(step[:-1])]) % 1
        triangle = 1 - 4 * np.abs(phase - 0.5)
        expected = audio[onset, channel] * 10 ** (
            (base_depth + depth_cc * norm) * triangle / 20
        )
        assert np.ptp(expected) > 0.01
        np.testing.assert_allclose(audio[frames, channel], expected, atol=3e-6, rtol=0)
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_rate_response='sfizz_callback',
        lfo_depth_response='sfizz_callback',
        block=block,
        replay_from=second_onset // block * block if second_onset > 256 else 1792,
        preload=True,
    ):
        np.testing.assert_allclose(actual[:4096], audio[:4096], atol=3e-6, rtol=0)


@pytest.mark.parametrize('block', [256, 257])
@pytest.mark.parametrize(
    'composite', [False, True], ids=['single-wave', 'timed-composite']
)
def test_numbered_signed_amplitude_depth_uses_the_callback_cc_trajectory(
    block: int,
    composite: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Amplitude depth qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'amplitude-depth-callback-{block}-{composite}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    if composite:
        oscillator = (
            'lfo1_freq=5.859375 lfo1_phase=0.125 lfo1_wave=1 '
            'lfo1_wave2=0 lfo1_ratio2=0.5 lfo1_scale2=0.5 '
            'lfo1_delay=0.0078125 lfo1_fade=0.03125 '
            'lfo1_amplitude_smoothcc21=2 lfo1_amplitude_stepcc22=25'
        )
    else:
        oscillator = 'lfo1_freq=0 lfo1_wave=6'
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        'pan=-100 loop_mode=loop_continuous loop_start=16 loop_end=4095 '
        'end=4095 ampeg_release=0.45 '
        'lfo1_amplitude=50 lfo1_amplitude_oncc21=100 lfo1_amplitude_oncc22=100 '
        f'{oscillator}\n'
    )
    timeline = [
        (0, 'c', 21, 0),
        (0, 'c', 22, 127),
        (block, 'n', 60, 127),
        (2 * block + 101, 'c', 21, 96),
        (2 * block + 179, 'c', 21, 127),
        (8 * block + 63, 'c', 22, 50),
        (9 * block + 111, 'c', 21, 32),
        (12 * block, 'f', 60, 0),
        (13 * block + 97, 'c', 22, 127),
        (14 * block + 41, 'c', 21, 127),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, block, preload=True
    )
    if not composite:
        assert audio[2 * block, 0] == 0
        assert audio[2 * block + 50, 0] < -4 * harness.PCM_ERROR
    assert np.min(audio[12 * block : 18 * block, 0]) < -4 * harness.PCM_ERROR
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        lfo_depth_response='sfizz_callback',
        block=block,
        preload=True,
        replay_from=13 * block,
    ):
        np.testing.assert_allclose(
            actual[: 20 * block],
            audio[: 20 * block],
            atol=3 * harness.PCM_ERROR,
            rtol=0,
        )


@pytest.mark.parametrize('block', [256, 257])
@pytest.mark.parametrize(
    ('case', 'controls'),
    [
        pytest.param(
            'negative-depth',
            'amplitude_oncc21=-50 amplitude_stepcc21=25',
            id='negative-depth',
        ),
        pytest.param(
            'smoothed-bipolar',
            'amplitude_oncc21=50 amplitude_curvecc21=1 amplitude_smoothcc21=2',
            id='smoothed-bipolar',
        ),
        pytest.param(
            'stepped-reversed',
            'amplitude_oncc21=63 amplitude_curvecc21=2 amplitude_stepcc21=8',
            id='stepped-reversed',
        ),
        pytest.param(
            'negative-volume',
            'volume_oncc21=-12 volume_stepcc21=3 volume_oncc22=3 amplitude_oncc24=-75',
            id='negative-volume',
        ),
        pytest.param(
            'smoothed-stepped-volume',
            'volume_oncc21=12 volume_curvecc21=2 volume_stepcc21=3 '
            'volume_smoothcc21=2 volume_oncc22=-6 amplitude_oncc24=-75',
            id='smoothed-stepped-volume',
        ),
    ],
)
def test_direct_gain_uses_the_callback_cc_trajectory(
    block: int,
    case: str,
    controls: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Direct gain CC qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'direct-gain-callback-{block}-{case}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 set_cc24=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        'pan=-100 loop_mode=loop_continuous loop_start=16 loop_end=4095 '
        f'end=4095 ampeg_release=0.45 {controls}\n'
    )
    timeline = [
        (0, 'c', 21, 0),
        (block, 'n', 60, 127),
        (2 * block + 101, 'c', 21, 96),
        (2 * block + 159, 'c', 22, 100),
        (2 * block + 179, 'c', 21, 127),
        (8 * block + 63, 'c', 21, 21),
        (9 * block + 111, 'c', 21, 32),
        (12 * block, 'f', 60, 0),
        (13 * block + 97, 'c', 21, 127),
        (13 * block + 179, 'c', 22, 50),
        (14 * block + 41, 'c', 21, 96),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, block, preload=True
    )
    assert np.ptp(audio[2 * block : 12 * block, 0]) > 0.02
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        direct_cc_callback=True,
        roundtrip_rtol=3 * np.finfo(np.float32).eps if case.endswith('volume') else 0,
        block=block,
        preload=True,
        replay_from=13 * block,
    ):
        np.testing.assert_allclose(
            actual[: 20 * block],
            audio[: 20 * block],
            rtol=0,
            atol=3 * harness.PCM_ERROR,
        )


@pytest.mark.parametrize('block', [256, 257])
@pytest.mark.parametrize(
    ('case', 'controls'),
    [
        pytest.param(
            'negative-linear',
            'pitch_oncc21=-1200 pitch_stepcc21=300 pitch_oncc22=300',
            id='negative-linear',
        ),
        pytest.param(
            'smoothed-stepped',
            'pitch_oncc21=1200 pitch_curvecc21=2 pitch_stepcc21=300 '
            'pitch_smoothcc21=2 pitch_oncc22=-300',
            id='smoothed-stepped',
        ),
    ],
)
def test_direct_pitch_uses_the_callback_cc_trajectory(
    block: int,
    case: str,
    controls: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Direct pitch CC qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'direct-pitch-callback-{block}-{case}'
    folder.mkdir()
    rate = harness.RATE
    sample = (2048 + np.minimum(np.arange(rate), 24_000)) / 32768
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'pan=-100 loop_mode=no_loop ampeg_release=0.45 {controls}\n'
    )
    timeline = [
        (block, 'n', 60, 127),
        (2 * block + 101, 'c', 21, 96),
        (2 * block + 159, 'c', 22, 100),
        (2 * block + 179, 'c', 21, 127),
        (8 * block + 63, 'c', 21, 21),
        (9 * block + 111, 'c', 21, 32),
        (12 * block, 'f', 60, 0),
        (13 * block + 97, 'c', 21, 127),
        (13 * block + 179, 'c', 22, 50),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, block, preload=True
    )
    slopes = np.diff(audio[2 * block : 12 * block, 0])
    assert np.min(slopes) > 0
    assert np.max(slopes) > 1.5 * np.min(slopes)
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        direct_cc_callback=True,
        roundtrip_rtol=3 * np.finfo(np.float32).eps,
        block=block,
        preload=True,
        replay_from=13 * block,
    ):
        np.testing.assert_allclose(
            actual[: 20 * block],
            audio[: 20 * block],
            rtol=0,
            atol=3 * harness.PCM_ERROR,
        )


@pytest.mark.parametrize('block', [256, 257])
@pytest.mark.parametrize(
    ('case', 'stereo', 'controls'),
    [
        pytest.param(
            'mono-pan',
            False,
            'pan=-45 pan_oncc21=90 pan_curvecc21=2 pan_stepcc21=15 pan_smoothcc21=2',
            id='mono-pan',
        ),
        pytest.param(
            'stereo-balance',
            True,
            'pan=40 pan_oncc21=-80 pan_stepcc21=20',
            id='stereo-balance',
        ),
        pytest.param(
            'stereo-width',
            True,
            'width=30 width_oncc21=45 width_curvecc21=1 width_smoothcc21=2',
            id='stereo-width',
        ),
        pytest.param(
            'output-position',
            True,
            'position=-20 position_oncc21=60 position_curvecc21=2 position_stepcc21=10',
            id='output-position',
        ),
        pytest.param(
            'combined',
            True,
            'pan=40 pan_oncc21=-80 width=30 width_oncc22=45 width_curvecc22=1 '
            'width_smoothcc22=2 position=-20 position_oncc23=60 '
            'position_curvecc23=2 position_stepcc23=10',
            id='combined',
        ),
        pytest.param(
            'auxiliary',
            True,
            'output=1 pan=40 pan_oncc21=-80 width=30 width_oncc22=45 '
            'position=-20 position_oncc23=60 position_curvecc23=2 position_stepcc23=10',
            id='auxiliary',
        ),
    ],
)
def test_direct_spatial_uses_the_callback_cc_trajectory(
    block: int,
    case: str,
    stereo: bool,
    controls: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Direct spatial CC qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'direct-spatial-callback-{block}-{case}'
    folder.mkdir()
    rate = harness.RATE
    sample = np.tile((0.125, 0.03125), (rate, 1)) if stereo else np.full(rate, 0.125)
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'loop_mode=no_loop ampeg_release=0.45 {controls}\n'
    )
    timeline = [
        (block, 'n', 60, 127),
        (2 * block + 101, 'c', 21, 96),
        (2 * block + 159, 'c', 22, 100),
        (2 * block + 179, 'c', 21, 127),
        (4 * block + 63, 'c', 23, 100),
        (8 * block + 63, 'c', 21, 21),
        (9 * block + 111, 'c', 21, 32),
        (12 * block, 'f', 60, 0),
        (13 * block + 97, 'c', 21, 127),
        (13 * block + 179, 'c', 22, 50),
        (14 * block + 89, 'c', 23, 21),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz,
        events,
        folder / 'reference.f32',
        probe,
        block,
        preload=True,
        channels=4 if case == 'auxiliary' else 2,
    )
    if case == 'auxiliary':
        assert not np.any(audio[: 20 * block, :2])
    assert np.max(np.ptp(audio[2 * block : 12 * block], axis=0)) > 0.01
    for actual in _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        direct_cc_callback=True,
        roundtrip_rtol=3 * np.finfo(np.float32).eps,
        block=block,
        preload=True,
        replay_from=13 * block,
    ):
        if case == 'auxiliary':
            assert not np.any(actual[: 20 * block, :2])
        np.testing.assert_allclose(
            actual[: 20 * block],
            audio[: 20 * block],
            rtol=0,
            atol=6 * harness.PCM_ERROR,
        )


@pytest.mark.parametrize('block', [256, 257])
@pytest.mark.parametrize(
    ('case', 'controls'),
    [
        pytest.param(
            'filters',
            'fil_type=lpf_2p cutoff=1350 resonance=3 '
            'fil2_type=lpf_2p cutoff2=4500 resonance2=3 '
            'cutoff_oncc21=600 cutoff_curvecc21=2 cutoff_stepcc21=150 '
            'cutoff2_oncc22=-500 cutoff2_smoothcc22=2 '
            'resonance_oncc22=6 resonance_smoothcc22=2 '
            'resonance2_oncc23=6 resonance2_stepcc23=1.5',
            id='filters',
        ),
        pytest.param(
            'equalizer',
            'eq1_freq=1500 eq1_gain=4 eq1_bw=1.25 '
            'eq1_freq_oncc21=375 eq1_freq_curvecc21=2 eq1_freq_stepcc21=93.75 '
            'eq1_gain_oncc22=6 eq1_gain_smoothcc22=2 eq1_bw_oncc23=-0.5',
            id='equalizer',
        ),
    ],
)
def test_direct_spectral_ccs_use_the_callback_trajectory(
    block: int,
    case: str,
    controls: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct filter and EQ qualification requires the pinned sfizz probe'
        )
    folder = reference_paths[3] / f'direct-spectral-cc-{block}-{case}'
    folder.mkdir()
    rate = harness.RATE
    phase = 2 * np.pi * np.arange(rate) / rate
    sample = (np.sin(1500 * phase) + np.sin(2250 * phase)) / 32
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'pan=-100 loop_mode=no_loop ampeg_release=0.45 {controls}\n'
    )
    timeline = [
        (block, 'n', 60, 127),
        (3 * block + 101, 'c', 21, 96),
        (3 * block + 159, 'c', 22, 100),
        (3 * block + 179, 'c', 21, 127),
        (5 * block + 63, 'c', 23, 100),
        (8 * block + 63, 'c', 21, 21),
        (9 * block + 111, 'c', 21, 32),
        (12 * block, 'f', 60, 0),
        (13 * block + 97, 'c', 21, 127),
        (13 * block + 179, 'c', 22, 50),
        (14 * block + 89, 'c', 23, 21),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {k} {v}\n' for t, m, k, v in timeline))
    audio = _probe_callback_pressure(
        sfz, events, folder / 'reference.f32', probe, block, preload=True
    )
    frames = np.arange(2 * block, 20 * block).reshape(-1, block)
    reference = np.sqrt(np.mean(audio[frames, 0] ** 2, axis=1))
    assert np.ptp(reference[:10]) > 0.003
    before_first_change = np.arange(3 * block + 32, 3 * block + 96)
    held = [5, 9, 14, 17]
    rendered = _render_callback_pressure(
        sfz,
        events,
        timeline,
        probe,
        audio,
        direct_cc_callback=True,
        roundtrip_rtol=3 * np.finfo(np.float32).eps,
        block=block,
        preload=True,
        replay_from=13 * block,
    )
    for actual in (audio, *rendered):
        # Both tones repeat every 64 frames. The first CC arrives 101 frames
        # into the block, so a change here requires callback interpolation.
        assert (
            np.max(
                np.abs(
                    actual[before_first_change, 0]
                    - actual[before_first_change - 128, 0]
                )
            )
            > 8 * harness.PCM_ERROR
        )
    for actual in rendered:
        rms = np.sqrt(np.mean(actual[frames, 0] ** 2, axis=1))
        # The reference holds coefficients for 16 frames. enge uses the same
        # controller trajectory with per-sample coefficients.
        np.testing.assert_allclose(rms, reference, rtol=0, atol=0.0032)
        np.testing.assert_allclose(
            rms[held], reference[held], rtol=0.003, atol=3 * harness.PCM_ERROR
        )
        np.testing.assert_allclose(
            actual[frames], rendered[0][frames], rtol=0, atol=harness.FLOAT_ERROR
        )


def _render_callback_pressure(
    sfz: Path,
    events: Path,
    timeline: list[tuple[int, str, int, int]],
    probe: str,
    audio: np.ndarray,
    *,
    flex_envelope_response: FlexEnvelopeResponse = 'diagnose',
    lfo_rate_response: LfoRateResponse = 'diagnose',
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    direct_cc_callback: bool = False,
    roundtrip_rtol: float = 0.0,
    replay_from: int | None = None,
    block: int = 256,
    preload: bool = False,
) -> list[np.ndarray]:
    folder = sfz.parent
    rate = harness.RATE
    cc_response = 'sfizz_callback' if direct_cc_callback else 'portable_ramp'
    channels = audio.shape[1]
    output_response = 'stereo_pairs' if channels == 4 else 'diagnose'
    options = dict(
        output_channels=(
            ['main-left', 'main-right', 'aux-left', 'aux-right']
            if channels == 4
            else None
        ),
        output_response=output_response,
        direct_key_pressure_response='sfizz_callback',
        flex_envelope_response=flex_envelope_response,
        lfo_rate_response=lfo_rate_response,
        lfo_depth_response=lfo_depth_response,
        amplitude_lfo_response='sfizz_waveforms',
        pitch_lfo_response='sfizz_waveforms',
        pan_lfo_response='sfizz_waveforms',
        filter_lfo_response='sfizz_waveforms',
        filter_response='sfizz_rbj',
        filter_cc_response='sfizz_callback' if direct_cc_callback else 'diagnose',
        eq_lfo_response='sfizz_waveforms',
        eq_response='sfizz_rbj',
        eq_cc_response='sfizz_callback' if direct_cc_callback else 'diagnose',
        pitch_cc_response=cc_response,
        volume_cc_response=cc_response,
        amplitude_cc_response=cc_response,
        pan_cc_response=cc_response,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    imported = read(sfz, **options)
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    exported = write(
        imported.instrument,
        output_response=output_response,
        midi_binding=imported.binding,
        direct_key_pressure_response='sfizz_callback',
        lfo_rate_response=lfo_rate_response,
        lfo_depth_response=lfo_depth_response,
    )
    assert exported.complete, exported.unimplemented
    roundtrip = folder / 'roundtrip.sfz'
    roundtrip.write_text(exported.contents)
    roundtrip_raw = folder / 'roundtrip.f32'
    roundtrip_audio = _probe_callback_pressure(
        roundtrip,
        events,
        roundtrip_raw,
        probe,
        block,
        preload=preload,
        channels=channels,
    )
    # The unpaced probe can exhaust its preloaded frames on either render.
    # Every event in these fixtures occurs inside the preloaded window.
    preloaded_frames = 8192
    assert all(t < preloaded_frames for t, _, _, _ in timeline)
    np.testing.assert_allclose(
        roundtrip_audio[:preloaded_frames],
        audio[:preloaded_frames],
        rtol=roundtrip_rtol,
        atol=0,
    )
    restored = read(roundtrip, **options)
    assert restored.complete and restored.instrument and restored.binding, (
        restored.unimplemented
    )
    decoded = soundfile.read(folder / 'sample.wav', always_2d=True)[0]
    score = restored.instrument
    renderer = prepare(score, {score.assets[0].name: decoded})
    converter = MidiConverter(
        source='pressure', binding=restored.binding, instrument=score
    )
    actions = []
    for ordinal, (frame, kind, key, value) in enumerate(timeline):
        message = (
            NoteOn(channel=1, note=key, velocity=value)
            if kind == 'n'
            else NoteOff(channel=1, note=key, velocity=value)
            if kind == 'f'
            else ChannelPressure(channel=1, pressure=key)
            if kind == 'p'
            else ControlChange(channel=1, controller=key, value=value)
            if kind == 'c'
            else PolyPressure(channel=1, note=key, pressure=value)
        )
        actions.extend(converter.feed(message, tick=frame, ordinal=ordinal))
    trace = prepare_trace(renderer, actions, seed=0).actions
    rendered = []
    for backend in ('numpy', 'native', 'live'):
        live = (
            NativeLiveEngine({'sampler': PersistentSampler(renderer)}, block)
            if backend == 'live'
            else None
        )
        offline = (
            OfflineSampler(renderer, 'native' if backend == 'native' else 'numpy')
            if live is None
            else None
        )
        actual = np.empty((rate, channels))
        for start in range(0, rate, block):
            end = min(start + block, rate)
            batch = [a for a in trace if start <= a.tick < end]
            if live is not None:
                live_state = live.snapshot() if start == replay_from else None
                live.advance_into({'sampler': batch}, [], start, end, actual[start:end])
                if live_state is not None:
                    replay = np.empty_like(actual[start:end])
                    live.restore(live_state)
                    live.advance_into({'sampler': batch}, [], start, end, replay)
                    np.testing.assert_array_equal(replay, actual[start:end])
            else:
                assert offline is not None
                offline_state = offline.snapshot() if start == replay_from else None
                actual[start:end] = offline.advance(batch, start, end, callback_end=end)
                if offline_state is not None:
                    offline.restore(offline_state)
                    replay = offline.advance(batch, start, end, callback_end=end)
                    np.testing.assert_array_equal(replay, actual[start:end])
        actual *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', actual, rate, subtype='FLOAT')
        rendered.append(actual)
    return rendered


def _probe_callback_pressure(
    sfz: Path,
    events: Path,
    raw: Path,
    probe: str,
    block: int,
    *,
    preload: bool,
    channels: int = 2,
) -> np.ndarray:
    if preload:
        player_sfz = sfz.with_stem(f'{sfz.stem}-preloaded')
        player_sfz.write_text(
            sfz.read_text().replace('<control>', '<control> hint_ram_based=1', 1)
        )
        sfz = player_sfz
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), str(channels), str(block)],
        check=True,
        timeout=120,
    )
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, channels)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    return audio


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
