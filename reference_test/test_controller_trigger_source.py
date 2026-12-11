import subprocess
from pathlib import Path
from typing import Literal

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    prepare,
    prepare_trace,
)
from middy.messages import (
    ChannelPressure,
    ControlChange,
    NoteOff,
    NoteOn,
    PitchBend,
    PolyPressure,
)
from ufor.interface import ScoreReference
from ufor.samples.selection import random_range_value

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('prefix', ['on', 'start'])
@pytest.mark.parametrize('block', [128, 256])
def test_controller_ranges_use_changed_values_and_shared_conditions(
    prefix: str,
    block: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller trigger qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-trigger-{prefix}-{block}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    contents = (
        '<control> set_cc7=127 set_cc20=80 set_cc21=32 set_cc22=127\n'
        '<global> sample=sample.wav end=383 loop_mode=one_shot '
        'pitch_keytrack=0 amp_veltrack=0\n'
        '<region> key=-1 pan=-100 locc20=64 locc22=64 '
        f'{prefix}_locc20=64 {prefix}_hicc21=32\n'
        '<region> key=60 pan=100\n'
    )
    timeline = [
        (256, 'c', 20, 80),
        (384, 'c', 21, 32),
        (512, 'n', 60, 127),
        (640, 'c', 20, 64),
        (768, 'c', 21, 31),
        (896, 'c', 20, 64),
        (928, 'c', 20, 65),
        (960, 'c', 21, 40),
        (1024, 'c', 22, 0),
        (1152, 'c', 21, 32),
        (1280, 'c', 22, 127),
        (1408, 'c', 21, 32),
        (1536, 'c', 20, 63),
        (1664, 'c', 21, 0),
        (1792, 'c', 20, 127),
        (1920, 'c', 21, 0),
        (2048, 'c', 21, 1),
        (2180, 'f', 60, 0),
    ]
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} {m} {cc} {v}\n' for t, m, cc, v in timeline))
    sfz.write_text(contents)
    audio = _probe(sfz, events, probe, block)
    _assert_starts(audio)

    options = dict(
        controller_trigger_response='sfizz_changes',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    imported = read(sfz, **options)
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    exported = write(
        imported.instrument,
        midi_binding=imported.binding,
        controller_trigger_response='sfizz_changes',
    )
    assert exported.complete, exported.unimplemented
    roundtrip = folder / 'roundtrip.sfz'
    roundtrip.write_text(exported.contents)
    np.testing.assert_array_equal(_probe(roundtrip, events, probe, block), audio)
    restored = read(roundtrip, **options)
    assert restored.complete and restored.instrument and restored.binding, (
        restored.unimplemented
    )
    assert restored.instrument.body == imported.instrument.body
    score = restored.instrument
    sample = soundfile.read(folder / 'sample.wav', always_2d=True)[0]
    prepared = prepare(score, {score.assets[0].name: sample})
    midi = MidiConverter(
        source='controller', binding=restored.binding, instrument=score
    )
    performance = []
    for ordinal, (tick, kind, key, value) in enumerate(timeline):
        message = (
            ControlChange(channel=1, controller=key, value=value)
            if kind == 'c'
            else NoteOn(channel=1, note=key, velocity=value)
            if kind == 'n'
            else NoteOff(channel=1, note=key, velocity=value)
        )
        performance.extend(midi.feed(message, tick=tick, ordinal=ordinal))
    actions = prepare_trace(prepared, performance, seed=0).actions
    for backend in ('numpy', 'native'):
        rendered = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        _assert_starts(rendered)
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared)}, rate)
    live = np.empty((rate, 2))
    split = 896
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    engine.advance_into({'sampler': head}, [], 0, split, live[:split])
    snapshot = engine.snapshot()
    engine.advance_into({'sampler': tail}, [], split, rate, live[split:])
    _assert_starts(live)
    np.testing.assert_allclose(live, rendered, atol=harness.FLOAT_ERROR, rtol=0)
    engine.restore(snapshot)
    replay = np.empty_like(live[split:])
    engine.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, live[split:])
    soundfile.write(folder / 'live.wav', live, rate, subtype='FLOAT')


@pytest.mark.parametrize(
    ('velocity_opcodes', 'gain_at_64', 'gain_at_127'),
    [
        pytest.param('amp_veltrack=100', (64 / 127) ** 2, 1.0, id='default'),
        pytest.param('amp_veltrack=100 amp_velcurve_64=0.25', 0.25, 1.0, id='custom'),
        pytest.param(
            'amp_veltrack=50 amp_velcurve_64=0.25', 0.625, 1.0, id='partial-tracking'
        ),
        pytest.param(
            'amp_veltrack=100 amp_velcurve_64=0.125 amp_velcurve_127=0.5',
            0.125,
            0.5,
            id='nonunity-full-velocity',
        ),
        pytest.param(
            'amp_veltrack=-50 amp_velcurve_64=0.125 amp_velcurve_127=0.5',
            0.4375,
            0.25,
            id='negative-tracking',
        ),
    ],
)
def test_pinned_mixed_note_and_controller_region_keeps_both_start_rules(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    velocity_opcodes: str,
    gain_at_64: float,
    gain_at_127: float,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Mixed controller and note starts require the pinned sfizz probe')
    folder = (
        reference_paths[3] / f'controller-trigger-mixed-note-{request.node.callspec.id}'
    )
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 set_cc21=127\n'
        '<region> sample=sample.wav key=69 end=383 loop_mode=one_shot pan=-100 '
        f'locc21=64 on_locc20=64 {velocity_opcodes}\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '2048 n 69 64\n'
        '6144 c 20 96\n'
        '10240 c 20 64\n'
        '14336 c 21 0\n'
        '16384 n 69 127\n'
        '18432 c 20 96\n'
        '20480 c 21 127\n'
        '22528 n 69 127\n'
        '26624 c 20 64\n'
        '30720 n 68 127\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == [2048, 6144, 10240, 22528, 26624]
    soft_note, first_cc, second_cc, loud_note, last_cc = audio[starts + 64, 0]
    assert first_cc > 0.01
    assert soft_note / first_cc == pytest.approx(gain_at_64, abs=harness.PCM_ERROR)
    assert loud_note / first_cc == pytest.approx(gain_at_127, abs=harness.PCM_ERROR)
    np.testing.assert_array_equal([second_cc, last_cc], first_cc)
    _assert_controller_translation(sfz, events, probe, audio, starts)


@pytest.mark.parametrize(
    ('curves', 'note_gain'),
    [
        pytest.param('xf_keycurve=gain xf_velcurve=gain', 0.0625, id='gain'),
        pytest.param('', 0.25, id='default-power'),
    ],
)
def test_pinned_mixed_controller_note_crossfades_apply_only_to_notes(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    curves: str,
    note_gain: float,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Mixed crossfades require the pinned sfizz probe')
    folder = (
        reference_paths[3] / f'controller-note-crossfade-{request.node.callspec.id}'
    )
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav lokey=60 hikey=76 pitch_keycenter=69 '
        'pitch_keytrack=0 end=383 loop_mode=one_shot pan=-100 amp_veltrack=0 '
        'xfin_lokey=60 xfin_hikey=76 xfout_lovel=32 xfout_hivel=96 '
        f'on_locc20=64 {curves}\n'
    )
    events = folder / 'events.txt'
    events.write_text('2048 n 64 80\n6144 c 20 96\n10240 c 20 64\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, [2048, 6144, 10240])
    note, first_cc, second_cc = audio[starts + 64, 0]
    assert first_cc > 0.01
    assert second_cc == first_cc
    assert note / first_cc == pytest.approx(note_gain, abs=harness.PCM_ERROR)
    _assert_controller_translation(sfz, events, probe, audio, starts)


@pytest.mark.parametrize(
    ('fade', 'input_kind', 'note_levels'),
    [
        pytest.param('xfin_lokey=64', 'key', [0, 1, 1, 1], id='implicit-key-step'),
        pytest.param(
            'xfin_lokey=64 xfin_hikey=64', 'key', [0, 1, 1, 1], id='explicit-key-step'
        ),
        pytest.param(
            'xfin_hikey=80', 'key', [63 / 80, 64 / 80, 1, 1], id='implicit-key-low'
        ),
        pytest.param(
            'xfout_lokey=64', 'key', [1, 1, 47 / 63, 0], id='implicit-key-high'
        ),
        pytest.param(
            'xfout_lokey=64 xfout_hikey=64', 'key', [1, 1, 1, 1], id='unity-key-out'
        ),
        pytest.param(
            'xfout_lokey=64 xfout_hikey=48',
            'key',
            [1, 1, 224 / 240, 177 / 240],
            id='wrapped-key-out',
        ),
        pytest.param('xfin_lovel=64', 'vel', [0, 1, 1, 1], id='implicit-velocity-step'),
        pytest.param(
            'xfin_lovel=64 xfin_hivel=64',
            'vel',
            [0, 1, 1, 1],
            id='explicit-velocity-step',
        ),
        pytest.param(
            'xfin_hivel=80', 'vel', [63 / 80, 64 / 80, 1, 1], id='implicit-velocity-low'
        ),
        pytest.param(
            'xfout_lovel=64 xfout_hivel=64',
            'vel',
            [1, 1, 1, 1],
            id='unity-velocity-out',
        ),
        pytest.param(
            'xfout_lovel=64', 'vel', [1, 1, 46 / 62, 0], id='implicit-velocity-high'
        ),
        pytest.param(
            'xfout_lovel=64 xfout_hivel=127',
            'vel',
            [1, 1, 46 / 62, 0],
            id='explicit-velocity-maximum',
        ),
        pytest.param(
            'xfout_lovel=126', 'vel', [1, 1, 1, 1], id='implicit-velocity-unity'
        ),
    ],
)
def test_pinned_mixed_note_fade_defaults_and_steps(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    fade: str,
    input_kind: str,
    note_levels: list[float],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Mixed crossfades require the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-note-fade-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav lokey=62 hikey=127 pitch_keycenter=69 '
        'pitch_keytrack=0 end=383 loop_mode=one_shot pan=-100 amp_veltrack=0 '
        f'on_locc20=64 xf_{input_kind}curve=gain {fade}\n'
    )
    events = folder / 'events.txt'
    notes = (
        '2048 n 63 96\n4096 n 64 96\n6144 n 80 96\n8192 n 127 96\n'
        if input_kind == 'key'
        else '2048 n 69 63\n4096 n 69 64\n6144 n 69 80\n8192 n 69 127\n'
    )
    events.write_text(notes + '10240 c 20 96\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    frames = np.asarray([2048, 4096, 6144, 8192, 10240])
    np.testing.assert_array_equal(starts, frames[[v > 0 for v in [*note_levels, 1]]])
    levels = audio[frames + 64, 0]
    np.testing.assert_allclose(
        levels / levels[-1], [*note_levels, 1], atol=8 * harness.PCM_ERROR
    )
    _assert_controller_translation(sfz, events, probe, audio, starts)


def test_pinned_note_derived_extended_ccs_do_not_dispatch_controller_starts(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Extended CC qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-undispatched-extended-ccs'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav end=383 loop_mode=one_shot amp_veltrack=0\n'
        '<region> key=100 pan=100\n'
        + ''.join(
            '<region> key=-1 pitch_keytrack=0 pan=-100 '
            f'on_locc{number}=0 on_hicc{number}=127\n'
            for number in (*range(131, 138), 140, 141)
        )
    )
    events = folder / 'events.txt'
    events.write_text('2048 n 30 80\n6144 n 100 127\n10240 f 100 97\n')
    audio = _probe(sfz, events, probe, 256)
    assert np.max(audio[:, 1]) > 0.01
    np.testing.assert_allclose(audio[:, 0], 0, atol=harness.FLOAT_ERROR, rtol=0)


@pytest.mark.parametrize(
    ('mapping', 'expected'),
    [
        ('key=69', [768, 1792, 3328]),
        ('key=-1 pitch_keytrack=0', [3840]),
    ],
)
def test_pinned_controller_sequence_counts_only_mapped_events(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    mapping: str,
    expected: list[int],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Shared sequences require the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-trigger-sequence-{expected[0]}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<region> sample=sample.wav {mapping} end=383 loop_mode=one_shot pan=-100 '
        'on_locc20=64 seq_length=2 seq_position=2 amp_veltrack=0\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 n 69 127\n'
        '768 c 20 80\n'
        '1280 c 20 80\n'
        '1792 n 69 127\n'
        '2304 c 20 0\n'
        '2816 n 69 127\n'
        '3200 n 68 127\n'
        '3328 c 20 96\n'
        '3840 c 20 100\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == expected
    _assert_controller_translation(sfz, events, probe, audio, starts)


def test_pinned_channel_pressure_and_cc_triggers_share_a_sequence(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Channel-pressure starts require the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-trigger-channel-pressure'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 end=383 '
        'loop_mode=one_shot pan=-100 amp_veltrack=0 '
        'on_locc129=64 on_locc20=64 seq_length=2 seq_position=2\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 p 72 0\n'
        '768 c 20 100\n'
        '1280 p 72 0\n'
        '1792 p 96 0\n'
        '2304 p 0 0\n'
        '2816 c 22 127\n'
        '3328 p 64 0\n'
        '3840 p 85 0\n'
        '4352 n 69 127\n'
        '4608 p 88 0\n'
        '5120 p 88 0\n'
        '5632 p 96 0\n'
        '6144 p 72 0\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == [768, 1792, 3840, 6144]
    _assert_controller_translation(sfz, events, probe, audio, starts)


def test_pinned_pitch_wheel_can_start_a_one_shot_with_bend_disabled(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Pitch-wheel starts require the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-trigger-pitch-wheel'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 end=383 '
        'loop_mode=one_shot pan=-100 amp_veltrack=0 '
        'bend_up=0 bend_down=0 on_locc128=64 on_hicc128=110\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 w -8192 0\n'
        '768 w 4127 0\n'
        '1280 w 4128 0\n'
        '1792 w 4128 0\n'
        '2304 w 7159 0\n'
        '2816 w 7160 0\n'
        '3328 w 8191 0\n'
        '3840 w 4128 0\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == [1280, 2304, 3840]
    _assert_controller_translation(sfz, events, probe, audio, starts)


@pytest.mark.parametrize(
    ('controller', 'bend_step', 'full_cents', 'partial_cents'),
    [
        (128, '', 1200, 1200 * 6144 / 8191),
        (128, 'bend_step=137.25', 1098, 823.5),
        (20, '', 1200, 1200 * 6144 / 8191),
    ],
    ids=['wheel-continuous', 'wheel-stepped', 'cc-continuous'],
)
def test_pinned_controller_start_tracks_bend_after_onset(
    controller: int,
    bend_step: str,
    full_cents: float,
    partial_cents: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Pitch-wheel starts require the pinned sfizz probe')
    folder = (
        reference_paths[3] / f'controller-trigger-active-bend-{controller}-{full_cents}'
    )
    folder.mkdir()
    rate = harness.RATE
    ramp = (4096 + np.minimum(np.arange(rate) * 4, 6144)) / 32768
    soundfile.write(folder / 'sample.wav', ramp, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 end=1023 '
        'loop_mode=one_shot pan=-100 amp_veltrack=0 '
        f'bend_up=1200 bend_down=-300 on_locc{controller}=64 {bend_step}\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 w 4096 0\n'
        '1280 w 8191 0\n'
        + ('1280 c 20 80\n' if controller == 20 else '')
        + '1536 w 0 0\n2304 w 6144 0\n'
        + ('2304 c 20 96\n' if controller == 20 else '')
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == [1280, 2304]
    rendered = _assert_controller_translation(
        sfz,
        events,
        probe,
        audio,
        starts,
        pitch_bend_response='portable_ramp' if bend_step else 'sfizz_symmetric',
    )
    windows = np.array([1280, 1536, 2560])
    for played in [audio, *rendered]:
        rise = played[windows + 96, 0] - played[windows + 32, 0]
        np.testing.assert_allclose(
            rise / rise[1],
            [2 ** (full_cents / 1200), 1, 2 ** (partial_cents / 1200)],
            rtol=0,
            atol=0.005,
        )


def test_smoothed_wheel_starts_at_the_raw_trigger_boundary(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Pitch-wheel starts require the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-trigger-smoothed-bend'
    folder.mkdir()
    rate = harness.RATE
    ramp = (4096 + np.minimum(np.arange(rate) * 2, 10000)) / 32768
    soundfile.write(folder / 'sample.wav', ramp, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 end=4095 '
        'loop_mode=one_shot pan=-100 amp_veltrack=0 '
        'bend_up=1200 bend_down=-300 bend_smooth=5 on_locc128=64\n'
    )
    events = folder / 'events.txt'
    events.write_text('1280 w 8191 0\n2048 w 0 0\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, [1280])
    rendered = _assert_controller_translation(
        sfz, events, probe, audio, starts, pitch_bend_response='portable_ramp'
    )

    starts = np.array([1328, 1728, 2168, 2608])
    ends = starts + 32
    for played in [audio, *rendered]:
        rise = played[ends, 0] - played[starts, 0]
        assert rise[1] / rise[-1] == pytest.approx(2, abs=0.015)
    ticks = starts + np.arange(32)[:, None] - 1280
    wheel = np.where(ticks < 768, ticks / 240, 1 - (ticks - 768) / 240)
    expected = np.mean(2 ** np.clip(wheel, 0, 1), axis=0)
    for played in rendered:
        rise = played[ends, 0] - played[starts, 0]
        np.testing.assert_allclose(rise / rise[-1], expected, rtol=0, atol=0.005)


def test_pinned_polyphonic_pressure_and_cc_starts_share_one_sequence(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Polyphonic pressure starts require the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-trigger-poly-pressure'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=sample.wav lokey=60 hikey=62 hivel=96 pitch_keycenter=69 '
        'pitch_keytrack=0 end=383 loop_mode=one_shot pan=-100 amp_veltrack=0 '
        'on_locc20=64 on_locc130=64 on_hicc130=110 seq_length=2 seq_position=2\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 k 59 64\n'
        '768 k 60 63\n'
        '1280 k 60 64\n'
        '1792 k 60 64\n'
        '2304 c 20 80\n'
        '2816 k 63 64\n'
        '3328 k 62 110\n'
        '3840 k 62 111\n'
        '4352 n 61 96\n'
        '4864 k 61 64\n'
        '5376 n 61 96\n'
        '5888 n 61 96\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == [1792, 3328, 4864, 5888]
    _assert_controller_translation(sfz, events, probe, audio, starts)


@pytest.mark.parametrize(
    ('condition', 'switch_range', 'mapping', 'other_region', 'expected'),
    [
        (
            'sw_last=24',
            'sw_lokey=24 sw_hikey=26 sw_default=26',
            'key=-1 pitch_keytrack=0',
            '<region> key=72 sw_last=26',
            [2304, 4352, 6400, 8448],
        ),
        ('sw_down=24', 'sw_lokey=24 sw_hikey=25', 'key=69', '', [2304, 3328, 8448]),
        (
            'sw_up=24',
            'sw_lokey=24 sw_hikey=25',
            'key=-1 pitch_keytrack=0',
            '',
            [256, 4352, 6400],
        ),
        (
            'sw_previous=69',
            '',
            'key=-1 pitch_keytrack=0',
            '',
            [4352],
        ),
    ],
)
def test_pinned_controller_starts_obey_keyswitch_gates(
    condition: str,
    switch_range: str,
    mapping: str,
    other_region: str,
    expected: list[int],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller trigger qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-switch-{condition}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<global> sample=sample.wav {switch_range} end=383 '
        'loop_mode=one_shot pan=-100 amp_veltrack=0\n'
        f'<region> {mapping} on_locc20=64 {condition}\n'
        f'{other_region}\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 c 20 72\n'
        '2048 n 24 127\n'
        '2304 c 20 80\n'
        '3328 n 69 127\n'
        '4096 f 24 0\n'
        '4352 c 20 88\n'
        '6144 n 25 127\n'
        '6400 c 20 96\n'
        '8192 n 24 127\n'
        '8448 c 20 104\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    assert starts.tolist() == expected
    _assert_controller_translation(sfz, events, probe, audio, starts)


@pytest.mark.parametrize(
    ('authored', 'expected'),
    [
        pytest.param(
            'sw_lolast=24 sw_hilast=25 sw_last=26',
            [256, 2560, 3840, 5632, 7168],
            id='range-wins-over-last',
        ),
        pytest.param('sw_lolast=24', [256, 5632, 7168], id='only-lower-bound'),
        pytest.param('sw_hilast=24', [256, 5632, 7168], id='only-upper-bound'),
    ],
)
def test_pinned_sticky_key_ranges_gate_note_and_controller_starts(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    authored: str,
    expected: list[int],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Sticky ranges require the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-sticky-range-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav sw_lokey=24 sw_hikey=27 sw_default=24 '
        'end=383 loop_mode=one_shot pan=-100 amp_veltrack=0\n'
        f'<region> key=69 on_locc20=64 {authored}\n'
        '<region> key=74 sw_last=26\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 c 20 72\n'
        '1024 n 26 127\n'
        '1536 c 20 80\n'
        '2048 n 25 127\n'
        '2560 c 20 88\n'
        '3328 n 27 127\n'
        '3840 c 20 96\n'
        '5120 n 24 127\n'
        '5632 c 20 104\n'
        '7168 n 69 127\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, expected)
    _assert_controller_translation(sfz, events, probe, audio, starts)


@pytest.mark.parametrize(
    ('switches', 'sparse', 'expected'),
    [
        pytest.param(
            'sw_last=24 sw_down=26', False, [2304, 3328, 7424, 11520], id='sticky-down'
        ),
        pytest.param(
            'sw_last=24 sw_down=26',
            True,
            [2304, 3328, 7424, 8448, 11520],
            id='sticky-down-with-unassigned-keys',
        ),
        pytest.param('sw_last=24 sw_up=26', False, [4352, 5888, 7424], id='sticky-up'),
        pytest.param(
            'sw_down=26 sw_up=24', False, [2304, 3328, 5888, 11520], id='both-held'
        ),
        pytest.param(
            'sw_down=26 sw_up=26', False, [2304, 3328, 11520], id='same-held-key'
        ),
        pytest.param('sw_last=24 sw_up=24', False, [5888], id='sticky-and-up-same-key'),
        pytest.param(
            'sw_lolast=24 sw_hilast=25 sw_down=26',
            False,
            [256, 2304, 3328, 7424, 9472, 11520],
            id='sticky-range-and-down',
        ),
        pytest.param(
            'sw_lolast=24 sw_hilast=25 sw_down=26',
            True,
            [256, 2304, 3328, 7424, 8448, 9472, 11520],
            id='sticky-range-and-down-with-unassigned-keys',
        ),
        pytest.param(
            'sw_lolast=24 sw_hilast=25 sw_up=24',
            False,
            [256, 5888, 9472],
            id='sticky-range-and-up-same-key',
        ),
    ],
)
def test_pinned_combined_switches_replace_the_same_region_latch(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    switches: str,
    sparse: bool,
    expected: list[int],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Combined switches require the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-switch-latch-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    highest_switch = 27 if sparse else 26
    optional_region = '' if sparse else '<region> key=73 sw_last=26\n'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<global> sample=sample.wav sw_lokey=24 sw_hikey={highest_switch} '
        'sw_default=25 end=383 loop_mode=one_shot pan=-100 amp_veltrack=0\n'
        f'<region> key=69 on_locc20=64 {switches}\n'
        '<region> key=72 sw_last=25\n'
        f'{optional_region}'
        '<region> key=74 sw_last=24\n'
    )
    events = folder / 'events.txt'
    between_switches = '8192 n 27 127\n8448 c 20 100\n' if sparse else ''
    events.write_text(
        '256 c 20 72\n'
        '2048 n 26 127\n'
        '2304 c 20 80\n'
        '3328 n 69 127\n'
        '3840 n 24 127\n'
        '4096 f 26 0\n'
        '4352 c 20 88\n'
        '5632 f 24 0\n'
        '5888 c 20 92\n'
        '7168 n 24 127\n'
        '7424 c 20 96\n'
        f'{between_switches}'
        '9216 n 25 127\n'
        '9472 c 20 104\n'
        '11264 n 26 127\n'
        '11520 c 20 112\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, expected)
    _assert_controller_translation(sfz, events, probe, audio, starts)


def test_pinned_file_mapping_pitch_and_gain_on_all_sampler_paths(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Sample mapping qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'file-mapping-pitch-gain'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros(rate)
    source[96:1024] = 0.125
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav end=1023 loop_mode=one_shot pan=-100 '
        'amp_veltrack=0 lovel=64 hivel=127\n'
        '<region> key=69\n'
        '<region> lokey=81 hikey=81 pitch_keycenter=69 volume=-6\n'
    )
    events = folder / 'events.txt'
    events.write_text('512 n 69 127\n2048 n 69 63\n4096 n 81 127\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, [608, 4144])
    renders = _assert_controller_translation(sfz, events, probe, audio, starts)
    for played in [audio, *renders]:
        level = played[starts + 64, 0]
        np.testing.assert_allclose(level[1] / level[0], 10 ** (-6 / 20), atol=0.001)


def test_pinned_combined_switches_latch_note_only_regions(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Combined switches require the pinned sfizz probe')
    folder = reference_paths[3] / 'note-only-switch-latch'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav sw_lokey=24 sw_hikey=26 sw_default=25 '
        'end=383 loop_mode=one_shot pan=-100 amp_veltrack=0\n'
        '<region> key=69 sw_lolast=24 sw_hilast=25 sw_down=26\n'
        '<region> key=74 sw_last=26\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '256 n 69 127\n'
        '1024 f 69 0\n'
        '2048 n 26 127\n'
        '2560 n 69 127\n'
        '3328 f 69 0\n'
        '3840 f 26 0\n'
        '4352 n 69 127\n'
        '5120 f 69 0\n'
        '6144 n 24 127\n'
        '6656 n 69 127\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, [256, 2560, 6656])
    _assert_controller_translation(sfz, events, probe, audio, starts)


def test_pinned_controller_started_voices_follow_live_cc_crossfades(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller trigger qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-cc-crossfade'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 set_cc22=90\n'
        '<region> sample=sample.wav key=-1 pitch_keytrack=0 end=2047 '
        'loop_mode=one_shot pan=-100 amp_veltrack=0 on_locc20=64 xfin_hicc22=90\n'
    )
    events = folder / 'events.txt'
    events.write_text('768 c 20 80\n1536 c 22 22\n4608 c 20 96\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, [768, 4608])
    rendered = _assert_controller_translation(
        sfz, events, probe, audio, starts, cc_crossfade_response='sfizz_endpoints'
    )
    for played in [audio, *rendered]:
        level = played[[832, 2304, 4672], 0]
        np.testing.assert_allclose(
            level / level[0], [1, np.sqrt(22 / 90), np.sqrt(22 / 90)], atol=0.005
        )


@pytest.mark.parametrize(
    ('loop_mode', 'loop_bounds', 'reverse_coordinates', 'tail_levels'),
    [
        pytest.param('no_loop', '', 'source_frames', [0, 0, 0, 0], id='unlooped'),
        pytest.param(
            'no_loop',
            'count=2 loop_mode=no_loop',
            'source_frames',
            [1, 1, 1, 0],
            id='sample-repeats',
        ),
        pytest.param(
            'no_loop',
            'direction=reverse count=2 loop_mode=no_loop',
            'sfizz_stream',
            [1, 1, 1, 0],
            id='reverse-sample-repeats',
        ),
        pytest.param(
            'loop_continuous',
            'loop_start=32 loop_end=511',
            'source_frames',
            [1, 1, 1, 1],
            id='continuous',
        ),
        pytest.param(
            'loop_sustain',
            'loop_start=32 loop_end=511',
            'source_frames',
            [1, 1, 1, 1],
            id='sustain',
        ),
        pytest.param(
            'loop_continuous',
            'loop_start=32 loop_end=511 loop_count=2',
            'source_frames',
            [1, 1, 0, 0],
            id='two-wraps',
        ),
        pytest.param(
            'loop_continuous',
            'direction=reverse loop_start=32 loop_end=511',
            'sfizz_stream',
            [1, 1, 1, 1],
            id='reverse',
        ),
        pytest.param(
            'loop_sustain',
            'direction=reverse loop_start=32 loop_end=511 loop_count=2',
            'sfizz_stream',
            [1, 1, 0, 0],
            id='reverse-sustain-two-wraps',
        ),
    ],
)
def test_pinned_mixed_region_releases_only_the_note_started_voice(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    loop_mode: str,
    loop_bounds: str,
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'],
    tail_levels: list[int],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller trigger qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-mixed-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<region> sample=sample.wav key=69 end=8191 loop_mode={loop_mode} '
        f'{loop_bounds} '
        'pan=-100 amp_veltrack=0 ampeg_release=0.005 on_locc20=64\n'
    )
    events = folder / 'events.txt'
    events.write_text('512 n 69 127\n1024 c 20 80\n2048 f 69 0\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, [512, 1024])
    frames = [576, 1536, 4096, 8192, 9472, 9856, 11264, 18000]
    level = audio[frames, 0]
    np.testing.assert_allclose(
        level / level[0], [1, 2, 1, 1, *tail_levels], atol=0.001, rtol=0
    )
    for played in _assert_controller_translation(
        sfz,
        events,
        probe,
        audio,
        starts,
        reverse_coordinates=reverse_coordinates,
        sample_count_response='sfizz_repeat',
    ):
        level = played[frames, 0]
        np.testing.assert_allclose(
            level / level[0], [1, 2, 1, 1, *tail_levels], atol=0.001, rtol=0
        )


@pytest.mark.parametrize(
    ('direction', 'reverse_coordinates'),
    [('forward', 'source_frames'), ('reverse', 'sfizz_stream')],
)
@pytest.mark.parametrize(
    ('mapping', 'playback', 'plays', 'expected'),
    [
        pytest.param('key=69', 'loop_mode=one_shot', 1, [512, 4096], id='mixed'),
        pytest.param(
            'key=69', 'loop_mode=one_shot count=2', 2, [512, 4096], id='mixed-repeats'
        ),
        pytest.param('key=69', 'count=2', 2, [512, 4096], id='mixed-count-only'),
        pytest.param(
            'key=-1 pitch_keytrack=0',
            'loop_mode=one_shot',
            1,
            [4096],
            id='controller-only',
        ),
        pytest.param(
            'key=-1 pitch_keytrack=0',
            'count=2',
            2,
            [4096],
            id='controller-only-repeats',
        ),
    ],
)
def test_pinned_controller_enabled_one_shots_hold_the_terminal_frame(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    direction: str,
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'],
    mapping: str,
    playback: str,
    plays: int,
    expected: list[int],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Sample-end qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-terminal-hold-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    source = np.full(rate, 0.125)
    source[383] = 0.09375
    soundfile.write(
        folder / 'sample.wav',
        source if direction == 'forward' else source[::-1],
        rate,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<region> sample=sample.wav {mapping} {playback} end=383 '
        f'direction={direction} pan=-100 amp_veltrack=0 on_locc20=64\n'
    )
    events = folder / 'events.txt'
    events.write_text('512 n 69 127\n4096 c 20 80\n')
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, expected)
    renders = _assert_controller_translation(
        sfz,
        events,
        probe,
        audio,
        starts,
        reverse_coordinates=reverse_coordinates,
        sample_count_response='sfizz_repeat',
        sample_end_response='portable_hold',
    )
    tail_frame = 432 + (plays - 1) * 382
    for played in [audio, *renders]:
        level, tail, later = (
            played[starts + i, 0] for i in (64, tail_frame, tail_frame + 32)
        )
        np.testing.assert_allclose(tail / level, 0.75 * np.exp(-50 / 32), atol=0.01)
        np.testing.assert_allclose(later / tail, np.exp(-1), rtol=0, atol=0.005)


@pytest.mark.parametrize(
    ('mapping', 'mode', 'expected'),
    [
        pytest.param(
            'key=-1 pitch_keytrack=0', 'one_shot', [8048], id='controller-only'
        ),
        pytest.param('key=69', 'no_loop', [8048, 10096], id='mixed'),
        pytest.param(
            'key=69',
            'loop_sustain loop_start=0 loop_end=255',
            [8048, 10096],
            id='mixed-sustain-loop',
        ),
    ],
)
def test_pinned_fixed_delay_preserves_controller_starts(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
    mapping: str,
    mode: str,
    expected: list[int],
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Sample start delay requires the pinned sfizz probe')
    folder = reference_paths[3] / f'controller-fixed-delay-{request.node.callspec.id}'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        f'<region> sample=sample.wav {mapping} loop_mode={mode} delay=0.125 end=383 '
        'pan=-100 amp_veltrack=0 on_locc20=64\n'
    )
    events = folder / 'events.txt'
    events.write_text(
        '512 n 69 127\n1024 f 69 0\n2048 c 20 80\n3072 n 20 127\n'
        '3328 f 20 0\n4096 n 69 127\n12288 f 69 0\n'
    )
    audio = _probe(sfz, events, probe, 256)
    starts = np.flatnonzero(np.diff(audio[:, 0], prepend=0) > 8 * harness.PCM_ERROR)
    np.testing.assert_array_equal(starts, expected)
    _assert_controller_translation(sfz, events, probe, audio, starts)


def test_controller_random_gate_counts_only_messages_that_pass_the_draw(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Controller trigger qualification requires the pinned sfizz probe')
    folder = reference_paths[3] / 'controller-random-sequence'
    folder.mkdir()
    rate = harness.RATE
    soundfile.write(folder / 'sample.wav', np.full(rate, 0.125), rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav key=-1 pitch_keytrack=0 end=383 '
        'loop_mode=one_shot amp_veltrack=0 on_locc20=64 lorand=0.25 hirand=0.75\n'
        '<region> pan=-100\n'
        '<region> pan=100 seq_length=2 seq_position=2\n'
    )
    ticks = range(1024, 17 * 1024, 1024)
    events = folder / 'events.txt'
    events.write_text(''.join(f'{t} c 20 {80 + i}\n' for i, t in enumerate(ticks)))
    audio = _probe(sfz, events, probe, 256)
    audible = np.diff(audio, axis=0, prepend=0) > 8 * harness.PCM_ERROR
    pinned_starts = np.flatnonzero(audible[:, 0])
    assert 2 <= len(pinned_starts) < len(ticks)
    np.testing.assert_array_equal(np.flatnonzero(audible[:, 1]), pinned_starts[1::2])
    seeded_starts = np.array(
        [
            t
            for i, t in enumerate(ticks)
            if 0.25 <= random_range_value(0, 'main', None, t, i) < 0.75
        ]
    )
    assert 2 <= len(seeded_starts) < len(ticks)
    rendered = _assert_controller_translation(
        sfz, events, probe, audio, pinned_starts, portable_starts=seeded_starts
    )
    for played in rendered:
        audible = np.diff(played[:, 1], prepend=0) > 8 * harness.PCM_ERROR
        np.testing.assert_array_equal(np.flatnonzero(audible), seeded_starts[1::2])


def _assert_controller_translation(
    sfz: Path,
    events: Path,
    probe: str,
    audio: np.ndarray,
    starts: np.ndarray,
    *,
    pitch_bend_response: Literal[
        'diagnose', 'sfizz_symmetric', 'portable_ramp'
    ] = 'diagnose',
    cc_crossfade_response: Literal['diagnose', 'sfizz_endpoints'] = 'diagnose',
    reverse_coordinates: Literal['source_frames', 'sfizz_stream'] = 'source_frames',
    sample_count_response: Literal[
        'portable_one_shot', 'sfizz_repeat'
    ] = 'portable_one_shot',
    sample_end_response: Literal[
        'source_exhaustion', 'portable_hold'
    ] = 'source_exhaustion',
    portable_starts: np.ndarray | None = None,
) -> list[np.ndarray]:
    variation_response = (
        'portable_seeded' if portable_starts is not None else 'diagnose'
    )
    imported = read(
        sfz,
        controller_trigger_response='sfizz_changes',
        reverse_coordinates=reverse_coordinates,
        sample_count_response=sample_count_response,
        sample_end_response=sample_end_response,
        pitch_bend_response=pitch_bend_response,
        cc_crossfade_response=cc_crossfade_response,
        variation_response=variation_response,
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument and imported.binding, (
        imported.unimplemented
    )
    exported = write(
        imported.instrument,
        midi_binding=imported.binding,
        controller_trigger_response='sfizz_changes',
        reverse_coordinates=reverse_coordinates,
        sample_count_response=sample_count_response,
        sample_end_response=sample_end_response,
        cc_crossfade_response=cc_crossfade_response,
        variation_response=variation_response,
    )
    assert exported.complete, exported.unimplemented
    roundtrip = sfz.with_name('roundtrip.sfz')
    roundtrip.write_text(exported.contents)
    np.testing.assert_array_equal(_probe(roundtrip, events, probe, 256), audio)

    score = imported.instrument
    sample = soundfile.read(sfz.with_name('sample.wav'), always_2d=True)[0]
    prepared = prepare(score, {score.assets[0].name: sample})
    midi = MidiConverter(
        source='controller', binding=imported.binding, instrument=score
    )
    performance = []
    for ordinal, line in enumerate(events.read_text().splitlines()):
        tick, kind, key, value = line.split()
        message = (
            ControlChange(channel=1, controller=int(key), value=int(value))
            if kind == 'c'
            else ChannelPressure(channel=1, pressure=int(key))
            if kind == 'p'
            else PitchBend(channel=1, value=int(key))
            if kind == 'w'
            else PolyPressure(channel=1, note=int(key), pressure=int(value))
            if kind == 'k'
            else NoteOff(channel=1, note=int(key), velocity=int(value))
            if kind == 'f'
            else NoteOn(channel=1, note=int(key), velocity=int(value))
        )
        performance.extend(midi.feed(message, tick=int(tick), ordinal=ordinal))
    actions = prepare_trace(prepared, performance, seed=0).actions
    rate = harness.RATE
    renders = []
    for backend in ('numpy', 'native'):
        rendered = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        renders.append(rendered)
        detected = np.flatnonzero(
            np.diff(rendered[:, 0], prepend=0) > 8 * harness.PCM_ERROR
        )
        np.testing.assert_array_equal(
            detected, portable_starts if portable_starts is not None else starts
        )
        if portable_starts is None:
            reference_levels = audio[starts + 64, 0]
            rendered_levels = rendered[starts + 64, 0]
            np.testing.assert_allclose(
                rendered_levels * (reference_levels.max() / rendered_levels.max()),
                reference_levels,
                atol=harness.PCM_ERROR,
                rtol=0,
            )
        soundfile.write(
            sfz.with_name(f'{backend}.wav'), rendered, rate, subtype='FLOAT'
        )
    live = np.empty((rate, 2))
    engine = NativeLiveEngine({'sampler': PersistentSampler(prepared)}, rate)
    engine.advance_into({'sampler': actions}, [], 0, rate, live)
    np.testing.assert_allclose(live, rendered, atol=harness.FLOAT_ERROR, rtol=0)
    soundfile.write(sfz.with_name('live.wav'), live, rate, subtype='FLOAT')
    return renders


def _probe(sfz: Path, events: Path, probe: str, block: int) -> np.ndarray:
    preloaded = sfz.with_stem(f'{sfz.stem}-preloaded')
    preloaded.write_text(
        sfz.read_text().replace('<control>', '<control> hint_ram_based=1', 1)
    )
    raw = sfz.with_suffix('.f32')
    subprocess.run(
        [probe, str(preloaded), str(events), str(raw), '2', str(block)],
        check=True,
        timeout=120,
    )
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
    return audio


def _assert_starts(audio: np.ndarray) -> None:
    def audible_starts(channel: int) -> list[int]:
        increases = np.diff(audio[:, channel], prepend=0)
        return np.flatnonzero(increases > 8 * harness.PCM_ERROR).tolist()

    assert audible_starts(0) == [640, 768, 928, 1792, 2048]
    assert audible_starts(1) == [512]
