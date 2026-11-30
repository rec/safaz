import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.live import NativeLiveEngine
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, PersistentSampler, prepare
from middy.messages import ControlChange, NoteOn
from ufor.interface import ScoreReference
from ufor.samples.trace import prepare as prepare_trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('stereo', [False, True], ids=['mono', 'stereo'])
@pytest.mark.parametrize('direction', [-1, 1], ids=['left', 'right'])
def test_sfizz_saturates_the_sum_of_pan_modulators(
    stereo: bool,
    direction: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Held pan modulation requires the pinned sfizz probe')
    folder = reference_paths[3] / f'pan-saturation-{request.node.callspec.id}'
    folder.mkdir()
    source = np.tile([0.125, -0.0625] if stereo else [0.125], (harness.RATE, 1))
    soundfile.write(folder / 'source.wav', source, harness.RATE, subtype='PCM_16')
    events = folder / 'events.txt'
    events.write_text('256 n 60 127\n2048 c 2 127\n4096 c 2 0\n')
    common = (
        '<control> set_cc7=127 set_cc1=127 set_cc2=0\n'
        '<region> sample=source.wav key=60 pitch_keytrack=0 amp_veltrack=0 '
    )
    results: dict[str, np.ndarray] = {}
    for name, pan in (
        (
            'modulated',
            (
                f'pan={75 * direction} pan_oncc1={20 * direction} '
                f'pan_oncc2={20 * direction} pan_smoothcc2=8'
            ),
        ),
        ('interior', f'pan={95 * direction}'),
        ('endpoint', f'pan={100 * direction}'),
    ):
        sfz = folder / f'{name}.sfz'
        sfz.write_text(common + pan + '\n')
        raw = sfz.with_suffix('.f32')
        subprocess.run(
            [probe, str(sfz), str(events), str(raw)], check=True, timeout=120
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        soundfile.write(raw.with_suffix('.wav'), audio, harness.RATE, subtype='FLOAT')
        results[name] = audio
    for window, expected in (
        (slice(1024, 1792), 'interior'),
        (slice(3072, 3840), 'endpoint'),
        (slice(5120, 5888), 'interior'),
    ):
        np.testing.assert_array_equal(
            results['modulated'][window], results[expected][window]
        )
    quiet = 0 if direction == 1 else 1
    assert np.max(np.abs(results['interior'][3072:3840, quiet])) > 0.001
    assert np.max(np.abs(results['endpoint'][3072:3840, quiet])) < harness.PCM_ERROR

    compiled = read(
        folder / 'modulated.sfz',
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
        for t, m in (
            (256, NoteOn(channel=1, note=60, velocity=127)),
            (2048, ControlChange(channel=1, controller=2, value=127)),
            (4096, ControlChange(channel=1, controller=2, value=0)),
        )
        for e in converter.feed(m, tick=t, ordinal=0)
    ]
    actions = prepare_trace(document.body, performance, seed=0).actions
    rate = harness.RATE
    frames = np.arange(rate)
    cc = np.clip((frames - 2048) / 384, 0, 1) - np.clip((frames - 4096) / 384, 0, 1)
    position = np.clip(direction * (0.95 + 0.2 * cc), -1, 1)
    angle = (position + 1) * np.pi / 4
    compensation = 10 ** (6 / 20) / 2**0.5 if stereo else 10 ** (3 / 20)
    expected = source * np.column_stack((np.cos(angle), np.sin(angle))) * compensation
    expected[:256] = 0
    prepared = prepare(document, {document.assets[0].name: source})
    for backend in ('numpy', 'native'):
        audio = OfflineSampler(prepared, backend).advance(actions, 0, rate)
        np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')

    live = NativeLiveEngine({'sampler': PersistentSampler(prepared, voices=1)}, rate)
    audio = np.zeros_like(expected)
    split = 2112
    head = [a for a in actions if a.tick < split]
    tail = [a for a in actions if a.tick >= split]
    live.advance_into({'sampler': head}, [], 0, split, audio[:split])
    snapshot = live.snapshot()
    live.advance_into({'sampler': tail}, [], split, rate, audio[split:])
    np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)
    live.restore(snapshot)
    replay = np.zeros_like(audio[split:])
    live.advance_into({'sampler': tail}, [], split, rate, replay)
    np.testing.assert_array_equal(replay, audio[split:])
    soundfile.write(folder / 'native-live.wav', audio, rate, subtype='FLOAT')
