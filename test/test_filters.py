import json
from fractions import Fraction
from math import log, sin, sinh, tau
from pathlib import Path
from typing import Literal

import pytest
from envelfo import patch
from envelfo.runtime import envelfo_at, initial_envelfo
from pytest_regressions.data_regression import DataRegressionFixture
from ufor import modulation
from ufor.envelfo import Patch
from ufor.interface import ScoreReference
from ufor.samples import processing
from ufor.samples.instrument import SampleInstrumentScore
from ufor.samples.metadata import AudioMetadata
from ufor.segments import Segment
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser, registry
from safaz.flex_envelope import FlexEnvelopeResponse
from safaz.model import (
    InstrumentLocation,
    SfzCompileResult,
    SfzLocation,
    SfzMidiBindingRequest,
)
from safaz.modulators import (
    EqLfoResponse,
    FilterLfoResponse,
    LfoBeatResponse,
    LfoDepthResponse,
    LfoResponse,
)
from safaz.release import TimedChokeResponse


@pytest.mark.parametrize('rate', [44100, 48000, 96000])
def test_static_equalizer_uses_digital_bandwidth_and_round_trips(rate: int) -> None:
    original = _compile(
        '<global> eq1_gain=-12 eq1_type=lshelf eq2_bw=1.5 eq2_gain=6 '
        '<region> sample=audio/glass.wav eq1_bw=0.5 eq2_freq=2500 '
        'eq3_freq=5500 eq3_gain=9 eq3_type=hshelf',
        eq_response='sfizz_rbj',
        rate=rate,
    )
    assert original.complete and original.instrument is not None
    settings = original.instrument.body.slots[0].processing
    assert settings.filter_order == processing.FilterOrder.after_amplitude
    assert [b.response for b in settings.equalizer] == [
        processing.EqualizerResponse.low_shelf,
        processing.EqualizerResponse.peaking,
        processing.EqualizerResponse.high_shelf,
    ]
    for band, frequency, gain, width in zip(
        settings.equalizer, [50, 2500, 5500], [-12, 6, 9], [0.5, 1.5, 1], strict=True
    ):
        omega = tau * frequency / rate
        assert band.frequency_hz == frequency
        assert band.gain_db == gain
        assert band.resonance == pytest.approx(
            1 / (2 * sinh(0.5 * log(2) * width * omega / sin(omega)))
        )
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, eq_response='sfizz_rbj', rate=rate)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].processing == settings


def test_static_equalizer_round_trips_effective_dsp_limits() -> None:
    compiled = _compile(
        '<region> sample=audio/glass.wav eq1_freq=2500 eq1_bw=0.001 eq1_gain=96 '
        'eq2_freq=20000 eq2_bw=4 eq2_gain=-9',
        eq_response='sfizz_rbj',
    )
    assert compiled.complete and compiled.instrument is not None
    settings = compiled.instrument.body.slots[0].processing
    first, second = settings.equalizer
    omega = tau * 2500 / 48000
    assert first.gain_db == 60
    assert first.resonance == pytest.approx(
        1 / (2 * sinh(log(2) * 0.01 * omega / (2 * sin(omega))))
    )
    assert second.resonance == 0.001
    exported = exporter.write(compiled.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, eq_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].processing == settings


def test_velocity_eq_round_trips_inherited_depths_at_constant_octave_width() -> None:
    compiled = _compile(
        '<global> eq1_freq=1200 eq1_type=lshelf eq1_bw=1.3 eq01_veltofreq=850 '
        'eq1_veltogain=9 <region> sample=audio/glass.wav eq1_vel2freq=400 '
        'eq2_gain=3 eq2_freq=2500 eq2_vel2gain=-6',
        eq_response='sfizz_rbj',
    )
    assert compiled.complete and compiled.instrument is not None
    slot = compiled.instrument.body.slots[0]
    first, second = slot.processing.equalizer
    assert first.bandwidth_octaves == 1.3
    assert first.gain_db == 0
    assert second.resonance is not None
    assert [
        r.points[1].amount
        for r in slot.modulation.routes
        if r.target.name.startswith('eq-')
    ] == [400, 9, -6]
    exported = exporter.write(compiled.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, eq_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    result = restored.instrument.body.slots[0]
    assert result.processing.equalizer == slot.processing.equalizer
    assert result.modulation == slot.modulation
    assert result.bindings == slot.bindings


def test_velocity_eq_diagnoses_clipping_and_keeps_independent_gain_route() -> None:
    compiled = _compile(
        '<region> sample=audio/glass.wav eq1_freq=19500 eq1_bw=4 eq1_gain=5 '
        'eq1_vel2freq=500 eq1_vel2gain=12',
        eq_response='sfizz_rbj',
    )
    assert not compiled.complete and compiled.instrument is not None
    slot = compiled.instrument.body.slots[0]
    assert [
        r.target.parameter
        for r in slot.modulation.routes
        if r.target.name.startswith('eq-')
    ] == ['gain_db']
    (issue,) = compiled.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'eq1_vel2freq'


@pytest.mark.parametrize(
    ('settings', 'response', 'message'),
    [
        ('eq1_gain=4', 'diagnose', 'eq_response'),
        ('eq1_gain=4 eq1_type=unknown', 'sfizz_rbj', 'equalizer type'),
        ('eq1_gain=4 eq1_bw=0', 'sfizz_rbj', 'bandwidth'),
        ('eq1_freq=1500 eq2_gain=4', 'sfizz_rbj', 'frequency'),
        ('eq4_gain=4', 'sfizz_rbj', 'bands 1 to 3'),
    ],
)
def test_unverified_eq_retains_located_diagnostics(
    settings: str, response: Literal['diagnose', 'sfizz_rbj'], message: str
) -> None:
    result = _compile(
        f'<global> {settings}\n<region> sample=audio/glass.wav',
        eq_response=response,
    )
    assert result.instrument is not None and not result.complete
    assert not result.instrument.body.slots[0].processing.equalizer
    assert all(
        i.location.line == 1 and message in i.reason for i in result.unimplemented
    )


@pytest.mark.parametrize(
    ('filter_type', 'response'),
    [
        ('lpf_2p', processing.FilterResponse.lowpass),
        ('hpf_2p', processing.FilterResponse.highpass),
        ('bpf_2p', processing.FilterResponse.bandpass),
        ('brf_2p', processing.FilterResponse.notch),
    ],
)
@pytest.mark.parametrize(('resonance', 'q'), [(0, 1), (20, 10), (40, 100)])
def test_static_filters_preserve_response_cutoff_and_resonance(
    filter_type: str, response: processing.FilterResponse, resonance: int, q: int
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav fil_type={filter_type} '
        f'cutoff=2000 resonance={resonance}',
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    assert (
        result.instrument.body.slots[0].processing.filter_order
        == processing.FilterOrder.after_amplitude
    )
    assert result.instrument.body.slots[0].processing.filters == [
        processing.ResonantFilter(
            name='sfz-filter-1', response=response, cutoff_hz=2000, q=q
        )
    ]
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, filter_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    assert (
        restored.instrument.body.slots[0].processing
        == result.instrument.body.slots[0].processing
    )


def test_filter_import_requires_explicit_response_acceptance() -> None:
    result = _compile('<region> sample=audio/glass.wav cutoff=1000')
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == []
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location == SfzLocation(
        header='region', opcode='cutoff', line=1, column=33
    )
    assert 'filter_response="sfizz_rbj"' in result.unimplemented[0].reason


def test_filter_conformance_preserves_inheritance_and_serial_order() -> None:
    result = _compile(
        Path('conformance/filters.sfz').read_text(), filter_response='sfizz_rbj'
    )
    assert result.complete
    assert result.instrument is not None
    assert all(
        s.processing.filter_order == processing.FilterOrder.after_amplitude
        for s in result.instrument.body.slots
    )
    expected = json.loads(Path('conformance/filters.json').read_text())
    assert [
        [f.model_dump(mode='json') for f in s.processing.filters]
        for s in result.instrument.body.slots
    ] == expected
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, filter_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    assert [s.processing for s in restored.instrument.body.slots] == [
        s.processing for s in result.instrument.body.slots
    ]


def test_export_flattens_shared_filter_after_the_region_filter() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav fil_type=hpf_2p cutoff=200 '
        'fil2_type=brf_2p cutoff2=1000 resonance2=7',
        filter_response='sfizz_rbj',
    )
    assert result.complete and result.instrument is not None
    raw = result.instrument.model_dump(mode='json')
    local = raw['body']['slots'][0]['processing']['filters']
    raw['body']['settings']['processing'].update(
        filters=[local.pop()], filter_order='after_amplitude'
    )
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, filter_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    assert (
        restored.instrument.body.slots[0].processing.filters
        == result.instrument.body.slots[0].processing.filters
    )


def test_second_filter_retains_settings_with_implicit_first_filter_diagnosed() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff2=1000', filter_response='sfizz_rbj'
    )
    assert not result.complete
    assert result.instrument is not None
    assert any(
        'filter 1 has no explicit cutoff' in f.reason for f in result.unimplemented
    )
    assert result.instrument.body.slots[0].processing.filters == [
        processing.ResonantFilter(
            name='sfz-filter-2',
            response=processing.FilterResponse.lowpass,
            cutoff_hz=1000,
            q=1,
        )
    ]


def test_declared_filter_without_cutoff_remains_diagnosed() -> None:
    result = _compile('<region> sample=audio/glass.wav fil_type=hpf_2p resonance=20')
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == []
    assert 'player initialization differs' in result.unimplemented[0].reason


@pytest.mark.parametrize('cutoff', [0, 0.5, 20_001, 24_000])
def test_unverified_cutoff_boundaries_are_diagnosed_without_clamping(
    cutoff: float,
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav cutoff={cutoff}',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == []
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location.opcode == 'cutoff'


@pytest.mark.parametrize('cutoff', [1, 20_000])
def test_verified_cutoff_endpoints_import_without_clamping(cutoff: int) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav cutoff={cutoff}',
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters[0].cutoff_hz == cutoff


@pytest.mark.parametrize(('cutoff', 'imported'), [(7992, True), (7993, False)])
def test_cutoff_bounds_follow_output_rate_instead_of_asset_rate(
    cutoff: int, imported: bool
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav cutoff={cutoff}',
        filter_response='sfizz_rbj',
        rate=16_000,
    )
    assert result.complete == imported
    assert result.instrument is not None
    assert len(result.instrument.body.slots[0].processing.filters) == int(imported)


@pytest.mark.parametrize('filter_type', ['lpf_1p', 'lpf_4p', 'lpf_2p_sv', 'unknown'])
def test_unsupported_filter_type_does_not_replace_a_supported_serial_filter(
    filter_type: str,
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav fil_type={filter_type} cutoff=1000 '
        'fil2_type=hpf_2p cutoff2=250',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    assert [f.name for f in result.instrument.body.slots[0].processing.filters] == [
        'sfz-filter-2'
    ]
    assert len(result.unimplemented) == 1
    assert any(f.location.opcode == 'fil_type' for f in result.unimplemented)


@pytest.mark.parametrize('opcode', ['cutoff_oncc1', 'fil_random', 'fileg_depth'])
def test_unsupported_modulation_retains_only_the_static_filter(opcode: str) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav cutoff=1000 {opcode}=1200',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    assert len(result.instrument.body.slots[0].processing.filters) == 1
    assert len(result.unimplemented) == 1
    assert any(f.location.opcode == opcode for f in result.unimplemented)


@pytest.mark.parametrize(
    'opcodes',
    [
        'cutoff=-1',
        'cutoff=nan',
        'cutoff=inf',
        'resonance=-1',
        'resonance=41',
        'resonance=nan',
        'resonance2=inf',
        'cutoff2=oops',
    ],
)
def test_malformed_filter_values_fail_explicitly(opcodes: str) -> None:
    with pytest.raises(ValueError, match='cutoff|resonance'):
        _compile(f'<region> sample=audio/glass.wav {opcodes}')


@pytest.mark.parametrize(
    'opcode',
    [
        'fil_type',
        'cutoff',
        'resonance',
        'fil2_type',
        'cutoff2',
        'resonance2',
        'fil_keytrack',
        'fil_keycenter',
        'fil2_keytrack',
        'fil2_keycenter',
    ],
)
def test_static_filter_catalog_requires_explicit_player_semantics(opcode: str) -> None:
    assert registry.opcode_support(opcode)[0] == registry.Support.ambiguous


def test_filter_key_tracking_conformance_preserves_inheritance_and_shared_key(
    data_regression: DataRegressionFixture,
) -> None:
    result = _compile(
        Path('conformance/filter-key-tracking.sfz').read_text(),
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    rows = []
    for slot in result.instrument.body.slots:
        assert [b.name for b in slot.bindings if b.kind == 'key'] == ['key']
        for key in range(slot.mapping.lowest_key, slot.mapping.highest_key + 1):
            evaluated = {
                v.target.name: v.value
                for v in modulation.evaluate(
                    slot.modulation,
                    {
                        s.name: modulation.SourceValue(
                            value=key if s.name == 'key' else 1
                        )
                        for s in slot.modulation.sources
                    },
                )
                if v.target.parameter == 'cutoff_hz'
            }
            rows.append(
                {
                    'slot': slot.name,
                    'key': key,
                    'cutoff_hz': {
                        f.name: evaluated.get(f'filter-{f.name}', f.cutoff_hz)
                        for f in slot.processing.filters
                    },
                }
            )
    data_regression.check(rows)
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, filter_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    assert [s.modulation for s in restored.instrument.body.slots] == [
        s.modulation for s in result.instrument.body.slots
    ]


@pytest.mark.parametrize('index', [1, 2])
@pytest.mark.parametrize(
    ('tracking', 'ratio'), [(0, 1), (100, 2 ** (1 / 12)), (1200, 2)]
)
def test_filter_key_tracking_uses_default_center_and_exact_note_ratio(
    index: int,
    tracking: int,
    ratio: float,
) -> None:
    prefix = 'fil' if index == 1 else 'fil2'
    result = _compile(
        f'<region> sample=audio/glass.wav key=61 cutoff=1000 cutoff2=1000 '
        f'{prefix}_keytrack={tracking}',
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    parameters = modulation.evaluate(
        slot.modulation,
        {
            s.name: modulation.SourceValue(value=61 if s.name == 'key' else 1)
            for s in slot.modulation.sources
        },
    )
    cutoffs = {
        v.target.name: v.value for v in parameters if v.target.parameter == 'cutoff_hz'
    }
    assert cutoffs.get(f'filter-sfz-filter-{index}', 1000) == 1000 * ratio


@pytest.mark.parametrize(
    ('keys', 'cutoff', 'rate', 'supported'),
    [
        ('key=61', 4000, 48_000, True),
        ('key=61', 4000, 16_000, False),
        ('lokey=59 hikey=61', 10_000, 48_000, True),
        ('lokey=59 hikey=62', 10_000, 48_000, False),
        ('key=60', 1, 48_000, True),
        ('lokey=59 hikey=60', 1, 48_000, False),
    ],
)
def test_tracked_cutoff_checks_only_playable_keys_at_output_rate(
    keys: str,
    cutoff: int,
    rate: int,
    supported: bool,
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav {keys} cutoff={cutoff} fil_keytrack=1200',
        filter_response='sfizz_rbj',
        rate=rate,
    )
    assert result.complete == supported
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert slot.processing.filters[0].cutoff_hz == cutoff
    assert (
        any(r.target.parameter == 'cutoff_hz' for r in slot.modulation.routes)
        == supported
    )
    if not supported:
        issue = result.unimplemented[0]
        assert issue.location.opcode == 'fil_keytrack'
        assert 'playable key' in issue.reason
        assert len(result.unimplemented) == 1


@pytest.mark.parametrize('tracking', [-100, 1201])
def test_unverified_filter_key_tracking_retains_static_filter(tracking: int) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav key=60 cutoff=1000 fil_keytrack={tracking}',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters[0].cutoff_hz == 1000
    assert len(result.unimplemented) == 1
    assert '0-1200' in result.unimplemented[0].reason


@pytest.mark.parametrize(
    'opcodes',
    [
        'fil_keytrack=nan',
        'fil2_keytrack=1.5',
        'fil_keycenter=128',
        'fil2_keycenter=oops',
    ],
)
def test_malformed_filter_key_tracking_fails_explicitly(opcodes: str) -> None:
    with pytest.raises(ValueError, match='fil.*key'):
        _compile(f'<region> sample=audio/glass.wav {opcodes}')


def test_filter_key_tracking_requires_imported_static_response() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=60 cutoff=1000 fil_keytrack=100'
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == []
    assert not any(
        r.target.parameter == 'cutoff_hz'
        for r in result.instrument.body.slots[0].modulation.routes
    )
    assert 'filter_response' in result.unimplemented[0].reason


def test_unsupported_tracking_keeps_other_filter_and_preprocessed_location() -> None:
    result = _compile(
        '#define $BAD -100\n<global> fil_keytrack=$BAD\n'
        '<region> sample=audio/glass.wav key=61 cutoff=1000 cutoff2=1000 '
        'fil2_keytrack=100',
        filter_response='sfizz_rbj',
    )
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert len(slot.processing.filters) == 2
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location == SfzLocation(
        header='global',
        opcode='fil_keytrack',
        line=2,
        column=10,
    )
    assert [
        r.target.name
        for r in slot.modulation.routes
        if r.target.parameter == 'cutoff_hz'
    ] == ['filter-sfz-filter-2']


@pytest.mark.parametrize('prefix', ['fil', 'fil2'])
def test_tracking_without_explicit_cutoff_remains_diagnosed(prefix: str) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav key=60 {prefix}_keytrack=100',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == []
    assert any('no explicit cutoff' in f.reason for f in result.unimplemented)


def test_controller_filter_tracking_is_diagnosed_without_note_binding() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc1=1 on_hicc1=127 '
        'cutoff=1000 fil_keytrack=100',
        filter_response='sfizz_rbj',
    )
    assert result.instrument is not None
    assert not result.complete
    slot = result.instrument.body.slots[0]
    assert slot.processing.filters[0].cutoff_hz == 1000
    assert not any(b.kind == 'key' for b in slot.bindings)
    assert any(
        f.location.opcode == 'fil_keytrack' and 'note key' in f.reason
        for f in result.unimplemented
    )


@pytest.mark.parametrize('depth', [-9600, -1200, 0, 1200, 9600])
@pytest.mark.parametrize('velocity', [0, 0.137, 0.5, 1])
def test_filter_velocity_tracks_continuously_in_both_directions(
    depth: int, velocity: float
) -> None:
    base = 256 if depth == -9600 else 64
    result = _compile(
        f'<region> sample=audio/glass.wav key=60 cutoff={base} fil_veltrack={depth}',
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    values = {
        s.name: modulation.SourceValue(value=velocity if s.name == 'velocity' else 60)
        for s in slot.modulation.sources
    }
    observed = modulation.evaluate(slot.modulation, values)
    cutoff = next(
        (v.value for v in observed if v.target.parameter == 'cutoff_hz'), base
    )
    assert cutoff == pytest.approx(base * 2 ** (depth * velocity / 1200))
    assert sum(b.kind == 'velocity' for b in slot.bindings) == 1
    tracked = [r for r in slot.modulation.routes if r.target.parameter == 'cutoff_hz']
    assert len(tracked) == (depth != 0)
    if tracked:
        assert tracked[0].interpolation == modulation.Interpolation.exponential


@pytest.mark.parametrize(('first', 'second'), [(-9600, 9600), (713, -487), (0, -1200)])
def test_filter_velocity_export_recreates_both_cutoff_routes(
    first: int, second: int
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=60 cutoff=320 cutoff2=32 '
        f'fil_veltrack={first} fil2_veltrack={second}',
        filter_response='sfizz_rbj',
        rate=44100,
    )
    assert result.complete and result.instrument is not None
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert 'fil2_veltrack=' + str(second) in exported.contents
    if first:
        assert 'fil_veltrack=' + str(first) in exported.contents
    else:
        assert 'fil_veltrack=' not in exported.contents
    restored = _compile(exported.contents, filter_response='sfizz_rbj', rate=44100)
    assert restored.complete and restored.instrument is not None
    before, after = result.instrument.body.slots[0], restored.instrument.body.slots[0]
    assert after.processing == before.processing
    assert after.modulation == before.modulation
    assert after.bindings == before.bindings


@pytest.mark.parametrize(
    'tracking',
    [
        'key=60 fil_keytrack=100 fil_keycenter=60 fil2_keytrack=77 fil2_keycenter=59',
        'lokey=59 hikey=62 fil_keytrack=713 fil_keycenter=66 fil2_keytrack=1200',
    ],
)
def test_filter_export_round_trips_key_and_velocity_tracking(tracking: str) -> None:
    original = _compile(
        '<region> sample=audio/glass.wav cutoff=800 cutoff2=640 '
        f'fil_veltrack=933 fil2_veltrack=-1200 {tracking}',
        filter_response='sfizz_rbj',
    )
    assert original.complete and original.instrument is not None
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, filter_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    before, after = original.instrument.body.slots[0], restored.instrument.body.slots[0]
    assert after.processing == before.processing
    assert after.modulation == before.modulation
    assert after.bindings == before.bindings


@pytest.mark.parametrize('rate', [44100, 48000])
def test_filter_lfo_export_round_trips_with_key_and_velocity_tracking(
    rate: int,
) -> None:
    original = _compile(
        '<region> sample=audio/glass.wav lokey=60 hikey=62 cutoff=1000 '
        'fil_keytrack=100 fil_veltrack=-713 fillfo_freq=2.331 '
        'fillfo_depth=-783.4 fillfo_delay=0.00005 fillfo_fade=0.234',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
        rate=rate,
    )
    assert original.complete and original.instrument is not None
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
        rate=rate,
    )
    assert restored.complete and restored.instrument is not None
    before, after = original.instrument.body.slots[0], restored.instrument.body.slots[0]
    assert after.processing == before.processing
    assert after.modulation == before.modulation
    assert after.bindings == before.bindings
    assert after.envelfos == before.envelfos


@pytest.mark.parametrize('trigger', ['release', 'release_key'])
def test_release_region_filter_keyboard_tracking_round_trips(trigger: str) -> None:
    original = _compile(
        f'<region> sample=audio/glass.wav lokey=60 hikey=65 trigger={trigger} '
        'cutoff=1000 fil_keytrack=100 fil_keycenter=61',
        filter_response='sfizz_rbj',
    )
    assert original.complete and original.instrument is not None
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, filter_response='sfizz_rbj')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0] == original.instrument.body.slots[0]


@pytest.mark.parametrize('change', ['fractional', 'linear', 'bounds'])
def test_filter_velocity_export_diagnoses_unrepresentable_routes(change: str) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=60 cutoff=1000 fil_veltrack=1200 '
        'cutoff2=500 fil2_veltrack=-1200',
        filter_response='sfizz_rbj',
    )
    assert result.complete and result.instrument is not None
    raw = result.instrument.model_dump(mode='json')
    routing = raw['body']['slots'][0]['modulation']
    first_route = next(
        r
        for r in routing['routes']
        if r['source'] == 'velocity' and r['target']['name'] == 'filter-sfz-filter-1'
    )
    if change == 'fractional':
        ratio = 2 ** (1200.5 / 1200)
        first_route['points'][1]['amount'] = ratio
        parameter = next(
            p for p in routing['parameters'] if p['target'] == first_route['target']
        )
        parameter['maximum'] = 1000 * ratio
    elif change == 'linear':
        first_route['interpolation'] = 'linear'
    else:
        parameter = next(
            p for p in routing['parameters'] if p['target'] == first_route['target']
        )
        parameter['maximum'] *= 1.1
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert not exported.complete
    assert 'fil_veltrack=' not in exported.contents
    assert 'cutoff=1000' in exported.contents
    assert 'fil2_veltrack=-1200' in exported.contents
    index = routing['routes'].index(first_route)
    assert any(
        i.location.path == f'body.slots[0].modulation.routes[{index}]'
        for i in exported.unimplemented
    )


def test_filter_velocity_conformance_preserves_inheritance_and_combined_cutoffs(
    data_regression: DataRegressionFixture,
) -> None:
    result = _compile(
        Path('conformance/filter-velocity-tracking.sfz').read_text(),
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    observed = []
    for slot in result.instrument.body.slots:
        for key in range(slot.mapping.lowest_key, slot.mapping.highest_key + 1):
            for velocity in (0, 0.5, 1):
                values = {
                    s.name: modulation.SourceValue(
                        value=key if s.name == 'key' else velocity
                    )
                    for s in slot.modulation.sources
                }
                cutoffs = {
                    v.target.name: round(v.value, 8)
                    for v in modulation.evaluate(slot.modulation, values)
                    if v.target.parameter == 'cutoff_hz'
                }
                observed.append(
                    {
                        'slot': slot.name,
                        'key': key,
                        'velocity': velocity,
                        'cutoffs': cutoffs,
                    }
                )
        assert sum(b.kind == 'velocity' for b in slot.bindings) == 1
    data_regression.check(observed)


@pytest.mark.parametrize('cutoff,depth,key', [(6000, 1200, 61), (2, -1200, 59)])
def test_combined_tracking_outside_bounds_diagnoses_both_and_retains_static(
    cutoff: int,
    depth: int,
    key: int,
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav key={key} cutoff={cutoff} '
        f'fil_keytrack=1200 fil_veltrack={depth}',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert slot.processing.filters[0].cutoff_hz == cutoff
    assert not any(r.target.parameter == 'cutoff_hz' for r in slot.modulation.routes)
    assert {f.location.opcode for f in result.unimplemented} == {
        'fil_keytrack',
        'fil_veltrack',
    }
    assert all('Combined' in f.reason for f in result.unimplemented)


@pytest.mark.parametrize(
    'declaration',
    [
        'fil_veltrack=9601',
        'fil_veltrack=-9601',
        'fil_veltrack=1200 trigger=release',
        'fil_veltrack=1200 trigger=release_key',
    ],
)
def test_unverified_velocity_tracking_retains_valid_keyboard_tracking(
    declaration: str,
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=60 cutoff=1000 fil_keytrack=100 '
        + declaration,
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    tracked = [
        r
        for r in result.instrument.body.slots[0].modulation.routes
        if r.target.parameter == 'cutoff_hz'
    ]
    assert [r.source for r in tracked] == ['key']
    assert any(f.location.opcode == 'fil_veltrack' for f in result.unimplemented)


@pytest.mark.parametrize('prefix', ['fil', 'fil2'])
def test_malformed_filter_velocity_fails_explicitly(prefix: str) -> None:
    with pytest.raises(ValueError, match=f'{prefix}_veltrack must be an integer'):
        _compile(
            f'<region> sample=audio/glass.wav {prefix}_veltrack=1.5',
            filter_response='sfizz_rbj',
        )


def test_controller_filter_velocity_remains_diagnosed() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc1=1 on_hicc1=127 '
        'cutoff=1000 fil_veltrack=1200',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert not any(b.kind == 'velocity' for b in slot.bindings)
    assert any(
        f.location.opcode == 'fil_veltrack' and 'controller-trigger' in f.reason
        for f in result.unimplemented
    )


@pytest.mark.parametrize('rate,cutoff,depth', [(2000, 600, 1200), (48000, 1, -1200)])
def test_velocity_cutoff_bounds_include_output_rate_and_lower_limit(
    rate: int,
    cutoff: int,
    depth: int,
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav cutoff={cutoff} fil_veltrack={depth}',
        filter_response='sfizz_rbj',
        rate=rate,
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters[0].cutoff_hz == cutoff
    assert any(
        f.location.opcode == 'fil_veltrack' and 'unclamped' in f.reason
        for f in result.unimplemented
    )


@pytest.mark.parametrize('depth', [-1200, -333.5, 333.5, 1200])
@pytest.mark.parametrize('profile', ['sfizz_triangle', 'sfizz_parabolic'])
def test_filter_lfo_starts_zero_rising_and_maps_signed_depth(
    depth: float, profile: FilterLfoResponse
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 '
        f'fillfo_freq=2 fillfo_depth={depth}',
        filter_response='sfizz_rbj',
        filter_lfo_response=profile,
    )
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    oscillator = slot.envelfos['sfz-filter-lfo']
    for at, triangle in [
        (Fraction(0), 0),
        (Fraction(1, 16), 0.5),
        (Fraction(1, 8), 1),
        (Fraction(1, 4), 0),
        (Fraction(3, 8), -1),
        (Fraction(1, 2), 0),
    ]:
        if isinstance(oscillator, Patch):
            signal = patch.advance_patch(
                oscillator,
                patch.initial_patch(oscillator, Fraction(0)),
                at,
                next_delivery=at + 1,
            ).values['signal']
            expected = triangle * (2 - abs(triangle))
        else:
            signal = envelfo_at(
                oscillator, initial_envelfo(oscillator, Fraction(0)), at
            ).value
            expected = triangle
        assert signal == pytest.approx(expected)
        values = {
            s.name: modulation.SourceValue(
                value=signal if s.name == 'filter-lfo' else 1,
            )
            for s in slot.modulation.sources
        }
        cutoff = next(
            v.value
            for v in modulation.evaluate(slot.modulation, values)
            if v.target.parameter == 'cutoff_hz'
        )
        assert cutoff == pytest.approx(1000 * 2 ** (depth * expected / 1200))
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_lfo_response=profile,
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize(
    ('wave', 'early', 'middle'),
    [
        (0, 0.5, 0),
        (1, 0.75, 0),
        (2, 1, 1),
        (3, 1, 0),
        (4, 1, 0),
        (5, 0, 0),
        (6, -0.75, 0),
        (7, 0.75, 0),
    ],
)
def test_sfizz_explicit_lfo_waveforms_preserve_signal_and_round_trip(
    wave: int, early: float, middle: float
) -> None:
    result = _compile(
        f'<global> fillfo_wave={wave}\n'
        '<region> sample=audio/glass.wav cutoff=1000 fillfo_freq=2 fillfo_depth=600',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
    )
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['sfz-filter-lfo']
    for time, expected in [(Fraction(1, 16), early), (Fraction(1, 4), middle)]:
        if isinstance(body, Patch):
            value = patch.advance_patch(
                body,
                patch.initial_patch(body, Fraction(0)),
                time,
                next_delivery=time + 1,
            ).values['signal']
        else:
            value = envelfo_at(body, initial_envelfo(body, Fraction(0)), time).value
        assert value == pytest.approx(expected)
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == slot.envelfos


def test_sfizz_explicit_pitch_and_amplitude_waves_round_trip() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav pitchlfo_freq=2 pitchlfo_depth=-30 '
        'pitchlfo_wave=4 amplfo_freq=3 amplfo_depth=3 amplfo_wave=7',
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert result.complete and result.instrument is not None
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert 'pitchlfo_wave=4' in exported.contents
    assert 'amplfo_wave=7' in exported.contents
    restored = _compile(
        exported.contents,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert (
        restored.instrument.body.slots[0].envelfos
        == result.instrument.body.slots[0].envelfos
    )


@pytest.mark.parametrize(
    ('profile', 'wave'), [('sfizz_parabolic', 3), ('sfizz_waveforms', 12)]
)
def test_sfizz_unselected_waveform_diagnoses_inherited_opcode(
    profile: FilterLfoResponse,
    wave: int,
) -> None:
    result = _compile(
        f'<global> fillfo_wave={wave}\n'
        '<region> sample=audio/glass.wav cutoff=1000 fillfo_freq=2 fillfo_depth=600',
        filter_response='sfizz_rbj',
        filter_lfo_response=profile,
    )
    assert result.instrument is not None
    assert not result.instrument.body.slots[0].envelfos
    assert len(result.unimplemented) == 1
    location = result.unimplemented[0].location
    assert isinstance(location, SfzLocation)
    assert location.opcode == 'fillfo_wave' and location.line == 1


@pytest.mark.parametrize('fade', [0, 0.01, 0.3])
def test_seeded_sample_hold_round_trips_all_legacy_lfo_targets(fade: float) -> None:
    settings = ' '.join(
        f'{p}_freq=4.5 {p}_depth={d} {p}_fade={fade} {p}_wave=12'
        for p, d in [('fillfo', 100), ('pitchlfo', -30), ('amplfo', 3)]
    )
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 ' + settings,
        filter_response='sfizz_rbj',
        filter_lfo_response='portable_seeded',
        pitch_lfo_response='portable_seeded',
        amplitude_lfo_response='portable_seeded',
    )
    assert result.complete and result.instrument is not None
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('_wave=12') == 3
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_lfo_response='portable_seeded',
        pitch_lfo_response='portable_seeded',
        amplitude_lfo_response='portable_seeded',
    )
    assert restored.complete and restored.instrument is not None
    assert (
        restored.instrument.body.slots[0].envelfos
        == result.instrument.body.slots[0].envelfos
    )


def test_numbered_pitch_lfos_preserve_phase_inheritance_and_combination() -> None:
    text = (
        '<global> lfo2_freq=4 lfo2_phase=0.25 lfo2_pitch=50 lfo4_wave=0\n'
        '<group> lfo4_wave1=7 lfo4_freq=8 lfo4_phase=0.125 '
        'lfo4_pitch=-80 lfo4_delay=0.01\n'
        '<region> sample=audio/glass.wav lfo4_freq=2 lfo4_wave=1 '
        'lfo5_wave=7 lfo5_phase=0.25 lfo5_pitch=60 amp_veltrack=0 '
        'pitchlfo_freq=2 pitchlfo_depth=10'
    )
    result = _compile(text, pitch_lfo_response='sfizz_waveforms')
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    at = Fraction(1, 100)
    values = {}
    for binding in slot.bindings:
        assert isinstance(binding, processing.GeneratorBinding)
        generator = slot.envelfos[binding.reference]
        if isinstance(generator, Patch):
            value = patch.advance_patch(
                generator,
                patch.initial_patch(generator, Fraction(0)),
                at,
                next_delivery=at + 1,
            ).values['signal']
        else:
            value = envelfo_at(
                generator, initial_envelfo(generator, Fraction(0)), at
            ).value
        values[binding.name] = modulation.SourceValue(value=value)
    tuning = next(
        v.value
        for v in modulation.evaluate(slot.modulation, values)
        if v.target.parameter == 'tuning_cents'
    )
    assert tuning == pytest.approx(0.84 * 50 - 0.75 * 80 + 0.5 * 60 + 0.1536 * 10)
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert 'lfo4_wave=1' in exported.contents
    assert 'lfo5_freq=0' in exported.contents
    restored = _compile(exported.contents, pitch_lfo_response='sfizz_waveforms')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == slot.envelfos
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_numbered_pitch_lfo_requires_waveform_opt_in() -> None:
    result = _compile(
        '<global> lfo2_freq=4 lfo2_pitch=50\n<region> sample=audio/glass.wav',
    )
    assert result.instrument is not None
    assert not result.instrument.body.slots[0].envelfos
    assert len(result.unimplemented) == 1
    location = result.unimplemented[0].location
    assert isinstance(location, SfzLocation)
    assert location.opcode == 'lfo2_pitch' and location.line == 1


def test_numbered_pitch_and_volume_share_wave_and_round_trip_with_legacy_gain() -> None:
    text = (
        '<global> lfo3_freq=10 lfo3_wave=1 lfo3_phase=0.125 lfo3_volume=-50\n'
        '<region> sample=audio/glass.wav lfo3_pitch=40 lfo1_volume=4 '
        'lfo1_phase=0.125 amplfo_freq=2 amplfo_depth=3 volume=-3'
    )
    original = _compile(
        text,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    assert set(slot.envelfos) == {
        'sfz-amplitude-lfo',
        'numbered-lfo-1',
        'numbered-lfo-3',
    }
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'numbered-lfo-3'
    } == {'tuning_cents', 'amplitude'}
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('lfo3_freq=') == 1
    assert 'lfo3_volume=-50' in exported.contents
    restored = _compile(
        exported.contents,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == slot.envelfos
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize(
    ('wave', 'depth'), [(3, 0), (3, 62.5), (0, 62.5), (1, 62.5), (6, 62.5), (7, 62.5)]
)
def test_numbered_linear_amplitude_round_trips_alongside_volume(
    wave: int, depth: float
) -> None:
    original = _compile(
        '<region> sample=audio/glass.wav amp_veltrack=0 '
        f'lfo1_freq=5 lfo1_wave={wave} lfo1_amplitude={depth} lfo1_volume=6',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    signals = (-1.0, -0.5, 0.0, 0.5, 1.0) if wave in (0, 1, 6, 7) else (0.0, 0.5, 1.0)
    for signal in signals:
        measured = modulation.evaluate(
            slot.modulation, {'numbered-lfo-1': modulation.SourceValue(value=signal)}
        )
        assert measured[0].value == pytest.approx(
            depth / 100 * signal * 10 ** (6 * signal / 20)
        )
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, amplitude_lfo_response='sfizz_waveforms')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize(
    'oscillator',
    ['lfo1_wave2=0', 'lfo1_wave=1 lfo1_delay=0.1', 'lfo1_wave=1 lfo1_fade=0.1'],
)
def test_timed_or_composite_bipolar_amplitude_keeps_the_shared_volume_route(
    oscillator: str,
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav amp_veltrack=0 '
        f'lfo1_freq=5 {oscillator} lfo1_amplitude=25 lfo1_volume=6',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    slot = result.instrument.body.slots[0]
    assert [r.name for r in slot.modulation.routes] == [
        'numbered-lfo-1-volume',
        'numbered-lfo-1-amplitude',
    ]
    assert slot.modulation.routes[1].points[0].amount < 0


def test_seeded_bipolar_amplitude_keeps_the_shared_volume_route() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav amp_veltrack=0 '
        'lfo1_freq=5 lfo1_wave2=12 lfo1_amplitude=25 lfo1_volume=6',
        amplitude_lfo_response='portable_seeded',
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    slot = result.instrument.body.slots[0]
    assert [r.name for r in slot.modulation.routes] == [
        'numbered-lfo-1-volume',
        'numbered-lfo-1-amplitude',
    ]
    assert slot.modulation.routes[1].points[0].amount < 0


def test_numbered_cutoff_lfos_round_trip_independent_filters_and_shared_source() -> (
    None
):
    result = _compile(
        '<global> lfo1_phase=0.125 lfo1_cutoff1=-1200 lfo1_cutoff2=1200\n'
        '<region> sample=audio/glass.wav cutoff=1000 cutoff2=5000 amp_veltrack=0 '
        'lfo1_pitch=20 lfo1_volume=3 lfo3_wave=7 lfo3_phase=0.25 lfo3_cutoff=600',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    values = {n: modulation.SourceValue(value=0.5) for n in slot.envelfos}
    cutoffs = {
        v.target.name: v.value
        for v in modulation.evaluate(slot.modulation, values)
        if v.target.parameter == 'cutoff_hz'
    }
    assert cutoffs == pytest.approx(
        {'filter-sfz-filter-1': 1000 * 2**-0.25, 'filter-sfz-filter-2': 5000 * 2**0.5}
    )
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('lfo1_freq=') == 1
    assert (
        'lfo1_cutoff=-1200' in exported.contents
        and 'lfo1_cutoff2=1200' in exported.contents
    )
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == slot.envelfos
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_numbered_cutoff_depths_round_trip_with_independent_pitch_and_volume() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    text = (
        '<global> lfo1_cutoff1=-300 lfo1_cutoff1_oncc23=700\n'
        '<region> sample=audio/glass.wav amp_veltrack=0 cutoff=1000 cutoff2=3000 '
        'lfo1_wave=6 lfo1_freq=1 lfo1_cutoff_oncc23=600 lfo1_cutoff2_oncc24=-1200 '
        'lfo1_pitch=30 lfo1_pitch_oncc21=50 lfo1_volume_oncc22=6'
    )

    def compile_score(source: str, depth: LfoDepthResponse) -> SfzCompileResult:
        return _compile(
            source,
            filter_response='sfizz_rbj',
            filter_lfo_response='sfizz_waveforms',
            pitch_lfo_response='sfizz_waveforms',
            amplitude_lfo_response='sfizz_waveforms',
            lfo_depth_response=depth,
            midi_binding=request,
        )

    result = compile_score(text, 'portable_step')
    assert result.complete and result.instrument is not None, result.unimplemented
    slot = result.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    assert {
        b.control for b in slot.bindings if isinstance(b, processing.ControlBinding)
    } == {'cc-21', 'cc-22', 'cc-23', 'cc-24'}
    definition = slot.modulation
    for cc, first, second in [(0, -300, 0), (1, 300, -1200)]:
        values = {
            s.name: modulation.SourceValue(
                value=0.5
                if s.name == 'numbered-lfo-1'
                else cc
                if s.name.endswith(('-23', '-24'))
                else 0
            )
            for s in definition.sources
        }
        scales = {
            v.target.name.removeprefix('route-'): v.value
            for v in modulation.evaluate(definition, values)
            if v.target.parameter == 'depth'
        }
        observed = {
            v.target.name + '.' + v.target.parameter: v.value
            for v in modulation.evaluate(definition, values, route_scales=scales)
            if v.target.parameter != 'depth'
        }
        assert observed == pytest.approx(
            {
                'processing.tuning_cents': 15,
                'processing.amplitude': 1,
                'filter-sfz-filter-1.cutoff_hz': 1000 * 2 ** (first / 2400),
                'filter-sfz-filter-2.cutoff_hz': 3000 * 2 ** (second / 2400),
            }
        )
    exported = exporter.write(
        result.instrument,
        midi_binding=result.binding,
        lfo_depth_response='portable_step',
    )
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('lfo1_freq=') == 1
    assert 'lfo1_cutoff_oncc23=600' in exported.contents
    assert 'lfo1_cutoff2_oncc24=-1200' in exported.contents
    restored = compile_score(exported.contents, 'portable_step')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots[0].modulation == definition
    unprofiled = compile_score(text, 'diagnose')
    assert any(
        'lfo_depth_response="portable_step"' in i.reason
        for i in unprofiled.unimplemented
    )
    overflowing = compile_score(
        text.replace('cutoff=1000', 'cutoff=19000'), 'portable_step'
    )
    assert overflowing.instrument is not None
    assert any(
        'Combined SFZ cutoff modulation exceeds' in i.reason
        for i in overflowing.unimplemented
    )
    assert {
        r.name
        for r in overflowing.instrument.body.slots[0].modulation.routes
        if r.source == 'numbered-lfo-1'
    } == {'numbered-lfo-1', 'numbered-lfo-1-volume', 'numbered-lfo-1-cutoff2'}


def test_numbered_resonance_routes_round_trip_with_independent_cutoff() -> None:
    text = (
        '<global> lfo1_phase=0.125 lfo1_resonance1=12 lfo1_resonance2=6\n'
        '<region> sample=audio/glass.wav cutoff=1000 cutoff2=5000 '
        'resonance=3 resonance2=8 lfo1_cutoff=300 amp_veltrack=0'
    )
    original = _compile(
        text, filter_response='sfizz_rbj', filter_lfo_response='sfizz_waveforms'
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    values = modulation.evaluate(
        slot.modulation, {'numbered-lfo-1': modulation.SourceValue(value=0.5)}
    )
    assert {
        v.target.name: v.value for v in values if v.target.parameter == 'q'
    } == pytest.approx(
        {
            'filter-sfz-filter-1': 10 ** (9 / 20),
            'filter-sfz-filter-2': 10 ** (11 / 20),
        }
    )
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('lfo1_freq=') == 1
    assert (
        'lfo1_resonance=12' in exported.contents
        and 'lfo1_resonance2=6' in exported.contents
    )
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_numbered_resonance_overflow_keeps_cutoff_modulation() -> None:
    result = _compile(
        '<global> lfo1_phase=0.125 lfo1_resonance=15\n'
        '<region> sample=audio/glass.wav cutoff=1000 resonance=40 '
        'lfo2_resonance=15 lfo1_cutoff=300',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
    )
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert [
        r.target.parameter
        for r in slot.modulation.routes
        if r.source.startswith('numbered-lfo-')
    ] == ['cutoff_hz']
    assert [
        (i.location.opcode, i.location.line)
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    ] == [('lfo1_resonance', 1), ('lfo2_resonance', 2)]


def test_combined_numbered_cutoff_overflow_retains_valid_pitch_route() -> None:
    result = _compile(
        '<global> lfo1_freq=2 lfo1_cutoff=700\n'
        '<region> sample=audio/glass.wav cutoff=10000 lfo1_pitch=20 '
        'lfo2_freq=2 lfo2_cutoff=700',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
        pitch_lfo_response='sfizz_waveforms',
    )
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    assert [
        r.target.parameter
        for r in slot.modulation.routes
        if r.source.startswith('numbered-lfo-')
    ] == ['tuning_cents']
    assert [
        (i.location.opcode, i.location.line)
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    ] == [('lfo1_cutoff', 1), ('lfo2_cutoff', 2)]


def test_numbered_subwaves_sum_before_fade_and_round_trip() -> None:
    result = _compile(
        '<global> lfo1_freq=1 lfo1_phase=0.25 lfo1_offset=0.1 lfo1_scale=0.5\n'
        '<region> sample=audio/glass.wav lfo1_offset1=0.3 lfo1_wave3=1 '
        'lfo1_ratio3=2 lfo1_offset3=0.5 lfo1_delay=0.1 lfo1_fade=0.2 '
        'lfo1_pitch=100 lfo1_volume=6 amp_veltrack=0 cutoff=1000 lfo1_cutoff=400',
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
    )
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, Patch)
    for at, expected in [(Fraction(1, 20), 0), (Fraction(1, 5), 1.03)]:
        signal = patch.advance_patch(
            body, patch.initial_patch(body, Fraction(0)), at, next_delivery=at + 1
        ).values['signal']
        assert signal == pytest.approx(expected)
        targets = modulation.evaluate(
            slot.modulation, {'numbered-lfo-1': modulation.SourceValue(value=signal)}
        )
        assert {t.target.parameter: t.value for t in targets} == pytest.approx(
            {
                'tuning_cents': 100 * expected,
                'amplitude': 10 ** (6 * expected / 20),
                'cutoff_hz': 1000 * 2 ** (400 * expected / 1200),
            }
        )
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_waveforms',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == slot.envelfos
    assert restored.instrument.body.slots[0].modulation == slot.modulation


@pytest.mark.parametrize('frequency,clear', [(0, False), (4, False), (4, True)])
def test_numbered_steps_replace_first_wave_and_preserve_resize_order(
    frequency: int,
    clear: bool,
) -> None:
    result = _compile(
        '<global> lfo1_step3=100 lfo1_steps=1 lfo1_step1=50 lfo1_steps=4 '
        'lfo1_wave=12 lfo1_offset=0.125 lfo1_scale=0.5\n'
        '<region> sample=audio/glass.wav lfo1_step4=-50 lfo1_wave2=3 '
        'lfo1_ratio2=0 lfo1_scale2=0.5 lfo1_phase=0.125 lfo1_delay=0.0625 '
        f'lfo1_freq={frequency} lfo1_pitch=100' + (' lfo1_steps=0' if clear else ''),
        pitch_lfo_response='sfizz_waveforms',
    )
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, Patch)
    positions = [Fraction(n, 64) for n in (2, 4, 6, 10, 14, 18, 22)]
    levels = (
        [0] + [0.5] * 6
        if clear
        else (
            [0, 0.875, 0.625, 0.625, 0.375, 0.875, 0.625]
            if frequency
            else [0] + [0.875] * 6
        )
    )
    for at, level in zip(positions, levels, strict=True):
        signal = patch.advance_patch(
            body, patch.initial_patch(body, Fraction(0)), at, next_delivery=at + 1
        ).values['signal']
        assert signal == pytest.approx(level)
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, pitch_lfo_response='sfizz_waveforms')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].envelfos == slot.envelfos
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_numbered_pitch_lfo_with_unmapped_subwave_retains_other_lfos() -> None:
    result = _compile(
        '<global> lfo2_freq=4 lfo2_pitch=50 lfo2_wave9=7\n'
        '<region> sample=audio/glass.wav lfo1_freq=3 lfo1_pitch=60',
        pitch_lfo_response='sfizz_waveforms',
    )
    assert result.instrument is not None
    assert list(result.instrument.body.slots[0].envelfos) == ['numbered-lfo-1']
    assert len(result.unimplemented) == 1
    location = result.unimplemented[0].location
    assert isinstance(location, SfzLocation)
    assert location.opcode == 'lfo2_wave9' and location.line == 1


@pytest.mark.parametrize('phase,draws', [('0.5', False), ('0.75', True)])
def test_numbered_sample_hold_at_zero_frequency_keeps_its_initial_state(
    phase: str, draws: bool
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav amp_veltrack=0 lfo1_pitch=100 lfo1_volume=6 '
        f'lfo1_wave=12 lfo1_phase={phase} lfo1_delay=0.125',
        pitch_lfo_response='portable_seeded',
        amplitude_lfo_response='sfizz_waveforms',
    )
    assert result.instrument is not None
    assert [
        i.location.opcode
        for i in result.unimplemented
        if isinstance(i.location, SfzLocation)
    ] == ['lfo1_volume']
    slot = result.instrument.body.slots[0]
    body = slot.envelfos['numbered-lfo-1']
    assert isinstance(body, Patch)
    assert [r.target.parameter for r in slot.modulation.routes] == ['tuning_cents']
    state = patch.initial_patch(body, Fraction(0), seed=132)
    onset = Fraction(1, 8)
    assert (
        patch.advance_patch(body, state, onset, next_delivery=onset + 1).values[
            'signal'
        ]
        == 0
    )
    observations = []
    for at in (Fraction(1, 4), Fraction(1, 2)):
        observations.append(
            patch.advance_patch(body, state, at, next_delivery=at + 1).values['signal']
        )
    assert observations[0] == observations[1]
    assert (observations[0] != 0) == draws


def test_filter_lfo_export_diagnoses_a_different_oscillator_shape() -> None:
    original = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 fillfo_freq=2 fillfo_depth=1200',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert original.instrument is not None
    raw = original.instrument.model_dump(mode='json')
    raw['body']['slots'][0]['envelfos']['sfz-filter-lfo']['shape'] = 'sine'
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert not exported.complete and 'fillfo_freq=' not in exported.contents
    assert any(
        f.location.path == 'body.slots[0].envelfos.sfz-filter-lfo'
        for f in exported.unimplemented
    )


@pytest.mark.parametrize('delay,fade', [(0.1, 0), (0, 0.2), (0.1, 0.2)])
def test_filter_lfo_delay_and_fade_scale_cents_before_exponentiation(
    delay: float, fade: float
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 fillfo_freq=2 '
        f'fillfo_depth=1200 fillfo_delay={delay} fillfo_fade={fade}',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    oscillator = slot.envelfos['sfz-filter-lfo']
    for at in [
        Fraction(0),
        Fraction(1, 20),
        Fraction(1, 10),
        Fraction(3, 20),
        Fraction(1, 5),
        Fraction(1, 2),
    ]:
        observed = patch.advance_patch(
            oscillator,
            patch.initial_patch(oscillator, Fraction(0)),
            at,
            next_delivery=at + 1,
        ).values['signal']
        age = max(0, float(at) - delay)
        gate = 0 if float(at) < delay else min(1, age / fade) if fade else 1
        expected = (1 - 4 * abs((2 * age + 0.25) % 1 - 0.5)) * gate
        assert observed == pytest.approx(expected, abs=1e-14)
        values = {
            s.name: modulation.SourceValue(
                value=observed if s.name == 'filter-lfo' else 1
            )
            for s in slot.modulation.sources
        }
        cutoff = next(
            v.value
            for v in modulation.evaluate(slot.modulation, values)
            if v.target.parameter == 'cutoff_hz'
        )
        assert cutoff == pytest.approx(1000 * 2**expected)


def test_filter_lfo_requires_separate_explicit_acceptance() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 fillfo_freq=2 fillfo_depth=1200',
        filter_response='sfizz_rbj',
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].envelfos == {}
    assert len(result.unimplemented) == 1
    assert result.unimplemented[0].location.opcode == 'fillfo_depth'
    assert 'filter_lfo_response="sfizz_triangle"' in result.unimplemented[0].reason


@pytest.mark.parametrize(
    'declaration',
    [
        'fillfo_delay=-0.1',
        'fillfo_fade=-0.1',
        'trigger=release',
        'trigger=release_key',
        'trigger=legato',
        'fillfo_freq=21',
        'fillfo_depth=1201',
        'fillfo_depth=-1201',
    ],
)
def test_unverified_filter_lfo_retains_valid_tracking(declaration: str) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=60 cutoff=1000 fil_keytrack=100 '
        'fillfo_freq=2 fillfo_depth=1200 ' + declaration,
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert not result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert slot.envelfos == {}
    assert any(
        r.source == 'key' and r.target.parameter == 'cutoff_hz'
        for r in slot.modulation.routes
    )
    assert any(f.location.opcode.startswith('fillfo_') for f in result.unimplemented)


@pytest.mark.parametrize(
    'declaration',
    ['', 'fillfo_freq=0 fillfo_depth=1200', 'fillfo_freq=2 fillfo_depth=0'],
)
def test_inactive_filter_lfo_creates_no_envelfo(declaration: str) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 ' + declaration,
        filter_response='sfizz_rbj',
    )
    assert result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].envelfos == {}


@pytest.mark.parametrize(
    'opcode', ['fillfo_freq', 'fillfo_depth', 'fillfo_delay', 'fillfo_fade']
)
def test_malformed_filter_lfo_fails_explicitly(opcode: str) -> None:
    with pytest.raises(ValueError):
        _compile(f'<region> sample=audio/glass.wav {opcode}=oops')


@pytest.mark.parametrize('cutoff,depth,key', [(3000, 1200, 61), (4, -1200, 59)])
def test_filter_lfo_combination_diagnoses_all_cutoff_routes(
    cutoff: int, depth: int, key: int
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav key={key} cutoff={cutoff} '
        f'fil_keytrack=1200 fil_veltrack={depth} fillfo_freq=2 fillfo_depth=1200 '
        'cutoff2=400 fil2_veltrack=-1200',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert not result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert slot.envelfos == {}
    assert [
        r.target.name
        for r in slot.modulation.routes
        if r.target.parameter == 'cutoff_hz'
    ] == ['filter-sfz-filter-2']
    assert {f.location.opcode for f in result.unimplemented} == {
        'fil_keytrack',
        'fil_veltrack',
        'fillfo_depth',
    }
    assert all('Combined' in f.reason for f in result.unimplemented)


def test_filter_lfo_controller_trigger_remains_diagnosed() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=-1 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0 on_locc1=1 on_hicc1=127 '
        'cutoff=1000 fillfo_freq=2 fillfo_depth=1200',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].envelfos == {}
    assert any(
        f.location.opcode == 'fillfo_depth' and 'note-on' in f.reason
        for f in result.unimplemented
    )


def test_filter_lfo_conformance_preserves_inheritance_and_first_filter_target(
    data_regression: DataRegressionFixture,
) -> None:
    result = _compile(
        Path('conformance/filter-lfo.sfz').read_text(),
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert result.complete
    assert result.instrument is not None
    observed = []
    for slot in result.instrument.body.slots:
        for at in (Fraction(0), Fraction(1, 8), Fraction(3, 8)):
            oscillator = slot.envelfos['sfz-filter-lfo']
            observation = envelfo_at(
                oscillator, initial_envelfo(oscillator, Fraction(0)), at
            )
            values = {
                s.name: modulation.SourceValue(
                    value=observation.value
                    if s.name == 'filter-lfo'
                    else 61
                    if s.name == 'key'
                    else 0.5
                )
                for s in slot.modulation.sources
            }
            resolved = {
                v.target.name: round(v.value, 8)
                for v in modulation.evaluate(slot.modulation, values)
                if v.target.parameter == 'cutoff_hz'
            }
            observed.append({'slot': slot.name, 'at': str(at), 'cutoffs': resolved})
        assert all(
            r.target.name == 'filter-sfz-filter-1'
            for r in slot.modulation.routes
            if r.source == 'filter-lfo'
        )
    data_regression.check(observed)


@pytest.mark.parametrize('rate,cutoff', [(2000, 600), (48000, 1), (48000, 12000)])
def test_filter_lfo_cutoff_bounds_retain_the_static_filter(
    rate: int, cutoff: int
) -> None:
    result = _compile(
        f'<region> sample=audio/glass.wav cutoff={cutoff} '
        'fillfo_freq=2 fillfo_depth=1200',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
        rate=rate,
    )
    assert not result.complete
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert slot.processing.filters[0].cutoff_hz == cutoff
    assert slot.envelfos == {}
    assert any(
        f.location.opcode == 'fillfo_depth' and 'unclamped' in f.reason
        for f in result.unimplemented
    )


def test_filter_lfo_acceptance_does_not_accept_the_static_response() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=1000 fillfo_freq=2 fillfo_depth=1200',
        filter_lfo_response='sfizz_triangle',
    )
    assert not result.complete
    assert result.instrument is not None
    assert result.instrument.body.slots[0].processing.filters == []
    assert result.instrument.body.slots[0].envelfos == {}
    assert any('filter_response="sfizz_rbj"' in f.reason for f in result.unimplemented)


def test_filter_lfo_without_explicit_cutoff_remains_diagnosed() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav fillfo_freq=2 fillfo_depth=1200',
        filter_response='sfizz_rbj',
        filter_lfo_response='sfizz_triangle',
    )
    assert not result.complete
    assert any('no explicit cutoff' in f.reason for f in result.unimplemented)


def test_unknown_filter_lfo_response_fails_explicitly() -> None:
    with pytest.raises(ValueError, match='Unknown SFZ filter LFO response'):
        _compile('<region> sample=audio/glass.wav', filter_lfo_response='unknown')


def test_filter_cc_curves_combine_with_lfo_and_round_trip_both_filters() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    responses = {
        'filter_response': 'sfizz_rbj',
        'filter_cc_response': 'portable_ramp',
        'filter_lfo_response': 'sfizz_waveforms',
    }
    original = _compile(
        '<curve> curve_index=7 v064=0.5\n'
        '<region> sample=audio/glass.wav amp_veltrack=0 cutoff=1000 cutoff2=4000 '
        'cutoff1_cc10=1200 lfo1_cutoff=300 cutoff2_oncc10=-1200 cutoff2_curvecc10=7 '
        'cutoff2_smoothcc10=10 resonance_oncc10=12 resonance2_cc10=24',
        midi_binding=request,
        **responses,
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    result = modulation.evaluate(
        slot.modulation,
        {
            s.name: modulation.SourceValue(
                value=1 if s.name == 'numbered-lfo-1' else 64 / 127
            )
            for s in slot.modulation.sources
        },
    )
    assert [p.value for p in result] == pytest.approx(
        [
            1000 * 2 ** (64 / 127 + 0.25),
            10 ** (12 * 64 / (127 * 20)),
            4000 * 2**-0.5,
            10 ** (24 * 64 / (127 * 20)),
        ]
    )
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, midi_binding=request, **responses)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].modulation == slot.modulation


def test_out_of_range_filter_cc_drops_only_the_affected_destination() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav amp_veltrack=0 cutoff=18000 cutoff2=4000 '
        'cutoff_oncc1=1200 resonance2_oncc1=12',
        filter_response='sfizz_rbj',
        filter_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert [r.name for r in slot.modulation.routes] == ['resonance2-cc-1']
    assert [b.name for b in slot.bindings] == ['resonance2-cc-1']
    assert len(result.unimplemented) == 1
    issue = result.unimplemented[0]
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'cutoff_oncc1'


def test_eq_cc_round_trips_combined_velocity_curves_steps_and_defaults() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    original = _compile(
        '<curve> curve_index=7 v064=0.25\n'
        '<global> eq1_freq_oncc10=1100 eq1_freq_smoothcc10=8\n'
        '<region> sample=audio/glass.wav amp_veltrack=0 '
        'eq1_freq_oncc10=800 eq1_freq_stepcc10=200 eq1_vel2freq=200 '
        'eq1_gain_oncc10=24 eq1_gain_curvecc10=7 eq1_vel2gain=-4 '
        'eq1_bw_cc10=0.5 eq1_bw_curvecc10=2',
        midi_binding=request,
        eq_response='sfizz_rbj',
        eq_cc_response='portable_ramp',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    assert slot.processing.equalizer[0].frequency_hz == 50
    assert original.instrument.body.settings.controls['cc-10'].default == 0.5
    result = modulation.evaluate(
        slot.modulation,
        {
            s.name: modulation.SourceValue(
                value=0.5 if s.name == 'velocity' else 64 / 127
            )
            for s in slot.modulation.sources
        },
    )
    assert {p.target.parameter: p.value for p in result} == pytest.approx(
        {'frequency_hz': 550, 'gain_db': 4, 'bandwidth_octaves': 1 + 0.5 * 63 / 127}
    )
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    assert 'eq1_freq_smoothcc10=8' in exported.contents
    restored = _compile(
        exported.contents,
        midi_binding=request,
        eq_response='sfizz_rbj',
        eq_cc_response='portable_ramp',
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0] == slot
    assert restored.instrument.body.settings.controls == (
        original.instrument.body.settings.controls
    )


def test_filter_and_eq_ccs_round_trip_their_callback_curve_and_steps() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    options = dict(
        midi_binding=request,
        filter_response='sfizz_rbj',
        filter_cc_response='sfizz_callback',
        eq_response='sfizz_rbj',
        eq_cc_response='sfizz_callback',
    )
    original = _compile(
        '<curve> curve_index=17 v064=0.25\n'
        '<region> sample=audio/glass.wav amp_veltrack=0 cutoff=1500 '
        'cutoff_oncc21=740.5 cutoff_curvecc21=17 cutoff_stepcc21=25 '
        'resonance_oncc22=6 resonance_smoothcc22=2 '
        'eq1_freq=2500 eq1_gain=4 eq1_freq_oncc21=350 eq1_freq_curvecc21=17 '
        'eq1_gain_oncc22=3 eq1_gain_stepcc22=1.5 eq1_bw_oncc23=-0.5',
        **options,
    )
    assert original.complete and original.instrument and original.binding
    (slot,) = original.instrument.body.slots
    assert {r.target.parameter for r in slot.modulation.routes} == {
        'cutoff_hz',
        'q',
        'frequency_hz',
        'gain_db',
        'bandwidth_octaves',
    }
    exported = exporter.write(original.instrument, midi_binding=original.binding)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, **options)
    assert restored.complete and restored.instrument, restored.unimplemented
    assert restored.instrument.body.slots[0] == slot


def test_eq_cc_requires_opt_in_and_keeps_routes_within_combined_dsp_bounds() -> None:
    text = (
        '<region> sample=audio/glass.wav amp_veltrack=0 eq1_freq=15000 eq1_gain=12 '
        'eq1_vel2freq=3000 eq1_freq_oncc1=3000 eq1_gain_oncc1=-6 eq2_gain_oncc2=20'
    )
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    disabled = _compile(text, midi_binding=request, eq_response='sfizz_rbj')
    assert len(disabled.unimplemented) == 3
    assert all('eq_cc_response' in u.reason for u in disabled.unimplemented)
    result = _compile(
        text,
        midi_binding=request,
        eq_response='sfizz_rbj',
        eq_cc_response='portable_ramp',
    )
    assert result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert len(slot.processing.equalizer) == 1
    assert [r.name for r in slot.modulation.routes] == [
        'sfz-eq-1-vel2freq',
        'eq1_gain-cc-1',
    ]
    locations = [u.location for u in result.unimplemented]
    assert all(isinstance(n, SfzLocation) for n in locations)
    assert {n.opcode for n in locations if isinstance(n, SfzLocation)} == {
        'eq1_freq_oncc1',
        'eq2_gain_oncc2',
    }


def test_eq_numbered_lfo_shares_waveform_and_round_trips_with_velocity() -> None:
    text = (
        '<global> lfo2_phase=0.25 lfo2_eq1gain=9 lfo2_eq2gain=-6\n'
        '<region> sample=audio/glass.wav amp_veltrack=0 eq1_freq=1800 eq2_freq=4000 '
        'eq1_vel2freq=100 lfo2_freq=2 lfo2_eq1freq=700 lfo2_eq1bw=0.25 lfo2_pitch=50'
    )
    responses = {
        'eq_response': 'sfizz_rbj',
        'eq_lfo_response': 'sfizz_waveforms',
        'pitch_lfo_response': 'sfizz_waveforms',
    }
    original = _compile(text, **responses)
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-2']
    assert len(slot.processing.equalizer) == 2
    evaluated = modulation.evaluate(
        slot.modulation,
        {
            'numbered-lfo-2': modulation.SourceValue(value=1),
            'velocity': modulation.SourceValue(value=0.5),
        },
    )
    assert {(p.target.name, p.target.parameter): p.value for p in evaluated} == {
        ('processing', 'tuning_cents'): 50,
        ('eq-sfz-eq-1', 'frequency_hz'): 2550,
        ('eq-sfz-eq-1', 'gain_db'): 9,
        ('eq-sfz-eq-1', 'bandwidth_octaves'): 1.25,
        ('eq-sfz-eq-2', 'gain_db'): -6,
    }
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('lfo2_freq=') == 1
    restored = _compile(exported.contents, **responses)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0] == slot
    unsupported = _compile(text + ' lfo2_eq1gain_oncc1=6', **responses)
    assert unsupported.instrument is not None
    assert not unsupported.complete
    assert unsupported.instrument.body.slots[0] == slot


@pytest.mark.parametrize('wave', [0, 3], ids=['triangle', 'pulse'])
def test_fixed_beat_lfo_round_trips_shared_eq_frequency_gain_and_bandwidth(
    wave: int,
) -> None:
    text = (
        '<region> sample=audio/glass.wav eq1_freq=2500 eq1_bw=1.5 '
        f'lfo1_beats=2 lfo1_freq=3 lfo1_wave={wave} '
        'lfo1_eq1freq=900 lfo1_eq1gain=12 lfo1_eq1bw=0.75 lfo1_pitch=50'
    )
    responses = {
        'eq_response': 'sfizz_rbj',
        'eq_lfo_response': 'sfizz_waveforms',
        'pitch_lfo_response': 'sfizz_waveforms',
        'lfo_beat_response': 'portable_transport',
    }
    imported = _compile(text, **responses)
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    slot = imported.instrument.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'numbered-lfo-1'
    } == {
        'frequency_hz',
        'gain_db',
        'bandwidth_octaves',
        'tuning_cents',
    }
    written = exporter.write(
        imported.instrument, lfo_beat_response='portable_transport'
    )
    assert written.complete, written.unimplemented
    assert written.contents.count('lfo1_beats=2\n') == 1
    restored = _compile(written.contents, **responses)
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots[0] == slot


@pytest.mark.parametrize('amplitude', [0, 62.5, -62.5])
def test_linear_envelope_round_trips_shared_held_and_release_stages(
    amplitude: float,
) -> None:
    text = (
        '<global> eg1_time0=0 eg1_level0=0.1 eg1_time1=0.05 eg1_level1=1 '
        'eg1_time2=0.2 eg1_level2=0.6 eg1_sustain=2 eg1_time3=0.1 eg1_level3=0 '
        'eg1_eq1freq=500 eg1_eq1gain=10 eg1_pitch=120 eg1_volume=-12 '
        f'eg1_amplitude={amplitude} '
        'eg1_cutoff1=700 eg1_resonance=3 eg1_cutoff2=-400 eg1_resonance2=8\n'
        '<region> sample=audio/glass.wav cutoff=1400 cutoff2=3800 '
        'eq1_freq=2000 eg1_eq1bw=0.5'
    )
    options = {
        'filter_response': 'sfizz_rbj',
        'eq_response': 'sfizz_rbj',
        'flex_envelope_response': 'portable_linear',
    }
    result = _compile(text, **options)
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert list(slot.envelfos) == ['flex-envelope-1']
    assert slot.bindings[-1] == processing.GeneratorBinding(
        name='flex-envelope-1',
        reference='flex-envelope-1',
        release_timing=processing.ReleaseTiming.voice,
    )
    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('eg1_sustain=2') == 1
    assert (
        len([r for r in slot.modulation.routes if r.source == 'flex-envelope-1']) == 10
    )
    restored = _compile(exported.contents, **options)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0] == slot
    bipolar = _compile(text.replace('eg1_level0=0.1', 'eg1_level0=-0.1'), **options)
    assert bipolar.complete and bipolar.instrument is not None, bipolar.unimplemented
    written = exporter.write(bipolar.instrument)
    assert written.complete, written.unimplemented
    recovered = _compile(written.contents, **options)
    assert recovered.complete and recovered.instrument is not None, (
        recovered.unimplemented
    )
    assert recovered.instrument.body.slots == bipolar.instrument.body.slots
    unsupported = _compile(text + ' eg1_shape1=1', **options)
    assert unsupported.instrument is not None and not unsupported.complete
    assert not unsupported.instrument.body.slots[0].envelfos


def test_flex_envelope_keeps_other_routes_when_filter_exceeds_bounds() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=17000 cutoff2=3800 '
        'eg1_time0=0.04 eg1_level0=0.5 eg1_time1=0.1 '
        'eg1_cutoff=1200 eg1_cutoff2=-400 eg1_pitch=120',
        filter_response='sfizz_rbj',
        flex_envelope_response='portable_linear',
    )
    assert result.instrument is not None
    assert [u.location.opcode for u in result.unimplemented] == ['eg1_cutoff']
    slot = result.instrument.body.slots[0]
    assert {
        r.name for r in slot.modulation.routes if r.source == 'flex-envelope-1'
    } == {
        'flex-envelope-1-cutoff2',
        'flex-envelope-1-pitch',
    }
    assert slot.processing.filters[0].cutoff_hz == 17000


@pytest.mark.parametrize(
    ('attack_shape', 'release_shape'), [(16, -16), (-16, 16), (0.1, -0.5), (100, -100)]
)
def test_sampled_envelope_round_trips_shared_amplitude_and_modulation(
    attack_shape: float, release_shape: float
) -> None:
    text = (
        '<global> eg2_ampeg=1 eg2_time0=0.04 eg2_level0=0.6 '
        f'eg2_shape0={attack_shape} eg2_time1=0.02 eg2_level1=0.9 '
        f'eg2_sustain=1 eg2_time2=0.08 eg2_shape2={release_shape} eg2_pitch=120 '
        '<region> sample=audio/glass.wav'
    )
    profile = 'portable_sampled'
    result = _compile(text, flex_envelope_response=profile)
    assert result.complete and result.instrument is not None
    slot = result.instrument.body.slots[0]
    assert slot.envelope == slot.envelfos['flex-envelope-2']
    attack, middle = slot.envelope.segments
    (release,) = slot.envelope.release
    for stage, shape in ((attack, attack_shape), (release, release_shape)):
        assert isinstance(stage, Segment) and stage.progress_table is not None
        table = stage.progress_table
        assert len(table) == 128 and (table[0], table[-1]) == (0, 1)
        position = 63 / 127
        level = (
            position ** (1 + shape) if shape > 0 else 1 - (1 - position) ** (1 - shape)
        )
        assert table[63] == pytest.approx(level, abs=8e-8)
    assert isinstance(middle, Segment) and middle.progress_table is None

    exported = exporter.write(result.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('eg2_shape0=') == 1
    assert 'eg2_shape1=' not in exported.contents
    assert exported.contents.count('eg2_shape2=') == 1
    if abs(attack_shape) == 16:
        assert f'eg2_shape0={float(attack_shape)}' in exported.contents
    restored = _compile(exported.contents, flex_envelope_response=profile)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0] == slot


def test_sampled_envelope_rejects_out_of_range_shapes_and_unrecognized_tables() -> None:
    text = (
        '<region> sample=audio/glass.wav eg1_ampeg=1 eg1_time0=0.05 '
        'eg1_level0=1 eg1_time1=0.1 eg1_shape0='
    )
    for invalid in ['100.5', '-100.5', '0.000000001']:
        unsupported = _compile(
            text + invalid, flex_envelope_response='portable_sampled'
        )
        assert not unsupported.complete
        assert any(u.location.opcode == 'eg1_shape0' for u in unsupported.unimplemented)

    result = _compile(text + '16', flex_envelope_response='portable_sampled')
    assert result.complete and result.instrument is not None
    raw = result.instrument.model_dump(mode='json')
    table = raw['body']['slots'][0]['envelope']['segments'][0]['progress_table']
    table[64] = (table[63] + table[65]) / 2
    exported = exporter.write(SampleInstrumentScore.model_validate(raw))
    assert not exported.complete
    assert 'eg1_shape0=' not in exported.contents


def test_flex_ampeg_uses_lowest_enabled_envelope_and_shares_stages() -> None:
    original = _compile(
        '<global> eg4_ampeg=on eg4_time0=0.02 eg4_level0=1 eg4_time1=0.1 '
        '<region> sample=audio/glass.wav eg1_ampeg=off eg2_ampeg=2 eg2_time0=0.04 '
        'eg2_level0=0.6 eg2_time1=0.08 eg2_dynamic=off eg2_pitch=120 '
        'ampeg_attack=2 ampeg_vel2attack=10',
        flex_envelope_response='portable_linear',
    )
    assert original.complete and original.instrument is not None
    slot = original.instrument.body.slots[0]
    assert slot.envelope == slot.envelfos['flex-envelope-2']
    assert not any(r.target.name == 'envelope' for r in slot.modulation.routes)
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    assert exported.contents.count('eg2_time0=') == 1
    restored = _compile(exported.contents, flex_envelope_response='portable_linear')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0] == slot


def test_flex_ampeg_fast_choke_preserves_conventional_victims() -> None:
    original = _compile(
        '<region> sample=audio/glass.wav key=60 off_by=7 off_mode=fast '
        'eg1_ampeg=1 eg1_level0=1 eg1_time1=0.1 '
        '<region> sample=audio/glass.wav key=61 off_by=7 off_mode=fast '
        '<region> sample=audio/glass.wav key=62 group=7',
        flex_envelope_response='portable_linear',
    )
    assert original.complete and original.instrument is not None
    flexible, legacy, trigger = original.instrument.body.slots
    modes = {c.group: c.mode for c in trigger.chokes}
    assert modes[flexible.choke_group] == 'release'
    assert modes[legacy.choke_group] == 'immediate'
    exported = exporter.write(original.instrument)
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, flex_envelope_response='portable_linear')
    assert restored.complete and restored.instrument is not None
    flexible, legacy, trigger = restored.instrument.body.slots
    modes = {c.group: c.mode for c in trigger.chokes}
    assert modes[flexible.choke_group] == 'release'
    assert modes[legacy.choke_group] == 'immediate'


def test_flex_ampeg_diagnoses_bipolar_replacement_separately() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav eg1_ampeg=1 eg1_level0=-0.5 '
        'eg1_time1=0.1 eg1_amplitude=50',
        flex_envelope_response='portable_linear',
    )
    assert result.instrument is not None
    (issue,) = result.unimplemented
    assert isinstance(issue.location, SfzLocation)
    assert issue.location.opcode == 'eg1_ampeg'
    assert 'requires nonnegative levels' in issue.reason
    (slot,) = result.instrument.body.slots
    assert slot.envelope != slot.envelfos['flex-envelope-1']
    assert any(r.name == 'flex-envelope-1-amplitude' for r in slot.modulation.routes)


def test_timed_choke_inheritance_and_fade_round_trip() -> None:
    text = (
        '<global> off_time=0.125\n'
        '<region> sample=audio/glass.wav key=60 off_by=7 ampeg_release=0.125 '
        '<region> sample=audio/glass.wav key=61 off_by=7 off_mode=fast '
        '<region> sample=audio/glass.wav key=62 off_by=7 off_time=0.25 '
        '<region> sample=audio/glass.wav key=63 group=7'
    )
    resolved = _compile(text)
    assert resolved.instrument is not None
    assert len(resolved.unimplemented) == 1
    assert [c.mode for c in resolved.instrument.body.slots[-1].chokes] == [
        'release',
        'immediate',
    ]
    portable = _compile(text, timed_choke_response='portable_fade')
    assert portable.complete and portable.instrument is not None
    chokes = portable.instrument.body.slots[-1].chokes
    assert [(c.mode, c.fade_seconds) for c in chokes] == [
        ('fade', 0.125),
        ('immediate', None),
        ('fade', 0.25),
    ]
    assert not exporter.write(portable.instrument).complete
    exported = exporter.write(portable.instrument, timed_choke_response='portable_fade')
    assert exported.complete, exported.unimplemented
    round_trip = _compile(exported.contents, timed_choke_response='portable_fade')
    assert round_trip.complete and round_trip.instrument is not None
    assert [
        (c.mode, c.fade_seconds) for c in round_trip.instrument.body.slots[-1].chokes
    ] == [(c.mode, c.fade_seconds) for c in chokes]


def test_zero_timed_choke_keeps_an_explicit_diagnostic() -> None:
    compiled = _compile(
        '<region> sample=audio/glass.wav off_by=7 ampeg_release=0 off_time=0 '
        '<region> sample=audio/glass.wav group=7'
    )
    assert compiled.instrument is not None
    assert len(compiled.unimplemented) == 1
    assert isinstance(location := compiled.unimplemented[0].location, SfzLocation)
    assert location.opcode == 'off_time'
    assert compiled.instrument.body.slots[0].choke_group is None


@pytest.mark.parametrize(
    ('opcodes', 'seconds'),
    [
        ('off_time=0.04', 0.04),
        ('off_time=0.001', 0.001),
        ('off_time=0', 0.0),
        ('off_mode=time', 0.006),
        ('off_time=0.04 off_mode=fast', 0.006),
        ('off_time=0.04 off_mode=normal', None),
        ('', 0.006),
    ],
)
def test_captured_timed_choke_round_trips_the_victim_override(
    opcodes: str, seconds: float | None
) -> None:
    result = _compile(
        '<region> sample=audio/glass.wav key=60 off_by=7 ampeg_release=0.3 '
        f'{opcodes}\n<region> sample=audio/glass.wav key=61 group=7',
        timed_choke_response='portable_captured',
    )
    assert result.complete and result.instrument is not None, result.unimplemented
    expected = None if seconds is None else seconds / 9
    instrument = result.instrument
    choke = instrument.body.slots[1].chokes[0]
    assert choke.mode == 'release'
    assert choke.release_time_constant_seconds == expected
    assert choke.fade_seconds is None
    assert exporter.write(instrument).complete is (expected is None)
    exported = exporter.write(instrument, timed_choke_response='portable_captured')
    assert exported.complete, exported.unimplemented
    restored = _compile(exported.contents, timed_choke_response='portable_captured')
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.slots[1].chokes[
        0
    ].release_time_constant_seconds == (expected)


def test_native_immediate_choke_cannot_export_under_the_captured_profile() -> None:
    compiled = _compile(
        '<region> sample=audio/glass.wav key=60 off_by=7 off_mode=fast '
        '<region> sample=audio/glass.wav key=61 group=7'
    )
    assert compiled.complete and compiled.instrument is not None
    exported = exporter.write(
        compiled.instrument, timed_choke_response='portable_captured'
    )
    assert not exported.complete
    assert 'off_mode=fast' not in exported.contents


@pytest.mark.parametrize('held', [False, True])
def test_release_key_conditions_round_trip_with_live_state_profile(held: bool) -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    source = (
        '<global> sw_lokey=24 sw_hikey=24 '
        '<region> sample=audio/glass.wav key=60 '
        '<region> sample=audio/glass.wav key=60 trigger=release_key '
        f'{"sw_down" if held else "sw_up"}=24 sw_previous=24 locc10=63 hicc10=64'
    )
    default = _compile(source, midi_binding=request)
    assert not default.complete
    compiled = _compile(source, midi_binding=request, release_key_response='sfizz_live')
    assert compiled.complete and compiled.instrument is not None
    assert compiled.instrument.body.physical_release_without_attack
    assert compiled.instrument.body.settings.controls['cc-10'].default == 0.5
    release = compiled.instrument.body.slots[1]
    assert release.previous_key == 24
    assert [(c.key, c.pressed) for c in release.key_conditions] == [(24, held)]
    unprofiled = exporter.write(compiled.instrument, midi_binding=compiled.binding)
    assert any(
        d.location == InstrumentLocation(path='body.physical_release_without_attack')
        for d in unprofiled.unimplemented
    )
    exported = exporter.write(
        compiled.instrument,
        midi_binding=compiled.binding,
        release_key_response='sfizz_live',
    )
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents, midi_binding=request, release_key_response='sfizz_live'
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.physical_release_without_attack
    assert restored.instrument.body.slots[1] == release
    logical = _compile(
        source.replace('trigger=release_key', 'trigger=release'),
        midi_binding=request,
        release_key_response='sfizz_live',
    )
    assert not logical.complete
    assert logical.instrument is not None
    assert not logical.instrument.body.logical_release_at_note_off
    assert not exporter.write(
        logical.instrument,
        midi_binding=logical.binding,
        logical_release_response='sfizz_note_off',
    ).complete
    logical = _compile(
        source.replace('trigger=release_key', 'trigger=release'),
        midi_binding=request,
        logical_release_response='sfizz_note_off',
    )
    assert logical.complete and logical.instrument is not None
    assert logical.instrument.body.logical_release_at_note_off
    assert logical.instrument.body.settings.controls['cc-10'].default == 0.5
    assert not exporter.write(logical.instrument, midi_binding=logical.binding).complete
    exported_logical = exporter.write(
        logical.instrument,
        midi_binding=logical.binding,
        logical_release_response='sfizz_note_off',
    )
    assert exported_logical.complete, exported_logical.unimplemented
    restored_logical = _compile(
        exported_logical.contents,
        midi_binding=request,
        logical_release_response='sfizz_note_off',
    )
    assert restored_logical.complete and restored_logical.instrument is not None
    assert restored_logical.instrument.body == logical.instrument.body


@pytest.mark.parametrize('trigger', ['release_key', 'release'])
def test_explicit_release_velocity_round_trips(trigger: str) -> None:
    compiled = _compile(
        f'<region> sample=audio/glass.wav key=60 trigger={trigger}',
        release_velocity_response='sfizz_latest_key',
    )
    assert compiled.complete and compiled.instrument is not None
    assert compiled.instrument.body.release_velocity_from_latest_key
    assert not exporter.write(compiled.instrument).complete
    exported = exporter.write(
        compiled.instrument, release_velocity_response='sfizz_latest_key'
    )
    assert exported.complete
    restored = _compile(exported.contents, release_velocity_response='sfizz_latest_key')
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == compiled.instrument.body


@pytest.mark.parametrize('suffix', ['chanaft', 'polyaft'])
def test_pressure_cutoff_round_trips_both_filters(suffix: str) -> None:
    source = (
        f'<group> cutoff_{suffix}=2400 cutoff2_{suffix}=-1200\n'
        '<region> sample=audio/glass.wav cutoff=900 cutoff2=3600 '
        f'fil_type=lpf_2p fil2_type=lpf_2p cutoff1_{suffix}=1200'
    )
    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    diagnosed = _compile(source, filter_response='sfizz_rbj', midi_binding=binding)
    assert len(diagnosed.unimplemented) == 2
    assert all('filter_pressure_response' in d.reason for d in diagnosed.unimplemented)
    missing_binding = _compile(
        source, filter_response='sfizz_rbj', filter_pressure_response='portable_step'
    )
    assert len(missing_binding.unimplemented) == 2
    assert all(
        'MIDI channel binding' in d.reason for d in missing_binding.unimplemented
    )
    result = _compile(
        source,
        filter_response='sfizz_rbj',
        filter_pressure_response='portable_step',
        midi_binding=binding,
    )
    assert (
        result.complete and result.instrument is not None and result.binding is not None
    )
    midi = result.binding.body.midi[0]
    if suffix == 'polyaft':
        assert midi.polyphonic_pressure and midi.channel_pressure is None
        assert result.instrument.body.settings.key_pressure_control == 'key-pressure'
    else:
        assert midi.channel_pressure == 'channel-pressure'
    assert [
        r.points[-1].amount
        for r in result.instrument.body.slots[0].modulation.routes
        if r.target.parameter == 'cutoff_hz'
    ] == [2, 0.5]
    assert not exporter.write(result.instrument).complete
    exported = exporter.write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    restored = _compile(
        exported.contents,
        filter_response='sfizz_rbj',
        filter_pressure_response='portable_step',
        midi_binding=binding,
    )
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body == result.instrument.body


def test_channel_and_key_pressure_cutoff_routes_compose() -> None:
    request = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=900 fil_type=lpf_2p '
        'cutoff_chanaft=1200 cutoff_polyaft=-1200',
        filter_response='sfizz_rbj',
        filter_pressure_response='portable_step',
        midi_binding=request,
    )
    assert (
        result.complete and result.instrument is not None and result.binding is not None
    )
    exported = exporter.write(result.instrument, midi_binding=result.binding)
    assert exported.complete, exported.unimplemented
    assert 'cutoff_chanaft=1200' in exported.contents
    assert 'cutoff_polyaft=-1200' in exported.contents


def test_channel_pressure_and_cc_share_the_cutoff_limit() -> None:
    result = _compile(
        '<region> sample=audio/glass.wav cutoff=4000 fil_type=lpf_2p '
        'cutoff_oncc1=1200 cutoff_chanaft=2400',
        filter_response='sfizz_rbj',
        filter_cc_response='portable_ramp',
        filter_pressure_response='portable_step',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.instrument is not None and result.binding is not None
    assert result.binding.body.midi[0].channel_pressure is None
    assert all(
        r.target.parameter != 'cutoff_hz'
        for r in result.instrument.body.slots[0].modulation.routes
    )
    assert {d.location.opcode for d in result.unimplemented} == {
        'cutoff_oncc1',
        'cutoff_chanaft',
    }


def _compile(
    text: str,
    filter_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    rate: int = 48_000,
    filter_lfo_response: FilterLfoResponse = 'diagnose',
    eq_response: Literal['diagnose', 'sfizz_rbj'] = 'diagnose',
    eq_lfo_response: EqLfoResponse = 'diagnose',
    flex_envelope_response: FlexEnvelopeResponse = 'diagnose',
    eq_cc_response: Literal['diagnose', 'portable_ramp', 'sfizz_callback'] = 'diagnose',
    pitch_lfo_response: LfoResponse = 'diagnose',
    amplitude_lfo_response: LfoResponse = 'diagnose',
    filter_cc_response: Literal[
        'diagnose', 'portable_ramp', 'sfizz_callback'
    ] = 'diagnose',
    filter_pressure_response: Literal['diagnose', 'portable_step'] = 'diagnose',
    lfo_depth_response: LfoDepthResponse = 'diagnose',
    lfo_beat_response: LfoBeatResponse = 'diagnose',
    midi_binding: SfzMidiBindingRequest | None = None,
    timed_choke_response: TimedChokeResponse = 'diagnose',
    release_key_response: Literal['diagnose', 'sfizz_live'] = 'diagnose',
    logical_release_response: Literal['diagnose', 'sfizz_note_off'] = 'diagnose',
    release_velocity_response: Literal[
        'paired_onset', 'sfizz_latest_key'
    ] = 'paired_onset',
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(text),
        name='glass',
        title='Glass',
        assets={
            'audio/glass.wav': AudioMetadata(
                channels=1,
                frames=48_000,
                sample_rate=48_000,
                encoding='WAV/PCM_16',
                byte_length=96_044,
                sha256='0' * 64,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=rate)),
        output_channels=['left', 'right'],
        filter_response=filter_response,
        filter_lfo_response=filter_lfo_response,
        pitch_lfo_response=pitch_lfo_response,
        amplitude_lfo_response=amplitude_lfo_response,
        filter_cc_response=filter_cc_response,
        filter_pressure_response=filter_pressure_response,
        lfo_depth_response=lfo_depth_response,
        lfo_beat_response=lfo_beat_response,
        midi_binding=midi_binding,
        timed_choke_response=timed_choke_response,
        release_key_response=release_key_response,
        logical_release_response=logical_release_response,
        release_velocity_response=release_velocity_response,
        eq_response=eq_response,
        eq_lfo_response=eq_lfo_response,
        flex_envelope_response=flex_envelope_response,
        eq_cc_response=eq_cc_response,
    )
