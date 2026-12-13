import wave
from pathlib import Path
from typing import Literal

import pytest
from ufor.events import Release, Trigger
from ufor.instrument_trace import VoiceRetirement
from ufor.interface import ScoreReference
from ufor.samples import source
from ufor.samples.instrument import (
    GeneratedSampleSlot,
    SampleInstrumentScore,
    SampleSlot,
)
from ufor.samples.source import (
    BandLimitedSource,
    NoiseSource,
    OscillatorPairSource,
    SilenceSource,
    SineSource,
    UnisonSource,
)
from ufor.samples.trace import VoiceStart, prepare

from safaz.exporter import write
from safaz.generated import GeneratedSourceResponse
from safaz.model import InstrumentLocation, SfzLocation, SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('mixed', [False, True], ids=['generated-only', 'mixed'])
@pytest.mark.parametrize('profile', ['sfizz_fixed_phase', 'portable_band_limited'])
def test_generated_sources_round_trip_note_release_and_silent_choke(
    tmp_path: Path, mixed: bool, profile: GeneratedSourceResponse
) -> None:
    sfz = tmp_path / 'generated.sfz'
    file_region = ''
    if mixed:
        with wave.open(str(tmp_path / 'file.wav'), 'wb') as audio:
            audio.setparams((1, 2, 48000, 48000, 'NONE', 'not compressed'))
            audio.writeframes(bytes(2 * 48000))
        file_region = '<region> sample=file.wav key=60\n'
    sfz.write_text(
        '<global> amp_veltrack=0 ampeg_release=0.02\n'
        '<region> sample=*sine lokey=69 hikey=81 pitch_keycenter=69 '
        'oscillator_phase=0 pan=-100 delay=0.01 off_by=7 off_mode=normal\n'
        '<region> sample=*silence key=61 group=7\n'
        '<region> sample=*sine lokey=50 hikey=50 pitch_keycenter=69 pitch_keytrack=0\n'
        + file_region
    )
    imported = read(sfz, generated_source_response=profile)
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    document = imported.instrument
    assert len(document.assets) == len(document.body.slices) == int(mixed)
    tone, silence, fixed, *file_slots = document.body.slots
    assert [s.name for s in file_slots] == (['region-4'] if mixed else [])
    assert all(isinstance(s, SampleSlot) for s in file_slots)
    assert isinstance(tone, GeneratedSampleSlot)
    assert isinstance(silence, GeneratedSampleSlot)
    assert isinstance(fixed, GeneratedSampleSlot)
    assert tone.source == fixed.source == SineSource(phase_cycles=0.5)
    assert silence.source == SilenceSource()
    assert tone.mapping.reference_pitch_hz == fixed.mapping.reference_pitch_hz == 440
    assert tone.mapping.pitch_tracking and not fixed.mapping.pitch_tracking
    assert tone.processing.pan == -1
    expected_lifecycle = _generated_lifecycle(document)
    assert expected_lifecycle == (
        ['sine', 'silence', 'sine'],
        [(512, 'voice-0', 'choke'), (1024, 'voice-2', 'logical_release')],
    )

    assert not write(document).complete
    exported = write(document, generated_source_response=profile)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('sample=*sine') == 2
    assert exported.contents.count('oscillator_phase=0') == 2
    assert 'sample=*silence' in exported.contents
    assert 'pitch_keytrack=0' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response=profile)
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert _generated_lifecycle(restored.instrument) == expected_lifecycle
    restored_slots = restored.instrument.body.slots
    assert [s.mapping for s in restored_slots[:3]] == [
        s.mapping for s in (tone, silence, fixed)
    ]
    assert restored_slots[0].playback == tone.playback
    assert (
        len(restored.instrument.assets)
        == len(restored.instrument.body.slices)
        == int(mixed)
    )


@pytest.mark.parametrize(
    ('option', 'opcode'),
    [
        ('offset=5', 'offset'),
        ('offset_oncc1=5', 'offset_oncc1'),
        ('end=20', 'end'),
        ('end_cc1=-5', 'end_cc1'),
        ('count=2', 'count'),
        ('loop_mode=loop_sustain', 'loop_mode'),
        ('loop_start=1', 'loop_start'),
        ('trigger=release', 'trigger'),
        ('oscillator_phase=-1', 'oscillator_phase'),
        ('oscillator_phase=1.25', 'oscillator_phase'),
    ],
)
def test_generated_source_rejects_incompatible_region_opcodes(
    tmp_path: Path, option: str, opcode: str
) -> None:
    sfz = tmp_path / 'unsupported.sfz'
    sfz.write_text(f'<region> sample=*sine key=69 {option}\n')
    result = read(
        sfz,
        generated_source_response='sfizz_fixed_phase',
        sample_window_response='portable_onset',
    )
    assert result.instrument is None
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == opcode
    assert issue.location.column == 30


@pytest.mark.parametrize(
    ('authored', 'portable', 'canonical'),
    [
        (0, 0.5, '0'),
        (0.125, 0.625, '0.125'),
        (0.25, 0.75, '0.25'),
        (0.5, 0.0, '0.5'),
        (1, 0.5, '0'),
    ],
)
def test_fixed_sine_phase_round_trips(
    tmp_path: Path, authored: float, portable: float, canonical: str
) -> None:
    sfz = tmp_path / 'phase.sfz'
    sfz.write_text(f'<region> sample=*sine key=69 oscillator_phase={authored}\n')
    imported = read(sfz, generated_source_response='sfizz_fixed_phase')
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    (slot,) = imported.instrument.body.slots
    assert isinstance(slot, GeneratedSampleSlot)
    assert slot.source == SineSource(phase_cycles=portable)
    exported = write(imported.instrument, generated_source_response='sfizz_fixed_phase')
    assert exported.complete, exported.unimplemented
    assert f'oscillator_phase={canonical}\n' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response='sfizz_fixed_phase')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots == [slot]


def test_generated_export_diagnoses_inexact_native_sine_phase(tmp_path: Path) -> None:
    sfz = tmp_path / 'phase.sfz'
    sfz.write_text('<region> sample=*sine key=69\n')
    imported = read(sfz, generated_source_response='sfizz_fixed_phase')
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    document = imported.instrument
    (slot,) = document.body.slots
    assert isinstance(slot, GeneratedSampleSlot)
    changed = slot.model_copy(
        update={'source': slot.source.model_copy(update={'phase_cycles': 0.1})}
    )
    document = document.model_copy(
        update={'body': document.body.model_copy(update={'slots': [changed]})}
    )
    result = write(document, generated_source_response='sfizz_fixed_phase')
    assert any(
        isinstance(i.location, InstrumentLocation)
        and i.location.path == 'body.slots[0].source.phase_cycles'
        for i in result.unimplemented
    )
    assert 'sample=*sine' not in result.contents


def test_generated_export_reports_unrepresentable_wavetable(tmp_path: Path) -> None:
    if (wavetable_source := getattr(source, 'WavetableSource', None)) is None:
        pytest.skip('Wavetable sources require uFor 0.4.0')

    with wave.open(str(tmp_path / 'cycle.wav'), 'wb') as audio:
        audio.setparams((1, 2, 48000, 48000, 'NONE', 'not compressed'))
        audio.writeframes(bytes(2 * 48000))
    sfz = tmp_path / 'wavetable.sfz'
    sfz.write_text('<region> sample=*sine key=69\n<region> sample=cycle.wav key=70\n')
    profile = 'portable_band_limited'
    imported = read(sfz, generated_source_response=profile)
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    document = imported.instrument
    tone, sample = document.body.slots
    assert isinstance(tone, GeneratedSampleSlot)
    assert isinstance(sample, SampleSlot)
    wavetable = tone.model_copy(
        update={'source': wavetable_source(cycles=[sample.slice])}
    )
    candidate = document.model_copy(
        update={'body': document.body.model_copy(update={'slots': [wavetable, sample]})}
    )
    result = write(candidate, generated_source_response=profile)

    assert not result.complete
    (issue,) = result.unimplemented
    assert issue.location == InstrumentLocation(path='body.slots[0].source')
    assert issue.reason == "Generated source 'wavetable' has no SFZ representation"
    assert 'sample=cycle.wav' in result.contents
    assert 'sample=*silence' not in result.contents


@pytest.mark.parametrize(
    ('authored', 'waveform'),
    [
        ('tri', 'triangle'),
        ('triangle', 'triangle'),
        ('square', 'square'),
        ('saw', 'saw'),
    ],
)
@pytest.mark.parametrize('authored_phase', [0, 0.125, 0.375, 1])
def test_band_limited_sources_round_trip_with_canonical_waveform_and_pitch(
    tmp_path: Path,
    authored: str,
    waveform: Literal['triangle', 'square', 'saw'],
    authored_phase: float,
) -> None:
    sfz = tmp_path / 'wave.sfz'
    sfz.write_text(
        f'<region> sample=*{authored} key=69 pitch_keytrack=0 '
        f'oscillator_phase={authored_phase} amp_veltrack=0\n'
    )
    profile = 'portable_band_limited'
    result = read(sfz, generated_source_response=profile)
    assert result.complete and result.instrument is not None, result.unimplemented
    document = result.instrument
    assert not document.assets and not document.body.slices
    (slot,) = document.body.slots
    assert isinstance(slot, GeneratedSampleSlot)
    assert slot.source == BandLimitedSource(
        waveform=waveform, phase_cycles=authored_phase % 1
    )
    assert not slot.mapping.pitch_tracking
    assert slot.mapping.reference_pitch_hz == 440
    exported = write(document, generated_source_response=profile)
    assert exported.complete, exported.unimplemented
    assert f'sample=*{waveform}\n' in exported.contents
    assert f'oscillator_phase={authored_phase % 1:g}\n' in exported.contents
    assert 'pitch_keycenter=69\n' in exported.contents
    assert 'pitch_keytrack=0\n' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response=profile)
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots == [slot]


@pytest.mark.parametrize('profile', ['diagnose', 'sfizz_fixed_phase'])
def test_band_limited_source_requires_portable_profile_for_import_and_export(
    tmp_path: Path, profile: GeneratedSourceResponse
) -> None:
    sfz = tmp_path / 'wave.sfz'
    sfz.write_text('<region> sample=*saw key=69\n')
    disabled = read(sfz, generated_source_response=profile)
    assert disabled.instrument is None
    (issue,) = disabled.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert (issue.location.header, issue.location.opcode) == ('region', 'sample')
    assert (issue.location.line, issue.location.column) == (1, 10)
    assert 'portable_band_limited' in issue.reason
    enabled = read(sfz, generated_source_response='portable_band_limited')
    assert enabled.instrument is not None
    omitted = write(enabled.instrument, generated_source_response=profile)
    assert 'sample=*saw' not in omitted.contents
    assert any(
        isinstance(i.location, InstrumentLocation)
        and i.location.path == 'body.slots[0].source'
        and 'portable_band_limited' in i.reason
        for i in omitted.unimplemented
    )


@pytest.mark.parametrize(
    ('opcode', 'value'),
    [
        ('oscillator_phase', '1.25'),
        ('oscillator_quality', '1'),
        ('loop_end', '1'),
    ],
)
def test_band_limited_source_diagnoses_unsupported_controls_at_their_location(
    tmp_path: Path, opcode: str, value: str
) -> None:
    sfz = tmp_path / 'wave.sfz'
    sfz.write_text(f'<region> sample=*square {opcode}={value}\n')
    result = read(sfz, generated_source_response='portable_band_limited')
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert (issue.location.opcode, issue.location.line, issue.location.column) == (
        opcode,
        1,
        25,
    )


@pytest.mark.parametrize(
    ('sample', 'distribution', 'peak'),
    [('noise', 'uniform', 1.0), ('gnoise', 'sum_of_four_uniforms', 0.8660254037844386)],
)
@pytest.mark.parametrize('oscillators', [None, 2, 3, 9])
def test_noise_generators_round_trip_without_file_assets(
    tmp_path: Path,
    sample: str,
    distribution: Literal['uniform', 'sum_of_four_uniforms'],
    peak: float,
    oscillators: int | None,
) -> None:
    sfz = tmp_path / 'noise.sfz'
    multi = f' oscillator_multi={oscillators}' if oscillators is not None else ''
    sfz.write_text(f'<region> sample=*{sample} key=69 pitch_keytrack=0{multi}\n')
    disabled = read(sfz, generated_source_response='portable_band_limited')
    (issue,) = disabled.unimplemented
    assert isinstance(issue.location, SfzLocation) and issue.location.opcode == 'sample'
    assert 'portable_noise' in issue.reason
    result = read(sfz, generated_source_response='portable_noise')
    assert result.complete and result.instrument is not None, result.unimplemented
    document = result.instrument
    assert not document.assets and not document.body.slices
    (slot,) = document.body.slots
    assert isinstance(slot, GeneratedSampleSlot)
    stereo = oscillators is not None and oscillators >= 3
    assert slot.source == NoiseSource(
        distribution=distribution, peak=peak, stereo=stereo
    )
    assert list(dict.fromkeys(r.input for r in slot.channels)) == (
        ['left', 'right'] if stereo else ['mono']
    )
    assert slot.mapping.reference_pitch_hz is None
    exported = write(document, generated_source_response='portable_noise')
    assert exported.complete and f'sample=*{sample}\n' in exported.contents
    assert ('oscillator_multi=3\n' in exported.contents) == stereo
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response='portable_noise')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots == [slot]


def test_fixed_phase_profile_diagnoses_two_operator_modulation(tmp_path: Path) -> None:
    sfz = tmp_path / 'unison.sfz'
    sfz.write_text('<region> sample=*sine key=69 oscillator_multi=2\n')
    result = read(sfz, generated_source_response='sfizz_fixed_phase')
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'oscillator_multi'
    assert issue.location.line == 1


def test_fm_triangle_round_trips_stereo_and_seeded_phase(tmp_path: Path) -> None:
    sfz = tmp_path / 'fm.sfz'
    sfz.write_text(
        '<region> sample=*tri key=69 oscillator_mode=1 oscillator_multi=5 '
        'oscillator_detune=200 oscillator_mod_depth=125 oscillator_phase=-1\n'
    )
    result = read(sfz, generated_source_response='portable_band_limited')
    assert result.complete and result.instrument is not None, result.unimplemented
    (slot,) = result.instrument.body.slots
    assert isinstance(slot, GeneratedSampleSlot) and slot.random_phase
    assert isinstance(slot.source, OscillatorPairSource)
    assert slot.source.mode == 'frequency' and slot.source.stereo
    assert slot.source.modulator_detune_cents == 200 and slot.source.depth == 1.25
    exported = write(
        result.instrument, generated_source_response='portable_band_limited'
    )
    assert exported.complete, exported.unimplemented
    assert 'oscillator_mode=2\n' in exported.contents
    assert 'oscillator_multi=3\n' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response='portable_band_limited')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots == [slot]


@pytest.mark.parametrize(
    ('count', 'reason'),
    [(1, 'portable periodic unison or oscillator pair'), (3, 'pitch_cc_response')],
)
def test_oscillator_detune_cc_requires_a_compatible_source_and_pitch_profile(
    tmp_path: Path, count: int, reason: str
) -> None:
    sfz = tmp_path / 'detune-cc.sfz'
    sfz.write_text(
        f'<region> sample=*sine key=69 oscillator_multi={count} '
        'oscillator_detune_oncc1=240\n'
    )
    result = read(sfz, generated_source_response='portable_band_limited')
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'oscillator_detune_oncc1'
    assert reason in issue.reason


@pytest.mark.parametrize('response', ['portable_ramp', 'sfizz_callback'])
def test_oscillator_pair_controller_routes_round_trip(
    tmp_path: Path, response: Literal['portable_ramp', 'sfizz_callback']
) -> None:
    sfz = tmp_path / 'pair.sfz'
    sfz.write_text(
        '<region> sample=*sine key=69 oscillator_multi=2 oscillator_mod_depth=60 '
        'oscillator_detune_oncc3=1200 oscillator_mod_depth_oncc1=50 '
        'oscillator_mod_depth_oncc2=0 oscillator_mod_depth_curvecc2=1\n'
    )
    opts = {
        'generated_source_response': 'portable_band_limited',
        'pitch_cc_response': response,
        'amplitude_cc_response': response,
        'midi_binding': SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    }
    original = read(sfz, **opts)
    assert original.complete and original.instrument is not None, original.unimplemented
    (slot,) = original.instrument.body.slots
    assert [
        (r.target.name, r.target.parameter, r.operation.value)
        for r in slot.modulation.routes
        if r.source.startswith('oscillator_')
    ] == [
        ('oscillator-pair', 'detune_cents', 'add'),
        ('oscillator-pair', 'depth_scale', 'multiply'),
        ('oscillator-pair', 'depth_scale', 'multiply'),
    ]
    exported = write(
        original.instrument,
        generated_source_response='portable_band_limited',
        midi_binding=original.binding,
    )
    assert exported.complete, exported.unimplemented
    assert 'oscillator_mod_depth_oncc2=0\n' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, **opts)
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots == [slot]


@pytest.mark.parametrize('sample', ['sine', 'tri', 'square', 'saw'])
def test_random_oscillator_phase_round_trips_as_one_seeded_draw(
    tmp_path: Path, sample: str
) -> None:
    sfz = tmp_path / 'random-phase.sfz'
    sfz.write_text(f'<region> sample=*{sample} key=69 oscillator_phase=-2\n')
    result = read(sfz, generated_source_response='portable_band_limited')
    assert result.complete and result.instrument is not None, result.unimplemented
    score = result.instrument
    (slot,) = score.body.slots
    assert isinstance(slot, GeneratedSampleSlot) and slot.random_phase
    assert isinstance(slot.source, (BandLimitedSource, SineSource))
    assert slot.source.phase_cycles == 0
    events = [Trigger(tick=0, ordinal=0, part='main', trigger_id='note', key=69)]
    starts = [
        next(
            a
            for a in prepare(score.body, events, seed=i).actions
            if isinstance(a, VoiceStart)
        )
        for i in (0, 1)
    ]
    assert starts[0].oscillator_phase_cycles is not None
    assert starts[0].oscillator_phase_cycles != starts[1].oscillator_phase_cycles
    exported = write(score, generated_source_response='portable_band_limited')
    assert exported.complete and 'oscillator_phase=-1\n' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response='portable_band_limited')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots == [slot]


def test_nine_oscillator_triangle_unison_round_trips_seeded_phase(
    tmp_path: Path,
) -> None:
    sfz = tmp_path / 'unison.sfz'
    sfz.write_text(
        '<region> sample=*tri key=69 oscillator_multi=9 oscillator_detune=-80 '
        'oscillator_phase=-1 oscillator_mode=0\n'
    )
    result = read(sfz, generated_source_response='portable_band_limited')
    assert result.complete and result.instrument is not None, result.unimplemented
    (slot,) = result.instrument.body.slots
    assert isinstance(slot, GeneratedSampleSlot) and slot.random_phase
    assert isinstance(slot.source, UnisonSource)
    assert slot.source.phase_cycles == 0
    assert [v.detune_cents for v in slot.source.voices] == [
        0,
        80,
        -80,
        20,
        -20,
        40,
        -40,
        60,
        -60,
    ]
    assert [(v.left_gain, v.right_gain) for v in slot.source.voices] == [
        (i / 8, (8 - i) / 8) for i in range(9)
    ]
    exported = write(
        result.instrument, generated_source_response='portable_band_limited'
    )
    assert exported.complete, exported.unimplemented
    assert 'sample=*triangle\n' in exported.contents
    assert 'oscillator_phase=-1\n' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response='portable_band_limited')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots == [slot]


def _generated_lifecycle(
    document: SampleInstrumentScore,
) -> tuple[list[str], list[tuple[int, str, str]]]:
    trace = prepare(
        document.body,
        [
            Trigger(
                tick=0, ordinal=0, part='main', trigger_id='first', key=69, pitch_hz=440
            ),
            Trigger(tick=512, ordinal=1, part='main', trigger_id='choke', key=61),
            Trigger(
                tick=768,
                ordinal=2,
                part='main',
                trigger_id='second',
                key=81,
                pitch_hz=880,
            ),
            Release(tick=1024, ordinal=3, part='main', trigger_id='second'),
        ],
        seed=0,
    )
    return (
        [
            a.source.kind
            for a in trace.actions
            if isinstance(a, VoiceStart) and a.source
        ],
        [
            (a.tick, a.voice_id, a.cause)
            for a in trace.actions
            if isinstance(a, VoiceRetirement)
        ],
    )
