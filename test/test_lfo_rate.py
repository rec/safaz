from fractions import Fraction

import pytest
from ufor import envelfo, modulation
from ufor.interface import ScoreReference
from ufor.samples import processing
from ufor.samples.metadata import AudioMetadata
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import SfzCompileResult, SfzMidiBindingRequest
from safaz.modulators import (
    LfoBeatResponse,
    LfoDepthResponse,
    LfoRateResponse,
    LfoResponse,
)


@pytest.mark.parametrize(
    ('opcodes', 'period', 'fallback', 'phase'),
    [
        ('', '2', Fraction(0), Fraction(1, 4)),
        ('lfo1_freq=3.25 lfo1_phase=0.125', '2.25', Fraction(13, 4), Fraction(3, 8)),
        (
            'lfo1_freq=0 lfo1_wave=6 lfo1_phase=0.375',
            '0.5',
            Fraction(0),
            Fraction(3, 8),
        ),
        (
            'lfo1_freq=3 lfo1_wave=1 lfo1_phase=0.375',
            '2',
            Fraction(3),
            Fraction(3, 8),
        ),
        *(
            (
                f'lfo1_freq=3 lfo1_wave={n} lfo1_phase=0.125',
                '2',
                Fraction(3),
                Fraction(1, 8),
            )
            for n in range(2, 6)
        ),
    ],
)
def test_fixed_numbered_beat_lfo_round_trips_shared_pitch_and_volume(
    opcodes: str,
    period: str,
    fallback: Fraction,
    phase: Fraction,
) -> None:
    result = _compile(
        '<region> sample=a.wav key=60 amp_veltrack=0 '
        f'lfo1_beats={period} lfo1_pitch=-75 lfo1_volume=6 {opcodes}',
        profile='diagnose',
        beat_profile='portable_transport',
        bind_midi=False,
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    slot = result.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, envelfo.LFO)
    assert (body.clock, body.position_driver, body.reset) == (
        'beats',
        'transport',
        'transport',
    )
    assert (body.rate, body.stopped_rate_hz, body.phase) == (
        1 / Fraction(period),
        fallback,
        phase,
    )
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'numbered-lfo-1'
    } == {'amplitude', 'tuning_cents'}

    denied = exporter.write(result.instrument)
    assert not denied.complete and 'lfo1_beats=' not in denied.contents
    written = exporter.write(result.instrument, lfo_beat_response='portable_transport')
    assert written.complete, written.unimplemented
    assert [
        Fraction(line.removeprefix('lfo1_beats='))
        for line in written.contents.splitlines()
        if line.startswith('lfo1_beats=')
    ] == [Fraction(period)]
    restored = _compile(
        written.contents,
        profile='diagnose',
        beat_profile='portable_transport',
        bind_midi=False,
    )
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body == result.instrument.body


@pytest.mark.parametrize(
    ('opcodes', 'offending'),
    [
        ('lfo1_beats=0', 'lfo1_beats'),
        ('lfo1_beats=1001', 'lfo1_beats'),
        ('lfo1_beats=2/3', 'lfo1_beats'),
        ('lfo1_beats_oncc20=2', 'lfo1_beats_oncc20'),
        ('lfo1_beats=2 lfo1_beats_oncc20=2', 'lfo1_beats_oncc20'),
        ('lfo1_beats=2 lfo1_freq_oncc20=2', 'lfo1_freq_oncc20'),
        ('lfo1_beats=2 lfo1_volume_oncc20=2', 'lfo1_volume_oncc20'),
        ('lfo1_beats=2 lfo1_pan_oncc20=2', 'lfo1_pan_oncc20'),
        ('lfo1_beats=2 lfo1_delay=0.1', 'lfo1_delay'),
        ('lfo1_beats=2 lfo1_wave2=0', 'lfo1_wave2'),
        ('lfo1_beats=2 lfo1_wave=12', 'lfo1_wave'),
    ],
)
def test_fixed_numbered_beat_lfo_diagnoses_unsupported_combinations(
    opcodes: str, offending: str
) -> None:
    result = _compile(
        f'<region> sample=a.wav lfo1_freq=3 lfo1_volume=6 {opcodes}',
        profile='portable_step',
        depth_profile='portable_step',
        beat_profile='portable_transport',
    )
    assert not result.complete and result.instrument is not None
    assert {d.location.opcode for d in result.unimplemented} == {offending}
    assert not result.instrument.body.slots[0].envelfos


@pytest.mark.parametrize(
    ('beat_profile', 'wave_profile', 'offending'),
    [
        ('diagnose', 'sfizz_waveforms', 'lfo1_beats'),
        ('portable_transport', 'diagnose', 'lfo1_volume'),
    ],
)
def test_fixed_beat_lfo_requires_explicit_clock_and_waveform_choices(
    beat_profile: LfoBeatResponse,
    wave_profile: LfoResponse,
    offending: str,
) -> None:
    result = _compile(
        '<region> sample=a.wav lfo1_beats=2 lfo1_freq=3 lfo1_volume=6',
        profile='diagnose',
        beat_profile=beat_profile,
        wave_profile=wave_profile,
    )
    assert not result.complete and result.instrument is not None
    assert {d.location.opcode for d in result.unimplemented} == {offending}
    assert not result.instrument.body.slots[0].envelfos


@pytest.mark.parametrize('wave', [0, 1, 6, 7])
def test_beat_lfo_round_trips_signed_amplitude_with_default_stopped_rate(
    wave: int,
) -> None:
    result = _compile(
        f'<region> sample=a.wav amp_veltrack=0 lfo1_beats=2 lfo1_wave={wave} '
        'lfo1_volume=6 lfo1_amplitude=30',
        profile='diagnose',
        beat_profile='portable_transport',
        bind_midi=False,
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    slot = result.instrument.body.slots[0]
    rendered = modulation.evaluate(
        slot.modulation, {'numbered-lfo-1': modulation.SourceValue(value=-1.0)}
    )
    assert rendered[0].value == pytest.approx(-0.3 * 10 ** (-6 / 20))
    written = exporter.write(result.instrument, lfo_beat_response='portable_transport')
    assert written.complete, written.unimplemented
    restored = _compile(
        written.contents,
        profile='diagnose',
        beat_profile='portable_transport',
        bind_midi=False,
    )
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body == result.instrument.body


@pytest.mark.parametrize('volume_base', ['', 'lfo1_volume=0 '])
def test_numbered_lfo_round_trips_independent_pitch_and_volume_depths(
    volume_base: str,
) -> None:
    text = (
        '<region> sample=a.wav key=60 amp_veltrack=0 '
        'lfo1_wave=6 lfo1_freq_oncc20=12 lfo1_pitch=-75 '
        f'lfo1_pitch_oncc21=150 {volume_base}lfo1_volume_oncc22=6'
    )
    result = _compile(text, profile='portable_step', depth_profile='portable_step')
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, envelfo.LFO) and body.depth == 1
    carriers = [r for r in slot.modulation.routes if r.source == 'numbered-lfo-1']
    assert [r.target.parameter for r in carriers] == ['tuning_cents', 'amplitude']
    depths = [p for p in slot.modulation.parameters if p.target.parameter == 'depth']
    assert [p.target.name for p in depths] == [
        'route-numbered-lfo-1',
        'route-numbered-lfo-1-volume',
    ]
    assert [p.default for p in depths] == [-75 / 128, 0]
    controls = [r for r in slot.modulation.routes if r.target.parameter == 'depth']
    assert [r.points[-1].amount for r in controls] == [150 / 128, 6 / 8]
    assert all(
        processing.ControlBinding(name=r.source, control=f'cc-{c}', smoothing=0)
        in slot.bindings
        for r, c in zip(controls, (21, 22), strict=True)
    )

    denied = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert not denied.complete and 'lfo1_pitch=128' not in denied.contents
    restored_text = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
    )
    assert restored_text.complete, restored_text.unimplemented
    assert {
        'lfo1_pitch=-75',
        'lfo1_pitch_oncc21=150',
        'lfo1_volume=0',
        'lfo1_volume_oncc22=6',
    }.issubset(restored_text.contents.splitlines())
    restored = _compile(
        restored_text.contents, profile='portable_step', depth_profile='portable_step'
    )
    assert restored.complete and restored.instrument and restored.binding, (
        restored.unimplemented
    )
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize('wave', [0, 6, 7])
@pytest.mark.parametrize(
    ('base', 'amount'),
    [('', 50), ('lfo1_amplitude=50 ', 0), ('lfo1_amplitude=50 ', 400)],
)
def test_numbered_amplitude_depth_round_trips_multiplicative_factors(
    base: str, amount: int, wave: int
) -> None:
    result = _compile(
        f'<region> sample=a.wav key=60 lfo1_wave={wave} lfo1_freq=12 '
        f'{base}lfo1_amplitude_oncc21={amount} lfo1_amplitude_oncc22=100',
        profile='diagnose',
        depth_profile='portable_step',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    written = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_depth_response='portable_step',
    )
    assert written.complete, written.unimplemented
    assert f'lfo1_amplitude_oncc21={amount}' in written.contents.splitlines()
    restored = _compile(
        written.contents, profile='diagnose', depth_profile='portable_step'
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize(
    ('text', 'profile', 'midi', 'opcodes', 'reason'),
    [
        (
            'lfo1_pitch_oncc21=150',
            'diagnose',
            True,
            {'lfo1_pitch_oncc21'},
            'portable_step',
        ),
        (
            'lfo1_volume_oncc22=6',
            'portable_step',
            False,
            {'lfo1_volume_oncc22'},
            'MIDI',
        ),
        (
            'lfo1_wave=2 lfo1_pitch_oncc21=150',
            'portable_step',
            True,
            {'lfo1_pitch_oncc21'},
            'zero-centered',
        ),
        (
            'lfo1_pitch_oncc21=150 lfo1_pitch_stepcc21=1',
            'portable_step',
            True,
            {'lfo1_pitch_oncc21', 'lfo1_pitch_stepcc21'},
            'plain CC',
        ),
        (
            'lfo1_pan_oncc21=150 lfo1_pan_curvecc21=2',
            'portable_step',
            True,
            {'lfo1_pan_oncc21', 'lfo1_pan_curvecc21'},
            'plain CC',
        ),
    ],
)
def test_numbered_lfo_depth_diagnoses_unsupported_controls(
    text: str,
    profile: LfoDepthResponse,
    midi: bool,
    opcodes: set[str],
    reason: str,
) -> None:
    result = _compile(
        f'<region> sample=a.wav lfo1_freq=12 {text}',
        profile='diagnose',
        depth_profile=profile,
        bind_midi=midi,
    )
    assert {d.location.opcode for d in result.unimplemented} == opcodes
    assert all(reason in d.reason for d in result.unimplemented)


@pytest.mark.parametrize(
    ('base', 'amount', 'bounds'),
    [(0, 12, (0, 12)), (12, -12, (0, 12))],
)
def test_numbered_lfo_rate_round_trips_shared_pitch_and_volume(
    base: int, amount: int, bounds: tuple[int, int]
) -> None:
    result = _compile(
        f'<group> lfo01_freq_oncc10={amount + 1}\n'
        '<region> sample=a.wav key=60 amp_veltrack=0 '
        f'lfo1_freq={base} lfo1_freq_oncc10={amount} lfo1_pitch=40 lfo1_volume=2',
        profile='portable_step',
    )
    assert result.complete and result.instrument is not None and result.binding
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, envelfo.LFO) and body.rate == base
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'numbered-lfo-1'
    } == {'amplitude', 'tuning_cents'}
    parameter = next(
        p for p in slot.modulation.parameters if p.target.parameter == 'rate'
    )
    assert parameter.target.name == 'envelfo-numbered-lfo-1'
    assert parameter.unit == modulation.Unit.hz
    assert (parameter.minimum, parameter.maximum) == bounds
    assert parameter.default == base
    route = next(r for r in slot.modulation.routes if r.target == parameter.target)
    assert route.points == [
        modulation.Point(input=0, amount=0),
        modulation.Point(input=1, amount=amount),
    ]
    assert (
        processing.ControlBinding(
            name=route.source, control='cc-10', smoothing=Fraction(0)
        )
        in slot.bindings
    )
    assert result.instrument.body.settings.controls['cc-10'].default == 0.5

    denied = exporter.write(result.instrument, midi_binding=result.binding)
    assert not denied.complete
    assert 'lfo1_freq_oncc10=' not in denied.contents
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert exported.complete, exported.unimplemented
    assert f'lfo1_freq_oncc10={amount}' in exported.contents
    assert 'set_cc10=' not in exported.contents
    restored = _compile(exported.contents, profile='portable_step')
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize('rate_base', [0, 12])
@pytest.mark.parametrize(
    ('base', 'amount', 'normalized', 'limits'),
    [
        (2, 4, 0.25, (0.25, 0.75)),
        (-2, -4, 0.25, (0.25, 0.75)),
        (-4, 4, 1, (0, 1)),
        (-2, 4, -1, (-1, 1)),
        (2, -4, 1, (-1, 1)),
        (0, 6, 0, (0, 0.75)),
        (3, 40, 3 / 64, (3 / 64, 43 / 64)),
    ],
)
def test_amplfo_depth_cc_round_trips_with_live_rate(
    base: int,
    amount: int,
    normalized: float,
    limits: tuple[float, float],
    rate_base: int,
) -> None:
    result = _compile(
        '<group> amplfo_depth_oncc10=41\n'
        f'<region> sample=a.wav amplfo_freq={rate_base} '
        'amplfo_wave=0 amplfo_freqcc10=4 '
        + (f'amplfo_depth={base} ' if base else '')
        + f'amplfo_depthcc10={amount}',
        profile='portable_step',
        depth_profile='portable_step',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['sfz-amplitude-lfo']
    crosses_zero = limits[0] < 0
    assert isinstance(body, envelfo.LFO)
    assert body.depth == (1 if crosses_zero else normalized)
    parameter = next(
        p for p in slot.modulation.parameters if p.target.parameter == 'depth'
    )
    assert parameter.unit == modulation.Unit.ratio
    assert parameter.target.name == (
        'route-amplitude-lfo' if crosses_zero else 'envelfo-sfz-amplitude-lfo'
    )
    assert (parameter.minimum, parameter.maximum, parameter.default) == (
        *limits,
        normalized,
    )
    assert {r.target.parameter for r in slot.modulation.routes} == {
        'amplitude',
        'rate',
        'depth',
    }
    denied = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert not denied.complete
    assert 'amplfo_depth_oncc10=' not in denied.contents
    output = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
    )
    assert output.complete, output.unimplemented
    assert f'amplfo_depth={base}' in output.contents
    assert f'amplfo_depth_oncc10={amount}' in output.contents
    assert 'amplfo_freq_oncc10=4' in output.contents
    assert f'amplfo_freq={rate_base}' in output.contents
    assert 'set_cc10=' not in output.contents
    restored = _compile(
        output.contents, profile='portable_step', depth_profile='portable_step'
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize(
    ('suffix', 'reason'),
    [
        ('amplfo_wave=3 amplfo_depth_oncc20=4', 'zero-centered'),
        ('amplfo_delay=1 amplfo_depth_oncc20=4', 'without delay or fade'),
        ('amplfo_depth_oncc20=4 amplfo_depth_stepcc20=1', 'no curve'),
    ],
)
def test_amplfo_depth_cc_diagnoses_unrepresentable_shapes(
    suffix: str, reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav amplfo_freq=12 amplfo_depth=2 amplfo_wave=0 ' + suffix,
        profile='diagnose',
        depth_profile='portable_step',
    )
    assert not result.complete and result.instrument
    assert all(reason in d.reason for d in result.unimplemented)
    slot = result.instrument.body.slots[0]
    assert 'sfz-amplitude-lfo' in slot.envelfos
    assert all(p.target.parameter != 'depth' for p in slot.modulation.parameters)


@pytest.mark.parametrize(
    ('base', 'amount', 'authored'),
    [(12, -12, True), (0, 12, True), (0, 12, False)],
    ids=['positive-base', 'zero-base', 'implicit-zero-base'],
)
@pytest.mark.parametrize(
    ('prefix', 'reference', 'target', 'setup'),
    [
        ('amplfo', 'sfz-amplitude-lfo', 'amplitude', ''),
        ('pitchlfo', 'sfz-pitch-lfo', 'tuning_cents', ''),
        ('fillfo', 'sfz-filter-lfo', 'cutoff_hz', 'cutoff=2500 fil_type=lpf_2p'),
    ],
)
def test_legacy_rate_alias_and_modern_spelling_share_a_controller(
    prefix: str,
    reference: str,
    target: str,
    setup: str,
    base: int,
    amount: int,
    authored: bool,
) -> None:
    result = _compile(
        f'<group> {prefix}_freq_oncc10=-100\n'
        f'<region> sample=a.wav {prefix}_depth=3 '
        f'{prefix}_wave=0 {prefix}_freqcc10={amount} {setup}'
        + (f' {prefix}_freq={base}' if authored else ''),
        profile='portable_step',
    )
    assert result.complete and result.instrument is not None and result.binding
    slot = result.instrument.body.slots[0]
    assert reference in slot.envelfos
    assert any(r.target.parameter == target for r in slot.modulation.routes)
    parameter = next(
        p for p in slot.modulation.parameters if p.target.parameter == 'rate'
    )
    assert parameter.target.name == f'envelfo-{reference}'
    assert (parameter.minimum, parameter.maximum, parameter.default) == (0, 12, base)
    assert result.instrument.body.settings.controls['cc-10'].default == 0.5
    output = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert output.complete, output.unimplemented
    assert f'{prefix}_freq={base}' in output.contents
    assert f'{prefix}_freq_oncc10={amount}' in output.contents
    assert 'set_cc10=' not in output.contents
    restored = _compile(output.contents, profile='portable_step')
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize(
    ('profile', 'suffix', 'diagnostic'),
    [
        ('portable_step', '', None),
        ('portable_step', 'amplfo_freq_oncc20=0', None),
        ('portable_step', 'amplfo_freq_oncc20=-1', 'negative'),
        ('portable_step', 'amplfo_freq_oncc20=3 amplfo_freq_smoothcc20=8', 'smoothing'),
        ('diagnose', 'amplfo_freq_oncc20=3', 'lfo_rate_response'),
    ],
)
def test_zero_base_legacy_rate_needs_admitted_positive_motion(
    profile: LfoRateResponse, suffix: str, diagnostic: str | None
) -> None:
    result = _compile(
        '<region> sample=a.wav amplfo_freq=0 amplfo_depth=3 amplfo_wave=3 ' + suffix,
        profile=profile,
    )
    assert result.instrument is not None
    assert not result.instrument.body.slots[0].envelfos
    if diagnostic is None:
        assert result.complete
    else:
        assert not result.complete
        assert all(diagnostic in d.reason for d in result.unimplemented)


def test_zero_base_lfo_rate_export_diagnoses_native_clamping() -> None:
    result = _compile(
        '<region> sample=a.wav amplfo_depth=3 amplfo_wave=0 amplfo_freq_oncc20=4',
        profile='portable_step',
    )
    assert result.complete and result.instrument and result.binding
    document = result.instrument
    slot = document.body.slots[0]
    routes = [
        r.model_copy(
            update={
                'points': [
                    modulation.Point(input=0, amount=0),
                    modulation.Point(input=1, amount=-4),
                ]
            }
        )
        if r.target.parameter == 'rate'
        else r
        for r in slot.modulation.routes
    ]
    modulation_settings = slot.modulation.model_copy(update={'routes': routes})
    body = document.body.model_copy(
        update={'slots': [slot.model_copy(update={'modulation': modulation_settings})]}
    )
    exported = exporter.write(
        document.model_copy(update={'body': body}),
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert not exported.complete
    assert 'amplfo_freq_oncc20=' not in exported.contents


@pytest.mark.parametrize(
    ('suffix', 'scope', 'control'),
    [('chanaft', 'part', 'channel-pressure'), ('polyaft', 'trigger', 'key-pressure')],
)
def test_amplfo_pressure_and_cc_controls_round_trip(
    suffix: str, scope: str, control: str
) -> None:
    result = _compile(
        '<region> sample=a.wav amplfo_wave=0 amplfo_depth=-2 '
        f'amplfo_freq{suffix}=4 amplfo_depth{suffix}=-4 '
        'amplfo_freq_oncc20=8 amplfo_depth_oncc20=-2',
        profile='portable_step',
        depth_profile='portable_step',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    midi = result.binding.body.midi[0]
    assert midi.channel_pressure == (
        'channel-pressure' if suffix == 'chanaft' else None
    )
    assert midi.polyphonic_pressure == (suffix == 'polyaft')
    assert result.instrument.body.settings.key_pressure_control == (
        'key-pressure' if suffix == 'polyaft' else None
    )
    slot = result.instrument.body.slots[0]
    for parameter, maximum in [('rate', 12), ('depth', 1)]:
        item = next(
            p for p in slot.modulation.parameters if p.target.parameter == parameter
        )
        assert item.maximum == maximum
        binding = next(
            b
            for b in slot.bindings
            if isinstance(b, processing.ControlBinding)
            and b.control == control
            and parameter in b.name
        )
        assert not binding.smoothing
        assert (
            modulation.Source(name=binding.name, scope=scope, minimum=0, maximum=1)
            in slot.modulation.sources
        )
    output = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
    )
    assert output.complete, output.unimplemented
    assert f'amplfo_freq{suffix}=4' in output.contents
    assert f'amplfo_depth{suffix}=-4' in output.contents
    restored = _compile(
        output.contents, profile='portable_step', depth_profile='portable_step'
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize('pressure', ['chanaft', 'polyaft'])
@pytest.mark.parametrize(
    ('prefix', 'setup'),
    [('pitchlfo', ''), ('fillfo', 'cutoff=2500 fil_type=lpf_2p')],
)
def test_pitch_and_filter_lfo_pressure_rates_round_trip(
    pressure: str, prefix: str, setup: str
) -> None:
    result = _compile(
        f'<region> sample=a.wav {prefix}_freq=12 {prefix}_wave=0 {prefix}_depth=3 '
        f'{prefix}_freq{pressure}=-4 {setup}',
        profile='portable_step',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    parameter = next(
        p
        for p in result.instrument.body.slots[0].modulation.parameters
        if p.target.parameter == 'rate'
    )
    assert (parameter.minimum, parameter.maximum, parameter.default) == (8, 12, 12)
    output = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert output.complete, output.unimplemented
    assert f'{prefix}_freq{pressure}=-4' in output.contents
    restored = _compile(output.contents, profile='portable_step')
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


@pytest.mark.parametrize(
    ('prefix', 'name', 'target', 'setup'),
    [
        ('pitchlfo', 'pitch-lfo', 'tuning_cents', ''),
        ('fillfo', 'filter-lfo', 'cutoff_hz', 'cutoff=2500 fil_type=lpf_2p'),
    ],
)
@pytest.mark.parametrize(('base', 'amount'), [(0, 600), (-200, -400)])
@pytest.mark.parametrize('control', ['_oncc10', 'polyaft'])
def test_legacy_pitch_and_filter_depth_controls_round_trip(
    prefix: str,
    name: str,
    target: str,
    setup: str,
    base: int,
    amount: int,
    control: str,
) -> None:
    result = _compile(
        f'<region> sample=a.wav {prefix}_wave=0 {prefix}_freq_oncc20=12 '
        f'{prefix}_depth{control}={amount} {setup}'
        + (f' {prefix}_depth={base}' if base else ''),
        profile='portable_step',
        depth_profile='portable_step',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    lfo = slot.envelfos[f'sfz-{name}']
    assert isinstance(lfo, envelfo.LFO) and lfo.depth == abs(base) / 1024
    assert any(
        r.source == name and r.target.parameter == target
        for r in slot.modulation.routes
    )
    output = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
    )
    assert output.complete, output.unimplemented
    assert f'{prefix}_depth{control}={amount}' in output.contents
    restored = _compile(
        output.contents, profile='portable_step', depth_profile='portable_step'
    )
    assert restored.complete and restored.instrument and restored.binding
    assert restored.instrument.body == result.instrument.body
    assert restored.binding.body == result.binding.body


def test_filter_lfo_depth_retains_located_diagnostics_for_out_of_range_cutoff() -> None:
    result = _compile(
        '<region> sample=a.wav cutoff=16000 fil_type=lpf_2p fillfo_wave=0 '
        'fillfo_freq=12 fillfo_depth_oncc20=1200',
        profile='diagnose',
        depth_profile='portable_step',
    )
    assert not result.complete and result.instrument
    assert result.unimplemented[0].location.opcode == 'fillfo_depth_oncc20'
    assert 'unclamped filter range' in result.unimplemented[0].reason
    slot = result.instrument.body.slots[0]
    assert 'sfz-filter-lfo' not in slot.envelfos
    assert not any(p.target.parameter == 'depth' for p in slot.modulation.parameters)


@pytest.mark.parametrize(
    ('suffix', 'reason'),
    [
        ('amplfo_freqcc20=-13', 'negative'),
        ('amplfo_fade=1 amplfo_freq_oncc20=4', 'single wave'),
        ('amplfo_wave=1 amplfo_freq_oncc20=4', 'single wave'),
        (
            'amplfo_freq_oncc20=4 amplfo_freq_smoothcc20=8',
            'no curve, smoothing or step',
        ),
    ],
)
def test_unsupported_legacy_rate_preserves_the_static_lfo(
    suffix: str, reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav amplfo_freq=12 amplfo_depth=3 amplfo_wave=0 ' + suffix,
        profile='portable_step',
    )
    assert not result.complete and result.instrument is not None
    assert all(reason in d.reason for d in result.unimplemented)
    slot = result.instrument.body.slots[0]
    assert 'sfz-amplitude-lfo' in slot.envelfos
    assert not any(p.target.parameter == 'rate' for p in slot.modulation.parameters)


@pytest.mark.parametrize(
    ('suffix', 'opcodes', 'reason'),
    [
        ('lfo1_freq_oncc20=-13', {'lfo1_freq_oncc20'}, 'negative'),
        ('lfo1_freq_oncc128=4', {'lfo1_freq_oncc128'}, '0 to 127'),
        ('lfo1_delay=1 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        ('lfo1_fade=1 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        ('lfo1_wave=1 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        ('lfo1_wave2=0 lfo1_freq_oncc20=4', {'lfo1_freq_oncc20'}, 'single wave'),
        (
            'lfo1_freq_oncc20=4 lfo1_freq_smoothcc20=5',
            {'lfo1_freq_oncc20', 'lfo1_freq_smoothcc20'},
            'no curve, smoothing or step',
        ),
    ],
)
def test_unsupported_numbered_rate_keeps_the_static_lfo(
    suffix: str, opcodes: set[str], reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav key=60 lfo1_freq=12 lfo1_volume=2 ' + suffix,
        profile='portable_step',
    )
    assert not result.complete and result.instrument is not None
    assert {i.location.opcode for i in result.unimplemented} == opcodes
    assert all(reason in i.reason for i in result.unimplemented)
    slot = result.instrument.body.slots[0]
    assert 'numbered-lfo-1' in slot.envelfos
    assert not any(p.target.parameter == 'rate' for p in slot.modulation.parameters)


@pytest.mark.parametrize(
    ('profile', 'bind_midi', 'reason'),
    [
        ('diagnose', True, 'lfo_rate_response'),
        ('portable_step', False, 'MIDI channel binding'),
    ],
)
def test_numbered_rate_requires_a_profile_and_shared_midi_binding(
    profile: LfoRateResponse, bind_midi: bool, reason: str
) -> None:
    result = _compile(
        '<region> sample=a.wav lfo1_freq=12 lfo1_volume=2 lfo1_freq_oncc20=4',
        profile=profile,
        bind_midi=bind_midi,
    )
    assert not result.complete and result.instrument is not None
    assert result.unimplemented[0].location.opcode == 'lfo1_freq_oncc20'
    assert reason in result.unimplemented[0].reason
    assert 'numbered-lfo-1' in result.instrument.body.slots[0].envelfos


def test_numbered_rate_export_diagnoses_native_smoothing() -> None:
    result = _compile(
        '<region> sample=a.wav lfo1_freq=12 lfo1_volume=2 lfo1_freq_oncc20=4',
        profile='portable_step',
    )
    assert result.complete and result.instrument is not None and result.binding
    instrument = result.instrument
    slot = instrument.body.slots[0]
    bindings = [
        b.model_copy(update={'smoothing': Fraction(1, 200)})
        if isinstance(b, processing.ControlBinding)
        else b
        for b in slot.bindings
    ]
    body = instrument.body.model_copy(
        update={'slots': [slot.model_copy(update={'bindings': bindings})]}
    )
    exported = exporter.write(
        instrument.model_copy(update={'body': body}),
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
    )
    assert not exported.complete
    assert 'lfo1_freq_oncc20=' not in exported.contents


@pytest.mark.parametrize('prefix', ['amplfo', 'pitchlfo', 'fillfo'])
def test_legacy_named_pressure_round_trips_as_a_key_local_callback(prefix: str) -> None:
    result = _compile(
        '<region> sample=a.wav fil_type=lpf_2p cutoff=1000 '
        f'{prefix}_wave=0 {prefix}_freq=12 {prefix}_depth=4 '
        f'{prefix}_freqpolyaft=8 {prefix}_depthpolyaft=-12',
        profile='sfizz_callback',
        depth_profile='sfizz_callback',
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    slot = result.instrument.body.slots[0]
    pressure = [b for b in slot.bindings if isinstance(b, processing.ControlBinding)]
    assert len(pressure) == 2
    for binding in pressure:
        assert binding.control == 'key-pressure'
        assert binding.callback == processing.CallbackControlResponse(points=[0.0, 1.0])
        assert any(
            s.name == binding.name and s.scope == 'trigger'
            for s in slot.modulation.sources
        )
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_rate_response='sfizz_callback',
        lfo_depth_response='sfizz_callback',
    )
    assert exported.complete, exported.unimplemented
    assert f'{prefix}_freqpolyaft=8' in exported.contents
    assert f'{prefix}_depthpolyaft=-12' in exported.contents


def test_legacy_named_pressure_callback_diagnoses_release_regions() -> None:
    result = _compile(
        '<region> sample=a.wav trigger=release amplfo_wave=0 amplfo_freq=12 '
        'amplfo_depth=4 amplfo_freqpolyaft=8 amplfo_depthpolyaft=-12',
        profile='sfizz_callback',
        depth_profile='sfizz_callback',
    )
    diagnosed = {
        i.location.opcode for i in result.unimplemented if 'attack region' in i.reason
    }
    assert diagnosed == {'amplfo_freqpolyaft', 'amplfo_depthpolyaft'}


def _compile(
    text: str,
    *,
    profile: LfoRateResponse,
    bind_midi: bool = True,
    depth_profile: LfoDepthResponse = 'diagnose',
    beat_profile: LfoBeatResponse = 'diagnose',
    wave_profile: LfoResponse = 'sfizz_waveforms',
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(text),
        name='lfo-rate',
        title='LFO Rate',
        assets={
            'a.wav': AudioMetadata(
                channels=1,
                frames=48_000,
                sample_rate=48_000,
                encoding='WAV/PCM_16',
                byte_length=96_044,
                sha256='0' * 64,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48_000)),
        output_channels=['left', 'right'],
        amplitude_lfo_response=wave_profile,
        pitch_lfo_response=wave_profile,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        lfo_rate_response=profile,
        lfo_beat_response=beat_profile,
        lfo_depth_response=depth_profile,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        )
        if bind_midi
        else None,
    )
