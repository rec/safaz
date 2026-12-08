# Remaining reference qualification

The runner, fixtures, independent oracles, artifacts and three-platform workflow
are implemented. Their contract and historical rollout are in
[reference testing](../doc/reference-testing.md); detailed evidence is in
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
