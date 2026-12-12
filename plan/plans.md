# Remaining safaz work

## Conversion priorities

1. Extend live aftertouch, CC and LFO modulation. Define defaults, bounds,
   inheritance and timing for each destination. Cover filter gain, pressure
   on additional EQ bands, voice stealing and curve overrides that change
   implicit MIDI gain or pan.
2. Define how controller triggers, repeated notes and release tails interact.
   Specify the order of pedal changes, chokes and voice limits. Cover tied
   velocities, exhausted voices, simultaneous layers, sibling retirement,
   mixed attack and release pools, pending starts and combined keyswitches.
3. Define richer filter-envelope modifiers, nested and repeated stages,
   signed amplitude-envelope replacement and simultaneous use of a
   controlled envelope for amplitude replacement and other destinations.

For each extension, test import, export and reimport. Preserve source locations
and native paths for unsupported cases. Match pinned sfizz where verified.
Give portable differences an explicit profile. Keep shared playback rules
in uFor and enge.

## Contracts to settle before adding support

- **Sample traversal.** Define moving bounds that cut into loops, alternating
  loops and whole-sample repetitions with moving bounds, controller loops
  opposite to traversal, and narrowed ends without a terminal hold. Check
  empty windows against voice limits and release eligibility.
- **Transport.** Cover unscheduled tempo changes, modulated beat periods,
  random and composite waves, additional destinations and grid starts with
  delays or controller-adjusted windows.
- **Routing and effects.** Specify routing between buses, dynamic sends,
  returns and processor controls, and live post-effect taps. Require a
  reference player for processors absent from pinned sfizz.
- **Generated sources.** Specify additional waveforms, waveguides and the
  shared random sequence. Check phase and noise stream agreement.
- **Host and vendor input.** Define explicit automation for note-derived
  controls above 130. Verify additional vendor directives and opcodes
  against a player that supports them.

## Reference qualification

Use the [reference fixtures](../reference_test/README.md) and
[recorded discrepancies](../reference_test/findings.md). Check both offline
backends, native live playback and snapshot replay where applicable.

- Isolate signed waveform differences and block repeatability failures.
  Recheck intermittent envelope release gain, full-length filter LFO renders,
  pitch traversal order and cosine-table rounding.
- Test finite repeats, fractional and multi-span advances, changing pitch,
  fades, release and terminal retirement across callback boundaries.
  Compare note-off before, on and after a wrap or hold.
- Measure within-block CC interpolation, stepped bend, cents and gain
  smoothing, continuous crossfades and pressure transients. Resolve the
  shaped EQ envelope residual with live depth before sustain. Check moving
  filter and EQ coefficient timing.
- Compare scalar effect timing, linked dynamics, strings and reverb at
  additional sample rates and on other sfizz builds.
- Hold the [sfizz preload report](../reference_test/reproducers/sfizz-preload-cutoff/)
  for Tom's review before submitting it upstream.

## Additional work beyond the prompt

None.
