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

1. Scope live aftertouch modulation, additional LFO and CC destinations, and
   live modifiers. Player-specific gain smoothing and within-block
   controller step timing still need verified mappings.
2. Remaining articulation rules: richer controller-trigger combinations,
   repeated-note masking and release-tail termination. Specify portable rules
   before importing them.

Each feature needs precise defaults, bounds, inheritance, source-located
diagnostics and focused regressions. A portable concept must be useful outside
SFZ. Unsupported behavior must stay visible rather than be approximated.

## Qualification still open

See [reference qualification](reference-test.md). Native/authored agreement is
established for the tested profiles; full sfizz waveform equivalence and
repeatability are not. The parabolic filter-LFO profile matches the pinned
player's waveform equation. Its remaining rendered residual is tracked
alongside the existing triangle profile's different waveform. Exact pitch
traversal order and sfizz cosine-table rounding remain open beyond the
bounded moving envelope-depth comparisons.

## Designs that need a separate contract

Each row records the qualified behavior and the contract still required for
additional converter or playback support.

| Area | Ownership and acceptance boundary |
| --- | --- |
| Beat-synchronized controls | Pinned sfizz gives staggered notes a common host phase with positive `lfoN_beats` through a tempo change. With transport stopped, each voice advances its own `lfoN_freq` phase. Playback suspends that phase and the next stop resumes it. At a block-aligned seek, playing voices use the new host phase immediately. Stopped voices keep their fallback phase until playback resumes at the new position. `lfo_beat_response="portable_transport"` imports and exports fixed numbered pitch, volume, pan, stereo width, output position, cutoff, resonance and EQ periods on untimed deterministic waves 0 through 7. Both enge offline backends and the live sampler accept a predeclared `TempoMap`. The pitch, volume and pan fixture verifies play, stop, seeks, irregular partitions, and snapshot replay on all three. The pinned two-filter fixture matches static cutoff and resonance for held triangle and pulse. Both offline backends and native live match the moving filter equations for those waves. The held EQ fixture verifies frequency, gain and bandwidth for both waves. Moving EQ checks fixed-tempo portable playback against the equivalent pinned Hz oscillator, with pulse comparisons restricted to settled EQ windows. Native live matches the portable EQ render and replays its snapshot exactly. The separate `portable_grid` profile handles file-backed sample starts against a predeclared host grid. Unscheduled host changes, modulated periods, random and composite waves, additional destinations, and grid composition with start delays or controller-dependent windows remain open. |
| Buses, sends and effects | `output_response="stereo_pairs"` maps dry output numbers to configured stereo pairs and supports static pan, width and position within a pair. Pinned sfizz folds the tested pairs in a stereo client. The portable profile reports a missing pair at the authored opcode. Mono regions support live pan. Stereo regions support independent input balance, width and output position driven by CCs, numbered LFOs and fixed linear envelopes on the selected pair. Pinned fixtures verify the selected pair, and enge verifies the portable ramp and snapshot replay offline and in native live playback. Pinned identity and gain fixtures verify isolated pairs and independent direct and return gains offline and in native live playback. Two overlapping voices contribute their post-pan sends to one bus, where a dB gain stage scales the sum before both returns. `output_response="sfizz_static_buses"` imports and exports the Main chain and parallel FX1 through FX256 buses per stereo pair, with independent return gains. Each bus supports an ordered chain of static gain, width, two-pole filter, EQ, rectifier, LoFi, auto-pan, peak follower limiter, independent and callback-linked gate and compressor, hysteresis distortion, plate reverb, and sympathetic strings stages, verified in pinned sfizz, both enge offline engines, and native live. enge verifies shared state and tap-delay tails through offline and native live snapshots. Other SFZ processors, routing between buses, dynamic controls, and native live post-effect taps remain open. |
| Generated sources and waveguides | The fixed-phase profile covers sine and silence. Portable profiles add band-limited triangle, square and saw, stereo periodic unison, two-operator ring and FM, and seeded mono and stereo noise. Both enge offline backends and native live verify release and snapshot replay. Pinned sfizz verifies periodic unison detune and placement for three and five sines, with identical re-export renders. A stepped, smoothed detune CC shifts the whole stack alongside independent pitch CC. In pairs, depth CCs multiply the authored depth and detune CCs tune only the modulator. Pinned sine renders qualify moving plain and stepped, smoothed CCs on both modes. Other waveform families and waveguides remain open. |
| Vendor directives and opcodes | Quoted local includes resolve against the main SFZ directory. The `sfizz_inline` profile qualifies one-word definitions, directives after a space or tab following an opcode, and chained directives on one line. Definitions apply in token order through nested includes. A hash attached to an opcode value stays in the value. Include paths, sample values and compound opcode names use the shortest defined macro prefix. Additional vendor directives and opcodes still need compatibility coverage. |
| Player-dependent sample units | The `sfizz_stream` reverse profile reflects offsets and explicit loop coordinates, ignores embedded reverse loops, and matches pinned sfizz onsets and settled values across frame-zero loops at 24 and 48 kHz source rates. The `portable_onset` sample-window profile imports and exports `offset_ccN` and `end_ccN` for directional, unlooped note-on regions. Held CC changes apply only to later starts. An empty adjusted window applies its chokes without starting a voice. Directional indefinite continuous loops retain end-only CC depths and use the authored loop through release. Both enge offline backends and native live verify the retained loop through release. Captured bounds on directional loops preserve the complete authored loop. Transient sfizz empty-voice allocation and bounds that cut into the loop remain open. |

The fixed beat LFO profile supports linear amplitude on the signed
triangle, ramp, and saw waves and on unipolar pulses. Pinned sfizz renders
the re-exports identically through play, stop, and seeks. The ramp and saw
checks compare both slopes and locate wraps within two frames of the exact
phase. Both enge offline backends and native live verify amplitude alongside
pitch and volume on the same oscillator, including snapshot replay.
The portable parabolic beat LFO uses uFor's literal parabolic waveform
with the same stopped-rate transport clock. The pinned seek fixture
verifies both phases and renders the volume re-export identically.
Both offline backends and native live verify signed amplitude, pitch,
volume, pan, position, width, and both moving filters. The held and moving
EQ fixtures verify frequency, gain, and bandwidth. The moving EQ compares
RMS windows with the equivalent pinned Hz oscillator.

Pinned sfizz renders `*tri` and `*triangle` identically. At 440 Hz, the
triangle, square, and saw fixtures verify signed harmonics and fundamental
gain relative to sine. At 7040 Hz the engine suppresses the foldback of the
fifth harmonic. Freewheeling uses Hermite interpolation and mixes adjacent
tables. The live quality-1 fixture uses a single linearly interpolated table
and verifies the loss of the saw's fourth harmonic between 5190 and 5230 Hz.
Fixed sine phases from zero through one cycle round-trip. Pinned sfizz and
the portable render agree on the sine's half-turn phase convention at the
verified non-block-aligned onset. Pinned sfizz resolves negative
`oscillator_phase` with a fresh draw between `0.0001` and `0.9999` turns
from its shared generator. The sine retrigger fixture verifies that the
measured phase varies between notes and stays coherent during each note.
The portable generator profiles import negative phase for sine, triangle,
square and saw and export the canonical value `-1`. uFor resolves one
uniform phase per voice over a full cycle from the performance seed and
voice ID. Both enge offline engines and native live start from that phase.
The band-limited tests cover pitch changes, callback splits and snapshot replay.
Reproducing the pinned player's shared random sequence remains open.
The `portable_band_limited` profile imports and exports those three shapes
with fixed phase from zero through one cycle, ideal signed coefficients and a
pitch-dependent harmonic limit. Pinned 440 Hz renders verify the relative
phase of the fundamental and another harmonic at one-eighth and three-eighths
of a cycle, and confirm that one cycle wraps to zero. enge
blends between bounded tables as resolved pitch changes. Both offline
backends and native live agree on signed harmonic levels, note release and
snapshot replay. The live allocation audit also covers crossing Nyquist
and reentering the audible range. Exact sfizz table and gain matching and
waveguides remain open.

Pinned three-oscillator sine unison at `oscillator_detune=100` uses a
center-frequency component on the right, a component 100 cents below center
at half gain in both channels, and a component 100 cents above center on the
left. uFor represents that layout as a periodic oscillator stack with
explicit detune and per-channel gains. Both portable generated-source profiles
import and export the pinned placement and fixed detune for counts three
through nine on sine, triangle, square and saw. A stack shares one fixed or
seeded phase at note onset. Pinned three- and five-sine fixtures verify the
detuned frequencies, stereo gains and identical renders after SFZ re-export.
Both enge offline backends and native live match the sum of independent components across
partition boundaries, release and snapshot restore for all four waveforms.
The pinned detune CC fixture combines a curved, stepped, smoothed
`oscillator_detune_oncc1` with `pitch_oncc1`. Its settled frequencies
confirm that detune CC shifts the whole stack while preserving the component
intervals. On re-export the pinned render is identical. Both enge offline
backends and native live agree across the transition, and native live restores
the in-flight ramp. The sample-by-sample comparison after onset measures a
peak difference of `0.00114` across the ramp and settled output. The fixture
checks the peak against `0.0015`. Tighter phase equivalence remains open.

Pinned sine renders qualify three two-oscillator spellings. Mode zero with
count two multiplies the carrier and scaled modulator. With the default
modulation depth it produces silence. Modes one and two render identically
as frequency modulation. The carrier advances using the current modulator
sample and reverses phase advance when the instantaneous frequency becomes
negative. Both oscillators share the fixed onset phase. With mode two,
counts of three or more retain stereo position processing even though the
synthesis still uses two oscillators. Both portable generated-source profiles
import and export the static modes through uFor's `oscillator_pair`
source. Export uses mode two for both spellings of FM. Pinned re-exports
render identically for the qualified sine cases. Offline and live enge
rendering preserve both phases through release, callback splits and snapshot
replay. Through-zero tests cover sine and band-limited triangle.
The portable profiles import and export additive modulator detune and
multiplicative depth using the pitch and amplitude CC profiles. Pinned
held-CC fixtures verify that two depth factors multiply the authored
depth and a detune CC changes the modulator's frequency independently.
The sine fixtures move the three CCs on separate callbacks and match pinned
sfizz after onset within two PCM error units. They cover plain controls and
a curved, stepped and smoothed depth control paired with stepped and
smoothed detune.
The pinned re-exports render identically and native live replays a snapshot
through the moving depth. Portable tests verify independent 5 ms ramps,
signed depth multiplication, and both oscillator phases against the
sampled equations.

At 48 kHz, the pinned mono `*noise` fixture verifies uniform noise with a
standard deviation of `1/sqrt(3)` relative to the sine's peak. `*gnoise`
uses a bounded sum of four uniform values with standard deviation `0.25`.
The probe checks both distributions' fourth moments and lag-one
correlation. Pinned sfizz draws `*noise` from a shared generator in
callback order and initializes `*gnoise` from that shared generator.
The `portable_noise` profile imports and exports those levels as bounded
mono sources. uFor prepares a noise-v1 key for each voice. Both enge offline
backends and native live reproduce the two seeded distributions on overlapping
voices with different keys. Irregular callback partitions preserve the voice
sample clock, and native live snapshot replay is exact. Shared sfizz random
stream parity remains open. Pinned
`oscillator_multi=2` sends the same noise waveform to both centered outputs.
With `oscillator_multi=3`, the two outputs have independent draws at the
same RMS level as the centered mono case. `portable_noise` imports counts
three through nine as stereo and exports count three. uFor and enge use
alternating draw indices for the ordered left and right inputs. Both enge
offline backends and native live reproduce the samples through overlap,
release and snapshot replay. The 48 kHz reference fixtures match channel
RMS for both distributions with centered and panned stereo placement.
[Generated waveform reference](../reference_test/test_generated_waveforms_source.py)

Static FX1 `type=width` maps to a stereo channel matrix. The pinned
renderer verifies omitted width, both explicit endpoints, and interior
values. Explicit values use the player's percent normalization and
lookup quantization. Both enge offline backends and native live reproduce
the qualified matrix while preserving dry and return gains.
`width_oncc` remains diagnosed.

Static FX bus `type=filter` maps to the four two-pole filter responses
already used by the region profile. The stereo impulse fixtures cover
the default lowpass and resonance, a gain stage before the filter,
and independent dry and return gains. The re-exports render identically
in pinned sfizz. Both enge offline engines and native live match the
tested impulse responses, and native live replays a snapshot during
the filter decay. Pinned step responses qualify the 1 Hz minimum for
omitted and zero cutoff. An impulse verifies that resonance above 60 dB
uses the same response as a 60 dB declaration. Filter gain, other
responses, and filter controller opcodes remain diagnosed.
Static bus `type=eq` maps to the portable equalizer processor. The
fixtures cover the default peaking shape and bandwidth, peaking boosts
and cuts, a low-shelf boost and a high-shelf cut. The re-exports render
identically in pinned sfizz. Both enge offline engines and native live
match the tested stereo impulse responses, with exact native live
snapshot replay during decay. Step and impulse fixtures also qualify
the omitted-frequency minimum, the gain and bandwidth clamps, and
the 0.001 Q floor. Export writes canonical settings with the same
response. EQ controller opcodes remain diagnosed.
Main-bus stages process the dry sum per output pair before the
`directtomain` return gain. Numbered sends and returns remain parallel.
The pinned gain-chain fixture verifies the final Direct to Main setter
and independent Main and FX levels. The impulse fixture verifies a
Main filter with a parallel gain return, including native live snapshot
replay. A routing-only Main section also round-trips its dry gain.

Static `type=rectify` uses the portable two-times all-pass rectifier.
The resampler runs at zero depth. Half-wave settings export as the
equivalent full-wave blend. The processor includes the two-frame
pipeline delay of the pinned SIMD resampler. Scalar sfizz builds use
different pipeline timing. The pinned fixtures use positive and negative
impulses and cover zero, half-wave, full-wave, and a fractional Main
blend. They match both enge offline engines and native live, including
snapshot replay. Controller opcodes remain diagnosed.
Static `type=lofi` preserves `bitred` and `decim` independently. Bit reduction
uses the pinned fractional number of quantization steps. Decimation
uses the single-precision clock and takes a new sample when phase
exceeds one. Each active stage uses the all-pass downsampler
with the one-frame SIMD pipeline delay. Snapshots carry the clock,
held values, and filter state. Pinned fixtures at 48 kHz qualify bypass,
bit reduction, decimation, and the combined chain. Two bursts separated
by silence verify the continuously advancing clock and the all-pass
tails in both enge offline renderers and native live, including
snapshot replay. Controller and modulation opcodes remain open,
as does scalar sfizz pipeline timing.

Static `type=apan` maps to the stereo auto-pan processor. It uses a
shared free-running clock with a relative phase offset, independent
dry and wet gains, and eight deterministic waveforms. The processor
advances through silence and saves the clock in snapshots. The 48 kHz
reference fixtures cover omitted settings, held phase and all eight
moving waveforms on Main and numbered buses. Pinned sfizz renders the
re-exports identically. Both enge offline engines and native live match
the qualified renders and preserve phase across snapshots. Auto-pan
controller opcodes remain open.

Static `type=limiter` maps to the independent-channel peak follower,
with fixed attack and gain smoothing and a slower peak release. The
detector runs between the two-times all-pass resampling stages. The
48 kHz pinned SIMD fixtures use driven signals on Main and a numbered
bus and render identically after export. Both enge offline engines
and native live match the qualified responses. The enge regression
checks independent stereo gain, transient overshoot, resampler
draining, and snapshot replay. Scalar sfizz pipeline timing remains open.

Static unlinked `type=gate` maps to the independent oversampled gate.
The 48 kHz pinned SIMD fixtures confirm omitted settings and a
configured threshold, attack, hold, and release on FX and Main. Both
offline engines and native live match the rendered responses. enge
verifies each channel's hold independently and replays snapshots
during the hold. Scalar pipeline timing and controller opcodes remain open.

Static unlinked `type=comp` maps to the independent oversampled
compressor. Pinned 48 kHz SIMD fixtures verify omitted settings on an
FX bus and driven threshold, ratio, attack, and release on Main. Both
offline backends and native live match the qualified responses. enge
verifies independent gain and exact native live snapshot replay through
release. Detector controller opcodes and scalar resampler timing remain
open.

In the pinned source, linked `gate` and `comp`
use the right channel's second oversampled value throughout each
callback when constructing the detector signal. The stereo-link fixture
holds the left input constant and places a right-channel burst across a
128-frame callback boundary inside one 256-frame callback. At 48 kHz,
the linked gate opens the left channel in the shorter-block render and
the linked compressor attenuates it. The unlinked left responses agree
across both schedules. The isolated probe places a right-channel impulse
immediately before or at the boundary and confirms that the detector
holds the second oversample of the first frame through the callback.
The static bus profile imports and exports `gate_stlink=1` and
`comp_stlink=1` as `detector_link="callback_held_right"` on stereo inputs.
Pinned sfizz renders the re-export identically at both callback sizes.
Both enge offline engines match the entire isolated stereo stage at 48 kHz
within `2e-6` sample units with 256-frame callbacks. Both offline engines and
native live playback match the end-to-end plateau within `1.5e-4` sample
units with 128- and 256-frame callbacks. The native live fixture replays a
snapshot exactly at a callback boundary. Scalar sfizz resampler timing,
additional rates, and dynamic detector controls remain open.
[Pinned linked dynamics fixture](../reference_test/test_linked_bus_dynamics_source.py)

The static bus profile now covers all 13 effect types registered in the
pinned sfizz source. Further effect types need a reference player that
implements them. The pinned bus parser declares static `directtomain`,
`fxNtomain` and `fxNtomix` gains. Dynamic controls and routing beyond those
returns still need an explicit portable contract.

The pinned `type=strings` fixture at 48 kHz verifies the mono return
added equally to both dry channels. Opposed stereo inputs leave less than
1% of the return measured with in-phase inputs. Increasing
`strings_number` from one to two changes the response to a tone tuned
to the second string. The wet tail is still measurable after frame
14,000, over 0.19 seconds after the excitation ends. The static-bus
profile imports and exports counts from zero through 88 and a fixed
`strings_wet` percentage. Pinned 48 kHz renders verify omitted settings,
an empty bank, two strings on an FX bus, and a full bank on Main. Both
offline backends and native live match the qualified responses. enge
verifies native live snapshot replay and carries the resonator states
between the offline backends. Controller opcodes and qualification at
other sample rates and on other sfizz builds remain open.
[Pinned strings fixture](../reference_test/test_strings_effect_source.py)

Pinned `type=disto` changes the wet control's effective behavior with
stage position. At 48 kHz, the first Main stage with `disto_wet=0`
renders the dry input identically. After a unity gain stage, wet
percentages of zero and 100 both render the processed response. The
pinned implementation reuses its output buffer as input at later stages,
so both sides of the blend read the processed signal. The fixture also
verifies a 37.5% first-stage blend, the default first-stage identity, a
zero-drive startup transient on a later stage, and the difference
between one and four internal distortion stages. A routing-only declaration
also occupies the first stage. The static-bus profile imports the effective
blend and exports the eight-times oversampled cascade on Main and FX buses.
At 48 kHz, the end-to-end fixtures agree within 5e-6 on both offline backends
and native live. The identical-input probe agrees within 2e-5 for all four
stage counts. enge verifies snapshot replay while the distortion is active.
Controller opcodes and scalar sfizz resampler timing remain open.
[Pinned distortion fixture](../reference_test/test_distortion_effect_source.py)

The pinned `type=fverb` fixture at 48 kHz verifies silence with omitted
controls and with wet gain alone, the dry gain's per-sample rise from zero,
and distinct left and right wet returns from a left-only input. The large
hall and small room profiles produce different responses. Setting a
100 ms predelay moves the first detectable wet return more than 2,000
frames later. The identical-input probe confirms that two- and ten-second
predelays both cap at 65,536 frames. The settled one-second control
truncates to 47,999 frames, and the same long predelays match in enge.
The static-bus profile imports and exports all seven presets through
uFor's `PlateReverb`. At 48 kHz, the isolated responses of all seven
presets and the end-to-end Main and FX fixtures stay
within 2e-6 sample units of pinned sfizz. Both offline backends and
native live preserve the modulated delay network through snapshot
replay. Controller opcodes and qualification at other sample rates
remain open.
[Pinned Fverb fixture](../reference_test/test_fverb_effect_source.py)

The [SFZ v1 description](https://sfzformat.com/legacy/) assigns `sync_beats`
and `sync_offset` to sample onset against the host song position. The pinned
sfizz source has no handler for either opcode. The `portable_grid` profile
imports and exports exact decimal beats for file-backed note-on regions.
uFor verifies onset admission on the grid, tempo changes, stop and resume,
seek and note-off cancellation, and simultaneous authored events. An enge
fixture verifies the resolved frames on both offline backends and native
live, including native snapshot replay before a later seek. Grid composition
with ordinary delays, controller-dependent windows, or unscheduled host
updates requires a separate contract.

Pinned sfizz still dispatches a choke when controller-adjusted offset and end
produce an empty onset window. In both tested cases the incoming region was
silent and the victim began its fast release on the MIDI frame. A continuous
loop retained its authored bounds when the controller moved the effective end
before or into the loop. Moving the end before the initial offset also
produced identical sfizz audio through ordinary note release. Both enge
offline backends and native live verify uninterrupted loop traversal with
the smaller bound. Native live also verifies replay after release. All
three playback paths reproduce the
empty-window choke at the event tick. The portable policy leaves the
incoming region out of voice pools. Exact sfizz parity still needs tests for
temporary polyphony and release-layer eligibility.

The `portable_onset` profile also captures offset and end CCs on directional
sustain and finite loops when the full controller range leaves the loop
inside the window. It retains the wrap count and caps the tail at the
captured end after release or the last wrap. Reverse regions use
`sfizz_stream` to reflect bounds in playback order. Indefinite continuous
loops capture offset CCs when the onset stays at or before loop entry.
They retain the authored end throughout playback and release, even when
end CCs put the effective end before the captured offset. Pinned sfizz and all
three enge playback paths reproduce their respective fixed-bound renders
with the captured sustain and finite loops. Both offline backends and
native live replay from a snapshot between wraps.

The pinned crossed-end fixtures cover both directions with the captured
end before the onset offset, before the loop, and inside the loop.
Playback agrees with the unmodified region before loop exit. When a
block-aligned sustain release finds the cursor past the captured end,
sfizz jumps to the terminal sample and starts fast retirement. When
playback reaches the captured end after the last finite wrap, sfizz holds
the terminal sample at full gain for the remainder of that callback and
starts fast retirement on the next one.
uFor `89de05d` captures a separate physical terminal frame while keeping the
authored loop interval. After the traversal leaves the loop, the portable
Rust cursor starts the terminal hold when it reaches or passes the
terminal entry. safaz imports and exports these windows with
`portable_onset` and `portable_hold` on conventional amplitude envelopes.
Both enge offline backends and native live hold the captured sample and
start fast retirement at that output frame. A release at an exact sustain
wrap boundary cancels the wrap. The twelve reference cases
cover both directions and restore snapshots after the terminal hold starts.
Exact sfizz callback-dependent retirement remains open. The portable
profile requires a valid terminal sample inside the authored slice.

Alternating loops and whole-sample repetitions with moving bounds remain
open.

Pinned sfizz uses the final queued value of each `loop_start_onccN` or
`loop_end_onccN` controller for the entire render callback. The 128- and
256-frame fixtures verify that a late CC can change earlier playback in
that callback. An earlier value for the same controller has no effect
when a later value replaces it in the same callback. The changed loop
entry affects the pre-entry fade, and a shorter loop end wraps the
running cursor as soon as its index exceeds the new end. The changes
persist across later callbacks. Both directions are qualified.

Independent start and end CCs can cross. Pinned sfizz raises the inclusive
end to the resolved start, producing a one-frame loop. Reopening the
loop resumes from the held cursor. Pinned source computes each signed
depth contribution in playback-order frames, truncates toward zero
before adding it, and clamps the result to the authored end. The
legacy `loop_startccN` and
`loop_lengthccN` spellings produce the same audio as their modern
aliases.

uFor `dc67118` declares callback loop controls and resolves physical bounds
and fade geometry in Python and Rust. The Rust cursor installs those
bounds without resetting its position. Shared tests cover binary32
rounding, clamping, a one-frame loop, and reopening after snapshot
restore in both directions. enge `d2f8181` applies the final part controls
in both offline backends using a declared callback end and its complete
action batch. The render tests verify collapse and reopening, clipped
pre-entry fades, loops before the authored onset, carried values after a
callback without CC changes, and sample-exact replay after an
in-progress callback is restored. enge `cf562d3` applies the same
geometry in native live playback to held voices and notes that start within
the callback.
The allocation-audited fixtures verify per-part controls, values carried
through silent callbacks, and sample-exact replay from a callback boundary.
The `sfizz_callback` loop-point profile imports and exports these controls
for indefinite directional continuous note-on loops. The pinned forward
and reverse cases match canonical re-export and agree with all three enge
renderers while collapsed and through the first 32 frames after reopening.
Sixteen cases at 24 and 48 kHz source rates and 128- and 256-frame
callbacks also round-trip through pinned sfizz and compare all three
enge renderers through the moved fade and wrap, including fractional
source positions at the half rate.
The comparison aligns the source phase after sfizz's first held render
frame and measures gain in the dry interval before the CC. It allows
the pinned cosine-table interpolation error.
The `portable_callback` profile also imports and exports moving points
on finite and sustain loops. The forward and reverse fixtures verify that
the portable cursor honors the wrap budget when shortening a loop would
require multiple wraps in one frame, and disables sustain wrapping at
the release frame. Pinned sfizz can exceed the wrap budget at callback
entry and can disable sustain wrapping from the start of the callback
that contains the release. Canonical re-export matches the pinned renders.
Indefinite continuous loops now combine moving points with
`sample_window_response="portable_onset"`. Forward and reverse fixtures
move both loop points with the same CC that adjusts the onset offset.
The offset captures the value at note-on, and the loop geometry uses the
last value for the callback. A wrap can read before the captured offset,
including on the first frame if the moved loop ends before the onset.
Finite and sustain loops also combine moving points with a captured terminal
frame using `portable_hold`. The current loop can extend beyond the
terminal. On exit, the portable cursor holds that frame and starts fast
retirement. Pinned sfizz's finite case holds the frame at full gain
until the next callback. The forward and reverse fixtures compare both
responses after moving the loop and restoring the end CC.
Exact sfizz wrap-count and release timing, moving pitch ratios beyond the
tested steps, and combining moving points with a narrowed playback end
without a terminal hold remain open.
[Live loop-point reference](../reference_test/test_sample_cc_bounds_edges_source.py)

### Remaining playback and conversion contracts

- **Pre-entry loop fades.** Import and export map sfizz's default and explicit
  durations to uFor pre-entry fades for forward loops in the playback stream.
  Both enge offline backends and pinned sfizz match the raised-cosine blend
  and full loop period at integer source positions in forward and reverse
  fixtures at 24 and 48 kHz. The reference probe aligns source positions after
  the one frame held by sfizz at its first subsequent render block. enge covers
  fractional taps, finite-repeat exhaustion, release during a fade and snapshot
  restore. The half-rate fixtures verify that both enge offline backends and
  pinned sfizz use the next in-stream sample beyond the loop end for the
  outgoing tap and interpolate the incoming tap into the loop start. Both
  taps use the same fractional phase. The tested maximum difference after
  gain alignment is `1.746e-5` sample units, explained by the 128-knot sfizz
  cosine table and enge's analytic cosine. Finite-repeat block timing remains
  open. The pinned ADSR fixture
  shows that a note-off disables both the fade and wrapping from the start of
  its host render block. Amplitude starts releasing at the MIDI event frame.
  One tested mid-block event suppresses a wrap 31 frames before note-off.
  Exact emulation therefore needs a declared host block schedule. Both enge
  offline backends qualify the portable event-time policy across single-block
  and irregular render partitions. A note-off removes the incoming fade tap
  on the event frame. At the prospective wrap frame, release wins and starts
  the tail at the captured amplitude. After a wrap, release continues from
  the wrapped position.
- **Sample-end retirement.** Pinned sfizz switches to the final source
  frame and starts a fast amplitude release upon reaching the penultimate
  source frame. Forward and reverse fixtures cover both explicit `end` and
  physical EOF at 24 and 48 kHz. The same probe can suppress short notes
  started late in a render block. With `no_loop`, sfizz can move a same-block
  note-off to the hold or shorten a prior block's exponential release before
  the hold. The one-pole reference fixture places the release gain before
  filtering. uFor now has a terminal hold for single forward and reverse
  one-shots. The cursor preserves interpolation up to the terminal tick and
  records that tick for snapshot restore. safaz imports and exports this
  behavior with `sample_end_response="portable_hold"`. enge holds the terminal
  frame and applies the captured amplitude release in NumPy, native offline
  and native live playback. Forward and reverse reference fixtures cover
  both source rates, explicit end and physical EOF, and snapshot replay.
  The same profile holds the final frame on controller-only and mixed
  one-shots. Pinned 48 kHz fixtures cover both directions and the last
  pass of mixed whole-sample repetitions, including native live playback.
  Note-off ordering around the final hold in non-one-shot regions remains open.
- **Finite repetitions.** At 48 kHz with no transposition, positive `count`
  agrees with pinned sfizz on the number of whole-sample plays. Forward
  continuous loops starting at frame zero agree on the number of `loop_count`
  wraps, including zero, and then play the suffix. The default portable
  whole-sample repeat period differs. For the tested explicit bounds, sfizz advances
  by `end - offset - 1` source frames per repeat. `sfizz_repeat` maps that
  restart span for fixed bounds, honors `count` and `loop_mode` order, and
  keeps repeats through the ordinary release of a later `no_loop`.
  With `sfizz_changes`, a trailing `count` also selects one-shot playback
  on controller-enabled regions, including when `loop_mode` is omitted.
  Pinned sfizz and all three enge paths verify this with mixed note and
  controller starts and controller-only regions in both directions. Both
  enge offline backends and pinned sfizz qualify in-stream interpolation before
  the seam, fractional overshoot, and the separate final hold in both traversal
  directions. The comparison aligns the source clock after sfizz's held render
  frame. Advance beyond one whole-sample repeat span per tick and dynamic
  onset bounds remain outside the profile. With a nonzero continuous-loop
  start and a stride of one or two loop spans, pinned sfizz keeps rendering
  the loop through the first block even after reaching `loop_count=1`.
  The wrapped index does not decrease, so the within-block exit test misses
  the otherwise counted wraps. Both enge offline backends enforce the cap
  on each sample advance and enter the suffix on the next eligible frame.
  Exact sfizz timing needs a host block schedule. Fractional advance and
  release around other finite loop wraps still need qualification.
- **Filter envelopes and expressive controls.** Specify whether each modifier is
  sampled at voice start or evaluated while a voice sounds. uFor and the
  consumer must agree on parameter targets, interpolation, release capture
  and snapshot state. Channel pressure binds to a part control and supports
  note and profiled release selection. Polyphonic pressure uses the latest
  value for the triggering part and key, with the same release profiles.
  The `portable_step` filter pressure profile matches held sfizz channel
  and polyphonic pressure on both cutoffs. The keyed modulation follows
  its part and key through onset, release, and snapshot restore.
  Plain `pitch_oncc129`, `volume_oncc129`, `amplitude_oncc129`, and
  `pan_oncc129` use the shared channel pressure binding and their portable
  ramp profiles. Held pressure matches pinned sfizz. The amplitude and pan
  fixtures cover staggered starts and pressure changes while both notes
  sound. Pinned sfizz ignores
  the direct `pitch_chanaft`, `volume_chanaft`, `pitch_polyaft`, and
  `volume_polyaft` spellings. Its generic CC130 route shares the first
  requesting voice's key pressure across the render block, including
  voices playing other keys. The
  [pinned callback fixture](../reference_test/test_direct_pressure_source.py)
  verifies that equal normalized steps share the source across different
  depths. Each source reads the selected key's final queued pressure for the
  callback, maps the curve, quantizes, then smooths. The releasing voice keeps
  supplying its key through the terminal fade. The explicit direct
  key-pressure step profile uses pressure from the matching part and key at
  the event frame for pitch, volume, amplitude, and pan. It supports
  controller curves, stepped mappings on the MIDI pressure grid, and linear
  input smoothing. Both
  offline backends and native live verify keyed behavior through release,
  and snapshot replay covers an in-progress ramp. uFor defines callback
  key-pressure groups. The pinned fixture shows that a new note reusing an
  earlier render slot takes over the group at the callback boundary, even
  when it starts later in that callback. Both enge offline backends and
  native live verify that pre-onset handover in reusable slot order and
  replay snapshots across it. `direct_key_pressure_response="sfizz_callback"`
  imports and exports pitch, volume, amplitude, and pan. Pinned sfizz
  renders the re-exported two-key volume fixture identically. Its surviving
  voice matches all three enge renderers through release handover and slot
  reuse. The released voice retains the portable amplitude envelope's
  one-frame release offset. A moving source ramp also verifies pitch,
  amplitude, and pan together across all three backends. Built-in curve
  overrides receive free custom indices on export without merging distinct
  pressure sources. Pinned re-exports match for the tested overrides.
  Voice stealing and curve overrides that alter implicit MIDI pan or gain
  remain open.
  Held sfizz probes verify additive rate and volume depth from MIDI CCs for
  legacy amplitude LFOs and numbered volume LFOs. Numbered rate and depth
  CC130 now use the shared callback source when the SFZ callback key
  pressure profile is selected. Numbered depth controls apply per
  destination and preserve other oscillator routes.
  Additional controller destinations need verified endpoints, defaults
  and inheritance.
  The deterministic legacy LFO waveforms
  and seeded random sample-and-hold have explicit profiles. Numbered LFOs
  now support fixed deterministic pitch, volume, and two-filter cutoff and
  resonance modulation, including shared sources and independent phase and timing.
  Plain numbered and legacy `freq_onccK` rates import and export under
  `lfo_rate_response="portable_step"` for a single deterministic wave with
  fixed zero delay and fade. Pinned sfizz reference audio verifies additive
  held CC rate, including a legacy oscillator with omitted base frequency.
  Numbered and legacy volume MIDI fixtures verify event-timed rate changes,
  zero-rate phase hold and resume, and snapshot restore across block
  partitions in both enge offline backends. Legacy oscillators accept
  zero or omitted base rates when a supported control can advance phase.
  Legacy channel and key pressure add to frequency alongside plain CCs.
  Both offline enge backends match pinned sfizz on held legacy amplifier
  rate and depth, including isolation from pressure on another key. CC curves,
  smoothing, and player-specific interpolation need explicit mappings.
  Plain legacy amplitude, pitch and first-filter depth CCs and pressure have
  an event-step profile for a zero-centered wave, including zero base depth
  and negative-only intervals. Both offline backends verify amplitude rate
  and depth controls through a phase hold and snapshot restore. Held pitch
  and cutoff controls match equivalent static tuning and cutoff in pinned
  sfizz and both enge offline backends. The same profile supports independent
  plain CC depths for numbered pitch and volume on one centered deterministic
  oscillator. Both offline enge backends match the pinned held endpoints,
  including signed crossings and omitted depth, and native live qualification
  covers snapshots and zero callback allocations. Numbered depth on both
  cutoff targets now shares the oscillator without
  changing its pitch or volume contribution. The cutoff CC step fixture
  verifies held levels against pinned sfizz and snapshot restore offline
  and in native live playback. Numbered pan depth uses the same independent
  route controls for mono pan and identity-width stereo balance. Both offline
  backends match the held pinned sfizz values, step on the event frame, and
  preserve the volume contribution from the same oscillator. Native live
  matches the offline render and replays its snapshot exactly.
  Pinned sfizz multiplies the numbered amplitude base by each held depth CC
  factor before applying the signed waveform. An omitted base stays silent
  at maximum CC. The signed triangle reference verifies one and two CC
  factors through attack and release. The portable step profile imports and
  exports those independent factors on an untimed wave 0 triangle. Both
  offline backends and native live verify an event-timed depth change,
  release, and native snapshot replay. Plain numbered resonance depth CCs
  now import and export for both filters within the verified Q bounds.
  The cascaded fixture matches pinned sfizz's held output within twice
  the standard PCM error allowance. It verifies independent depth on
  the shared oscillator and snapshot replay. Plain numbered EQ depth CCs
  now import and export for frequency, gain, and bandwidth. The shared
  oscillator fixture verifies held values against pinned sfizz, including
  a fractional bandwidth depth, resumed playback, and native live audio.
  Plain CC129 and CC130 now round-trip on numbered rates and depths and
  on flexible-envelope depths. Pinned held pitch and cutoff match static
  references in a single voice. Both enge offline backends verify pressure
  changes that hold and resume numbered LFO phase, including isolation from
  an update on another key. Portable depth playback also matches the held
  references in native live. Callback-timed envelope CC129 now interpolates
  raw pressure with optional steps and smoothing, including through release.
  A nonzero curve value can initialize the smoother, which advances before
  the first note even through silent callbacks. The verified startup curves
  round-trip and match pinned sfizz in both offline backends and native live.
  Flexible-envelope depth CC130 uses the shared callback source when both
  callback profiles are selected. The volume fixtures verify shared voice
  selection between direct volume and envelope depth, with built-in and
  custom curves, step, smoothing, and exact sfizz audio after re-export.
  Both enge offline paths and native live match these fixtures.
  Numbered LFO fixtures verify two overlapping keys, a held and resumed
  zero-base oscillator, and simultaneous volume depth modulation with the
  same curve, normalized step, and smoothing. The re-export renders
  identically in pinned sfizz, and both enge offline paths and native live
  match. Separate moving fixtures qualify shared CC130 pitch, signed
  amplitude, mono pan, stereo balance, output position, and stereo width for
  numbered LFOs and flexible envelopes. Pressure on a second held key leaves
  the render unchanged until the first requesting key sends pressure. Static
  wave and held-envelope fixtures qualify cutoff and resonance on both filters
  and EQ frequency, gain, and bandwidth in the first band. The filter and EQ
  comparisons align the source phase after sfizz's one held frame and use
  settled windows. Canonical re-export matches the pinned player, both enge
  offline backends and native live agree, and all three replay snapshots across
  the change. The moving flexible amplitude envelope differs by up to
  `4.52e-5` sample units in this fixture. Moving filter and EQ coefficient
  transients and additional EQ bands lack equivalent pressure fixtures.
  An authored zero
  callback amount can still select the shared CC130 key. The pinned
  zero-amount fixture verifies direct volume, numbered LFO rate and volume
  depth, and flexible-envelope volume depth. All three enge playback paths
  match the fixture and replay the key change after restoring a snapshot.
  Numbered LFO CC129 uses raw pressure with optional
  stepping and smoothing under the callback rate and depth profiles. The
  custom startup-curve fixture verifies the smoother's initial value and two
  updates within one callback. The re-export renders identically in pinned
  sfizz, and enge's two offline backends and native live agree within the
  fixture's floating-point error bound.
  The ordinary numbered LFO CC fixture verifies the authored curve, a
  nonzero `set_ccK` value, two updates within one callback, and exact
  sfizz audio after re-export. Both enge offline paths and native live
  also replay from a callback boundary with the same phase and smoother
  state. Legacy LFOs now use callback timing for ordinary MIDI CCs and
  named channel pressure. The amplifier fixtures cover a curved, stepped
  and smoothed CC and raw channel pressure on a negative depth.
  Pinned named `amplfo_freqpolyaft` and `amplfo_depthpolyaft` fixtures
  verify independent linear pressure tracks for two keys at 128- and
  256-frame callbacks. Pressure on an unplayed key leaves both tracks
  unchanged. A joining voice reads the same key's carried pressure and
  subsequent updates. In its first partial callback, the oscillator
  integrates the rate buffer from callback offset zero while the depth
  uses the actual output-frame offset. Subsequent callbacks use the
  regular block phase for both. uFor `01f6fb7` represents this with a
  trigger-scoped raw callback binding to the instrument's key pressure
  control. enge `1ed50ef` renders separate key tracks in both offline
  backends and verifies silent-callback carry, partial-callback rate
  alignment, and sample-exact replay from an in-progress callback.
  enge `21dd431` adds the same behavior in native live playback, with
  allocation auditing and callback-boundary snapshot replay. The callback
  rate and depth profiles import and export these named opcodes on ordinary
  attack regions. The amplifier fixtures verify two independent keys and
  joining voices against pinned sfizz on all three playback paths. The pitch
  and first-filter fixtures verify signed depth and rate on held notes,
  comparing filter playback to the portable filter equations. Canonical
  re-exports match pinned sfizz. The existing numbered CC130 controller
  source selects one key per part and curve.
  Legacy depth can cross zero by scaling the destination route independently of
  the oscillator. The moving pitch and named channel volume fixtures
  match pinned sfizz within tolerance. The smoothed ordinary CC fixture
  matches the pinned arm64 render across the callback where a rounded
  binary32 ramp endpoint retargets the smoother. The cutoff fixture
  checks signed callback depth against
  the portable filter equations and re-exports sample for sample in
  pinned sfizz. Full moving-filter waveform parity remains open.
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
  An untimed triangle, parabolic, ramp, or saw can apply signed linear
  amplitude. Pinned sfizz verifies the fixed-frequency parabolic equation
  at a nonzero phase, including held depth CCs through release. Both enge
  offline backends and native live reproduce the signed waveform and
  independent depth factors. Native live replays the release from a
  snapshot. safaz round-trips the wave, phase, depth, and controller
  amounts. Timed triangle and parabolic waves, a scaled two-wave
  composite, and a timed step table match pinned sfizz through delay,
  fade, and release. safaz round-trips those deterministic sources and
  all three enge paths verify signed playback. Native live replays from a
  snapshot during release. A held depth CC matches the pinned composite
  equation. The portable step profile round-trips that control and all
  three enge paths verify changes during fade and release. A native
  snapshot taken before the release-time change replays it exactly.
  Pinned wave 12 uses bipolar amplitude. `portable_seeded` round-trips
  signed gain from a single sample-and-hold or a composite, with the
  portable draw stream shared by amplitude and volume. Both offline
  backends and native live agree during release, including a depth CC
  change and replay from a native snapshot. Pinned sfizz qualifies moving
  depth under `sfizz_callback` for one signed wave and a delayed, faded
  two-wave composite at 256- and 257-frame callbacks. The fixtures cover
  multiple CC events within a block, two independent depth factors,
  smoothing, steps, and changes during release. The first 8,192 re-exported
  frames render identically in pinned sfizz. Both offline backends and
  native live agree with the reference within `6 / 32768` sample units for
  the first 20 callbacks and replay from a release snapshot.
  Live pan CCs, numbered pan LFOs and fixed linear pan envelopes use per-frame
  mono pan or stereo balance in enge. Pinned sfizz qualification covers held
  CC values with a moving LFO and linear pan envelope release.
  A pinned sfizz fixture confirms saturation after summing two held pan
  controllers at both endpoints for mono and stereo sources. The portable
  sfizz pan law also saturates the combined position. Output position CCs
  round-trip under the same portable ramp profile. Custom and stepped curves match pinned
  held levels, including on an auxiliary pair. Both offline backends and
  native live verify the portable ramp and replay during the ramp. Numbered
  LFOs and flexible envelopes can drive the same output position, including
  independent depth CCs and simultaneous direct position CCs. The fixtures
  cover moving LFOs, envelope release, and shared generators with other
  destinations. Beat-synchronized position also follows the verified
  transport and stopped-rate rules. uFor revision
  `2b8261794a8ffaab98d5e64f48c16141d0fcac12` defines independent input balance,
  width and output position, with a shared channel-matrix contract and
  canonical pair validation in Python and Rust.
  enge revision `aea83469afd81c73dd645f6727badbd630628674` applies all three
  stages per frame on the selected pair. Both offline backends and native
  live verify the result and snapshot replay with callback allocation auditing.
  safaz imports and exports the three independent stages with static bases,
  direct CCs, numbered LFOs, and linear envelopes on a stereo pair. Each stage
  applies its own depth and saturation. A pinned sfizz fixture checks the
  combined stages before and after a CC change with a moving width LFO.
  Both offline backends and native live match the portable ramp and replay
  mid-ramp. Additional pinned cases verify independent numbered LFO and
  envelope width depths against static width. The portable width beat cases
  cover triangle and pulse through stop, seek, resume, and snapshot restore.
  Exact within-block CC interpolation in sfizz, unscheduled host transport
  changes, modulated beat periods, and live filter gain remain open.
  Smoothed and stepped bend have a portable wheel-position profile with
  per-part state and snapshot coverage. Stepped held levels match pinned
  sfizz. Matching its block-interpolated step timing and cents smoothing
  remains open.
  Live pitch, volume, and signed amplitude CCs support predefined curves,
  sparse custom tables, and portable per-part smoothing. Volume uses dB
  interpolation and amplitude uses linear gain. CC steps are verified at held
  MIDI values and use portable interpolation during a ramp. Pinned sfizz
  verifies polarity for plain, reversed and bipolar amplitude CCs, and
  leaves steps inactive at negative depth. Both offline backends and
  native live verify the signed waveform through a bipolar ramp, release
  and snapshot replay. Direct signed amplitude also round-trips ordinary
  MIDI controls under `amplitude_cc_response="sfizz_callback"`. Pinned
  256- and 257-frame renders cover negative depth, a stepped reverse curve,
  and a smoothed bipolar curve, with control changes during release and
  snapshot replay in all three enge renderers. The first 8,192 frames of
  the re-export match pinned sfizz exactly. All of the first 20 enge
  callbacks match within `6 / 32768` sample units, including the 96-frame
  retarget after the rounded bipolar ramp.
  `volume_cc_response="sfizz_callback"` maps the same callback trajectory
  into dB. The pinned 256- and 257-frame fixtures combine two volume CCs
  with signed amplitude. They cover reversed curves, smoothing, steps,
  negative depth, release-time changes, and snapshot replay in all three
  enge renderers. The first 8,192 re-exported frames agree within three
  binary32 relative epsilon units. The first 20 enge callbacks match
  pinned sfizz within `6 / 32768` sample units. Callback retargeting is
  qualified against the pinned arm64 build. With
  `pitch_cc_response="sfizz_callback"`, the 256- and 257-frame fixtures
  verify the combined cents contributions of two controllers, including
  negative depth, a smoothed stepped reverse curve, and changes during
  release. The first 8,192 re-exported frames agree within three binary32
  relative epsilon units. The first 20 enge callbacks match the pinned
  rising sample ramp within `6 / 32768` sample units. Both offline
  backends and native live replay the release snapshot exactly.
  `pan_cc_response="sfizz_callback"` applies the trajectory to mono pan,
  stereo balance, width, and output position. Pinned 256- and 257-frame
  fixtures qualify each stage and the combined stereo matrix on the
  primary and auxiliary pairs. They cover fractional steps, reversed and
  bipolar curves, smoothing, and release-time changes. enge preserves the
  rounded smoother target while bounding the signal passed to the stage.
  The first 20 callbacks agree within `12 / 32768` sample units in both
  offline backends and native live, with exact snapshot replay and a
  silent main pair for the auxiliary fixture. Direct cutoff and resonance
  for both filters round-trip under `filter_cc_response="sfizz_callback"`.
  EQ frequency, gain, and bandwidth round-trip under
  `eq_cc_response="sfizz_callback"`. The 256- and 257-frame fixtures show
  modulation before an in-block MIDI event, changes during release, and
  exact snapshot replay on both offline backends and native live.
  The settled windows match pinned sfizz within 0.3% relative tolerance
  plus `6 / 32768` sample units. The first 18 compared callbacks agree
  within 0.0032 RMS sample units, including transitions. Exact waveforms
  through the reference player's 16-frame coefficient holds and
  qualification on other sfizz builds remain open.
  Live CCs also modulate both cutoffs and resonances through the filter
  bounds shared with tracking, envelopes, and LFOs. The reference fixtures
  check held filter values against pinned sfizz and verify portable ramp
  restore across both enge offline backends. Fixed linear flexible envelopes
  now share those same filter targets with pitch, volume, nonnegative
  amplitude, and EQ. Fixed linear amplitude-envelope replacement is
  qualified for note, pedal, and choke release, including release before
  sustain. Fixed sampled stages use the same targets. A shaped cutoff and
  resonance fixture verifies settled pinned values and the portable filter
  response through release and snapshot replay with both offline backends
  and native live playback.
  Fixed linear and sampled `egN_amplitude` modulate signed gain even with
  bipolar levels and negative depth together. The pinned fixture and
  enge's offline and native live renders preserve that factor through
  release of the independent amplitude envelope. Signed `egN_ampeg`
  replacement remains open.
  The pinned flexible-envelope depth fixture verifies that
  `egN_volume_onccK` adds to the authored dB depth and
  `egN_amplitude_onccK` multiplies the authored linear depth. Zero is
  the default for both bases. An amplitude envelope with an omitted
  base stays silent at maximum CC. CC changes affect sounding sustain
  and release stages. uFor accepts bounded depth controls on voice
  envelopes. enge scales the envelope signal before destination mapping
  and evaluates depth through release. Both offline backends and native
  live verify additive and multiplicative control changes during release.
  Native live snapshot replay is sample-exact. safaz round-trips plain
  7-bit destination-depth CCs for fixed envelopes through a shared MIDI
  binding. The route domain preserves negative values when CC depth
  inverts a unipolar envelope. The portable profile applies depth changes
  at the event frame. The volume and amplitude fixtures qualify the
  depth equations through sustain and release against pinned sfizz and
  verify the portable timing in both enge offline backends and native live.
  Built-in and authored curves, positive depth quantization, and portable
  input ramps also round-trip. Export preserves stepped mappings as
  explicit curves. The pinned volume fixture verifies settled curved and
  stepped CC depths in sustain and release. Both offline backends and
  native live reproduce the portable ramp before applying the depth map.
  Native live restores a snapshot taken during the release ramp exactly.
  At a held envelope level, pitch and volume match separate static
  references for four independent CC combinations. Mono pan and stereo
  balance match pinned settled audio after an in-note CC change. Held
  changes on both cutoffs, both resonances, and EQ frequency, gain, and
  bandwidth match the pinned renderer and static processing oracles.
  Both offline backends and native live reproduce the qualified audio.
  Native replay across the pan, filter, and EQ changes is sample-exact.
  Moving linear envelopes with live depth on both cutoffs, both resonances,
  and EQ frequency, gain, and bandwidth round-trip. Pinned sfizz and both
  enge offline engines agree in RMS windows on both sides of CC changes
  during attack and release, with a 256-frame guard on each side of the
  change. Both offline backends and native live verify snapshot replay.
  Pinned amplitude renders qualify destination-depth timing with curved CCs,
  stepped and continuous interpolation, and smoothing during sustain and
  release. They also show that a joining voice inherits the running smoother
  for a matching controller configuration, including after a silent callback.
  For the callback profile, prepare one controller trajectory per part,
  controller, curve, normalized step, and smoothing duration. Apply the
  signed destination depth through the route after the trajectory has been
  sampled. Step normalization divides by positive authored depth, and a
  negative depth uses continuous interpolation. Advance each trajectory
  through callbacks without voices and retain its state across snapshots.
  uFor represents that trajectory in its callback control binding. Both
  enge offline backends and native live render continuous and stepped
  trajectories and replay an in-flight smoother sample for sample. Native
  live preallocates its trajectory storage and advances it during silent
  callbacks. SFZ import and export preserve the controller curve, normalized
  step, and smoothing under the callback profile. All three enge renderers
  match the [pinned amplitude depth trajectories](../reference_test/findings.md#flexible-envelope-destination-depth-timing)
  through sustain and release. Moving pitch, mono pan, and stereo balance
  also round-trip under this profile. The attack and release fixtures
  compare fractional source position to within one frame and stereo angle
  to within two mono or three stereo cosine-table intervals. All three
  enge renderers replay the release callback sample for sample.
  Pinned sfizz captures controller-derived stage duration and level from
  the callback start, including for stages entered later in that callback.
  `egN_dynamic` refreshes values every 16 frames while retaining elapsed
  stage time. Release captures the last emitted level. Pinned attack and
  release renders verify that shortening an already elapsed stage to a
  positive duration carries forward the last emitted level and shortening
  it to zero applies the refreshed target before the next stage. With
  `flex_envelope_response="portable_stage_entry"`, ordinary note-on voice
  amplitude and named modulation envelopes capture bounded additive duration and level
  inputs at the exact stage boundary. Both offline backends and native live
  verify same-frame CC capture, later changes during the stage and sustain,
  and release changes. Native live snapshot replay is sample-exact across
  block partitions. A shared filter and EQ generator with independent live
  depth follows the portable captured values through release during attack.
  The pinned comparison qualifies RMS windows when the controller arrives
  before the callback containing entry. Exact pinned capture and refresh
  need a host block schedule. `portable_dynamic` imports and exports
  `egN_dynamic=1` for bounded stage controls, with a voice-relative
  16-frame refresh grid through sustain and release. `sfizz_callback`
  uses the pinned callback rules for both fixed and dynamic stage controls
  in both offline backends and native live. See
  [the remaining envelope work](filter-envelope.md).
- **Articulation history and retirement.** The pinned repeated-note fixture
  verifies that `note_polyphony=1` counts matching voices by group and key.
  With default masking or `note_selfmask=on`, a louder voice survives a
  quieter repeat even when the count exceeds the limit. A later repeat that
  can mask the quiet voice retires it. With `note_selfmask=off`, the oldest
  matching voice and its sibling layer in another group retire together.
  With a limit of two and both voices eligible, masking retires the quieter
  voice and the disabled mode retires the older voice. A different key in the
  same group continues through both modes. uFor now provides per-key
  note-on pools with age or velocity-ranked selection and sibling-layer
  release. safaz imports and exports uniform groups with one pooled region
  per onset under `portable_release`. Both enge backends match pinned
  sfizz's surviving layers after retirement tails for the five fixtures.
  Equal-velocity notes qualify for masking. Both enge offline backends
  retire the oldest eligible voice when velocities tie. Pinned sfizz with
  masking enabled can retire the newer voice after an unrelated voice ends
  and changes its active-list order. Disabling masking retires the oldest in
  both tested list orders. Player-specific tail shapes, retirement after a
  pooled voice exhausts, simultaneous pooled layers, and interaction with
  group limits and chokes still need qualification.
  The latest-key velocity profile
  reproduces pinned sfizz's physical-release layer selection for overlapping
  notes within one part.
  At pedal-up after the released note's attack naturally ends, pinned sfizz
  emits the tail only if a surviving attack matches the release region's
  key and velocity ranges. safaz's `sfizz_callback` profile imports and
  exports that requirement for omitted `rt_dead` and `rt_dead=off`.
  Both enge offline backends and native live reproduce the result with
  compatible attacks and attacks outside either range. In the pinned probe, a
  64-frame schedule finishes the attack's terminal fade before the release
  dispatch. A 2,048-frame schedule admits the same release because the
  callback receives the event before it renders and retires the attack.
  Both schedules are already silent on the attack channel at the release
  frame. The result holds for immediate note-off and sustain pedal-up.
  The enge paths reproduce the dispatch and replay it from a saved callback
  boundary. uFor checks existing allocations and note-ons admitted earlier
  in the callback, including attacks in retirement, before applying chokes
  and voice limits. Pinned sfizz dispatches an eligible immediate release's
  group choke and skips the choke if sustain delays the start to pedal-up.
  The callback profile preserves that rule with captured timed chokes.
  Both offline backends and native live reproduce the release and the
  surviving or choked voice. A mid-note octave CC accelerates the source
  traversal and suppresses a release that sounds with the CC held at zero.
  Pinned sfizz and all three enge paths agree on both admission outcomes.
  The choke fixture verifies that a note-triggered group choke can
  start both `trigger=release` and `trigger=release_key` for the choked
  attack's key and velocity. An equivalent controller-triggered choke
  starts neither. In both cases the later physical note-off still starts
  `release_key`. The `release` layer stays silent then because the choked
  attack has retired. With sustain held and `rt_dead=on`, the logical
  release starts at pedal-up and also sounds at the later physical
  note-off. The callback profile round-trips these cases and reproduces
  them in both offline backends and native live, including checkpoint replay
  at pedal-up. Sostenuto capture gives the same split between immediate
  `release_key` and delayed `release`. Releasing sostenuto while sustain
  is down transfers the captured release to sustain. A second fixture
  chains two groups through logical release layers. Both layers start on
  the choking frame, and the cycle ends after one retirement per attack.
  Pinned sfizz and all three enge paths match the audible tail, including
  checkpoint replay at the choke. A note choke during an ordinary release
  shortens the still-allocated attack and dispatches another release layer.
  A controller choke shortens the same fade and leaves release-layer
  dispatch unchanged. An attack that reaches EOF before the choke is
  skipped. Both offline backends and native live reproduce those outcomes,
  including replay from a checkpoint after the original note-off.
  `polyphony_overflow="oldest_release"` imports and exports uniform
  release-only groups with effective `off_mode=normal` and no chokes.
  Pinned sfizz and all three enge paths qualify a one-voice pool of
  `release` or `release_key` layers. The outgoing layer plays its envelope
  release after the incoming layer acquires the pool slot. The next
  replacement can retire the new member while the first tail fades.
  The logical-release fixture also verifies admission at sustain-up.
  Competing choke order, mixed attack and release pools, sibling retirement,
  and player-specific victim selection in larger groups remain open.
  The pinned `rt_dead` fixture uses a release-only region and a matching
  note with no attack sample. Explicit `off` stays silent. Explicit `on`
  plays at note-off, or at pedal-up if sustain holds the release. The
  pinned player still checks the release region's note conditions. safaz
  imports and exports `rt_dead=on` with `sfizz_note_off`. uFor captures
  these release candidates even when the note starts no attack. Both enge
  offline backends and native live reproduce the release, and native live
  replays it from a snapshot. The callback profile also accepts
  `rt_dead=on` to bypass its attack check on individual release regions.
  [Surviving attack reference](../reference_test/test_logical_release_survivor_source.py)
  Pinned sfizz's sostenuto uses CC66 with a default threshold of MIDI value
  1. Its attack voice stays held after note-off if it started before the
  pedal press, and a voice started with the pedal already down releases
  normally at note-off. With `sustain_sw=off`, the tested attack also
  releases normally despite the sostenuto press.
  Release regions capture pressed keys at pedal-down. The `rt_dead=on`
  fixture plays a captured tail at pedal-up even if the key is still down,
  and that key can play another tail at its later physical note-off. The
  capture includes keys whose velocity falls below the release region's
  `lovel`. Keys pressed after the pedal went down still release normally.
  Releasing sostenuto while sustain is down transfers the captured releases
  to sustain. Releasing sustain first leaves the sostenuto capture in place.
  `sostenuto_response="sfizz_default"` imports and exports the implicit
  CC66 configuration with `sfizz_callback`. uFor keeps the attack latch and
  the release-region capture separate and preserves both in checkpoints,
  including the transfer to sustain. Both offline backends and native live
  verify the default control behavior. The same profile round-trips
  shared controller assignments and thresholds for both pedals. The
  custom fixture verifies CC65 and CC67, ignored CC64 and CC66
  presses, and the sustain handoff on either side of the authored
  threshold. Fractional thresholds export as the lowest 7-bit value
  that activates the pinned player. Disabled pedals and differing region
  settings remain diagnosed. The surviving-attack fixture qualifies the
  key and velocity check at sostenuto-up and again after transfer to
  sustain. A release-only fixture verifies that a same-key retrigger
  preserves the captured velocity at pedal-up and uses the later
  velocity at physical note-off. Both offline backends and native live
  reproduce those releases. In the repeated-key attack fixture, a single
  note-off releases the newer, uncaptured attack. The older attack on the
  same key stays latched until sostenuto-up. The callback profile applies
  note-off to all attack voices on the key and checks each voice's pedal
  latch. Both offline backends and native live reproduce the repeated
  attacks with neither pedal, sustain, and sostenuto, under both MIDI
  trigger-pairing policies. The interactions with voice pools still need
  qualification.
  The logical release profile stores selection per trigger at physical
  note-off. Shared uFor tests cover
  overlapping same-key release history, and the pinned reference covers
  pedal delays with distinct keys.
  Repeated notes and release tails need deterministic ordering with pedal
  changes, choke and voice-limit events.
  `controller_trigger_response="sfizz_changes"` imports and exports several
  7-bit trigger ranges on one note-independent one-shot. Either controller
  can start the region. Omitted endpoints use the MIDI minimum or maximum,
  and `start_loccN`/`start_hiccN` are equivalent to the `on_` spellings.
  The pinned fixtures use 128- and 256-frame callbacks and verify overlap
  with a held note, unchanged CC suppression, and gating against the updated
  values. Canonical re-exports render identically in pinned sfizz. Both enge
  offline backends and native live start voices on the same frames, and
  native live replays the overlapping tails from its snapshot. uFor retains the
  previous value per part and control across selection checkpoint restore.
  The same profile imports and exports mixed one-shot attacks. Both starts
  observe the current CC gate. Notes retain their own pitch and velocity.
  CC starts use the region's pitch center and unity velocity gain. Mapped
  notes and in-range CC messages advance one region-local sequence per part.
  Unchanged in-range messages advance it without starting a voice. uFor
  restores that position from checkpoints. The pinned fixtures cover mixed
  and controller-only sequences, identical sfizz re-exports, and matching
  start frames and relative levels in both enge offline engines and native
  live playback. Extended CC 129 binds MIDI channel pressure. It can share
  the region sequence with ordinary CCs. The pinned fixture verifies range
  boundaries, repeated pressure, and identical re-export audio. Extended
  CC 128 binds the nonnegative portion of the MIDI pitch wheel with pitch
  bending disabled. The pinned fixture and three playback paths agree on
  the two range boundaries and repeated values. Combining it with
  `pitch_bend_response="sfizz_symmetric"` preserves an explicit unsmoothed
  bend range. The pinned ramp fixture and all three playback paths qualify
  initial pitch and continued bending after the wheel leaves the trigger range.
  The `portable_ramp` profile also imports and exports steps and
  smoothing on wheel-started voices. Pinned fixtures match the discrete
  held pitch levels and the raw trigger frame. enge verifies its portable
  linear bend while pinned sfizz smooths the resolved cents.
  An ordinary CC start can use an independent bend route. The pinned
  fixture verifies the held bend at onset and subsequent wheel movement.
  Extended CC 130 uses the
  polyphonic pressure binding. The fixture shares the sequence with notes
  and CCs, filters pressure by key and value, and qualifies identical
  repeated pressure values as start events. Mixed regions also round-trip
  custom note velocity curves and partial velocity tracking, including
  curves whose full-velocity gain differs from unity. Controller starts
  retain unity gain in the pinned and portable renders. Sticky and held
  switches can gate a controller-enabled region in a shared consumed switch
  range. Combined conditions use a single region latch. Unassigned keys
  preserve the sticky state, including in ranges with held-switch edges
  at keys without a sticky assignment. Pinned fixtures
  cover the default latch state, switching away, press and release transitions,
  and a held switch gating both a note and a CC start. Held-down assignments
  take precedence when a key doubles as a held-up switch. A previous-note gate
  also round-trips for controller starts. The pinned fixture verifies that
  an unmatched note-on updates the gate and a later note replaces it.
  Sticky intervals use inclusive `sw_lolast` and `sw_hilast` bounds.
  Pinned fixtures cover either endpoint alone, precedence over `sw_last`,
  and selection of note and controller starts. A latch can follow all the
  sticky keys in an interval and still honor a held edge on the same key.
  Pinned fixtures cover the default inside an interval, an unassigned
  keyswitch, and held edge precedence for note and controller starts.
  The `sfizz_changes` profile also uses this latch on note-only attack
  regions. A pinned fixture checks that a held edge can enable a note
  while the selected articulation is outside the sticky interval.
  The `sfizz_endpoints` CC crossfade profile now also covers controller-enabled
  slots. The pinned fixture and enge verify that an already playing
  controller voice reaches the same held gain as a later start.
  Explicit `no_loop` regions now support mixed starts. Note-off releases the
  note-started voice while the controller-started voice plays to sample end.
  The `sfizz_changes` profile also preserves fixed `delay` on controller-only
  one-shots and mixed regions that admit note-off before onset. Pinned
  fixtures verify that an early note-off cancels only the pending note
  voice. The controller voice still starts at its delayed frame.
  Mixed regions with `loop_continuous` and `loop_sustain` also release only
  the note voice. The controller voice continues wrapping until it exhausts
  any `loop_count` and plays out the source tail. Pinned fixtures cover
  forward and reflected reverse traversal under `sfizz_stream`, including
  a finite reverse sustain loop at 48 kHz and unity pitch.
  The `sfizz_repeat` profile also preserves whole-sample repetitions on
  mixed regions with a later `no_loop`. The two directional fixtures
  verify that the controller voice still finishes its second pass after
  the note voice releases.
  The `portable_seeded` variation profile imports and exports random
  gates on controller-enabled regions. The pinned fixture and enge
  share a draw across regions and count only CCs that pass the gate in
  the region sequence. Each player supplies its own draw values.
  Mixed regions support key and velocity crossfade bounds outside their
  note mappings. Pinned fixtures verify key defaults, incoming velocity
  defaults, incoming steps, degenerate outgoing unity, reversed outgoing key
  bounds, and the implicit and explicit maximum outgoing velocity bounds.
  Note starts use the selected linear or square-root curve. Controller starts
  retain unity onset gain.
  Pinned sfizz updates
  note-derived CCs 131 through 137, 140, and 141 without dispatching
  controller starts from MIDI note events. Controls above 130 report a
  located diagnostic. Triggering them from explicit host automation
  needs an input contract. Controller loops whose direction differs from
  sample traversal remain open.
  Physical and pedal-delayed logical releases now capture combined sticky
  and held switches in a single latch at physical note-off. The pinned
  fixtures qualify a held key enabling the release while an articulation
  outside the sticky key or interval is selected. Choke-generated release
  edges with combined switches still need qualification.
  Timed chokes use the existing exponential release when the choke and
  note-release times match. The explicit portable fade covers other
  positive durations with a linear gain ramp. uFor now defines a retirement
  action that overrides the captured amplitude release and releases sample
  traversal. `timed_choke_response="portable_captured"` imports and exports
  fast and independently timed conventional releases. Pinned sfizz fixtures
  confirm attack-level capture, the minimum for positive durations, the zero
  duration tail and declaration precedence. The frozen enge build supports
  both offline backends, with the captured level on the choking frame.
  Pinned sfizz applies the first decrement on that frame. Qualify additional
  combinations of pending starts, pedals, and existing release tails against
  the reference player.
- **CC crossfade compatibility.** The `sfizz_endpoints` profile verifies held
  gain and square-root power fades, omitted bounds, incoming steps, and
  degenerate outgoing unity against pinned sfizz. Its portable 5 ms
  input ramp interpolates the 7-bit gains and survives snapshot restore.
  Continuous analytic square-root curves between MIDI values and sfizz's
  block interpolation and 16-frame gain smoothing remain open.
- **Equalizer.** `flex_envelope_response="portable_sampled"` imports and exports
  fixed sampled curves through the flexible-envelope destinations. The pinned
  amplitude fixture verifies linear interpolation across 128 samples of both
  power-curve directions. Release begins from the last emitted attack level.
  Moving EQ with those curves matches pinned RMS windows for release before
  sustain and from the held stage. Both offline backends retain state after
  restore. EQ envelope depth CCs round-trip with the fixed-stage profiles.
  Held envelope levels with changing EQ depth CCs match pinned renders.
  Moving linear EQ envelopes with live depth are qualified around CC changes
  during attack and release. Shaped EQ with live depth before sustain has a
  remaining transient residual. A 1024-frame RMS window near the first CC
  change differed by 4.7% after excluding frames within 256 of the event.
  Shaped EQ with live depth remains open. Pinned sfizz
  advances its single-precision stage position before lookup, so exact
  render timing needs its own policy. Fixed linear EQ
  envelopes already capture the current level at voice release. enge
  resolves live frequency, gain, and width per sample. Fixed
  numbered LFO depths can share a source with other destinations. Held
  CC and fixed-phase LFO values agree with the pinned player, and enge
  preserves filter delays during ramp snapshot restore. Pinned sfizz
  within-block coefficient smoothing remains a separate compatibility question.

## Additional work beyond the prompt

None.
