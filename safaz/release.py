"""SFZ sample windows, repeat boundaries, synchronization and release policies."""

from typing import Literal

from ufor.approach import ExponentialApproach
from ufor.samples import enums, playback

TimedChokeResponse = Literal['diagnose', 'portable_fade', 'portable_captured']
SampleEndResponse = Literal['source_exhaustion', 'portable_hold']
SampleCountResponse = Literal['portable_one_shot', 'sfizz_order', 'sfizz_repeat']
SampleWindowResponse = Literal['diagnose', 'portable_onset']
LoopPointResponse = Literal['diagnose', 'sfizz_callback', 'portable_callback']
SampleSyncResponse = Literal['diagnose', 'portable_grid']
MAX_SAMPLE_SYNC_BEATS = 32
FAST_RELEASE_TIME_CONSTANT = 0.006 / 9


def can_hold_sample_end(
    mode: enums.PlaybackMode | None,
    settings: playback.SlotPlayback,
    sample: playback.Slice,
) -> bool:
    one_shot = mode == enums.PlaybackMode.one_shot and settings.play_count in (None, 1)
    finite_repeat = settings.repeat_span_frames is not None
    return (
        (one_shot or finite_repeat)
        and not settings.end_fade_seconds
        and sample.loop is None
        and sample.end_frame - sample.start_frame >= 2
    )


def sfizz_repeat_span(sample: playback.Slice) -> int:
    return sample.end_frame - sample.start_frame - 2


def release_stage(seconds: float) -> ExponentialApproach:
    return ExponentialApproach(
        asymptote=0,
        time_constant=seconds / 9,
        minimum_time_constant=FAST_RELEASE_TIME_CONSTANT,
        threshold=0.0001,
        transition_to=0,
        transition_seconds=0.05,
        minimum_transition_distance=0.0001,
    )
