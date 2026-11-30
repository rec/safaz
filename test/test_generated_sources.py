import wave
from pathlib import Path

import pytest
from ufor.events import Release, Trigger
from ufor.instrument_trace import VoiceRetirement
from ufor.samples.instrument import (
    GeneratedSampleSlot,
    SampleInstrumentScore,
    SampleSlot,
)
from ufor.samples.source import SilenceSource, SineSource
from ufor.samples.trace import VoiceStart, prepare

from safaz.exporter import write
from safaz.model import InstrumentLocation, SfzLocation
from safaz.reader import read


@pytest.mark.parametrize('mixed', [False, True], ids=['generated-only', 'mixed'])
def test_generated_sources_round_trip_note_release_and_silent_choke(
    tmp_path: Path, mixed: bool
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
    imported = read(sfz, generated_source_response='sfizz_fixed_phase')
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
    exported = write(document, generated_source_response='sfizz_fixed_phase')
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('sample=*sine') == 2
    assert exported.contents.count('oscillator_phase=0') == 2
    assert 'sample=*silence' in exported.contents
    assert 'pitch_keytrack=0' in exported.contents
    sfz.write_text(exported.contents)
    restored = read(sfz, generated_source_response='sfizz_fixed_phase')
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
        ('oscillator_phase=0.25', 'oscillator_phase'),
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


def test_generated_export_diagnoses_unqualified_native_phase(tmp_path: Path) -> None:
    sfz = tmp_path / 'phase.sfz'
    sfz.write_text('<region> sample=*sine key=69\n')
    imported = read(sfz, generated_source_response='sfizz_fixed_phase')
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    document = imported.instrument
    (slot,) = document.body.slots
    assert isinstance(slot, GeneratedSampleSlot)
    changed = slot.model_copy(update={'source': SineSource(phase_cycles=0.25)})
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
