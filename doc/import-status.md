# Implemented SFZ import

This summarizes completed implementation. Remaining work is in
[the SFZ plan](../plan/sfz.md); detailed per-opcode classifications are in
[the support catalog](sfz-support.md). Implementation does not imply exact
waveform agreement with sfizz; see [reference findings](../reference_test/findings.md).

## Current Baseline

`safaz.reader.read()` already returns `SfzCompileResult`, containing a validated
native uFor instrument when one can be constructed and an ordered collection of
unimplemented features with source locations. The completed correctness work
includes velocity response, asset-aware loop and channel defaults, envelope
shape mapping, release-trigger distinctions, half-open loop endpoints, and
basic inheritance. Pure parsing, compilation and export now live in
`safaz`; its reader resolves paths and supplies measured asset metadata.
Key-dependent amplitude, partial pitch-key tracking, pitch-by-velocity, and
velocity-dependent amplifier envelope times are also imported. Amplifier release
uses the captured SFZ exponential law, positive time floor and terminal fade;
its velocity route targets the time constant before that floor.
Export writes the verified velocity-dependent amplifier envelope times,
including release times below the positive floor.
Key and velocity crossfades preserve the separate mapping eligibility ranges;
deterministic SFZ random ranges have their own selection condition. The
documented `lovel` default of MIDI velocity 1 is preserved. Finite `loop_count`
values now map to native loop `repeat_count` and round-trip.
The `pitch` fine-tuning alias and integral `transpose` bounds are handled.
Standard `tune` and `volume` bounds are enforced on import and export, and
numeric SFZ group spellings share one choke identity. Conflicting `key` and
`pitch_keycenter` order is diagnosed where players disagree.
SFZ `off_by` is translated from its victim-side meaning into native trigger-side
chokes, including distinct `off_mode` values; export reverses that mapping.
SFZ `phase=invert` maps to generic polarity inversion independently of pan.
SFZ `sample_fadeout` maps to a native linear end fade for unlooped single
playback. Static stereo width and position preserve the ordered input-pan,
width-mix and output-position gains. Export recognizes the verified matrices.
`ampeg_start` maps to the native envelope's initial level.
Positive SFZ `count` values map to native one-shot `play_count` without
retriggering envelopes. `sample_count_response="sfizz_order"` respects authored
precedence with `loop_mode` and accepts `count=0` without additional plays.
`sample_count_response="sfizz_repeat"` also preserves the verified whole-sample
restart span for fixed slice bounds, including release after a later `no_loop`.
SFZ `loop_type` now preserves a loop's direction independently of whole-sample
`direction`, including backward and alternating loops.
The explicit `sfizz_callback` loop-point profile imports and exports moving
start and end points for indefinite directional continuous note-on loops.
Both offline backends and native live use the last part CC value in each
callback. Forward and reverse reference cases compare the collapsed loop and
its reopening against pinned sfizz. They also verify moving fades and wraps
at 24 and 48 kHz source rates with 128- and 256-frame callbacks. Canonical
re-exports reproduce the pinned renders.
The `portable_callback` loop-point profile adds finite wrap counts and
sustain release. It caps wraps on each output frame and disables sustain
wraps at the release frame. The forward and reverse reference cases
compare these transitions to pinned sfizz's callback behavior.
On indefinite continuous loops, both callback profiles also compose
with controller-adjusted onset offsets. The offset captures the value
at note-on, and the loop uses the final values for each callback.
Finite and sustain loops can retain a separate captured terminal frame
with `portable_hold`. A moving loop continues past that frame while
active. After loop exit, the portable cursor holds it and starts fast
retirement once the cursor reaches or passes the terminal entry.
SFZ `delay` maps to a native delayed voice start distinct from envelope delay;
one-shot note-off behavior that varies by player remains diagnosed.
The explicit `portable_seeded` profile imports bounded random gain, pitch,
offset and delay using deterministic uFor voice variation. Gain and pitch
are recentered to preserve their authored ranges. Import and export use the
same explicit profile to preserve the distributions. Ambiguous trigger and
slice behavior retain diagnostics.
The NumPy and native offline samplers preserve seeded voice variation when
restoring pending and active snapshots.
SFZ round-robin positions can be imported with the explicit `all_note_ons`
counter rule; the default reports them as unsupported because SFZ players
disagree on counter behavior.
Release-triggered sequence and random conditions that cannot use the native
note-on state are diagnosed rather than approximated. Overlapping regions
remain independent layers.
Numeric SFZ `polyphony` now maps to group-scoped native voice pools with
oldest-immediate retirement. The default retains the instrument with a located
assumption diagnostic; callers can accept the rule explicitly. Conflicting
limits, legato variants, and limits that may reject simultaneous layers remain
diagnosed. Eligible pools round-trip when import and export select the same
retirement profile. The `oldest_release` profile also round-trips
release-only groups with effective `off_mode=normal` and keeps the evicted
layer's authored release. The round-robin counter profile is also symmetric.
Sticky `sw_last` keyswitches now select regions per part, with optional
`sw_default`; an unmapped key inside the declared switch range clears the
selection. `loccN`/`hiccN` note-on conditions now use part-local controller
state and map to named controls when a MIDI binding is requested. Controller
conditions without that binding retain located diagnostics. With
`release_key_response="sfizz_live"`, physical release regions can test
current controller ranges, previous-note history, and one held switch.
Played notes can trigger them without a matching attack region.
`<control> set_ccN` now imports part-local named-control defaults, including
sustain for CC 64 and controllers with no other supported use. Explicit MIDI
bindings include those controllers; missing bindings or mixed channel ranges
retain the defaults with located diagnostics. Conflicting initial values and
declarations outside `<control>` remain diagnosed. Initialization emits no
events. Export uses the explicit MIDI binding to recover initial values,
the shared channel range and supported controller conditions.
Live CC layer crossfades now round-trip through the shared MIDI binding
and the explicit `portable_ramp` profile for `xf_cccurve=gain`.
The profile keeps layers eligible even at zero gain and ramps part-local
control values over 5 ms. SFZ power and player-specific smoothing remain
outside the profile.
Held `sw_down`/`sw_up` conditions now use physical presses by trigger identity,
with a shared consumed switch range. Independent held conditions combine with
sticky selection. `sw_previous` uses part-local history of every note-on, checked
before updating and retained through releases and silence.
`logical_release_response="sfizz_note_off"` captures logical release
selection at physical note-off and plays the selected release regions at
pedal-up when sustain is held.
`logical_release_response="sfizz_callback"` additionally checks allocated
attacks before starting a release. It supports both `rt_dead` settings.
`release_velocity_response="sfizz_latest_key"` captures the latest
note-on velocity for the released key as part of that note-off.
Export preserves the shared consumed
range, sticky default, held conditions and previous-note conditions for the
verified profile. `on_loccN`/`on_hiccN` now imports explicit
one-shot note-independent regions with one controller and an explicit MIDI
binding. Repeated matching messages trigger separate voices without changing
note history. Ambiguous combinations, note-dependent processing, and
looped controller voices remain diagnosed. These one-shot regions
round-trip with their explicit MIDI binding.
`controller_trigger_response="sfizz_changes"` also imports and exports
unlooped attack regions that respond to both played notes and controller
messages. Explicit `no_loop` regions release notes on note-off and leave
controller-started voices playing. The note gets its own velocity gain and the controller start uses
unity gain. This includes custom note velocity curves and partial tracking.
Controller-enabled regions can share a
sequence position between mapped notes, in-range CC messages, and MIDI
channel pressure (controller 129), including repeats that do not produce sound.
The same profile supports pitch-wheel starts for nonnegative wheel values
(controller 128) with pitch bending explicitly disabled or with an
explicit unsmoothed bend range under `pitch_bend_response="sfizz_symmetric"`.
The `portable_ramp` pitch-bend profile also supports stepped and smoothed
bend on wheel-started voices. A region can also follow pitch bend while
an ordinary controller or pressure input starts the voice.
Polyphonic pressure (controller 130) uses the
region's key range and accepts repeated matching values. It can share the
region's sequence with notes and ordinary CCs.
The profile also round-trips a single sticky or held switch gate on a
controller-enabled region and supports previous-note selection. Sticky gates
use a fully assigned switch range.
Controller-started one-shots can use live CC crossfades under
`cc_crossfade_response="sfizz_endpoints"`.
The `portable_seeded` variation profile also accepts random controller
gates. A controller message must pass the gate to advance the region sequence.
Static two-pole lowpass, highpass, bandpass, and notch filter responses now
import with the explicit `sfizz_rbj` response choice, including a second
filter in series and inherited defaults. The default diagnoses active filters
without importing them. Accepted responses select native filtering after
amplitude, resolving the former ordering diagnostic. Export writes up to two
supported static filters and the bounded first-filter envelope when they can
round-trip at the same profile and rate. Zero cutoff, out-of-range settings,
unsupported types, and other filter modulation remain diagnosed.
Static peaking and shelf EQ import with `eq_response="sfizz_rbj"`. Up to three
bands round-trip at the same output rate. enge applies them after the
resonant cascade. A pinned sfizz render checks boost, cut, and unity gain
at the center and on both sides. Velocity can change each band's center
frequency and gain at onset. With `eq_cc_response="portable_ramp"` and a
MIDI binding, CCs add live frequency, gain, and width and round-trip with
velocity, curves, and smoothing. Combined ranges that exceed the verified
EQ bounds retain a located diagnostic. Held CC values agree with pinned
sfizz, and enge preserves active EQ ramps across snapshot restore.
Numbered LFOs can share an oscillator across EQ frequency, gain,
bandwidth, and other supported targets. Fixed-phase LFO values agree with
pinned sfizz. A moving triangle fixture checks windowed RMS against sfizz
and resumes both enge offline backends sample for sample at the same
render split. Fixed linear envelopes round-trip across both resonant filters,
EQ, pitch, volume, and nonnegative amplitude. They release from their current
level. Pinned sfizz fixtures compare windowed audio before and after release
while approaching sustain and while holding it. The `egN_ampeg` extension
also round-trips as the voice amplitude envelope, including shared
modulation, and the fixtures check voice retirement when it reaches zero.
Those fixtures cover instantaneous sustain, early note release,
sustain-pedal release, and fast, normal, and timed choking.
Shaped envelopes,
controller-driven depths and stages, and sfizz's within-block coefficient
smoothing remain open.

Timed choking with the same effective conventional `ampeg_release` round-trips
as a release choke and agrees with pinned sfizz. The explicit
`portable_fade` profile round-trips other positive durations as
linear fades, with snapshot coverage in both enge offline backends.
Keyboard tracking now imports `fil_keytrack`/`fil_keycenter` and their
second-filter counterparts through the existing integer-key modulation model.
The explicit `sfizz_rbj` choice remains required. Tracking is verified over
each region's playable keys; unsupported amounts, controller voices without
note keys, and cutoff values outside the unclamped output-rate bounds retain
the static filter with located diagnostics. Velocity tracking now imports
`fil_veltrack` and `fil2_veltrack` through generic positive-valued exponential
routes in uFor, with matching array evaluation in enge. Signed integral depths
use the exact continuous velocity ratio. Combined keyboard/velocity cutoffs
outside the verified bounds diagnose both routes and retain the static filter.
Controller and release-trigger velocity semantics remain diagnosed. Native
consumers restricted to direct linear routes continue to reject exponential
routes explicitly.
Export recreates verified keyboard and velocity tracking on either filter,
including combinations with the bounded first-filter envelope.
Basic first-filter LFOs now import fixed frequency and signed depth with a
separate `filter_lfo_response="sfizz_triangle"` choice. They reuse a voice-local
native triangle at quarter-cycle phase and an exponential cutoff ratio.
Combined tracking/LFO bounds diagnose all active cutoff routes on the affected
filter. Delay and fade now compose an activation envelope with a phase-offset
triangle: delay is rounded up to an output frame, and fade scales cents before
cutoff exponentiation. Nonordinary triggers and richer LFOs remain diagnosed.
Export round-trips the verified triangle
and its delay/fade patch, including supported combinations of cutoff routes.
Sampler preparation now reuses the existing Patch expansion and
retains Patch identities in snapshots.
The `sfizz_waveforms` profile also imports and exports explicit deterministic
waveforms for legacy filter, pitch, and amplitude LFOs. It preserves unipolar
pulses and bipolar rising and falling saws as portable oscillator shapes.
The `portable_seeded` LFO profile adds wave 12 using a voice-local SampleHold
and exact half-cycle events, with verified native live snapshot replay.
The pinned SFZ v1/v2 registry classifies 457 opcode spellings and the standard
headers,
drives unsupported-feature diagnostics, and generates the
[support table](../doc/sfz-support.md). SFZ 2 `#define` values expand
at use sites with recursive and undefined variables rejected. Unsupported
forms of `<curve>`, `<effect>`, and `<sample>` have located diagnostics.

The explicit `sfizz_static_buses` profile maps Main and parallel FX1 through
FX256 buses per stereo pair, with independent dry and return gains and ordered
static gain, width, two-pole filter, peaking or shelving EQ, rectifier,
LoFi, eight-waveform auto-pan, peak follower limiter, independent and linked
gate and compressor, hysteresis distortion, plate reverb, and sympathetic
strings stages on each bus.
`sfizz_fixed_phase` maps built-in sine and silence to generated sampler slots.
`portable_band_limited` adds triangle, square, and saw with an explicit
portable phase, signed gain, and harmonic cutoff driven by the resolved pitch.
Both portable profiles also support fixed-detune periodic unison from three
through nine oscillators with pinned stereo placement and a common onset phase.
`oscillator_detune_onccN` modulates the pitch of all stacked oscillators
with the selected pitch CC response.
The portable profiles also cover two-operator ring and frequency modulation,
including signed FM frequencies and stereo FM routing. In a pair,
`oscillator_detune_onccN` shifts only the modulator and
`oscillator_mod_depth_onccN` multiplies its authored depth.
`portable_noise` adds `*noise` and `*gnoise` with seeded per-voice playback
and independent stereo inputs for `oscillator_multi` values from three through nine.
`portable_sampled` maps fixed flexible-envelope curves to sampled progress
tables. `portable_stage_entry` captures CC-modulated stage duration and
level at the exact segment boundary. `portable_dynamic` also refreshes
the active stage every 16 frames from voice onset. `sfizz_callback` uses
the callback start and queued CC events for bounded stage and 7-bit
destination-depth controls in both enge offline backends and native live.
The pinned amplitude fixtures cover curved, stepped, and smoothed depth CCs
through sustain and release. They also cover callback-timed channel-pressure
depth with stepped and smoothed raw pressure. `portable_grid` schedules
file-backed note-ons against a predeclared host tempo map, retaining notes
until playback resumes and cancelling queued starts on seek or note-off.
Both enge offline backends and native live verify the generated, stage-entry,
grid, and effect-bus profiles with snapshot replay. The sampled envelope
fixtures cover amplitude, cutoff, and resonance stages.

Pitch LFO frequency, signed depth, delay and fade now import with explicit
`pitch_lfo_response="sfizz_parabolic"`. Existing tuning and key/velocity pitch
routes add in cents. Export round-trips the verified pitch LFO together with
keyboard and velocity pitch tracking. It also recognizes key-dependent
amplitude. Nonordinary triggers and richer LFOs remain diagnosed.
Amplitude LFOs similarly use `amplitude_lfo_response="sfizz_parabolic"`, with
signed dB depth converted to multiplicative gain after delay/fade shaping.
Velocity gain and amplitude LFO gain multiply without clamping the LFO peaks.
Export recognizes the verified amplitude LFO with or without a representable
velocity gain route.
The portable amplitude CC profile preserves signed gain, custom curves,
held steps, and part-local ramps. A single untimed numbered wave-0
triangle can also multiply signed gain independently of envelope release.
Explicit pitch-bend declarations now import through a MIDI binding with
`pitch_bend_response="sfizz_symmetric"`. The negative endpoint plateau is
expressed in the route; the generic MIDI converter is unchanged. Unsmoothed
continuous bend supports signed asymmetric ranges, held notes and part-local
state. The verified curve round-trips with its MIDI binding.
Stepped/smoothed bend and mixed channel ranges remain diagnosed.

Basic first-filter `fileg_*` DAHDSR, start level and signed depth now import with
`filter_envelope_response="portable_exponential"`. The shared stage captures
entry/release levels and resolves to ordinary curved/linear segments, with
snapshot continuation in Python and Rust and named-modulation support in enge.
The explicit continuous convention retains known sfizz sample/block-boundary
differences. Combined cutoff bounds include keyboard, velocity, LFO and envelope
routes. Bounded envelope export preserves combinations with keyboard and
velocity tracking. Richer modifiers remain diagnosed.

Local reads snapshot samples before inspecting their hash, decoded metadata and
embedded-loop information, so compilation uses one verified asset version.
`safaz.reader.package` copies an SFZ and its samples into a verified package;
the conversion and package contracts are described in the project README.
