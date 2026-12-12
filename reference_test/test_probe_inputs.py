"""Check diagnostic input boundaries against the built sfizz clients."""

import subprocess
from pathlib import Path

import harness
import pytest


@pytest.mark.parametrize(
    ('event', 'status'), [('', 0), ('100 n 60 90', 0), ('100 n 60', 1), ('100 B 1', 1)]
)
def test_midi_probe_requires_complete_events(
    reference_paths: tuple[Path, Path, Path, Path],
    pytestconfig: pytest.Config,
    tmp_path: Path,
    event: str,
    status: int,
) -> None:
    probe = harness.require_probe(pytestconfig, 'pressure')
    instrument = tmp_path / 'test.sfz'
    instrument.write_text('<region> sample=*silence')
    events = tmp_path / 'events.txt'
    events.write_text(event)
    result = subprocess.run(
        [probe, instrument, events, tmp_path / 'output.f32'], timeout=10
    )
    assert result.returncode == status


@pytest.mark.parametrize('arguments', [[], ['lfo']])
@pytest.mark.parametrize(
    'header',
    ['48000 256 2147483647 0 0', '48000 2147483647 1 0 0', '48000 256 1 256 256'],
)
def test_probe_rejects_invalid_sizes_before_reading_samples(
    reference_paths: tuple[Path, Path, Path, Path],
    pytestconfig: pytest.Config,
    tmp_path: Path,
    arguments: list[str],
    header: str,
) -> None:
    probe = harness.require_probe(pytestconfig, 'envelope')
    source = tmp_path / 'request.txt'
    source.write_text(header + ' 0' * 10)
    result = subprocess.run(
        [probe, *arguments, source, tmp_path / 'trace.txt'],
        timeout=10,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert 'invalid' in result.stderr
