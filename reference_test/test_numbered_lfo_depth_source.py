import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    SamplerSnapshot,
    prepare,
)
from middy.messages import ControlChange, NoteOn
from ufor.instrument_trace import TraceAction
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.exporter import write
from safaz.model import SfzCompileResult, SfzMidiBindingRequest
from safaz.reader import read

FLEX_HOLD = 'eg1_time0=0 eg1_level0=-1 eg1_time1=0.0625 eg1_level1=0 '


@pytest.mark.parametrize('prefix', ['lfo1', 'eg1'])
@pytest.mark.parametrize(
    ('pitch_cc', 'volume_cc'),
    [(0, 0), (127, 0), (127, 127), (0, 127)],
    ids=['base', 'pitch', 'pitch-and-volume', 'volume'],
)
def test_numbered_generators_have_independent_pitch_and_volume_depths(
    prefix: str,
    pitch_cc: int,
    volume_cc: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generator depth qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'{prefix}-pitch-volume-depth-{pitch_cc}-{volume_cc}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2))
    source[:, 0] = 0.0625 + np.arange(rate) / (4 * rate)
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')

    onset = 512
    events = folder / 'events.txt'
    events.write_text(
        f'0 c 20 0\n0 c 21 {pitch_cc}\n0 c 22 {volume_cc}\n{onset} n 60 127\n'
    )
    # Both generators hold at -1. Pitch depth crosses zero while
    # the omitted volume base contributes zero at its own CC's low endpoint.
    pitch = 75 - 150 * pitch_cc / 127
    volume = -6 * volume_cc / 127
    waveforms = []
    window = slice(onset + 1024, onset + 6144)
    generator = 'lfo1_wave=6 lfo1_freq_oncc20=12 ' if prefix == 'lfo1' else FLEX_HOLD
    for variant, opcodes in (
        (
            'controlled',
            f'{generator}{prefix}_pitch=-75 {prefix}_pitch_oncc21=150 '
            f'{prefix}_volume_oncc22=6',
        ),
        ('static', f'tune={pitch:g} volume={volume:g}'),
    ):
        sfz = folder / f'{variant}.sfz'
        sfz.write_text(
            '<control> set_cc7=127 hint_ram_based=1\n'
            '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
            f'{opcodes}\n'
        )
        raw = folder / f'{variant}.f32'
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(folder / f'{variant}.wav', audio, rate, subtype='FLOAT')
        waveforms.append(audio[window])
    actual, expected = waveforms
    assert np.min(expected[:, 0]) > 100 * harness.PCM_ERROR
    np.testing.assert_allclose(actual, expected, rtol=0, atol=harness.PCM_ERROR)

    instrument = folder / 'portable.sfz'
    instrument.write_text(
        (folder / 'controlled.sfz').read_text().replace(' hint_ram_based=1', '')
    )
    result = read(
        instrument,
        pitch_lfo_response='sfizz_waveforms',
        amplitude_lfo_response='sfizz_waveforms',
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
        flex_envelope_response='portable_linear',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    document = result.instrument
    slot = document.body.slots[0]
    source_name = 'numbered-lfo-1' if prefix == 'lfo1' else 'flex-envelope-1'
    assert list(slot.envelfos) == [source_name]
    assert {
        r.target.parameter for r in slot.modulation.routes if r.source == source_name
    } == {'amplitude', 'tuning_cents'}

    converter = MidiConverter(
        source='keys', binding=result.binding, instrument=document
    )
    performance = [
        e
        for i, (c, v) in enumerate([(20, 0), (21, pitch_cc), (22, volume_cc)])
        for e in converter.feed(
            ControlChange(channel=1, controller=c, value=v), tick=0, ordinal=i
        )
    ]
    performance.extend(
        converter.feed(NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0)
    )
    actions: list[TraceAction] = list(
        trace.prepare(document.body, performance, seed=0).actions
    )
    decoded, _ = soundfile.read(folder / 'sample.wav', always_2d=True)
    prepared = prepare(document, {document.assets[0].name: decoded})
    compared = []
    split = onset + 2383
    for backend in ('numpy', 'native'):
        sampler = OfflineSampler(prepared, backend)
        head = sampler.advance(actions, 0, split)
        saved = SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        tail = sampler.advance([], split, rate)
        sampler.restore(saved)
        replay = np.concatenate(
            [
                sampler.advance([], split, split + 701),
                sampler.advance([], split + 701, rate),
            ]
        )
        np.testing.assert_allclose(replay, tail, rtol=0, atol=harness.FLOAT_ERROR)
        rendered = np.concatenate([head, replay]) * harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rendered[window], expected, rtol=0, atol=harness.PCM_ERROR
        )
        compared.append(rendered)
    np.testing.assert_allclose(*compared, rtol=0, atol=harness.FLOAT_ERROR)
    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=1)}, rate)
    live = np.empty_like(compared[1])
    engine.advance_into({'sampler': actions}, [], 0, rate, live)
    np.testing.assert_allclose(
        live * harness.MASTER_GAIN, compared[1], rtol=0, atol=harness.FLOAT_ERROR
    )
    soundfile.write(folder / 'native-live.wav', live, rate, subtype='FLOAT')


@pytest.mark.parametrize('prefix', ['lfo1', 'eg1'])
@pytest.mark.parametrize(
    ('channels', 'target'),
    [(1, 'pan'), (2, 'pan'), (2, 'position'), (2, 'width')],
    ids=['mono-pan', 'stereo-balance', 'output-position', 'stereo-width'],
)
def test_generator_spatial_depth_tracks_cc_and_preserves_shared_volume(
    prefix: str,
    channels: int,
    target: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Pan depth qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'{prefix}-{target}-depth-{channels}'
    folder.mkdir()
    rate = harness.RATE
    sample = folder / 'sample.wav'
    audio = np.full((rate, channels), 1 / 8)
    if channels == 2:
        audio[:, 1] = 1 / 16
    soundfile.write(sample, audio, rate, subtype='PCM_16')
    region = (
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
        'loop_mode=loop_continuous loop_start=16 loop_end=4095 end=4095 '
    )
    generator = 'lfo1_wave=6 lfo1_freq_oncc20=12 ' if prefix == 'lfo1' else FLEX_HOLD
    opcodes = (
        f'{"width=0 " if target == "width" else ""}'
        f'{generator}{prefix}_{target}=-60 {prefix}_{target}_oncc21=120 '
        f'{prefix}_volume=6'
    )
    onset, change = 512, 4608
    events = folder / 'events.txt'
    events.write_text(f'0 c 20 0\n0 c 21 0\n{onset} n 60 127\n{change} c 21 127\n')

    def reference_render(name: str, values: str) -> np.ndarray:
        sfz = folder / f'{name}.sfz'
        sfz.write_text(f'{region}{values}\n')
        raw = folder / f'{name}.f32'
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(folder / f'{name}.wav', rendered, rate, subtype='FLOAT')
        return rendered

    pinned = reference_render('lfo', opcodes)
    windows = (slice(onset + 768, onset + 1536), slice(change + 768, change + 1536))
    for window, pan in zip(windows, (60, -60), strict=True):
        fixed = reference_render(f'{target}-{pan}', f'{target}={pan} volume=-6')
        assert np.max(np.abs(fixed[window])) > 100 * harness.PCM_ERROR
        np.testing.assert_allclose(
            pinned[window], fixed[window], rtol=0, atol=harness.PCM_ERROR
        )

    binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )

    def import_instrument(path: Path) -> SfzCompileResult:
        return read(
            path,
            pan_lfo_response='sfizz_waveforms',
            amplitude_lfo_response='sfizz_waveforms',
            lfo_rate_response='portable_step',
            lfo_depth_response='portable_step',
            flex_envelope_response='portable_linear',
            midi_binding=binding,
        )

    result = import_instrument(folder / 'lfo.sfz')
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    document = result.instrument
    exported = write(
        document,
        midi_binding=result.binding,
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
    )
    assert exported.complete, exported.unimplemented
    assert f'{prefix}_{target}_oncc21=120' in exported.contents
    canonical = folder / 'canonical.sfz'
    canonical.write_text(exported.contents)
    restored = import_instrument(canonical)
    assert restored.complete and restored.instrument, restored.unimplemented
    assert (
        restored.instrument.body.slots[0].modulation
        == document.body.slots[0].modulation
    )

    converter = MidiConverter(
        source='keys', binding=result.binding, instrument=document
    )
    performance = [
        e
        for i, (tick, message) in enumerate(
            (
                (0, ControlChange(channel=1, controller=20, value=0)),
                (0, ControlChange(channel=1, controller=21, value=0)),
                (onset, NoteOn(channel=1, note=60, velocity=127)),
                (change, ControlChange(channel=1, controller=21, value=127)),
            )
        )
        for e in converter.feed(message, tick=tick, ordinal=i)
    ]
    prepared = prepare(document, {document.assets[0].name: audio})
    actions = list(trace.prepare(document.body, performance, seed=0).actions)
    for backend in ('numpy', 'native'):
        rendered = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        for window in windows:
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                pinned[window],
                rtol=0,
                atol=harness.PCM_ERROR,
            )
        for frame, window in zip((change - 1, change), windows, strict=True):
            np.testing.assert_allclose(
                rendered[frame] * harness.MASTER_GAIN,
                pinned[window.start],
                rtol=0,
                atol=harness.PCM_ERROR,
            )
    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=1)}, rate)
    live = np.empty_like(rendered)
    head = [a for a in actions if a.tick < change]
    tail = [a for a in actions if a.tick >= change]
    engine.advance_into({'sampler': head}, [], 0, change, live[:change])
    snapshot = engine.snapshot()
    engine.advance_into({'sampler': tail}, [], change, rate, live[change:])
    engine.restore(snapshot)
    replay = np.empty_like(live[change:])
    engine.advance_into({'sampler': tail}, [], change, rate, replay)
    np.testing.assert_array_equal(replay, live[change:])
    np.testing.assert_allclose(live, rendered, rtol=0, atol=harness.FLOAT_ERROR)
    soundfile.write(folder / 'native-live.wav', live, rate, subtype='FLOAT')


@pytest.mark.parametrize('cutoff_cc', [0, 64, 127])
def test_sfizz_numbered_cutoff_depth_matches_held_static_cutoff(
    cutoff_cc: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Numbered cutoff LFO depth requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'numbered-cutoff-depth-{cutoff_cc}'
    folder.mkdir()
    rate = harness.RATE
    source = np.sin(2 * np.pi * 2000 * np.arange(rate) / rate) / 8
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    onset = 512
    events = folder / 'events.txt'
    events.write_text(f'0 c 23 {cutoff_cc}\n{onset} n 60 127\n')
    # At zero frequency, wave 6 stays at -1. The held CC adds signed cents
    # to the depth before the oscillator scales it.
    cutoff = 2000 * 2 ** (1 - 2 * cutoff_cc / 127)
    waveforms = []
    for variant, opcodes in (
        ('lfo', 'cutoff=2000 lfo1_wave=6 lfo1_cutoff1=-1200 lfo1_cutoff_oncc23=2400'),
        ('static', f'cutoff={cutoff:.15g}'),
    ):
        sfz = folder / f'{variant}.sfz'
        sfz.write_text(
            '<control> set_cc7=127\n'
            '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
            f'fil_type=lpf_2p {opcodes}\n'
        )
        raw = folder / f'{variant}.f32'
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(folder / f'{variant}.wav', audio, rate, subtype='FLOAT')
        waveforms.append(audio[onset + 1024 : onset + 6144])
    actual, expected = waveforms
    assert np.max(np.abs(expected)) > 100 * harness.PCM_ERROR
    np.testing.assert_allclose(actual, expected, rtol=0, atol=harness.PCM_ERROR)


@pytest.mark.parametrize('prefix', ['lfo1', 'eg1'])
@pytest.mark.parametrize('destination', ['cutoff', 'both-resonances', 'equalizer'])
def test_filter_depth_cc_steps_preserve_shared_pitch_volume_and_filter_state(
    prefix: str,
    destination: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generator filter depth requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'{prefix}-depth-step-{destination}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2))
    source[:, 0] = np.sin(2 * np.pi * 960 * np.arange(rate) / rate) / 8
    sample = folder / 'sample.wav'
    soundfile.write(sample, source, rate, subtype='PCM_16')
    onset, middle, end = 512, 2048, 4096
    steps = [(0, 0), (middle, 64), (end, 127)]
    events = folder / 'events.txt'
    events.write_text(
        f'0 c 21 127\n0 c 22 127\n0 c 23 0\n{onset} n 60 127\n'
        f'{middle} c 23 64\n{end} c 23 127\n'
    )

    region = '<region> sample=sample.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
    if destination == 'both-resonances':
        region += 'fil_type=lpf_2p cutoff=2000 fil2_type=lpf_2p cutoff2=4500 '
        filter_depths = (
            'resonance=18 resonance2=12 '
            f'{prefix}_resonance1_oncc23=12 {prefix}_resonance2_oncc23=6'
        )
    elif destination == 'equalizer':
        filter_depths = (
            f'eq1_freq=2200 eq1_gain=8 eq1_bw=0.5 {prefix}_eq1freq=-120 '
            f'{prefix}_eq1freq_oncc23=240 {prefix}_eq1gain_oncc23=-6 '
            f'{prefix}_eq1bw_oncc23=0.125'
        )
    else:
        region += 'fil_type=lpf_2p '
        filter_depths = f'cutoff=2000 {prefix}_cutoff=-1200 {prefix}_cutoff_oncc23=2400'
        if prefix == 'eg1':
            region += 'fil2_type=lpf_2p '
            filter_depths += ' cutoff2=4500 eg1_cutoff2_oncc23=-600'
    generator = 'lfo1_wave=6 ' if prefix == 'lfo1' else FLEX_HOLD
    depths = (
        f'{generator}{prefix}_pitch_oncc21=-1200 {prefix}_volume_oncc22=6 '
        f'{filter_depths}'
    )

    def reference_render(name: str, opcodes: str) -> np.ndarray:
        # The probe has no wall-clock pacing for sfizz's sample streaming thread.
        path = folder / f'{name}.sfz'
        path.write_text(f'<control> set_cc7=127 hint_ram_based=1\n{region}{opcodes}\n')
        raw = folder / f'{name}.f32'
        subprocess.run(
            [probe, str(path), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(folder / f'{name}.wav', audio, rate, subtype='FLOAT')
        return audio

    reference = reference_render('depths', depths)
    # Both generators hold at -1. Pitch and volume stay fixed throughout the steps.
    windows = [slice(t + 768, t + 1518) for t in (onset, middle, end)]
    for (_, cc), window in zip(steps, windows, strict=True):
        if destination == 'both-resonances':
            held = (
                f'resonance={18 - 12 * cc / 127:.15g} '
                f'resonance2={12 - 6 * cc / 127:.15g}'
            )
        elif destination == 'equalizer':
            held = (
                f'eq1_freq={2320 - 240 * cc / 127:.15g} '
                f'eq1_gain={8 + 6 * cc / 127:.15g} eq1_bw={0.5 - 0.125 * cc / 127:.15g}'
            )
        else:
            held = f'cutoff={2000 * 2 ** (1 - 2 * cc / 127):.15g}'
            if prefix == 'eg1':
                held += f' cutoff2={4500 * 2 ** (cc / (2 * 127)):.15g}'
        static = reference_render(f'static-{cc}', f'{held} transpose=12 volume=-6')
        assert np.max(np.abs(static[window])) > 100 * harness.PCM_ERROR
        np.testing.assert_allclose(
            reference[window], static[window], rtol=0, atol=harness.PCM_ERROR
        )

    instrument = folder / 'portable.sfz'
    instrument.write_text(f'{region}{depths}\n')
    midi_binding = SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    )

    def import_profile(path: Path) -> SfzCompileResult:
        return read(
            path,
            filter_response='sfizz_rbj',
            filter_lfo_response='sfizz_waveforms',
            eq_response='sfizz_rbj',
            eq_lfo_response='sfizz_waveforms',
            pitch_lfo_response='sfizz_waveforms',
            amplitude_lfo_response='sfizz_waveforms',
            lfo_depth_response='portable_step',
            flex_envelope_response='portable_linear',
            midi_binding=midi_binding,
        )

    result = import_profile(instrument)
    assert result.complete and result.instrument and result.binding, (
        result.unimplemented
    )
    document = result.instrument
    slot = document.body.slots[0]
    source_name = 'numbered-lfo-1' if prefix == 'lfo1' else 'flex-envelope-1'
    assert list(slot.envelfos) == [source_name]
    filter_targets = {
        'cutoff': {'cutoff_hz'},
        'both-resonances': {'q'},
        'equalizer': {'frequency_hz', 'gain_db', 'bandwidth_octaves'},
    }
    assert {
        r.target.parameter for r in slot.modulation.routes if r.source == source_name
    } == {'tuning_cents', 'amplitude'} | filter_targets[destination]
    if destination != 'cutoff' or prefix == 'eg1':
        exported = write(
            document, midi_binding=result.binding, lfo_depth_response='portable_step'
        )
        assert exported.complete, exported.unimplemented
        expected = {
            'cutoff': {'cutoff_oncc23', 'cutoff2_oncc23'},
            'both-resonances': {'resonance_oncc23', 'resonance2_oncc23'},
            'equalizer': {'eq1freq_oncc23', 'eq1gain_oncc23', 'eq1bw_oncc23'},
        }
        assert {f'{prefix}_{n}' for n in expected[destination]} <= {
            line.partition('=')[0] for line in exported.contents.splitlines()
        }
        canonical = folder / 'canonical.sfz'
        canonical.write_text(exported.contents)
        restored = import_profile(canonical)
        assert restored.complete and restored.instrument, restored.unimplemented
        assert restored.instrument.body.slots[0].modulation == slot.modulation
    converter = MidiConverter(
        source='keys', binding=result.binding, instrument=document
    )
    messages = [
        (0, ControlChange(channel=1, controller=21, value=127)),
        (0, ControlChange(channel=1, controller=22, value=127)),
        *((t, ControlChange(channel=1, controller=23, value=v)) for t, v in steps),
        (onset, NoteOn(channel=1, note=60, velocity=127)),
    ]
    performance = [
        e
        for i, (t, m) in enumerate(sorted(messages, key=lambda p: p[0]))
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions: list[TraceAction] = list(
        trace.prepare(document.body, performance, seed=0).actions
    )
    decoded, _ = soundfile.read(sample, always_2d=True)
    prepared = prepare(document, {document.assets[0].name: decoded})
    split = middle - 37
    head_actions = [a for a in actions if a.tick < split]
    tail_actions = [a for a in actions if a.tick >= split]
    boundary = middle + 709
    before = [a for a in tail_actions if a.tick < boundary]
    after = [a for a in tail_actions if a.tick >= boundary]
    compared = []
    two_filters = destination == 'both-resonances' or (
        destination == 'cutoff' and prefix == 'eg1'
    )
    for backend in ('numpy', 'native'):
        renderer = OfflineSampler(prepared, backend)
        first = renderer.advance(head_actions, 0, split)
        saved = SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        tail = renderer.advance(tail_actions, split, rate)
        renderer.restore(saved)
        replay = np.concatenate(
            [
                renderer.advance(before, split, boundary),
                renderer.advance(after, boundary, rate),
            ]
        )
        np.testing.assert_allclose(replay, tail, rtol=0, atol=harness.FLOAT_ERROR)
        audio = np.concatenate([first, replay])
        for window in windows:
            # Pinned sfizz holds one source position at its first render boundary.
            aligned = slice(window.start - 1, window.stop - 1)
            np.testing.assert_allclose(
                audio[aligned] * harness.MASTER_GAIN,
                reference[window],
                rtol=0,
                # The cascade needs twice the usual allowance across renderers.
                atol=(2 if two_filters else 1) * harness.PCM_ERROR,
            )
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        compared.append(audio)
    np.testing.assert_allclose(*compared, rtol=0, atol=harness.FLOAT_ERROR)

    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=2)}, rate)
    rendered = np.empty_like(compared[1])
    engine.advance_into({'sampler': head_actions}, [], 0, split, rendered[:split])
    snapshot = engine.snapshot()
    engine.advance_into({'sampler': tail_actions}, [], split, rate, rendered[split:])
    np.testing.assert_allclose(rendered, compared[1], rtol=0, atol=harness.FLOAT_ERROR)
    engine.restore(snapshot)
    replay = np.empty_like(rendered[split:])
    engine.advance_into(
        {'sampler': before}, [], split, boundary, replay[: boundary - split]
    )
    engine.advance_into(
        {'sampler': after}, [], boundary, rate, replay[boundary - split :]
    )
    np.testing.assert_array_equal(replay, rendered[split:])
    soundfile.write(folder / 'native-live.wav', rendered, rate, subtype='FLOAT')
