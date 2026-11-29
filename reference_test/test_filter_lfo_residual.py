from pathlib import Path
from typing import cast

import harness
import numpy as np
import pytest
import soundfile
from filter_oracle import FilterProfile, FilterSpec, render


@pytest.mark.parametrize('block', [64, 256, 257])
def test_constant_cutoff_isolates_timing_from_filter_lfo_residual(
    block: int, reference_paths: tuple[Path, Path, Path, Path]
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
