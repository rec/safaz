# Remaining reference qualification

The runner, fixtures, independent oracles, artifacts and three-platform workflow
are implemented. Their contract and historical rollout are in
[reference testing](reference-testing.md); detailed evidence is in
[findings](../reference_test/findings.md) and the
[reference suite README](../reference_test/README.md).

## Remaining work

1. Investigate retained signed waveform and block-repeatability failures.
   Native/authored agreement and matching failure counts do not establish
   sfizz equivalence or identify which implementation is responsible.
   For the first-filter LFO fixture, the source traversal and dynamic-filter
   differences are isolated over the first 8,192 source frames. Full-horizon
   and other fixture comparisons still need qualification.
   The pinned fixed-stage flexible-envelope probe also intermittently returned
   near-zero release gain at note-off, where the fixture expects about 0.75
   normalized gain. The identical test passed on a focused rerun. This probe
   renders the authored SFZ directly, so the discrepancy remains open as
   a pinned-render repeatability issue. The stage-control fixtures now preload
   the whole sample using the pinned player's RAM hint, removing dependence
   on background sample loading during the unpaced probe.
2. Wait for the user's human review before reporting the packaged intermittent
   sfizz cutoff upstream. The reproducer is committed under
   `reference_test/reproducers/sfizz-preload-cutoff/`.
3. Extend qualification with subsequently approved features. Preserve sfizz and
   numerical limits unless the user explicitly changes that contract.

## Additional work beyond the prompt

None.

## Maintainer checks

Use `uv sync --frozen --no-editable`, then `uv run --frozen --no-editable pytest`
for serial unit tests. See [worker measurements](test-performance.md)
for parallel verification. Regenerate the support table with
`uv run --no-editable python doc/generate-support.py`.

### Historical 0.3.0rc1 qualification

The [candidate guide](../doc/prerelease.md) lists the profiles covered.

The original candidate used uFor `7d485b2f6c435e6996510a93031fe57c2e9499ab`, enge
`12af5f6596c94929c521e5190762134983391936`, and the repository's pinned
sfizz sources at `f5c6e29f23b8057867c08e88f5f6ac6738baa30b`.
These results apply to the original pins. Current dependencies can differ.

The [reference setup guide](../reference_test/README.md) defines the renderer
and MIDI probe paths. Use a fresh reference output directory for each run.

```text
uv sync --frozen --group reference --no-editable
uv build --wheel --out-dir dist
uv pip install --reinstall --no-deps dist/safaz-0.3.0rc1-py3-none-any.whl
.venv/bin/pytest -q -n 0 test
.venv/bin/pytest -q -n 2 --dist loadfile --require-reference --sfizz-source SFIZZ_SOURCE --sfizz-build SFIZZ_BUILD --sfizz-render SFIZZ_EXECUTABLE --sfizz-pressure-probe MIDI_PROBE --sfizz-envelope-probe ENVELOPE_PROBE --reference-output RESULTS reference_test/test_controller_trigger_source.py reference_test/test_release_key_reference.py reference_test/test_logical_release_survivor_source.py reference_test/test_sustain_loop_release_source.py reference_test/test_direct_amplitude_pan_pressure.py reference_test/test_flex_pitch_pan_depth.py
```

The unit suite includes unknown and unsupported opcodes with source locations
from the main document and included files. Reference qualification uses the
installed wheel and runs at most two workers, with the unit and reference
suites run sequentially.

## Candidate results

On arm64 macOS 14.5 with Python 3.13.12, the installed wheel passed all
1,072 unit tests and all 157 selected pinned-sfizz reference tests. The
reference run took 65 seconds with two workers. Ruff, formatting, type
checking, pyupgrade, and the lockfile check passed. The candidate results
cover this local environment.
