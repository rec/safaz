from math import sqrt
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge.sample_instrument import OfflineSampler, SamplerSnapshot, prepare
from ufor.events import ControlChange, Trigger
from ufor.interface import ScoreReference
from ufor.samples import trace

from safaz.model import SfzMidiBindingRequest
from safaz.reader import read


@pytest.mark.parametrize(
    ('declarations', 'value', 'gain'),
    [
        pytest.param('xfin_hicc22=90', 22, sqrt(22 / 90), id='default-power'),
        pytest.param('xf_cccurve=gain xfin_hicc22=127', 63, 0.5, id='top-endpoint'),
        pytest.param('xf_cccurve=gain xfout_locc22=0', 63, 0.5, id='default-upper'),
        pytest.param('xf_cccurve=gain xfin_locc22=64', 63, 0, id='step-below'),
        pytest.param('xf_cccurve=gain xfin_locc22=64', 64, 1, id='step-at'),
        pytest.param(
            'xf_cccurve=gain xfin_locc22=64 xfin_hicc22=64', 64, 1, id='equal-in'
        ),
        pytest.param(
            'xf_cccurve=gain xfout_locc22=64 xfout_hicc22=64', 65, 1, id='equal-out'
        ),
        pytest.param('xf_cccurve=gain xfout_hicc22=64', 127, 1, id='unity-out'),
        pytest.param(
            'xfout_locc22=20 xfout_hicc22=100', 70, sqrt(30 / 80), id='power-out'
        ),
    ],
)
def test_pinned_cc_crossfade_steady_gain(
    declarations: str,
    value: int,
    gain: float,
    request: pytest.FixtureRequest,
    reference_paths: tuple[Path, Path, Path, Path],
) -> None:
    _, executable, _, output = reference_paths
    case = harness.Case(name='unity', notes=[harness.Note(tick=11)], end_tick=6000)
    folder = output / f'cc-crossfade-{request.node.callspec.id}'
    authored = harness.create_inputs(case, folder)
    sfz = folder / 'instrument.sfz'
    control, region = sfz.read_text().split('\n', maxsplit=1)
    sfz.write_text(f'{control} set_cc22={value}\n{region}\n{declarations}\n')

    window = slice(1024, 8192)
    reference = harness.render_reference(executable, folder, 256)
    expected_peak = np.max(np.abs(authored[window]), axis=0) * gain
    actual_peak = np.max(np.abs(reference[window]), axis=0)
    np.testing.assert_allclose(actual_peak, expected_peak, atol=2 * harness.PCM_ERROR)
    imported = read(
        sfz,
        cc_crossfade_response='sfizz_endpoints',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None
    document = imported.instrument
    source = soundfile.read(folder / 'a.wav', always_2d=True)[0]
    prepared = prepare(document, {document.assets[0].name: source})
    note = case.notes[0]
    actions = trace.prepare(
        document.body,
        [
            Trigger(
                tick=note.tick * 25,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=note.key,
                velocity=1,
                pitch_hz=440 * 2 ** ((note.key - 69) / 12),
            )
        ],
        seed=0,
    ).actions
    for backend in ('numpy', 'native'):
        audio = OfflineSampler(prepared, backend).advance(actions, 0, harness.RATE)
        audio *= harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, harness.RATE, subtype='FLOAT')
        measured = np.max(np.abs(audio[window]), axis=0)
        np.testing.assert_allclose(measured, expected_peak, atol=harness.PCM_ERROR)


def test_power_cc_crossfade_and_step_resume_during_a_ramp(
    reference_output: Path,
) -> None:
    case = harness.Case(name='unity', notes=[harness.Note(tick=11)], end_tick=2500)
    folder = reference_output / 'cc-fade-ramp'
    authored = harness.create_inputs(case, folder)[: harness.RATE]
    sfz = folder / 'instrument.sfz'
    sfz.write_text(sfz.read_text() + '\nxfin_hicc22=127 xfin_locc23=64\n')
    imported = read(
        sfz,
        cc_crossfade_response='sfizz_endpoints',
        midi_binding=SfzMidiBindingRequest(
            instrument=ScoreReference(path='instrument.toml'),
            part='main',
            repeated_key_release='oldest',
        ),
    )
    assert imported.complete and imported.instrument is not None
    document = imported.instrument
    source = soundfile.read(folder / 'a.wav', always_2d=True)[0]
    prepared = prepare(document, {document.assets[0].name: source})
    tick = 2400
    actions = trace.prepare(
        document.body,
        [
            Trigger(
                tick=275,
                ordinal=0,
                part='main',
                trigger_id='note',
                key=60,
                velocity=1,
                pitch_hz=440 * 2 ** ((60 - 69) / 12),
            ),
            ControlChange(
                tick=tick,
                ordinal=1,
                part='main',
                scope='part',
                control='cc-22',
                value=126 / 127,
            ),
            ControlChange(
                tick=tick,
                ordinal=2,
                part='main',
                scope='part',
                control='cc-23',
                value=1.0,
            ),
        ],
        seed=0,
    ).actions
    ramp = np.clip((np.arange(harness.RATE) - tick) / 240, 0, 1)
    power = np.interp(ramp * 126, np.arange(127), np.sqrt(np.arange(127) / 126))
    expected = authored * (power * (ramp * 127 >= 64))[:, None]
    for backend in ('numpy', 'native'):
        continuous = OfflineSampler(prepared, backend).advance(actions, 0, harness.RATE)
        split = tick + 113
        renderer = OfflineSampler(prepared, backend)
        first = renderer.advance(actions, 0, split)
        saved = SamplerSnapshot.model_validate_json(
            renderer.snapshot().model_dump_json()
        )
        renderer = OfflineSampler(prepared, backend)
        renderer.restore(saved)
        recovered = np.concatenate([first, renderer.advance([], split, harness.RATE)])
        np.testing.assert_array_equal(recovered, continuous)
        audio = recovered * harness.MASTER_GAIN
        soundfile.write(folder / f'{backend}.wav', audio, harness.RATE, subtype='FLOAT')
        measured = harness.compare(audio, expected)
        assert measured['passed'], measured
