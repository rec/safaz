import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from middy.messages import NoteOn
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


def _compare_renderers(
    imported: SfzCompileResult, folder: Path, onsets: list[int], reference: np.ndarray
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
    actions = sample_instrument.prepare_trace(score.body, events, seed=0).actions
    decoded, _ = soundfile.read(folder / 'source.wav', always_2d=True)
    prepared = sample_instrument.prepare(score, {score.assets[0].name: decoded})
    block_size = 256
    engine = NativeLiveEngine(
        {'sampler': sample_instrument.PersistentSampler(prepared, voices=4)}, block_size
    )
    live = np.empty(reference.shape, dtype=np.float64)
    for first in range(0, harness.RATE, block_size):
        last = min(first + block_size, harness.RATE)
        batch = [a for a in actions if first <= a.tick < last]
        engine.advance_into({'sampler': batch}, [], first, last, live[first:last])
    for backend, rendered in (
        (
            'numpy',
            sample_instrument.OfflineSampler(prepared, 'numpy').advance(
                actions, 0, harness.RATE
            ),
        ),
        (
            'native',
            sample_instrument.OfflineSampler(prepared, 'native').advance(
                actions, 0, harness.RATE
            ),
        ),
        ('native-live', live),
    ):
        audio = rendered * harness.MASTER_GAIN
        soundfile.write(
            folder / f'enge-{backend}.wav', audio, harness.RATE, subtype='FLOAT'
        )
        for onset in onsets:
            frames = slice(onset + 64, onset + 128)
            np.testing.assert_allclose(
                audio[frames],
                reference[frames],
                rtol=0,
                atol=harness.FLOAT_ERROR,
                err_msg=f'{backend} held effect-bus levels at frame {onset}',
            )
