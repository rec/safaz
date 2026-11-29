# Remaining SFZ work

Implemented behavior is recorded in [import status](../doc/import-status.md),
the [conversion contract](../doc/conversion.md) and the generated
[opcode support catalog](../doc/sfz-support.md). This plan lists unfinished work
only. A standard opcode classification is not a claim of complete support.

## Current qualification

The bounded filter-envelope implementation was approved on 2026-11-14 and now
spans uFor, enveLFO, enge and safaz. See [the design](../doc/filter-envelope-design.md),
[remaining envelope work](filter-envelope.md) and the reference findings.

## Remaining feature priorities

1. Scope richer filter-envelope modifiers.
2. Richer expressive controls: aftertouch, custom
   controller curves, numbered SFZ 2 LFOs, and
   continuous CC modulation
   beyond the live layer crossfade profile. CC crossfade power, omitted or
   degenerate endpoints, and player-specific gain smoothing need their own
   verified mapping.
3. Remaining articulation rules: release-region controller/keyswitch history,
   richer controller-trigger combinations, repeated-note masking and release-tail
   termination. Specify portable rules before importing them.
4. EQ shelves and note- or controller-driven EQ modulation. The static
   peaking profile now has a verified digital bandwidth mapping.

Each feature needs precise defaults, bounds, inheritance, source-located
diagnostics and focused regressions. A portable concept must be useful outside
SFZ. Unsupported behavior must stay visible rather than be approximated.

## Qualification still open

See [reference qualification](reference-test.md). Native/authored agreement is
established for the tested profiles; full sfizz waveform equivalence and
repeatability are not. The parabolic filter-LFO profile matches the pinned
player's waveform equation. Its remaining rendered residual is tracked
alongside the existing triangle profile's different waveform.

## Designs that need a separate contract

These features remain diagnostic with the pinned dependencies. Each design
lists the contract needed before a converter or compatibility profile can
claim support.

| Area | Ownership and acceptance boundary |
| --- | --- |
| Beat-synchronized controls | uFor and consumers need a sampler transport contract that identifies the beat clock available to a voice. Define phase origin, behavior across tempo changes, and whether retriggers reset phase. Verify the same event sequence across block partitions and snapshot restore. safaz supplies opcode defaults and reports absent transport configuration. |
| Buses, sends and effects | Map SFZ output numbers and named buses to explicit audio destinations. Define where dry and wet signals branch relative to voice gain, filtering and pan. The sample score and consumer must agree on per-voice versus shared effect state and tail lifetime. Verify multi-output routing, dry/wet gain and tails independently before mapping particular effects. |
| Generated sources and waveguides | uFor needs a source model for generated voices with pitch, channel and lifetime semantics independently of a file asset. Consumers must implement generation and preserve oscillator or waveguide state on restore. safaz maps each supported source family and diagnoses waveform or physical-model options without a matching source. |
| Vendor directives and opcodes | Quoted local includes now resolve against the main SFZ directory. Other vendor directives and opcodes still need named compatibility profiles with tests for conflicts with standard spellings. |
| Player-dependent sample units | Establish the player, version, units and rounding for each affected opcode. Test endpoint inclusivity, reverse and loop behavior, source versus output rates, and embedded loop metadata. Use a profile when conventions differ. |

### Remaining playback and conversion contracts

- **Filter envelopes and expressive controls.** Specify whether each modifier is
  sampled at voice start or evaluated while a voice sounds. uFor and the
  consumer must agree on parameter targets, interpolation, release capture
  and snapshot state. The pinned enge MIDI adapter ignores channel and
  polyphonic key pressure. Aftertouch needs an input contract that maps their
  distinct scopes. Controller curves need verified endpoints, defaults and
  precedence across inherited sections. The deterministic legacy LFO waveforms
  and seeded random sample-and-hold have explicit profiles. Numbered LFOs
  now support fixed deterministic pitch, volume, and two-filter cutoff and
  resonance modulation, including shared sources and independent phase and timing.
  Up to eight deterministic subwaves combine with per-wave frequency ratios,
  output scales and offsets before the shared delay and fade. A pinned sfizz
  fixture checks a static sum above unity against both enge backends. A second
  fixture compares moving saw, triangle and parabolic subwaves on the pitch
  and volume paths, including unequal rates, delay and fade. Unit tests cover
  export/import. Numbered step tables replace subwave 1 and retain the order of
  inherited edits and resizes. They compose with later subwaves and use the
  same phase, delay and fade. A pinned sfizz fixture checks step transitions
  and cycle wraps on the pitch path alongside moving triangle and parabolic subwaves.
  Numbered sample-and-hold uses `portable_seeded` with independent subwave
  streams. The numbered volume fixture verifies delay, phased half-cycle
  draws, fade, and snapshot restore across both offline backends and native
  live playback. Numbered linear amplitude modulation combines with dB-based
  volume modulation for nonnegative gain, including explicit zero depth.
  Bipolar amplitude modulation needs a portable signed sample-gain contract.
  Dynamic pan, width, position, filter gain and EQ need playback targets.
  Beat clocks and live modifiers remain open.
  Smoothed and stepped bend have a portable wheel-position profile with
  per-part state and snapshot coverage. Stepped held levels match pinned
  sfizz. Matching its block-interpolated step timing and cents smoothing
  remains open.
  Live pitch CCs now support seven predefined curves, sparse custom tables,
  and portable per-part smoothing. Pitch CC steps and custom curve use by
  additional controller destinations remain open.
  The shared CC crossfade
  runtime does not specify those rules for other modulation targets.
- **Articulation history and retirement.** Release-region conditions need
  per-trigger records of the note-on conditions and an explicit choice of
  when to read any live controls. Repeated notes and release tails need
  deterministic ordering with pedal changes, choke and voice-limit events.
  The new Rust release planner ports the existing key and sustain decisions.
  Release-region history and controller-trigger combinations still need a
  portable contract with overlapping notes and identical-velocity triggers.
- **CC crossfade compatibility.** The pinned reference fixtures verify square-root
  power gains, omitted endpoints, the incoming step, and unity for a degenerate
  outgoing range. Pinned sfizz defaults incoming bounds to zero and outgoing
  bounds to 127. Its gain denominator subtracts one MIDI step from the stored
  range, and explicit upper bounds at or below 126 first receive the fill-gap
  adjustment. For example, an explicit upper bound of 127 reaches full incoming
  gain at CC 126. Add portable square-root fades and control steps across uFor
  and enge, then use an explicit conversion profile for these steady-state
  semantics. sfizz interpolates event gains within each render block and smooths
  their product in 16-frame groups. Keep the existing portable 5 ms input ramp
  explicit and qualify its block and snapshot invariance separately.
- **Equalizer.** Static peaking EQ has defined resonance, gain and processing
  order. Shelves still need portable response types. Modulated EQ needs
  target preparation and a verified time-varying coefficient and state
  contract.

## Additional work beyond the prompt

None.
