import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.performance import MidiConverter
from middy.messages import ControlChange, NoteOn
from ufor.assets import RelativeFileLocation
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


def test_sfizz_routes_dry_voices_to_inherited_stereo_pairs(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Dry output routing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / 'dry-output-routing'
    folder.mkdir()

    amplitude = 1 / 32
    source = np.full(harness.RATE, amplitude)
    soundfile.write(folder / 'source.wav', source, harness.RATE, subtype='PCM_16')
    soundfile.write(
        folder / 'stereo.wav',
        np.tile((amplitude, amplitude / 2), (harness.RATE, 1)),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=source.wav loop_mode=one_shot amp_veltrack=0 pitch_keytrack=0 '
        'output=1\n'
        '<group> pan=-100\n'
        '<region> key=60\n'
        '<region> key=61 output=0 pan=100\n'
        '<group> output=0\n'
        '<region> key=62 pan=-100\n'
        '<region> key=63 output=1 pan=100\n'
        '<region> sample=stereo.wav key=64 output=1 width=-100\n'
    )
    onsets = [256, 512, 768, 1024, 1280]
    events = folder / 'events.txt'
    events.write_text(
        ''.join(f'{onset} n {key} 127\n' for key, onset in enumerate(onsets, 60))
    )
    four = _render(probe, sfz, events, 4)
    stereo = _render(probe, sfz, events, 2)
    # Mono full-left and full-right panning includes sfizz's 3 dB compensation.
    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    windows = [slice(o + 64, o + 128) for o in onsets]
    expected = level * np.asarray(
        [[0, 0, 1, 0], [0, 1, 1, 0], [1, 1, 1, 0], [1, 1, 1, 1], [1, 1, 1, 1]]
    )
    # Negative full width swaps the unequal stereo source channels.
    expected[-1, 2:] += (
        np.asarray([amplitude / 2, amplitude])
        * 10 ** (6 / 20)
        / 2
        * harness.MASTER_GAIN
    )
    for window, channels in zip(windows, expected, strict=True):
        np.testing.assert_allclose(
            four[window],
            np.broadcast_to(channels, (64, 4)),
            rtol=0,
            atol=2 * harness.PCM_ERROR,
        )
    # A stereo client folds the second pair into the first pair.
    for window in windows:
        np.testing.assert_allclose(
            stereo[window],
            four[window, :2] + four[window, 2:],
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )

    compiled = read(
        sfz,
        output_channels=['main-left', 'main-right', 'aux-left', 'aux-right'],
        output_response='stereo_pairs',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    assets = {}
    for asset in document.assets:
        location = asset.location
        assert isinstance(location, RelativeFileLocation)
        assets[asset.name] = soundfile.read(folder / location.path, always_2d=True)[0]
    prepared = sample_instrument.prepare(document, assets)
    actions = sample_instrument.prepare_trace(
        document.body,
        [
            Trigger(
                tick=onset,
                ordinal=key - 60,
                part='main',
                trigger_id=f'note-{key}',
                key=key,
                pitch_hz=440 * 2 ** ((key - 69) / 12),
                velocity=1,
            )
            for key, onset in enumerate(onsets, 60)
        ],
        seed=0,
    ).actions
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, harness.RATE
        )
        soundfile.write(
            folder / f'{backend}.wav', rendered, harness.RATE, subtype='FLOAT'
        )
        for window in windows:
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                four[window],
                rtol=0,
                atol=2 * harness.PCM_ERROR,
            )


def test_live_mono_pan_stays_within_the_selected_auxiliary_pair(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live output panning requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / 'auxiliary-mono-cc-pan'
    folder.mkdir()

    amplitude = 1 / 32
    soundfile.write(
        folder / 'source.wav',
        np.full(harness.RATE, amplitude),
        harness.RATE,
        subtype='PCM_16',
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 set_cc1=0\n'
        '<global> sample=source.wav loop_mode=one_shot amp_veltrack=0 '
        'pitch_keytrack=0\n'
        '<region> key=60 output=0 pan=-100\n'
        '<region> key=61 output=1 pan=-100 pan_oncc1=200 pan_smoothcc1=8\n'
    )
    # Keep all observations within the probe's preloaded source frames.
    onset, right, left = 512, 2560, 5120
    events = folder / 'events.txt'
    events.write_text(
        f'{onset} n 60 127\n{onset} n 61 127\n{right} c 1 127\n{left} c 1 0\n'
    )
    audio = _render(probe, sfz, events, 4)
    level = amplitude * 10 ** (3 / 20) * harness.MASTER_GAIN
    windows = [slice(s, s + 256) for s in (onset + 1024, right + 2048, left + 2048)]
    for window, gains in zip(
        windows, ([1, 0, 1, 0], [1, 0, 0, 1], [1, 0, 1, 0]), strict=True
    ):
        np.testing.assert_allclose(
            audio[window],
            np.broadcast_to(level * np.asarray(gains), (256, 4)),
            rtol=0,
            atol=2 * harness.PCM_ERROR,
        )
    active_main = audio[onset + 1024 : left + 2304, :2]
    np.testing.assert_allclose(
        active_main,
        np.broadcast_to(active_main[0], active_main.shape),
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    assert np.any(np.min(audio[right : right + 1024, 2:], axis=1) > level / 10)

    compiled = read(
        sfz,
        output_channels=['main-left', 'main-right', 'aux-left', 'aux-right'],
        output_response='stereo_pairs',
        pan_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    document = compiled.instrument
    converter = MidiConverter(
        source='keys', binding=compiled.binding, instrument=document
    )
    performance = [
        e
        for t, i, m in (
            (onset, 0, NoteOn(channel=1, note=60, velocity=127)),
            (onset, 1, NoteOn(channel=1, note=61, velocity=127)),
            (right, 0, ControlChange(channel=1, controller=1, value=127)),
            (left, 0, ControlChange(channel=1, controller=1, value=0)),
        )
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = sample_instrument.prepare_trace(
        document.body, performance, seed=0
    ).actions
    decoded, _ = soundfile.read(folder / 'source.wav', always_2d=True)
    prepared = sample_instrument.prepare(document, {document.assets[0].name: decoded})

    # The portable law interpolates controller position linearly over 8 ms.
    rate = harness.RATE
    ramp_frames = 8 * rate // 1000
    frames = np.arange(onset + 1024, left + 2304)
    position = np.clip((frames - right) / ramp_frames, 0, 1) - np.clip(
        (frames - left) / ramp_frames, 0, 1
    )
    angle = position * np.pi / 2
    expected = level * np.column_stack(
        (np.ones_like(angle), np.zeros_like(angle), np.cos(angle), np.sin(angle))
    )
    split = right + ramp_frames // 2
    for backend in ('numpy', 'native'):
        sampler = sample_instrument.OfflineSampler(prepared, backend)
        head = sampler.advance([a for a in actions if a.tick < split], 0, split)
        saved = sample_instrument.SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        tail_actions = [a for a in actions if a.tick >= split]
        tail = sampler.advance(tail_actions, split, rate)
        sampler.restore(saved)
        boundary = left + 97
        replay = np.concatenate(
            (
                sampler.advance(tail_actions, split, boundary),
                sampler.advance([], boundary, rate),
            )
        )
        np.testing.assert_allclose(replay, tail, rtol=0, atol=harness.FLOAT_ERROR)
        rendered = np.concatenate((head, replay)) * harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}-pan.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rendered[frames], expected, rtol=0, atol=harness.FLOAT_ERROR
        )
        for window in windows:
            np.testing.assert_allclose(
                rendered[window], audio[window], rtol=0, atol=2 * harness.PCM_ERROR
            )


def test_live_stereo_balance_preserves_the_selected_auxiliary_pair(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Live stereo balance requires the pinned sfizz MIDI probe')
    folder = reference_paths[3] / 'auxiliary-stereo-cc-balance'
    folder.mkdir()
    rate = harness.RATE
    main = np.full((rate, 1), 1 / 32)
    aux = np.tile((1 / 16, 1 / 64), (rate, 1))
    soundfile.write(folder / 'main.wav', main, rate, subtype='PCM_16')
    soundfile.write(folder / 'aux.wav', aux, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127 set_cc1=0\n'
        '<global> loop_mode=one_shot amp_veltrack=0 pitch_keytrack=0\n'
        '<region> key=60 sample=main.wav pan=-100\n'
        '<region> key=61 sample=aux.wav output=1 pan=-100 '
        'pan_oncc1=200 pan_smoothcc1=8\n'
    )
    onset, change = 512, 2560
    events = folder / 'events.txt'
    events.write_text(f'{onset} n 60 127\n{onset} n 61 127\n{change} c 1 127\n')
    audio = _render(probe, sfz, events, 4)
    mono = main[0, 0] * 10 ** (3 / 20)
    stereo = aux[0] * (10 ** (6 / 20) / 2**0.5)
    windows = (slice(1536, 1792), slice(4608, 4864))
    for window, level in zip(
        windows, ([mono, 0, stereo[0], 0], [mono, 0, 0, stereo[1]]), strict=True
    ):
        np.testing.assert_allclose(
            audio[window],
            np.broadcast_to(np.asarray(level) * harness.MASTER_GAIN, (256, 4)),
            rtol=0,
            atol=2 * harness.PCM_ERROR,
        )

    compiled = read(
        sfz,
        output_channels=['main-left', 'main-right', 'aux-left', 'aux-right'],
        output_response='stereo_pairs',
        pan_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument and compiled.binding, (
        compiled.unimplemented
    )
    document = compiled.instrument
    converter = MidiConverter(
        source='keys', binding=compiled.binding, instrument=document
    )
    performance = [
        e
        for t, i, m in (
            (onset, 0, NoteOn(channel=1, note=60, velocity=127)),
            (onset, 1, NoteOn(channel=1, note=61, velocity=127)),
            (change, 0, ControlChange(channel=1, controller=1, value=127)),
        )
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = sample_instrument.prepare_trace(
        document.body, performance, seed=0
    ).actions
    assets = {}
    for asset in document.assets:
        assert isinstance(asset.location, RelativeFileLocation)
        assets[asset.name] = soundfile.read(
            folder / asset.location.path, always_2d=True
        )[0]
    prepared = sample_instrument.prepare(document, assets)
    frames = np.arange(onset, windows[-1].stop)
    angle = np.clip((frames - change) / (8 * rate / 1000), 0, 1) * (np.pi / 2)
    expected = harness.MASTER_GAIN * np.column_stack(
        (
            np.full_like(angle, mono),
            np.zeros_like(angle),
            stereo[0] * np.cos(angle),
            stereo[1] * np.sin(angle),
        )
    )
    for backend in ('numpy', 'native'):
        rendered = sample_instrument.OfflineSampler(prepared, backend).advance(
            actions, 0, rate
        )
        soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
        np.testing.assert_allclose(
            rendered[frames] * harness.MASTER_GAIN,
            expected,
            rtol=0,
            atol=harness.FLOAT_ERROR,
        )
        for window in windows:
            np.testing.assert_allclose(
                rendered[window] * harness.MASTER_GAIN,
                audio[window],
                rtol=0,
                atol=2 * harness.PCM_ERROR,
            )


def _render(probe: str, sfz: Path, events: Path, channels: int) -> np.ndarray:
    raw = sfz.parent / f'output-{channels}.f32'
    command = [probe, str(sfz), str(events), str(raw)]
    if channels != 2:
        command.append(str(channels))
    subprocess.run(command, check=True, timeout=120)
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, channels)
    soundfile.write(raw.with_suffix('.wav'), rendered, harness.RATE, subtype='FLOAT')
    return rendered
