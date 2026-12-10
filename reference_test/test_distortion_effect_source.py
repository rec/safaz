import subprocess
from pathlib import Path

import harness
import numpy as np
import pytest
import soundfile
from enge import effects
from ufor import audio_effects


def test_distortion_mix_depends_on_position_in_pinned_chain(
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-pressure-probe')
    if not probe:
        pytest.skip('Distortion requires the pinned sfizz MIDI probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / 'distortion-stage-position'
    folder.mkdir()
    events = folder / 'events.txt'
    events.write_text('256 n 60 127\n')
    rate = harness.RATE
    time = np.arange(rate) / rate
    samples = np.zeros(rate)
    samples[:2048] = 0.25 * np.sin(2 * np.pi * 937 * time[:2048])
    soundfile.write(folder / 'source.wav', samples, rate, subtype='PCM_16')
    identity = '<effect> bus=main type=gain gain=0\n'
    defaults = '<effect> bus=main type=disto\n'
    drive = '<effect> bus=main type=disto disto_dry=100 disto_depth=36 disto_tone=65 '
    rendered = {}
    for label, stages in {
        'identity': identity,
        'first-defaults': defaults,
        'chained-defaults': identity + defaults,
        'zero-drive': '<effect> bus=main type=disto disto_dry=0 disto_wet=100\n',
        'first-dry': drive + 'disto_wet=0\n',
        'first-blend': drive + 'disto_wet=37.5\n',
        'first-wet': drive + 'disto_wet=100\n',
        'four-stages': drive + 'disto_wet=100 disto_stages=4\n',
        'chained-dry': identity + drive + 'disto_wet=0\n',
        'chained-routing-only': (
            '<effect> bus=main directtomain=100\n' + drive + 'disto_wet=0\n'
        ),
        'chained-wet': identity + drive + 'disto_wet=100\n',
    }.items():
        instrument = folder / f'{label}.sfz'
        instrument.write_text(
            '<control> set_cc7=127 hint_ram_based=1\n'
            f'{stages}'
            '<region> sample=source.wav key=60 end=4095 loop_mode=one_shot '
            'amp_veltrack=0\n'
        )
        raw = instrument.with_suffix('.f32')
        subprocess.run(
            [probe, str(instrument), str(events), str(raw)],
            check=True,
            timeout=120,
        )
        audio = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)[:rate]
        assert len(audio) == rate
        soundfile.write(raw.with_suffix('.wav'), audio, rate, subtype='FLOAT')
        rendered[label] = audio

    np.testing.assert_array_equal(rendered['identity'], rendered['first-defaults'])
    np.testing.assert_array_equal(rendered['identity'], rendered['first-dry'])
    np.testing.assert_allclose(
        rendered['first-blend'],
        0.625 * rendered['first-dry'] + 0.375 * rendered['first-wet'],
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    np.testing.assert_allclose(
        rendered['chained-defaults'],
        rendered['zero-drive'],
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    # Each stage has its own startup transient even with no input drive.
    assert np.max(np.abs(rendered['zero-drive'][:256])) > 5 * harness.FLOAT_ERROR
    assert np.max(np.abs(rendered['four-stages'] - rendered['first-wet'])) > 0.05
    np.testing.assert_allclose(
        rendered['first-wet'], rendered['chained-wet'], rtol=0, atol=harness.FLOAT_ERROR
    )
    np.testing.assert_allclose(
        rendered['chained-dry'],
        rendered['chained-wet'],
        rtol=0,
        atol=harness.FLOAT_ERROR,
    )
    assert np.max(np.abs(rendered['first-dry'] - rendered['chained-dry'])) > 0.05
    np.testing.assert_array_equal(
        rendered['chained-dry'], rendered['chained-routing-only']
    )


@pytest.mark.parametrize(
    ('stages', 'tolerance'),
    [(1, harness.FLOAT_ERROR), (2, 3e-6), (3, 4e-6), (4, 2e-5)],
)
def test_distortion_matches_pinned_processor_with_identical_stereo_input(
    stages: int,
    tolerance: float,
    reference_paths: tuple[Path, Path, Path, Path],
    request: pytest.FixtureRequest,
) -> None:
    probe = request.config.getoption('--sfizz-effect-probe')
    if not probe:
        pytest.skip('Identical-input distortion requires the pinned sfizz effect probe')
    source, _, _, output = reference_paths
    harness.verify_source(source)
    folder = output / f'distortion-identical-input-{stages}'
    folder.mkdir()
    rate = harness.RATE
    time = np.arange(240) / rate
    data = np.zeros((rate, 2), dtype=np.float32)
    data[256:496, 0] = 0.48 * 0.75 * np.sqrt(2) * np.sin(2 * np.pi * 937 * time)
    data[30720:30960, 1] = data[256:496, 0]
    signal = folder / 'source.f32'
    raw = folder / 'sfizz.f32'
    data.tofile(signal)
    subprocess.run(
        [
            probe,
            str(signal),
            str(raw),
            'type=disto',
            'disto_dry=100',
            'disto_depth=65.75',
            'disto_tone=92.5',
            f'disto_stages={stages}',
            'disto_wet=100',
        ],
        check=True,
        timeout=120,
    )
    expected = np.fromfile(raw, dtype=np.float32).reshape(-1, 2)
    graph = effects.serial_graph(
        audio_effects.AttachmentScope.master,
        audio_effects.GraphInput(
            name='main', channels=['left', 'right'], source=audio_effects.MainStream()
        ),
        [
            audio_effects.HysteresisDistortion(
                name='distortion', input_gain=1, depth=0.6575, tone=0.925, stages=stages
            )
        ],
        rate,
    )
    prepared = effects.prepare(graph, rate)
    soundfile.write(folder / 'source.wav', data, rate, subtype='FLOAT')
    soundfile.write(raw.with_suffix('.wav'), expected, rate, subtype='FLOAT')
    for backend in ('numpy', 'native'):
        actual = effects.OfflineEffects(prepared, backend).advance(
            {'main': data.astype(np.float64)}, [], 0, rate
        )
        soundfile.write(folder / f'enge-{backend}.wav', actual, rate, subtype='FLOAT')
        np.testing.assert_allclose(actual, expected, rtol=0, atol=tolerance)
