from textwrap import dedent

import pytest
from ufor.audio_effects import (
    AutoPan,
    AutoPanWave,
    ChannelMatrix,
    Connection,
    Crossfader,
    Equalizer,
    Filter,
    Gain,
    HysteresisDistortion,
    InputSource,
    Lofi,
    OversampledCompressor,
    OversampledGate,
    PeakFollowerLimiter,
    PlateReverb,
    ProcessorSource,
    Rectifier,
    SympatheticStrings,
)
from ufor.samples.instrument import GeneratedSampleSlot, SampleSlot
from ufor.samples.metadata import AudioMetadata
from ufor.samples.processing import EqualizerResponse, FilterResponse
from ufor.time import Rate, Timebase

from safaz import compiler, exporter, parser
from safaz.model import InstrumentLocation, SfzCompileResult, SfzLocation, SfzSource
from safaz.spatial import OutputResponse


def test_static_buses_round_trip_return_split_and_inherited_sends() -> None:
    result = compile_effects(
        dedent("""
        <effect> bus=fx1 fx1tomain=20
        <effect> output=1 bus=fx1 directtomain=30
            fx1tomain=50 fx1tomix=25 type=gain gain=-6
        <global> sample=source.wav
        <region> key=60
        <group> output=1 effect1=40
        <region> key=61
        <region> key=62 pan=100 effect1=0
        """)
    )
    assert result.complete and (score := result.instrument) is not None
    main, aux = score.body.effect_buses
    assert main.input_channels == ['left', 'right']
    assert aux.input_channels == ['aux-left', 'aux-right']
    assert [(r.output, r.gain) for r in aux.returns] == [
        ('aux-left', 0.75),
        ('aux-right', 0.75),
    ]
    stage = aux.graph.processors[0]
    assert isinstance(stage, Gain) and stage.gain_db == -6
    clean, sent, explicit_zero = score.body.slots
    assert clean.direct_gain == 1 and clean.sends == []
    assert sent.direct_gain == explicit_zero.direct_gain == 0.3
    assert sent.sends[0].bus == explicit_zero.sends[0].bus == aux.name
    assert sent.sends[0].gain == 0.4 and explicit_zero.sends[0].gain == 0

    written = exporter.write(
        score, output_response=PROFILE, effect_routing=result.effect_routing
    )
    assert written.complete, written.unimplemented
    assert 'fx1tomain=50\nfx1tomix=25' in written.contents
    assert 'effect1=0\n' in written.contents
    recovered = compile_effects(written.contents)
    assert recovered.complete and recovered.instrument is not None
    assert recovered.instrument.body.effect_buses == score.body.effect_buses
    assert [(s.direct_gain, s.sends) for s in recovered.instrument.body.slots] == [
        (s.direct_gain, s.sends) for s in score.body.slots
    ]
    assert recovered.effect_routing == result.effect_routing

    canonical = exporter.write(score, output_response=PROFILE)
    assert canonical.complete
    assert 'fx1tomain=75\nfx1tomix=0' in canonical.contents
    canonical_score = compile_effects(canonical.contents).instrument
    assert canonical_score is not None
    assert canonical_score.body.effect_buses == score.body.effect_buses
    assert not exporter.write(score, output_response='stereo_pairs').complete


def test_parallel_effects_round_trip_by_output_and_numeric_index() -> None:
    imported = compile_effects(
        dedent("""
        <effect> output=0 output=1 bus=fx1 directtomain=91
            fx1tomain=95 fx1tomix=25 fx2tomain=70 fx2tomix=96
        <effect> output=1 bus=fx1 bus=fx2 type=gain gain=-6
            fx01tomain=35 fx1tomain=40 fx2tomix=15 directtomain=30
        <effect> output=1 fx256tomix=60
        <global> sample=source.wav
        <region> key=60 output=0
        <group> output=1 effect1=40 effect2=35
        <region> key=61
        <region> key=62 effect2=65 effect02=0 effect256=10
        """)
    )
    assert imported.complete and (score := imported.instrument) is not None, (
        imported.unimplemented
    )
    names = [f'sfz-output-1-fx{n}' for n in (1, 2, 256)]
    assert [b.name for b in score.body.effect_buses] == names
    assert [(r.main, r.mix) for r in imported.effect_routing] == [
        (0.4, 0.25),
        (0.7, 0.15),
        (0, 0.6),
    ]
    assert [b.graph.processors[0] for b in score.body.effect_buses] == [
        Gain(name='gain', gain_db=0),
        Gain(name='gain', gain_db=-6),
        Gain(name='gain', gain_db=0),
    ]
    assert [s.direct_gain for s in score.body.slots] == [1, 0.3, 0.3]
    assert [[(e.bus, e.gain) for e in s.sends] for s in score.body.slots] == [
        [],
        [(names[0], 0.4), (names[1], 0.35)],
        [(names[0], 0.4), (names[1], 0), (names[2], 0.1)],
    ]
    written = exporter.write(
        score, output_response=PROFILE, effect_routing=imported.effect_routing
    )
    assert written.complete, written.unimplemented
    assert written.contents.count('directtomain=30') == 1
    assert 'bus=fx256\nfx256tomain=0\nfx256tomix=60' in written.contents
    assert 'effect2=0\neffect256=10' in written.contents
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None, restored.unimplemented
    assert restored.instrument.body.effect_buses == score.body.effect_buses
    assert restored.effect_routing == imported.effect_routing
    assert [s.sends for s in restored.instrument.body.slots] == [
        s.sends for s in score.body.slots
    ]


@pytest.mark.parametrize(
    'authored', ['', ' width=-100', ' width=0', ' width=37.5', ' width=100']
)
def test_static_width_effect_round_trips_its_channel_matrix(authored: str) -> None:
    imported = compile_effects(
        f'<effect> bus=fx1 type=width fx1tomix=50{authored}\n'
        '<region> sample=source.wav output=0 effect1=75'
    )
    assert imported.complete and (score := imported.instrument) is not None
    matrix = score.body.effect_buses[0].graph.processors[0]
    assert isinstance(matrix, ChannelMatrix)
    written = exporter.write(
        score, output_response=PROFILE, effect_routing=imported.effect_routing
    )
    assert written.complete
    assert 'type=width' in written.contents
    assert ('\nwidth=' in written.contents) == bool(authored)
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses
    assert restored.effect_routing == imported.effect_routing


def test_static_effect_chain_round_trips_in_authored_order() -> None:
    imported = compile_effects(
        dedent("""
        <effect> bus=fx1 type=gain gain=-6 directtomain=20
        <effect> bus=fx2 fx2tomix=30
        <effect> bus=fx1 type=filter filter_cutoff=800.125 filter_resonance=7.25
        <effect> bus=fx1 type=eq eq_freq=2000 eq_type=hshelf eq_gain=-9.25 eq_bw=1.5
        <effect> bus=fx1 type=width width=0
        <effect> bus=fx1 fx1tomain=25 fx1tomix=50
        <effect> bus=fx1 type=gain gain=0
        <region> sample=source.wav effect1=75 effect2=10
        """)
    )
    assert imported.complete and (score := imported.instrument) is not None
    chain, parallel = score.body.effect_buses
    first, filtered, equalized, width, last = chain.graph.processors
    assert isinstance(first, Gain) and first.gain_db == -6
    assert isinstance(filtered, Filter)
    section = filtered.filters[0]
    assert (section.response, section.cutoff_hz, section.q) == (
        FilterResponse.lowpass,
        800.125,
        10 ** (7.25 / 20),
    )
    assert isinstance(equalized, Equalizer)
    band = equalized.bands[0]
    assert (band.response, band.frequency_hz, band.gain_db, band.bandwidth_octaves) == (
        EqualizerResponse.high_shelf,
        2000,
        -9.25,
        1.5,
    )
    assert isinstance(width, ChannelMatrix)
    assert isinstance(last, Gain) and last.gain_db == 0
    assert chain.graph.dependencies() == {
        first.name: set(),
        filtered.name: {first.name},
        equalized.name: {filtered.name},
        width.name: {equalized.name},
        last.name: {width.name},
    }
    assert len(parallel.graph.processors) == 1
    reported = exporter.write(
        score, output_response=PROFILE, effect_routing=imported.effect_routing
    )
    assert reported.complete, reported.unimplemented
    assert reported.contents.count('directtomain=20') == 1
    assert reported.contents.count('fx1tomain=25') == 1
    restored = compile_effects(reported.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses
    assert restored.effect_routing == imported.effect_routing


def test_static_effect_chain_rejects_branches_on_export() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=gain gain=-6 fx1tomain=75\n'
        '<effect> bus=fx1 type=gain gain=3\n'
        '<region> sample=source.wav effect1=75'
    )
    assert imported.complete and (score := imported.instrument) is not None
    bus = score.body.effect_buses[0]
    wiring = [
        c.model_copy(update={'source': InputSource(input=bus.graph.inputs[0].name)})
        for c in bus.graph.connections
    ]
    crossfade = Crossfader(name='merged', law='linear')
    wiring.extend(
        Connection(
            processor=crossfade.name,
            port=port,
            source=ProcessorSource(processor=p.name),
        )
        for port, p in zip(('first', 'second'), bus.graph.processors, strict=True)
    )
    graph = type(bus.graph).model_validate(
        bus.graph.model_copy(
            update={
                'processors': [*bus.graph.processors, crossfade],
                'connections': wiring,
                'output': ProcessorSource(processor=crossfade.name),
            }
        ).model_dump()
    )
    body = score.body.model_copy(
        update={'effect_buses': [bus.model_copy(update={'graph': graph})]}
    )
    written = exporter.write(
        score.model_copy(update={'body': body}), output_response=PROFILE
    )
    assert not written.complete
    assert InstrumentLocation(path='body.effect_buses[0]') in [
        d.location for d in written.unimplemented
    ]
    assert '<effect>' not in written.contents


@pytest.mark.parametrize('authored', ['gain=0', 'gain=-6'])
def test_main_bus_replaces_dry_signal_with_implicit_unity_sends(authored: str) -> None:
    imported = compile_effects(
        f'<effect> output=1 type=gain {authored} directtomain=30\n'
        '<region> sample=source.wav output=0 key=60\n'
        '<region> sample=source.wav output=1 key=61\n'
    )
    assert imported.complete and (score := imported.instrument) is not None
    (bus,) = score.body.effect_buses
    dry, routed = score.body.slots
    assert dry.direct_gain == 1 and not dry.sends
    assert routed.direct_gain == 0 and len(routed.sends) == 1
    assert (routed.sends[0].bus, routed.sends[0].gain) == (bus.name, 1)
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    assert 'bus=main\n' in written.contents and 'directtomain=30\n' in written.contents
    assert 'effect0=' not in written.contents
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses
    assert restored.effect_routing == imported.effect_routing

    changed = routed.model_copy(update={'sends': []})
    score = score.model_copy(
        update={'body': score.body.model_copy(update={'slots': [dry, changed]})}
    )
    unsupported = exporter.write(score, output_response=PROFILE)
    assert not unsupported.complete
    assert '<effect>' not in unsupported.contents


def test_direct_only_main_routing_round_trips_without_an_effect_graph() -> None:
    imported = compile_effects(
        '<effect> output=1 directtomain=0\n<region> sample=source.wav output=1'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.slots[0].direct_gain == 0
    assert not score.body.effect_buses
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    assert '<effect>\noutput=1\ndirecttomain=0\n' in written.contents
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.slots[0].direct_gain == 0
    assert [r.output for r in restored.instrument.body.slots[0].channels] == [
        'aux-left',
        'aux-right',
    ]
    assert not restored.instrument.body.effect_buses
    assert not exporter.write(score, output_response='stereo_pairs').complete


def test_static_width_effect_rejects_noncanonical_channel_matrix() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=width fx1tomix=50 width=37.5\n'
        '<region> sample=source.wav effect1=75'
    )
    assert imported.complete and (score := imported.instrument) is not None
    bus = score.body.effect_buses[0]
    matrix = bus.graph.processors[0]
    changed = matrix.model_copy(update={'coefficients': [[0.5, 0.5], [0.5, 0.5]]})
    graph = bus.graph.model_copy(update={'processors': [changed]})
    body = score.body.model_copy(
        update={'effect_buses': [bus.model_copy(update={'graph': graph})]}
    )
    written = exporter.write(
        score.model_copy(update={'body': body}), output_response=PROFILE
    )
    assert not written.complete
    assert InstrumentLocation(path='body.effect_buses[0]') in [
        d.location for d in written.unimplemented
    ]
    assert '<effect>' not in written.contents


@pytest.mark.parametrize(
    'effect',
    [
        '<effect> bus=fx1 type=fverb reverb_input_oncc1=2 fx1tomain=50',
        '<effect> bus=fx1 type=gain gain_oncc1=6 fx1tomain=50',
        '<effect> bus=fx1 type=width width_oncc1=30 fx1tomain=50',
        '<effect> bus=fx1 type=width width=101 fx1tomain=50',
        '<effect> bus=fx1 type=filter filter_resonance=97 fx1tomain=50',
        '<effect> bus=fx1 type=filter filter_cutoff=20001 fx1tomain=50',
        '<effect> bus=fx1 type=filter filter_cutoff=800 filter_type=lpf_1p',
        '<effect> bus=fx1 type=filter filter_cutoff=800 filter_cutoff_oncc1=90',
        '<effect> bus=fx1 type=gain filter_cutoff=800 fx1tomain=50',
        '<effect> bus=fx1 type=eq eq_freq=-1 eq_gain=6 fx1tomain=50',
        '<effect> bus=fx1 type=eq eq_freq=800 eq_gain=97 fx1tomain=50',
        '<effect> bus=fx1 type=eq eq_freq=800 eq_freq_oncc1=400 fx1tomain=50',
        '<effect> bus=fx1 type=rectify rectify_oncc1=50 fx1tomain=50',
        '<effect> bus=fx1 type=rectify rectify_mode=unknown fx1tomain=50',
        '<effect> bus=fx1 type=lofi bitred_oncc1=50 fx1tomain=50',
        '<effect> bus=fx1 type=lofi decim=0.000001 fx1tomain=50',
        '<effect> bus=fx1 type=apan apan_freq_oncc1=4 fx1tomain=50',
        '<effect> bus=fx1 type=apan apan_waveform=12 fx1tomain=50',
        '<effect> bus=fx1 type=apan apan_freq=1e30 fx1tomain=50',
        '<effect> bus=fx1 type=limiter gain=6 fx1tomain=50',
        '<effect> bus=fx1 type=gate gate_stlink=2 fx1tomain=50',
        '<effect> bus=fx1 type=gate gate_hold_oncc1=2 fx1tomain=50',
        '<effect> bus=fx1 type=gate gate_release=11 fx1tomain=50',
        '<effect> bus=fx1 type=comp comp_stlink=0.5 fx1tomain=50',
        '<effect> bus=fx1 type=comp comp_gain_oncc1=2 fx1tomain=50',
        '<effect> bus=fx1 type=comp comp_ratio=0.5 fx1tomain=50',
        '<effect> bus=fx1 type=strings strings_wet_oncc1=2 fx1tomain=50',
        '<effect> bus=fx1 type=strings strings_number=89 fx1tomain=50',
        '<effect> bus=fx1 type=strings strings_number=1.5 fx1tomain=50',
        '<effect> bus=fx1 type=disto disto_stages=5 fx1tomain=50',
        '<effect> bus=fx1 type=disto disto_depth_oncc1=2 fx1tomain=50',
        '<effect> bus=fx1 type=gain apan_depth=30 fx1tomain=50',
        '<effect> bus=fx1 fx1tomain=101',
        '<effect> bus=fx1 fx1tomain=50\n'
        '<effect> bus=main type=fverb reverb_type=unknown',
        '<effect> bus=fx1 type=gain gain=6 fx1tomain=50\n'
        '<effect> bus=fx1 type=fverb reverb_predelay=11',
        '<effect> bus=fx1 fx1tomain=50 fx1tofx2=100',
        '<effect> bus=fx257 fx257tomain=50',
    ],
)
def test_unqualified_effect_sections_retain_included_source_diagnostics(
    effect: str,
) -> None:
    source = parser.parse(
        '#include "effects.sfz"\n<region> sample=source.wav effect1=20',
        include_loader=lambda _: effect,
        source_name='main.sfz',
    )
    qualified = compile_effects(source, PROFILE)
    default = compile_effects(source, 'stereo_pairs')
    assert qualified.unimplemented == default.unimplemented
    assert qualified.instrument == default.instrument
    assert any(
        isinstance(i.location, SfzLocation) and i.location.file == 'effects.sfz'
        for i in qualified.unimplemented
    )


def test_stale_sfizz_return_split_is_reported_on_export() -> None:
    result = compile_effects(
        '<effect> bus=fx1 fx1tomain=25 fx1tomix=50\n'
        '<region> sample=source.wav effect1=100'
    )
    assert result.complete and (score := result.instrument) is not None
    stale = result.effect_routing[0].model_copy(update={'mix': 0.25})
    exported = exporter.write(score, output_response=PROFILE, effect_routing=[stale])
    assert not exported.complete
    assert InstrumentLocation(path='body.effect_buses[0].returns') in [
        d.location for d in exported.unimplemented
    ]
    assert '<effect>' not in exported.contents


def test_supported_effects_and_inherited_sends_resolve_across_include_boundaries() -> (
    None
):
    source = parser.parse(
        '#include "effects.sfz"\n<region> sample=source.wav',
        include_loader=lambda _: (
            '<effect> bus=fx1 fx1tomain=90 fx1tomix=80\n<global> effect1=50'
        ),
        source_name='main.sfz',
    )
    result = compile_effects(source)
    assert result.complete and (score := result.instrument) is not None
    assert score.body.slots[0].sends[0].gain == 0.5
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    assert 'fx1tomain=100\nfx1tomix=70' in written.contents


def test_static_spectral_effects_export_effective_settings_at_pinned_clamps() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=filter filter_resonance=90 fx1tomain=50\n'
        '<effect> bus=fx1 type=eq eq_freq=0 eq_bw=0.005 eq_gain=84\n'
        '<effect> bus=fx1 type=eq eq_freq=20000 eq_bw=3.95 eq_gain=6\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    assert 'filter_cutoff=1.0\nfilter_resonance=60.0\n' in written.contents
    assert 'eq_freq=1.0\neq_bw=0.01\neq_gain=60.0\n' in written.contents
    assert 'eq_freq=20000.0\neq_bw=4.0\neq_gain=6.0\n' in written.contents
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


@pytest.mark.parametrize(
    ('settings', 'amount'),
    [('', 0.0), ('rectify=100', 0.5), ('rectify_mode=full rectify=37.5', 0.375)],
)
def test_rectifier_exports_the_equivalent_full_wave_blend(
    settings: str, amount: float
) -> None:
    imported = compile_effects(
        f'<effect> bus=fx1 type=rectify fx1tomain=90 {settings}\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        Rectifier(name='rectify', amount=amount)
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    assert f'rectify_mode=full\nrectify={100 * amount!r}\n' in written.contents
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


def test_lofi_round_trips_independent_reduction_and_decimation() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=lofi bitred=22.5 decim=64.125 fx1tomain=80\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        Lofi(name='lofi', bit_reduction=22.5, decimation=64.125)
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


@pytest.mark.parametrize(
    ('authored', 'phase'), [('-1.375', 0.625), ('-1e-8', 1.0), ('1', 0.0)]
)
def test_auto_pan_round_trips_wave_and_wrapped_phase(
    authored: str, phase: float
) -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=apan apan_waveform=3 apan_freq=147.25 '
        f'apan_phase={authored} apan_depth=83.75 apan_dry=7.5 apan_wet=72.125 '
        'fx1tomain=80\n<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        AutoPan(
            name='apan',
            wave=AutoPanWave.square,
            frequency_hz=147.25,
            phase_offset=phase,
            depth=0.8375,
            dry=0.075,
            wet=0.72125,
        )
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


@pytest.mark.parametrize(
    ('settings', 'threshold', 'attack', 'release', 'hold'),
    [
        ('', 0, 0, 0, 0),
        (
            'gate_stlink=0 gate_threshold=-19.5 gate_attack=0.004 '
            'gate_release=0.07 gate_hold=0.013',
            -19.5,
            0.004,
            0.07,
            0.013,
        ),
    ],
)
def test_static_gate_round_trips_independent_detector(
    settings: str, threshold: float, attack: float, release: float, hold: float
) -> None:
    imported = compile_effects(
        f'<effect> bus=fx1 type=gate fx1tomain=70 {settings}\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        OversampledGate(
            name='gate',
            threshold_db=threshold,
            attack_seconds=attack,
            release_seconds=release,
            hold_seconds=hold,
        )
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


@pytest.mark.parametrize(
    ('processor', 'definition'),
    [
        ('gate', OversampledGate(name='gate', detector_link='callback_held_right')),
        (
            'comp',
            OversampledCompressor(name='comp', detector_link='callback_held_right'),
        ),
    ],
)
def test_static_linked_dynamics_round_trip_callback_held_detection(
    processor: str, definition: OversampledGate | OversampledCompressor
) -> None:
    imported = compile_effects(
        f'<effect> bus=fx1 type={processor} {processor}_stlink=1 fx1tomain=70\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [definition]
    written = exporter.write(
        score, output_response=PROFILE, effect_routing=imported.effect_routing
    )
    assert written.complete
    assert f'{processor}_stlink=1' in written.contents
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


def test_static_compressor_preserves_input_gain_and_dynamics() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=comp comp_stlink=0 comp_threshold=-21.5 '
        'comp_attack=0.004 comp_release=0.07 comp_ratio=7.25 '
        'comp_gain=6.125 fx1tomain=70\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        OversampledCompressor(
            name='comp',
            threshold_db=-21.5,
            attack_seconds=0.004,
            release_seconds=0.07,
            ratio=7.25,
            input_gain_db=6.125,
        )
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


@pytest.mark.parametrize(
    ('settings', 'count', 'wet'),
    [
        ('', 88, 0),
        ('strings_number=0 strings_wet=100', 0, 1),
        ('strings_number=2 strings_wet=85.25', 2, 0.8525),
    ],
)
def test_static_strings_preserve_bank_size_and_return(
    settings: str, count: int, wet: float
) -> None:
    imported = compile_effects(
        f'<effect> bus=fx1 type=strings {settings} fx1tomain=70\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        SympatheticStrings(name='strings', count=count, wet=wet)
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


@pytest.mark.parametrize(
    ('previous', 'mix'),
    [
        ('', 0.375),
        ('<effect> bus=fx2 fx2tomain=25\n', 0.375),
        ('<effect> bus=fx1 fx1tomain=50\n', 1),
        ('<effect> bus=fx1 type=gain gain=0\n', 1),
    ],
)
def test_distortion_wet_blend_depends_on_position_in_each_bus(
    previous: str, mix: float
) -> None:
    imported = compile_effects(
        previous + '<effect> bus=fx1 type=disto disto_dry=87.5 disto_depth=35 '
        'disto_tone=60.25 disto_stages=4 disto_wet=37.5 fx1tomain=70\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    processors = score.body.effect_buses[0].graph.processors
    assert processors[-1] == HysteresisDistortion(
        name=processors[-1].name,
        input_gain=0.875,
        depth=0.35,
        tone=0.6025,
        stages=4,
        mix=mix,
    )
    written = exporter.write(
        score, output_response=PROFILE, effect_routing=imported.effect_routing
    )
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


def test_export_rejects_partial_distortion_blend_after_another_stage() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=gain gain=0 fx1tomain=70\n'
        '<effect> bus=fx1 type=disto disto_dry=100\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    (bus,) = score.body.effect_buses
    gain, distortion = bus.graph.processors
    graph = bus.graph.model_copy(
        update={'processors': [gain, distortion.model_copy(update={'mix': 0.375})]}
    )
    body = score.body.model_copy(
        update={'effect_buses': [bus.model_copy(update={'graph': graph})]}
    )
    written = exporter.write(
        score.model_copy(update={'body': body}),
        output_response=PROFILE,
        effect_routing=imported.effect_routing,
    )
    assert not written.complete
    assert any(
        d.location == InstrumentLocation(path='body.effect_buses[0]')
        for d in written.unimplemented
    )


@pytest.mark.parametrize(
    ('profile', 'max_decay'),
    [
        ('large_room', 0.65),
        ('mid_room', 0.5),
        ('small_room', 0.05),
        ('large_hall', 0.9),
        ('mid_hall', 0.75),
        ('small_hall', 0.5),
        ('chamber', 0.95),
    ],
)
def test_fverb_profiles_round_trip_their_effective_settings(
    profile: str, max_decay: float
) -> None:
    imported = compile_effects(
        f'<effect> bus=fx1 type=fverb reverb_type={profile} reverb_input=92.5 '
        'reverb_dry=37.5 reverb_wet=50 reverb_size=25 reverb_predelay=0.1 '
        'reverb_tone=87.5 reverb_damp=25 fx1tomain=70\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    (processor,) = score.body.effect_buses[0].graph.processors
    assert isinstance(processor, PlateReverb)
    assert processor.decay == max_decay * 0.625
    assert processor.input_gain == 0.925
    assert processor.wet_gain == 0.3
    assert processor.damping_hz == processor.tone_hz
    written = exporter.write(
        score, output_response=PROFILE, effect_routing=imported.effect_routing
    )
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


def test_static_limiter_round_trips_the_peak_follower() -> None:
    imported = compile_effects(
        '<effect> bus=fx1 type=limiter fx1tomain=70\n'
        '<region> sample=source.wav effect1=50'
    )
    assert imported.complete and (score := imported.instrument) is not None
    assert score.body.effect_buses[0].graph.processors == [
        PeakFollowerLimiter(name='limiter')
    ]
    written = exporter.write(score, output_response=PROFILE)
    assert written.complete
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses


def test_static_buses_round_trip_with_generated_and_file_slots() -> None:
    result = compile_effects(
        '<effect> output=1 bus=fx1 directtomain=20 fx1tomix=60\n'
        '<group> output=1 effect1=75\n'
        '<region> sample=*sine key=69\n'
        '<region> sample=source.wav key=60 effect1=25'
    )
    assert result.complete and (score := result.instrument) is not None
    generated, file = score.body.slots
    assert isinstance(generated, GeneratedSampleSlot) and isinstance(file, SampleSlot)
    assert generated.direct_gain == file.direct_gain == 0.2
    assert (
        generated.sends[0].bus == file.sends[0].bus == score.body.effect_buses[0].name
    )
    assert generated.sends[0].gain == 0.75 and file.sends[0].gain == 0.25
    written = exporter.write(
        score,
        output_response=PROFILE,
        effect_routing=result.effect_routing,
        generated_source_response='sfizz_fixed_phase',
    )
    assert written.complete, written.unimplemented
    restored = compile_effects(written.contents)
    assert restored.complete and restored.instrument is not None
    assert restored.instrument.body.effect_buses == score.body.effect_buses
    assert [(type(s), s.sends) for s in restored.instrument.body.slots] == [
        (type(s), s.sends) for s in score.body.slots
    ]


def compile_effects(
    text: str | SfzSource, response: OutputResponse = 'sfizz_static_buses'
) -> SfzCompileResult:
    return compiler.compile_instrument(
        parser.parse(text) if isinstance(text, str) else text,
        name='effects',
        title='Effects',
        assets={
            'source.wav': AudioMetadata(
                channels=1,
                sample_rate=48000,
                encoding='pcm_s16le',
                byte_length=96000,
                sha256='0' * 64,
                frames=48000,
                embedded_loop_known=True,
            )
        },
        output_timebase=Timebase(name='output', rate=Rate(numerator=48000)),
        output_channels=['left', 'right', 'aux-left', 'aux-right'],
        output_response=response,
        generated_source_response='sfizz_fixed_phase',
    )


PROFILE: OutputResponse = 'sfizz_static_buses'
