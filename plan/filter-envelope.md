# Remaining filter-envelope work

The bounded implementation was approved on 2026-11-14. Its contract and
ownership are recorded in [the design](../doc/filter-envelope-design.md) and
[conversion documentation](../doc/conversion.md#filter-envelopes).

## Remaining work

Scope richer modifiers and nested/repeated stage
traversal separately. They remain diagnosed or rejected rather than
approximated by the bounded profile.

### Stage-entry controls on modulation envelopes

Extend the existing portable stage-entry profile to an ordinary note-on
voice's named envelope. Read the bounded, unipolar part controls at each
stage entrance, including the first stage entered on release. Use the same
event ordering, duration rounding, and zero-duration stage traversal as the
voice amplitude envelope. Later control values affect later stages. Advance
the envelope once per voice and frame. Apply each destination's depth to the
shared output, so depth controls do not change the stored envelope level.
Release starts from the generator's own current level, and the voice's
amplitude envelope still determines when the voice ends.

uFor `32410cbc88e218ed2d58f0bd8ada94d15316c27a` validates the controls on named
voice envelopes in the sampler and preserves the existing profile bounds.
Python tests cover inline definitions and library resolution. The shared
fixture covers note-on eligibility and declared unipolar controls in Python
and Rust. Control values remain in the part declaration.

enge `b86803a11470baa6c44f6ecab6110e1199ca7c7a` runs the shared stage-entry
evaluator in both offline sampler backends. Its regression fixture verifies
distinct part controls on overlapping voices, one envelope shared by two
bindings, and snapshot replay across a release. Native live preparation
diagnoses controlled named envelopes.

1. enge should add native live playback. Prepare part control indices outside
   the callback and reuse the per-frame stage-entry evaluator. Store captured
   stages and pending releases with the voice's generator state. Verify
   snapshot replay and allocation auditing on the same overlapping-voice
   fixture.
2. safaz should import and export the same stage controls under
   `portable_stage_entry` for named destinations. Test a filter and an EQ
   destination sharing an envelope, with a CC at stage entry, a CC during
   that stage, and release during attack. Verify both offline backends and
   native live playback, including the callback allocation audit.

Pinned sfizz's callback-start capture and `egN_dynamic` refresh retain their
separate host-timing requirements. In a dynamic stage sfizz refreshes values
every 16 frames while retaining elapsed stage time. An exact profile needs a
declared callback schedule and a separate state transition for a refreshed
duration that has already elapsed.

## Additional work beyond the prompt

None.
