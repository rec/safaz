import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.sample_instrument import (
    OfflineSampler,
    PersistentSampler,
    SamplerSnapshot,
    prepare,
    prepare_trace,
)
from ufor.events import Release, Trigger
from ufor.interface import ScoreReference

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


def test_sfizz_generated_sine_tracks_note_pitch_and_releases_independently(
    reference_paths: tuple[Path, Path, Path, Path], request: pytest.FixtureRequest
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Generated-source note timing requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / 'generated-source'
    folder.mkdir()
    sfz = folder / 'instrument.sfz'
    sfz.write_text(GENERATED_SFZ)
    events = folder / 'events.txt'
    events.write_text(
        '256 n 60 127\n512 n 69 127\n512 n 81 127\n8192 f 69 0\n16384 f 81 0\n'
        f'{CHOKED_ONSET} n 69 127\n{SILENT_CHOKE} n 60 127\n'
    )
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    rendered = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(folder / 'reference.wav', rendered, harness.RATE, subtype='FLOAT')

    assert not np.any(rendered[:512])
    frames = np.arange(1200, 3600)
    for channel, frequency in enumerate((440, 880)):
        signal = rendered[frames, channel]
        phase = 2 * np.pi * frequency * (frames - 512) / harness.RATE
        basis = np.column_stack((np.sin(phase), np.cos(phase)))
        coefficients = 2 * basis.T @ signal / len(frames)
        assert coefficients[0] < -0.001
        assert abs(coefficients[1]) < 0.15 * abs(coefficients[0])
        np.testing.assert_allclose(
            signal, basis @ coefficients, rtol=0, atol=2 * harness.PCM_ERROR
        )

    assert np.max(np.abs(rendered[11000:14000, 0])) < harness.PCM_ERROR
    assert np.max(np.abs(rendered[11000:14000, 1])) > 0.001
    assert np.max(np.abs(rendered[19000:CHOKED_ONSET])) < harness.PCM_ERROR
    assert np.max(np.abs(rendered[CHOKED_ONSET:SILENT_CHOKE, 0])) > 0.001
    assert np.max(np.abs(rendered[SILENT_CHOKE + 4000 :])) < harness.PCM_ERROR

    imported = read(
        sfz,
        generated_source_response='sfizz_fixed_phase',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    exported = write(
        imported.instrument,
        generated_source_response='sfizz_fixed_phase',
        midi_binding=imported.binding,
    )
    assert exported.complete, exported.unimplemented
    exported_path = folder / 'exported.sfz'
    exported_path.write_text(exported.contents)
    exported_raw = folder / 'exported.f32'
    subprocess.run(
        [probe, str(exported_path), str(events), str(exported_raw)],
        check=True,
        timeout=120,
    )
    exported_audio = np.fromfile(exported_raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(
        folder / 'exported.wav', exported_audio, harness.RATE, subtype='FLOAT'
    )
    np.testing.assert_array_equal(exported_audio, rendered)


@pytest.mark.parametrize('mixed', [False, True], ids=['generated-only', 'mixed'])
def test_converted_generated_sources_keep_phase_and_note_release(
    mixed: bool, tmp_path: Path
) -> None:
    rate = harness.RATE
    sfz = tmp_path / 'instrument.sfz'
    text = GENERATED_SFZ
    file_start = 20480
    silence_pitch = 440 * 2 ** ((60 - 69) / 12)
    events: list[Trigger | Release] = [
        Trigger(
            tick=256,
            ordinal=0,
            part='main',
            trigger_id='silence',
            key=60,
            pitch_hz=silence_pitch,
        ),
        Trigger(
            tick=512, ordinal=1, part='main', trigger_id='a4', key=69, pitch_hz=440
        ),
        Trigger(
            tick=512, ordinal=2, part='main', trigger_id='a5', key=81, pitch_hz=880
        ),
        Release(tick=8192, ordinal=3, part='main', trigger_id='a4'),
        Release(tick=16384, ordinal=4, part='main', trigger_id='a5'),
    ]
    asset = tmp_path / 'sample.wav'
    if mixed:
        source = np.full((rate, 1), -0.5)
        source[32:64, 0] = 0.5
        source[64:96, 0] = 0.125
        soundfile.write(asset, source, rate, subtype='PCM_16')
        text += (
            '<region> sample=sample.wav pitch_keycenter=64 key=64 pitch_keytrack=0 '
            'pan=-100 loop_mode=no_loop offset=32 end=95\n'
        )
        events.append(
            Trigger(tick=file_start, ordinal=5, part='main', trigger_id='file', key=64)
        )
    events.extend(
        [
            Trigger(
                tick=CHOKED_ONSET,
                ordinal=6,
                part='main',
                trigger_id='choked',
                key=69,
                pitch_hz=440,
            ),
            Trigger(
                tick=SILENT_CHOKE,
                ordinal=7,
                part='main',
                trigger_id='choker',
                key=60,
                pitch_hz=silence_pitch,
            ),
        ]
    )
    sfz.write_text(text)
    imported = read(
        sfz,
        generated_source_response='sfizz_fixed_phase',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    score = imported.instrument
    assert len(score.assets) == int(mixed)
    decoded = (
        {score.assets[0].name: soundfile.read(asset, always_2d=True)[0]}
        if mixed
        else {}
    )
    prepared = prepare(score, decoded)
    actions = prepare_trace(score.body, events, seed=0).actions

    expected_file = np.zeros((CHOKED_ONSET - 20000, 2))
    gain = 10 ** ((-24 + 3) / 20)
    if mixed:
        start = file_start - 20000
        expected_file[start : start + 32, 0] = 0.5 * gain
        expected_file[start + 32 : start + 64, 0] = 0.125 * gain
    split = 8433
    for backend in ('numpy', 'native'):
        continuous = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        renderer = OfflineSampler(prepared, backend)
        first = renderer.advance([a for a in actions if a.tick < split], 0, split)
        saved = SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        renderer = OfflineSampler(prepared, backend)
        renderer.restore(saved)
        recovered = renderer.advance(
            [a for a in actions if a.tick >= split], split, rate
        )
        np.testing.assert_allclose(first, continuous[:split], rtol=0, atol=5e-13)
        np.testing.assert_allclose(recovered, continuous[split:], rtol=0, atol=5e-13)
        soundfile.write(tmp_path / f'{backend}.wav', continuous, rate, subtype='DOUBLE')

        assert not np.any(continuous[:512])
        for channel, frequency, onset, release in (
            (0, 440, 512, 8192),
            (1, 880, 512, 16384),
            (0, 440, CHOKED_ONSET, SILENT_CHOKE),
        ):
            ticks = np.arange(onset, release + 256)
            phase = 2 * np.pi * frequency * (ticks - onset) / rate
            envelope = np.exp(-9 * np.maximum(ticks - release, 0) / (0.02 * rate))
            np.testing.assert_allclose(
                continuous[ticks, channel],
                -np.sin(phase) * gain * envelope,
                rtol=0,
                atol=5e-9,
            )
        assert np.max(np.abs(continuous[11000:14000, 0])) < harness.PCM_ERROR
        assert not np.any(continuous[SILENT_CHOKE + 4000 :])
        np.testing.assert_allclose(
            continuous[20000:CHOKED_ONSET], expected_file, rtol=0, atol=2e-12
        )

    live = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=3)}, rate)
    rendered = np.empty_like(continuous)
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': head}, [], 0, split, rendered[:split])
    saved = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, rendered[split:])
    np.testing.assert_allclose(rendered, continuous, rtol=0, atol=5e-12)
    live.restore(saved)
    replay = np.empty_like(rendered[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, rendered[split:])
    soundfile.write(tmp_path / 'native-live.wav', rendered, rate, subtype='DOUBLE')


@pytest.mark.parametrize(
    ('sample', 'coefficients'),
    [
        ('tri', (8 / np.pi**2, 0, -8 / (9 * np.pi**2))),
        ('square', (4 / np.pi, 0, 4 / (3 * np.pi))),
        ('saw', (2 / np.pi, -1 / np.pi, 2 / (3 * np.pi))),
    ],
)
def test_portable_generated_source_matches_signed_harmonics_through_conversion(
    sample: str, coefficients: tuple[float, float, float], tmp_path: Path
) -> None:
    rate = harness.RATE
    sfz = tmp_path / 'instrument.sfz'
    sfz.write_text(
        f'<region> sample=*{sample} key=69 amp_veltrack=0 pan=-100 volume=-24 '
        'ampeg_release=0.02\n'
    )
    imported = read(sfz, generated_source_response='portable_band_limited')
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    prepared = prepare(imported.instrument, {})
    onset, release, split = 512, 16_384, 6147
    events = [
        Trigger(
            tick=onset, ordinal=0, part='main', trigger_id='note', key=69, pitch_hz=440
        ),
        Release(tick=release, ordinal=0, part='main', trigger_id='note'),
    ]
    actions = prepare_trace(prepared, events, seed=0).actions
    numpy_audio = OfflineSampler(prepared, 'numpy').advance(actions, 0, rate)
    native_audio = OfflineSampler(prepared, 'native').advance(actions, 0, rate)
    live = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=1)}, rate)
    live_audio = np.empty_like(native_audio)
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': head}, [], 0, split, live_audio[:split])
    saved = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, live_audio[split:])
    live.restore(saved)
    replay = np.empty_like(live_audio[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, live_audio[split:])

    frames = np.arange(2400, 14400)
    phase = 2 * np.pi * 440 * frames / rate
    basis = np.sin(np.arange(1, 4)[:, None] * phase)
    gain = 10 ** ((-24 + 3) / 20)
    for backend, rendered in (
        ('numpy', numpy_audio),
        ('native', native_audio),
        ('native-live', live_audio),
    ):
        measured = 2 * basis @ rendered[onset + frames, 0] / (len(frames) * gain)
        np.testing.assert_allclose(measured, coefficients, rtol=0, atol=1e-6)
        np.testing.assert_allclose(rendered, numpy_audio, rtol=0, atol=5e-12)
        assert np.max(np.abs(rendered[release : release + 100, 0])) > 0.01
        assert np.max(np.abs(rendered[release + 3000 :])) < harness.PCM_ERROR
        soundfile.write(tmp_path / f'{backend}.wav', rendered, rate, subtype='DOUBLE')


GENERATED_SFZ = (
    '<control> set_cc7=127\n'
    '<global> amp_veltrack=0 volume=-24 pitch_keycenter=69 ampeg_release=0.02\n'
    '<region> sample=*sine oscillator_phase=0 lokey=69 hikey=69 pan=-100 '
    'off_by=7 off_mode=normal\n'
    '<region> sample=*sine oscillator_phase=0 lokey=81 hikey=81 pan=100\n'
    '<region> sample=*silence lokey=60 hikey=60 group=7\n'
)
CHOKED_ONSET = 22016
SILENT_CHOKE = 23040
