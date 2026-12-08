# Remaining filter-envelope work

The bounded implementation was approved on 2026-11-14. Its contract and
ownership are recorded in [the design](../doc/filter-envelope-design.md) and
[conversion documentation](../doc/conversion.md#filter-envelopes).

## Remaining work

Scope richer modifiers and nested/repeated stage
traversal separately. They remain diagnosed or rejected rather than
approximated by the bounded profile.

### Stage-entry controls on modulation envelopes

The portable stage-entry profile reads bounded, unipolar part controls for an
ordinary note-on voice's named envelope at each stage entrance, including the
first stage entered on release. It uses the same event ordering, duration
rounding, and zero-duration traversal as the voice amplitude envelope. Later
control values affect later stages. Playback advances the envelope once per
voice and frame. Each destination applies its depth to the shared output and
leaves the captured envelope state intact.
Release starts from the generator's own current level, and the voice's
amplitude envelope still determines when the voice ends.

uFor `32410cbc88e218ed2d58f0bd8ada94d15316c27a` validates the controls on named
voice envelopes in the sampler and preserves the existing profile bounds.
Python tests cover inline definitions and library resolution. The shared
fixture covers note-on eligibility and declared unipolar controls in Python
and Rust. Control values remain in the part declaration.

enge `05d154d122410af6c767a422ed1e9733269b48c4` runs the shared stage-entry
evaluator in both offline backends and native live. Regressions verify
distinct part controls on overlapping voices, one envelope shared by two
bindings, and snapshot replay across release. Native live resolves control
indices before playback and passes the callback allocation audit.

safaz imports and exports those controls under `portable_stage_entry`.
The shared filter and EQ fixture changes controls at entry and during the
stage, then releases during attack. It verifies the portable result through
release on all three playback paths. Pinned sfizz matches RMS windows
when the control changes precede the callback containing entry. The EQ
depth fixture crosses zero while its captured stage levels stay unipolar.
uFor `304063208c3128e416b80794178ca5e4272d3dd8` allows a signed source domain
for this scaling. Routes whose depth stays nonnegative keep a unipolar curve.
An envelope with stage controls that combines amplitude replacement and
named destinations retains a diagnostic.

Pinned sfizz's callback-start capture and `egN_dynamic` refresh retain their
separate host-timing requirements. In a dynamic stage sfizz refreshes values
every 16 frames while retaining elapsed stage time. An exact profile needs a
declared callback schedule. The pinned implementation restarts the 16-frame
grid at each render callback. Stage entry reads the callback-start control
even when entry follows a refresh in that callback. The source also
distinguishes a refreshed positive duration that has already elapsed from a
zero duration. The positive case advances from the last emitted level. The
zero case uses the refreshed target as the entry to the next stage.
Qualify both transitions on attack and release before defining their portable
counterparts.

## Additional work beyond the prompt

None.
