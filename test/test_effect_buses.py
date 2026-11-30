from textwrap import dedent

import pytest
from ufor.audio_effects import Gain
from ufor.samples.instrument import GeneratedSampleSlot, SampleSlot
from ufor.samples.metadata import AudioMetadata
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


@pytest.mark.parametrize(
    'effect',
    [
        '<effect> bus=fx1 type=fverb fx1tomain=50',
        '<effect> bus=fx1 type=gain gain_oncc1=6 fx1tomain=50',
        '<effect> bus=fx1 fx1tomain=101',
        '<effect> bus=fx1 fx1tomain=50\n<effect> bus=main type=gain gain=-6',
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
