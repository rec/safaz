import subprocess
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
    ('pitch_cc', 'volume_cc'),
    [(0, 0), (127, 0), (127, 127), (0, 127)],
    ids=['base', 'pitch', 'pitch-and-volume', 'volume'],
)
def test_numbered_lfo_has_independent_pitch_and_volume_depths(
    pitch_cc: int,
    volume_cc: int,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Numbered LFO depth qualification requires the pinned sfizz probe')
    _, _, _, output = reference_paths
    folder = output / f'numbered-lfo-depth-{pitch_cc}-{volume_cc}'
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
    # With rate zero, wave 6 sits at -1. Pitch depth crosses zero while
    # the omitted volume base contributes zero at its own CC's low endpoint.
    pitch = 75 - 150 * pitch_cc / 127
    volume = -6 * volume_cc / 127
    waveforms = []
    window = slice(onset + 1024, onset + 6144)
    for variant, opcodes in (
        (
            'lfo',
            'lfo1_wave=6 lfo1_freq_oncc20=12 lfo1_pitch=-75 '
            'lfo1_pitch_oncc21=150 lfo1_volume_oncc22=6',
        ),
        ('static', f'tune={pitch:g} volume={volume:g}'),
    ):
        sfz = folder / f'{variant}.sfz'
        sfz.write_text(
            '<control> set_cc7=127\n'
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

    result = read(
        folder / 'lfo.sfz',
        pitch_lfo_response='sfizz_waveforms',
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
    slot = document.body.slots[0]
    assert list(slot.envelfos) == ['numbered-lfo-1']
    assert {
        r.target.parameter
        for r in slot.modulation.routes
        if r.source == 'numbered-lfo-1'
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
    actions = trace.prepare(document.body, performance, seed=0).actions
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
