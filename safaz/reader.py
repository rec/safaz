"""Read SFZ files and seal their local sample assets."""

from contextlib import ExitStack
from functools import cache
from pathlib import Path
from typing import BinaryIO, Literal

from reccy.runtime.asset_sets import (
    AssetPreparationError,
    PackageManifest,
    export_package,
    prepare_assets,
    stream_identity,
)
from ufor.time import Rate, Timebase

from .assets import inspect_audio, open_sample
from .compiler import compile_instrument
from .flex_envelope import FlexEnvelopeResponse
from .generated import GeneratedSourceResponse
from .model import SfzCompileResult, SfzMidiBindingRequest
from .modulators import (
    CcCrossfadeResponse,
    DirectKeyPressureResponse,
    EqLfoResponse,
    FilterLfoResponse,
    LfoBeatResponse,
    LfoDepthResponse,
    LfoRateResponse,
    LfoResponse,
)
from .parser import PreprocessorResponse, parse, sample_paths
from .polyphony import PolyphonyOverflow
from .release import (
    LoopPointResponse,
    SampleCountResponse,
    SampleEndResponse,
    SampleSyncResponse,
    SampleWindowResponse,
    TimedChokeResponse,
)
from .spatial import OutputResponse


def read(
    path: Path,
    output_rate: int = 48_000,
    output_channels: list[str] | None = None,
    *,
    resolve_includes: bool = False,
    preprocessor_response: PreprocessorResponse = 'line',
    output_response: OutputResponse = 'diagnose',
    sequence_counter: Literal['reject', 'all_note_ons'] = 'reject',
    polyphony_overflow: PolyphonyOverflow = 'diagnose',
    note_polyphony_response: Literal['diagnose', 'portable_release'] = 'diagnose',
    timed_choke_response: TimedChokeResponse = 'diagnose',
    release_key_response: Literal['diagnose', 'sfizz_live'] = 'diagnose',
    logical_release_response: Literal[
        'diagnose', 'sfizz_note_off', 'sfizz_callback'
    ] = 'diagnose',
    sostenuto_response: Literal['diagnose', 'sfizz_default'] = 'diagnose',
    release_velocity_response: Literal[
        'paired_onset', 'sfizz_latest_key'
    ] = 'paired_onset',
    controller_trigger_response: Literal[
        'portable_message', 'sfizz_changes'
    ] = 'portable_message',
    filter_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    eq_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    eq_lfo_response: EqLfoResponse = 'diagnose',
    flex_envelope_response: FlexEnvelopeResponse = 'diagnose',
    filter_lfo_response: FilterLfoResponse = 'diagnose',
    filter_envelope_response: Literal['diagnose', 'portable_exponential'] = 'diagnose',
    pitch_lfo_response: LfoResponse = 'diagnose',
    amplitude_lfo_response: LfoResponse = 'diagnose',
    lfo_rate_response: LfoRateResponse = 'diagnose',
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    lfo_beat_response: LfoBeatResponse = 'diagnose',
    pan_lfo_response: Literal[
        'diagnose', 'sfizz_waveforms', 'portable_seeded'
    ] = 'diagnose',
    pitch_bend_response: Literal[
        'diagnose', 'sfizz_symmetric', 'portable_ramp'
    ] = 'diagnose',
    variation_response: Literal['diagnose', 'portable_seeded'] = 'diagnose',
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
    sample_end_response: SampleEndResponse = 'source_exhaustion',
    sample_count_response: SampleCountResponse = 'portable_one_shot',
    sample_sync_response: SampleSyncResponse = 'diagnose',
    generated_source_response: GeneratedSourceResponse = 'diagnose',
    sample_window_response: SampleWindowResponse = 'diagnose',
    loop_point_response: LoopPointResponse = 'diagnose',
    cc_crossfade_response: CcCrossfadeResponse = 'diagnose',
    pitch_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    volume_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    amplitude_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    pan_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    filter_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    filter_pressure_response: Literal['diagnose', 'portable_step'] = 'diagnose',
    direct_key_pressure_response: DirectKeyPressureResponse = 'diagnose',
    eq_cc_response: Literal['diagnose', 'portable_ramp', 'sfizz_callback'] = 'diagnose',
    sfizz_default_cc7_gain: bool = False,
    midi_binding: SfzMidiBindingRequest | None = None,
) -> SfzCompileResult:
    """Seal local assets and import with explicit stereo/48 kHz output defaults."""
    root = path.parent.resolve()

    @cache
    def load(reference: str) -> str:
        return _included_file(root, reference).read_text(encoding='utf-8-sig')

    source = parse(
        path.read_text(encoding='utf-8-sig'),
        source_name=path.name,
        include_loader=load if resolve_includes else None,
        preprocessor_response=preprocessor_response,
    )
    requests = {}
    for reference in sample_paths(source):
        sample = root.joinpath(reference).resolve()
        if not sample.is_relative_to(root):
            raise ValueError(
                f'SFZ sample escapes the instrument directory: {reference}'
            )
        requests[reference] = open_sample(sample)
    try:
        with prepare_assets(requests) as prepared:
            assets = {n: inspect_audio(s, n) for n, s in prepared.streams.items()}
    except AssetPreparationError as error:
        raise ValueError(f'Cannot read SFZ sample: {error}') from error
    return compile_instrument(
        source,
        name=path.stem,
        title=path.stem,
        assets=assets,
        output_timebase=Timebase(name='output', rate=Rate(numerator=output_rate)),
        output_channels=output_channels
        if output_channels is not None
        else ['left', 'right'],
        output_response=output_response,
        sequence_counter=sequence_counter,
        polyphony_overflow=polyphony_overflow,
        note_polyphony_response=note_polyphony_response,
        timed_choke_response=timed_choke_response,
        release_key_response=release_key_response,
        logical_release_response=logical_release_response,
        sostenuto_response=sostenuto_response,
        release_velocity_response=release_velocity_response,
        controller_trigger_response=controller_trigger_response,
        filter_response=filter_response,
        eq_response=eq_response,
        eq_lfo_response=eq_lfo_response,
        flex_envelope_response=flex_envelope_response,
        filter_lfo_response=filter_lfo_response,
        filter_envelope_response=filter_envelope_response,
        pitch_lfo_response=pitch_lfo_response,
        amplitude_lfo_response=amplitude_lfo_response,
        lfo_rate_response=lfo_rate_response,
        lfo_depth_response=lfo_depth_response,
        lfo_beat_response=lfo_beat_response,
        pan_lfo_response=pan_lfo_response,
        pitch_bend_response=pitch_bend_response,
        variation_response=variation_response,
        reverse_coordinates=reverse_coordinates,
        sample_end_response=sample_end_response,
        sample_count_response=sample_count_response,
        sample_sync_response=sample_sync_response,
        generated_source_response=generated_source_response,
        sample_window_response=sample_window_response,
        loop_point_response=loop_point_response,
        cc_crossfade_response=cc_crossfade_response,
        pitch_cc_response=pitch_cc_response,
        volume_cc_response=volume_cc_response,
        amplitude_cc_response=amplitude_cc_response,
        pan_cc_response=pan_cc_response,
        filter_cc_response=filter_cc_response,
        filter_pressure_response=filter_pressure_response,
        direct_key_pressure_response=direct_key_pressure_response,
        eq_cc_response=eq_cc_response,
        sfizz_default_cc7_gain=sfizz_default_cc7_gain,
        midi_binding=midi_binding,
    )


def package(
    path: Path,
    destination: Path,
    *,
    resolve_includes: bool = False,
    preprocessor_response: PreprocessorResponse = 'line',
) -> PackageManifest:
    """Publish a verified local SFZ and its samples without changing their bytes."""
    with ExitStack() as stack:
        document = stack.enter_context(open_sample(path))
        includes: dict[str, BinaryIO] = {}
        root = path.parent.resolve()

        @cache
        def load(reference: str) -> str:
            stream = stack.enter_context(open_sample(_included_file(root, reference)))
            includes[reference] = stream
            return stream.read().decode('utf-8-sig')

        source = parse(
            document.read().decode('utf-8-sig'),
            source_name=path.name,
            include_loader=load if resolve_includes else None,
            preprocessor_response=preprocessor_response,
        )
        references = sample_paths(source)
        if {path.name, *includes} & set(references):
            raise ValueError('SFZ source conflicts with a sample path')
        requests = {}
        for reference in references:
            sample = root.joinpath(reference).resolve()
            if not sample.is_relative_to(root):
                raise ValueError(
                    f'SFZ sample escapes the instrument directory: {reference}'
                )
            requests[reference] = open_sample(sample)
        with prepare_assets(requests) as prepared:
            for name, stream in prepared.streams.items():
                inspect_audio(stream, name)
            manifest = PackageManifest(
                files={
                    path.name: stream_identity(document),
                    **{n: stream_identity(s) for n, s in includes.items()},
                    **prepared.identities,
                }
            )
            export_package(
                destination,
                {path.name: document, **includes, **prepared.streams},
                manifest,
            )
            return manifest


def _included_file(root: Path, reference: str) -> Path:
    path = root.joinpath(reference).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError(f'SFZ include escapes the instrument directory: {reference}')
    return path
