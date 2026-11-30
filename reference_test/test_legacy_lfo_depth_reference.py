import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.performance import MidiConverter
from enge.sample_instrument import OfflineSampler, prepare
from middy.messages import ChannelPressure, ControlChange, NoteOn, PolyPressure
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize('amount', [0, 127])
@pytest.mark.parametrize('destination', ['pitch', 'filter'])
@pytest.mark.parametrize('control', ['_oncc21', 'chanaft', 'polyaft'])
def test_held_legacy_lfo_depth_equals_the_static_destination(
    amount: int,
    destination: str,
    control: str,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Held LFO depth requires the pinned sfizz MIDI probe')
    _, _, _, output = reference_paths
    folder = output / f'held-{destination}-lfo-depth-{control}-{amount}'
    folder.mkdir()
    rate = harness.RATE
    frames = np.arange(rate)
    source = np.zeros((rate, 2))
    if destination == 'pitch':
        source[:, 0] = 0.0625 + frames / (8 * rate)
        prefix = 'pitchlfo'
        depth = 100
        settings = ''
        static = f'tune={-depth * amount // 127}'
    else:
        source[:, 0] = 0.125 * np.sin(2 * np.pi * 2000 * frames / rate)
        prefix = 'fillfo'
        depth = 1200
        settings = 'cutoff=2000 fil_type=lpf_2p'
        static = f'cutoff={2000 * 2 ** (-amount / 127):g} fil_type=lpf_2p'
    sample = folder / 'sample.wav'
    soundfile.write(sample, source, rate, subtype='PCM_16')
    decoded = soundfile.read(sample, always_2d=True)[0]
    # Wave 6 starts at -1 and the unused rate CC holds it at phase zero.
    live = (
        f'{settings} {prefix}_wave=6 {prefix}_freq_oncc20=12 '
        f'{prefix}_depth{control}={depth}'
    )
    onset = 512
    if control == 'chanaft':
        pressure_events = f'0 p {amount} 0\n'
        messages = [ChannelPressure(channel=1, pressure=amount)]
    elif control == 'polyaft':
        pressure_events = f'0 k 60 {amount}\n0 k 61 {127 - amount}\n'
        messages = [
            PolyPressure(channel=1, note=60, pressure=amount),
            PolyPressure(channel=1, note=61, pressure=127 - amount),
        ]
    else:
        pressure_events = f'0 c 21 {amount}\n'
        messages = [ControlChange(channel=1, controller=21, value=amount)]
    events = folder / 'events.txt'
    events.write_text(f'0 c 20 0\n{pressure_events}{onset} n 60 127\n')
    rendered: dict[tuple[str, str], np.ndarray] = {}
    for variant, opcodes in [('live', live), ('static', static)]:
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
        rendered['sfizz', variant] = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
        result = read(
            sfz,
            filter_response='sfizz_rbj',
            filter_lfo_response='sfizz_waveforms',
            pitch_lfo_response='sfizz_waveforms',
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
        actions = trace.prepare(
            document.body,
            [
                *(
                    e
                    for i, m in enumerate(messages)
                    for e in converter.feed(m, tick=0, ordinal=i)
                ),
                *converter.feed(
                    NoteOn(channel=1, note=60, velocity=127), tick=onset, ordinal=0
                ),
            ],
            seed=0,
        ).actions
        prepared = prepare(document, {document.assets[0].name: decoded})
        for backend in ('numpy', 'native'):
            rendered[backend, variant] = OfflineSampler(prepared, backend).advance(
                actions, 0, rate
            )
    window = slice(onset + 1024, onset + 6144)
    for backend in ('sfizz', 'numpy', 'native'):
        actual, expected = (rendered[backend, v] for v in ('live', 'static'))
        for variant, audio in [('live', actual), ('static', expected)]:
            soundfile.write(
                folder / f'{backend}-{variant}.wav', audio, rate, subtype='FLOAT'
            )
        assert np.max(np.abs(expected[window])) > 100 * harness.PCM_ERROR
        np.testing.assert_allclose(
            actual[window], expected[window], rtol=0, atol=harness.PCM_ERROR
        )
