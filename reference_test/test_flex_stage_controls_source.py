import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from ufor.events import ControlChange, PerformanceEvent, Release, Trigger
from ufor.instrument_trace import TraceAction
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('dynamic', [False, True], ids=['stage-entry', 'dynamic'])
def test_sfizz_flexible_stage_controls_update_duration_level_and_release(
    dynamic: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    release = onset + 8192
    level_refresh = onset + 528
    time_refresh = onset + 1040
    sustain_refresh = onset + 6672
    release_refresh = release + 1040
    audio = _render(
        request,
        reference_paths[3] / f'flex-stage-controls-{dynamic}',
        dynamic,
        'eg1_time0=0.0625 eg1_level0=0.25 eg1_level0_oncc1=0.25 '
        'eg1_time0_oncc2=0.0625 eg1_time1=0 eg1_level1=0.5 '
        'eg1_level1_oncc3=0.25 eg1_time2=0.0625 eg1_level2=0 '
        'eg1_time2_oncc4=0.0625',
        [
            f'{onset} n 60 127',
            f'{onset + 517} c 1 127',
            f'{onset + 1029} c 2 127',
            f'{onset + 1792} c 3 127',
            f'{onset + 6661} c 3 0',
            f'{release - 256} c 4 127',
            f'{release} f 60 0',
            f'{release + 1029} c 4 0',
        ],
    )

    # Each attack control arrives five frames into a render callback. Dynamic
    # refresh is at the next 16-frame boundary, keeping elapsed stage time.
    attack_frames = np.array(
        [level_refresh - 1, level_refresh, time_refresh - 1, time_refresh, onset + 2048]
    )
    attack_seconds = _stage_times(attack_frames - onset)
    target = np.where(dynamic & (attack_frames >= level_refresh), 0.5, 0.25)
    duration = np.where(dynamic & (attack_frames >= time_refresh), 0.125, 0.0625)
    np.testing.assert_allclose(
        audio[attack_frames], target * attack_seconds / duration, rtol=0, atol=2e-5
    )
    extended_attack = 0.5 * _stage_times(np.array([4096]))[0] / 0.125
    expected_at_4096 = extended_attack if dynamic else 0.75
    np.testing.assert_allclose(audio[onset + 4096], expected_at_4096, rtol=0, atol=2e-5)
    np.testing.assert_allclose(audio[sustain_refresh - 1], 0.75, rtol=0, atol=2e-5)
    captured = 0.5 if dynamic else 0.75
    np.testing.assert_allclose(audio[sustain_refresh], captured, rtol=0, atol=2e-5)

    # The release duration observes CC4 from after note-on. The release
    # starts at the last emitted sustain level on both paths.
    release_frames = np.array([release, release_refresh - 1, release_refresh])
    durations = np.where(dynamic & (release_frames >= release_refresh), 0.0625, 0.125)
    np.testing.assert_allclose(
        audio[release_frames],
        captured * (1 - _stage_times(release_frames - release) / durations),
        rtol=0,
        atol=2e-5,
    )
    assert audio[release + 2944] > 0.005
    np.testing.assert_allclose(
        audio[release + 3200],
        0 if dynamic else captured * (1 - 3201 / 6000),
        rtol=0,
        atol=2e-5,
    )
    np.testing.assert_array_equal(audio[release + 6080 : release + 6400], 0)


@pytest.mark.parametrize('dynamic', [False, True], ids=['stage-entry', 'dynamic'])
@pytest.mark.parametrize('cc_offset', [767, 832], ids=['previous-block', 'same-block'])
def test_sfizz_flexible_stage_entry_reads_the_callback_start_control(
    dynamic: bool,
    cc_offset: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    audio = _render(
        request,
        reference_paths[3] / f'flex-stage-entry-{dynamic}-{cc_offset}',
        dynamic,
        'eg1_time0=0.01875 eg1_level0=0.25 eg1_time1=0 eg1_level1=0.5 '
        'eg1_level1_oncc3=0.25 eg1_time2=0.0625 eg1_level2=0',
        [f'{onset} n 60 127', f'{onset + cc_offset} c 3 127'],
    )
    # The next stage starts around frame 900 in callback [768,1024). An
    # earlier event in that same callback is seen only on a dynamic refresh.
    expected = 0.75 if dynamic or cc_offset < 768 else 0.5
    np.testing.assert_allclose(
        audio[onset + 1024 : onset + 1088], expected, rtol=0, atol=2e-5
    )
    if dynamic and cc_offset >= 768:
        np.testing.assert_allclose(
            audio[onset + 911 : onset + 913], [0.5, 0.75], rtol=0, atol=2e-5
        )


@pytest.mark.parametrize(('block_size', 'refresh'), [(256, 1552), (257, 1558)])
def test_sfizz_dynamic_stage_refresh_restarts_at_actual_callback_boundaries(
    block_size: int,
    refresh: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    audio = _render(
        request,
        reference_paths[3] / f'flex-refresh-block-{block_size}',
        True,
        'eg1_time0=0.0625 eg1_level0=0.25 eg1_level0_oncc1=0.5 '
        'eg1_time1=0 eg1_level1=0.5 eg1_time2=0.03125 eg1_level2=0',
        [f'{onset} n 60 127', '1544 c 1 127'],
        block_size=block_size,
    )
    frames = np.arange(refresh - 16, refresh + 16)
    target = np.where(frames < refresh, 0.25, 0.75)
    expected = target * _stage_times(frames - onset) / 0.0625
    np.testing.assert_allclose(audio[frames], expected, rtol=0, atol=2e-5)


@pytest.mark.parametrize('block_size', [256, 257])
@pytest.mark.parametrize('backend', ['numpy', 'native', 'live'])
@pytest.mark.parametrize('dynamic', [False, True], ids=['stage-entry', 'dynamic'])
@pytest.mark.parametrize('amplitude', [True, False], ids=['replacement', 'named'])
@pytest.mark.parametrize('shaped', [False, True], ids=['linear', 'sampled-shape'])
def test_sfizz_callback_profile_matches_pinned_audio_and_restores(
    backend: Literal['numpy', 'native', 'live'],
    block_size: int,
    dynamic: bool,
    amplitude: bool,
    shaped: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    release = 2400
    rate = harness.RATE
    controller_events = [(1283, 1, 32), (1301, 1, 127), (2449, 2, 127)]
    event_lines = [
        (onset, 'n 60 127'),
        (release, 'f 60 0'),
        *(
            (frame, f'c {control} {value}')
            for frame, control, value in controller_events
        ),
    ]
    folder = reference_paths[3] / f'flex-callback-profile-{request.node.callspec.id}'
    reference = _render(
        request,
        folder,
        dynamic,
        'eg1_time0=0.01875 eg1_level0=0.25 eg1_level0_oncc1=0.5 '
        'eg1_time1=0.03125 eg1_level1=0.5 eg1_level1_oncc1=0.25 '
        'eg1_time2=0.03125 eg1_level2=0 eg1_time2_oncc2=0.03125'
        + (' eg1_shape0=4 eg1_shape2=-4' if shaped else ''),
        [f'{frame} {event}' for frame, event in sorted(event_lines)],
        block_size=block_size,
        amplitude_replacement=amplitude,
    )
    instrument_file = folder / 'callback.sfz'
    instrument_file.write_text(
        (folder / 'instrument.sfz').read_text().replace('hint_ram_based=1 ', '')
    )
    compiled = read(
        instrument_file,
        flex_envelope_response='sfizz_callback',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    source = soundfile.read(folder / 'constant.wav', always_2d=True)[0]
    prepared = sample_instrument.prepare(
        compiled.instrument, {compiled.instrument.assets[0].name: source}
    )
    numbers = {c.control: c.number for c in compiled.binding.body.midi[0].controllers}
    events: list[PerformanceEvent] = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60),
        Release(tick=release, ordinal=0, part='main', trigger_id='note'),
        *(
            ControlChange(
                tick=f,
                ordinal=0,
                part='main',
                scope='part',
                control=f'cc-{c}',
                value=v / 127,
            )
            for f, c, v in controller_events
        ),
    ]
    events.sort(key=lambda e: (e.tick, e.ordinal))
    actions = sample_instrument.prepare_trace(prepared, events, seed=0).actions
    split = (1283 // block_size) * block_size + 1
    if backend == 'live':
        audio = _render_live_callbacks(prepared, actions, numbers, block_size, split)
    else:
        sampler = sample_instrument.OfflineSampler(
            prepared, backend, envelope_controller_numbers=numbers
        )
        audio = np.empty((rate, 2))
        for start in range(0, rate, block_size):
            end = min(start + block_size, rate)
            queued = [a for a in actions if start <= a.tick < end]
            if start < split < end:
                audio[start:split] = sampler.advance(
                    queued, start, split, callback_end=end
                )
                saved = sample_instrument.SamplerSnapshot.model_validate_json(
                    sampler.snapshot().model_dump_json()
                )
                first = sampler.advance([], split, end)
                sampler.restore(saved)
                audio[split:end] = sampler.advance([], split, end)
                np.testing.assert_array_equal(audio[split:end], first)
            else:
                audio[start:end] = sampler.advance(queued, start, end, callback_end=end)
    soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
    actual = audio[:, 0] / (0.125 * 10 ** (3 / 20))
    expected = reference[:rate]
    if not amplitude:
        # Isolate named modulation through release using each engine's own
        # conventional amplitude envelope as its neutral render.
        neutral_ref = _render(
            request,
            folder / 'neutral',
            False,
            '',
            [f'{onset} n 60 127', f'{release} f 60 0'],
            block_size=block_size,
        )[:rate]
        neutral_file = folder / 'neutral.sfz'
        neutral_file.write_text(
            '<region> sample=constant.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
            'pan=-100 ampeg_release=0.1\n'
        )
        neutral = read(neutral_file)
        assert neutral.complete and neutral.instrument, neutral.unimplemented
        neutral_prepared = sample_instrument.prepare(
            neutral.instrument, {neutral.instrument.assets[0].name: source}
        )
        neutral_actions = sample_instrument.prepare_trace(
            neutral_prepared,
            [e for e in events if not isinstance(e, ControlChange)],
            seed=0,
        ).actions
        if backend == 'live':
            baseline = _render_live_callbacks(
                neutral_prepared, neutral_actions, {}, block_size, None
            )[:, 0]
        else:
            native_neutral = sample_instrument.OfflineSampler(neutral_prepared, backend)
            baseline = native_neutral.advance(neutral_actions, 0, rate)[:, 0]
        baseline /= 0.125 * 10 ** (3 / 20)
        assert np.all(neutral_ref[onset : release + 3002] > 0)
        assert np.all(baseline[onset : release + 3002] > 0)
        actual = np.divide(
            actual, baseline, out=np.zeros_like(actual), where=baseline > 0
        )
        expected = np.divide(
            expected, neutral_ref, out=np.zeros_like(expected), where=neutral_ref > 0
        )
    np.testing.assert_allclose(actual, expected, rtol=0, atol=2e-5)


@pytest.mark.parametrize(('block_size', 'sustain'), [(256, 0.5), (257, 0.75)])
def test_sfizz_fixed_stage_entry_reads_control_from_actual_callback_start(
    block_size: int,
    sustain: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    audio = _render(
        request,
        reference_paths[3] / f'flex-entry-block-{block_size}',
        False,
        'eg1_time0=0.01875 eg1_level0=0.25 eg1_time1=0 eg1_level1=0.5 '
        'eg1_level1_oncc1=0.25 eg1_time2=0.03125 eg1_level2=0',
        ['512 n 60 127', '1283 c 1 127'],
        block_size=block_size,
    )
    # Stage entry is in [1280,1536) or [1285,1542), respectively.
    # The same CC is visible at only the latter callback's start.
    np.testing.assert_allclose(audio[1440:1504], sustain, rtol=0, atol=2e-5)


def test_sfizz_dynamic_refresh_reads_the_next_cc_in_the_current_callback(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    audio = _render(
        request,
        reference_paths[3] / 'flex-refresh-future-cc',
        True,
        'eg1_time0=0.0625 eg1_level0=0.25 eg1_level0_oncc1=0.5 '
        'eg1_time1=0 eg1_level1=0.5 eg1_time2=0.03125 eg1_level2=0',
        [f'{onset} n 60 127', '1573 c 1 32', '1573 c 1 64', '1615 c 1 127'],
    )
    # The callback starts at 1536. At delay 0 the prior callback's value
    # is visible. At delays 16 and 32 the next event is at delay 37.
    # At delay 48 the next event is at delay 79. Equal delays keep the
    # last submitted event's value.
    frames = np.arange(1536, 1648)
    target = np.where(
        frames < 1552, 0.25, np.where(frames < 1584, 0.25 + 32 / 127, 0.75)
    )
    expected = target * _stage_times(frames - onset) / 0.0625
    np.testing.assert_allclose(audio[frames], expected, rtol=0, atol=2e-5)


@pytest.mark.parametrize(('dynamic', 'target'), [(False, 0.25), (True, 0.75)])
@pytest.mark.parametrize(
    'cc_frame', [580, 612], ids=['cc-before-onset', 'cc-after-onset']
)
def test_sfizz_can_refresh_the_first_stage_before_an_off_grid_note_onset(
    dynamic: bool,
    target: float,
    cc_frame: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 601
    audio = _render(
        request,
        reference_paths[3] / f'flex-off-grid-onset-{dynamic}-{cc_frame}',
        dynamic,
        'eg1_time0=0.0625 eg1_level0=0.25 eg1_level0_oncc1=0.5 '
        'eg1_time1=0 eg1_level1=0.5 eg1_time2=0.03125 eg1_level2=0',
        [
            f'{frame} {event}'
            for frame, event in sorted([(cc_frame, 'c 1 127'), (onset, 'n 60 127')])
        ],
    )
    np.testing.assert_array_equal(audio[onset - 16 : onset], 0)
    elapsed = _stage_times(np.arange(32))
    np.testing.assert_allclose(
        audio[onset : onset + 32], target * elapsed / 0.0625, rtol=0, atol=2e-5
    )


@pytest.mark.parametrize('phase', ['attack', 'release'])
@pytest.mark.parametrize('duration', [0.015625, 0], ids=['positive', 'zero'])
def test_sfizz_dynamic_stage_shortening_selects_the_next_stage_entry_level(
    phase: Literal['attack', 'release'],
    duration: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    release = onset + 4096
    time_change = duration - 0.0625
    if phase == 'attack':
        start = onset
        initial_level = 0.0
        next_target = 0.5
        stages = (
            'eg1_time0=0.0625 eg1_level0=0.25 eg1_level0_oncc1=0.5 '
            f'eg1_time0_oncc1={time_change} '
            'eg1_time1=0.03125 eg1_level1=0.5 eg1_time2=0.03125 eg1_level2=0'
        )
    else:
        start = release
        initial_level = 0.8
        next_target = 0.0
        stages = (
            'eg1_time0=0 eg1_level0=0 eg1_time1=0.03125 eg1_level1=0.8 '
            'eg1_time2=0.0625 eg1_level2=0.25 eg1_level2_oncc1=0.5 '
            f'eg1_time2_oncc1={time_change} eg1_time3=0.03125 eg1_level3=0'
        )
    control = start + 1029
    refresh = start + 1040
    events = [
        (onset, 'n 60 127'),
        (release, 'f 60 0'),
        (control, 'c 1 127'),
    ]
    audio = _render(
        request,
        reference_paths[3] / f'flex-stage-shortening-{phase}-{duration}',
        True,
        stages,
        [f'{t} {event}' for t, event in sorted(events)],
    )

    before_refresh = initial_level + (0.25 - initial_level) * (
        _stage_times(np.array([refresh - start - 1]))[0] / 0.0625
    )
    np.testing.assert_allclose(audio[refresh - 1], before_refresh, rtol=0, atol=2e-5)
    # A positive duration has already elapsed. Zero applies the refreshed target
    # before the next stage begins.
    entry_level = before_refresh if duration else 0.75
    progress = _stage_times(np.arange(32)) / 0.03125
    expected = entry_level + (next_target - entry_level) * progress
    np.testing.assert_allclose(
        audio[refresh : refresh + 32], expected, rtol=0, atol=2e-5
    )


@pytest.mark.parametrize('release_offset', [-1, 0, 1], ids=['before', 'at', 'after'])
def test_sfizz_dynamic_stage_shortening_at_note_off(
    release_offset: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    onset = 512
    refresh = onset + 1040
    release = refresh + release_offset
    audio = _render(
        request,
        reference_paths[3] / f'flex-release-at-refresh-{release_offset}',
        True,
        'eg1_time0=0.0625 eg1_level0=0.25 eg1_level0_oncc1=0.5 '
        'eg1_time0_oncc1=-0.0625 '
        'eg1_time1=0.03125 eg1_level1=0.5 eg1_time2=0.03125 eg1_level2=0',
        [f'{onset} n 60 127', f'{onset + 1029} c 1 127', f'{release} f 60 0'],
    )

    if release_offset > 0:
        # The refresh had one frame to traverse the zero-length attack.
        captured = 0.75 + (0.5 - 0.75) / 1500
    else:
        # A note-off at the refresh skips the attack before its new target
        # can become the current level.
        captured = 0.25 * _stage_times(np.array([release - onset - 1]))[0] / 0.0625
    np.testing.assert_allclose(audio[release - 1], captured, rtol=0, atol=2e-5)
    expected_release = captured * (1 - _stage_times(np.arange(32)) / 0.03125)
    np.testing.assert_allclose(
        audio[release : release + 32], expected_release, rtol=0, atol=2e-5
    )


@pytest.mark.parametrize('dynamic', [False, True], ids=['stage-entry', 'dynamic'])
def test_portable_flexible_envelope_controls_render_and_restore(
    backend: Literal['numpy', 'native'], dynamic: bool, tmp_path: Path
) -> None:
    rate = harness.RATE
    amplitude = 1 / 8
    sample = tmp_path / 'constant.wav'
    soundfile.write(sample, np.full(rate, amplitude), rate, subtype='PCM_16')
    sfz = tmp_path / 'instrument.sfz'
    sfz.write_text(
        '<region> sample=constant.wav loop_mode=no_loop key=60 pitch_keytrack=0 '
        'amp_veltrack=0 pan=-100 eg1_ampeg=1 eg1_sustain=1 '
        f'eg1_dynamic={int(dynamic)} '
        'eg1_time0=0.0625 eg1_level0=0.25 '
        'eg1_time1=0.03125 eg1_time1_oncc2=0.03125 '
        'eg1_level1=0.5 eg1_level1_oncc1=0.25 '
        'eg1_time2=0.0625 eg1_time2_oncc3=0.0625 eg1_level2=0\n'
    )
    compiled = read(
        sfz,
        flex_envelope_response='portable_dynamic'
        if dynamic
        else 'portable_stage_entry',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    decoded = soundfile.read(sample, always_2d=True)[0]
    prepared = sample_instrument.prepare(document, {document.assets[0].name: decoded})

    onset = 512
    first_duration = rate // 16
    entry = onset + first_duration
    held = entry + rate // 16
    release = held + 1537
    release_duration = rate // 8
    split = release + 901
    events: list[PerformanceEvent] = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60),
        *(
            ControlChange(
                tick=t, ordinal=o, part='main', scope='part', control=f'cc-{c}', value=v
            )
            for t, o, c, v in (
                (entry, 0, 1, 1),
                (entry, 1, 2, 1),
                (entry + 321, 0, 1, 0),
                (entry + 321, 1, 2, 0),
                (held + 701, 0, 1, 64 / 127),
                (release, 0, 3, 1),
                (release + 321, 0, 3, 0),
            )
        ),
        Release(tick=release, ordinal=1, part='main', trigger_id='note'),
    ]
    events.sort(key=lambda e: (e.tick, e.ordinal))
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    expected = np.zeros((rate, 2))
    levels = expected[:, 0]
    levels[onset:entry] = 0.25 * np.arange(first_duration) / first_duration
    if dynamic:
        # Stage entry is off-grid. Refresh is still measured from voice onset.
        refresh = entry + 328
        levels[entry:refresh] = 0.25 + 0.5 * np.arange(328) / 3000
        levels[refresh : entry + 1500] = 0.25 + 0.25 * np.arange(328, 1500) / 1500
        sustain_refresh = held + 704
        levels[entry + 1500 : sustain_refresh] = 0.5
        sustained = 0.5 + 0.25 * (64 / 127)
        levels[sustain_refresh:release] = sustained
        release_refresh = release + 335
        levels[release:release_refresh] = sustained * (1 - np.arange(335) / 6000)
        levels[release_refresh : release + 3000] = sustained * (
            1 - np.arange(335, 3000) / 3000
        )
    else:
        levels[entry:held] = 0.25 + 0.5 * np.arange(held - entry) / (held - entry)
        levels[held:release] = 0.75
        levels[release : release + release_duration] = 0.75 * (
            1 - np.arange(release_duration) / release_duration
        )
    expected *= amplitude * 10 ** (3 / 20)
    soundfile.write(tmp_path / 'expected.wav', expected, rate, subtype='FLOAT')

    sampler = sample_instrument.OfflineSampler(prepared, backend)
    first = sampler.advance(actions, 0, split)
    saved = sample_instrument.SamplerSnapshot.model_validate_json(
        sampler.snapshot().model_dump_json()
    )
    second = sampler.advance([], split, rate)
    audio = np.concatenate((first, second))
    soundfile.write(tmp_path / f'{backend}.wav', audio, rate, subtype='FLOAT')
    np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)
    restored = sample_instrument.OfflineSampler(prepared, backend)
    restored.restore(saved)
    np.testing.assert_allclose(
        np.concatenate(
            [
                restored.advance([], split, split + 773),
                restored.advance([], split + 773, rate),
            ]
        ),
        second,
        rtol=0,
        atol=1e-14,
    )

    if backend == 'native':
        live = NativeLiveEngine(
            {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)}, rate
        )
        rendered = np.empty_like(expected)
        live.advance_into({'sampler': actions}, [], 0, split, rendered[:split])
        live_state = live.snapshot()
        live.advance_into({'sampler': []}, [], split, rate, rendered[split:])
        soundfile.write(tmp_path / 'native-live.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(rendered, expected, rtol=0, atol=harness.FLOAT_ERROR)
        live.restore(live_state)
        replay = np.empty_like(rendered[split:])
        live.advance_into({'sampler': []}, [], split, split + 773, replay[:773])
        live.advance_into({'sampler': []}, [], split + 773, rate, replay[773:])
        np.testing.assert_array_equal(replay, rendered[split:])


def test_portable_named_stage_controls_share_filter_and_eq_through_release(
    backend: Literal['numpy', 'native'], tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    rate = harness.RATE
    source = np.sin(2 * np.pi * 2300 * np.arange(rate) / rate) / 8
    sample = tmp_path / 'tone.wav'
    soundfile.write(sample, source, rate, subtype='PCM_16')
    decoded, _ = soundfile.read(sample, always_2d=True)
    region = (
        '<region> sample=tone.wav loop_mode=no_loop key=60 pitch_keytrack=0 '
        'amp_veltrack=0 pan=-100 ampeg_release=0.4 cutoff=3200 '
        'eq1_freq=2200 eq1_gain=2 eq1_bw=1 eg1_sustain=1 '
        'eg1_time0=0.064 eg1_level0=0.25 eg1_level2=0 '
        'eg1_cutoff=-500 eg1_eq1gain=-3 eg1_eq1gain_oncc22=6 '
    )
    controlled = tmp_path / 'controlled.sfz'
    controlled.write_text(
        region + 'eg1_time1=0.032 eg1_time1_oncc21=0.032 '
        'eg1_level1=0.5 eg1_level1_oncc20=0.25 '
        'eg1_time2=0.064 eg1_time2_oncc23=0.032\n'
    )
    fixed = tmp_path / 'fixed.sfz'
    fixed.write_text(region + 'eg1_time1=0.064 eg1_level1=0.75 eg1_time2=0.096\n')
    midi_binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    onset = 512
    entry = onset + 3072
    release = entry + 1024
    split = release + 317
    events: list[PerformanceEvent] = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='note', key=60),
        *(
            ControlChange(
                tick=t, ordinal=o, part='main', scope='part', control=f'cc-{c}', value=v
            )
            for t, o, c, v in (
                (entry, 0, 20, 1),
                (entry, 1, 21, 1),
                (entry + 211, 0, 20, 0),
                (entry + 211, 1, 21, 0),
                (entry + 700, 0, 22, 1),
                (release, 0, 23, 1),
                (release + 649, 0, 23, 0),
            )
        ),
        Release(tick=release, ordinal=1, part='main', trigger_id='note'),
    ]
    for path in (fixed, controlled):
        compiled = read(
            path,
            eq_response='sfizz_rbj',
            filter_response='sfizz_rbj',
            flex_envelope_response='portable_stage_entry',
            midi_binding=midi_binding,
        )
        assert compiled.complete and compiled.instrument and compiled.binding, (
            compiled.unimplemented
        )
        document = compiled.instrument
        prepared = sample_instrument.prepare(
            document, {document.assets[0].name: decoded}
        )
        performance = [
            e
            for e in events
            if not isinstance(e, ControlChange)
            or e.control in document.body.settings.controls
        ]
        performance.sort(key=lambda e: (e.tick, e.ordinal))
        actions = sample_instrument.prepare_trace(prepared, performance, seed=0).actions
        sampler = sample_instrument.OfflineSampler(prepared, backend)
        if path == fixed:
            expected = sampler.advance(actions, 0, rate)
            soundfile.write(tmp_path / 'expected.wav', expected, rate, subtype='FLOAT')
            continue
        exported = write(document, midi_binding=compiled.binding)
        assert exported.complete, exported.unimplemented
        assert exported.contents.count('eg1_level1_oncc20=0.25') == 1
        head_actions = [a for a in actions if a.tick < split]
        tail_actions = [a for a in actions if a.tick >= split]
        first = sampler.advance(head_actions, 0, split)
        saved = sample_instrument.SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        tail = sampler.advance(tail_actions, split, rate)
        sampler.restore(saved)
        np.testing.assert_array_equal(sampler.advance(tail_actions, split, rate), tail)
        rendered = np.concatenate((first, tail))
        np.testing.assert_allclose(rendered, expected, rtol=0, atol=harness.FLOAT_ERROR)
        soundfile.write(tmp_path / f'{backend}.wav', rendered, rate, subtype='FLOAT')

        if backend == 'native':
            live = NativeLiveEngine(
                {'sampler': sample_instrument.PersistentSampler(prepared, voices=1)},
                rate,
            )
            audio = np.empty_like(rendered)
            live.advance_into({'sampler': head_actions}, [], 0, split, audio[:split])
            state = live.snapshot()
            live.advance_into({'sampler': tail_actions}, [], split, rate, audio[split:])
            np.testing.assert_allclose(
                audio, expected, rtol=0, atol=harness.FLOAT_ERROR
            )
            live.restore(state)
            replay = np.empty_like(audio[split:])
            live.advance_into({'sampler': tail_actions}, [], split, rate, replay)
            np.testing.assert_array_equal(replay, audio[split:])
            soundfile.write(tmp_path / 'native-live.wav', audio, rate, subtype='FLOAT')
            if request.config.getoption(
                '--require-reference'
            ) or request.config.getoption('--sfizz-pressure-probe'):
                request.getfixturevalue('reference_paths')
                probe = harness.require_probe(request.config, 'pressure')
                # Put the stage-entry CCs in an earlier callback so sfizz's
                # callback-start capture reads the same values.
                folder = tmp_path / 'pinned'
                folder.mkdir()
                soundfile.write(folder / sample.name, decoded, rate, subtype='PCM_16')
                stage_events = folder / 'events.txt'
                stage_events.write_text(
                    f'{onset} n 60 127\n{entry - 384} c 20 127\n'
                    f'{entry - 384} c 21 127\n{entry + 211} c 20 0\n'
                    f'{entry + 211} c 21 0\n{entry + 640} c 23 127\n'
                    f'{entry + 700} c 22 127\n{release} f 60 0\n'
                    f'{release + 649} c 23 0\n'
                )
                pinned_sfz = folder / 'instrument.sfz'
                pinned_sfz.write_text(
                    '<control> set_cc7=127 hint_ram_based=1\n' + controlled.read_text()
                )
                raw = folder / 'output.f32'
                subprocess.run(
                    [probe, str(pinned_sfz), str(stage_events), str(raw)],
                    check=True,
                    timeout=120,
                )
                pinned = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
                soundfile.write(folder / 'reference.wav', pinned, rate, subtype='FLOAT')
                windows = np.array([onset + 1536, entry + 320, release + 1024])[:, None]
                windows = windows + np.arange(256)
                actual = np.sqrt(
                    np.mean((audio[windows, 0] * harness.MASTER_GAIN) ** 2, axis=1)
                )
                reference = np.sqrt(np.mean(pinned[windows, 0] ** 2, axis=1))
                np.testing.assert_allclose(actual, reference, rtol=0.03, atol=0.0003)


def _render_live_callbacks(
    prepared: sample_instrument.PreparedSampler,
    actions: list[TraceAction],
    numbers: dict[str, int],
    block_size: int,
    replay: int | None,
) -> np.ndarray:
    rate = harness.RATE
    sampler = sample_instrument.PersistentSampler(
        prepared, voices=1, envelope_controller_numbers=numbers
    )
    live = NativeLiveEngine({'sampler': sampler}, rate)
    audio = np.empty((rate, 2))
    for start in range(0, rate, block_size):
        end = min(start + block_size, rate)
        queued = {'sampler': [a for a in actions if start <= a.tick < end]}
        if replay is not None and start < replay < end:
            saved = live.snapshot()
            first = np.empty_like(audio[start:end])
            live.advance_into(queued, [], start, end, first)
            live.restore(saved)
            live.advance_into(queued, [], start, end, audio[start:end])
            np.testing.assert_array_equal(audio[start:end], first)
        else:
            live.advance_into(queued, [], start, end, audio[start:end])
    return audio


def _render(
    request: pytest.FixtureRequest,
    folder: Path,
    dynamic: bool,
    stages: str,
    events: list[str],
    *,
    block_size: int = 256,
    amplitude_replacement: bool = True,
) -> np.ndarray:
    probe = harness.require_probe(request.config, 'pressure')
    folder.mkdir()
    rate = harness.RATE
    amplitude = 1 / 8
    soundfile.write(
        folder / 'constant.wav', np.full(rate, amplitude), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    destination = (
        'eg1_ampeg=1'
        if amplitude_replacement
        else 'eg1_amplitude=100 ampeg_release=0.1'
    )
    envelope = (
        f'{destination} eg1_sustain=1 eg1_dynamic={int(dynamic)} {stages}'
        if stages
        else 'ampeg_release=0.1'
    )
    sfz.write_text(
        '<control> hint_ram_based=1 set_cc7=127 '
        'set_cc1=0 set_cc2=0 set_cc3=0 set_cc4=0\n'
        '<region> sample=constant.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        f'{envelope}\n'
    )
    commands = folder / 'events.txt'
    commands.write_text('\n'.join(events) + '\n')
    raw = folder / 'output.f32'
    args = [probe, str(sfz), str(commands), str(raw)]
    if block_size != 256:
        args.extend(('2', str(block_size)))
    subprocess.run(args, check=True, timeout=120)
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    assert rendered.shape == (2 * rate, 2)
    soundfile.write(raw.with_suffix('.wav'), rendered, rate, subtype='FLOAT')
    return rendered[:, 0] / (amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN)


def _stage_times(frames: np.ndarray) -> np.ndarray:
    steps = np.full(frames.max() + 1, 1 / harness.RATE, dtype=np.float32)
    return np.cumsum(steps, dtype=np.float32)[frames]
