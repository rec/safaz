from fractions import Fraction

import pytest
from ufor.control import TempoMap
from ufor.events import Trigger
from ufor.samples.instrument import SampleSlot
from ufor.samples.metadata import AudioMetadata
from ufor.samples.onset import OnsetGrid
from ufor.samples.trace import VoiceStart, prepare
from ufor.time import Rate, Timebase

from safaz.compiler import compile_instrument
from safaz.exporter import write
from safaz.model import SfzCompileResult, SfzLocation
from safaz.parser import parse
from safaz.release import SampleSyncResponse


def test_sample_sync_round_trips_the_exact_grid_and_uses_the_host_clock() -> None:
    compiled = _compile(
        '<global> sync_beats=2 sync_offset=0.5\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 loop_mode=no_loop '
        'sync_beats=1.25'
    )
    assert compiled.complete and compiled.instrument, compiled.unimplemented
    document = compiled.instrument
    (slot,) = document.body.slots
    assert isinstance(slot, SampleSlot)
    assert slot.onset_grid == OnsetGrid(
        period_beats=Fraction(5, 4), offset_beats=Fraction(1, 2)
    )
    imported = prepare(
        document.body,
        [Trigger(tick=12001, ordinal=0, part='main', trigger_id='note', key=60)],
        seed=0,
        tempo_map=TempoMap.model_validate(
            {'points': [{'at_seconds': 0, 'beat': 0, 'bpm': 120}]}
        ),
        sample_rate=48000,
    )
    (start,) = (a for a in imported.actions if isinstance(a, VoiceStart))
    assert start.tick == 42000

    assert not write(document).complete
    exported = write(document, sample_sync_response='portable_grid')
    assert exported.complete, exported.unimplemented
    assert 'sync_beats=1.25\n' in exported.contents
    assert 'sync_offset=0.5\n' in exported.contents
    restored = _compile(exported.contents)
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == document.body

    changed = slot.model_copy(
        update={'onset_grid': OnsetGrid(period_beats=Fraction(1, 3))}
    )
    native = document.model_copy(
        update={'body': document.body.model_copy(update={'slots': [changed]})}
    )
    (issue,) = write(native, sample_sync_response='portable_grid').unimplemented
    assert 'exact decimal beats' in issue.reason


@pytest.mark.parametrize(
    ('contents', 'profile', 'opcode', 'reason'),
    [
        ('sync_beats=4', 'diagnose', 'sync_beats', 'portable_grid'),
        ('sync_offset=1', 'portable_grid', 'sync_offset', 'positive sync_beats'),
        (
            'sync_beats=0 sync_offset=1',
            'portable_grid',
            'sync_offset',
            'positive sync_beats',
        ),
        ('sync_beats=33', 'portable_grid', 'sync_beats', 'exact decimal'),
        ('sync_beats=1e-100000', 'portable_grid', 'sync_beats', 'exact decimal'),
        (
            'sync_beats=1 sync_offset=-1',
            'portable_grid',
            'sync_offset',
            'exact decimal',
        ),
        (
            'sync_beats=1 delay=0.1',
            'portable_grid',
            'sync_beats',
            'zero fixed and randomized',
        ),
        (
            'sync_beats=1 delay_random=0.1',
            'portable_grid',
            'sync_beats',
            'zero fixed and randomized',
        ),
        (
            'sync_beats=1 trigger=release',
            'portable_grid',
            'sync_beats',
            'ordinary note-on',
        ),
    ],
)
def test_sample_sync_diagnoses_the_authored_opcode(
    contents: str, profile: SampleSyncResponse, opcode: str, reason: str
) -> None:
    compiled = _compile(
        f'<region> sample=a.wav loop_mode=no_loop {contents}', profile=profile
    )
    issue = next(
        i
        for i in compiled.unimplemented
        if isinstance(i.location, SfzLocation) and i.location.opcode == opcode
    )
    assert reason in issue.reason
    assert compiled.instrument
    (slot,) = compiled.instrument.body.slots
    assert isinstance(slot, SampleSlot)
    assert slot.onset_grid is None


def test_zero_sample_sync_leaves_the_slot_unquantized() -> None:
    compiled = _compile('<region> sample=a.wav loop_mode=no_loop sync_beats=0')
    assert compiled.complete and compiled.instrument, compiled.unimplemented
    (slot,) = compiled.instrument.body.slots
    assert 'onset_grid' not in slot.model_dump()


def test_sample_sync_diagnoses_a_generated_source() -> None:
    compiled = _compile('<region> sample=*silence sync_beats=1')
    assert compiled.instrument
    (issue,) = compiled.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'sync_beats'
    assert 'file-backed ordinary note-on' in issue.reason


def _compile(
    text: str, *, profile: SampleSyncResponse = 'portable_grid'
) -> SfzCompileResult:
    return compile_instrument(
        parse(text),
        name='sample-sync',
        title='Sample sync',
        assets={
            'a.wav': AudioMetadata(
                sample_rate=48000,
                frames=48000,
                channels=1,
                encoding='WAV/PCM_16',
                byte_length=96044,
                sha256='0' * 64,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=['left', 'right'],
        sample_sync_response=profile,
        generated_source_response='sfizz_fixed_phase',
    )
