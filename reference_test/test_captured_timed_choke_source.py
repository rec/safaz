import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import sample_instrument, sampler
from ufor.events import Trigger
from ufor.interface import ScoreReference

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('engine', ['sfizz', 'numpy', 'native'])
@pytest.mark.parametrize(
    ('opcodes', 'effective_seconds'),
    [
        pytest.param('off_time=0.04', 0.04, id='timed-independent-of-note-release'),
        pytest.param('off_time=0.001', 0.006, id='positive-duration-below-floor'),
        pytest.param('off_time=0', 0.0, id='zero-skips-exponential'),
        pytest.param(
            'off_time=0.04 off_mode=normal', 0.3, id='later-normal-uses-note-release'
        ),
        pytest.param(
            'off_time=0.04 off_mode=fast', 0.006, id='later-fast-uses-default'
        ),
        pytest.param('off_mode=fast off_time=0.04', 0.04, id='later-time-wins'),
    ],
)
def test_timed_choke_captures_level_and_selects_release(
    opcodes: str,
    effective_seconds: float,
    engine: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if engine == 'sfizz' and not probe:
        pytest.skip('Exact note timing requires the pinned sfizz MIDI probe')
    if engine != 'sfizz' and not hasattr(sampler.SampleVoiceRenderer, 'choke_release'):
        pytest.skip('Installed enge predates captured choke playback')
    _, _, _, output = reference_paths
    folder = output / f'captured-timed-choke-{request.node.callspec.id}'
    folder.mkdir()
    onset, choke = 256, 868
    attack = 0.05
    audio = np.zeros((harness.RATE, 2))
    audio[:, 0] = 0.25
    soundfile.write(folder / 'victim.wav', audio, harness.RATE, subtype='PCM_16')
    soundfile.write(
        folder / 'choker.wav', np.zeros_like(audio), harness.RATE, subtype='PCM_16'
    )
    sfz = folder / 'instrument.sfz'
    sfz.write_text(
        '<control> set_cc7=127\n'
        '<region> sample=victim.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        'loop_mode=loop_continuous loop_start=0 loop_end=4095 off_by=7 '
        f'ampeg_attack={attack} ampeg_release=0.3 {opcodes}\n'
        '<region> sample=choker.wav key=61 pitch_keytrack=0 group=7 loop_mode=no_loop\n'
    )
    if engine == 'sfizz':
        events = folder / 'events.txt'
        events.write_text(f'{onset} n 60 127\n{choke} n 61 127\n')
        raw_output = folder / 'reference.f32'
        subprocess.run(
            [probe, str(sfz), str(events), str(raw_output)], check=True, timeout=120
        )
        reference = np.fromfile(raw_output, dtype=np.float32).reshape(-1, 2)
        nominal_gain = harness.MASTER_GAIN
        first_decrement = 1
    else:
        reference = _render_enge(sfz, engine, onset, choke)
        nominal_gain = 1.0
        first_decrement = 0
    soundfile.write(folder / 'rendered.wav', reference, harness.RATE, subtype='FLOAT')

    captured = reference[choke - first_decrement, 0]
    attack_level = (choke - onset) / (attack * harness.RATE)
    assert captured == pytest.approx(
        audio[0, 0] * nominal_gain * attack_level, rel=0.006
    )
    if effective_seconds:
        ticks = np.arange(128) + first_decrement
        expected = captured * np.exp(-9 * ticks / (effective_seconds * harness.RATE))
    else:
        fade_frames = int(0.05 * harness.RATE)
        ticks = np.arange(fade_frames + 2) + first_decrement
        expected = captured * np.maximum(0, 1 - ticks / fade_frames)
    np.testing.assert_allclose(
        reference[choke : choke + len(ticks), 0],
        expected,
        rtol=0,
        atol=harness.PCM_ERROR,
    )


def _render_enge(sfz: Path, engine: str, onset: int, choke: int) -> np.ndarray:
    compiled = read(
        sfz,
        timed_choke_response='portable_captured',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert compiled.complete and compiled.instrument is not None, compiled.unimplemented
    document = compiled.instrument
    definition = sample_instrument.prepare(
        document,
        {
            a.name: soundfile.read(sfz.parent / a.location.path, always_2d=True)[0]
            for a in document.assets
        },
    )
    events = [
        Trigger(tick=onset, ordinal=0, part='main', trigger_id='victim', key=60),
        Trigger(tick=choke, ordinal=1, part='main', trigger_id='choker', key=61),
    ]
    actions = sample_instrument.prepare_trace(document.body, events, seed=0).actions
    return sample_instrument.OfflineSampler(definition, engine).advance(
        actions, 0, harness.RATE
    )
