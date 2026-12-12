from math import cos, pi, sin, sqrt
from typing import Literal

import pytest
from pytest_regressions.data_regression import DataRegressionFixture
from ufor import modulation
from ufor.events import ControlChange, Release, Trigger
from ufor.instrument_trace import VoiceRetirement
from ufor.interface import ScoreReference
from ufor.samples import trace
from ufor.samples.enums import ChokeMode, NoteVoiceVictim, VoiceOverflow
from ufor.samples.instrument import SampleInstrumentScore
from ufor.samples.metadata import AudioMetadata
from ufor.samples.processing import ChannelRoute, PanLaw
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult, SfzMidiBindingRequest
from safaz.modulators import CcCrossfadeResponse
from safaz.polyphony import PolyphonyOverflow


@pytest.mark.parametrize('pan', [-100, -50, 0, 50, 100])
@pytest.mark.parametrize('sample_channels', [1, 2])
def test_sfz_selects_its_pan_convention_and_preserves_position(
    pan: int, sample_channels: int
) -> None:
    result = _compile(
        f'<region> sample=sample.wav pan={pan}',
        output_channels=['left', 'right'],
        sample_channels=sample_channels,
    )
    assert result.complete and result.instrument is not None
    assert result.instrument.body.pan_law == PanLaw.sfizz
    parameter = 'pan' if sample_channels == 1 else 'stereo_balance'
    assert getattr(result.instrument.body.slots[0].processing, parameter) == pan / 100
    exported = exporter.write(result.instrument)
    assert exported.complete
    restored = _compile(
        exported.contents,
        output_channels=['left', 'right'],
        sample_channels=sample_channels,
    )
    assert restored.instrument is not None
    assert restored.instrument.body.pan_law == PanLaw.sfizz
    assert getattr(restored.instrument.body.slots[0].processing, parameter) == pan / 100


def test_sfz_export_reports_a_native_pan_convention() -> None:
    result = _compile('<region> sample=sample.wav', output_channels=['left', 'right'])
    assert result.instrument is not None
    raw = result.instrument.model_dump(mode='json')
    raw['body']['pan_law'] = 'native'
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert not exported.complete
    assert any(i.location.path == 'body.pan_law' for i in exported.unimplemented)


def test_initial_controllers_select_per_part_until_overridden(
    data_regression: DataRegressionFixture,
) -> None:
    result = _compile(
        '#define $initial 100\n'
        '<control> set_cc74=$initial set_cc40=127\n'
        '<region> sample=sample.wav key=60 locc74=100 hicc74=100',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )
    assert result.complete
    assert result.instrument is not None
    assert result.binding is not None
    prepared = trace.prepare(
        result.instrument.body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='first', key=60),
            ControlChange(
                tick=1, ordinal=1, part='main', scope='part', control='cc-74', value=0
            ),
            Trigger(tick=2, ordinal=2, part='main', trigger_id='second', key=60),
            Trigger(tick=3, ordinal=3, part='other', trigger_id='third', key=60),
        ],
        seed=1,
    )
    data_regression.check(
        {
            'controls': {
                n: c.model_dump(mode='json')
                for n, c in result.instrument.body.settings.controls.items()
            },
            'binding': result.binding.body.model_dump(mode='json'),
            'starts': [
                {'tick': a.tick, 'part': a.part, 'template': a.template}
                for a in prepared.actions
                if isinstance(a, trace.VoiceStart)
            ],
        }
    )


def test_initial_sustain_delays_note_release_until_pedal_release() -> None:
    result = _compile(
        '<control> set_cc64=127 <region> sample=sample.wav key=60',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )
    assert result.complete
    assert result.instrument is not None
    prepared = trace.prepare(
        result.instrument.body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='note', key=60),
            Release(tick=1, ordinal=1, part='main', trigger_id='note'),
            ControlChange(
                tick=2, ordinal=2, part='main', scope='part', control='sustain', value=0
            ),
        ],
        seed=1,
    )
    starts = [a for a in prepared.actions if isinstance(a, trace.VoiceStart)]
    assert len(starts) == 1
    assert starts[0].template == 'region-1'
    retirements = [a for a in prepared.actions if isinstance(a, VoiceRetirement)]
    assert len(retirements) == 1
    assert retirements[0].tick == 2


@pytest.mark.parametrize('mixed_channels', [False, True])
def test_initial_controller_preserves_default_when_binding_is_unavailable(
    mixed_channels: bool,
) -> None:
    request = (
        SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        )
        if mixed_channels
        else None
    )
    result = _compile(
        '<control> set_cc74=100\n'
        '<region> sample=sample.wav lochan=1 hichan=1\n'
        + ('<region> sample=sample.wav lochan=2 hichan=2' if mixed_channels else ''),
        midi_binding=request,
    )
    assert not result.complete
    assert result.binding is None
    assert result.instrument is not None
    assert result.instrument.body.settings.controls['cc-74'].default == 100 / 127
    feature = result.unimplemented[0]
    assert feature.location.opcode == 'set_cc74'
    assert feature.location.line == 1
    assert feature.location.column == 11
    assert 'binding' in feature.reason
    assert not exporter.write(result.instrument).complete


@pytest.mark.parametrize('value', ['-1', '128', '1.5', 'nan'])
def test_initial_controller_rejects_invalid_value(value: str) -> None:
    with pytest.raises(ValueError, match='set_cc74'):
        _compile(f'<control> set_cc74={value} <region> sample=sample.wav')


@pytest.mark.parametrize('number', [0, 127])
@pytest.mark.parametrize('value', [0, 127])
def test_initial_controller_accepts_bounds_without_region_conditions(
    number: int,
    value: int,
) -> None:
    result = _compile(
        f'<control> set_cc{number}={value} <region> sample=sample.wav',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )
    assert result.complete
    assert result.instrument is not None
    assert result.binding is not None
    control = f'cc-{number}'
    assert result.instrument.body.settings.controls[control].default == value / 127
    assert any(
        c.number == number and c.control == control
        for c in result.binding.body.midi[0].controllers
    )
    assert not exporter.write(result.instrument).complete
    with_binding = exporter.write(result.instrument, midi_binding=result.binding)
    assert with_binding.complete, with_binding.unimplemented
    assert f'set_cc{number}={value}' in with_binding.contents


def test_initial_controller_rejects_invalid_controller_number() -> None:
    with pytest.raises(ValueError, match='set_cc128'):
        _compile('<control> set_cc128=1 <region> sample=sample.wav')


@pytest.mark.parametrize('header', ['global', 'master', 'group', 'region'])
def test_initial_controller_outside_control_header_is_diagnosed(header: str) -> None:
    text = f'<{header}> set_cc74=100 '
    text += 'sample=sample.wav' if header == 'region' else '<region> sample=sample.wav'
    result = _compile(text)
    assert result.instrument is not None
    assert 'cc-74' not in result.instrument.body.settings.controls
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location.header == header
    assert result.unimplemented[0].reason == 'SFZ set_ccN requires <control>'


@pytest.mark.parametrize('second', [100, 101])
@pytest.mark.parametrize('condition', ['', 'locc74=100'])
def test_repeated_initial_controller_declarations_preserve_only_agreed_values(
    second: int,
    condition: str,
) -> None:
    result = _compile(
        '<control> set_cc74=100\n'
        f'<region> sample=sample.wav {condition}\n'
        f'<control> set_cc74={second}\n'
        f'<region> sample=sample.wav {condition}',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )
    assert result.instrument is not None
    assert result.binding is not None
    assert any(c.number == 74 for c in result.binding.body.midi[0].controllers)
    default = result.instrument.body.settings.controls['cc-74'].default
    if second == 100:
        assert result.complete
        assert default == 100 / 127
    else:
        assert not result.complete
        assert default == 0
        assert len(result.unimplemented) == 2
        assert result.unimplemented[0].location.line == 1
        assert result.unimplemented[1].location.line == 3
        assert all('conflict' in i.reason for i in result.unimplemented)


def test_sfz_sticky_keyswitches_select_regions_and_clear_on_unmapped_key() -> None:
    result = _compile(
        '<global> sw_lokey=24 sw_hikey=26 sw_default=24 '
        '<region> sample=sample.wav key=60 sw_last=24 '
        '<region> sample=sample.wav key=60 sw_last=26'
    )

    assert result.complete
    assert result.instrument is not None
    events = [
        Trigger(tick=0, ordinal=0, part='main', trigger_id='first', key=60),
        Trigger(tick=1, ordinal=1, part='main', trigger_id='switch', key=26),
        Release(tick=2, ordinal=2, part='main', trigger_id='switch'),
        Trigger(tick=3, ordinal=3, part='main', trigger_id='second', key=60),
        Trigger(tick=4, ordinal=4, part='main', trigger_id='clear', key=25),
        Trigger(tick=5, ordinal=5, part='main', trigger_id='third', key=60),
    ]
    prepared = trace.prepare(result.instrument.body, events, seed=1)

    starts = [a for a in prepared.actions if isinstance(a, trace.VoiceStart)]
    assert [(a.tick, a.template) for a in starts] == [
        (0, 'region-1'),
        (3, 'region-2'),
    ]
    assert prepared.snapshots[-1].selection.articulations == {'main': None}


@pytest.mark.parametrize('name', ['$take.wav', '$1.wav', ' a.wav', 'a.wav '])
def test_export_diagnoses_sample_names_changed_by_parsing(name: str) -> None:
    result = _compile('<region> sample=sample.wav')
    assert result.instrument is not None
    raw = result.instrument.model_dump(mode='json')
    raw['assets'][0]['location']['path'] = name
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert not exported.complete
    assert 'sample=' not in exported.contents
    assert any('unsafe in portable SFZ' in i.reason for i in exported.unimplemented)


def test_padded_cc_bounds_override_in_source_order() -> None:
    result = _compile(
        '<global> locc74=1 hicc074=120 <region> sample=sample.wav locc074=64 hicc74=90',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )
    assert result.complete and result.instrument is not None
    (condition,) = result.instrument.body.slots[0].control_conditions
    assert condition.control == 'cc-74'
    assert (condition.minimum_value, condition.maximum_value) == (64 / 127, 90 / 127)


def test_inherited_diagnostic_is_reported_once_per_declaration() -> None:
    result = _compile(
        '<global> cutoff=500 <region> sample=sample.wav <region> sample=sample.wav'
    )
    assert [i.location.opcode for i in result.unimplemented] == ['cutoff']


@pytest.mark.parametrize(
    ('second', 'copies'),
    [('', 1), ('amp_velcurve_64=0.25', 2), ('amp_veltrack=0', 1)],
)
def test_velocity_curves_inherit_only_when_shared(second: str, copies: int) -> None:
    result = _compile(
        f'<region> sample=sample.wav key=60 <region> sample=sample.wav key=61 {second}'
    )
    assert result.complete and result.instrument
    written = exporter.write(result.instrument)
    assert written.complete
    assert written.contents.count('amp_velcurve_64=') == copies
    assert ('amp_velcurve_64=' in written.contents.split('<region>')[0]) == (not second)
    restored = _compile(written.contents)
    assert restored.complete and restored.instrument
    assert [s.modulation for s in restored.instrument.body.slots] == [
        s.modulation for s in result.instrument.body.slots
    ]


def test_program_ranges_select_one_layer_and_round_trip() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    text = (
        '<global> hiprog=0 <region> sample=sample.wav '
        '<global> loprog=1 hiprog=1 <region> sample=sample.wav'
    )
    assert not _compile(text).complete
    result = _compile(text, midi_binding=request)
    assert result.complete and result.binding and result.instrument
    assert result.binding.body.midi[0].program_change == 'program'
    exported = exporter.write(result.instrument, midi_binding=result.binding)
    assert exported.complete
    restored = _compile(exported.contents, midi_binding=request)
    assert (
        restored.complete and restored.instrument and restored.binding == result.binding
    )
    for instrument in (result.instrument, restored.instrument):
        prepared = trace.prepare(
            instrument.body,
            [
                Trigger(tick=0, ordinal=0, part='main', trigger_id='mono', key=60),
                ControlChange(
                    tick=1,
                    ordinal=1,
                    part='main',
                    scope='part',
                    control='program',
                    value=1 / 127,
                ),
                Trigger(tick=1, ordinal=2, part='main', trigger_id='stereo', key=60),
                ControlChange(
                    tick=2,
                    ordinal=3,
                    part='main',
                    scope='part',
                    control='program',
                    value=2 / 127,
                ),
                Trigger(tick=2, ordinal=4, part='main', trigger_id='silent', key=60),
            ],
            seed=1,
        )
        starts = [
            a.template for a in prepared.actions if isinstance(a, trace.VoiceStart)
        ]
        assert starts == ['region-1', 'region-2']


def test_sfz_controller_condition_uses_part_cc_and_midi_binding() -> None:
    result = _compile(
        '<region> sample=sample.wav key=60 locc74=64 hicc74=127',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='newest',
        ),
    )

    assert result.complete
    assert result.instrument is not None
    assert result.binding is not None
    assert [(c.number, c.control) for c in result.binding.body.midi[0].controllers] == [
        (64, 'sustain'),
        (74, 'cc-74'),
    ]
    prepared = trace.prepare(
        result.instrument.body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='before', key=60),
            ControlChange(
                tick=1,
                ordinal=1,
                part='main',
                scope='part',
                control='cc-74',
                value=64 / 127,
            ),
            Trigger(tick=2, ordinal=2, part='main', trigger_id='after', key=60),
        ],
        seed=1,
    )

    starts = [a for a in prepared.actions if isinstance(a, trace.VoiceStart)]
    assert [(a.tick, a.template) for a in starts] == [(2, 'region-1')]


def test_sfz_keyswitch_without_range_remains_diagnosed() -> None:
    result = _compile('<region> sample=sample.wav sw_last=24')

    assert result.instrument is not None
    assert not result.complete
    assert [i.location.opcode for i in result.unimplemented] == ['sw_last']


def test_sfz_export_diagnoses_noncontiguous_keyswitches() -> None:
    result = _compile(
        '<global> sw_lokey=24 sw_hikey=26 '
        '<region> sample=sample.wav sw_last=24 '
        '<region> sample=sample.wav sw_last=26'
    )
    assert result.instrument is not None
    raw = result.instrument.model_dump(mode='json')
    del raw['body']['settings']['articulations']['keys'][1]
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert not exported.complete
    assert 'sw_last=' not in exported.contents
    assert any(
        i.location.path == 'body.settings.articulations' for i in exported.unimplemented
    )


def test_sfz_controller_condition_without_binding_remains_diagnosed() -> None:
    result = _compile('<region> sample=sample.wav locc74=64')

    assert result.instrument is not None
    assert not result.complete
    assert result.instrument.body.slots[0].control_conditions[0].control == 'cc-74'
    assert [i.location.opcode for i in result.unimplemented] == ['locc74']


def test_pitch_alias_and_tune_follow_inheritance_order() -> None:
    result = _compile(
        '<global> pitch=11 <region> sample=sample.wav tune=3 '
        '<region> sample=sample.wav pitch=7'
    )

    assert result.complete
    assert result.instrument is not None
    assert [s.processing.tuning_cents for s in result.instrument.body.slots] == [3, 7]
    assert exporter.write(result.instrument).complete


def test_conflicting_pitch_center_before_key_is_diagnosed() -> None:
    result = _compile('<global> pitch_keycenter=60 <region> sample=sample.wav key=72')

    assert not result.complete
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location.opcode == 'key'
    assert 'players disagree' in result.unimplemented[0].reason


def test_key_before_pitch_center_is_unambiguous() -> None:
    result = _compile('<region> sample=sample.wav key=72 pitch_keycenter=60')

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].mapping.lowest_key == 72
    assert result.instrument.body.slots[0].mapping.reference_pitch_hz == pytest.approx(
        261.625565
    )


def test_release_sequence_requires_a_distinct_counter_rule() -> None:
    result = _compile(
        '<region> sample=sample.wav trigger=release seq_length=2 seq_position=1',
        sequence_counter='all_note_ons',
    )

    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].sequence is None
    assert [i.location.opcode for i in result.unimplemented] == [
        'seq_length',
        'seq_position',
    ]
    assert all('note-on triggers' in i.reason for i in result.unimplemented)


def test_release_random_range_requires_the_original_note_on_draw() -> None:
    result = _compile(
        '<region> sample=sample.wav trigger=release lorand=0.25 hirand=0.5'
    )

    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].random_range is None
    assert [i.location.opcode for i in result.unimplemented] == [
        'lorand',
        'hirand',
    ]
    assert all('note-on draw' in i.reason for i in result.unimplemented)


def test_logical_release_controller_condition_requires_note_off_history() -> None:
    result = _compile(
        '<region> sample=sample.wav trigger=release locc7=64',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='part',
            repeated_key_release='newest',
        ),
    )

    assert not result.complete
    assert result.instrument is not None
    assert not result.instrument.body.slots[0].control_conditions
    assert [i.location.opcode for i in result.unimplemented] == ['locc7']
    assert 'physical note-off history' in result.unimplemented[0].reason


def test_sfz_sample_end_fade_round_trips() -> None:
    result = _compile(
        '<region> sample=sample.wav loop_mode=no_loop sample_fadeout=0.25'
    )

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].playback.end_fade_seconds == 0.25
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert 'sample_fadeout=0.25' in exported.contents
    restored = _compile(exported.contents)
    assert restored.instrument is not None
    assert restored.instrument.body.slots[0].playback.end_fade_seconds == 0.25


def test_sfz_full_stereo_width_swap_round_trips() -> None:
    result = _compile(
        '<region> sample=sample.wav width=-100',
        output_channels=['left', 'right'],
        sample_channels=2,
    )

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].channels == [
        ChannelRoute(input='left', output='right', gain=1),
        ChannelRoute(input='right', output='left', gain=1),
    ]
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert 'width=-100' in exported.contents
    restored = _compile(
        exported.contents, output_channels=['left', 'right'], sample_channels=2
    )
    assert restored.instrument is not None
    assert (
        restored.instrument.body.slots[0].channels
        == result.instrument.body.slots[0].channels
    )


def test_sfz_envelope_start_level_persists_through_delay() -> None:
    result = _compile(
        '<region> sample=sample.wav ampeg_start=25 ampeg_delay=0.1 ampeg_attack=0.2'
    )

    assert result.complete
    assert result.instrument is not None
    envelope = result.instrument.body.slots[0].envelope
    assert envelope is not None
    assert envelope.initial == 0.25
    assert envelope.segments[0].to == 0.25
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert 'ampeg_start=25' in exported.contents
    restored = _compile(exported.contents)
    assert restored.instrument is not None
    assert restored.instrument.body.slots[0].envelope == envelope


@pytest.mark.parametrize('start', ['-1', '101', 'nan'])
def test_sfz_envelope_start_rejects_out_of_range_level(start: str) -> None:
    with pytest.raises(ValueError, match='ampeg_start'):
        _compile(f'<region> sample=sample.wav ampeg_start={start}')


@pytest.mark.parametrize(
    ('width', 'pan', 'position'),
    [
        (50, 0, 0),
        (-100, 25, -30),
        (0, 30, 50),
        (100, 40, -20),
        (-25, -100, 100),
        (100, -100, 100),
        (25, 100, -25),
        (-25, 30, -100),
        (-25, -20, 100),
    ],
)
def test_sfz_stereo_width_applies_between_pan_and_position(
    width: int, pan: int, position: int
) -> None:
    result = _compile(
        f'<region> sample=sample.wav width={width} pan={pan} position={position}',
        output_channels=['left', 'right'],
        sample_channels=2,
    )

    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    width_angle, pan_angle, position_angle = (
        (1 + p / 100) * pi / 4 for p in (width, pan, position)
    )
    expected = [
        2 * cos(pan_angle) * sin(width_angle) * cos(position_angle),
        2 * cos(pan_angle) * cos(width_angle) * sin(position_angle),
        2 * sin(pan_angle) * cos(width_angle) * cos(position_angle),
        2 * sin(pan_angle) * sin(width_angle) * sin(position_angle),
    ]
    routes = {(r.input, r.output): r.gain for r in slot.channels}
    pairs = [(i, o) for i in ('left', 'right') for o in ('left', 'right')]
    balance_angle = (1 + slot.processing.stereo_balance) * pi / 4
    factors = {
        'left': sqrt(2) * cos(balance_angle),
        'right': sqrt(2) * sin(balance_angle),
    }
    assert [routes.get(p, 0) * factors[p[1]] for p in pairs] == pytest.approx(expected)
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents, output_channels=['left', 'right'], sample_channels=2
    )
    assert restored.complete and restored.instrument is not None
    other = restored.instrument.body.slots[0]
    assert other.processing.stereo_balance == slot.processing.stereo_balance
    restored_routes = {(r.input, r.output): r.gain for r in other.channels}
    assert restored_routes == pytest.approx(routes)


@pytest.mark.parametrize(
    'settings',
    [
        'loop_mode=loop_sustain loop_start=10 loop_end=99',
        'count=2',
    ],
)
def test_sfz_end_fade_with_repetition_is_diagnosed(settings: str) -> None:
    result = _compile(f'<region> sample=sample.wav {settings} sample_fadeout=0.25')

    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].playback.end_fade_seconds == 0
    assert result.unimplemented[0].location.opcode == 'sample_fadeout'


@pytest.mark.parametrize('fade', ['-0.1', 'inf', 'nan'])
def test_sfz_end_fade_requires_finite_nonnegative_seconds(fade: str) -> None:
    with pytest.raises(ValueError, match='sample_fadeout'):
        _compile(f'<region> sample=sample.wav sample_fadeout={fade}')


@pytest.mark.parametrize('transpose', ['1.5', '128', '-128'])
def test_transpose_requires_an_in_range_integer(transpose: str) -> None:
    with pytest.raises(ValueError, match='transpose'):
        _compile(f'<region> sample=sample.wav transpose={transpose}')


@pytest.mark.parametrize('tune', ['100.5', '101', '-101'])
def test_tune_requires_an_in_range_integer(tune: str) -> None:
    with pytest.raises(ValueError, match='tune'):
        _compile(f'<region> sample=sample.wav tune={tune}')


@pytest.mark.parametrize('volume', ['nan', 'inf', '-inf'])
def test_volume_must_be_finite(volume: str) -> None:
    with pytest.raises(ValueError, match='volume must be finite'):
        _compile(f'<region> sample=sample.wav volume={volume}')


@pytest.mark.parametrize('volume', [24.5, -168.5])
@pytest.mark.parametrize('depth', [0, 4])
def test_finite_volume_round_trips_without_a_level_cap(
    volume: float, depth: int
) -> None:
    result = _compile(
        f'<region> sample=sample.wav volume={volume} amp_random={depth}',
        variation_response='portable_seeded',
    )
    assert result.complete and result.instrument is not None
    original = result.instrument.body.slots[0]
    assert original.processing.volume_db == volume + depth / 2
    assert original.variation.gain_db == depth / 2

    exported = exporter.write(result.instrument, variation_response='portable_seeded')
    assert exported.complete
    restored = _compile(exported.contents, variation_response='portable_seeded')
    assert restored.complete and restored.instrument is not None
    slot = restored.instrument.body.slots[0]
    assert slot.processing.volume_db == original.processing.volume_db
    assert slot.variation.gain_db == original.variation.gain_db


@pytest.mark.parametrize('tuning', [-12800, 12800])
def test_tuning_at_the_sfz_limit_round_trips(tuning: int) -> None:
    transpose = 127 if tuning > 0 else -127
    tune = tuning - 100 * transpose
    result = _compile(f'<region> sample=sample.wav transpose={transpose} tune={tune}')

    assert result.complete
    assert result.instrument is not None
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert f'tune={100 if tuning > 0 else -100}' in exported.contents
    restored = _compile(exported.contents)
    assert restored.instrument is not None
    assert restored.instrument.body.slots[0].processing.tuning_cents == tuning


@pytest.mark.parametrize(
    ('field', 'value', 'reason'),
    [
        ('tuning_cents', 0.5, 'integral-cent'),
        ('tuning_cents', 12801, 'exceeds SFZ'),
    ],
)
def test_nonrepresentable_processing_is_diagnosed(
    field: str, value: float, reason: str
) -> None:
    compiled = _compile('<region> sample=sample.wav')
    assert compiled.instrument is not None
    raw = compiled.instrument.model_dump()
    raw['body']['slots'][0]['processing'][field] = value
    instrument = SampleInstrumentScore.model_validate(raw)

    exported = exporter.write(instrument)

    assert not exported.complete
    assert any(reason in issue.reason for issue in exported.unimplemented)


def test_sfz_off_by_marks_the_victim_not_the_trigger() -> None:
    source = (
        '<region> sample=sample.wav key=42 group=1 off_by=2 off_mode=normal '
        '<region> sample=sample.wav key=46 group=2'
    )
    result = _compile(source)

    assert result.complete
    assert result.instrument is not None
    victim, trigger = result.instrument.body.slots
    assert victim.choke_group is not None
    assert victim.chokes == []
    assert trigger.choke_group is None
    assert len(trigger.chokes) == 1
    assert trigger.chokes[0].group == victim.choke_group
    assert trigger.chokes[0].mode == ChokeMode.release

    exported = exporter.write(result.instrument)
    assert exported.complete
    restored = _compile(exported.contents)
    assert restored.complete
    assert restored.instrument is not None
    victim, trigger = restored.instrument.body.slots
    assert trigger.chokes[0].group == victim.choke_group
    assert trigger.chokes[0].mode == ChokeMode.release


def test_sfz_off_by_keeps_each_victims_off_mode() -> None:
    source = (
        '<region> sample=sample.wav key=42 group=1 '
        '<region> sample=sample.wav key=44 off_by=1 off_mode=fast '
        '<region> sample=sample.wav key=46 off_by=1 off_mode=normal'
    )
    result = _compile(source)

    assert result.complete
    assert result.instrument is not None
    trigger, fast, normal = result.instrument.body.slots
    assert {c.group: c.mode for c in trigger.chokes} == {
        fast.choke_group: ChokeMode.immediate,
        normal.choke_group: ChokeMode.release,
    }

    exported = exporter.write(result.instrument)
    assert exported.complete
    restored = _compile(exported.contents)
    assert restored.complete
    assert restored.instrument is not None
    trigger, fast, normal = restored.instrument.body.slots
    assert {c.group: c.mode for c in trigger.chokes} == {
        fast.choke_group: ChokeMode.immediate,
        normal.choke_group: ChokeMode.release,
    }


def test_sfz_group_identity_uses_numeric_value() -> None:
    result = _compile(
        '<region> sample=sample.wav group=01 '
        '<region> sample=sample.wav off_by=1 '
        '<region> sample=sample.wav group=00 off_by=+0'
    )

    assert result.complete
    assert result.instrument is not None
    trigger, victim, ungrouped = result.instrument.body.slots
    assert victim.choke_group == trigger.chokes[0].group
    assert ungrouped.choke_group is None
    assert ungrouped.chokes == []


@pytest.mark.parametrize('group', [str(2**31), str(-(2**31) - 1)])
def test_sfz_group_must_fit_the_standard_range(group: str) -> None:
    with pytest.raises(ValueError, match='signed 32-bit'):
        _compile(f'<region> sample=sample.wav group={group}')


def test_sfz_phase_inversion_round_trips_as_native_processing() -> None:
    result = _compile(
        '<region> sample=sample.wav phase=invert pan=25',
        output_channels=['left', 'right'],
    )

    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.invert_polarity
    assert result.instrument.body.slots[0].processing.pan == 0.25
    exported = exporter.write(result.instrument)
    assert exported.complete
    assert 'phase=invert' in exported.contents
    restored = _compile(exported.contents, output_channels=['left', 'right'])
    assert restored.instrument is not None
    assert restored.instrument.body.slots[0].processing.invert_polarity
    assert restored.instrument.body.slots[0].processing.pan == 0.25


def test_sfz_phase_rejects_unknown_value() -> None:
    with pytest.raises(ValueError, match='Unsupported SFZ phase'):
        _compile('<region> sample=sample.wav phase=reverse')


def test_silent_region_reports_unsupported_choke_behavior() -> None:
    result = _compile('<region> sample=sample.wav end=-1 group=1 off_by=1')

    assert result.instrument is None
    assert not result.complete
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location.opcode == 'end'
    assert 'choke other voices' in result.unimplemented[0].reason


def test_sfz_polyphony_maps_group_with_diagnosed_default() -> None:
    text = (
        '<group> group=7 polyphony=2 '
        '<region> sample=sample.wav key=60 '
        '<region> sample=sample.wav key=61'
    )
    default = _compile(text)
    accepted = _compile(text, polyphony_overflow='oldest_immediate')

    assert default.instrument is not None
    assert not default.complete
    assert [i.location.opcode for i in default.unimplemented] == ['polyphony']
    assert 'oldest-immediate' in default.unimplemented[0].reason
    assert accepted.complete
    assert accepted.instrument is not None
    assert accepted.instrument.body.voice_pools[0].name == 'sfz-group-7'
    assert accepted.instrument.body.voice_pools[0].policy.maximum_voices == 2
    assert (
        accepted.instrument.body.voice_pools[0].policy.overflow
        == VoiceOverflow.replace_oldest
    )
    assert {s.voice_pool for s in accepted.instrument.body.slots} == {'sfz-group-7'}
    default_export = exporter.write(accepted.instrument)
    assert not default_export.complete and 'polyphony=2' in default_export.contents
    exported = exporter.write(
        accepted.instrument, polyphony_overflow='oldest_immediate'
    )
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, polyphony_overflow='oldest_immediate')
    assert restored.complete and restored.instrument is not None
    (pool,) = restored.instrument.body.voice_pools
    assert pool.policy == accepted.instrument.body.voice_pools[0].policy
    assert {s.voice_pool for s in restored.instrument.body.slots} == {pool.name}


def test_sfz_polyphony_keeps_conflicting_limits_and_legato_visible() -> None:
    conflict = _compile(
        '<region> sample=sample.wav group=2 polyphony=2 key=60 '
        '<region> sample=sample.wav group=2 polyphony=3 key=61',
        polyphony_overflow='oldest_immediate',
    )
    legato = _compile(
        '<region> sample=sample.wav polyphony=legato_high',
        polyphony_overflow='oldest_immediate',
    )

    assert conflict.instrument is not None
    assert conflict.instrument.body.voice_pools == []
    assert [i.location.opcode for i in conflict.unimplemented] == [
        'polyphony',
        'polyphony',
    ]
    assert legato.instrument is not None
    assert legato.instrument.body.voice_pools == []
    assert [i.location.opcode for i in legato.unimplemented] == ['polyphony']


@pytest.mark.parametrize(('low', 'complete'), [(64, False), (65, True)])
def test_polyphony_counts_shared_key_and_velocity_edges(
    low: int, complete: bool
) -> None:
    result = _compile(
        '<group> polyphony=1 '
        '<region> sample=sample.wav hikey=60 hivel=64 '
        f'<region> sample=sample.wav lokey=60 lovel={low} '
        '<region> sample=sample.wav lokey=61 hivel=63',
        polyphony_overflow='oldest_immediate',
    )
    assert result.complete is complete


def test_sfz_polyphony_reports_simultaneous_layers_above_limit() -> None:
    result = _compile(
        '<group> polyphony=1 '
        '<region> sample=sample.wav key=60 '
        '<region> sample=sample.wav key=60',
        polyphony_overflow='oldest_immediate',
    )

    assert result.instrument is not None
    assert len(result.instrument.body.voice_pools) == 1
    assert [i.location.opcode for i in result.unimplemented] == ['polyphony']
    assert 'simultaneous region layers' in result.unimplemented[0].reason
    exported = exporter.write(result.instrument, polyphony_overflow='oldest_immediate')
    assert not exported.complete and 'polyphony=' not in exported.contents
    assert any(i.location.path == 'body.voice_pools[0]' for i in exported.unimplemented)


@pytest.mark.parametrize(
    ('trigger', 'off_mode'),
    [('attack', 'off_mode=normal'), ('release_key', 'off_mode=normal off_time=0.1')],
)
def test_sfz_release_pool_reports_incompatible_retirement(
    trigger: str, off_mode: str
) -> None:
    result = _compile(
        f'<region> sample=sample.wav group=1 polyphony=1 trigger={trigger} {off_mode}',
        polyphony_overflow='oldest_release',
    )

    (issue,) = (i for i in result.unimplemented if i.location.opcode == 'polyphony')
    assert 'oldest_release requires one release trigger kind' in issue.reason


def test_sfz_polyphony_distinguishes_unnumbered_group_headers() -> None:
    result = _compile(
        '<group> polyphony=1 <region> sample=sample.wav key=60\n'
        '<group> polyphony=2 <region> sample=sample.wav key=61',
        polyphony_overflow='oldest_immediate',
    )

    assert result.complete
    assert result.instrument is not None
    assert len(result.instrument.body.voice_pools) == 2
    assert (
        result.instrument.body.slots[0].voice_pool
        != result.instrument.body.slots[1].voice_pool
    )


def test_held_switches_combine_with_sticky_selection_and_count_overlaps(
    data_regression: DataRegressionFixture,
) -> None:
    result = _compile(
        '<global> sw_lokey=24 sw_hikey=26 sw_default=24 '
        '<region> sample=sample.wav key=60 sw_last=24 sw_down=24 sw_up=25 '
        '<region> sample=sample.wav key=60 sw_up=24'
    )
    assert result.complete
    assert result.instrument is not None
    prepared = trace.prepare(
        result.instrument.body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='first', key=60),
            Trigger(tick=1, ordinal=1, part='main', trigger_id='a', key=24),
            Trigger(tick=2, ordinal=2, part='main', trigger_id='b', key=24),
            Trigger(tick=3, ordinal=3, part='main', trigger_id='held', key=60),
            Release(tick=4, ordinal=4, part='main', trigger_id='a'),
            Trigger(tick=5, ordinal=5, part='main', trigger_id='overlap', key=60),
            ControlChange(
                tick=6, ordinal=6, part='main', scope='part', control='sustain', value=1
            ),
            Release(tick=7, ordinal=7, part='main', trigger_id='b'),
            Trigger(tick=8, ordinal=8, part='main', trigger_id='released', key=60),
            Trigger(tick=9, ordinal=9, part='other', trigger_id='isolated', key=60),
        ],
        seed=1,
    )
    data_regression.check(
        [
            {'tick': a.tick, 'part': a.part, 'template': a.template}
            for a in prepared.actions
            if isinstance(a, trace.VoiceStart)
        ]
    )
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.settings == result.instrument.body.settings
    assert restored.instrument.body.slots == result.instrument.body.slots


def test_previous_note_tracks_consumed_keyswitches_and_survives_release(
    data_regression: DataRegressionFixture,
) -> None:
    result = _compile(
        '<global> sw_lokey=24 sw_hikey=24 '
        '<region> sample=sample.wav key=60 sw_down=24 '
        '<region> sample=sample.wav key=60 sw_previous=24'
    )
    assert result.complete
    assert result.instrument is not None
    prepared = trace.prepare(
        result.instrument.body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='first', key=60),
            Trigger(tick=1, ordinal=1, part='main', trigger_id='switch', key=24),
            Release(tick=2, ordinal=2, part='main', trigger_id='switch'),
            Trigger(tick=100, ordinal=3, part='main', trigger_id='after', key=60),
            Trigger(tick=101, ordinal=4, part='main', trigger_id='next', key=60),
        ],
        seed=1,
    )
    data_regression.check(
        [
            {'tick': a.tick, 'template': a.template}
            for a in prepared.actions
            if isinstance(a, trace.VoiceStart)
        ]
    )
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.settings == result.instrument.body.settings
    assert restored.instrument.body.slots == result.instrument.body.slots


def test_held_switches_do_not_guess_a_sticky_default() -> None:
    result = _compile(
        '<region> sample=sample.wav sw_lokey=24 sw_hikey=24 sw_down=24 sw_default=24'
    )
    assert result.instrument is not None
    assert not result.complete
    assert result.unimplemented[0].location.opcode == 'sw_default'
    assert result.instrument.body.settings.articulations is not None
    assert result.instrument.body.settings.articulations.default is None


def test_held_switch_outside_declared_range_is_diagnosed() -> None:
    result = _compile('<region> sample=sample.wav sw_lokey=24 sw_hikey=25 sw_down=26')
    assert result.instrument is not None
    assert not result.complete
    assert result.instrument.body.slots[0].key_conditions == []
    assert result.unimplemented[0].location.opcode == 'sw_down'
    assert 'outside' in result.unimplemented[0].reason


@pytest.mark.parametrize('opcode', ['sw_down', 'sw_up', 'sw_previous'])
@pytest.mark.parametrize('trigger', ['release', 'release_key'])
def test_release_key_conditions_remain_diagnosed(opcode: str, trigger: str) -> None:
    result = _compile(
        '<region> sample=sample.wav sw_lokey=24 sw_hikey=24 '
        f'{opcode}=24 trigger={trigger}'
    )
    assert result.instrument is not None
    assert not result.complete
    assert result.instrument.body.slots[0].key_conditions == []
    assert result.instrument.body.slots[0].previous_key is None
    assert result.unimplemented[0].location.opcode == opcode
    assert 'history profile' in result.unimplemented[0].reason


@pytest.mark.parametrize(
    'switches',
    [
        'sw_down=24',
        'sw_up=24',
        '<global> sw_lokey=24 sw_hikey=25 <region> sw_down=24 '
        '<global> sw_lokey=26 sw_hikey=27 <region> sw_up=26',
    ],
)
def test_held_keys_without_one_shared_range_remain_diagnosed(switches: str) -> None:
    text = (
        switches.replace('<region>', '<region> sample=sample.wav')
        if '<region>' in switches
        else f'<region> sample=sample.wav {switches}'
    )
    result = _compile(text)
    assert result.instrument is not None
    assert not result.complete
    assert result.instrument.body.settings.articulations is None
    assert all(s.key_conditions == [] for s in result.instrument.body.slots)


def test_cc_messages_start_only_one_shot_voices_with_explicit_binding(
    data_regression: DataRegressionFixture,
) -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='newest',
    )
    result = _compile(
        '<control> set_cc74=127 '
        '<global> lochan=2 hichan=3 '
        '<region> sample=sample.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc74=64 on_hicc74=127 '
        'locc74=64 hicc74=64',
        midi_binding=request,
    )
    assert result.complete
    assert result.instrument is not None
    assert result.binding is not None
    prepared = trace.prepare(
        result.instrument.body,
        [
            Trigger(tick=0, ordinal=0, part='main', trigger_id='note', key=60),
            ControlChange(
                tick=1,
                ordinal=1,
                part='main',
                scope='part',
                control='cc-74',
                value=64 / 127,
            ),
            ControlChange(
                tick=2,
                ordinal=2,
                part='main',
                scope='part',
                control='cc-74',
                value=64 / 127,
            ),
            Release(tick=3, ordinal=3, part='main', trigger_id='note'),
            ControlChange(
                tick=4, ordinal=4, part='main', scope='part', control='cc-74', value=0
            ),
        ],
        seed=1,
    )
    data_regression.check(
        [
            {
                'tick': a.tick,
                'key': a.key,
                'trigger_id': a.trigger_id,
                'velocity': a.velocity,
                'pitch_hz': a.pitch_hz,
            }
            for a in prepared.actions
            if isinstance(a, trace.VoiceStart)
        ]
    )
    assert len(prepared.snapshots[0].voices) == 2
    assert not exporter.write(result.instrument).complete
    assert '<region>' not in exporter.write(result.instrument).contents
    exported = exporter.write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, midi_binding=request)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body
    assert restored.binding == result.binding


@pytest.mark.parametrize(
    'extra',
    [
        'trigger=attack',
        'loop_mode=loop_continuous',
        'loop_mode=no_loop',
        'pitch_keytrack=100',
        'amp_veltrack=100',
        'pitch_veltrack=100',
        'ampeg_vel2attack=0.1',
        'sw_previous=60',
        'seq_length=2 seq_position=1',
        'lorand=0.5',
        'on_locc7=0 on_hicc7=127',
    ],
)
def test_uncertain_cc_regions_are_diagnosed_without_becoming_note_regions(
    extra: str,
) -> None:
    result = _compile(
        '<region> sample=sample.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc74=64 on_hicc74=127 '
        + extra
        + ' <region> sample=sample.wav key=60'
    )
    assert result.instrument is not None
    assert not result.complete
    assert len(result.instrument.body.slots) == 1
    assert result.instrument.body.slots[0].name == 'region-2'
    assert any(i.location.opcode == 'on_locc74' for i in result.unimplemented)


def test_sfizz_controller_trigger_profile_round_trips_alternate_ranges() -> None:
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    text = (
        '<global> start_locc21=60 '
        '<region> sample=sample.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc21=64 start_hicc22=32'
    )
    compiled = _compile(
        text, midi_binding=binding, controller_trigger_response='sfizz_changes'
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    trigger = compiled.instrument.body.slots[0].control_trigger
    assert trigger is not None and trigger.value_change_only
    assert (trigger.control, trigger.minimum_value, trigger.maximum_value) == (
        'cc-21',
        64 / 127,
        1,
    )
    (alternate,) = trigger.additional_ranges
    assert (alternate.control, alternate.minimum_value, alternate.maximum_value) == (
        'cc-22',
        0,
        32 / 127,
    )
    rejected = exporter.write(compiled.instrument, midi_binding=compiled.binding)
    assert not rejected.complete and '<region>' not in rejected.contents
    written = exporter.write(
        compiled.instrument,
        midi_binding=compiled.binding,
        controller_trigger_response='sfizz_changes',
    )
    assert written.complete
    restored = _compile(
        written.contents,
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert restored.complete and restored.instrument
    assert restored.instrument.body == compiled.instrument.body


@pytest.mark.parametrize('key', [60, -1])
def test_sfizz_controller_sequences_round_trip_with_their_start_rules(key: int) -> None:
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    tracking = '' if key == 60 else 'pitch_keytrack=0 amp_veltrack=0 '
    compiled = _compile(
        f'<region> sample=sample.wav key={key} loop_mode=one_shot '
        f'{tracking}on_locc21=64 seq_length=2 seq_position=2',
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    (slot,) = compiled.instrument.body.slots
    assert slot.trigger.value == ('start' if key == 60 else 'control')
    assert slot.sequence is not None and slot.sequence.position == 2
    assert slot.control_trigger is not None and slot.control_trigger.value_change_only
    if key == 60:
        assert slot.mapping.lowest_key == slot.mapping.highest_key == 60

    written = exporter.write(
        compiled.instrument,
        midi_binding=compiled.binding,
        controller_trigger_response='sfizz_changes',
    )
    assert written.complete, written.unimplemented
    restored = _compile(
        written.contents,
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == compiled.instrument.body


@pytest.mark.parametrize(
    ('extra', 'opcode'),
    [
        ('fil_veltrack=1200', 'on_locc21'),
        ('sw_down=24', 'on_locc21'),
        ('lorand=0.25', 'on_locc21'),
    ],
)
def test_unqualified_mixed_controller_processing_keeps_a_located_diagnostic(
    extra: str,
    opcode: str,
) -> None:
    compiled = _compile(
        '<region> sample=sample.wav key=60 loop_mode=one_shot on_locc21=64 ' + extra,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
        controller_trigger_response='sfizz_changes',
    )
    assert compiled.instrument is None
    assert any(i.location.opcode == opcode for i in compiled.unimplemented)


def test_pitch_wheel_trigger_requires_explicit_zero_bend() -> None:
    result = _compile(
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 '
        'loop_mode=one_shot amp_veltrack=0 on_locc128=64',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
        controller_trigger_response='sfizz_changes',
    )
    assert result.instrument is None
    assert any(
        i.location.opcode == 'on_locc128' and 'disabled pitch bending' in i.reason
        for i in result.unimplemented
    )


@pytest.mark.parametrize('number', [131, 141])
def test_extended_controller_start_without_midi_source_reports_the_opcode(
    number: int,
) -> None:
    opcode = f'on_locc{number}'
    result = _compile(
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 '
        f'loop_mode=one_shot amp_veltrack=0 {opcode}=64',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
        controller_trigger_response='sfizz_changes',
    )
    assert result.instrument is None
    assert any(
        i.location.opcode == opcode and 'no MIDI event binding' in i.reason
        for i in result.unimplemented
    )


def test_mixed_starts_preserve_nonunity_full_note_velocity_gain() -> None:
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    result = _compile(
        '<region> sample=sample.wav key=60 loop_mode=one_shot '
        'on_locc20=64 amp_veltrack=100 amp_velcurve_127=0.75',
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    written = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        controller_trigger_response='sfizz_changes',
    )
    assert written.complete, written.unimplemented
    assert 'amp_velcurve_127=0.75' in written.contents
    restored = _compile(
        written.contents,
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body == result.instrument.body


@pytest.mark.parametrize(
    ('fade', 'canonical_upper'),
    [
        ('xfout_hikey=64 xfout_lokey=65', 'xfout_hikey=64'),
        ('xfout_lovel=64', 'xfout_hivel=127'),
    ],
)
def test_mixed_outgoing_fades_round_trip_their_effective_span(
    fade: str, canonical_upper: str
) -> None:
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    result = _compile(
        '<region> sample=sample.wav lokey=60 hikey=76 loop_mode=one_shot '
        f'on_locc20=64 {fade}',
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert result.complete and result.instrument and result.binding
    written = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        controller_trigger_response='sfizz_changes',
    )
    assert written.complete
    assert canonical_upper in written.contents
    restored = _compile(
        written.contents,
        midi_binding=binding,
        controller_trigger_response='sfizz_changes',
    )
    assert restored.complete and restored.instrument
    assert restored.instrument.body == result.instrument.body


def test_sfizz_channel_pressure_trigger_uses_the_midi_pressure_binding() -> None:
    contents = (
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 '
        'loop_mode=one_shot amp_veltrack=0 on_locc129=64 on_hicc129=127'
    )
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    unsupported = _compile(contents, midi_binding=binding)
    assert unsupported.instrument is None
    assert any(i.location.opcode == 'on_locc129' for i in unsupported.unimplemented)

    result = _compile(
        contents, midi_binding=binding, controller_trigger_response='sfizz_changes'
    )
    assert result.complete and result.instrument and result.binding
    (slot,) = result.instrument.body.slots
    assert slot.control_trigger is not None
    assert slot.control_trigger.control == 'channel-pressure'
    (midi,) = result.binding.body.midi
    assert midi.channel_pressure == 'channel-pressure'
    assert all(c.number != 129 for c in midi.controllers)


@pytest.mark.parametrize(
    ('profile', 'reason'),
    [
        ('portable_message', 'require the sfizz_changes profile'),
        ('sfizz_changes', 'require a playable key range'),
    ],
)
def test_polyphonic_pressure_start_requires_a_playable_key_range(
    profile: str, reason: str
) -> None:
    result = _compile(
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 '
        'loop_mode=one_shot amp_veltrack=0 on_locc130=64',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
        controller_trigger_response=profile,
    )
    assert result.instrument is None
    assert any(
        i.location.opcode == 'on_locc130' and reason in i.reason
        for i in result.unimplemented
    )


@pytest.mark.parametrize('mixed', [False, True])
def test_cc_triggers_keep_binding_requirements_explicit(mixed: bool) -> None:
    result = _compile(
        '<region> sample=sample.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc74=64 on_hicc74=127 '
        'lochan=1 hichan=1 <region> sample=sample.wav lochan=2 hichan=2',
        midi_binding=(
            SfzMidiBindingRequest(
                instrument=ScoreReference(path='instrument.toml'),
                part='main',
                repeated_key_release='newest',
            )
            if mixed
            else None
        ),
    )
    assert result.instrument is not None
    assert result.binding is None
    assert not result.complete
    assert result.instrument.body.slots[0].control_trigger is not None
    assert any(
        i.location.opcode == 'on_locc74' and 'binding' in i.reason
        for i in result.unimplemented
    )


@pytest.mark.parametrize(
    'range_values',
    [
        'on_locc128=0 on_hicc128=127',
        'on_locc74=-2 on_hicc74=127',
        'on_locc74=64 on_hicc74=128',
        'on_locc74=1.5 on_hicc74=127',
        'on_locc74=100 on_hicc74=50',
    ],
)
def test_cc_trigger_rejects_invalid_numbers_and_ranges(range_values: str) -> None:
    with pytest.raises(ValueError):
        _compile(
            '<region> sample=sample.wav key=-1 loop_mode=one_shot '
            f'pitch_keytrack=0 amp_veltrack=0 {range_values}'
        )


def test_sfz_variation_preserves_ranges_and_reproducible_voice_draws() -> None:
    source = (
        '<global> delay_random=0.25 offset_random=100 amp_random=-8 pitch_random=35.5 '
        '<region> sample=sample.wav offset=100 volume=-10 tune=20'
    )
    rejected = _compile(source)
    assert {i.location.opcode for i in rejected.unimplemented} == {
        'delay_random',
        'offset_random',
        'amp_random',
        'pitch_random',
    }
    result = _compile(source, variation_response='portable_seeded')
    assert result.complete and result.instrument is not None
    body = result.instrument.body
    slot = body.slots[0]
    assert slot.processing.volume_db == -14
    assert slot.processing.tuning_cents == 37.75
    assert slot.variation.gain_db == 4
    assert slot.variation.pitch_cents == 17.75
    events = [Trigger(tick=0, ordinal=0, part='main', trigger_id='note', key=60)]
    prepared = trace.prepare(body, events, seed=17)
    assert trace.prepare(body, events, seed=17) == prepared
    assert trace.prepare(body, events, seed=18).actions != prepared.actions
    draw = next(
        a.variation for a in prepared.actions if isinstance(a, trace.VoiceStart)
    )
    assert 0 <= draw.delay_seconds <= 0.25
    assert 0 <= draw.offset_frames <= 100
    assert -18 <= slot.processing.volume_db + draw.gain_db <= -10
    assert 20 <= slot.processing.tuning_cents + draw.pitch_cents <= 55.5
    default_export = exporter.write(result.instrument)
    assert not default_export.complete
    assert 'offset_random=' not in default_export.contents
    exported = exporter.write(result.instrument, variation_response='portable_seeded')
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, variation_response='portable_seeded')
    assert restored.complete and restored.instrument is not None
    assert trace.prepare(restored.instrument.body, events, seed=17) == prepared


def test_sfz_variation_export_diagnoses_unrepresentable_base_and_offset() -> None:
    compiled = _compile('<region> sample=sample.wav offset=47999')
    assert compiled.instrument is not None
    raw = compiled.instrument.model_dump(mode='json')
    slot = raw['body']['slots'][0]
    slot['variation'] = {'offset_frames': 1, 'pitch_cents': 0.125}
    exported = exporter.write(
        SampleInstrumentScore.model_validate(raw), variation_response='portable_seeded'
    )
    assert 'offset_random=' not in exported.contents
    assert 'pitch_random=' not in exported.contents
    assert {i.location.path for i in exported.unimplemented} == {
        'body.slots[0].variation.offset_frames',
        'body.slots[0].variation.pitch_cents',
    }


@pytest.mark.parametrize(
    ('settings', 'opcode'),
    [
        ('offset=47999 offset_random=1', 'offset_random'),
        ('direction=reverse offset_random=1', 'offset_random'),
        ('loop_mode=one_shot delay_random=0.1', 'delay_random'),
        ('delay=90 delay_random=11', 'delay_random'),
        ('trigger=release amp_random=2', 'amp_random'),
    ],
)
def test_sfz_variation_diagnoses_unverified_playback_combinations(
    settings: str, opcode: str
) -> None:
    result = _compile(
        f'<region> sample=sample.wav {settings}', variation_response='portable_seeded'
    )
    assert result.instrument is not None
    assert [i.location.opcode for i in result.unimplemented] == [opcode]


def test_sfz_cc_crossfades_preserve_live_ranges_without_restricting_notes() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    result = _compile(
        '<control> set_cc7=24\n'
        '<global> xf_cccurve=gain xfin_locc7=12 xfin_hicc7=88\n'
        '<region> sample=sample.wav key=60 xfin_hicc7=100 '
        'xfout_locc64=40 xfout_hicc64=120 xfin_locc22=0 xfin_hicc22=127',
        midi_binding=request,
        cc_crossfade_response='portable_ramp',
    )
    assert result.complete and result.instrument is not None
    assert result.binding is not None
    slot = result.instrument.body.slots[0]
    assert not slot.control_conditions
    assert [
        (f.control, str(f.direction), f.start, f.end, f.scope, f.smoothing_seconds)
        for f in slot.crossfades
    ] == [
        ('cc-7', 'in', 12 / 127, 100 / 127, 'part', 0.005),
        ('sustain', 'out', 40 / 127, 120 / 127, 'part', 0.005),
        ('cc-22', 'in', 0, 1, 'part', 0.005),
    ]
    assert result.instrument.body.settings.controls['cc-7'].default == 24 / 127
    assert [c.number for c in result.binding.body.midi[0].controllers] == [64, 7, 22]
    default_export = exporter.write(result.instrument, midi_binding=result.binding)
    assert not default_export.complete
    assert 'xfin_locc7=' not in default_export.contents
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        cc_crossfade_response='portable_ramp',
    )
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents, midi_binding=request, cc_crossfade_response='portable_ramp'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body
    assert restored.binding == result.binding


def test_sfizz_cc_fades_round_trip_effective_power_ranges_and_degenerate_cases() -> (
    None
):
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    result = _compile(
        '<region> sample=sample.wav amp_veltrack=0 xfin_hicc22=127 '
        'xfin_locc64=64 xfout_hicc10=64 xfout_locc23=30 xfout_hicc23=90',
        midi_binding=request,
        cc_crossfade_response='sfizz_endpoints',
    )
    assert result.complete and result.instrument is not None
    assert result.binding is not None
    slot = result.instrument.body.slots[0]
    assert result.instrument.body.settings.controls['cc-10'].default == 0.5
    values = {
        'cc-xfin-22': modulation.SourceValue(value=63 / 127),
        'cc-xfin-64': modulation.SourceValue(value=64 / 127),
        'cc-xfout-10': modulation.SourceValue(value=1),
        'cc-xfout-23': modulation.SourceValue(value=60 / 127),
    }
    assert modulation.evaluate(slot.modulation, values)[0].value == pytest.approx(0.5)
    values['cc-xfin-64'] = modulation.SourceValue(value=63 / 127)
    assert modulation.evaluate(slot.modulation, values)[0].value == 0
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        cc_crossfade_response='sfizz_endpoints',
    )
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents, midi_binding=request, cc_crossfade_response='sfizz_endpoints'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body


@pytest.mark.parametrize(
    ('settings', 'profile', 'bind', 'reason'),
    [
        ('xf_cccurve=gain xfin_hicc22=127', 'portable_ramp', True, 'two explicit'),
        (
            'xf_cccurve=gain xfin_locc22=4 xfin_hicc22=4',
            'portable_ramp',
            True,
            'increasing',
        ),
        ('xfin_locc22=0 xfin_hicc22=127', 'portable_ramp', True, 'power'),
        (
            'xf_cccurve=gain xfin_locc22=0 xfin_hicc22=127',
            'diagnose',
            True,
            'portable_ramp',
        ),
        (
            'xf_cccurve=gain xfin_locc22=0 xfin_hicc22=127',
            'portable_ramp',
            False,
            'binding',
        ),
    ],
)
def test_sfz_cc_crossfade_keeps_located_diagnostics_for_unverified_settings(
    settings: str,
    profile: Literal['diagnose', 'portable_ramp'],
    bind: bool,
    reason: str,
) -> None:
    result = _compile(
        f'<global> {settings}\n<region> sample=sample.wav',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if bind
        else None,
        cc_crossfade_response=profile,
    )
    assert (
        result.instrument is not None and not result.instrument.body.slots[0].crossfades
    )
    assert result.unimplemented
    assert all(
        i.location.line == 1 and reason in i.reason for i in result.unimplemented
    )


@pytest.mark.parametrize(
    ('mask', 'victim'),
    [
        ('', NoteVoiceVictim.quietest_eligible),
        ('note_selfmask=off', NoteVoiceVictim.oldest),
    ],
)
def test_note_polyphony_round_trips_shared_numeric_groups(
    mask: str, victim: NoteVoiceVictim
) -> None:
    source = (
        '<global> off_mode=normal '
        f'<group> group=1 note_polyphony=2 {mask} '
        '<region> sample=sample.wav key=60 hivel=63 '
        f'<group> group=1 note_polyphony=2 {mask} '
        '<region> sample=sample.wav key=60 lovel=64 '
        '<group> group=2 <region> sample=sample.wav key=60 lovel=64'
    )
    unprofiled = _compile(source)
    assert not unprofiled.complete
    compiled = _compile(source, note_polyphony_response='portable_release')
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    (pool,) = compiled.instrument.body.note_voice_pools
    assert pool.maximum_voices == 2 and pool.victim == victim
    assert pool.templates == ['region-1', 'region-2']
    assert not exporter.write(compiled.instrument).complete
    exported = exporter.write(
        compiled.instrument, note_polyphony_response='portable_release'
    )
    assert exported.complete, exported.unimplemented
    assert 'off_mode=normal' in exported.contents
    restored = _compile(exported.contents, note_polyphony_response='portable_release')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.note_voice_pools == [pool]


def test_note_polyphony_export_preserves_each_authored_cutoff_mode() -> None:
    compiled = _compile(
        '<master> note_polyphony=1 '
        '<region> sample=sample.wav key=34 ampeg_release=3 '
        '<region> sample=sample.wav key=35 off_mode=normal ampeg_release=3',
        note_polyphony_response='portable_release',
    )
    assert compiled.complete and compiled.instrument is not None
    assert compiled.fast_note_pool_slots == ['region-1']
    exported = exporter.write(
        compiled.instrument,
        note_polyphony_response='portable_release',
        fast_note_pool_slots=compiled.fast_note_pool_slots,
    )
    assert exported.complete
    restored = _compile(exported.contents, note_polyphony_response='portable_release')
    assert restored.complete
    assert restored.fast_note_pool_slots == compiled.fast_note_pool_slots
    assert [
        next(o.value for o in r.opcodes if o.opcode == 'off_mode')
        for r in parser.parse(exported.contents).regions
    ] == ['fast', 'normal']


@pytest.mark.parametrize(
    ('source', 'gain_db'),
    [
        ('<region> sample=sample.wav volume=3', -4.152148165342576),
        ('<control> set_cc7=127 <region> sample=sample.wav volume=3', 0),
        ('<region> sample=sample.wav volume=3 locc7=10', 0),
    ],
)
def test_sfizz_default_cc7_gain_is_applied_once(source: str, gain_db: float) -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    compiled = _compile(source, midi_binding=request, sfizz_default_cc7_gain=True)
    assert compiled.complete and compiled.instrument is not None
    assert compiled.initial_cc7_gain_db == pytest.approx(gain_db)
    assert compiled.instrument.body.settings.processing.volume_db == pytest.approx(
        gain_db
    )
    assert compiled.instrument.body.slots[0].processing.volume_db == 3
    exported = exporter.write(
        compiled.instrument,
        midi_binding=compiled.binding,
        initial_cc7_gain_db=compiled.initial_cc7_gain_db,
    )
    assert exported.complete
    assert 'volume=3\n' in exported.contents


@pytest.mark.parametrize(
    ('source', 'reason'),
    [
        ('<region> sample=sample.wav key=60 note_polyphony=0', 'must be 1 to 256'),
        (
            '<region> sample=sample.wav key=60 note_polyphony=1 note_selfmask=maybe',
            'must be on or off',
        ),
        (
            '<group> note_polyphony=1 <region> sample=sample.wav key=60 '
            '<region> sample=sample.wav key=60',
            'one pooled region',
        ),
        (
            '<region> sample=sample.wav key=60 note_polyphony=1 off_time=0.1',
            'custom off modes',
        ),
        (
            '<region> sample=sample.wav key=60 note_polyphony=1 '
            '<region> sample=sample.wav key=61',
            'shared limit',
        ),
    ],
)
def test_note_polyphony_reports_unqualified_combinations(
    source: str, reason: str
) -> None:
    result = _compile(source, note_polyphony_response='portable_release')
    assert not result.complete and result.instrument is not None
    assert not result.instrument.body.note_voice_pools
    assert any(reason in d.reason for d in result.unimplemented), result.unimplemented


@pytest.mark.parametrize(
    ('bounds', 'low', 'high'),
    [
        ('lo{kind}=64 hi{kind}=95', 64, 95),
        ('hi{kind}=40', 0, 40),
        ('lo{kind}=110', 110, 127),
    ],
)
@pytest.mark.parametrize('kind', ['chanaft', 'polyaft'])
def test_pressure_limits_round_trip(
    kind: str, bounds: str, low: int, high: int
) -> None:
    source = f'<region> sample=sample.wav key=60 {bounds.format(kind=kind)}'
    missing = _compile(source)
    assert not missing.complete
    assert all('MIDI binding' in issue.reason for issue in missing.unimplemented)
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    result = _compile(source, midi_binding=request)
    assert (
        result.complete and result.instrument is not None and result.binding is not None
    )
    slot = result.instrument.body.slots[0]
    if kind == 'polyaft':
        assert result.binding.body.midi[0].polyphonic_pressure
        assert result.instrument.inputs[0].stream.model_dump()['kinds'] == [
            'trigger',
            'release',
            'control_change',
            'key_pressure',
        ]
        assert slot.key_pressure is not None
        minimum, maximum = slot.key_pressure.minimum, slot.key_pressure.maximum
    else:
        assert result.binding.body.midi[0].channel_pressure == 'channel-pressure'
        (condition,) = slot.control_conditions
        assert condition.control == 'channel-pressure'
        minimum, maximum = condition.minimum_value, condition.maximum_value
    assert (minimum, maximum) == (low / 127, high / 127)
    assert not exporter.write(result.instrument).complete
    output = exporter.write(result.instrument, midi_binding=result.binding)
    assert output.complete, output.unimplemented
    restored = _compile(output.contents, midi_binding=request)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body


@pytest.mark.parametrize(
    ('pedal', 'opcode'),
    [
        ('sostenuto_cc=67', 'sostenuto_cc'),
        ('sostenuto_cc=7', 'sostenuto_cc'),
        ('sostenuto_lo=0', 'sostenuto_lo'),
        ('sustain_cc=65', 'sustain_cc'),
    ],
)
def test_sfz_locates_unrepresentable_shared_pedal_settings(
    pedal: str, opcode: str
) -> None:
    result = _compile(
        '<region> sample=sample.wav key=60\n'
        f'<region> sample=sample.wav key=61 {pedal}\n',
        sostenuto_response='sfizz_default',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert not result.complete
    assert [(i.location.opcode, i.location.line) for i in result.unimplemented] == [
        (opcode, 2)
    ]


def test_sfz_locates_colliding_shared_pedal_controllers() -> None:
    result = _compile(
        '<global> sustain_cc=65 sostenuto_cc=65\n<region> sample=sample.wav',
        sostenuto_response='sfizz_default',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert not result.complete
    assert [i.location.opcode for i in result.unimplemented] == [
        'sustain_cc',
        'sostenuto_cc',
    ]


def _compile(
    text: str,
    output_channels: list[str] | None = None,
    sequence_counter: Literal['reject', 'all_note_ons'] = 'reject',
    polyphony_overflow: PolyphonyOverflow = 'diagnose',
    note_polyphony_response: Literal['diagnose', 'portable_release'] = 'diagnose',
    sample_channels: int = 1,
    midi_binding: SfzMidiBindingRequest | None = None,
    variation_response: Literal['diagnose', 'portable_seeded'] = 'diagnose',
    cc_crossfade_response: CcCrossfadeResponse = 'diagnose',
    controller_trigger_response: Literal[
        'portable_message', 'sfizz_changes'
    ] = 'portable_message',
    sostenuto_response: Literal['diagnose', 'sfizz_default'] = 'diagnose',
    sfizz_default_cc7_gain: bool = False,
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(text),
        name='mapping',
        title='Mapping',
        assets={
            'sample.wav': AudioMetadata(
                channels=sample_channels,
                frames=48000,
                sample_rate=48000,
                encoding='WAV/PCM_16',
                byte_length=96044,
                sha256='0' * 64,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=output_channels or ['mono'],
        sequence_counter=sequence_counter,
        polyphony_overflow=polyphony_overflow,
        note_polyphony_response=note_polyphony_response,
        midi_binding=midi_binding,
        sfizz_default_cc7_gain=sfizz_default_cc7_gain,
        variation_response=variation_response,
        cc_crossfade_response=cc_crossfade_response,
        controller_trigger_response=controller_trigger_response,
        logical_release_response=(
            'sfizz_callback' if sostenuto_response == 'sfizz_default' else 'diagnose'
        ),
        sostenuto_response=sostenuto_response,
    )
