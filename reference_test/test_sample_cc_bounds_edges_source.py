import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from middy.messages import ControlChange, NoteOff, NoteOn
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read
from safaz.release import LoopPointResponse, SampleEndResponse, SampleWindowResponse


@pytest.mark.parametrize(
    'bounds',
    [
        pytest.param('offset=128 offset_oncc21=640 end=511', id='offset-passes-end'),
        pytest.param('offset=512 end=1023 end_oncc21=-512', id='end-passes-offset'),
    ],
)
@pytest.mark.parametrize('engine', ['sfizz', 'numpy', 'native', 'native-live'])
def test_empty_controller_sample_window_still_chokes(
    bounds: str,
    engine: Literal['sfizz', 'numpy', 'native', 'native-live'],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if engine == 'sfizz' and not probe:
        pytest.skip('Controller-dependent bounds require the pinned sfizz probe')
    folder = reference_paths[3] / f'empty-window-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    victim = np.tile([0.25, 0], (rate, 1))
    choker = np.tile([0, 0.125], (rate, 1))
    choker[512:768, 1] = 0.25
    choker[768:, 1] = -0.125
    soundfile.write(folder / 'victim.wav', victim, rate, subtype='PCM_16')
    soundfile.write(folder / 'choker.wav', choker, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> pitch_keytrack=0 amp_veltrack=0\n'
        '<region> sample=victim.wav key=60 off_by=7 off_mode=fast '
        'loop_mode=loop_continuous loop_start=0 loop_end=1023\n'
        '<region> sample=choker.wav key=61 group=7 loop_mode=no_loop '
        f'{bounds}\n'
    )
    if engine == 'sfizz':
        audio = _render(
            probe, sfz, '256 n 60 127\n512 c 21 127\n1024 n 61 127\n', 'empty'
        )
        master = harness.MASTER_GAIN
        first_decrement = 1
    else:
        audio = _render_portable_choke(sfz, victim, choker, engine)
        master = 1
        first_decrement = 0
    gain = (10 ** (6 / 20) / 2) * master
    np.testing.assert_allclose(
        audio[768:1024, 0], 0.25 * gain, rtol=0, atol=harness.PCM_ERROR
    )
    # The held victim enters the fast release on the second note's MIDI tick.
    decay = np.exp(-9 * (np.arange(128) + first_decrement) / (0.006 * rate))
    np.testing.assert_allclose(
        audio[1024:1152, 0], 0.25 * gain * decay, rtol=0, atol=harness.PCM_ERROR
    )
    # The choker produces no audible signal while the victim retires.
    assert np.max(np.abs(audio[:, 1])) < 1e-12
    assert np.max(np.abs(audio[4608:4864])) < harness.PCM_ERROR


def _render_portable_choke(
    sfz: Path,
    victim: np.ndarray,
    choker: np.ndarray,
    engine: Literal['numpy', 'native', 'native-live'],
) -> np.ndarray:
    converted = read(
        sfz,
        sample_window_response='portable_onset',
        timed_choke_response='portable_captured',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert converted.complete and converted.instrument and converted.binding, (
        converted.unimplemented
    )
    document = converted.instrument
    converter = MidiConverter(
        source='bounds', binding=converted.binding, instrument=document
    )
    events = [
        e
        for t, m in (
            (256, NoteOn(channel=1, note=60, velocity=127)),
            (512, ControlChange(channel=1, controller=21, value=127)),
            (1024, NoteOn(channel=1, note=61, velocity=127)),
        )
        for e in converter.feed(m, tick=t, ordinal=0)
    ]
    fixtures = {'victim.wav': victim, 'choker.wav': choker}
    prepared = sample_instrument.prepare(
        document, {a.name: fixtures[a.location.path] for a in document.assets}
    )
    actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
    rate = harness.RATE
    if engine == 'native-live':
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        audio = np.empty((rate, 2))
        live.advance_into({'sampler': actions}, [], 0, rate, audio)
    else:
        audio = sample_instrument.OfflineSampler(prepared, engine).advance(
            actions, 0, rate
        )
    soundfile.write(sfz.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    return audio


@pytest.mark.parametrize(
    ('initial_offset', 'end_depth', 'release'),
    [
        pytest.param(0, -1536, False, id='end-before-loop-start'),
        pytest.param(0, -1024, False, id='end-inside-loop'),
        pytest.param(128, -1984, True, id='end-before-offset-through-release'),
    ],
)
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_controller_sample_end_keeps_the_authored_continuous_loop(
    initial_offset: int,
    end_depth: int,
    release: bool,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller-dependent bounds require the pinned sfizz probe')
    folder = reference_paths[3] / f'onset-loop-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    source = np.tile([-0.25, -0.25], (rate, 1))
    source[:768] = (0.125, 0)
    source[768:1024] = (0, 0.125)
    source[1024:1280] = (0.25, 0.125)
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} loop_mode=loop_continuous loop_start=768 loop_end=1279 '
        f'offset={initial_offset} end=2047 end_oncc21={end_depth} ampeg_release=0.1\n'
    )
    events = '256 n 60 127\n' + ('2304 f 60 0\n' if release else '')
    original = _render(probe, sfz, events, 'full')
    shortened = _render(probe, sfz, f'0 c 21 127\n{events}', 'shortened')
    np.testing.assert_array_equal(shortened, original)
    gain = (10 ** (6 / 20) / 2) * harness.MASTER_GAIN
    # Review the second traversal. Stay clear of the 1 ms crossfade at wrap.
    for frame, marker in (
        (1616 - initial_offset, (0, 0.125)),
        (1872 - initial_offset, (0.25, 0.125)),
    ):
        held = np.mean(shortened[frame : frame + 64], axis=0)
        np.testing.assert_allclose(
            held,
            np.asarray(marker) * gain,
            rtol=0,
            atol=harness.PCM_ERROR,
        )
        if release:
            # Two wraps later both loop markers still sound under the release
            # envelope, despite the adjusted end preceding the initial offset.
            after_release = frame + 1024
            left, right = shortened[after_release : after_release + 64].T
            assert 0 < np.min(right) <= np.max(right) < held[1]
            np.testing.assert_allclose(
                left / right, held[0] / held[1], rtol=0, atol=1e-6
            )
    if release:
        assert np.max(np.abs(shortened[8000:8256])) < harness.PCM_ERROR
        _verify_portable_continuous_loop(sfz, source, initial_offset)


def _verify_portable_continuous_loop(
    sfz: Path, source: np.ndarray, initial_offset: int
) -> None:
    imported = read(
        sfz,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    score = imported.instrument
    prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
    rate = harness.RATE
    release = 2304
    full: dict[str, np.ndarray] = {}
    for value in (0, 127):
        converter = MidiConverter(
            source='keys', binding=imported.binding, instrument=score
        )
        events = [
            e
            for t, m in (
                (0, ControlChange(channel=1, controller=21, value=value)),
                (256, NoteOn(channel=1, note=60, velocity=127)),
                (release, NoteOff(channel=1, note=60, velocity=0)),
            )
            for e in converter.feed(m, tick=t, ordinal=0)
        ]
        actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        live_audio = np.empty((rate, 2))
        split = release + 61
        live.advance_into({'sampler': actions}, [], 0, split, live_audio[:split])
        saved = live.snapshot()
        live.advance_into({'sampler': []}, [], split, rate, live_audio[split:])
        live.restore(saved)
        replay = np.empty_like(live_audio[split:])
        live.advance_into({'sampler': []}, [], split, rate, replay)
        np.testing.assert_array_equal(replay, live_audio[split:])
        for backend, audio in (
            (
                'numpy',
                sample_instrument.OfflineSampler(prepared, 'numpy').advance(
                    actions, 0, rate
                ),
            ),
            (
                'native',
                sample_instrument.OfflineSampler(prepared, 'native').advance(
                    actions, 0, rate
                ),
            ),
            ('native-live', live_audio),
        ):
            if value == 0:
                full[backend] = audio
            else:
                np.testing.assert_array_equal(audio, full[backend])
                for frame, ratio in (
                    (2640 - initial_offset, 0),
                    (2896 - initial_offset, 2),
                ):
                    left, right = audio[frame : frame + 64].T
                    assert np.min(right) > 0
                    np.testing.assert_allclose(left / right, ratio, rtol=0, atol=1e-12)
                assert np.max(np.abs(audio[8000:8256])) < harness.PCM_ERROR
            soundfile.write(
                sfz.with_name(f'{backend}-end-{value}.wav'),
                audio,
                rate,
                subtype='FLOAT',
            )


@pytest.mark.parametrize(
    ('loop', 'continuous'),
    [
        pytest.param('loop_mode=loop_sustain', False, id='sustain'),
        pytest.param('loop_mode=loop_continuous loop_count=2', False, id='finite'),
        pytest.param('loop_mode=loop_continuous', True, id='continuous'),
    ],
)
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_controller_window_preserves_loop_and_matches_fixed_bounds(
    loop: str,
    continuous: bool,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller-dependent bounds require the pinned sfizz probe')
    folder = reference_paths[3] / f'contained-loop-window-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    source = np.tile([0.125, -0.25], (rate, 1))
    source[:384] = (-0.25, 0)
    source[768:1024] = (0, 0.25)
    source[1024:1280] = (0.25, 0)
    source[1664:] = (-0.25, -0.25)
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    region = (
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} {loop} loop_start=768 loop_end=1279 ampeg_release=0.1 '
    )
    controlled = folder / 'controlled.sfz'
    end_depth = -1984 if continuous else -384
    controlled.write_text(
        region + f'offset=128 offset_oncc21=256 end=2047 end_oncc21={end_depth}\n'
    )
    fixed = folder / 'fixed.sfz'
    fixed.write_text(region + f'offset=384 end={2047 if continuous else 1663}\n')
    raw_events = '0 c 21 127\n256 n 60 127\n768 c 21 0\n2304 f 60 0\n'
    np.testing.assert_array_equal(
        _render(probe, controlled, raw_events, 'sfizz-controlled'),
        _render(probe, fixed, raw_events, 'sfizz-fixed'),
    )

    audio = _render_loop_windows(controlled, source, check_snapshot=True)
    expected = _render_loop_windows(fixed, source, check_snapshot=False)
    for engine, output in audio.items():
        np.testing.assert_array_equal(output, expected[engine])
        np.testing.assert_allclose(output, audio['numpy'], atol=1e-12, rtol=0)
        assert np.all(
            output[500:532, 0] > 0
        )  # Captured offset skips the negative prefix.
        assert np.any(output[1350:1450, 1] > 0)  # Wrapped loop reaches the same marker.
        if continuous:
            assert np.any(output[3500:3600] > 0)  # The loop survives the release.
        else:
            assert not np.any(output[3500:3600])  # Playback ends at the captured bound.


def _render_loop_windows(
    sfz: Path,
    source: np.ndarray,
    *,
    check_snapshot: bool,
    hold_exit: bool = False,
    release: int = 2304,
    split: int = 1536,
) -> dict[str, np.ndarray]:
    imported = read(
        sfz,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
        sample_end_response='portable_hold' if hold_exit else 'source_exhaustion',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    score = imported.instrument
    prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
    converter = MidiConverter(source='keys', binding=imported.binding, instrument=score)
    events = [
        e
        for t, m in (
            (0, ControlChange(channel=1, controller=21, value=127)),
            (256, NoteOn(channel=1, note=60, velocity=127)),
            (768, ControlChange(channel=1, controller=21, value=0)),
            (release, NoteOff(channel=1, note=60, velocity=0)),
        )
        for e in converter.feed(m, tick=t, ordinal=0)
    ]
    actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
    live = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)},
        harness.RATE,
    )
    audio = np.empty((harness.RATE, 2))
    before = [a for a in actions if a.tick < split]
    after = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': before}, [], 0, split, audio[:split])
    snapshot = live.snapshot()
    live.advance_into({'sampler': after}, [], split, harness.RATE, audio[split:])
    if check_snapshot:
        live.restore(snapshot)
        replay = np.empty_like(audio[split:])
        live.advance_into({'sampler': after}, [], split, harness.RATE, replay)
        np.testing.assert_array_equal(replay, audio[split:])
    outputs = {'native-live': audio}
    for backend in ('numpy', 'native'):
        offline = sample_instrument.OfflineSampler(prepared, backend)
        first = offline.advance(before, 0, split)
        snapshot = offline.snapshot()
        second = offline.advance(after, split, harness.RATE)
        if check_snapshot:
            offline.restore(snapshot)
            np.testing.assert_array_equal(
                offline.advance(after, split, harness.RATE), second
            )
        outputs[backend] = np.concatenate((first, second))
    for name, output in outputs.items():
        soundfile.write(
            sfz.with_name(f'{sfz.stem}-{name}.wav'),
            output,
            harness.RATE,
            subtype='FLOAT',
        )
    return outputs


@pytest.mark.parametrize(
    ('loop', 'exit_frame'),
    [
        pytest.param('loop_mode=loop_sustain', 2048, id='sustain-release'),
        pytest.param('loop_mode=loop_continuous loop_count=1', 1408, id='finite-wrap'),
    ],
)
@pytest.mark.parametrize(
    'end', [64, 640, 848], ids=['before-offset', 'before-loop', 'inside-loop']
)
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_pinned_crossed_end_takes_effect_only_after_leaving_loop(
    loop: str,
    exit_frame: int,
    end: int,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller-dependent bounds require the pinned sfizz probe')
    folder = reference_paths[3] / f'crossed-loop-window-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    source = np.tile([0, 0.125], (rate, 1))
    source[end - 1] = (0.25, 0)
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} {loop} loop_start=768 loop_end=1279 '
        f'offset=128 end=2047 end_oncc21={end - 2048} ampeg_release=0.1\n'
    )
    events = '256 n 60 127\n768 c 21 0\n2048 f 60 0\n'
    original = _render(probe, sfz, events, 'full')
    shortened = _render(probe, sfz, f'0 c 21 127\n{events}', 'shortened')
    np.testing.assert_array_equal(shortened[:exit_frame], original[:exit_frame])
    assert np.min(shortened[1152:1184, 1]) > 0
    after_cut = 2080 if exit_frame == 2048 else 1504
    held = shortened[after_cut : after_cut + 16]
    assert np.min(held[:, 0]) > 0
    assert np.max(np.abs(held[:, 1])) < harness.PCM_ERROR
    uncut = original[after_cut : after_cut + 16]
    assert np.max(np.abs(uncut[:, 0])) < 1e-12
    assert np.min(uncut[:, 1]) > 0
    if exit_frame == 2048:
        # A sustain release starts the fast terminal fade in the exit callback.
        fading = held[:, 0]
    else:
        # Exhausting the wrap count holds the endpoint at full gain until the
        # next callback, which takes the non-looping path and starts the fade.
        np.testing.assert_array_equal(held[:, 0], np.full(16, held[0, 0]))
        expected = 0.25 * (10 ** (6 / 20) / 2) * harness.MASTER_GAIN
        np.testing.assert_allclose(held[:, 0], expected, rtol=0, atol=harness.PCM_ERROR)
        fading = shortened[1536:1552, 0]
    fast_release = np.exp(-9 * np.arange(16) / (0.006 * rate))
    np.testing.assert_allclose(fading / fading[0], fast_release, atol=1e-6, rtol=0)

    portable_sfz = folder / 'portable.sfz'
    portable_sfz.write_text(sfz.read_text().replace(' hint_ram_based=1', ''))
    portable = _render_loop_windows(
        portable_sfz,
        source,
        check_snapshot=True,
        hold_exit=True,
        release=2048,
        split=after_cut,
    )
    for output in portable.values():
        np.testing.assert_allclose(output, portable['numpy'], atol=1e-12, rtol=0)
        terminal = output[after_cut : after_cut + 16]
        assert np.min(terminal[:, 0]) > 0
        assert np.max(np.abs(terminal[:, 1])) < 1e-12
        np.testing.assert_allclose(
            terminal[:, 0] / terminal[0, 0], fast_release, atol=1e-8, rtol=0
        )


@pytest.mark.parametrize(
    ('bounds', 'changed', 'event', 'before_event'),
    [
        pytest.param(
            'loop_start=16 loop_end=1279 loop_start_oncc21=368',
            'loop_start=384 loop_end=1279',
            1530,
            1504,
            id='loop-entry-and-fade',
        ),
        pytest.param(
            'loop_start=384 loop_end=1279 loop_end_oncc21=-432',
            'loop_start=384 loop_end=847',
            1192,
            1160,
            id='loop-end-and-wrap',
        ),
    ],
)
@pytest.mark.parametrize('block', [128, 256])
@pytest.mark.parametrize('source_rate', [24000, 48000])
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_pinned_live_loop_points_use_the_last_cc_for_the_whole_callback(
    bounds: str,
    changed: str,
    event: int,
    before_event: int,
    block: int,
    source_rate: int,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live loop points require the pinned sfizz probe')
    folder = reference_paths[3] / f'live-loop-points-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    stride = rate // source_rate
    phase = np.arange(rate)
    right = (1 + np.sin(2 * np.pi * phase / 127)) / 4
    source = np.column_stack(((phase % 4096) / 8192, right))
    if direction == 'reverse':
        source = source[::-1].copy()
    sample = folder / 'sample.wav'
    soundfile.write(sample, source, source_rate, subtype='PCM_16')
    source = soundfile.read(sample, always_2d=True)[0]
    region = (
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} loop_mode=loop_continuous end=4095 '
    )
    controlled = folder / 'controlled.sfz'
    controlled.write_text(region + bounds + '\n')
    static = folder / 'changed.sfz'
    static.write_text(region + changed + '\n')
    onset = 256
    note = f'{onset} n 60 127\n'
    event = onset + (event - onset) * stride
    before_event = onset + (before_event - onset) * stride
    settled = slice(onset + (1792 - onset) * stride, onset + (2048 - onset) * stride)
    callback = event // block * block
    baseline = _render(probe, controlled, note, 'baseline', block_frames=block)
    moved = _render(
        probe, controlled, note + f'{event} c 21 127\n', 'moved', block_frames=block
    )
    from_start = _render(
        probe,
        controlled,
        note + f'{callback} c 21 127\n',
        'callback-start',
        block_frames=block,
    )
    multiple_events = note + f'{callback} c 21 64\n{event} c 21 127\n'
    multiple = _render(
        probe,
        controlled,
        multiple_events,
        'multiple',
        block_frames=block,
    )
    fixed = _render(probe, static, note, 'fixed', block_frames=block)
    np.testing.assert_array_equal(moved[:callback], baseline[:callback])
    np.testing.assert_array_equal(moved, from_start)
    np.testing.assert_array_equal(moved, multiple)
    assert (
        np.max(np.abs(moved[before_event:event] - baseline[before_event:event])) > 0.02
    )
    # Once the new loop is traversed, it retains the changed geometry until
    # another CC arrives. Compare well into the following callback.
    np.testing.assert_allclose(
        moved[settled], fixed[settled], atol=harness.PCM_ERROR, rtol=0
    )
    portable = _render_callback_loop_points(
        controlled,
        source,
        [
            (onset, 0, NoteOn(channel=1, note=60, velocity=127)),
            (callback, 0, ControlChange(channel=1, controller=21, value=64)),
            (event, 0, ControlChange(channel=1, controller=21, value=127)),
        ],
        block=block,
        reexport=(probe, multiple_events, moved),
    )
    # sfizz holds the source cursor for one frame at the first render block
    # after onset. Measure gain in the preceding dry traversal, before any
    # loop geometry changes, and compare the two renderers at the same phase.
    dry = slice(640, 704)
    preceding = portable[dry.start - 1 : dry.stop - 1]
    gain = np.sum(preceding * moved[dry]) / np.sum(preceding**2)
    assert abs(gain - 1) < 0.001
    table_error = np.max(np.ptp(source, axis=0)) * np.pi**2 / (16 * 127**2)
    np.testing.assert_allclose(
        portable[callback : settled.stop - 1] * gain,
        moved[callback + 1 : settled.stop],
        atol=harness.PCM_ERROR + table_error,
        rtol=0,
    )


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_pinned_crossed_loop_points_collapse_to_one_sample_and_reopen(
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live loop points require the pinned sfizz probe')
    folder = reference_paths[3] / f'crossed-live-loop-points-{direction}'
    folder.mkdir()
    rate = harness.RATE
    phase = np.arange(rate) % 4096
    source = np.column_stack((phase / 8192, phase / 16384))
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    region = (
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} loop_mode=loop_continuous end=4095 '
    )
    controlled = folder / 'controlled.sfz'
    controlled.write_text(
        region + 'loop_start=256 loop_end=1535 '
        'loop_start_oncc21=512 loop_end_oncc22=-1024\n'
    )
    fixed = folder / 'collapsed.sfz'
    fixed.write_text(region + 'loop_start=768 loop_end=768\n')
    legacy = folder / 'legacy.sfz'
    legacy.write_text(
        controlled.read_text()
        .replace('loop_start_oncc', 'loop_startcc')
        .replace('loop_end_oncc', 'loop_lengthcc')
    )
    note = '256 n 60 127\n'
    events = note + '1285 c 21 127\n1400 c 22 127\n1600 c 21 0\n1600 c 22 0\n'
    dynamic = _render(
        probe,
        controlled,
        events,
        'dynamic',
    )
    np.testing.assert_array_equal(
        dynamic, _render(probe, legacy, events, 'legacy-bounds')
    )
    collapsed = _render(probe, fixed, note, 'static')
    np.testing.assert_array_equal(dynamic[1280:1536], collapsed[1280:1536])
    assert np.max(np.ptp(dynamic[1280:1536], axis=0)) < harness.PCM_ERROR
    # Reopening continues from the old held position, rather than resetting
    # to the new loop's entry or the note's original source position.
    gain = (10 ** (6 / 20) / 2) * harness.MASTER_GAIN
    np.testing.assert_allclose(
        dynamic[1536:1568, 0],
        np.arange(768, 800) / 8192 * gain,
        atol=harness.PCM_ERROR,
        rtol=0,
    )
    portable = _render_callback_loop_points(
        legacy,
        source,
        [
            (256, 0, NoteOn(channel=1, note=60, velocity=127)),
            (1285, 0, ControlChange(channel=1, controller=21, value=127)),
            (1400, 0, ControlChange(channel=1, controller=22, value=127)),
            (1600, 0, ControlChange(channel=1, controller=21, value=0)),
            (1600, 1, ControlChange(channel=1, controller=22, value=0)),
        ],
        block=256,
        reexport=(probe, events, dynamic),
    )
    np.testing.assert_allclose(
        portable[1280:1568], dynamic[1280:1568], atol=harness.PCM_ERROR, rtol=0
    )


@pytest.mark.parametrize(
    ('loop', 'pinned_start', 'portable_start', 'portable_later'),
    [
        pytest.param(
            'loop_mode=loop_continuous loop_count=1', 511, 704, 832, id='finite'
        ),
        pytest.param('loop_mode=loop_sustain', 895, 512, 448, id='sustain'),
    ],
)
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_moving_loop_retirement_uses_the_portable_wrap_and_release_rules(
    loop: str,
    pinned_start: int,
    portable_start: int,
    portable_later: int,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live loop points require the pinned sfizz probe')
    folder = reference_paths[3] / f'live-loop-exit-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    phase = np.arange(rate) % 4096
    source = np.column_stack((phase / 8192, np.full(rate, 0.125)))
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} {loop} end=4095 ampeg_release=0.1 '
        'loop_start=384 loop_end=1535 loop_end_oncc21=-960\n'
    )
    sustain = loop == 'loop_mode=loop_sustain'
    events = '256 n 60 127\n1192 c 21 127\n'
    messages: list[tuple[int, int, NoteOn | NoteOff | ControlChange]] = [
        (256, 0, NoteOn(channel=1, note=60, velocity=127)),
        (1192, 0, ControlChange(channel=1, controller=21, value=127)),
    ]
    if sustain:
        events += '1220 f 60 0\n'
        messages.append((1220, 0, NoteOff(channel=1, note=60, velocity=0)))
    events += '1330 c 21 0\n'
    messages.append((1330, 0, ControlChange(channel=1, controller=21, value=0)))
    pinned = _render(probe, sfz, events, 'pinned', block_frames=128)
    portable = _render_callback_loop_points(
        sfz,
        source,
        messages,
        block=128,
        reexport=(probe, events, pinned),
        response='portable_callback',
    )
    # Calibrate the pinned stereo gain on a dry frame before the CC.
    pinned_balance = (pinned[768, 0] / pinned[768, 1]) / (511 / 1024)
    assert abs(pinned_balance - 1) < 0.001
    for audio, start, phase_start, balance in (
        (pinned, 1152, pinned_start, pinned_balance),
        (portable, 1152, portable_start, 1),
        (portable, 1280, portable_later, 1),
    ):
        left, right = audio[start : start + 16].T
        # The channel ratio follows the source position through gain changes.
        np.testing.assert_allclose(
            left / (right * balance),
            np.arange(phase_start, phase_start + 16) / 1024,
            atol=2e-6,
            rtol=0,
        )
    if sustain:
        left, right = portable[1220:1236].T
        np.testing.assert_allclose(
            left / right, np.arange(388, 404) / 1024, atol=1e-12, rtol=0
        )


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
@pytest.mark.parametrize(
    ('event', 'onset_offset'), [(270, 192), (360, 64)], ids=['cc-before', 'cc-after']
)
@pytest.mark.parametrize('loop_end', [512, 160], ids=['later-wrap', 'short-loop'])
def test_pinned_moving_loop_combines_with_a_captured_offset(
    direction: str,
    event: int,
    onset_offset: int,
    loop_end: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live loop points require the pinned sfizz probe')
    folder = reference_paths[3] / f'live-loop-offset-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    phase = np.arange(rate) % 4096
    source = np.column_stack((phase / 8192, np.full(rate, 0.125)))
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    region = (
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} loop_mode=loop_continuous end=4095 '
        'loop_start=384 loop_end=1535 loop_start_oncc21=-352 '
        f'loop_end_oncc21={loop_end - 1536} '
    )
    controlled = folder / 'controlled.sfz'
    controlled.write_text(region + 'offset=64 offset_oncc21=128\n')
    fixed = folder / 'fixed.sfz'
    fixed.write_text(region + f'offset={onset_offset}\n')
    onset = 304
    events = ''.join(
        f'{t} {m}\n'
        for t, m in sorted(((event, 'c 21 127'), (onset, 'n 60 127'), (860, 'c 21 0')))
    )
    moved = _render(probe, controlled, events, 'moving')
    np.testing.assert_array_equal(moved, _render(probe, fixed, events, 'fixed-onset'))
    # The first full wrap enters the loop before the captured note-on offset
    # even when the shared CC arrived after the note.
    wrap = onset + max(0, loop_end - onset_offset)
    position = 32 + max(0, onset_offset - loop_end) % (loop_end - 32)
    reference_wrap = wrap + (wrap >= 512)
    left, right = moved[reference_wrap : reference_wrap + 16].T
    assert np.min(right) > 0
    np.testing.assert_allclose(
        left / right, np.arange(position, position + 16) / 1024, rtol=0.001, atol=1e-7
    )
    portable = _render_callback_loop_points(
        controlled,
        source,
        sorted(
            [
                (event, 0, ControlChange(channel=1, controller=21, value=127)),
                (onset, 0, NoteOn(channel=1, note=60, velocity=127)),
                (860, 0, ControlChange(channel=1, controller=21, value=0)),
            ],
            key=lambda m: m[0],
        ),
        block=256,
        reexport=(probe, events, moved),
        sample_window_response='portable_onset',
    )
    checkpoints = [(wrap, position)]
    if onset < wrap:
        checkpoints.append((onset, onset_offset))
    for frame, position in checkpoints:
        left, right = portable[frame : frame + 16].T
        np.testing.assert_allclose(
            left / right, np.arange(position, position + 16) / 1024, rtol=0, atol=1e-12
        )


@pytest.mark.parametrize(
    ('loop', 'pinned_hold', 'pinned_fade', 'portable_hold'),
    [
        pytest.param(
            'loop_mode=loop_continuous loop_count=1', 1360, 1536, 1344, id='finite'
        ),
        pytest.param('loop_mode=loop_sustain', 2048, 2048, 2048, id='sustain'),
    ],
)
@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_pinned_moving_loop_uses_captured_end_after_loop_exit(
    loop: str,
    pinned_hold: int,
    pinned_fade: int,
    portable_hold: int,
    direction: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live loop points require the pinned sfizz probe')
    folder = reference_paths[3] / f'live-loop-terminal-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    phase = np.arange(rate) % 4096
    source = np.column_stack((phase / 8192, np.full(rate, 0.125)))
    source[639] = (0.25, 0)
    if direction == 'reverse':
        source = source[::-1].copy()
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 hint_ram_based=1\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} {loop} offset=128 end=2047 ampeg_release=0.1 '
        'loop_start=768 loop_end=1279 loop_end_oncc22=-64 end_oncc21=-1408\n'
    )
    events = '256 n 60 127\n700 c 21 0\n1088 c 22 127\n2048 f 60 0\n2360 c 22 0\n'
    shortened = _render(probe, sfz, '0 c 21 127\n' + events, 'shortened')
    full = _render(probe, sfz, events, 'full')
    np.testing.assert_array_equal(shortened[:portable_hold], full[:portable_hold])
    assert np.min(full[pinned_hold : pinned_hold + 16, 1]) > 0
    held = shortened[pinned_hold : pinned_hold + 16]
    assert np.max(np.abs(held[:, 1])) < harness.PCM_ERROR
    assert np.min(held[:, 0]) > 0
    fade = shortened[pinned_fade : pinned_fade + 16, 0]
    expected_fade = np.exp(-9 * np.arange(16) / (0.006 * rate))
    np.testing.assert_allclose(fade / fade[0], expected_fade, atol=1e-6, rtol=0)
    portable = _render_callback_loop_points(
        sfz,
        source,
        [
            (0, 0, ControlChange(channel=1, controller=21, value=127)),
            (256, 0, NoteOn(channel=1, note=60, velocity=127)),
            (700, 0, ControlChange(channel=1, controller=21, value=0)),
            (1088, 0, ControlChange(channel=1, controller=22, value=127)),
            (2048, 0, NoteOff(channel=1, note=60, velocity=0)),
            (2360, 0, ControlChange(channel=1, controller=22, value=0)),
        ],
        block=256,
        reexport=(probe, '0 c 21 127\n' + events, shortened),
        response='portable_callback',
        sample_window_response='portable_onset',
        sample_end_response='portable_hold',
    )
    assert portable[portable_hold - 1, 1] > 0
    terminal = portable[portable_hold : portable_hold + 16]
    np.testing.assert_array_equal(terminal[:, 1], 0)
    assert np.min(terminal[:, 0]) > 0
    np.testing.assert_allclose(
        terminal[:, 0] / terminal[0, 0], expected_fade, atol=1e-8, rtol=0
    )


def _render_callback_loop_points(
    sfz: Path,
    source: np.ndarray,
    messages: list[tuple[int, int, NoteOn | NoteOff | ControlChange]],
    *,
    block: int,
    reexport: tuple[str, str, np.ndarray],
    response: LoopPointResponse = 'sfizz_callback',
    sample_window_response: SampleWindowResponse = 'diagnose',
    sample_end_response: SampleEndResponse = 'source_exhaustion',
) -> np.ndarray:
    portable = sfz.with_name('portable.sfz')
    portable.write_text(sfz.read_text().replace(' hint_ram_based=1', ''))
    imported = read(
        portable,
        loop_point_response=response,
        sample_window_response=sample_window_response,
        sample_end_response=sample_end_response,
        reverse_coordinates='sfizz_stream',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    score = imported.instrument
    probe, events, expected = reexport
    exported = write(
        score,
        midi_binding=imported.binding,
        loop_point_response=response,
        sample_window_response=sample_window_response,
        sample_end_response=sample_end_response,
        reverse_coordinates='sfizz_stream',
    )
    assert exported.complete, exported.unimplemented
    path = sfz.with_name('reexport.sfz')
    path.write_text('<control> hint_ram_based=1\n' + exported.contents)
    np.testing.assert_allclose(
        _render(probe, path, events, 'reexported', block_frames=block),
        expected,
        atol=harness.PCM_ERROR,
        rtol=0,
    )
    prepared = sample_instrument.prepare(score, {score.assets[0].name: source})
    converter = MidiConverter(source='keys', binding=imported.binding, instrument=score)
    observed = [
        e
        for t, ordinal, m in messages
        for e in converter.feed(m, tick=t, ordinal=ordinal)
    ]
    actions = sample_instrument.prepare_trace(prepared, observed, seed=0).actions
    live = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, block
    )
    offline = {
        b: sample_instrument.OfflineSampler(prepared, b) for b in ('numpy', 'native')
    }
    rate = harness.RATE
    outputs = {b: np.zeros((rate, 2)) for b in ('numpy', 'native', 'native-live')}
    last_change_callback = messages[-1][0] // block * block
    for start in range(0, rate, block):
        end = min(start + block, rate)
        batch = [a for a in actions if start <= a.tick < end]
        live_snapshot = live.snapshot() if start == last_change_callback else None
        live.advance_into(
            {'sampler': batch}, [], start, end, outputs['native-live'][start:end]
        )
        if live_snapshot is not None:
            live.restore(live_snapshot)
            replay = np.empty((end - start, 2))
            live.advance_into({'sampler': batch}, [], start, end, replay)
            np.testing.assert_array_equal(replay, outputs['native-live'][start:end])
        for backend, renderer in offline.items():
            saved = renderer.snapshot() if start == last_change_callback else None
            outputs[backend][start:end] = renderer.advance(
                batch, start, end, callback_end=end
            )
            if saved is not None:
                renderer.restore(saved)
                np.testing.assert_array_equal(
                    renderer.advance(batch, start, end, callback_end=end),
                    outputs[backend][start:end],
                )
    for backend, audio in outputs.items():
        np.testing.assert_allclose(audio, outputs['numpy'], atol=1e-12, rtol=0)
        soundfile.write(
            sfz.with_name(f'portable-{backend}.wav'), audio, rate, subtype='FLOAT'
        )
    return outputs['numpy'] * harness.MASTER_GAIN


def _render(
    probe: str,
    sfz: Path,
    event_text: str,
    name: str,
    *,
    block_frames: int = 256,
) -> np.ndarray:
    events = sfz.with_name(f'{name}.txt')
    events.write_text(event_text)
    raw = sfz.with_name(f'{name}.f32')
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), '2', str(block_frames)],
        check=True,
        timeout=120,
    )
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    return audio
