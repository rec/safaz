import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile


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


def _render(
    request: pytest.FixtureRequest,
    folder: Path,
    dynamic: bool,
    stages: str,
    events: list[str],
) -> np.ndarray:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Flexible stage control qualification requires the pinned sfizz probe'
        )
    folder.mkdir()
    rate = harness.RATE
    amplitude = 1 / 8
    soundfile.write(
        folder / 'constant.wav', np.full(rate, amplitude), rate, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 set_cc1=0 set_cc2=0 set_cc3=0 set_cc4=0\n'
        '<region> sample=constant.wav key=60 pitch_keytrack=0 amp_veltrack=0 pan=-100 '
        f'eg1_ampeg=1 eg1_sustain=1 eg1_dynamic={int(dynamic)} {stages}\n'
    )
    commands = folder / 'events.txt'
    commands.write_text('\n'.join(events) + '\n')
    raw = folder / 'output.f32'
    subprocess.run([probe, str(sfz), str(commands), str(raw)], check=True, timeout=120)
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), rendered, rate, subtype='FLOAT')
    return rendered[:, 0] / (amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN)


def _stage_times(frames: np.ndarray) -> np.ndarray:
    steps = np.full(frames.max() + 1, 1 / harness.RATE, dtype=np.float32)
    return np.cumsum(steps, dtype=np.float32)[frames]
