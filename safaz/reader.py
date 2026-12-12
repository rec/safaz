"""Read SFZ files and seal their local sample assets."""

from collections.abc import Generator
from contextlib import contextmanager
from functools import cache
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import BinaryIO, Literal

from reccy.runtime.asset_sets import (
    AssetFailure,
    AssetPreparationError,
    PackageManifest,
    publish_directory,
)
from reccy.runtime.assets import AssetCacheError, ObjectIdentity
from ufor.samples.metadata import AudioMetadata
from ufor.time import Rate, Timebase

from .assets import inspect_audio, snapshot
from .compiler import compile_instrument
from .flex_envelope import FlexEnvelopeResponse
from .generated import GeneratedSourceResponse
from .model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest, SfzSource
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
    library_root: Path | None = None,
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
    source, sample_base, assets, _ = _acquire(
        path, library_root, resolve_includes, preprocessor_response, None
    )
    return compile_instrument(
        source,
        name=path.stem,
        title=path.stem,
        assets=assets,
        sample_base=sample_base,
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
    library_root: Path | None = None,
    resolve_includes: bool = False,
    preprocessor_response: PreprocessorResponse = 'line',
) -> PackageManifest:
    """Publish a verified local SFZ and its samples without changing their bytes."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(
        dir=destination.parent, prefix=f'.{destination.name}-'
    ) as directory:
        staging = Path(directory) / 'package'
        staging.mkdir()
        _, _, _, files = _acquire(
            path, library_root, resolve_includes, preprocessor_response, staging
        )
        manifest = PackageManifest(files=files)
        publish_directory(staging, destination)
        return manifest


def _acquire(
    path: Path,
    library_root: Path | None,
    resolve_includes: bool,
    preprocessor_response: PreprocessorResponse,
    staging: Path | None,
) -> tuple[
    SfzSource, PurePosixPath | None, dict[str, AudioMetadata], dict[str, ObjectIdentity]
]:
    patch_directory = path.parent.resolve()
    root, entry = _library_entry(path, patch_directory, library_root)
    sample_base = entry.parent if library_root is not None else None
    files: dict[str, ObjectIdentity] = {}

    @contextmanager
    def acquire(target: Path, name: str) -> Generator[tuple[BinaryIO, ObjectIdentity]]:
        member = (staging, name) if staging is not None else None
        with snapshot(root, target, package_member=member) as (stream, identity):
            if staging is not None:
                files[name] = identity
            yield stream, identity

    @cache
    def load(reference: str) -> str:
        target = _included_file(patch_directory, reference)
        try:
            with acquire(target, str(entry.parent / reference)) as (stream, _):
                return stream.read().decode('utf-8-sig')
        except AssetCacheError as error:
            raise ValueError(f'Cannot read SFZ include {reference}: {error}') from error

    try:
        with acquire(root / entry, str(entry)) as (stream, _):
            text = stream.read().decode('utf-8-sig')
    except AssetCacheError as error:
        raise ValueError(f'Cannot read SFZ patch {path}: {error}') from error
    source = parse(
        text,
        source_name=path.name,
        include_loader=load if resolve_includes else None,
        preprocessor_response=preprocessor_response,
    )
    if staging is not None:
        for issue in source.unimplemented:
            if (
                isinstance(issue.location, SfzLocation)
                and issue.location.opcode == '#include'
            ):
                raise ValueError(f'{path}:{issue.location.line}: {issue.reason}')
    references = sample_paths(source, sample_base=sample_base)
    del text
    load.cache_clear()
    if any(r in files for r in references):
        raise ValueError('SFZ source conflicts with a sample path')
    assets: dict[str, AudioMetadata] = {}
    failures: list[AssetFailure] = []
    for reference in references:
        sample = root.joinpath(reference).resolve()
        if not sample.is_relative_to(root):
            boundary = (
                'library root' if library_root is not None else 'instrument directory'
            )
            raise ValueError(f'SFZ sample escapes the {boundary}: {reference}')
        try:
            with acquire(sample, reference) as (stream, identity):
                metadata = inspect_audio(stream, reference, identity=identity)
                if staging is None:
                    assets[reference] = metadata
        except (OSError, AssetCacheError) as error:
            failures.append(AssetFailure(label=reference, error=type(error).__name__))
    if failures:
        error_report = AssetPreparationError(failures)
        if staging is not None:
            raise error_report
        raise ValueError(f'Cannot read SFZ sample: {error_report}') from error_report
    return source, sample_base, assets, files


def _library_entry(
    path: Path, patch_directory: Path, library_root: Path | None
) -> tuple[Path, PurePosixPath]:
    if library_root is None:
        return patch_directory, PurePosixPath(path.name)
    root = library_root.resolve(strict=True)
    if not patch_directory.is_relative_to(root) or not path.resolve().is_relative_to(
        root
    ):
        raise ValueError('SFZ patch must be inside the library root')
    entry = (patch_directory / path.name).relative_to(root)
    return root, PurePosixPath(entry.as_posix())


def _included_file(root: Path, reference: str) -> Path:
    path = root.joinpath(reference).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError(f'SFZ include escapes the instrument directory: {reference}')
    return path
