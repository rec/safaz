# Remaining filter-envelope work

The bounded implementation was approved on 2026-11-14. Its contract and
ownership are recorded in [the design](../doc/filter-envelope-design.md) and
[conversion documentation](../doc/conversion.md#filter-envelopes).

## Remaining work

Scope richer modifiers and nested/repeated stage
traversal separately. They remain diagnosed or rejected rather than
approximated by the bounded profile.

Portable stage-entry controls on modulation envelopes require changes in
uFor and enge. uFor currently validates stage controls only on the sampler
amplitude envelope. enge uses a separate stage-entry state for that path.
Modulation generators need per-voice stage-entry state and access to the
same part controls before their signals are mapped to destinations. The
contract must preserve independent EG and voice release timing, a shared
generator across destinations, and sample-exact replay after snapshot
restore. Pinned sfizz's callback-start capture and dynamic refresh retain
their separate host-timing requirements.

## Additional work beyond the prompt

None.
