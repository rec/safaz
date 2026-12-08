import subprocess
from itertools import pairwise
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from middy.messages import ChannelPressure, ControlChange, NoteOff, NoteOn
from ufor.events import Release, Trigger
from ufor.instrument_trace import TraceAction
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('block_size', [256, 257])
@pytest.mark.parametrize('step', [0, 25])
@pytest.mark.parametrize('smooth', [0, 1])
@pytest.mark.parametrize('pressure', [False, True], ids=['cc', 'pressure'])
@pytest.mark.parametrize('note_off', [4096, 1400], ids=['sustain', 'release'])
def test_pinned_flex_depth_interpolates_shaped_cc_before_smoothing(
    block_size: int,
    step: int,
    smooth: int,
    pressure: bool,
    note_off: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Flexible envelope depth needs the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'flex-depth-trajectory-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    cc_events = [(1581, 64), (1694, 127), (1751, 16)]
    timeline = folder / 'events.txt'
    events = [
        (512, 'n 60 127'),
        (note_off, 'f 60 0'),
        *(
            (frame, f'p {value} 0' if pressure else f'c 1 {value}')
            for frame, value in cc_events
        ),
    ]
    timeline.write_text(
        ''.join(f'{frame} {event}\n' for frame, event in sorted(events))
    )
    audio = {}
    controller = 129 if pressure else 1
    for label, lane in (
        ('neutral', ''),
        (
            'controlled',
            f'eg1_amplitude_oncc{controller}=100 eg1_amplitude_curvecc{controller}=4 '
            f'eg1_amplitude_stepcc{controller}={step} '
            f'eg1_amplitude_smoothcc{controller}={smooth}',
        ),
    ):
        sfz = folder / f'{label}.sfz'
        sfz.write_text(
            '<control> set_cc7=127 set_cc1=0\n'
            + _REGION
            + _flex(1, 1, 100, 0)
            + f' {lane}\n'
        )
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(timeline), str(raw), '2', str(block_size)],
            check=True,
            timeout=120,
        )
        audio[label] = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), audio[label], rate, subtype='FLOAT')

    start = cc_events[0][0] // block_size * block_size
    stop = start + 3 * block_size
    knots = [
        (0, 0.0),
        *((t - start, (v / 127) ** (1 if pressure else 2)) for t, v in cc_events),
    ]
    target = np.empty(stop - start)
    if step:
        # A quarter-depth step divides each transition into equal integer
        # frame spans. Any remainder shifts the next span's start earlier.
        cursor = 0
        for (_, left), (right_frame, right) in pairwise(knots):
            low, high = int(left * 4), int(right * 4)
            levels = range(low, high, 1 if high > low else -1)
            span = (right_frame - cursor) // len(levels)
            for level in levels:
                target[cursor : cursor + span] = level / 4
                cursor += span
        target[cursor:] = int(knots[-1][1] * 4) / 4
    else:
        target[:] = np.interp(np.arange(stop - start), *zip(*knots, strict=True))

    if smooth:
        expected = np.empty_like(target)
        current = endpoint = speed = 0.0
        for block in range(0, len(target), block_size):
            for first in range(block, block + block_size, 16):
                last = min(first + 16, block + block_size)
                next_endpoint = target[last - 1]
                if next_endpoint != endpoint:
                    endpoint = next_endpoint
                    speed = (endpoint - current) / max(
                        last - first, rate * smooth // 1000
                    )
                for frame in range(first, last):
                    current = (
                        min(endpoint, current + speed)
                        if speed > 0
                        else max(endpoint, current + speed)
                    )
                    expected[frame] = current
    else:
        expected = target
    neutral = audio['neutral'][start:stop, 0]
    assert np.min(neutral) > 8 * harness.PCM_ERROR
    rendered = audio['controlled'][start:stop, 0] / neutral
    np.testing.assert_allclose(rendered, expected, rtol=0, atol=2e-5)
    if step:
        assert rendered[1] == 0
    else:
        assert rendered[1] > 0

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    samples = soundfile.read(folder / 'sample.wav', always_2d=True)[0]
    signals = {}
    for label in ('neutral', 'controlled'):
        authored = read(
            folder / f'{label}.sfz',
            flex_envelope_response='sfizz_callback',
            midi_binding=binding,
        )
        assert authored.complete and authored.instrument and authored.binding, (
            authored.unimplemented
        )
        score = authored.instrument
        if label == 'controlled':
            exported = write(score, midi_binding=authored.binding)
            assert exported.complete, exported.unimplemented
            canonical = folder / 'canonical.sfz'
            canonical.write_text(exported.contents)
            restored = read(
                canonical, flex_envelope_response='sfizz_callback', midi_binding=binding
            )
            assert restored.complete and restored.instrument, restored.unimplemented
            assert restored.instrument.body.slots == score.body.slots
            if pressure:
                raw = canonical.with_suffix('.f32')
                subprocess.run(
                    [
                        probe,
                        str(canonical),
                        str(timeline),
                        str(raw),
                        '2',
                        str(block_size),
                    ],
                    check=True,
                    timeout=120,
                )
                canonical_audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
                np.testing.assert_array_equal(canonical_audio, audio[label])
        midi = MidiConverter(source='keys', binding=authored.binding, instrument=score)
        messages = [
            (512, NoteOn(channel=1, note=60, velocity=127)),
            (note_off, NoteOff(channel=1, note=60, velocity=0)),
            *(
                (
                    t,
                    ChannelPressure(channel=1, pressure=v)
                    if pressure
                    else ControlChange(channel=1, controller=1, value=v),
                )
                for t, v in cc_events
            ),
        ]
        performance = [
            e
            for i, (t, m) in enumerate(sorted(messages, key=lambda x: x[0]))
            for e in midi.feed(m, tick=t, ordinal=i)
        ]
        prepared = sample_instrument.prepare(score, {score.assets[0].name: samples})
        actions = sample_instrument.prepare_trace(prepared, performance, seed=0).actions
        signals[label] = _render_depth_callbacks(
            prepared, actions, stop, block_size, callback=label == 'controlled'
        )
    for backend in signals['controlled']:
        dry = signals['neutral'][backend][start:stop, 0]
        assert np.min(dry) > 8 * harness.PCM_ERROR
        actual = signals['controlled'][backend][start:stop, 0] / dry
        np.testing.assert_allclose(actual, rendered, rtol=0, atol=2e-5, err_msg=backend)


@pytest.mark.parametrize('onset', [64, 320])
def test_pinned_depth_pressure_curve_can_seed_the_first_smoother(
    onset: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Flexible envelope depth needs the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'flex-depth-pressure-initial-curve-{onset}'
    folder.mkdir()
    rate = harness.RATE
    sample = np.full((rate, 1), 0.125)
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n')
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    audio = {}
    for label, curve, header in (
        ('neutral', None, ''),
        ('linear', 0, ''),
        ('reverse', 2, ''),
        ('custom', 7, '<curve> curve_index=7 v000=0.5 v127=0.125\n'),
    ):
        sfz = folder / f'{label}.sfz'
        depth = (
            ' eg1_amplitude_oncc129=100 eg1_amplitude_smoothcc129=10 '
            f'eg1_amplitude_curvecc129={curve}'
            if curve is not None
            else ''
        )
        sfz.write_text(
            header
            + '<control> set_cc7=127\n'
            + _REGION
            + _flex(1, 1, 100, 0)
            + depth
            + '\n'
        )
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        waveform = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), waveform, rate, subtype='FLOAT')
        loaded = read(
            sfz, flex_envelope_response='sfizz_callback', midi_binding=binding
        )
        assert loaded.complete and loaded.instrument and loaded.binding, (
            loaded.unimplemented
        )
        score = loaded.instrument
        if curve is not None:
            exported = write(score, midi_binding=loaded.binding)
            assert exported.complete, exported.unimplemented
            canonical = folder / f'{label}-canonical.sfz'
            canonical.write_text(exported.contents)
            restored = read(
                canonical, flex_envelope_response='sfizz_callback', midi_binding=binding
            )
            assert restored.complete and restored.instrument, restored.unimplemented
            assert restored.instrument.body.slots == score.body.slots
            canonical_raw = canonical.with_suffix('.f32')
            subprocess.run(
                [probe, str(canonical), str(events), str(canonical_raw)],
                check=True,
                timeout=120,
            )
            np.testing.assert_array_equal(
                np.fromfile(canonical_raw, dtype=np.float32), waveform.ravel()
            )
        midi = MidiConverter(source='keys', binding=loaded.binding, instrument=score)
        performance = midi.feed(
            NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0
        )
        prepared = sample_instrument.prepare(score, {score.assets[0].name: sample})
        actions = sample_instrument.prepare_trace(
            prepared, list(performance), seed=0
        ).actions
        audio[label] = _render_depth_callbacks(
            prepared, actions, 1024, 256, callback=curve is not None
        ) | {'sfizz': waveform}
    window = slice(onset + 32, 1024)
    assert (
        np.min(audio['reverse']['sfizz'][onset + 32 : onset + 64, 0])
        > 8 * harness.PCM_ERROR
    )
    assert np.max(np.abs(audio['reverse']['sfizz'][640:, 0])) <= harness.PCM_ERROR
    for label in ('linear', 'reverse', 'custom'):
        reference = (
            audio[label]['sfizz'][window, 0] / audio['neutral']['sfizz'][window, 0]
        )
        for backend in ('numpy', 'native', 'live'):
            actual = (
                audio[label][backend][window, 0] / audio['neutral'][backend][window, 0]
            )
            np.testing.assert_allclose(
                actual, reference, rtol=0, atol=2e-5, err_msg=backend
            )


def _render_depth_callbacks(
    prepared: sample_instrument.PreparedSampler,
    actions: list[TraceAction],
    stop: int,
    block_size: int,
    *,
    callback: bool,
) -> dict[str, np.ndarray]:
    live = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared)}, block_size
    )
    offline = {
        b: sample_instrument.OfflineSampler(prepared, b) for b in ('numpy', 'native')
    }
    output = {b: np.empty((stop, 2)) for b in (*offline, 'live')}
    for first in range(0, stop, block_size):
        last = min(stop, first + block_size)
        queued = [a for a in actions if first <= a.tick < last]
        live.advance_into(
            {'sampler': queued}, [], first, last, output['live'][first:last]
        )
        for backend, sampler in offline.items():
            output[backend][first:last] = sampler.advance(
                queued, first, last, callback_end=last if callback else None
            )
    return output


@pytest.mark.parametrize('right_smooth', [1, 10], ids=['independent', 'shared'])
def test_pinned_depth_smoothing_retains_controller_state_when_a_voice_joins(
    right_smooth: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Flexible envelope depth needs the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'flex-depth-voice-join-{right_smooth}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    left = _REGION + _flex(1, 1, 100, 0)
    right = left.replace('key=60', 'key=61').replace('pan=-100', 'pan=100')
    with_depth = ' eg1_amplitude_oncc1=100 eg1_amplitude_smoothcc1='
    note = 1837
    onset = '512 n 60 127\n'
    change = '1600 c 1 127\n'
    join = f'{note} n 61 127\n'
    controlled_left = left + with_depth + '10'
    controlled_right = right + with_depth + str(right_smooth)
    audio = {}
    for label, regions, timeline in (
        ('neutral', [left, right], onset + change + join),
        ('solo', [controlled_left], onset + change),
        ('overlap', [controlled_left, controlled_right], onset + change + join),
        ('initially-silent', [controlled_left, controlled_right], change + join),
    ):
        sfz = folder / f'{label}.sfz'
        sfz.write_text('<control> set_cc7=127 set_cc1=0\n' + '\n'.join(regions) + '\n')
        events = sfz.with_suffix('.txt')
        events.write_text(timeline)
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        audio[label] = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), audio[label], rate, subtype='FLOAT')
    np.testing.assert_array_equal(audio['overlap'][:, 0], audio['solo'][:, 0])
    np.testing.assert_array_equal(
        audio['overlap'][note:, 1], audio['initially-silent'][note:, 1]
    )
    window = slice(note + 8, note + 64)
    neutral = audio['neutral'][window]
    assert np.min(neutral) > 8 * harness.PCM_ERROR
    depths = audio['overlap'][window] / neutral
    assert np.all((0 < depths[:, 0]) & (depths[:, 0] < 0.9))
    if right_smooth == 10:
        np.testing.assert_allclose(depths[:, 0], depths[:, 1], rtol=0, atol=2e-5)
    else:
        assert np.all(depths[:, 1] > depths[:, 0] + 0.1)


def test_pinned_depth_step_uses_positive_authored_depth_only(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Flexible envelope depth needs the pinned sfizz MIDI probe')
    folder = reference_paths[3] / 'flex-depth-signed-step'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    events = folder / 'events.txt'
    events.write_text('512 n 60 127\n1696 c 1 127\n4096 f 60 0\n')
    audio = {}
    for depth, step in ((0, 0), (12, 3), (6, 1.5), (-12, 3), (-12, 0)):
        sfz = folder / f'depth-{depth}-step-{step}.sfz'
        sfz.write_text(
            '<control> set_cc7=127 set_cc1=0\n'
            + _REGION
            + _flex(1, 1, 100, 0)
            + ' eg2_sustain=1 eg2_time0=0 eg2_level0=1 '
            'eg2_time1=0.125 eg2_level1=1 eg2_time2=0.0625 eg2_level2=0 '
            f'eg2_volume_oncc1={depth} eg2_volume_stepcc1={step}\n'
        )
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(events), str(raw), '2', '256'],
            check=True,
            timeout=120,
        )
        audio[depth, step] = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(
            raw.with_suffix('.wav'), audio[depth, step], rate, subtype='FLOAT'
        )

    window = slice(1536, 1792)
    neutral = audio[0, 0][window, 0]
    assert np.min(neutral) > 8 * harness.PCM_ERROR
    frame = np.arange(256)
    continuous = np.minimum(frame / 160, 1)
    stepped = np.minimum(frame // 40 / 4, 1)
    for depth, step, expected in (
        (12, 3, stepped),
        (6, 1.5, stepped),
        (-12, 3, continuous),
    ):
        ratio = audio[depth, step][window, 0] / neutral
        np.testing.assert_allclose(
            20 * np.log10(ratio) / depth, expected, rtol=0, atol=2e-5
        )
    np.testing.assert_array_equal(audio[-12, 3], audio[-12, 0])


@pytest.mark.parametrize(
    ('entry', 'target', 'depth'),
    [
        pytest.param(0.75, -0.5, 50, id='bipolar-positive-depth'),
        pytest.param(0.25, 1, -50, id='unipolar-negative-depth'),
        pytest.param(-0.5, 0.75, -50, id='bipolar-negative-depth'),
    ],
)
@pytest.mark.parametrize('shape', [0, -2], ids=['linear', 'sampled'])
def test_pinned_signed_flex_amplitude_multiplies_independent_release(
    entry: float,
    target: float,
    depth: int,
    shape: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Signed flexible amplitude requires the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'signed-flex-amplitude-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    onset = 512
    release = 5120
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n{release} f 60 0\n')
    audio = {}
    for label, amount in [
        ('neutral', ''),
        ('signed', _flex(entry, target, depth, shape)),
    ]:
        path = folder / f'{label}.sfz'
        path.write_text('<control> set_cc7=127\n' + _REGION + amount + '\n')
        raw = path.with_suffix('.f32')
        subprocess.run(
            [probe, str(path), str(events), str(raw)], check=True, timeout=120
        )
        audio[label] = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(path.with_suffix('.wav'), audio[label], rate, subtype='FLOAT')

    attack_duration, release_duration = 0.125, 0.0625
    held = release - onset
    tail = int(rate * release_duration)
    sample_period = np.float32(1 / rate)
    attack_position = np.cumsum(np.full(held, sample_period), dtype=np.float32)
    tail_position = np.cumsum(np.full(tail, sample_period), dtype=np.float32)
    attack = entry + (target - entry) * _curve(attack_position / attack_duration, shape)
    decay = attack[-1] * (1 - _curve(tail_position / release_duration, -shape))
    expected = np.zeros(len(audio['neutral']))
    expected[onset:release] = attack * depth / 100
    expected[release : release + tail] = decay * depth / 100
    assert audio['neutral'][release + tail, 0] > 4 * harness.PCM_ERROR
    assert audio['signed'][release + tail // 2, 0] < -4 * harness.PCM_ERROR
    np.testing.assert_allclose(
        audio['signed'],
        audio['neutral'] * expected[:, None],
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    _assert_portable(folder, entry, target, depth, shape, onset, release)
    canonical = folder / 'canonical.sfz'
    canonical_audio = canonical.with_suffix('.f32')
    subprocess.run(
        [probe, str(canonical), str(events), str(canonical_audio)],
        check=True,
        timeout=120,
    )
    np.testing.assert_array_equal(
        np.fromfile(canonical_audio, dtype=np.float32), audio['signed'].ravel()
    )


@pytest.mark.parametrize(
    ('destination', 'base', 'amount', 'shaped_cc'),
    [
        ('volume', -6, 12, False),
        ('volume', -6, 12, True),
        ('volume', None, 12, False),
        ('amplitude', 50, 50, False),
        ('amplitude', None, 50, False),
    ],
)
def test_pinned_flex_depth_updates_during_sustain_and_release(
    destination: str,
    base: int | None,
    amount: int,
    shaped_cc: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Flexible envelope depth needs the pinned sfizz MIDI probe')
    folder = reference_paths[3] / f'flex-depth-{destination}-{base}-{shaped_cc}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    onset, sustain_change, release, release_change = 512, 3072, 4096, 4608
    voice = f'{onset} n 60 127\n{release} f 60 0\n'
    envelope = (
        ' eg1_sustain=1 eg1_time0=0 eg1_level0=0.25 '
        'eg1_time1=0.03125 eg1_level1=0.75 eg1_time2=0.0625 eg1_level2=0'
    )

    def render(label: str, opcodes: str, timeline: str) -> np.ndarray:
        path = folder / f'{label}.sfz'
        path.write_text(f'<control> set_cc7=127\n{_REGION}{envelope} {opcodes}\n')
        events = path.with_suffix('.txt')
        events.write_text(timeline)
        raw = path.with_suffix('.f32')
        subprocess.run(
            [probe, str(path), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(path.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        return audio

    opcode = f'eg1_{destination}'
    authored = f'{opcode}={base} ' if base is not None else ''
    modifiers = (
        f' {opcode}_curvecc1=4 {opcode}_stepcc1=3 {opcode}_smoothcc1=1'
        if shaped_cc
        else ''
    )
    controlled = render(
        'controlled',
        f'{authored}{opcode}_oncc1={amount}{modifiers}',
        f'0 c 1 0\n{onset} n 60 127\n{sustain_change} c 1 64\n'
        f'{release} f 60 0\n{release_change} c 1 127\n',
    )
    windows = (slice(2304, 2816), slice(3584, 3840), slice(5120, 5632))
    for cc, window in zip((0, 64, 127), windows, strict=True):
        modifier = amount * cc / 127
        if shaped_cc:
            modifier = 3 * int(amount * (cc / 127) ** 2 / 3)
        depth = (
            (base or 0) * modifier / 100
            if destination == 'amplitude'
            else (base or 0) + modifier
        )
        static = render(f'static-{cc}', f'{opcode}={depth:.17g}', voice)
        if destination != 'amplitude' or depth:
            assert np.max(np.abs(static[window])) > 4 * harness.PCM_ERROR
        np.testing.assert_allclose(
            controlled[window], static[window], rtol=0, atol=harness.PCM_ERROR
        )

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    imported = read(
        folder / 'controlled.sfz',
        flex_envelope_response='portable_linear',
        midi_binding=binding,
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    score = imported.instrument
    exported = write(score, midi_binding=imported.binding)
    assert exported.complete, exported.unimplemented
    canonical = folder / 'canonical.sfz'
    canonical.write_text(exported.contents)
    restored = read(
        canonical, flex_envelope_response='portable_linear', midi_binding=binding
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body.slots == score.body.slots
    converter = MidiConverter(source='keys', binding=imported.binding, instrument=score)
    events = [
        e
        for i, (tick, message) in enumerate(
            (
                (0, ControlChange(channel=1, controller=1, value=0)),
                (onset, NoteOn(channel=1, note=60, velocity=127)),
                (sustain_change, ControlChange(channel=1, controller=1, value=64)),
                (release, NoteOff(channel=1, note=60, velocity=0)),
                (release_change, ControlChange(channel=1, controller=1, value=127)),
            )
        )
        for e in converter.feed(message, tick=tick, ordinal=i)
    ]
    source = soundfile.read(folder / 'sample.wav', always_2d=True)[0]
    prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
    actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
    audio = {
        backend: sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, rate
        )
        for backend in ('numpy', 'native')
    }
    live = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
    )
    block = np.empty((rate, 2))
    split = release_change + 17 if shaped_cc else release + 193
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': head}, [], 0, split, block[:split])
    state = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, block[split:])
    live.restore(state)
    replay = np.empty_like(block[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, block[split:])

    render('neutral', 'eg1_volume=0', voice)
    neutral = read(
        folder / 'neutral.sfz',
        flex_envelope_response='portable_linear',
        midi_binding=binding,
    )
    assert neutral.complete and neutral.instrument, neutral.unimplemented
    dry_score = neutral.instrument
    dry = sample_instrument.prepare(dry_score, {dry_score.assets[0].name: source})
    dry_actions = sample_instrument.prepare_trace(
        dry, [e for e in events if isinstance(e, (Trigger, Release))], seed=0
    ).actions
    unmodulated = sample_instrument.OfflineSampler(dry, 'numpy').advance(
        dry_actions, 0, rate
    )
    frames = np.arange(rate)
    held = 0.25 + 0.5 * np.clip((frames - onset) / (rate // 32), 0, 1)
    level = np.where(
        frames < release,
        held,
        0.75 * np.maximum(1 - (frames - release) / (rate // 16), 0),
    )
    cc = np.where(
        frames < sustain_change, 0, np.where(frames < release_change, 64, 127)
    )
    if shaped_cc:
        ramp_frames = rate // 1000
        controller = 64 * np.clip(
            (frames - sustain_change) / ramp_frames, 0, 1
        ) + 63 * np.clip((frames - release_change) / ramp_frames, 0, 1)
        knots = np.arange(128)
        modifier = np.interp(
            controller, knots, 3 * np.trunc(amount * (knots / 127) ** 2 / 3)
        )
    else:
        modifier = amount * cc / 127
    gain = (
        level * (base or 0) * modifier / 10000
        if destination == 'amplitude'
        else 10 ** (level * ((base or 0) + modifier) / 20)
    )
    for backend, rendered in (audio | {'live': block}).items():
        np.testing.assert_allclose(
            rendered, unmodulated * gain[:, None], rtol=0, atol=harness.FLOAT_ERROR
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')


def _assert_portable(
    folder: Path,
    entry: float,
    target: float,
    depth: int,
    shape: int,
    onset: int,
    release: int,
) -> None:
    rate = harness.RATE
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    profile = 'portable_sampled' if shape else 'portable_linear'
    source = soundfile.read(folder / 'sample.wav', always_2d=True)[0]
    events = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60),
        Release(tick=release, ordinal=1, part='main', trigger_id='note'),
    ]
    rendered = {}
    for label in ('neutral', 'signed'):
        imported = read(
            folder / f'{label}.sfz',
            flex_envelope_response=profile,
            midi_binding=binding,
        )
        assert imported.complete and imported.instrument and imported.binding, (
            imported.unimplemented
        )
        score = imported.instrument
        if label == 'signed':
            exported = write(score, midi_binding=imported.binding)
            assert exported.complete, exported.unimplemented
            canonical = folder / 'canonical.sfz'
            canonical.write_text(exported.contents)
            recovered = read(
                canonical, flex_envelope_response=profile, midi_binding=binding
            )
            assert recovered.complete and recovered.instrument is not None, (
                recovered.unimplemented
            )
            assert recovered.instrument.body.slots == score.body.slots
            score = recovered.instrument
        prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
        actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
        offline = {
            backend: sample_instrument.OfflineSampler(prepared, backend).advance(
                actions, 0, rate
            )
            for backend in ('numpy', 'native')
        }
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        block = np.empty((rate, 2))
        split = release + 193
        live.advance_into({'sampler': actions}, [], 0, split, block[:split])
        state = live.snapshot()
        live.advance_into({'sampler': []}, [], split, rate, block[split:])
        if label == 'signed':
            live.restore(state)
            replay = np.empty_like(block[split:])
            live.advance_into({'sampler': []}, [], split, rate, replay)
            np.testing.assert_array_equal(replay, block[split:])
        rendered[label] = offline | {'live': block}

    held, tail = release - onset, rate // 16
    attack = entry + (target - entry) * _curve(np.arange(held + 1) / (rate // 8), shape)
    decay = attack[-1] * (1 - _curve(np.arange(tail) / tail, -shape))
    expected = np.zeros(rate)
    expected[onset:release] = attack[:-1] * depth / 100
    expected[release : release + tail] = decay * depth / 100
    for backend, actual in rendered['signed'].items():
        neutral = rendered['neutral'][backend]
        assert neutral[release + tail, 0] > 4 * harness.PCM_ERROR
        assert actual[release + tail // 2, 0] < -4 * harness.PCM_ERROR
        np.testing.assert_allclose(
            actual,
            neutral * expected[:, None],
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
        soundfile.write(folder / f'{backend}.wav', actual, rate, subtype='FLOAT')


def _curve(position: np.ndarray, shape: int) -> np.ndarray:
    if not shape:
        return np.minimum(position, 1)
    knots = np.linspace(0, 1, 128, dtype=np.float32)
    levels = knots ** (1 + shape) if shape > 0 else 1 - (1 - knots) ** (1 - shape)
    return np.interp(position, knots, levels)


def _flex(entry: float, target: float, depth: int, shape: int) -> str:
    return (
        f' eg1_amplitude={depth} eg1_sustain=1 eg1_time0=0 eg1_level0={entry} '
        f'eg1_time1=0.125 eg1_level1={target} eg1_shape1={shape} '
        f'eg1_time2=0.0625 eg1_level2=0 eg1_shape2={-shape}'
    )


_REGION = (
    '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
    'end=4095 loop_mode=loop_continuous loop_start=16 loop_end=4095 '
    'ampeg_sustain=40 ampeg_decay=0.1 ampeg_release=0.45'
)
