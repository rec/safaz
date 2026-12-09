from typing import Literal

import pytest
from ufor.events import ControlChange, Trigger
from ufor.interface import ScoreReference
from ufor.samples.loop_points import CallbackLoopControls
from ufor.samples.metadata import AudioMetadata
from ufor.samples.trace import VoiceStart, prepare
from ufor.samples.window import SourceWindow, SourceWindowControls
from ufor.time import Rate, Timebase

from safaz.compiler import compile_instrument
from safaz.exporter import write
from safaz.model import SfzCompileResult, SfzLocation, SfzMidiBindingRequest
from safaz.parser import parse
from safaz.release import LoopPointResponse, SampleWindowResponse


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_source_window_round_trips_and_captures_each_note(
    direction: Literal['forward', 'reverse'],
) -> None:
    result = _compile(
        '<control> set_cc21=64\n'
        '<region> sample=a.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        f'direction={direction} loop_mode=no_loop offset=1024 end=4096 '
        'offset_cc21=10 offset_oncc21=-15 offset_cc21=129 end_cc22=-513',
        reverse='sfizz_stream',
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    assert result.binding is not None
    document = result.instrument
    body = document.body
    (slot,) = body.slots
    assert slot.source_window == SourceWindowControls(
        offset_frames=1024, offset_depths={'cc-21': 129}, end_depths={'cc-22': -513}
    )
    assert 'empty_policy' not in slot.source_window.model_dump()
    (sample,) = body.slices
    assert (sample.start_frame, sample.end_frame) == (
        (0, 4097) if direction == 'forward' else (43903, 48000)
    )
    actions = prepare(
        body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='first', key=60),
            ControlChange(
                tick=1, ordinal=0, part='main', scope='part', control='cc-22', value=1
            ),
            ControlChange(
                tick=1, ordinal=1, part='main', scope='part', control='cc-21', value=0
            ),
            Trigger(tick=2, ordinal=0, part='main', trigger_id='second', key=60),
        ],
        seed=0,
    ).actions
    expected = [(1089, 4097), (1024, 3584)]
    if direction == 'reverse':
        expected = [(48000 - end, 48000 - start) for start, end in expected]
    assert [a.window for a in actions if isinstance(a, VoiceStart)] == [
        SourceWindow(start_frame=start, end_frame=end) for start, end in expected
    ]

    exported = write(
        document,
        midi_binding=result.binding,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
    )
    assert exported.complete, exported.unimplemented
    assert 'offset=1024\n' in exported.contents
    assert 'offset_oncc21=129\n' in exported.contents
    assert 'end_oncc22=-513\n' in exported.contents
    restored = _compile(exported.contents, reverse='sfizz_stream')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slices == body.slices
    assert restored.instrument.body.slots[0].source_window == slot.source_window
    assert restored.binding == result.binding
    assert not write(document, sample_window_response='portable_onset').complete


@pytest.mark.parametrize(
    ('bounds', 'tick', 'start', 'end'),
    [
        ('offset=100 end=511 offset_cc21=500', 0, 100, 512),
        ('offset=100 end=511 end_cc21=-500', 0, 100, 512),
        ('offset=512 end=511 offset_cc21=-400', 1, 112, 512),
        ('direction=reverse offset=512 end=511 offset_cc21=-400', 1, 47488, 47888),
    ],
)
def test_source_window_round_trips_when_one_onset_can_be_empty(
    bounds: str, tick: int, start: int, end: int
) -> None:
    instrument = _compile(
        f'<region> sample=a.wav key=60 pitch_keytrack=0 loop_mode=no_loop {bounds}',
        reverse='sfizz_stream',
    )
    assert instrument.complete and instrument.instrument and instrument.binding, (
        instrument.unimplemented
    )
    document = instrument.instrument
    (slot,) = document.body.slots
    assert slot.source_window is not None
    assert slot.source_window.empty_policy == 'choke_only'
    actions = prepare(
        document.body,
        [
            Trigger(
                tick=t,
                ordinal=0,
                part='main',
                trigger_id=f'note-{t}',
                key=60,
                controls={'cc-21': t},
            )
            for t in (0, 1)
        ],
        seed=0,
    ).actions
    (action,) = (a for a in actions if isinstance(a, VoiceStart))
    assert action.window == SourceWindow(start_frame=start, end_frame=end)
    assert action.tick == tick
    exported = write(
        document,
        midi_binding=instrument.binding,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
    )
    assert exported.complete, exported.unimplemented
    roundtrip = _compile(exported.contents, reverse='sfizz_stream')
    assert roundtrip.complete and roundtrip.instrument, roundtrip.unimplemented
    assert roundtrip.instrument.body == document.body


@pytest.mark.parametrize('reverse', [False, True])
def test_end_controller_round_trips_without_narrowing_a_continuous_loop(
    reverse: bool,
) -> None:
    direction_opcode = 'direction=reverse ' if reverse else ''
    compiled = _compile(
        '<region> sample=a.wav key=60 pitch_keytrack=0 loop_mode=loop_continuous '
        f'{direction_opcode}'
        'offset=128 loop_start=768 loop_end=1279 end=2047 '
        'end_cc21=-1024 end_oncc21=-1984',
        reverse='sfizz_stream',
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    document = compiled.instrument
    (slot,) = document.body.slots
    assert slot.source_window == SourceWindowControls(
        end_depths={'cc-21': -1984}, loop_policy='preserve_continuous'
    )
    (sample,) = document.body.slices
    assert (sample.start_frame, sample.end_frame) == (
        (45952, 47872) if reverse else (128, 2048)
    )
    assert sample.loop is not None
    assert (sample.loop.start_frame, sample.loop.end_frame) == (
        (46720, 47232) if reverse else (768, 1280)
    )
    actions = prepare(
        document.body,
        [
            Trigger(
                tick=0,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=60,
                controls={'cc-21': 1},
            )
        ],
        seed=0,
    ).actions
    (action,) = (a for a in actions if isinstance(a, VoiceStart))
    assert action.start_frame == sample.start_frame
    assert 'window' not in action.model_dump()

    exported = write(
        document,
        midi_binding=compiled.binding,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
    )
    assert exported.complete, exported.unimplemented
    assert 'offset=128\n' in exported.contents
    assert 'end_oncc21=-1984\n' in exported.contents
    assert 'offset_oncc' not in exported.contents
    restored = _compile(exported.contents, reverse='sfizz_stream')
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == document.body


@pytest.mark.parametrize(
    'loop_mode',
    ['loop_sustain', 'loop_continuous loop_count=2', 'loop_continuous'],
)
@pytest.mark.parametrize('reverse', [False, True])
def test_source_window_round_trips_with_directional_loop(
    loop_mode: str, reverse: bool
) -> None:
    direction_opcode = 'direction=reverse ' if reverse else ''
    compiled = _compile(
        f'<region> sample=a.wav key=60 pitch_keytrack=0 {direction_opcode}'
        f'loop_mode={loop_mode} loop_start=768 loop_end=1279 '
        'offset=128 offset_oncc21=640 end=2047 end_oncc21=-768',
        reverse='sfizz_stream',
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    document = compiled.instrument
    (slot,) = document.body.slots
    continuous = loop_mode == 'loop_continuous'
    assert slot.source_window == SourceWindowControls(
        offset_frames=128,
        offset_depths={'cc-21': 640},
        end_depths={'cc-21': -768},
        loop_policy='preserve_continuous' if continuous else 'capture_containing_loop',
    )
    actions = prepare(
        document.body,
        [
            Trigger(
                tick=0,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=60,
                controls={'cc-21': 1},
            )
        ],
        seed=0,
    ).actions
    (action,) = (a for a in actions if isinstance(a, VoiceStart))
    end = 2048 if continuous else 1280
    start, end = (48000 - end, 47232) if reverse else (768, end)
    assert action.window == SourceWindow(start_frame=start, end_frame=end)
    exported = write(
        document,
        midi_binding=compiled.binding,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
    )
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, reverse='sfizz_stream')
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == document.body


@pytest.mark.parametrize('reverse', [False, True])
def test_held_loop_exit_round_trips_a_terminal_sample_before_the_offset(
    reverse: bool,
) -> None:
    direction = 'direction=reverse ' if reverse else ''
    result = _compile(
        '<region> sample=a.wav key=60 pitch_keytrack=0 '
        f'{direction}'
        'loop_mode=loop_sustain loop_start=768 loop_end=1279 '
        'offset=128 end=2047 end_oncc21=-1984',
        reverse='sfizz_stream',
        sample_end='portable_hold',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    score = result.instrument
    actions = prepare(
        score.body,
        [
            Trigger(
                tick=0,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=60,
                controls={'cc-21': 1},
            )
        ],
        seed=0,
    ).actions
    (start,) = (a for a in actions if isinstance(a, VoiceStart))
    expected = (
        SourceWindow(start_frame=45952, end_frame=47872, terminal_frame=47936)
        if reverse
        else SourceWindow(start_frame=128, end_frame=2048, terminal_frame=63)
    )
    assert start.window == expected
    exported = write(
        score,
        midi_binding=result.binding,
        sample_window_response='portable_onset',
        reverse_coordinates='sfizz_stream',
        sample_end_response='portable_hold',
    )
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents, reverse='sfizz_stream', sample_end='portable_hold'
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == score.body


def test_source_window_export_diagnoses_nominal_offset_beyond_asset() -> None:
    compiled = _compile(
        '<region> sample=a.wav loop_mode=no_loop offset=100 end=511 offset_cc21=500'
    )
    assert compiled.complete and compiled.instrument and compiled.binding
    document = compiled.instrument
    (slot,) = document.body.slots
    assert slot.source_window is not None
    changed = slot.model_copy(
        update={
            'source_window': slot.source_window.model_copy(
                update={'offset_frames': 48000, 'offset_depths': {'cc-21': -47900}}
            )
        }
    )
    document = document.model_copy(
        update={'body': document.body.model_copy(update={'slots': [changed]})}
    )
    exported = write(
        document,
        midi_binding=compiled.binding,
        sample_window_response='portable_onset',
    )
    (issue,) = exported.unimplemented
    assert 'in-file offset' in issue.reason


@pytest.mark.parametrize(
    ('opcodes', 'opcode', 'reason'),
    [
        ('offset=1 end=0 end_cc1=-1', 'end_cc1', 'reserves end=0'),
        (
            'loop_mode=loop_sustain loop_start=50 loop_end=150 end=200 end_oncc1=-300',
            'end_oncc1',
            'exclude part of the loop',
        ),
        (
            'loop_mode=loop_continuous loop_start=50 loop_end=150 '
            'loop_count=2 end=200 end_oncc1=-300',
            'end_oncc1',
            'exclude part of the loop',
        ),
        (
            'loop_mode=loop_continuous loop_start=50 loop_end=150 offset_oncc1=51',
            'offset_oncc1',
            'exclude part of the loop',
        ),
        (
            'loop_mode=loop_continuous loop_start=50 loop_end=150 '
            'loop_type=backward end_oncc1=-300',
            'end_oncc1',
            'directional loop matching playback',
        ),
        (
            'direction=reverse loop_mode=loop_continuous loop_start=50 '
            'loop_end=150 end_oncc1=-300',
            'end_oncc1',
            'sfizz_stream',
        ),
        ('direction=reverse offset_cc1=5', 'offset_cc1', 'sfizz_stream'),
        ('count=2 offset_cc1=5', 'offset_cc1', 'no repeats'),
        ('offset_random=2 offset_cc1=5', 'offset_cc1', 'random offset'),
        ('offset_cc130=5', 'offset_cc130', 'standard 7-bit'),
    ],
)
def test_source_window_diagnostics_point_to_the_authored_control(
    opcodes: str, opcode: str, reason: str
) -> None:
    result = _compile(f'<region> sample=a.wav {opcodes}')
    issue = next(
        i
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation) and i.location.opcode == opcode
    )
    assert reason in issue.reason
    if result.instrument is not None:
        assert result.instrument.body.slots[0].source_window is None


@pytest.mark.parametrize(
    ('profile', 'midi', 'reason'),
    [
        ('diagnose', True, 'portable_onset'),
        ('portable_onset', False, 'shared MIDI channel binding'),
    ],
)
def test_source_window_requires_profile_and_shared_midi(
    profile: SampleWindowResponse, midi: bool, reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav offset=100 end=511 offset_oncc21=50 loop_mode=no_loop',
        profile=profile,
        midi=midi,
    )
    assert result.instrument is not None
    (issue,) = result.unimplemented
    assert issue.location == SfzLocation(
        header='region', opcode='offset_oncc21', line=1, column=42
    )
    assert reason in issue.reason
    assert result.instrument.body.slices[0].start_frame == 100


@pytest.mark.parametrize('direction', ['forward', 'reverse'])
def test_callback_loop_points_round_trip_with_unclipped_fade(direction: str) -> None:
    result = _compile(
        '<control> set_cc21=64\n'
        '<group> loop_start_oncc21=8 loop_end_oncc22=-6\n'
        f'<region> sample=a.wav direction={direction} loop_mode=loop_continuous '
        'loop_start=15 loop_end=255 loop_crossfade=0.003 '
        'loop_startcc21=200 loop_length_cc22=-10',
        reverse='sfizz_stream',
        loop_points='sfizz_callback',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    body = result.instrument.body
    assert body.settings.controls['cc-21'].default == 64 / 127
    (slot,) = body.slots
    assert slot.loop_point_controls == CallbackLoopControls(
        start_depths={'cc-21': 200},
        end_depths={'cc-22': -10},
        pre_entry_fade_frames=144,
    )
    assert body.slices[0].loop and body.slices[0].loop.crossfade_frames == 15
    exported = write(
        result.instrument,
        midi_binding=result.binding,
        reverse_coordinates='sfizz_stream',
        loop_point_response='sfizz_callback',
    )
    assert exported.complete, exported.unimplemented
    assert 'loop_start_oncc21=200\n' in exported.contents
    assert 'loop_end_oncc22=-10\n' in exported.contents
    restored = _compile(
        exported.contents, reverse='sfizz_stream', loop_points='sfizz_callback'
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body.slices == body.slices
    assert (
        restored.instrument.body.slots[0].loop_point_controls
        == slot.loop_point_controls
    )
    assert restored.binding == result.binding
    assert not write(result.instrument, midi_binding=result.binding).complete
    assert not write(result.instrument, loop_point_response='sfizz_callback').complete


@pytest.mark.parametrize(
    ('profile', 'midi', 'opcodes', 'reason'),
    [
        ('diagnose', True, '', 'loop_point_response'),
        ('sfizz_callback', False, '', '7-bit MIDI'),
        ('sfizz_callback', True, 'direction=reverse', 'sfizz_stream'),
        ('sfizz_callback', True, 'loop_mode=loop_sustain', 'portable_callback'),
        ('sfizz_callback', True, 'loop_count=1', 'portable_callback'),
        (
            'portable_callback',
            True,
            'loop_mode=loop_sustain offset_oncc21=1',
            'unchanged end',
        ),
    ],
)
def test_unqualified_callback_loop_points_report_the_authored_opcode(
    profile: LoopPointResponse, midi: bool, opcodes: str, reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav loop_mode=loop_continuous loop_start=15 loop_end=255 '
        f'{opcodes}\nloop_lengthcc22=-10',
        loop_points=profile,
        midi=midi,
    )
    issues = [i for i in result.unimplemented if reason in i.reason]
    assert not result.complete
    assert any(
        isinstance(i.location, SfzLocation)
        and i.location.opcode == 'loop_lengthcc22'
        and i.location.line == 2
        for i in issues
    )


def test_callback_loop_fade_reports_unrepresentable_frame_width() -> None:
    result = _compile(
        '<region> sample=a.wav loop_mode=loop_continuous loop_start=15 loop_end=255 '
        'loop_start_oncc21=1 loop_crossfade=1e40',
        loop_points='sfizz_callback',
    )
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'loop_crossfade'
    assert 'frame bounds' in issue.reason


def _compile(
    text: str,
    *,
    profile: SampleWindowResponse = 'portable_onset',
    reverse: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
    midi: bool = True,
    sample_end: Literal['source_exhaustion', 'portable_hold'] = 'source_exhaustion',
    loop_points: LoopPointResponse = 'diagnose',
) -> SfzCompileResult:
    return compile_instrument(
        parse(text),
        name='source-window',
        title='Source window',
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
        sample_window_response=profile,
        sample_end_response=sample_end,
        loop_point_response=loop_points,
        reverse_coordinates=reverse,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if midi
        else None,
    )
