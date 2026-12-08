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
even when entry follows a refresh in that callback. Pinned renders verify
two shortening cases during both attack and release. A refreshed positive
duration that has already elapsed advances from the last emitted level.
A refreshed duration of zero applies the refreshed target before the next
stage begins. A note-off on the refresh frame skips the attack or sustain
transition and takes the last emitted level into release. The pinned probe
verifies note-off one frame before, on, and one frame after a refresh that
shortens attack to zero.

### Portable dynamic controls

The portable dynamic profile uses the bounded stage-control model for
ordinary note-on voice amplitude and named envelopes. It applies the same
control bounds and duration rounding as stage entry. It reads part controls
at each stage entrance and every 16 rendered frames from voice onset,
continuing that grid through release. It sees same-frame CC events at
stage entry and refresh. The cadence is independent of host render partitions.

On the note-off frame, skip the remaining held stages and start the release
from the last emitted level, or from the initial level if the envelope has
emitted no frames. Capture the release stage controls on that frame. During
ordinary refresh, keep the current stage's entry level and elapsed frames.
Recompute its duration and target together. A positive duration shortened
to or below elapsed time on a timed stage carries the last emitted level
into the next stage. A zero duration applies the refreshed target
immediately. A completed sustain stage keeps counting elapsed frames and
holds the current target until release. If a refresh extends sustain beyond
elapsed time, evaluate it from its original entry using the revised
duration. Use the existing portable envelope convention of evaluating a
positive stage at zero progress on its entry frame.

uFor `1a5879c` declares the mode and enveLFO `8bc3e9b` implements it in
Python and Rust. enge `f9a2214` renders amplitude and named envelopes in
both offline backends and native live. The evaluator preserves refresh
phase, stage entry, sampled duration and target, and the previous level
across snapshots. safaz imports and exports those envelopes under
`portable_dynamic`. The SFZ render fixture verifies that an off-grid stage
entry keeps the voice refresh grid, a held sustain target follows CC changes,
and release timing stays stable across snapshot restore. The full enge
allocation-audited run passed 3,844 tests with 29 skipped. Exact pinned sfizz
playback still requires a callback schedule and uses sfizz's first-sample
interpolation convention.

### Exact pinned callback timing

The pinned MIDI probe verifies fixed capture and dynamic refresh at block
sizes 256 and 257. With the same note and CC frames, a stage entered after
a CC change still captures the prior value if the CC follows the start
of the same callback.
Moving the callback start between the CC and the stage entry exposes the
new value. In the dynamic case, the first refresh after callback start
moves from frame 1552 to 1558 when the block size changes.

The pinned MIDI lookup retains each control's final value from the previous
callback at offset zero. An event at offset zero replaces that value.
At each refresh offset, sfizz reads the first event at or after the offset
in the current callback, or the final event in that callback if there is
no such event. Events at the same offset keep the last submitted value.
A render with two CC changes in one callback confirms that both can affect
the envelope before their authored frames. A delayed onset fixture also
confirms that refresh can update the first stage before it emits a sample.

An exact profile must use the declared callback boundaries and the full
set of ordered CC events in each callback, including those after the
current sample. Preserve the active callback's inputs, the 16-frame refresh
position, and the stage's binary32 elapsed time and last emitted level
when replaying from a snapshot inside that callback. Offline processing
and snapshot boundaries must preserve the declared callbacks.
enveLFO `0de3dc5` and `6919277` provide the Rust and Python
evaluators and callback CC lookup. Their tests cover both callback sizes,
last-value fallback, same-offset replacement, snapshot replay with the same
callback inputs, and release on a refresh boundary. uFor `2661995` declares
the mode as `stage_control_timing = "callback"`, for fixed and dynamic
stage controls. enge `20f9024` passes callback boundaries, queued actions,
and MIDI controller numbers to amplitude and named modulation envelopes in
both offline backends. Tests restore a snapshot taken before a queued CC
inside 256- and 257-frame callbacks and reproduce the unsplit output.
safaz imports and exports those envelopes under `sfizz_callback`. enge
`a80d161` reads each native live callback's queued CC actions while leaving
other action timing intact. Both offline backends and native live match the
pinned renderer for fixed and dynamic capture, linear and sampled shapes,
amplitude replacement, and named envelope modulation at both callback
sizes. The named comparisons use neutral renders to isolate the envelope
through release. Offline snapshots replay inside callbacks. Native live
snapshots replay at callback boundaries. Both preserve the same samples.

## Additional work beyond the prompt

None.
