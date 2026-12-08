from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, SamplerSnapshot, prepare
from middy.messages import ChannelPressure, ControlChange, NoteOn, PolyPressure
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('prefix', 'destination', 'base', 'amount', 'zero_origin', 'rate_cc'),
    [
        pytest.param('lfo1', 'volume', 6, 0, False, 20, id='numbered-rate'),
        pytest.param(
            'lfo1', 'volume', 6, 0, False, 129, id='numbered-channel-pressure'
        ),
        pytest.param('lfo1', 'volume', 6, 0, False, 130, id='numbered-key-pressure'),
        pytest.param('amplfo', 'depth', 6, 0, False, 20, id='legacy-rate'),
        pytest.param('amplfo', 'depth', 0, 6, False, 20, id='zero-depth'),
        pytest.param('amplfo', 'depth', -2, -4, False, 20, id='negative-depth'),
        pytest.param('amplfo', 'depth', 0, 6, True, 20, id='zero-rate'),
    ],
)
def test_lfo_ccs_hold_phase_and_resume_after_restore(
    prefix: str,
    destination: str,
    base: int,
    amount: int,
    zero_origin: bool,
    rate_cc: int,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, _, _, output = reference_paths
    folder = output / f'portable-lfo-cc-{prefix}-{amount}-{zero_origin}-{rate_cc}'
    folder.mkdir()
    rate = harness.RATE
    source = np.zeros((rate, 2))
    source[:, 0] = 1 / 16
    soundfile.write(folder / 'sample.wav', source, rate, subtype='PCM_16')
    sfz = folder / 'instrument.sfz'
    frequency = rate / 4096
    sfz.write_text(
        '<region> sample=sample.wav key=60 amp_veltrack=0 pitch_keytrack=0 '
        f'{prefix}_{destination}={base} {prefix}_wave=0'
        + (
            f' {prefix}_freq_oncc{rate_cc}={frequency}'
            if zero_origin
            else f' {prefix}_freq={frequency} {prefix}_freq_oncc{rate_cc}={-frequency}'
        )
        + (f' amplfo_depth_oncc21={amount}' if amount else '')
        + '\n'
    )
    result = read(
        sfz,
        amplitude_lfo_response='sfizz_waveforms',
        lfo_rate_response='portable_step',
        lfo_depth_response='portable_step',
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
    start_motion = onset + 111 if zero_origin else onset
    louder, quieter = 1157, 3013

    def rate_message(value: int) -> ControlChange | ChannelPressure | PolyPressure:
        if rate_cc == 129:
            return ChannelPressure(channel=1, pressure=value)
        if rate_cc == 130:
            return PolyPressure(channel=1, note=60, pressure=value)
        return ControlChange(channel=1, controller=rate_cc, value=value)

    messages = [
        (onset, NoteOn(channel=1, note=60, velocity=127)),
        (
            hold,
            rate_message(0 if zero_origin else 127),
        ),
        (
            resume,
            rate_message(127 if zero_origin else 0),
        ),
    ]
    if zero_origin:
        messages.append((start_motion, rate_message(127)))
    if rate_cc == 130:
        messages.append((hold + 11, PolyPressure(channel=1, note=61, pressure=0)))
    if amount:
        messages.extend(
            [
                (louder, ControlChange(channel=1, controller=21, value=127)),
                (quieter, ControlChange(channel=1, controller=21, value=0)),
            ]
        )
    events = [
        e
        for i, (t, m) in enumerate(sorted(messages, key=lambda p: p[0]))
        for e in converter.feed(m, tick=t, ordinal=i)
    ]
    actions = trace.prepare(document.body, events, seed=0).actions
    prepared = prepare(document, {document.assets[0].name: source})
    active_frames = np.arange(onset, rate)
    running = ((active_frames >= start_motion) & (active_frames < hold)) | (
        active_frames >= resume
    )
    phase = (0.25 + np.r_[0, np.cumsum(running[:-1]) / 4096]) % 1
    triangle = 1 - 4 * np.abs(phase - 0.5)
    depth = base + amount * ((active_frames >= louder) & (active_frames < quieter))
    expected = np.zeros_like(source)
    center_balance = 10 ** (6 / 20) / 2
    expected[onset:, 0] = (
        center_balance * source[onset:, 0] * 10 ** (depth * triangle / 20)
    )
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
