import os
import struct
import wave
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from math import sqrt
from pathlib import Path

import pytest
import soundfile
from pytest_regressions.file_regression import FileRegressionFixture
from ufor import modulation
from ufor.approach import ExponentialApproach
from ufor.assets import AudioDescription, ContentIdentity, RelativeFileLocation
from ufor.control import Scope
from ufor.interface import (
    AudioBinding,
    EventType,
    Input,
    Output,
    PerformanceBinding,
    ScoreReference,
)
from ufor.samples import (
    controls,
    crossfade,
    enums,
    instrument,
    playback,
    processing,
    selection,
)
from ufor.streams import AudioType
from ufor.time import Rate, Timebase

from safaz import compiler, exporter
from safaz.model import InstrumentLocation, SfzLocation, SfzMidiBindingRequest
from safaz.parser import PreprocessorResponse
from safaz.reader import read


def test_read_sfz_inheritance_and_common_opcodes(tmp_path: Path) -> None:
    path = tmp_path / 'Glass keys.sfz'
    _write_wav(tmp_path / 'Samples' / 'Soft glass.wav')
    _write_wav(tmp_path / 'Samples' / 'Loud glass.wav')
    path.write_text(
        """
        // Paths and global settings apply to both regions.
        <control> default_path=Samples/
        <global> ampeg_release=0.4 volume=-3 loop_mode=no_loop
        <group> lokey=c4 hikey=d#4 lovel=1 hivel=63
        <region> sample=Soft glass.wav pitch_keycenter=c4
          ampeg_attack=0.01 pan=-25 region_label=Soft
        <region> sample=Loud glass.wav key=d4 lovel=64 hivel=127
          pitch_keytrack=0 tune=5 transpose=1 direction=reverse
          offset=10 end=99 loopmode=one_shot
        """,
    )

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    instrument = result.instrument
    assert instrument.body.settings.sustain is not None
    assert instrument.body.settings.sustain.control == 'sustain'
    assert instrument.body.settings.controls['sustain'].default == 0
    assert instrument.title == 'Glass keys'
    assert len(instrument.body.slots) == 2
    soft, loud = instrument.body.slots
    assert soft.name == 'region-1'
    assert instrument.assets[0].location == RelativeFileLocation(
        path='Samples/Soft glass.wav'
    )
    assert soft.title == 'Soft'
    assert soft.mapping.lowest_key == 60
    assert soft.mapping.highest_key == 63
    assert soft.mapping.reference_pitch_hz == pytest.approx(261.625565)
    assert soft.mapping.minimum_velocity == 1 / 127
    assert soft.mapping.maximum_velocity == 63 / 127
    assert soft.processing.volume_db == -3
    assert soft.processing.pan == -0.25
    assert soft.modulation.routes[0].target == modulation.Target(
        name='processing', parameter='amplitude'
    )
    assert soft.modulation.routes[0].points[0].amount == 0
    assert soft.modulation.routes[0].points[64].amount == pytest.approx((64 / 127) ** 2)
    assert soft.modulation.routes[0].points[127].amount == 1
    assert soft.envelope.segments[1].duration == Fraction(1, 100)
    assert isinstance(soft.envelope.release[0], ExponentialApproach)
    assert soft.envelope.release[0].time_constant == 0.4 / 9
    assert [s.curve for s in soft.envelope.segments] == [0, 0, 0, -5]
    assert soft.envelope.release[0].minimum_time_constant == 0.006 / 9
    assert loud.mapping.lowest_key == 62
    assert loud.mapping.highest_key == 62
    assert not loud.mapping.pitch_tracking
    assert loud.processing.tuning_cents == 105
    assert loud.playback.direction == enums.Direction.backward
    assert loud.playback.mode == enums.PlaybackMode.one_shot
    assert instrument.body.slices[1].start_frame == 10
    assert instrument.body.slices[1].end_frame == 100


def test_read_sfz_captures_controller_window_with_local_sample(tmp_path: Path) -> None:
    path = tmp_path / 'window.sfz'
    _write_wav(tmp_path / 'a.wav')
    path.write_text(
        '<region> sample=a.wav key=60 loop_mode=no_loop '
        'offset=20 end=400 offset_cc1=-50'
    )
    result = read(
        path,
        sample_window_response='portable_onset',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    (slot,) = result.instrument.body.slots
    assert isinstance(slot, instrument.SampleSlot)
    window = slot.source_window
    assert window is not None
    assert window.offset_frames == 20
    assert window.offset_depths == {'cc-1': -50}
    assert result.instrument.body.slices[0].start_frame == 0


def test_read_sfz_velocity_curve_and_tracking(tmp_path: Path) -> None:
    path = tmp_path / 'velocity.sfz'
    _write_wav(tmp_path / 'normal.wav')
    _write_wav(tmp_path / 'inverted.wav')
    path.write_text(
        '<region> sample=normal.wav amp_veltrack=50 '
        'amp_velcurve_0=0.2 amp_velcurve_64=0.6\n'
        '<region> sample=inverted.wav amp_veltrack=-100 amp_velcurve_64=1'
    )

    result = read(path)
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    normal, inverted = result.instrument.body.slots

    normal_points = normal.modulation.routes[0].points
    assert normal_points[0].amount == 0.6
    assert normal_points[32].amount == 0.7
    assert normal_points[64].amount == 0.8
    assert normal_points[127].amount == 1
    inverted_points = inverted.modulation.routes[0].points
    assert inverted_points[0].amount == 1
    assert inverted_points[64].amount == 0
    assert inverted_points[127].amount == 0


def test_read_sfz_zero_velocity_tracking_adds_no_curve(tmp_path: Path) -> None:
    path = tmp_path / 'flat.sfz'
    _write_wav(tmp_path / 'flat.wav')
    path.write_text('<region> sample=flat.wav amp_veltrack=0')

    result = read(path)
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    assert result.instrument.body.slots[0].modulation.routes == []


def test_read_sfz_mapping_defaults(tmp_path: Path) -> None:
    path = tmp_path / 'defaults.sfz'
    _write_wav(tmp_path / 'default.wav')
    path.write_text('<region> sample=default.wav')

    result = read(path)
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    mapping = result.instrument.body.slots[0].mapping

    assert mapping.lowest_key == 0
    assert mapping.highest_key == 127
    assert mapping.reference_pitch_hz == pytest.approx(261.625565)
    assert mapping.minimum_velocity == 1 / 127
    assert mapping.maximum_velocity == 1
    assert mapping.pitch_tracking


def test_read_sfz_preserves_overlapping_layers(tmp_path: Path) -> None:
    path = tmp_path / 'layers.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text(
        '<region> sample=sample.wav key=60 lovel=1 hivel=90\n'
        '<region> sample=sample.wav key=60 lovel=40 hivel=127'
    )

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    first, second = result.instrument.body.slots
    assert first.selection is None
    assert second.selection is None
    assert first.mapping.maximum_velocity == 90 / 127
    assert second.mapping.minimum_velocity == 40 / 127
    assert exporter.write(result.instrument).complete


def test_read_sfz_preserves_phase_inversion_with_pan(tmp_path: Path) -> None:
    path = tmp_path / 'phase.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text('<region> sample=sample.wav phase=invert pan=25')

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    slot = result.instrument.body.slots[0]
    assert slot.processing.invert_polarity
    assert slot.processing.pan == 0.25


def test_stereo_pan_cc_preserves_static_width_and_position(tmp_path: Path) -> None:
    path = tmp_path / 'stereo.sfz'
    _write_wav(tmp_path / 'stereo.wav', channels=2)
    path.write_text(
        '<region> sample=stereo.wav width=35 position=25 pan_oncc1=25 amp_veltrack=0'
    )
    result = read(
        path,
        pan_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    slot = result.instrument.body.slots[0]
    assert slot.processing.stereo_width == 0.35
    assert slot.processing.stereo_position == 0.25
    assert [r.target.parameter for r in slot.modulation.routes] == ['stereo_balance']


def test_read_sfz_preserves_end_fade_swap_and_envelope_start(tmp_path: Path) -> None:
    path = tmp_path / 'stereo.sfz'
    _write_wav(tmp_path / 'stereo.wav', channels=2)
    path.write_text(
        '<region> sample=stereo.wav loop_mode=no_loop width=-100 '
        'sample_fadeout=0.25 ampeg_start=25'
    )

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert [(r.input, r.output) for r in slot.channels] == [
        ('left', 'right'),
        ('right', 'left'),
    ]
    assert slot.playback.end_fade_seconds == 0.25
    assert slot.envelope is not None
    assert slot.envelope.initial == 0.25
    assert exporter.write(result.instrument).complete


def test_read_sfz_returns_requested_midi_binding(tmp_path: Path) -> None:
    path = tmp_path / 'channels.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text('<region> sample=sample.wav lochan=2 hichan=3 loop_mode=no_loop')

    result = read(
        path,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='channels.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )

    assert result.complete
    assert result.binding is not None
    assert result.binding.body.midi[0].channels == [2, 3]
    assert result.binding.body.midi[0].controllers[0].control == 'sustain'


def test_read_sfz_loops_and_choke_groups(tmp_path: Path) -> None:
    path = tmp_path / 'hats.sfz'
    _write_wav(tmp_path / 'open.wav')
    _write_wav(tmp_path / 'closed.wav')
    path.write_text(
        """
        <group> group=1 loop_mode=loop_sustain loop_start=10 loop_end=19
        <region> sample=open.wav key=46
        <group> group=2 off_by=1 off_mode=normal
        <region> sample=closed.wav key=42 trigger=release loop_mode=one_shot
        """,
    )

    result = read(path)

    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    first, second = result.instrument.body.slots
    assert first.choke_group is None
    assert result.instrument.body.slices[0].loop is not None
    assert result.instrument.body.slices[0].loop.start_frame == 10
    assert result.instrument.body.slices[0].loop.end_frame == 20
    assert result.instrument.body.slices[0].loop.mode == enums.LoopMode.until_release
    assert isinstance(first.envelope.release[0], ExponentialApproach)
    assert first.envelope.release[0].time_constant == 0.001 / 9
    assert second.choke_group == 'sfz-group-1-normal'
    assert first.chokes[0].group == second.choke_group
    assert first.chokes[0].mode == enums.ChokeMode.release
    assert second.chokes == []
    assert second.trigger == enums.TriggerKind.logical_release


def test_empty_default_path_and_release_no_loop(tmp_path: Path) -> None:
    path = tmp_path / 'release.sfz'
    _write_wav(tmp_path / 'release.wav')
    path.write_text(
        '<control> default_path=\n'
        '<region> sample=release.wav key=60 trigger=release amp_release=0.2'
    )

    result = read(path)
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    slot = result.instrument.body.slots[0]

    assert result.instrument.assets[0].location == RelativeFileLocation(
        path='release.wav'
    )
    assert slot.trigger == enums.TriggerKind.logical_release
    assert slot.playback.mode == enums.PlaybackMode.one_shot
    assert isinstance(slot.envelope.release[0], ExponentialApproach)
    assert slot.envelope.release[0].time_constant == 0.2 / 9


def test_read_sfz_distinguishes_release_triggers(tmp_path: Path) -> None:
    path = tmp_path / 'triggers.sfz'
    _write_wav(tmp_path / 'pedal-aware.wav')
    _write_wav(tmp_path / 'key-up.wav')
    path.write_text(
        '<region> sample=pedal-aware.wav trigger=release loop_mode=loop_sustain '
        'loop_start=100 loop_end=199\n'
        '<region> sample=key-up.wav trigger=release_key loop_mode=no_loop'
    )

    result = read(path)
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    pedal_aware, key_up = result.instrument.body.slots

    assert pedal_aware.trigger == enums.TriggerKind.logical_release
    assert pedal_aware.playback.mode == enums.PlaybackMode.one_shot
    assert result.instrument.body.slices[0].loop is None
    assert key_up.trigger == enums.TriggerKind.release
    assert key_up.playback.mode == enums.PlaybackMode.one_shot


def test_read_sfz_uses_asset_layout_and_embedded_loop(tmp_path: Path) -> None:
    path = tmp_path / 'assets.sfz'
    _write_wav(tmp_path / 'mono.wav', loop=(100, 199))
    _write_wav(tmp_path / 'stereo.wav', channels=2)
    path.write_text(
        '<region> sample=mono.wav pan=-25\n'
        '<region> sample=stereo.wav pan=25 loop_mode=no_loop'
    )

    result = read(path)
    assert result.instrument is not None
    assert exporter.write(result.instrument).complete
    mono, stereo = result.instrument.body.slots

    assert mono.processing.pan == -0.25
    assert result.instrument.body.slices[0].loop is not None
    assert result.instrument.body.slices[0].loop.start_frame == 100
    assert result.instrument.body.slices[0].loop.end_frame == 200
    assert result.instrument.body.slices[0].loop.mode == enums.LoopMode.through_release
    assert stereo.processing.pan == 0
    assert stereo.processing.stereo_balance == 0.25


@pytest.mark.parametrize(
    ('wav_loop_type', 'direction'),
    [(1, enums.Direction.mirror), (2, enums.Direction.backward)],
)
def test_read_sfz_preserves_embedded_wav_loop_direction(
    tmp_path: Path, wav_loop_type: int, direction: enums.Direction
) -> None:
    path = tmp_path / 'embedded.sfz'
    _write_wav(tmp_path / 'sample.wav', loop=(100, 199), loop_type=wav_loop_type)
    path.write_text('<region> sample=sample.wav')

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slices[0].loop is not None
    assert result.instrument.body.slices[0].loop.direction == direction


@pytest.mark.parametrize('metadata', ['embedded', 'absent', 'truncated'])
def test_read_sfz_inspects_flac_loop_metadata(tmp_path: Path, metadata: str) -> None:
    sample = tmp_path / 'sample.flac'
    with soundfile.SoundFile(
        sample, 'w', samplerate=48_000, channels=1, subtype='PCM_16'
    ) as fp:
        fp.buffer_write(bytes(96_000), dtype='int16')
    if metadata != 'absent':
        data = sample.read_bytes()
        stream_info_end = 8 + int.from_bytes(data[5:8], 'big')
        payload = b'riff' + _smpl_chunk(100, 199, 0)
        if metadata == 'truncated':
            payload = payload[:-1]
        block = b'\x02' + len(payload).to_bytes(3, 'big') + payload
        sample.write_bytes(data[:stream_info_end] + block + data[stream_info_end:])
    path = tmp_path / 'loop.sfz'
    mode = '' if metadata == 'absent' else ' loop_mode=loop_continuous'
    path.write_text(f'<region> sample=sample.flac{mode}')

    if metadata == 'truncated':
        with pytest.raises(ValueError, match='Truncated FLAC RIFF smpl chunk'):
            read(path)
        return

    result = read(path)
    assert result.complete and result.instrument is not None
    loop = result.instrument.body.slices[0].loop
    if metadata == 'absent':
        assert loop is None
    else:
        assert loop is not None
        assert (loop.start_frame, loop.end_frame) == (100, 200)


def test_wav_loop_inspection_bounds_sampler_data_reads(tmp_path: Path) -> None:
    from safaz.assets import inspect_audio

    sample = tmp_path / 'loop.wav'
    _write_wav(sample, loop=(100, 199))
    data = bytearray(sample.read_bytes())
    chunk = data.index(b'smpl')
    tail = 1024 * 1024
    data.extend(bytes(tail))
    struct.pack_into('<I', data, 4, len(data) - 8)
    struct.pack_into('<I', data, chunk + 4, 60 + tail)
    struct.pack_into('<I', data, chunk + 40, tail)

    class RecordingStream(BytesIO):
        def read(self, size: int = -1) -> bytes:
            if self.tell() == chunk + 8:
                assert 0 <= size <= 60
            return super().read(size)

    metadata = inspect_audio(RecordingStream(data), sample.name)
    assert metadata.embedded_loop is not None
    assert metadata.embedded_loop.end_frame == 200
    struct.pack_into('<I', data, chunk + 4, 62 + tail)
    with pytest.raises(ValueError, match='Truncated WAV smpl chunk'):
        inspect_audio(RecordingStream(data), sample.name)


def test_multiple_embedded_loops_and_explicit_override(tmp_path: Path) -> None:
    sample = tmp_path / 'two.wav'
    _write_wav(sample, loop=(100, 199))
    data = bytearray(sample.read_bytes())
    chunk = data.index(b'smpl')
    struct.pack_into('<I', data, chunk + 36, 2)
    sample.write_bytes(data)
    patch = tmp_path / 'two.sfz'
    patch.write_text('<region> sample=two.wav')
    with pytest.raises(ValueError, match='Truncated RIFF smpl loop'):
        read(patch)

    data.extend(data[-24:])
    struct.pack_into('<I', data, 4, len(data) - 8)
    struct.pack_into('<I', data, chunk + 4, 84)
    sample.write_bytes(data)
    result = read(patch)
    assert result.instrument is not None
    assert 'first of 2' in result.unimplemented[0].reason
    patch.write_text(
        '<region> sample=two.wav loop_mode=loop_continuous loop_start=50 loop_end=99'
    )
    result = read(patch)
    assert result.complete and result.instrument is not None
    loop = result.instrument.body.slices[0].loop
    assert loop is not None and (loop.start_frame, loop.end_frame) == (50, 100)


def test_read_sfz_rejects_missing_asset(tmp_path: Path) -> None:
    path = tmp_path / 'missing.sfz'
    path.write_text('<region> sample=missing.wav loop_mode=no_loop')

    with pytest.raises(ValueError, match='Cannot read SFZ sample'):
        read(path)


def test_read_sfz_resolves_defined_sample_and_key(tmp_path: Path) -> None:
    path = tmp_path / 'defined.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text(
        '#define $SAMPLE sample.wav\n'
        '#define $KEY 60\n'
        '<region> sample=$SAMPLE key=$KEY loop_mode=no_loop\n'
    )

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.assets[0].location.path == 'sample.wav'
    assert result.instrument.body.slots[0].mapping.lowest_key == 60


def test_read_sfz_requires_explicit_sequence_counter_rule(tmp_path: Path) -> None:
    path = tmp_path / 'sequence.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text('<region> sample=sample.wav key=60 seq_length=2 seq_position=1')

    default = read(path)
    opted_in = read(path, sequence_counter='all_note_ons')

    assert [i.location.opcode for i in default.unimplemented] == [
        'seq_length',
        'seq_position',
    ]
    assert opted_in.complete
    assert opted_in.instrument is not None
    assert opted_in.instrument.body.slots[0].sequence == selection.SequencePosition(
        length=2, position=1
    )


def test_read_sfz_polyphony_keeps_default_diagnostic_and_accepts_choice(
    tmp_path: Path,
) -> None:
    path = tmp_path / 'polyphony.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text('<region> sample=sample.wav group=4 polyphony=2 key=60')

    default = read(path)
    accepted = read(path, polyphony_overflow='oldest_immediate')

    assert default.instrument is not None
    assert [i.location.opcode for i in default.unimplemented] == ['polyphony']
    assert accepted.complete
    assert accepted.instrument is not None
    assert accepted.instrument.body.slots[0].voice_pool == 'sfz-group-4'
    assert accepted.instrument.body.voice_pools[0].policy.maximum_voices == 2


def test_sfz_import_seals_assets_without_changing_media(tmp_path: Path) -> None:
    path = tmp_path / 'source.sfz'
    sample = tmp_path / 'sample.wav'
    _write_wav(sample, loop=(100, 199))
    before = sample.read_bytes()
    path.write_text('<region> sample=sample.wav')
    result = read(path, output_rate=96_000, output_channels=['mono'])
    assert result.instrument is not None
    asset = result.instrument.assets[0]
    assert asset.content == ContentIdentity(
        byte_length=len(before), sha256=sha256(before).hexdigest()
    )
    assert asset.audio.frames == 48_000
    assert asset.audio.channels == ['mono']
    assert asset.encoding == 'WAV/PCM_16'
    clocks = {t.name: t.rate.numerator for t in result.instrument.timebases}
    assert clocks[asset.audio.timebase] == 48_000
    assert clocks[next(p.stream.timebase for p in result.instrument.outputs)] == 96_000
    assert sample.read_bytes() == before


def test_read_sfz_imports_accepted_static_filter_after_amplitude(
    tmp_path: Path,
) -> None:
    _write_wav(tmp_path / 'sample.wav')
    path = tmp_path / 'filtered.sfz'
    path.write_text('<region> sample=sample.wav cutoff=1000 resonance=20')

    result = read(path, filter_response='sfizz_rbj')

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == [
        processing.ResonantFilter(
            name='sfz-filter-1',
            response=processing.FilterResponse.lowpass,
            cutoff_hz=1000,
            q=10,
        )
    ]
    assert (
        result.instrument.body.slots[0].processing.filter_order
        == processing.FilterOrder.after_amplitude
    )


@pytest.mark.parametrize('library_relative', [False, True])
def test_sfz_import_rejects_symlinks_outside_its_boundary(
    tmp_path: Path, library_relative: bool
) -> None:
    folder = tmp_path / 'instrument'
    folder.mkdir()
    _write_wav(tmp_path / 'outside.wav')
    try:
        (folder / 'linked.wav').symlink_to(tmp_path / 'outside.wav')
    except OSError as e:
        if getattr(e, 'winerror', None) != 1314:
            raise
        pytest.skip('Windows requires Developer Mode or symlink privileges')
    path = folder / 'source.sfz'
    path.write_text('<region> sample=linked.wav')
    root = folder if library_relative else None
    boundary = 'library root' if library_relative else 'instrument directory'
    with pytest.raises(ValueError, match=f'escapes the {boundary}'):
        read(path, library_root=root)


def test_library_root_supports_sibling_samples_and_preserves_package_layout(
    tmp_path: Path,
) -> None:
    from reccy.runtime.asset_sets import verify_package

    from safaz.reader import package

    library = tmp_path / 'library'
    programs = library / 'Programs'
    programs.mkdir(parents=True)
    patch = programs / 'cello.sfz'
    patch.write_text(
        '#include "bowed.sfzh"\n<region> sample=../Samples/bow.wav key=61\n'
    )
    include = programs / 'bowed.sfzh'
    include.write_text(
        '<control> default_path=..\\Samples\\\n<region> sample=bow.wav key=60\n'
        '<control> default_path=\n'
    )
    sample = library / 'Samples/bow.wav'
    _write_wav(sample)

    result = read(patch, library_root=library, resolve_includes=True)
    assert result.complete and result.instrument is not None
    assert [a.location for a in result.instrument.assets] == [
        RelativeFileLocation(path='Samples/bow.wav')
    ]
    assert len(result.instrument.body.slots) == 2
    exported = exporter.write(result.instrument)
    assert exported.complete and 'sample=Samples/bow.wav\n' in exported.contents

    destination = tmp_path / 'packed'
    manifest = package(patch, destination, library_root=library, resolve_includes=True)
    verify_package(destination, manifest)
    assert set(manifest.files) == {
        'Programs/cello.sfz',
        'Programs/bowed.sfzh',
        'Samples/bow.wav',
    }
    assert (destination / 'Programs/cello.sfz').read_bytes() == patch.read_bytes()
    restored = read(
        destination / 'Programs/cello.sfz',
        library_root=destination,
        resolve_includes=True,
    )
    assert restored == result


@pytest.mark.parametrize(
    'reference', ['../../outside.wav', '/outside.wav', 'C:\\outside.wav']
)
def test_library_root_rejects_samples_outside_its_boundary(
    tmp_path: Path, reference: str
) -> None:
    root = tmp_path / 'library'
    folder = root / 'Programs'
    folder.mkdir(parents=True)
    patch = folder / 'instrument.sfz'
    patch.write_text(f'<region> sample={reference}')
    _write_wav(tmp_path / 'outside.wav')

    with pytest.raises(ValueError, match='escapes the library root|must be relative'):
        read(patch, library_root=root)


@pytest.mark.parametrize('separator', ['/', '\\'])
@pytest.mark.parametrize('newline', ['\n', '\r\n'])
@pytest.mark.parametrize('bom', [b'', b'\xef\xbb\xbf'])
def test_read_sfz_preserves_portable_paths_and_utf8(
    tmp_path: Path, separator: str, newline: str, bom: bytes
) -> None:
    folder = tmp_path / 'Gläss 音'
    sample = folder / 'Samples 音' / 'Glass' / 'Soft ä.wav'
    _write_wav(sample, loop=(100, 199))
    path = folder / 'Gläss.sfz'
    text = newline.join(
        [
            f'<control> default_path=Samples 音{separator}',
            f'<region> sample=Glass{separator}Soft ä.wav key=60',
            '',
        ]
    )
    path.write_bytes(bom + text.encode('utf-8'))

    result = read(path)

    assert result.complete
    assert result.instrument is not None
    asset = result.instrument.assets[0]
    assert asset.location == RelativeFileLocation(path='Samples 音/Glass/Soft ä.wav')
    assert asset.content == ContentIdentity(
        byte_length=sample.stat().st_size,
        sha256=sha256(sample.read_bytes()).hexdigest(),
    )
    assert result.instrument.body.slices[0].loop == playback.Loop(
        start_frame=100,
        end_frame=200,
        mode=enums.LoopMode.through_release,
        crossfade_frames=48,
        crossfade_mode=enums.LoopCrossfadeMode.pre_entry,
    )


@pytest.mark.parametrize(
    ('text', 'header', 'opcode', 'value', 'column', 'has_instrument', 'reason'),
    [
        (
            '<region> sample=a.wav key=60 cutoff=1000',
            'region',
            'cutoff',
            '1000',
            30,
            True,
            'SFZ filter requires filter_response="sfizz_rbj" '
            'to accept the verified static response',
        ),
        (
            '#include "other.sfz"',
            'preprocessor',
            '#include',
            '"other.sfz"',
            1,
            False,
            'SFZ #include requires an include loader or resolve_includes=True',
        ),
        (
            '<region> sample=a.wav trigger=release loop_mode=loop_continuous '
            'loop_start=10 loop_end=20',
            'region',
            'loop_mode',
            'loop_continuous',
            39,
            True,
            'Release-triggered loop_continuous playback is not implemented',
        ),
        (
            '<region> sample=*sine key=60',
            'region',
            'sample',
            '*sine',
            10,
            False,
            'Generated SFZ samples require '
            'generated_source_response="sfizz_fixed_phase"',
        ),
    ],
)
def test_read_sfz_reports_unimplemented_features(
    tmp_path: Path,
    text: str,
    header: str,
    opcode: str | None,
    value: str | None,
    column: int,
    has_instrument: bool,
    reason: str,
) -> None:
    path = tmp_path / 'bad.sfz'
    path.write_text(text)
    _write_wav(tmp_path / 'a.wav')

    result = read(path)

    assert not result.complete
    assert (result.instrument is not None) is has_instrument
    report = result.readiness()
    assert report.ok is has_instrument
    assert [r.key for r in report.warnings] == ['coverage']
    assert len(result.unimplemented) == 1
    feature = result.unimplemented[0]
    assert isinstance(feature.location, SfzLocation)
    assert feature.location.header == header
    assert feature.location.opcode == opcode
    assert feature.value == value
    assert feature.location.line == 1
    assert feature.location.column == column
    assert feature.reason == reason


def test_read_sfz_reports_unsupported_header_and_opcode(tmp_path: Path) -> None:
    path = tmp_path / 'curve.sfz'
    path.write_text('<curve> curve_index=1')

    result = read(path)

    assert result.instrument is None
    assert len(result.unimplemented) == 2
    assert result.unimplemented[0].reason == (
        'SFZ curve header requires curve-table support'
    )
    opcode = result.unimplemented[1]
    assert isinstance(opcode.location, SfzLocation)
    assert opcode.location.header == 'curve'
    assert opcode.location.opcode == 'curve_index'
    assert opcode.value == '1'


@pytest.mark.parametrize(
    ('text', 'message'),
    [
        ('<region> sample=a.wav amp_veltrack=101', 'between -100 and 100'),
        ('<region> sample=a.wav amp_velcurve_128=1', 'velocity must be'),
        ('<region> sample=a.wav amp_velcurve_64=1.1', 'between 0 and 1'),
        ('<region> sample=a.wav loop_mode=loop_sustain', 'explicit values'),
        ('<region> key=60', 'sample is required'),
    ],
)
def test_read_sfz_rejects_malformed_input(
    tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / 'bad.sfz'
    path.write_text(text)
    _write_wav(tmp_path / 'a.wav')

    with pytest.raises(ValueError, match=message):
        read(path)


def test_write_sfz_is_deterministic_and_round_trips_complete_import(
    tmp_path: Path,
) -> None:
    path = tmp_path / 'source.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text(
        '<region> sample=sample.wav key=69 volume=-3 pan=25 '
        'direction=reverse offset=10 end=999 loop_mode=one_shot '
        'ampeg_attack=0.1 ampeg_release=0.2'
    )
    first = read(path)
    assert first.instrument is not None

    exported = exporter.write(first.instrument)
    assert exported.complete
    assert exported == exporter.write(first.instrument)
    output = tmp_path / 'output.sfz'
    output.write_text(exported.contents, encoding='utf-8')
    second = read(output)

    assert second.complete
    assert second.instrument is not None
    assert second.instrument.body.settings == first.instrument.body.settings
    assert second.instrument.body.slots == first.instrument.body.slots


def test_write_sfz_preserves_recs_metadata(
    tmp_path: Path, file_regression: FileRegressionFixture
) -> None:
    document = _instrument(
        instrument_name='Gläss\nKeys',
        instrument_description='Instrument\ndescription',
        instrument_tags=['#bright', '#unicode-ä'],
        slot=instrument.SampleSlot(
            name='glass-1',
            title='Soft\nGlass',
            description='Slot\ndescription',
            tags=['#soft', '#layer-1'],
            slice='sample',
            channels=[
                processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
                for c in ['left', 'right']
            ],
            mapping=playback.Mapping(
                lowest_key=60,
                highest_key=60,
                reference_pitch_hz=261.6255653005986,
            ),
        ),
    )
    _write_wav(tmp_path / 'sample.wav')

    exported = exporter.write(document)
    assert exported.complete
    file_regression.check(exported.contents, extension='.sfz', encoding='utf-8')
    path = tmp_path / 'renamed.sfz'
    path.write_text(exported.contents, encoding='utf-8')
    restored = read(path)

    assert restored.complete
    assert restored.instrument is not None
    assert restored.instrument.title == 'Gläss\nKeys'
    assert restored.instrument.description == 'Instrument\ndescription'
    assert restored.instrument.tags == ['#bright', '#unicode-ä']
    slot = restored.instrument.body.slots[0]
    assert slot.name == 'glass-1'
    assert slot.title == 'Soft\nGlass'
    assert slot.description == 'Slot\ndescription'
    assert slot.tags == ['#soft', '#layer-1']


def test_write_sfz_exports_loops_chokes_crossfades_and_velocity(tmp_path: Path) -> None:
    points = [
        modulation.Point(input=0.0, amount=0.25),
        modulation.Point(input=64 / 127, amount=0.75),
        modulation.Point(input=1.0, amount=1.0),
    ]
    first = instrument.SampleSlot(
        name='open',
        slice='open',
        channels=[
            processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
            for c in ['left', 'right']
        ],
        mapping=playback.Mapping(
            lowest_key=40,
            highest_key=80,
            reference_pitch_hz=440.0,
        ),
        choke_group='open-hat',
        crossfades=[
            crossfade.KeyCrossfade(
                input=enums.CrossfadeInput.key,
                direction=enums.FadeDirection.fade_in,
                start=40,
                end=50,
                curve=enums.FadeCurve.equal_power,
            ),
            crossfade.KeyCrossfade(
                input=enums.CrossfadeInput.velocity,
                direction=enums.FadeDirection.fade_out,
                start=64 / 127,
                end=1.0,
            ),
        ],
        bindings=[processing.EventBinding(name='velocity', kind='velocity')],
        modulation=modulation.Modulation(
            sources=[
                modulation.Source(name='velocity', scope='voice', minimum=0, maximum=1)
            ],
            parameters=[
                modulation.Parameter(
                    target=modulation.Target(name='processing', parameter='amplitude'),
                    scope=Scope.voice,
                    unit=modulation.Unit.ratio,
                    minimum=0,
                    maximum=1,
                    default=1,
                )
            ],
            routes=[
                modulation.Route(
                    name='velocity-gain',
                    source='velocity',
                    target=modulation.Target(name='processing', parameter='amplitude'),
                    operation=modulation.Operation.multiply,
                    unit=modulation.Unit.ratio,
                    points=points,
                )
            ],
        ),
    )

    second = instrument.SampleSlot(
        name='closed',
        slice='closed',
        channels=[
            processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
            for c in ['left', 'right']
        ],
        mapping=playback.Mapping(
            lowest_key=42,
            highest_key=42,
            reference_pitch_hz=440.0,
        ),
        playback=playback.SlotPlayback(mode=enums.PlaybackMode.one_shot),
        chokes=[selection.Choke(group='open-hat', mode=enums.ChokeMode.release)],
        trigger=enums.TriggerKind.logical_release,
    )
    document = _instrument(
        slots=[first, second],
        loop=playback.Loop(
            start_frame=100,
            end_frame=200,
            mode=enums.LoopMode.through_release,
            crossfade_frames=48,
            crossfade_mode=enums.LoopCrossfadeMode.pre_entry,
        ),
    )
    _write_wav(tmp_path / 'open.wav')
    _write_wav(tmp_path / 'closed.wav')

    exported = exporter.write(document)
    assert exported.complete
    path = tmp_path / 'export.sfz'
    path.write_text(exported.contents, encoding='utf-8')
    restored = read(path)

    assert restored.complete
    assert restored.instrument is not None
    open_hat, closed_hat = restored.instrument.body.slots
    assert restored.instrument.body.slices[0].loop == document.body.slices[0].loop
    assert open_hat.crossfades == first.crossfades
    assert [p.amount for p in open_hat.modulation.routes[0].points][64] == 0.75
    assert closed_hat.chokes[0].mode == enums.ChokeMode.release
    assert closed_hat.trigger == enums.TriggerKind.logical_release


def test_write_sfz_reports_precise_omissions_and_keeps_valid_slots() -> None:
    bad = instrument.SampleSlot(
        name='bad',
        slice='bad',
        channels=[
            processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
            for c in ['left', 'right']
        ],
        mapping=playback.Mapping(
            lowest_key=60,
            highest_key=60,
            reference_pitch_hz=440.0,
        ),
    )
    good = instrument.SampleSlot(
        name='good',
        slice='good',
        channels=[
            processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
            for c in ['left', 'right']
        ],
        mapping=playback.Mapping(
            lowest_key=61,
            highest_key=61,
            reference_pitch_hz=440.0,
        ),
        playback=playback.SlotPlayback(direction=enums.Direction.mirror),
    )
    document = _instrument(slots=[bad, good])

    exported = exporter.write(document)

    assert not exported.complete
    assert exported.contents.count('<region>') == 1
    assert 'sample=good.wav' in exported.contents
    assert [
        f.location.path
        for f in exported.unimplemented
        if isinstance(f.location, InstrumentLocation)
    ] == [
        'body.slots[0].sample',
        'body.slots[1].playback.direction',
    ]


def test_write_sfz_with_no_representable_slot_has_only_generated_comment() -> None:
    slot = instrument.SampleSlot(
        name='bad',
        slice='bad',
        channels=[
            processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
            for c in ['left', 'right']
        ],
        mapping=playback.Mapping(
            lowest_key=60,
            highest_key=60,
            reference_pitch_hz=440.0,
        ),
    )

    exported = exporter.write(_instrument(slot=slot))

    assert not exported.complete
    assert exported.contents == '// Generated by safaz\n'
    assert isinstance(exported.unimplemented[-1].location, InstrumentLocation)
    assert exported.unimplemented[-1].location.path == 'body.slots'


def test_metadata_follows_actual_region_tokens(tmp_path: Path) -> None:
    patch = tmp_path / 'instrument.sfz'
    _write_wav(tmp_path / 'a.wav')
    record = (
        '// recs:slot {"name":"first","title":"a /* b */ c",'
        '"description":null,"tags":[]}'
    )
    patch.write_text(
        f'<global> sample=a.wav // <region>\n{record}\n<REGION> key=60 <region> key=61'
    )
    result = read(patch, resolve_includes=True)
    assert result == read(patch)
    assert result.instrument is not None
    first, second = result.instrument.body.slots
    assert first.name == 'first' and first.title == 'a /* b */ c'
    assert second.name == 'region-2'
    patch.write_text(f'{record}\n{record}\n<region> sample=a.wav')
    with pytest.raises(ValueError, match='lines 1 and 2'):
        read(patch)


def test_read_sfz_reports_unknown_recs_metadata_version(tmp_path: Path) -> None:
    path = tmp_path / 'metadata.sfz'
    _write_wav(tmp_path / 'sample.wav')
    path.write_text(
        '// recs:instrument '
        '{"version":3,"title":"Future","description":null,"tags":[]}\n'
        '<region> sample=sample.wav loop_mode=no_loop'
    )

    result = read(path)

    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.name == 'metadata'
    assert result.unimplemented[0].reason == (
        'Recs SFZ metadata version is not implemented'
    )


def test_read_sfz_rejects_malformed_recs_metadata(tmp_path: Path) -> None:
    path = tmp_path / 'metadata.sfz'
    path.write_text('// recs:slot not-json\n<region> sample=sample.wav')

    with pytest.raises(ValueError, match='Malformed recs metadata'):
        read(path)


def test_write_sfz_serializes_unsupported_control_diagnostic() -> None:
    slot = instrument.SampleSlot(
        name='slot',
        slice='sample',
        channels=[
            processing.ChannelRoute(input='mono', output=c, gain=sqrt(0.5))
            for c in ['left', 'right']
        ],
        mapping=playback.Mapping(
            lowest_key=60,
            highest_key=60,
            reference_pitch_hz=440.0,
        ),
    )
    document = _instrument(slot=slot)
    document = document.model_copy(
        update={
            'body': document.body.model_copy(
                update={
                    'settings': document.body.settings.model_copy(
                        update={
                            'controls': {'expression': controls.ControlDeclaration()},
                            'sustain': None,
                        }
                    )
                }
            )
        }
    )

    exported = exporter.write(document)

    assert not exported.complete
    assert exported.unimplemented[1].value == (
        '{"expression":{"polarity":"unipolar","default":0.0}}'
    )


def _instrument(
    *,
    slot: instrument.SampleSlot | None = None,
    slots: list[instrument.SampleSlot] | None = None,
    loop: playback.Loop | None = None,
    instrument_name: str = 'Test',
    instrument_description: str | None = None,
    instrument_tags: list[str] | None = None,
) -> instrument.SampleInstrumentScore:
    selected = slots if slots is not None else [slot] if slot is not None else []
    return instrument.SampleInstrumentScore(
        name='test',
        title=instrument_name,
        description=instrument_description,
        tags=instrument_tags or [],
        timebases=[Timebase(name='audio', rate=Rate(numerator=48000))],
        assets=[
            instrument.AudioAsset(
                name=s.slice,
                location=RelativeFileLocation(
                    path='bad=sample.wav' if s.slice == 'bad' else f'{s.slice}.wav'
                ),
                encoding='WAV/PCM_16',
                content=ContentIdentity(byte_length=0, sha256='0' * 64),
                audio=AudioDescription(
                    timebase='audio', channels=['mono'], frames=48000
                ),
            )
            for s in selected
        ],
        inputs=[
            Input(
                name='performance',
                stream=EventType(
                    timebase='audio', kinds=['trigger', 'release', 'control_change']
                ),
                binding=PerformanceBinding(),
            )
        ],
        outputs=[
            Output(
                name='audio',
                stream=AudioType(timebase='audio', channels=['left', 'right']),
                binding=AudioBinding(),
            )
        ],
        body=instrument.SampleInstrument(
            pan_law=processing.PanLaw.sfizz,
            settings=instrument.SampleSettings(
                envelope=compiler.amplitude_envelope({'ampeg_release': '0'}),
                controls={'sustain': controls.ControlDeclaration()},
                sustain=selection.Sustain(control='sustain'),
            ),
            slots=selected,
            slices=[
                playback.Slice(
                    name=s.slice,
                    asset=s.slice,
                    end_frame=48000,
                    loop=loop if i == 0 else None,
                )
                for i, s in enumerate(selected)
            ],
        ),
    )


def _write_wav(
    path: Path,
    channels: int = 1,
    loop: tuple[int, int] | None = None,
    loop_type: int = 0,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as fp:
        fp.setnchannels(channels)
        fp.setsampwidth(2)
        fp.setframerate(48_000)
        fp.writeframes(b'\0\0' * channels * 48_000)
    if loop is None:
        return

    data = path.read_bytes() + _smpl_chunk(*loop, loop_type)
    path.write_bytes(data[:4] + struct.pack('<I', len(data) - 8) + data[8:])


def _smpl_chunk(start: int, end: int, loop_type: int) -> bytes:
    smpl = struct.pack(
        '<15I', 0, 0, 20_833, 60, 0, 0, 0, 1, 0, 0, loop_type, start, end, 0, 0
    )
    return b'smpl' + struct.pack('<I', len(smpl)) + smpl


def test_read_sfz_imports_explicitly_accepted_filter_lfo(tmp_path: Path) -> None:
    _write_wav(tmp_path / 'sample.wav')
    path = tmp_path / 'lfo.sfz'
    path.write_text(
        '<region> sample=sample.wav cutoff=1000 fillfo_freq=2 fillfo_depth=1200'
    )
    result = read(
        path, filter_response='sfizz_rbj', filter_lfo_response='sfizz_triangle'
    )
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert 'sfz-filter-lfo' in slot.envelfos
    assert any(r.source == 'filter-lfo' for r in slot.modulation.routes)


@pytest.mark.parametrize('channels', [1, 4])
def test_sample_snapshot_survives_source_replacement(
    tmp_path: Path, channels: int
) -> None:
    from safaz.assets import inspect_audio, open_sample, read_audio_metadata

    sample = tmp_path / 'sample.wav'
    _write_wav(sample, channels=channels)
    original = sample.read_bytes()
    before = read_audio_metadata(sample)
    with open_sample(sample) as stream:
        sample.write_bytes(b'changed after preparation')
        metadata = inspect_audio(stream, 'sample.wav')
    assert metadata == before
    assert metadata.sha256 == sha256(original).hexdigest()
    assert metadata.byte_length == len(original)


def test_small_import_and_package_need_no_separate_scratch_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    from reccy.runtime.asset_sets import verify_package

    from safaz.reader import package

    patch = tmp_path / 'patch.sfz'
    patch.write_text('#include "part.sfzh"')
    (tmp_path / 'part.sfzh').write_text('<region> sample=one.wav')
    _write_wav(tmp_path / 'one.wav')
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path / 'unavailable'))
    assert read(patch, resolve_includes=True).complete

    # A larger sample must also fit directly into the package staging area.
    _write_wav(tmp_path / 'one.wav', channels=4)
    destination = tmp_path / 'package'
    manifest = package(patch, destination, resolve_includes=True)
    verify_package(destination, manifest)
    assert set(manifest.files) == {'patch.sfz', 'part.sfzh', 'one.wav'}


@pytest.mark.skipif(os.name != 'posix', reason='POSIX descriptor limits and FIFOs')
def test_asset_reads_finish_without_fifo_writers_or_many_descriptors(
    tmp_path: Path,
) -> None:
    from multiprocessing import get_context

    process = get_context('spawn').Process(target=_check_asset_limits, args=(tmp_path,))
    process.start()
    process.join(20)
    if process.is_alive():
        process.kill()
        process.join()
        pytest.fail('Asset acquisition stalled')
    assert process.exitcode == 0


def _check_asset_limits(root: Path) -> None:
    import resource

    from reccy.runtime.asset_sets import verify_package

    from safaz.reader import package

    os.mkfifo(root / 'pipe')
    patch = root / 'patch.sfz'
    with pytest.raises(ValueError, match='Cannot read SFZ patch'):
        read(root / 'pipe')
    patch.write_text('#include "pipe"')
    with pytest.raises(ValueError, match='Cannot read SFZ include'):
        read(patch, resolve_includes=True)
    patch.write_text('<region> sample=pipe')
    with pytest.raises(ValueError, match='Cannot read SFZ sample'):
        read(patch)

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(32, soft), hard))
    for index in range(40):
        _write_wav(root / f'{index}.wav')
    patch.write_text(''.join(f'<region> sample={i}.wav\n' for i in range(40)))
    assert read(patch).complete
    destination = root / 'packed'
    manifest = package(patch, destination)
    assert len(manifest.files) == 41
    verify_package(destination, manifest)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX symlink replacement')
@pytest.mark.parametrize('publish', [False, True])
def test_sample_parent_swap_cannot_leave_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, publish: bool
) -> None:
    from reccy.runtime.asset_sets import AssetPreparationError

    from safaz.reader import package

    library = tmp_path / 'library'
    folder = library / 'samples'
    outside = tmp_path / 'outside'
    _write_wav(folder / 'sample.wav')
    _write_wav(outside / 'sample.wav', channels=2)
    patch = library / 'patch.sfz'
    patch.write_text('<region> sample=samples/sample.wav')
    resolve = Path.resolve

    def swap(path: Path, strict: bool = False) -> Path:
        target = resolve(path, strict=strict)
        if path == folder / 'sample.wav' and not folder.is_symlink():
            folder.rename(library / 'original')
            folder.symlink_to(outside, target_is_directory=True)
        return target

    monkeypatch.setattr(Path, 'resolve', swap)
    if publish:
        with pytest.raises(AssetPreparationError, match='samples/sample.wav'):
            package(patch, tmp_path / 'packed')
        assert not (tmp_path / 'packed').exists()
    else:
        with pytest.raises(ValueError, match='samples/sample.wav'):
            read(patch)


def test_read_reports_all_missing_samples(tmp_path: Path) -> None:
    path = tmp_path / 'missing.sfz'
    path.write_text('<region> sample=one.wav\n<region> sample=two.wav')
    with pytest.raises(ValueError, match='one.wav.*two.wav'):
        read(path)


def test_package_preserves_sfz_and_sample_bytes(tmp_path: Path) -> None:
    from reccy.runtime.asset_sets import verify_package

    from safaz.reader import package

    source = tmp_path / 'instrument.sfz'
    source.write_text('<region> sample=samples/one.wav loop_mode=no_loop')
    _write_wav(tmp_path / 'samples/one.wav')
    destination = tmp_path / 'export'
    manifest = package(source, destination)
    verify_package(destination, manifest)
    assert (destination / source.name).read_bytes() == source.read_bytes()
    assert (destination / 'samples/one.wav').read_bytes() == (
        tmp_path / 'samples/one.wav'
    ).read_bytes()
    assert read(destination / source.name).complete
    with pytest.raises(FileExistsError):
        package(source, destination)


def test_nested_includes_share_macros_and_keep_source_locations(tmp_path: Path) -> None:
    instrument_file = tmp_path / 'instrument.sfz'
    instrument_file.write_text(
        '#define $LAYERS parts/layers.sfzh\n'
        '<control> default_path=samples/\n'
        '// #include "ignored.sfzh"\n'
        '#include "$LAYERS"\n'
        '<region> sample=a.wav key=61 volume=$GAIN unknown_root=1\n'
    )
    (tmp_path / 'parts').mkdir()
    (tmp_path / 'parts/layers.sfzh').write_text('#include "macros.sfzh"\n')
    (tmp_path / 'macros.sfzh').write_text(
        '#define $GAIN -8\n<region> sample=a.wav key=60 volume=$GAIN eq1_gain=2\n'
    )
    _write_wav(tmp_path / 'samples/a.wav')

    result = read(instrument_file, resolve_includes=True)
    assert result.instrument is not None
    assert [s.mapping.lowest_key for s in result.instrument.body.slots] == [60, 61]
    assert [s.processing.volume_db for s in result.instrument.body.slots] == [-8, -8]
    assert result.instrument.assets[0].location == RelativeFileLocation(
        path='samples/a.wav'
    )
    assert [
        (i.location.file, i.location.line, i.location.opcode)
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    ] == [('macros.sfzh', 2, 'eq1_gain'), ('instrument.sfz', 5, 'unknown_root')]


def test_inline_directive_suffix_keeps_its_original_location(tmp_path: Path) -> None:
    path = tmp_path / 'instrument.sfz'
    include_line = '  #include "$PART" <region> sample=a.wav key=$KEY unknown_root=1'
    path.write_text(f'#define $PART child.sfzh\n{include_line}\n')
    child_line = '#define $KEY 62 <region> sample=a.wav key=60 unknown_child=1'
    (tmp_path / 'child.sfzh').write_text(child_line + '\n')
    _write_wav(tmp_path / 'a.wav')

    result = read(path, resolve_includes=True, preprocessor_response='sfizz_inline')
    assert result.instrument is not None
    assert [s.mapping.lowest_key for s in result.instrument.body.slots] == [60, 62]
    assert [
        (i.location.file, i.location.line, i.location.column, i.location.opcode)
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    ] == [
        ('child.sfzh', 1, child_line.index('unknown_child') + 1, 'unknown_child'),
        ('instrument.sfz', 2, include_line.index('unknown_root') + 1, 'unknown_root'),
    ]
    (tmp_path / 'child.sfzh').write_text('#define $KEY 62 stray\n')
    with pytest.raises(
        ValueError, match='child.sfzh:1: expected an SFZ header or opcode'
    ):
        read(path, resolve_includes=True, preprocessor_response='sfizz_inline')


def test_inline_directive_fragments_keep_their_authored_positions(
    tmp_path: Path,
) -> None:
    root_line = (
        '<region> key=$KEY unknown_prefix=1 #define $KEY 61 #include "child.sfzh"'
        '#include "last.sfzh" <region> key=$LAST unknown_suffix=1'
    )
    child_line = (
        '<region> key=$KEY unknown_child=1 #include "nested.sfzh" '
        '<region> key=$RETURN unknown_return=1'
    )
    nested_line = '#define $RETURN 63 <region> key=62 unknown_nested=1'
    path = tmp_path / 'instrument.sfz'
    path.write_text(f'<global> sample=a#define.wav\n#define $KEY 60\n{root_line}\n')
    (tmp_path / 'child.sfzh').write_text(child_line + '\n')
    (tmp_path / 'nested.sfzh').write_text(nested_line + '\n')
    (tmp_path / 'last.sfzh').write_text('#define $LAST 64\n')
    _write_wav(tmp_path / 'a#define.wav')

    result = read(path, resolve_includes=True, preprocessor_response='sfizz_inline')
    assert result.instrument is not None
    assert [s.mapping.lowest_key for s in result.instrument.body.slots] == list(
        range(60, 65)
    )
    origins = [
        ('instrument.sfz', 3, root_line, 'unknown_prefix'),
        ('child.sfzh', 1, child_line, 'unknown_child'),
        ('nested.sfzh', 1, nested_line, 'unknown_nested'),
        ('child.sfzh', 1, child_line, 'unknown_return'),
        ('instrument.sfz', 3, root_line, 'unknown_suffix'),
    ]
    assert [
        (i.location.file, i.location.line, i.location.column, i.location.opcode)
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    ] == [(f, n, s.index(o) + 1, o) for f, n, s, o in origins]


def test_unresolved_inline_include_points_to_its_hash(tmp_path: Path) -> None:
    line = '<region> sample=a.wav #include "missing.sfzh" key=61'
    path = tmp_path / 'instrument.sfz'
    path.write_text(line + '\n')
    _write_wav(tmp_path / 'a.wav')

    result = read(path, preprocessor_response='sfizz_inline')
    assert result.instrument is not None
    assert result.instrument.body.slots[0].mapping.lowest_key == 61
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == '#include'
    assert (issue.location.line, issue.location.column) == (1, line.index('#') + 1)


@pytest.mark.parametrize(
    'name', ['F#2p.wav', '#include.wav', 'Hit #2.wav', 'a#define.wav']
)
def test_sample_filename_with_literal_hash_round_trips(
    tmp_path: Path, name: str
) -> None:
    original = tmp_path / 'original.sfz'
    original.write_text(f'<region> sample={name}\n')
    _write_wav(tmp_path / name)

    result = read(original)
    assert result.complete and result.instrument is not None
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert f'sample={name}\n' in exported.contents

    output = tmp_path / 'exported.sfz'
    output.write_text(exported.contents)
    restored = read(output, preprocessor_response='sfizz_inline')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.assets == result.instrument.assets


def test_include_budget_counts_empty_leaves_and_repeated_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from safaz import parser

    monkeypatch.setattr(parser, 'MAX_INCLUDE_VISITS', 2)
    files = {'branch': '#include "leaf"\n#include "leaf"', 'leaf': ''}
    with pytest.raises(ValueError, match='branch:2: SFZ include visit'):
        parser.parse('#include "branch"', include_loader=files.__getitem__)
    monkeypatch.setattr(parser, 'MAX_EXPANSION_CHARACTERS', 20)
    files['leaf'] = '<region> sample=a'
    with pytest.raises(ValueError, match='root:2: SFZ expansion'):
        parser.parse(
            '#include "leaf"\n#include "leaf"',
            source_name='root',
            include_loader=files.__getitem__,
        )


def test_macro_budget_is_shared_by_regions_and_reset_for_each_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from safaz import parser

    monkeypatch.setattr(parser, 'MAX_SUBSTITUTIONS', 3)
    text = '#define $a x\n#define $b $a$a\n<region> sample=$b'
    with pytest.raises(ValueError, match='substitution limit exceeded on line 4'):
        parser.parse(text + '\n<region> sample=$a')
    assert parser.sample_paths(parser.parse(text)) == ['xx']
    chain = ''.join(f'#define $a{i} $a{i + 1}\n' for i in range(65))
    monkeypatch.setattr(parser, 'MAX_SUBSTITUTIONS', 100)
    with pytest.raises(ValueError, match='depth exceeds 64'):
        parser.parse(chain + '<region> sample=$a0')


@pytest.mark.parametrize('extra', ['', '<region> sample=a.wav'])
def test_package_rejects_unresolved_includes(tmp_path: Path, extra: str) -> None:
    from safaz.reader import package

    source = tmp_path / 'main.sfz'
    source.write_text(f'#include "layers.sfzh"\n{extra}')
    destination = tmp_path / 'packed'
    with pytest.raises(ValueError, match='main.sfz:1: .*resolve_includes=True'):
        package(source, destination)
    assert not destination.exists()


@pytest.mark.parametrize('name', ['Hit #include.wav', 'Hit #define.wav'])
def test_export_rejects_hash_that_would_begin_an_inline_directive(
    tmp_path: Path, name: str
) -> None:
    source = tmp_path / 'instrument.sfz'
    source.write_text(f'<region> sample={name}\n')
    _write_wav(tmp_path / name)
    result = read(source)
    assert result.complete and result.instrument is not None

    exported = exporter.write(result.instrument)

    assert not exported.complete
    assert f'sample={name}\n' not in exported.contents
    (issue,) = (
        i for i in exported.unimplemented if 'unsafe in portable SFZ' in i.reason
    )
    assert issue.value == f'"{name}"'


@pytest.mark.parametrize(
    ('response', 'location'), [('line', 'exact.wav'), ('sfizz_inline', 'prefix1.wav')]
)
def test_macro_prefix_resolution_uses_the_selected_profile(
    tmp_path: Path, response: PreprocessorResponse, location: str
) -> None:
    instrument = tmp_path / 'instrument.sfz'
    instrument.write_text(
        '#define $S prefix\n#define $S1 exact\n<region> sample=$S1.wav\n'
    )
    _write_wav(tmp_path / location)
    compiled = read(instrument, preprocessor_response=response)
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented


def test_inline_macro_prefix_reports_recursive_expansion(tmp_path: Path) -> None:
    instrument = tmp_path / 'instrument.sfz'
    instrument.write_text('#define $S $S$S\n<region> sample=$S1.wav\n')
    with pytest.raises(ValueError, match=r'Recursive SFZ variable \$S on line 2'):
        read(instrument, preprocessor_response='sfizz_inline')


@pytest.mark.parametrize('response', ['line', 'sfizz_inline'])
def test_package_preserves_include_bytes_and_sample_closure(
    tmp_path: Path, response: PreprocessorResponse
) -> None:
    from reccy.runtime.asset_sets import verify_package

    from safaz.reader import package

    source = tmp_path / 'instrument.sfz'
    suffix = ' <region> sample=samples/two.wav' if response == 'sfizz_inline' else ''
    source.write_text(f'#include "parts/region.sfzh"{suffix}\n')
    (tmp_path / 'parts').mkdir()
    include = tmp_path / 'parts/region.sfzh'
    include.write_bytes(b'\xef\xbb\xbf<region> sample=samples/one.wav\r\n')
    _write_wav(tmp_path / 'samples/one.wav')
    if suffix:
        _write_wav(tmp_path / 'samples/two.wav')
    destination = tmp_path / 'export'
    manifest = package(
        source, destination, resolve_includes=True, preprocessor_response=response
    )
    verify_package(destination, manifest)
    expected = {
        'instrument.sfz',
        'parts/region.sfzh',
        'samples/one.wav',
    }
    if suffix:
        expected.add('samples/two.wav')
    assert set(manifest.files) == expected
    assert (destination / 'parts/region.sfzh').read_bytes() == include.read_bytes()
    assert read(
        destination / source.name,
        resolve_includes=True,
        preprocessor_response=response,
    ).complete


@pytest.mark.parametrize(
    ('reference', 'message'),
    [
        ('missing.sfzh', 'cannot read SFZ include'),
        ('../outside.sfzh', 'invalid SFZ include path'),
        ('instrument.sfz', 'SFZ include cycle'),
    ],
)
def test_read_include_errors_identify_the_directive_file_and_line(
    tmp_path: Path, reference: str, message: str
) -> None:
    source = tmp_path / 'instrument.sfz'
    source.write_text(f'// Heading\n#include "{reference}"\n')
    with pytest.raises(ValueError, match=f'instrument.sfz:2: {message}'):
        read(source, resolve_includes=True)


def test_pure_include_inventory_reuses_file_under_current_macro_state() -> None:
    from safaz.parser import parse, sample_paths

    source = parse(
        '#define $SAMPLE first.wav\n/* comment\n*/ #include "region.sfzh"\n'
        '#define $SAMPLE second.wav\n# include "region.sfzh"\n',
        include_loader={'region.sfzh': '<region> sample=$SAMPLE'}.__getitem__,
    )
    assert not source.unimplemented
    assert sample_paths(source) == ['first.wav', 'second.wav']


def test_include_cannot_escape_through_symlink(tmp_path: Path) -> None:
    instrument_dir = tmp_path / 'instrument'
    instrument_dir.mkdir()
    outside = tmp_path / 'outside.sfzh'
    outside.write_text('<region> sample=a.wav')
    try:
        (instrument_dir / 'linked.sfzh').symlink_to(outside)
    except OSError as error:
        if getattr(error, 'winerror', None) != 1314:
            raise
        pytest.skip('Windows requires Developer Mode or symlink privileges')
    source = instrument_dir / 'source.sfz'
    source.write_text('#include "linked.sfzh"')
    with pytest.raises(
        ValueError, match='source.sfz:1: SFZ include escapes the instrument directory'
    ):
        read(source, resolve_includes=True)
