import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, prepare, prepare_trace
from middy.messages import ChannelPressure, NoteOn
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('suffix', 'first_key', 'boosted'),
    [
        pytest.param('chanaft', 60, (False, False), id='named-channel-ignored'),
        pytest.param('polyaft', 60, (False, False), id='named-poly-ignored'),
        pytest.param('oncc129', 60, (True, False), id='extended-channel'),
        pytest.param('oncc130', 60, (True, False), id='extended-poly-low-first'),
        pytest.param('oncc130', 61, (False, True), id='extended-poly-high-first'),
    ],
)
def test_sfizz_direct_pitch_and_volume_pressure_follow_extended_controllers(
    suffix: str,
    first_key: int,
    boosted: tuple[bool, bool],
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip(
            'Direct pressure qualification requires the pinned sfizz MIDI probe'
        )
    _, _, _, output = reference_paths
    folder = output / f'direct-pressure-{request.node.callspec.id}'
    folder.mkdir()

    rate = harness.RATE
    frequency = 500
    peak = 0.125
    sample = peak * np.sin(2 * np.pi * frequency * np.arange(rate) / rate)
    soundfile.write(folder / 'sample.wav', sample, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<global> sample=sample.wav pitch_keytrack=0 amp_veltrack=0 '
        'loop_mode=loop_continuous loop_start=0 loop_end=4799 '
        f'pitch_{suffix}=1200 volume_{suffix}=6\n'
        '<region> key=60 pan=-100\n'
        '<region> key=61 pan=100\n'
    )
    messages = (
        '2048 p 127 0\n5120 p 0 0\n'
        if suffix in ('chanaft', 'oncc129')
        else '2048 k 60 127\n5120 k 60 0\n5120 k 61 127\n'
    )
    events = folder / 'events.txt'
    second_key = 61 if first_key == 60 else 60
    events.write_text(f'256 n {first_key} 127\n512 n {second_key} 127\n' + messages)
    raw = folder / 'reference.f32'
    subprocess.run([probe, str(sfz), str(events), str(raw)], check=True, timeout=120)
    audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
    # Both destinations share the same generic pressure controller. For CC130
    # the first voice requesting it selects the key for the whole render block.
    _assert_held_pressure(audio, frequency, peak, boosted)
    if suffix == 'oncc129':
        for backend, rendered in _render_portable_pressure(sfz).items():
            soundfile.write(folder / f'{backend}.wav', rendered, rate, subtype='FLOAT')
            _assert_held_pressure(rendered, frequency, peak, boosted)


def _render_portable_pressure(sfz: Path) -> dict[str, np.ndarray]:
    imported = read(
        sfz,
        pitch_cc_response='portable_ramp',
        volume_cc_response='portable_ramp',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None, imported.unimplemented
    assert imported.binding is not None
    score = imported.instrument
    (asset,) = score.assets
    decoded = soundfile.read(sfz.with_name('sample.wav'), always_2d=True)[0]
    definition = prepare(score, {asset.name: decoded})
    converter = MidiConverter(
        source='direct-pressure', binding=imported.binding, instrument=score
    )
    timeline = [
        (256, NoteOn(channel=1, note=60, velocity=127)),
        (512, NoteOn(channel=1, note=61, velocity=127)),
        (2048, ChannelPressure(channel=1, pressure=127)),
        (5120, ChannelPressure(channel=1, pressure=0)),
    ]
    events = [
        e
        for i, (t, m) in enumerate(timeline)
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = prepare_trace(score.body, events, seed=0).actions
    return {
        backend: OfflineSampler(definition, backend).advance(actions, 0, harness.RATE)
        * harness.MASTER_GAIN
        for backend in ('numpy', 'native')
    }


def _assert_held_pressure(
    audio: np.ndarray, frequency: int, peak: float, boosted: tuple[bool, bool]
) -> None:
    gain = 10 ** (3 / 20) * harness.MASTER_GAIN
    for start, active in zip((896, 3328, 6912), (False, *boosted), strict=True):
        ticks = np.arange(start, start + 960)
        angle = 2 * np.pi * frequency * (2 if active else 1) * ticks / harness.RATE
        basis = np.column_stack((np.sin(angle), np.cos(angle)))
        coefficients = 2 * basis.T @ audio[ticks] / len(ticks)
        np.testing.assert_allclose(
            audio[ticks], basis @ coefficients, rtol=0, atol=harness.PCM_ERROR
        )
        np.testing.assert_allclose(
            np.linalg.norm(coefficients, axis=0),
            peak * gain * (10 ** (6 / 20) if active else 1),
            rtol=0.002,
            atol=harness.PCM_ERROR,
        )
