from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, SamplerSnapshot, prepare
from middy.messages import ControlChange, NoteOn
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    'prefix,destination', [('lfo1', 'volume'), ('amplfo', 'depth')]
)
def test_rate_cc_holds_phase_and_resumes_after_restore(
    prefix: str,
    destination: str,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, _, _, output = reference_paths
    folder = output / f'portable-lfo-rate-cc-{prefix}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2))
    source[:, 0] = 1 / 16
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    frequency = rate / 4096
    sfz.write_text(
        '<region> sample=sample.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        f'{prefix}_{destination}=6 {prefix}_wave=0 '
        f'{prefix}_freq={frequency} {prefix}_freq_oncc20={-frequency}\n'
    )
    result = read(
        sfz,
        amplitude_lfo_response='sfizz_waveforms',
        lfo_rate_response='portable_step',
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
    converter = MidiConverter(
        source='keys', binding=result.binding, instrument=document
    )
    onset, hold, resume = 256, 853, 2039
    events = [
        *converter.feed(
            NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0
        ),
        *converter.feed(
            ControlChange(channel=1, controller=20, value=127), tick=hold, ordinal=1
        ),
        *converter.feed(
            ControlChange(channel=1, controller=20, value=0), tick=resume, ordinal=2
        ),
    ]
    actions = trace.prepare(document.body, events, seed=0).actions
    prepared = prepare(document, {document.assets[0].name: source})
    active_frames = np.arange(onset, rate)
    running = (active_frames < hold) | (active_frames >= resume)
    phase = (0.25 + np.r_[0, np.cumsum(running[:-1]) / 4096]) % 1
    triangle = 1 - 4 * np.abs(phase - 0.5)
    expected = np.zeros_like(source)
    center_balance = 10 ** (6 / 20) / 2
    expected[onset:, 0] = center_balance * source[onset:, 0] * 10 ** (6 * triangle / 20)
    split = resume - 39
    for backend in ('numpy', 'native'):
        sampler = OfflineSampler(prepared, backend)
        head = sampler.advance([a for a in actions if a.tick < split], 0, split)
        saved = SamplerSnapshot.model_validate_json(
            sampler.snapshot().model_dump_json()
        )
        tail_actions = [a for a in actions if a.tick >= split]
        tail = sampler.advance(tail_actions, split, rate)
        audio = np.concatenate([head, tail])
        soundfile.write(folder / f'{backend}.wav', audio, rate, subtype='FLOAT')
        np.testing.assert_allclose(audio, expected, rtol=0, atol=harness.FLOAT_ERROR)
        sampler.restore(saved)
        boundary = resume + 821
        replay = np.concatenate(
            [
                sampler.advance(
                    [a for a in tail_actions if a.tick < boundary], split, boundary
                ),
                sampler.advance(
                    [a for a in tail_actions if a.tick >= boundary], boundary, rate
                ),
            ]
        )
        np.testing.assert_allclose(replay, tail, rtol=0, atol=harness.FLOAT_ERROR)
