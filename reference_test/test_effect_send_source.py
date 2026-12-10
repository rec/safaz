import subprocess
from itertools import pairwise
from math import cos, pi
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from middy.messages import NoteOn
from ufor.instrument_trace import TraceAction
from ufor.interface import ScoreReference

from safaz import exporter, reader
from safaz.model import SfzCompileResult, SfzMidiBindingRequest


@pytest.mark.parametrize(
    ('direct', 'to_main', 'to_mix', 'gain_db'),
    [
        (0, 50, 0, None),
        (0, 0, 25, None),
        (0, 50, 25, None),
        (30, 50, 25, None),
        (30, 50, 25, -6),
        (30, 50, 25, 6),
    ],
    ids=[
        'main-return',
        'mix-return',
        'combined-returns',
        'dry-and-returns',
        'gain-cut',
        'gain-boost',
    ],
)
def test_sfizz_sums_dry_and_effect_returns_within_the_selected_pair(
    direct: int,
    to_main: int,
    to_mix: int,
    gain_db: int | None,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Effect-send routing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'effect-send-{direct}-{to_main}-{to_mix}-{gain_db}'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    effect = '' if gain_db is None else f' type=gain gain={gain_db}'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<effect> output=1 bus=fx1 directtomain={direct} '
        f'fx1tomain={to_main} fx1tomix={to_mix}{effect}\n'
        '<global> sample=source.wav loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '<region> key=60 output=0 pan=-100 effect1=100\n'
        '<group> output=1 effect1=40\n'
        '<region> key=61 pan=-100\n'
        '<region> key=62 pan=100 effect1=0\n'
        '<region> key=63 pan=-100 effect1=65\n'
    )
    onsets = [256, 512, 768, 1024]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{onset} n {key} 127\n' for key, onset in enumerate(onsets, 60))
    )
    raw = folder / 'output.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), '4'], check=True, timeout=120
    )
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)
    soundfile.write(raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT')

    # Both left-panned voices feed the same bus. Its gain applies to both returns.
    dry = direct / 100
    effect_gain = 10 ** ((gain_db or 0) / 20)
    wet = effect_gain * (to_main + to_mix) / 100
    voice_gain = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    levels = [
        (1, 0, 0, 0),
        (1, 0, dry + 0.4 * wet, 0),
        (1, 0, dry + 0.4 * wet, dry),
        (1, 0, 2 * dry + (0.4 + 0.65) * wet, dry),
    ]
    for onset, expected in zip(onsets, levels, strict=True):
        np.testing.assert_allclose(
            rendered[onset + 64 : onset + 128],
            np.broadcast_to(np.asarray(expected) * voice_gain, (64, 4)),
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )

    portable = folder / 'portable.sfz'
    # The main pair has an authored send but no wet return in the source case.
    portable.write_text('<effect> output=0 bus=fx1\n' + sfz.read_text())
    imported = reader.read(
        portable,
        output_channels=['left', 'right', 'aux-left', 'aux-right'],
        output_response='sfizz_static_buses',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = exporter.write(
        imported.instrument,
        midi_binding=imported.binding,
        output_response='sfizz_static_buses',
        effect_routing=imported.effect_routing,
    )
    assert exported.complete, exported.unimplemented
    round_trip = folder / 'round-trip.sfz'
    round_trip.write_text(exported.contents)
    round_trip_raw = folder / 'round-trip.f32'
    subprocess.run(
        [probe, str(round_trip), str(events), str(round_trip_raw), '4'],
        check=True,
        timeout=120,
    )
    restored = np.fromfile(round_trip_raw, dtype=np.float32).reshape(-1, 4)
    soundfile.write(
        round_trip_raw.with_suffix('.wav'), restored, harness.RATE, subtype='FLOAT'
    )
    for onset in onsets:
        frames = slice(onset + 64, onset + 128)
        np.testing.assert_allclose(
            restored[frames], rendered[frames], rtol=0, atol=harness.FLOAT_ERROR
        )

    _compare_renderers(imported, folder, onsets, rendered)


@pytest.mark.parametrize(
    ('width', 'same', 'cross'),
    [
        (None, 0, 4094),
        (-100, 2067, 2027),
        (0, 2047, 2047),
        (37.5, 2039, 2055),
        (100, 2027, 2067),
    ],
    ids=['omitted', 'negative', 'midpoint', 'fractional', 'positive'],
)
def test_static_effect_width_uses_pinned_crossmix(
    width: float | None,
    same: int,
    cross: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Effect-send routing requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'effect-width-{width}'
    folder.mkdir()
    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    setting = '' if width is None else f' width={width}'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<effect> output=1 bus=fx1 directtomain=30 fx1tomain=50 '
        f'fx1tomix=25 type=width{setting}\n'
        '<global> sample=source.wav end=4095 loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '<region> key=60 output=0 pan=-100\n'
        '<group> output=1 effect1=40\n'
        '<region> key=61 pan=-100\n'
        '<region> key=62 pan=100 effect1=65\n'
    )
    onsets = [256, 512, 768]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{onset} n {key} 127\n' for key, onset in enumerate(onsets, 60))
    )
    raw = folder / 'reference.f32'
    subprocess.run(
        [probe, str(sfz), str(events), str(raw), '4'], check=True, timeout=120
    )
    reference = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)[: harness.RATE]
    assert len(reference) == harness.RATE
    soundfile.write(raw.with_suffix('.wav'), reference, harness.RATE, subtype='FLOAT')

    # Width.cpp normalizes the percentage twice for explicit values. These
    # indices are the resulting Panning.cpp table entries.
    diagonal = cos(same * pi / (2 * 4094))
    off_diagonal = cos(cross * pi / (2 * 4094))
    voice_gain = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    wet_left, wet_right = 0.4 * 0.75, 0.65 * 0.75
    expected = [
        (1, 0, 0, 0),
        (1, 0, 0.3 + wet_left * diagonal, wet_left * off_diagonal),
        (
            1,
            0,
            0.3 + wet_left * diagonal + wet_right * off_diagonal,
            0.3 + wet_left * off_diagonal + wet_right * diagonal,
        ),
    ]
    for onset, levels in zip(onsets, expected, strict=True):
        np.testing.assert_allclose(
            reference[onset + 64 : onset + 128],
            np.broadcast_to(np.asarray(levels) * voice_gain, (64, 4)),
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )

    imported = reader.read(
        sfz,
        output_channels=['left', 'right', 'aux-left', 'aux-right'],
        output_response='sfizz_static_buses',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = exporter.write(
        imported.instrument,
        midi_binding=imported.binding,
        output_response='sfizz_static_buses',
        effect_routing=imported.effect_routing,
    )
    assert exported.complete, exported.unimplemented
    restored = folder / 'round-trip.sfz'
    restored.write_text(exported.contents)
    restored_raw = folder / 'round-trip.f32'
    subprocess.run(
        [probe, str(restored), str(events), str(restored_raw), '4'],
        check=True,
        timeout=120,
    )
    rendered = np.fromfile(restored_raw, dtype=np.float32).reshape(-1, 4)
    rendered = rendered[: harness.RATE]
    soundfile.write(
        restored_raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT'
    )
    np.testing.assert_array_equal(rendered, reference)
    _compare_renderers(imported, folder, onsets, reference)


@pytest.mark.parametrize(
    ('stage', 'bus', 'step_response'),
    [
        pytest.param(
            'type=filter filter_cutoff=1700.5', 'fx1', False, id='filter-defaults'
        ),
        pytest.param(
            'type=filter filter_cutoff=1700.5', 'main', False, id='main-filter'
        ),
        pytest.param('type=filter', 'fx1', True, id='omitted-cutoff'),
        pytest.param('type=filter filter_cutoff=0', 'fx1', True, id='zero-cutoff'),
        pytest.param(
            'type=filter filter_cutoff=1700.5 filter_resonance=90',
            'fx1',
            False,
            id='resonance-clamp',
        ),
        *[
            pytest.param(
                'type=filter filter_cutoff=1700.5 filter_resonance=9.25 '
                f'filter_type={k}',
                'fx1',
                False,
                id=k,
            )
            for k in ('lpf_2p', 'hpf_2p', 'bpf_2p', 'brf_2p')
        ],
        pytest.param(
            'type=eq eq_freq=1700.5 eq_gain=9.25', 'fx1', False, id='eq-defaults'
        ),
        pytest.param(
            'type=eq eq_type=lshelf eq_gain=12', 'fx1', True, id='omitted-eq-frequency'
        ),
        pytest.param(
            'type=eq eq_freq=1700.5 eq_gain=84 eq_bw=0.005',
            'fx1',
            False,
            id='eq-gain-bandwidth-clamps',
        ),
        pytest.param(
            'type=eq eq_freq=20000 eq_gain=6 eq_bw=3.95',
            'fx1',
            False,
            id='eq-minimum-q',
        ),
        pytest.param('type=rectify', 'fx1', False, id='rectify-defaults'),
        pytest.param('type=lofi', 'fx1', False, id='lofi-bypass'),
        pytest.param('type=limiter', 'fx1', False, id='limiter-driven-fx'),
        pytest.param('type=limiter', 'main', False, id='limiter-driven-main'),
        pytest.param('type=gate', 'fx1', False, id='gate-defaults'),
        pytest.param('type=fverb', 'fx1', False, id='fverb-defaults'),
        pytest.param(
            'type=fverb reverb_input=100 reverb_dry=37.5 reverb_wet=75 '
            'reverb_predelay=0.1 reverb_type=mid_hall reverb_size=62.5',
            'main',
            False,
            id='fverb-predelay',
        ),
        pytest.param(
            'type=fverb reverb_input=85 reverb_wet=100 reverb_type=small_room '
            'reverb_tone=92.5 reverb_damp=31.25',
            'fx1',
            False,
            id='fverb-room',
        ),
        pytest.param('type=disto', 'main', False, id='disto-first-defaults'),
        pytest.param('type=disto', 'fx1', False, id='disto-later-defaults'),
        pytest.param(
            'type=disto disto_dry=87.5 disto_depth=36.5 '
            'disto_tone=65.25 disto_wet=37.5',
            'main',
            False,
            id='disto-first-blend',
        ),
        pytest.param(
            'type=disto disto_dry=100 disto_depth=65.75 disto_tone=92.5 '
            'disto_stages=4 disto_wet=0',
            'fx1',
            False,
            id='disto-later-four-stages',
        ),
        pytest.param('type=strings', 'fx1', False, id='strings-defaults'),
        pytest.param(
            'type=strings strings_number=0 strings_wet=100',
            'main',
            False,
            id='strings-empty-bank',
        ),
        pytest.param(
            'type=strings strings_number=2 strings_wet=85.25',
            'fx1',
            False,
            id='strings-two-notes',
        ),
        pytest.param(
            'type=strings strings_wet=100', 'main', False, id='strings-full-bank'
        ),
        pytest.param('type=comp', 'fx1', False, id='comp-defaults'),
        pytest.param(
            'type=comp comp_threshold=-26 comp_attack=0.00017 comp_release=0.0013 '
            'comp_ratio=6.25 comp_gain=10.5 comp_stlink=0',
            'main',
            False,
            id='comp-driven-main',
        ),
        pytest.param(
            'type=gate gate_threshold=-30 gate_attack=0.00015 '
            'gate_release=0.0008 gate_hold=0.00065 gate_stlink=0',
            'main',
            False,
            id='gate-attack-hold-release',
        ),
        pytest.param('type=lofi bitred=83.5', 'fx1', False, id='lofi-bitred'),
        pytest.param('type=lofi decim=61.25', 'main', False, id='lofi-decim'),
        pytest.param(
            'type=lofi bitred=71.5 decim=100', 'fx1', False, id='lofi-combined'
        ),
        pytest.param('type=apan', 'fx1', False, id='apan-defaults'),
        pytest.param(
            'type=apan apan_waveform=6 apan_depth=75 apan_dry=25 apan_wet=65',
            'main',
            False,
            id='apan-held',
        ),
        *[
            pytest.param(
                f'type=apan apan_waveform={i} apan_freq=453.125 '
                'apan_phase=-1.375 apan_depth=83.75 apan_dry=7.5 apan_wet=72.125',
                'main' if i % 2 else 'fx1',
                False,
                id=f'apan-wave-{i}',
            )
            for i in range(8)
        ],
        pytest.param('type=rectify rectify=100', 'fx1', False, id='rectify-half'),
        pytest.param(
            'type=rectify rectify_mode=full rectify=100',
            'fx1',
            False,
            id='rectify-full',
        ),
        pytest.param(
            'type=rectify rectify_mode=full rectify=37.5',
            'main',
            False,
            id='main-rectify-partial',
        ),
        *[
            pytest.param(
                f'type=eq eq_freq=1700.5 eq_gain={g} eq_bw=1.375 eq_type={k}',
                'fx1',
                False,
                id=k,
            )
            for k, g in [('peak', -9.25), ('lshelf', 6.5), ('hshelf', -6.5)]
        ],
    ],
)
def test_static_effect_preserves_stereo_response(
    stage: str,
    bus: str,
    step_response: bool,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Effect filters require the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'effect-response-{request.node.callspec.id}'
    folder.mkdir()
    excitation = np.zeros(harness.RATE)
    excitation[: harness.RATE if step_response else 1] = 0.125
    if stage.startswith('type=rectify'):
        excitation[32] = -0.125
    lofi = stage.startswith('type=lofi')
    limiter = stage == 'type=limiter'
    gate = stage.startswith('type=gate')
    compressor = stage.startswith('type=comp')
    strings = stage.startswith('type=strings')
    distortion = stage.startswith('type=disto')
    reverb = stage.startswith('type=fverb')
    dynamics = limiter or gate or compressor
    clocked = (
        lofi
        or dynamics
        or strings
        or distortion
        or reverb
        or stage.startswith('type=apan')
    )
    if clocked:
        # An excitation confined to the onset block keeps the pinned
        # stream's held boundary frame out of the processor comparison.
        time = np.arange(240) / harness.RATE
        if strings:
            excitation[: len(time)] = 0.31 * np.cos(2 * pi * 34.6478 * time)
        elif distortion:
            excitation[: len(time)] = 0.48 * np.sin(2 * pi * 937 * time)
        else:
            excitation[: len(time)] = 0.22 * np.cos(
                2 * pi * 749 * time
            ) + 0.16 * np.sin(2 * pi * 3200 * time)
    soundfile.write(folder / 'source.wav', excitation, harness.RATE, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    end = harness.RATE - 1 if step_response else 4095
    stage_gain = (
        0
        if distortion
        else 18
        if bus == 'fx1' and (limiter or stage == 'type=gate')
        else -6
    )
    main_drive = (
        '<effect> output=1 bus=main type=gain gain=18\n'
        if limiter and bus == 'main'
        else ''
    )
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<effect> output=1 bus=fx1 type=gain gain={stage_gain} '
        'directtomain=25 fx1tomix=65\n'
        f'{main_drive}'
        f'<effect> output=1 bus={bus} {stage}\n'
        f'<global> sample=source.wav end={end} '
        'loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0 output=1 effect1=75\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    onsets = [256, 30720 if clocked else 512]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} n {key} 127\n' for key, t in enumerate(onsets, 60)))
    imported = reader.read(
        sfz,
        output_channels=['left', 'right', 'aux-left', 'aux-right'],
        output_response='sfizz_static_buses',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = exporter.write(
        imported.instrument,
        midi_binding=imported.binding,
        output_response='sfizz_static_buses',
        effect_routing=imported.effect_routing,
    )
    assert exported.complete, exported.unimplemented
    restored = folder / 'round-trip.sfz'
    restored.write_text(exported.contents)
    audio = []
    for instrument in (sfz, restored):
        raw = instrument.with_suffix('.f32')
        rendered_instrument = instrument
        if step_response:
            # Keep sfizz's streaming preload cutoff out of the filter measurement.
            rendered_instrument = instrument.with_stem(f'{instrument.stem}-preloaded')
            rendered_instrument.write_text(
                instrument.read_text().replace(
                    '<control>', '<control> hint_ram_based=1', 1
                )
            )
        subprocess.run(
            [probe, str(rendered_instrument), str(events), str(raw), '4'],
            check=True,
            timeout=120,
        )
        rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)[: harness.RATE]
        assert len(rendered) == harness.RATE
        soundfile.write(
            raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT'
        )
        audio.append(rendered)
    reference, round_trip = audio
    for channel, onset in enumerate(onsets, 2):
        assert np.max(np.abs(reference[onset + 1 : onset + 64, channel])) > (
            25 * harness.FLOAT_ERROR
        )
    np.testing.assert_array_equal(round_trip, reference)
    _compare_renderers(
        imported,
        folder,
        onsets,
        reference,
        comparison=(
            -256 if distortion else 0,
            12288
            if strings or reverb
            else 8192
            if lofi or dynamics or distortion
            else 32000
            if step_response
            else 256,
        ),
        replay_offset=6144
        if reverb
        else 384
        if lofi or strings or distortion
        else 128
        if dynamics
        else 16,
        # The four-stage cascade's measured end-to-end peak is 3.94e-6.
        tolerance=5e-6 if 'disto_stages=4' in stage else harness.FLOAT_ERROR,
    )


@pytest.mark.parametrize('mode', ['parallel', 'fx-chain', 'main-chain'])
def test_static_buses_match_pinned_and_round_trip(
    mode: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Parallel effect buses require the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'effect-{mode}'
    folder.mkdir()
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, 1 / 32),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    first_stage = ' type=width width=0' if mode == 'fx-chain' else ''
    continuation = (
        '<effect> output=1 bus=fx1 type=gain gain=-6\n'
        '<effect> output=1 bus=fx1 type=width width=0\n'
        '<effect> output=1 bus=fx1 type=gain gain=0\n'
        if mode == 'fx-chain'
        else ''
    )
    if mode == 'main-chain':
        continuation = (
            '<effect> output=1 bus=main type=gain gain=-6\n'
            '<effect> output=1 type=gain gain=3\n'
        )
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<effect> output=1 bus=fx1 directtomain=65 fx1tomain=50 '
        f'fx2tomain=20{first_stage}\n'
        '<effect> output=1 bus=fx2 directtomain=30 type=gain gain=-6 '
        'fx1tomix=25 fx2tomix=40\n'
        f'{continuation}'
        '<global> sample=source.wav end=4095 loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '<region> key=60 output=0 pan=-100\n'
        '<master> effect2=35\n'
        '<group> output=1 effect1=40\n'
        '<region> key=61 pan=-100\n'
        '<region> key=62 pan=100 effect1=10 effect2=0\n'
        '<region> key=63 pan=-100 effect1=65 effect2=75\n'
    )
    onsets = [256, 512, 768, 1024]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{onset} n {key} 127\n' for key, onset in enumerate(onsets, 60))
    )
    imported = reader.read(
        sfz,
        output_channels=['left', 'right', 'aux-left', 'aux-right'],
        output_response='sfizz_static_buses',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = exporter.write(
        imported.instrument,
        midi_binding=imported.binding,
        output_response='sfizz_static_buses',
        effect_routing=imported.effect_routing,
    )
    assert exported.complete, exported.unimplemented
    round_trip = folder / 'round-trip.sfz'
    round_trip.write_text(exported.contents)

    pinned = []
    for instrument in (sfz, round_trip):
        raw = instrument.with_suffix('.f32')
        subprocess.run(
            [probe, str(instrument), str(events), str(raw), '4'],
            check=True,
            timeout=120,
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 4)[: harness.RATE]
        soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
        pinned.append(audio)
    np.testing.assert_array_equal(pinned[1], pinned[0])
    if mode == 'fx-chain':
        # Two half-power width matrices multiply to an all-ones matrix.
        # FX2 stays independent and carries only the left-hand voices.
        step_gain = 10 ** (-6 / 20)
        normalization = 10 ** (3 / 20) * harness.MASTER_GAIN / 32
        fx1 = (0.4 + 0.1 + 0.65) * 0.75 * step_gain
        fx2 = (0.35 + 0.75) * 0.60 * step_gain
        expected = np.asarray([1, 0, 0.60 + fx1 + fx2, 0.30 + fx1]) * normalization
        np.testing.assert_allclose(
            pinned[0][1088:1152],
            np.broadcast_to(expected, (64, 4)),
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
    if mode == 'main-chain':
        normalization = 10 ** (3 / 20) * harness.MASTER_GAIN / 32
        direct = 0.30 * 10 ** (-3 / 20)
        fx2 = (0.35 + 0.75) * 0.60 * 10 ** (-6 / 20)
        expected = (
            np.asarray(
                [1, 0, 2 * direct + (0.4 + 0.65) * 0.75 + fx2, direct + 0.1 * 0.75]
            )
            * normalization
        )
        np.testing.assert_allclose(
            pinned[0][1088:1152],
            np.broadcast_to(expected, (64, 4)),
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
    _compare_renderers(imported, folder, onsets, pinned[0])


def _compare_renderers(
    imported: SfzCompileResult,
    folder: Path,
    onsets: list[int],
    reference: np.ndarray,
    *,
    comparison: tuple[int, int] = (64, 128),
    replay_offset: int | None = None,
    tolerance: float = harness.FLOAT_ERROR,
    callback_frames: int | None = None,
) -> None:
    score, binding = imported.instrument, imported.binding
    assert score is not None and binding is not None
    converter = MidiConverter(source='keys', binding=binding, instrument=score)
    events = [
        e
        for key, onset in enumerate(onsets, 60)
        for e in converter.feed(
            NoteOn(channel=1, note=key, velocity=127), tick=onset, ordinal=0
        )
    ]
    actions: list[TraceAction] = list(
        sample_instrument.prepare_trace(score.body, events, seed=0).actions
    )
    decoded, _ = soundfile.read(folder / 'source.wav', always_2d=True)
    prepared = sample_instrument.prepare(score, {score.assets[0].name: decoded})
    block_size = callback_frames or 256
    engine = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared, voices=4)}, block_size
    )
    live = np.empty(reference.shape, dtype=np.float64)
    boundaries = list(range(0, harness.RATE, block_size)) + [harness.RATE]
    split = onsets[0] + replay_offset if replay_offset is not None else None
    if split is not None and split not in boundaries:
        assert callback_frames is None
        boundaries.append(split)
        boundaries.sort()
    for first, last in pairwise(boundaries):
        batch = [a for a in actions if first <= a.tick < last]
        snapshot = engine.snapshot() if first == split else None
        engine.advance_into({'sampler': batch}, [], first, last, live[first:last])
        if snapshot is not None:
            repeated = np.empty_like(live[first:last])
            engine.restore(snapshot)
            engine.advance_into({'sampler': batch}, [], first, last, repeated)
            np.testing.assert_array_equal(repeated, live[first:last])
    offline = {}
    for backend in ('numpy', 'native'):
        sampler = sample_instrument.OfflineSampler(prepared, backend)
        if callback_frames is None:
            offline[backend] = sampler.advance(actions, 0, harness.RATE)
        else:
            offline[backend] = np.concatenate(
                [
                    sampler.advance(
                        [a for a in actions if first <= a.tick < last], first, last
                    )
                    for first, last in pairwise(boundaries)
                ]
            )
    for backend, rendered in (*offline.items(), ('native-live', live)):
        audio = rendered * harness.MASTER_GAIN
        suffix = f'-{block_size}' if callback_frames is not None else ''
        soundfile.write(
            folder / f'enge-{backend}{suffix}.wav', audio, harness.RATE, subtype='FLOAT'
        )
        for onset in onsets:
            frames = slice(onset + comparison[0], onset + comparison[1])
            np.testing.assert_allclose(
                audio[frames],
                reference[frames],
                rtol=0,
                atol=tolerance,
                err_msg=f'{backend} effect-bus response at frame {onset}',
            )
