import subprocess
from pathlib import Path
from typing import cast

import harness
import numpy as np
import pytest
import soundfile
from filter_oracle import FilterProfile, FilterSpec, cutoffs, render


def test_pinned_sample_hold_starts_at_zero_and_changes_twice_per_cycle(
    reference_paths: tuple[Path, Path, Path, Path],
    pytestconfig: pytest.Config,
) -> None:
    probe = harness.require_probe(pytestconfig, 'envelope')
    _, _, _, output = reference_paths
    folder = output / 'pinned-sample-hold'
    folder.mkdir()
    period = 4096
    delay = 18
    spec = FilterSpec(
        response='lpf_2p', lfo_frequency=harness.RATE / period, lfo_wave=12
    )
    silence = np.zeros(period * 2)
    levels = run_lfo_probe(Path(probe), folder, spec, 256, delay, silence, silence)[
        :, 0
    ]
    assert np.all(np.abs(levels) <= 1)
    assert np.all(levels[: period // 2 + 2] == 0)
    np.testing.assert_array_equal(
        np.flatnonzero(np.diff(levels)) + 1, [2050, 4097, 6146]
    )


@pytest.mark.parametrize('wave', range(8))
def test_explicit_sfizz_lfo_waveforms_render_the_authored_phase(
    wave: int,
    reference_paths: tuple[Path, Path, Path, Path],
    pytestconfig: pytest.Config,
) -> None:
    _, _, _, output = reference_paths
    note = harness.Note(tick=11)
    # A 4096-frame period is exact in the pinned float phase accumulator.
    spec = FilterSpec(
        response='lpf_2p',
        lfo_frequency=harness.RATE / 4096,
        lfo_depth=600,
        lfo_wave=wave,
    )
    case = harness.Case(
        name=f'filter-lfo-wave-{wave}',
        notes=[note],
        end_tick=2000,
        source_channels=1,
        filter_profile=FilterProfile(filters=[spec]),
    )
    block = 256
    for backend in ('numpy', 'native'):
        folder = output / f'{case.name}-{backend}'
        expected = harness.create_inputs(case, folder)
        rendered = harness.run_native_case(case, folder, backend, block, expected)
        comparison = harness.compare(rendered[: len(expected)], expected)
        assert comparison['passed'], comparison

    if pytestconfig.getoption('--require-reference') or pytestconfig.getoption(
        '--sfizz-envelope-probe'
    ):
        probe = harness.require_probe(pytestconfig, 'envelope')
        frequency = cutoffs(spec, note.key, 1, 8192, harness.RATE)
        portable = 2 * np.log2(frequency / spec.cutoff)
        trace = run_lfo_probe(
            Path(probe), folder, spec, block, 0, np.zeros_like(portable), portable
        )
        np.testing.assert_allclose(
            trace[:, 0], portable, rtol=0, atol=harness.FLOAT_ERROR
        )


@pytest.mark.parametrize('block', [64, 256, 257])
def test_constant_cutoff_isolates_timing_from_filter_lfo_residual(
    block: int,
    reference_paths: tuple[Path, Path, Path, Path],
    pytestconfig: pytest.Config,
) -> None:
    _, executable, _, output = reference_paths
    note = harness.Note(tick=11)
    constant = FilterSpec(response='lpf_2p')
    parabolic = constant.model_copy(
        update={'lfo_frequency': 2, 'lfo_depth': 1200, 'lfo_shape': 'parabolic'}
    )
    triangle = parabolic.model_copy(update={'lfo_shape': 'triangle'})
    case = harness.Case(
        name='filter-lfo-residual', notes=[note], end_tick=6000, source_channels=1
    )
    reference: dict[str, np.ndarray] = {}
    authored: dict[str, np.ndarray] = {}
    for name, spec in [('constant', constant), ('parabolic', parabolic)]:
        folder = output / f'{case.name}-{block}-{name}'
        profile = FilterProfile(filters=[spec])
        trial = case.model_copy(update={'filter_profile': profile})
        authored[name] = harness.create_inputs(trial, folder)
        reference[name] = harness.render_reference(executable, folder, block)

    onset = note.tick * 25
    # sfizz_render advances fmidi's double clock before strict event dispatch.
    clock = np.cumsum(np.full(onset + 2, 1 / harness.RATE))
    frozen_onset = int(np.searchsorted(clock, note.tick * 0.5 / 960, side='right'))
    # The source is preloaded for this entire comparison window.
    frames = 8192
    native_window = slice(onset, onset + frames)
    frozen_window = slice(frozen_onset, frozen_onset + frames)
    first_block = block - frozen_onset % block
    # sfizz repeats the previous source sample after the first voice block.
    positions = np.arange(frames)
    positions[first_block:] -= 1
    source, _ = soundfile.read(
        output / f'{case.name}-{block}-parabolic' / 'a.wav',
        frames=frames,
        always_2d=True,
    )
    predicted = {}
    for name, spec in [
        ('constant', constant),
        ('parabolic', parabolic),
        ('triangle', triangle),
    ]:
        predicted[name] = (
            render(
                FilterProfile(filters=[spec]),
                source[positions],
                note.key,
                1,
                harness.RATE,
            )
            * harness.MASTER_GAIN
            * harness.authored_pan_gains(case)
        )
    report = {
        'frozen_onset_frame': frozen_onset,
        'authored_onset_frame': onset,
        'first_repeated_sample_frame': frozen_onset + first_block,
        'constant': harness.compare(
            reference['constant'][frozen_window], predicted['constant']
        ),
        'parabolic_unshifted': harness.compare(
            reference['parabolic'][native_window], authored['parabolic'][native_window]
        ),
        'parabolic_with_client_timing': harness.compare(
            reference['parabolic'][frozen_window], predicted['parabolic']
        ),
        'triangle_with_client_timing': harness.compare(
            reference['parabolic'][frozen_window], predicted['triangle']
        ),
    }
    harness.write_json(output / f'{case.name}-{block}.json', report)
    assert report['constant']['passed']
    assert (
        harness.PCM_ERROR + harness.FLOAT_ERROR
        < cast(float, report['parabolic_with_client_timing']['maximum_error'])
        < cast(float, report['triangle_with_client_timing']['maximum_error'])
    )
    if pytestconfig.getoption('--require-reference') or pytestconfig.getoption(
        '--sfizz-envelope-probe'
    ):
        probe = harness.require_probe(pytestconfig, 'envelope')
        folder = output / f'{case.name}-{block}-parabolic'
        delay = frozen_onset % block
        gain = harness.MASTER_GAIN * harness.authored_pan_gains(case)[0]
        portable = np.log2(
            cutoffs(parabolic, note.key, 1, frames, harness.RATE) / parabolic.cutoff
        ) * (1200 / parabolic.lfo_depth)
        trace = run_lfo_probe(
            Path(probe), folder, parabolic, block, delay, source[positions, 0], portable
        )
        reference_audio = reference['parabolic'][frozen_window, 0]
        oscillator_error = float(gain * np.max(np.abs(trace[:, 1] - trace[:, 2])))
        filter_error = float(
            np.max(np.abs(gain * trace[:, 1] - predicted['parabolic'][:, 0]))
        )
        reconstruction = harness.compare(
            (gain * trace[:, 2])[:, None], reference_audio[:, None]
        )
        metrics = {
            'oscillator_peak_error': float(np.max(np.abs(trace[:, 0] - portable))),
            'oscillator_audio_peak_error': oscillator_error,
            'filter_audio_peak_error': filter_error,
            'pinned_components_vs_renderer': reconstruction,
        }
        harness.write_json(folder / 'isolated-lfo.json', metrics)
        assert reconstruction['passed']
        assert oscillator_error < harness.PCM_ERROR + harness.FLOAT_ERROR < filter_error


def run_lfo_probe(
    executable: Path,
    folder: Path,
    spec: FilterSpec,
    block: int,
    delay: int,
    source: np.ndarray,
    portable: np.ndarray,
) -> np.ndarray:
    request = folder / 'lfo-request.txt'
    trace = folder / 'lfo-trace.txt'
    header = [
        harness.RATE,
        block,
        delay + len(source),
        delay,
        spec.cutoff,
        spec.lfo_depth,
        spec.lfo_frequency,
        spec.lfo_wave if spec.lfo_wave is not None else 1,
    ]
    with request.open('w') as stream:
        stream.write(' '.join(str(v) for v in header) + '\n')
        np.savetxt(
            stream,
            np.pad(np.column_stack([source, portable]), ((delay, 0), (0, 0))),
            fmt='%.17g',
        )
    process = subprocess.run(
        [str(executable.resolve()), 'lfo', str(request), str(trace)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    harness.write_json(
        folder / 'lfo-process.json',
        {
            'arguments': process.args,
            'exit_status': process.returncode,
            'stderr': process.stderr,
        },
    )
    process.check_returncode()
    return np.loadtxt(trace)[delay:]
