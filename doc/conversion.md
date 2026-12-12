# SFZ conversion contract

The canonical format, models, examples and schema now live in uFor:

- [Instrument format](https://github.com/rec/ufor/blob/main/doc/instrument-format.md)
- [Envelope and LFO semantics](https://github.com/rec/ufor/blob/main/doc/modulation-format.md)
- [Native conversion fixture](../conformance/instrument.json)
- [Score schema](https://github.com/rec/ufor/blob/main/schema/scores.json)

`ufor.samples.instrument.SampleInstrumentScore` is the common root. It owns sealed
audio assets, native timebases, output layout and a typed sample-instrument body.
Slots reference named slices and explicit channel maps. `ufor.samples` owns the
musical declarations; `ufor.envelope`, `ufor.lfo` and `ufor.modulation` provide
their shared control definitions. The old Recsam classes and `format_version`
root are removed, with no forwarding modules or compatibility reader.

## SFZ and application ownership

Use `safaz.parser.parse`, `safaz.parser.sample_paths`,
`safaz.compiler.compile_instrument`, and `safaz.exporter.write`.
`parser.py` handles source text
and metadata, `compiler.py` builds the native instrument, `exporter.py` writes
representable SFZ, and `model.py` holds their shared result and diagnostic
types. This split does not change the SFZ conversion rules below.

`safaz.parser.parse(text)` produces parsed regions and diagnostics.
`sample_paths(source)` lists safe relative sample references.
`compile_instrument(source, name=..., title=..., assets=..., output_timebase=...,
output_channels=...)` accepts `ufor.samples.metadata.AudioMetadata` facts
supplied by the caller and produces a `SampleInstrumentScore` where possible.
All of these operations are pure. Unsupported opcodes retain source locations;
missing or malformed required data fails explicitly.

SFZ's DAHDSR becomes four on-segments and a captured release stage. Delay/attack/
hold curves are 0; decay retains curve -5. Release captures the observed level,
approaches zero with time constant `ampeg_release/9` (positive values have a
`0.006/9` second floor), stops at `1e-4`, then fades linearly over 50 ms.
A starting level below `1e-4` skips the approach and shortens the fade in
proportion to that level. Zero release skips the approach but retains the fade.
Derived durations round once to nanoseconds, as defined by the shared stage;
native event/sample conventions remain unchanged. The mapping implements the
frozen sfizz release law, not its block-sensitive event placement or float
recurrence. Existing attack and decay conventions are unchanged.
`ampeg_vel2release` targets the stage's latched time constant before its positive
floor, preserving zero at either velocity endpoint. Other velocity-envelope
times retain their existing duration targets.
Export accepts this representable shape and reports other native release laws
as unsupported, including the former normalized release curve. Other SFZ decimal
durations remain exact fractions. Velocity response becomes the shared typed
multiplier route.
SFZ inclusive endpoints become exclusive native slice/loop ends and reverse on
export. Positive `count` is the total number of sample plays. `loop_count`
counts wraps before playback continues through the suffix. At 48 kHz with no
transposition, both enge offline backends agree with pinned sfizz on these
counts in the reference fixtures. The tested `loop_count` cases use continuous
loops starting at frame zero. For the tested explicit sample bounds, pinned
sfizz's nominal whole-sample repeat period is two source frames shorter than
the native slice length.

The default `sample_count_response="portable_one_shot"` selects one-shot
playback whenever `count` is positive and diagnoses `count=0`. Select
`sample_count_response="sfizz_order"` to resolve `count` and `loop_mode` in
authored order, including inherited opcodes. `count` selects one-shot playback
when it follows `loop_mode`. A later `loop_continuous` or `loop_sustain` uses
`loop_count` for wraps, with no whole-sample repetitions. A later `one_shot`
retains the total play count. With this profile, `count=0` adds no repetitions.
A later `no_loop` with `count` above one is diagnosed because it would require
note-off-sensitive sample repeats. This profile leaves the native repeat
period described above.

Select `sample_count_response="sfizz_repeat"` on import and export for a
directional restart span two frames shorter than the native slice length.
Each restart preserves fractional overshoot. A later `no_loop` keeps an
ordinary note release, with source repeats continuing while the voice sounds.
With `controller_trigger_response="sfizz_changes"`, a controller start also
repeats and plays out its final pass when the matching note is released.
Use `sample_end_response="portable_hold"` to hold the final source frame on
the last pass of an eligible region. It also applies to controller starts
under `controller_trigger_response="sfizz_changes"`. The repeat profile
requires a fixed source offset and at least three source frames. Backward
repeats require `reverse_coordinates="sfizz_stream"`.
The cursor supports advances of at most one repeat span per output tick.

`sample_window_response="portable_onset"` captures eligible `offset_onccN` and
`end_onccN` at note-on. It also reads the `offset_ccN` and `end_ccN`
spellings. The profile uses a shared MIDI binding for standard 7-bit
controllers. It truncates each normalized depth contribution toward zero
in playback-order source frames. Offset clamps at the start of the
playback stream, and end clamps at the static slice cap. Held CC changes
apply to later starts. The portable calculation uses double precision.

The profile requires a note-on region with no whole-sample repeats, end processing, or
random offset. Reverse playback requires
`reverse_coordinates="sfizz_stream"`. Export uses the same profile and
writes `offset_onccN` and `end_onccN`.

When unlooped bounds can produce an empty interval, safaz selects uFor's
`choke_only` policy. An empty note still applies its outgoing choke rules
on the MIDI tick, including with an authored delay. It starts no renderer
and uses no voice capacity. Pinned sfizz still allocates the incoming voice
before detecting the empty interval during rendering, so its temporary
polyphony and release-layer behavior can differ.

Directional, indefinite `loop_continuous` regions capture onset offsets
when the latest possible start is at or before loop entry. The profile
retains end CC depths for export and uses the authored end throughout
playback and release. Pinned sfizz preserves that loop even when the
effective end precedes the captured offset. Both enge offline backends and
native live preserve traversal through release and replay captured windows.
Directional sustain and finite loops capture both bounds when the controller
ranges keep the complete authored loop inside the window. The captured
end caps the tail after release or the last wrap. Select
`sample_end_response="portable_hold"` to capture a separate terminal
sample and apply the fast release on loop exit. This allows the end to
cut into the loop or precede the onset, provided it identifies a frame
in the authored slice. The offset still stays at or before loop entry.
This uses the conventional amplitude envelope.
The portable fade starts at the output frame
where the cursor reaches the terminal hold. Pinned sfizz can delay a
finite loop's fade to the following render callback. The loop must follow
the region's playback direction. Alternating loops remain diagnosed.

`loop_point_response="sfizz_callback"` imports and exports `loop_start_onccN`
and `loop_end_onccN` for indefinite directional continuous note-on loops.
The profile requires shared 7-bit MIDI bindings. Reverse uses
`reverse_coordinates="sfizz_stream"`. Import resolves legacy aliases in
authored order. Export writes the canonical spellings.

The renderer uses the final queued value of each referenced part controller
for the entire callback and carries it into callbacks without updates. Each
signed depth contribution uses binary32 multiplication and truncation toward
zero in playback-order frames. The bounds clamp to the stream cap, and
crossed points form a one-frame loop. A change retains the cursor position
and clips the pre-entry fade to the available audio at the new loop entry.
The profile preserves the full authored fade width even when the static
entry clips it. Offline renders pass the complete action batch and
`callback_end` to `OfflineSampler.advance` at each callback start.
`loop_point_response="portable_callback"` uses the same geometry for
directional continuous and sustain loops, including finite repeat counts.
The portable cursor consumes at most the remaining number of wraps, even
when a late controller forces multiple wraps at the start of a callback.
It disables sustain wrapping and the pre-entry fade on the release frame.
Pinned sfizz can consume several wraps before testing the count, and it
can disable sustain wrapping from the start of the release callback.
On indefinite continuous loops, either callback profile can be combined
with `sample_window_response="portable_onset"`. The voice captures its
offset at note-on. It retains the authored end, and later callbacks can
move the loop before the captured offset. The onset window must keep the
complete authored loop. On finite and sustain loops, combine
`portable_callback`, `portable_onset`, and `sample_end_response="portable_hold"`
to capture a terminal frame independently of the moving loop. The cursor
keeps the authored playback end while looping. After loop exit it applies the
captured terminal hold and fast retirement when the cursor reaches or passes
the terminal entry. This preserves the
portable retirement timing when pinned sfizz defers its fade to the next
callback. Onset windows that apply a narrowed end during playback remain
diagnosed with moving loop points.

`sample_sync_response="portable_grid"` imports and exports `sync_beats`
and `sync_offset` as exact decimal beats from 0 to 32. A zero period
disables the grid. A positive offset requires a positive period. Eligible
regions play from a file on an ordinary note-on, with no fixed or random
start delay and no controller-dependent source window.

The sampler trace uses a predeclared host tempo map and the output sample
rate. It selects regions at the note and starts each on the first
`offset + n × period` grid line at or after that note, with the time
rounded up to a frame. Pending starts wait through stopped transport,
retain their target through tempo changes, and cancel at a seek or physical
note-off. Authored events on a deferred start's frame run first. The pinned
sfizz build has no handler for these opcodes. Pass the map to enge's sampler
`prepare_trace`. A prepared sampler supplies its output sample rate.

Imported channel maps are identity or the standard mono-to-stereo law.
Each imported instrument selects `body.pan_law="sfizz"`. Mono `pan` and stereo
`stereo_balance` positions retain SFZ `pan / 100`; the selected law supplies the
audited cosine/sine gains and +3/+6 dB compensation once at rendering. Static
channel routes remain the canonical maps, not baked copies of the pan gain.
Export diagnoses `pan_law="native"` rather than silently changing its law.

For patches without an authored CC7 use or custom curves,
`sfizz_default_cc7_gain=True` on `read` or `compile_instrument` applies
sfizz's startup volume at CC7=100 as instrument gain. It is a static level
correction. Pass `result.initial_cc7_gain_db` to `write` as
`initial_cc7_gain_db` so the SFZ player applies its own startup gain once.

With `output_response="stereo_pairs"`, supply an ordered list of distinct
`output_channels` containing two to 32 names in stereo pairs. Region `output`
is a zero-based pair index and defaults to zero. Mono and stereo regions route
dry audio through the selected pair. The canonical `["left", "right"]` layout
uses the existing stereo spatial processing. Other named layouts bake static
pan, width and position into the channel matrix.
Export reconstructs a representable single-pair matrix under the same profile.
With `pan_cc_response="portable_ramp"`, mono CC pan and the three stereo
stages run within the selected pair. Numbered LFOs and fixed linear envelopes
can also drive those stages. Export retains the bases, smoothing and modulation.
The dry stereo-pair profile diagnoses effect sends and routes spanning pairs.
Pinned sfizz folds pairs onto available stereo outputs.
The portable profile reports an index outside the configured pairs at its
source location.

`output_response="sfizz_static_buses"` also imports and exports parallel
`<effect>` buses `fx1` through `fx256` within each selected stereo pair.
An effect section with `bus=main` or no bus selector adds a stage to the
pair's dry path. All slots on that pair feed the Main chain at unity.
The last `directtomain` scales its return after processing. Numbered
effect sends still take their input directly from each slot after pan.
With no Main stages, `directtomain` scales the ordinary dry signal.
Each bus supports identity or an ordered chain of explicit `type=gain`,
`type=width`, `type=filter`, `type=eq`, `type=rectify` and `type=lofi` stages.
Put each stage in its own `<effect>` section with the same output and bus. Export
writes one section per stage of a linear stereo graph and folds omitted-type identity
sections into the bus's routing.
Explicit effect `width` values from -100 to 100 follow the pinned
sfizz effect's double percentage normalization and use its constant-power
lookup coefficients in a static stereo matrix. Omitted effect `width`
preserves stereo. Export needs a matrix reachable by the pinned lookup and
selects a canonical percentage when several values produce that matrix.
The portable lookup uses the qualified binary32 fused rounding. A sfizz build
with different rounding can select an adjacent table entry at a bin boundary.
Static filters support `filter_type=lpf_2p` (the default), `hpf_2p`,
`bpf_2p` and `brf_2p`. `filter_cutoff` accepts values from 0 Hz to the
lesser of 20 kHz and 99.9% of Nyquist. An omitted cutoff or a value below
1 Hz uses 1 Hz. `filter_resonance` accepts 0 to 96 dB, defaults to 0 dB,
and clips at 60 dB. The filter processes both channels of the bus before
its returns. Filter modulation and other filter types retain
source-located diagnostics.
Static EQ stages support `eq_type=peak` (the default), `lshelf` and
`hshelf`. `eq_freq` follows the filter cutoff limits and default.
`eq_bw` accepts 0.001 to 4 octaves, defaults to 1 octave, and has an
effective minimum of 0.01 octaves. The processor limits Q to at least
0.001. `eq_gain` accepts -96 to 96 dB, defaults to 0 dB, and clips at
60 dB. Export uses the effective settings or an equivalent bandwidth
for the minimum Q. EQ controller opcodes retain diagnostics.
Static `type=rectify` accepts `rectify=0` through `100` with
`rectify_mode=half` (the default) or `full`. The amount defaults to zero.
Both modes pass through the two-times all-pass resampler even at zero
amount. Export writes the equivalent full-wave percentage.
`rectify_onccN` remains diagnosed.
Static `type=lofi` accepts `bitred` and `decim` from 0 to 100. Each
defaults to zero, which bypasses that stage. Each active stage uses
the all-pass downsampler. Decimation keeps its clock and held value
through silent buffers and snapshots. Depths with no representable
decimation clock and LoFi controller or modulation opcodes retain diagnostics.
Static `type=apan` uses one free-running oscillator per stage. Waveforms
0 through 7 select triangle, parabola, the 75%, 50%, 25% and 12.5%
unipolar pulses, ramp and saw. The right view uses `apan_phase` cycles
relative to the left view. The default is half a cycle and the importer
wraps representable signed offsets. `apan_freq` defaults to 0 Hz.
The stereo gains use independent `apan_dry` and `apan_wet` percentages
and a linear balance from `apan_depth`. All three percentages default
to zero. Export preserves the static response. Unrepresentable clocks
and auto-pan controller opcodes retain diagnostics.
Static `type=limiter` has no processor opcodes. It uses independent
peak followers for the stereo channels and two-times all-pass
resampling. The gain starts at zero and follows a smoothed
unity-target response. It can overshoot unity on transients.
Export requires the processor's full wet response.
Static `type=gate` supports independent-channel detection with
`gate_stlink=0` or an omitted stereo-link setting. `gate_threshold`
accepts -100 through 0 dB. `gate_attack`, `gate_release` and
`gate_hold` accept 0 through 10 seconds. All four settings default
to zero. Export preserves the detector mode and fixed settings.
Static `type=comp` supports independent-channel compression with
`comp_stlink=0` or an omitted stereo-link setting. `comp_gain` sets
the input gain from -100 to 100 dB before detection. `comp_threshold`
accepts -100 through 0 dB, `comp_ratio` accepts 1 through 50, and
`comp_attack` and `comp_release` accept 0 through 10 seconds. The
ratio defaults to one. The other four values default to zero. Export
preserves these settings and the detector mode.
`gate_stlink=1` and `comp_stlink=1` select the shared detector.
It adds the magnitude of the current left oversample to the magnitude
of the right channel's second oversample at the start of the callback.
That right magnitude stays fixed through the callback. Matching the pinned
player requires using the same render block boundaries. Detector controller
opcodes retain diagnostics.
Static `type=disto` accepts one through four `disto_stages` and percentages
from 0 through 100 for `disto_dry`, `disto_depth`, `disto_tone`, and `disto_wet`.
The defaults are one stage, zero drive, zero depth, brightest tone, and zero
wet blend. `disto_dry` scales the input to the distortion. The wet blend
applies only to the first effect on a bus, including any routing-only
declaration in the stage count. Later distortion stages use full processed
output. Export writes that effective blend and diagnoses a partial portable
blend on a later stage. Controller opcodes retain diagnostics.
Static `type=fverb` maps the seven room, hall, and chamber presets to the
stereo plate reverb. The SFZ defaults are the large hall preset, zero dry,
wet, input, size, predelay and damping controls, and a tone of 100.
The predelay accepts 0 through 10 seconds. Playback caps the integer tap
at 65,536 frames. The other numeric controls use percentages from 0
through 100. Export requires a portable plate with the density, modulation
and decay range of a preset. Controller opcodes retain diagnostics.
Static `type=strings` accepts whole `strings_number` values from 0
through 88 and `strings_wet` percentages from 0 through 100. The
defaults are 88 strings and zero wet return. The bank receives the
stereo downmix and adds the same output to both dry channels. An active
bank requires its highest excitation band below Nyquist.
`strings_wet_onccN` retains diagnostics.
Inherited `effectN` values send a percentage of each slot's post-pan signal
to the numbered bus. The last inherited or local value wins for each index.
The last `fxNtomain` and `fxNtomix` values for each index independently set
its return gains, including in sections selecting another bus. These gains
sum into the bus's portable stereo return. Pass
`effect_routing=imported.effect_routing` to `write` to preserve the original
Main/Mix split. Without that metadata export fills Main first, up to 100%,
then uses Mix for any remaining return gain. A send without a declared bus,
routes between buses, other processors, and dynamic effect controls retain
source diagnostics. enge supports these profiles offline and in native live
playback. The live callback capacity must fit the authored graph's block limit.

For pinned sfizz reverse playback, pass `reverse_coordinates="sfizz_stream"`
to import and export. The profile measures offset and loop positions from the
last source frame and reflects the authored slice bounds into the source file.
Reverse playback ignores embedded WAV loops in sfizz. Explicit loops become
backward loops in the native source, with an inclusive SFZ loop end.
An active loop with omitted bounds starts at zero and ends at the authored
sample end or the last source frame. Settled sample values across frame-zero
loops agree with pinned sfizz at 24 and 48 kHz source rates. The profile
diagnoses `end=0` as a silent region. Exact interpolation at the wrap and final
sample retirement remain open.

Forward loops in the playback stream import `loop_crossfade` as a pre-entry
fade. This covers forward samples and reversed samples using `sfizz_stream`.
The duration is measured in seconds at the asset rate, with a 1 ms default and
minimum. The fade reads the source frames before loop entry, including frames
outside the trimmed playback interval, and preserves the full loop period.
Export emits a duration when the fade differs from the sfizz default and its
frame count can be reproduced. Overlap fades and unrepresentable widths retain
diagnostics.
The convention does not include sfizz's lookup quantization, SIMD differences,
master volume, time-varying spatial controls or client timing.

With `sample_end_response="portable_hold"`, conventional note-on one-shots
with one play, at least two source frames, and no sample-end fade carry a
terminal hold and a 6 ms fast-release setting. The consumer holds the final
in-slice frame from the start of the last interpolation interval and starts
the captured release at the voice amplitude stage. Use the same profile on
export to preserve this implicit SFZ behavior. The default profile retires
at source exhaustion. enge supports the held-end profile in NumPy, native
offline, and native live playback. The release starts at the captured level
on the terminal tick. Pinned sfizz can take its first decrement at that
coordinate and applies render-block-specific scheduling.

`delay` retains the authored decimal as an exact rational duration. Export
uses an exact finite decimal and diagnoses native durations without one.

Static stereo `width` and `position` use the same mathematical convention.
The compiler applies input pan first, then mixes the stereo signals, then
applies output position. Width -100 swaps the inputs, +100 keeps them
independent, and 0 sends the same mix to both outputs. Gains come from the
unquantized equal-power curves. Where necessary the compiler bakes all three
stages into the channel map, since uFor requires the canonical map when
using its balance parameter. Mono sources ignore width and position.
Export reconstructs SFZ controls when it can verify the resulting matrix,
including hard pan, hard position and width endpoints. Several settings can
produce the same matrix. Export preserves the gains and may choose a different
set of equivalent controls. Custom matrices outside this law retain diagnostics.
SFZ `off_by` identifies the existing voice to stop when a new region in the
named `group` starts. Import maps this victim-side rule to native trigger-side
`chokes`; export reverses that mapping and diagnoses graphs SFZ cannot express.

`safaz.exporter.write(score)` returns text and diagnostics without opening files.
Unsafe sample syntax, custom channel maps, named controls/generators, selections,
nonrepresentable routes/envelopes and other losses are reported. Diagnostics
use native `body.slots[...]` / `body.settings...` paths. A partial export must
not be treated as complete. The historical `recs` metadata comment namespace
remains understood. Its version-2 metadata uses the native name/title fields.

`safaz.reader.read(path)` is the application adapter. It checks resolved path
containment, reads/decodes metadata, inspects embedded RIFF `smpl` loops in WAV
and native FLAC files, hashes the existing file, and passes those facts to the
compiler. Its explicit file-reader default is 48 kHz stereo output; callers may
select another supported output layout/rate.
It does not generate audio. `safaz.reader` and `safaz.assets` own file acquisition
and asset inspection.

## Generated sources

`generated_source_response="sfizz_fixed_phase"` models note-on
`sample=*sine` and `sample=*silence` without a file asset. Fixed sine accepts
`oscillator_phase` from zero through one cycle, with one wrapping to zero.
The portable sine starts at the authored phase plus half a cycle, matching
the pinned negative-going phase-zero waveform. Omitted phase defaults to
zero and negative random phases remain diagnosed. Use the same profile to
import and export those sources. Export requires an exact portable phase
round trip.

`generated_source_response="portable_band_limited"` also imports
`*tri` and `*triangle`, `*square`, and `*saw` as band-limited sources.
Fixed `oscillator_phase` is measured in cycles from zero through one, with
one wrapping to zero. Export spells both triangle aliases `*triangle`.
The portable triangle starts at zero and rises toward its peak at a
quarter cycle. The square is positive in its first half-cycle. The
centered saw rises through zero and jumps down at a half-cycle.
Their ideal full-band waveforms have unity peak scale and positive
fundamentals of `8/π²`, `4/π`, and `2/π`. Renderers limit harmonics using
the output sample rate and resolved source pitch, including pitch modulation.

Pinned sfizz's signed fundamental ratios relative to `*sine` at 440 Hz
are about −0.811 for triangle, −1.040 for square, and +0.520 for saw.
At oscillator quality 1, the pinned saw drops its fourth harmonic as
pitch crosses the table boundary near 5209.7 Hz. The portable profile
uses the positive-fundamental, ideal-gain convention above and its own
resolved-pitch band limiting. Under `portable_band_limited` and `portable_noise`,
negative `oscillator_phase` selects a new phase per voice for sine, triangle,
square and saw. Export writes the canonical `oscillator_phase=-1`. The portable
phase is drawn uniformly over one cycle from the performance seed and voice ID.
Pinned sfizz draws from its shared stream over a slightly narrower interval.
For sine, triangle, square and saw in the two portable profiles,
`oscillator_multi` from three through nine uses the pinned stereo placement
and `oscillator_detune` offsets. The components share the voice's fixed or
seeded onset phase. Export accepts stacks with the corresponding SFZ layout.
With the shared MIDI binding and either pitch CC response,
`oscillator_detune_onccN` adds a common pitch offset in cents to all
components. Their relative detune and stereo placement stay fixed.
`oscillator_detune_curveccN`, `oscillator_detune_stepccN`, and
`oscillator_detune_smoothccN` use the selected pitch CC response.
An independent `pitch_onccN` contribution can use the same controller.

The portable profiles import ring modulation from `oscillator_mode=0`
with `oscillator_multi=2`. They import both modes `1` and `2` as
frequency modulation, following the pinned player, and export FM as mode
`2`. Both oscillators share the fixed or seeded onset phase.
`oscillator_detune` sets the modulator's offset in cents and
`oscillator_mod_depth` sets its depth in percent, with a default of zero.
An FM region with `oscillator_multi` of at least three has two identical
source channels for stereo processing and exports a count of three.
The portable band limit for each oscillator uses the magnitude of its
instantaneous frequency. With a MIDI binding, `oscillator_detune_onccN`
adds cents only to the modulator, using `pitch_cc_response`.
`oscillator_mod_depth_onccN` supplies a factor in percent, using
`amplitude_cc_response`. Each connected controller multiplies the authored
depth by its current factor. A zero factor silences ring modulation and
leaves the FM carrier at its resolved pitch. Curves, steps and smoothing
use the selected controller profile. Oscillator quality and generated
source file bounds remain diagnosed.
`generated_source_response="portable_noise"` also maps note-on
`sample=*noise` to uniform noise with a peak of one and `sample=*gnoise`
to the mean of four uniforms with a peak of `sqrt(3)/2`. Export uses these
spellings for the corresponding exact portable levels. `oscillator_multi`
values of one and two use a mono input. Values three through nine use
independent left and right inputs. Export uses `oscillator_multi=3` for stereo
noise. Left and right use alternating draws from the portable voice stream.
Each portable voice uses its own seeded sequence, indexed by elapsed voice
frames. Pinned sfizz provides the distribution and level reference. Its shared
random stream produces a different sample sequence.
[Pinned generated-waveform reference](../reference_test/test_generated_waveforms_source.py)

## Local SFZ includes

`read(path, resolve_includes=True)` and
`package(path, destination, resolve_includes=True)` enable quoted
`#include` directives. Include names resolve relative to the main SFZ
directory, including nested directives. Defines are shared in source order
and apply to include paths. Assembly keeps the same region and inheritance
state across file boundaries. Sample and `default_path` resolution still
uses the main SFZ directory.

The local adapter rejects absolute paths, parent traversal, escaping symlinks,
cycles, and missing files. Package publication preserves every resolved include
and sample byte-for-byte. The pure parser can resolve the same layout through
`parse(text, include_loader=inventory.__getitem__, source_name="instrument.sfz")`.

Select `preprocessor_response="sfizz_inline"` in `parse`, `read`, or `package`
for the pinned player's one-word `#define` values.
A space or tab after an opcode value can introduce a `#define` or a quoted
`#include` on the same line. An attached hash stays in the opcode value.
Definitions affect subsequent tokens, including on the same line. A header,
opcode, or another directive can follow a definition or quoted include.
The included file runs before the parent line resumes, so its definitions
are available to the continuation. Diagnostics retain the authored file,
line, and column across included files and parent line fragments. Quoted
include loading still requires an explicit loader or `resolve_includes=True`.
The profile uses the shortest defined macro prefix in values, include paths,
and opcode names that begin with an identifier character. For example, an
opcode written `p$An` expands to `pan` when `$A` is `a`, even if `$An` is defined.
Export writes the compiled regions into one SFZ document. Other preprocessing
directives and vendor opcodes retain diagnostics.

Each parse allows 32 nested files including the main patch, 16,384 include
visits, 64 nested variable references and one million substitutions. Included
text, inline alignment padding and macro replacement text share a budget of
67,108,864 characters. Repeated includes count each time, even when cached.

## Static filter responses

`read()` and `compile_instrument()` accept
`filter_response="diagnose"` (the default) or `filter_response="sfizz_rbj"`.
The default omits active filters and reports a located diagnostic requiring
an explicit response choice. Accepting the latter imports static `lpf_2p`,
`hpf_2p`, `bpf_2p`, and `brf_2p` responses into native `processing.filters`.
The first filter uses `fil_type`, `cutoff`, and `resonance`; the second uses
`fil2_type`, `cutoff2`, and `resonance2`. They retain that serial order and
stable local names `sfz-filter-1` and `sfz-filter-2` after inheritance and
region overrides. A missing type defaults to `lpf_2p` and a missing resonance
to 0 dB. Declared filters without explicit cutoff remain omitted and diagnosed,
including the implicit first filter when only the second is declared.
The documented disabled default and sfizz's initialized zero-cutoff filter
do not establish one verified interpretation. Regions with no filter
declarations have no filters and acquire no filter diagnostics.

The verified static transfer profile comes from sfizz revision
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b`:
[filter definitions](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/dsp/filters/sfz_filters.dsp)
and [RBJ coefficients](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/dsp/filters/rbj_filters.dsp).
Resonance maps as `Q = 10^(resonance/20)`, so 0 dB becomes Q=1,
rather than the native model's default Q. Import accepts the standard
0–40 dB resonance range. Cutoff must be within
`[1, min(20000, 0.999 * output_sample_rate / 2)]` Hz to avoid sfizz's
internal clipping and the native filter boundary. Values outside this
interval, explicit `cutoff=0`, and unrepresented filter types are diagnosed
without clamping or approximating. Malformed numeric values fail explicitly.

Accepted static responses select native `filter_order=after_amplitude` to match
sfizz's [voice pipeline](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Voice.cpp).
The amplitude envelope, velocity gain, volume, and changing amplitude controls
precede the complete filter chain; native pan and channel routing follow it.
sfizz places stereo pan before filtering; the supported static linear routing
commutes with identical per-channel filters. No extra
filter tail extends the native voice lifetime. This resolves the ordering
diagnostic, so supported static regions can return `complete=True`. The option
still accepts only the declared static transfer profile, not equivalence to
the whole player.

### Keyboard tracking

With the same `sfizz_rbj` choice, `fil_keytrack` and `fil_keycenter` import
keyboard tracking for the first filter; `fil2_keytrack` and `fil2_keycenter`
configure the second independently. Tracking defaults to 0 cents per key and
center to MIDI key 60. Center keys accept the existing numeric and note-name
syntax. The verified standard subset uses integral tracking from 0 to 1200.
The cutoff at an integer note key is
`cutoff * 2^(fil_keytrack * (key - fil_keycenter) / 1200)`.
This formula follows the pinned sfizz
[filter setup](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/FilterPool.cpp).

Native multiplication routes contain one point per playable integer key and
share the existing note-key binding with amplitude and pitch tracking. The
original note key determines the ratio, independently of pitch tuning. The
range check uses each region's inclusive key mapping, not notes that cannot
select it. Values outside the verified cutoff interval at any playable key,
unverified tracking amounts, and controller-triggered voices with no note key
retain the static filter with a located diagnostic. No clamping is introduced.
Malformed tracking or center values fail explicitly. A zero track value creates
no route; changing its center does not change the cutoff.

### Velocity tracking

With `sfizz_rbj`, `fil_veltrack` and `fil2_veltrack` independently import
integral depths from -9600 to 9600 cents, defaulting to zero. The continuous
note velocity `v` in [0,1] multiplies the cutoff by `2^(depth*v/1200)`, following
the same pinned sfizz filter setup. uFor's positive-valued `exponential`
interpolation expresses this exactly with two ratio points; it does not
quantize velocity to MIDI integers. Velocity binding is shared with other
velocity-dependent settings. Zero depth creates no route.

Export writes keyboard and velocity tracking for ordinary note-on filters
when their routes and combined bounds match this profile. Release regions
can also export keyboard tracking. A single-key
region can export an equivalent tracking depth and center that yield the
same cutoff for that key. The bounded first-filter envelope can share a
filter with both tracking routes. Re-import with `sfizz_rbj` at the same
output rate and enable the portable envelope profile when used. Other cutoff
routes on the same filter retain diagnostics.

Keyboard and velocity ratios multiply. Bounds cover every playable key and
the full native note-velocity domain [0,1], including output-rate limits.
If individually valid routes exceed the cutoff limits when combined, both
are diagnosed at their declarations and the static filter remains. An
individually unsupported route is diagnosed without discarding another valid
route. No player clamping is approximated. Malformed depths fail explicitly.
Controller and release-triggered velocity tracking remain diagnosed because
their velocity semantics are not verified. The
[velocity fixture](../conformance/filter-velocity-tracking.sfz) demonstrates
inherited, decreasing, combined, and zero-override tracking.

### Basic filter LFO

Import additionally requires a waveform profile alongside
`filter_response="sfizz_rbj"`. Use `filter_lfo_response="sfizz_parabolic"`
to select the pinned player's v1 parabolic waveform. The existing
`filter_lfo_response="sfizz_triangle"` profile preserves the portable triangle
convention. Both `compile_instrument` and `read` accept either choice.

Select `sfizz_waveforms` on `filter_lfo_response`, `pitch_lfo_response`, or
`amplitude_lfo_response` to enable the corresponding sfizz `*_wave` extension.
Without an explicit wave, this profile uses the legacy parabolic default.
Wave 0 is the zero-rising triangle and wave 1 is the parabolic approximation.
Waves 2–5 are unipolar pulses with widths of 75%, 50%, 25%, and 12.5%.
Waves 6 and 7 are bipolar rising and falling saws. Pulse and saw phase start
at the beginning of the waveform after delay. Fade scales each waveform before
depth is applied. Export writes the explicit wave opcode for nondefault shapes.
For wave 12 (random sample-and-hold), select `portable_seeded` on the
corresponding LFO response. That option also accepts the deterministic shapes.
It holds modulation at zero for one half-cycle after the delay, then draws
a bipolar value at each exact half-cycle. The fade starts at the end of the
delay and scales any held value once a draw occurs. The performance seed
controls the draw stream. Pinned sfizz uses its own random generator and
publishes draws one or two frames after the ideal half-cycle on the verified
4096-frame test period. The portable profile uses exact elapsed time and
preserves the stream through snapshot restore. Other wave values retain
located diagnostics.

For numbered SFZ 2 pitch LFOs, select `pitch_lfo_response="sfizz_waveforms"`
or `"portable_seeded"`. Each `lfoN_pitch` contributes signed cents and can
combine with other numbered LFOs, legacy pitch LFOs, and pitch tracking.
`lfoN_freq` accepts 0–100 Hz. Zero frequency holds the waveform at its initial
phase. `lfoN_phase` is in turns from 0 to 1, and `lfoN_delay` and `lfoN_fade`
accept 0–30 seconds. Up to eight deterministic subwaves accept waveforms 0–7.
`lfoN_waveX`, `lfoN_ratioX`, `lfoN_scaleX`, and `lfoN_offsetX` select a wave,
multiply the base frequency by 0–100, scale its output by 0–1, and add an
offset from −1 to 1. The unnumbered suffixes select subwave 1. Omitted subwaves
through the highest declared index use triangle, ratio 1, scale 1, and offset 0.
All subwaves start at the authored phase. Their outputs sum before delay and
fade shape the combined signal. Export preserves the LFO numbers and effective
subwave frequencies, using a canonical base frequency and ratios.
Use `lfoN_steps` and `lfoN_stepX` to replace the first subwave with up to 128
equal-duration steps. Step values are percentages from −100 to 100. Resizing
the table preserves the surviving entries and fills new entries with zero.
The first subwave's ratio, scale and offset apply to the table. At zero
frequency, the table holds the step selected by the initial phase. An empty
table silences the first subwave. Export writes the effective table, or the
held level for a zero-frequency table.
The `portable_seeded` profile for each destination also accepts wave 12 in
numbered subwaves. Each held value starts at zero and changes at exact
half-cycle boundaries. Starting at or above half a turn with nonzero
frequency exposes the first seeded draw one sample after the delay. At zero
frequency the first draw is held only when the phase starts above half a
turn. Each subwave uses its own reproducible stream. Scale and offset apply
before the shared fade. The portable profile uses exact phase crossings and
uFor draw values. sfizz's sample-observed crossings use its own random stream.
Unsupported modifiers suppress the affected LFO with located diagnostics.
Other numbered destinations retain diagnostics.

Numbered `lfoN_volume` uses the same oscillator settings and requires
`amplitude_lfo_response="sfizz_waveforms"` or `"portable_seeded"`. Signed depth
from −144 to +48 dB becomes a gain multiplier of `10^(depth * signal / 20)`.
Multiple volume routes multiply with velocity gain and legacy `amplfo_*`.
A numbered LFO can drive pitch and volume from the same oscillator. Export
writes the oscillator settings once and preserves both destinations.

With the same waveform profiles, numbered `lfoN_amplitude` multiplies
signed sample gain for deterministic waves, composites, and step tables.
`portable_seeded` also applies it to wave 12 and composites that include it.
A depth of 50 percent scales a centered unit wave to −0.5 through +0.5,
including during release. A composite uses the signed sum of its subwaves.
Delay and fade apply to the waveform before it multiplies the voice's gain.
Export preserves the waveform graph, phase, timing, and amplitude depth.
Seeded sample-and-hold keeps the portable draw sequence and timing.

`lfo_beat_response="portable_transport"` uses fixed positive `lfoN_beats`
periods for numbered pitch, volume, linear amplitude, pan, stereo width,
output position, cutoff, resonance, and EQ frequency, gain and bandwidth
on an untimed triangle, parabolic, ramp, saw, or pulse with
the matching waveform profile. A host tempo map supplies
the playing phase. The voice advances its separate `lfoN_freq` phase while
transport is stopped and resumes it after subsequent stops. The stopped rate
defaults to zero. Pass the same predeclared `TempoMap` to enge's offline
or persistent sampler. Native live playback applies the scheduled play,
stop, and seek points at their exact frames. Linear amplitude uses signed
gain on the triangle, parabolic, ramp, and saw, and unipolar gain on pulse waves.

With a shared MIDI binding, `lfo_rate_response="portable_step"` imports plain
`lfoN_freq_onccK`, `amplfo_freq_onccK`, `pitchlfo_freq_onccK`, and
`fillfo_freq_onccK` as live rates in Hz. It accepts one supported
deterministic wave without delay or fade. Each CC adds its normalized value
times an amount from −100 to +100 Hz to the base rate. Every reachable rate
must be nonnegative. Legacy LFOs also accept `freqchanaft` and `freqpolyaft`
on the `amplfo`, `pitchlfo`, and `fillfo` prefixes. Numbered LFO rate and
depth use plain `_oncc129` and `_oncc130` for the same pressure inputs.
Channel pressure follows
the MIDI part, and polyphonic pressure follows the triggering part and key.
Both start at zero and can combine with plain CCs. Legacy LFOs may omit the
base rate or set it to zero when a supported control can advance the oscillator.
With no such control, a zero-base legacy LFO keeps its existing static
behavior. A zero effective
rate holds the reached phase, and event-timed changes advance from that
phase at the new rate.
Pinned sfizz uses the same held-value equation and interpolates incoming
control values within its render block. The legacy `freqccK` spelling is
accepted on import. Export with the same profile writes `freq_onccK`.
Complex or timed waveforms retain diagnostics.

Select `direct_key_pressure_response="sfizz_callback"` alongside the rate or
depth profile to use sfizz's shared callback source for numbered LFO CC130.
It accepts `curvecc130`, `stepcc130`, and `smoothcc130`. The curve, normalized
step, and smoothing identify the source, so matching rate and depth controls
can share the same pressure trajectory. The first voice that requests the
source in each callback determines the key. An authored zero amount
still participates in key selection, including on an envelope depth.
Rates integrate that trajectory
while preserving the oscillator phase. Export with the same profiles retains
the effective curve, step, and smoothing. Plain controls outside this callback
profile keep their event timing.

Select `lfo_rate_response="sfizz_callback"` or
`lfo_depth_response="sfizz_callback"` to apply callback timing to numbered
LFO controller inputs 0 through 127 and channel pressure `oncc129`.
Ordinary MIDI controllers use the authored curve and the carried value,
including `set_ccK`. Incoming channel pressure uses the raw MIDI value,
and the curve at zero pressure initializes its smoother when smoothing is
enabled. Rate and depth can share a controller trajectory and retain
independent amounts. Export with the same profiles preserves the effective
curve, step, and smoothing.

`lfo_depth_response="portable_step"` imports legacy `depth_onccK`, its
`depthccK` alias, and `depthchanaft` and `depthpolyaft` on the `amplfo`,
`pitchlfo`, and `fillfo` prefixes with a shared MIDI binding. Each
control adds its normalized value times the authored amount. Amplifier
modifiers range from −144 to +48 dB. Pitch and filter modifiers range from
−12,000 to +12,000 cents.
Omitted depth starts at zero. The reachable interval can cross zero within
the finite modulation range. For a crossing, the depth scales the
destination's modulation route while the oscillator continues at unit depth.
This profile uses the selected zero-centered wave without delay or fade.
It changes the destination depth at the event frame and preserves oscillator
phase. The pitch route adds cents, the amplifier route changes volume in dB, and the
filter route changes the first cutoff by the corresponding cents ratio.
The filter modulation basis must fit the verified unclamped cutoff range.
Rate and depth controls can share the oscillator. Export with the same
profile preserves the amounts.

The `sfizz_callback` rate and depth profiles also apply callback timing to
legacy LFO MIDI controllers 0 through 127 and named channel pressure
`freqchanaft` and `depthchanaft`. Ordinary controllers retain their curve,
step, and smoothing. The named channel pressure forms interpolate raw
pressure. Named polyphonic pressure (`freqpolyaft` and `depthpolyaft`)
interpolates raw values independently for each part and key in attack
regions. A joining voice reads rate from the start of its first callback
buffer and depth from its actual output-frame offset. On later callbacks
both use the output-frame offset. Select `portable_step` for event-timed
pressure changes.

The same `lfo_depth_response="portable_step"` profile imports plain
`lfoN_pitch_onccK`, `lfoN_volume_onccK`, and `lfoN_pan_onccK` with a
shared MIDI binding and the corresponding numbered waveform profiles.
One centered deterministic wave can drive all three routes without delay or
fade. The controls set each destination's depth independently before mapping
the waveform to cents, dB, or pan percentage. Pan depth amounts range from
−200 to +200 percent. Stereo width and output position depth CCs use the same
range and can share the generator with input balance.
Depth can start at zero and cross zero. Export preserves the oscillator and
the independent amounts. Both offline backends match pinned sfizz's held
values, and native live playback preserves the shared phase and control state
across snapshot restore.

`lfoN_amplitude` uses the same amplitude response profiles and takes a depth
of 0–10,000 percent. Its linear gain is `depth / 100 * signal` and multiplies
with velocity gain and the dB-based volume LFO. Zero depth silences the region.
Deterministic and seeded waveforms can produce signed gain.

With `lfo_depth_response="portable_step"`, plain `lfoN_amplitude_onccK`
controls multiply the authored depth on a single untimed triangle,
parabolic, ramp, or saw, and on timed and composite waveforms with signed
output, including seeded subwaves under `portable_seeded`. Each factor is its
amount (0–10,000 percent) times the normalized CC value. An omitted base or a
zero factor silences the route. The portable profile applies each CC change on
the event frame and keeps oscillator phase. Export preserves the base and the
separate factors.

With `lfo_depth_response="sfizz_callback"`, the depth factors follow their
individual callback CC trajectories. Pinned sfizz fixtures cover two moving
CCs on a signed wave and a delayed, faded composite at 256- and 257-frame
callbacks. The composite uses a smoothed factor and a stepped factor.
Changes continue during note release, including after snapshot restore in
both offline backends and native live playback.

With `filter_response="sfizz_rbj"` and `filter_lfo_response="sfizz_waveforms"`
or `"portable_seeded"`, `lfoN_cutoff` (also spelled `lfoN_cutoff1`) and
`lfoN_cutoff2` apply signed cents to the first and second filter respectively.
The filter needs a supported static cutoff. Each route contributes
`2^(depth * signal / 1200)`, and those ratios multiply with tracking, legacy LFO,
and filter-envelope ratios. If the combined range goes outside the verified
cutoff bounds, the affected filter keeps its static cutoff and each removed
route receives a diagnostic. Other destinations of a shared oscillator can
continue to run.

`lfoN_resonance` (also spelled `lfoN_resonance1`) and `lfoN_resonance2`
use the same profiles for first- and second-filter resonance. Depth is
0–96 dB. The oscillator's signed output modulates Q by
`10^(depth * signal / 20)`. Safaz checks the combined Q range against the
pinned filter's unclamped range of 0.001–1000. An out-of-range Q group
retains static resonance and reports the removed routes. Cutoff and Q can
share an oscillator and are checked independently.

With `lfo_depth_response="portable_step"`, plain `lfoN_resonance_onccK`
(also spelled `lfoN_resonance1_onccK`) and `lfoN_resonance2_onccK`
add the normalized MIDI value times the authored 0–96 dB amount to the
corresponding depth. An omitted depth starts at zero. Each control updates
on its event frame and leaves the shared oscillator phase unchanged. The
profile requires a centered single wave with no delay or fade.

`fillfo_freq` imports fixed frequency from 0 to 20 Hz; `fillfo_depth` imports
signed depth from -1200 to 1200 cents. Both default to zero, which makes the
LFO inactive unless the live rate and depth profiles can advance and scale
it. Both waveforms start at zero rising
after the delay, and the parabolic profile maps the triangle signal `u` to
`u * (2 - abs(u))`. Negative depth inverts its cutoff effect. The cutoff
ratio is `2^(depth * signal / 1200)`, represented
by a positive exponential route. Each new ordinary note-on voice starts its
own oscillator; it runs through release until that voice finishes.

Only the first filter is targeted, following the pinned sfizz legacy
[opcode mapping](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Region.cpp).
LFO, keyboard, and velocity ratios multiply. Bounds cover the full oscillation,
playable keys, and native velocity domain. An individually unsupported LFO
retains valid tracking; a combined out-of-range result diagnoses every active
cutoff route on that filter and retains its static settings. The second filter
remains independent. See the [inheritance fixture](../conformance/filter-lfo.sfz).

Nonzero `fillfo_delay` and `fillfo_fade` compose a phase-offset oscillator and
activation envelope, scaling the signal before cents-to-ratio conversion.
Export recognizes either waveform, delay and fade when it can recreate the
native generator and cutoff routes at the same rate. Re-import with the
original waveform profile and the static filter profile. Controller and
nonordinary note triggers, SFZ 2 LFOs,
and controller/aftertouch modulation remain diagnosed. Malformed or
nonfinite numbers fail explicitly; values outside the verified ranges are
diagnosed without clamping. The [reference findings](../reference_test/findings.md)
record the remaining signed audio residual against pinned sfizz.

Unsupported filter modulation retains its source diagnostic alongside any
accepted static filter. Export writes up to two supported two-pole filters in
serial order after amplitude. Cutoff and resonance must be representable
within the same verified profile and output rate. Other responses, additional
stages remain diagnosed. The [SFZ fixture](../conformance/filters.sfz) and
[native filter settings](../conformance/filters.json) demonstrate inheritance
and the static two-filter mapping without asserting complete playback equivalence.
The [keyboard tracking fixture](../conformance/filter-key-tracking.sfz) covers
inherited tracking, independent centers, and a per-region zero override.

## EQ

Select `eq_response="sfizz_rbj"` on import. The profile covers EQ bands 1
through 3 with `eqN_type=peak` (the default), `lshelf` or `hshelf`,
gain from -96 to 96 dB,
bandwidth from 0.001 to 4 octaves (default 1), and an in-range center
frequency. A zero-gain band leaves the signal unchanged.
Pinned sfizz fills a leading run of zero or omitted frequencies with
50, 500, and 5,000 Hz. A subsequent active band with no positive frequency
retains a diagnostic.

The compiler applies pinned sfizz's DSP limits of 60 dB maximum gain,
0.01 octaves minimum bandwidth, and a digital Q of at least 0.001. It
calculates Q at the declared output rate. The EQ cascade follows amplitude
and the resonant filter cascade.
Export writes explicit frequencies and shelf types. It recovers bandwidth
from native Q at the same rate when the band uses Q.

`eqN_vel2freq` adds Hz and `eqN_vel2gain` adds dB in proportion to note-on
velocity divided by 127. The legacy spellings `eqN_veltofreq` and
`eqN_veltogain` share the same inheritance and override rules. A band with
velocity-driven frequency keeps its bandwidth constant in octaves.
Velocities that would cross a pinned sfizz DSP limit retain a diagnostic
for that route.

With `eq_cc_response="portable_ramp"` and a shared MIDI binding,
`eqN_freq_onccX`, `eqN_gain_onccX`, and `eqN_bw_onccX` add Hz, dB,
and octaves to bands 1 through 3. A controller can activate a band with
zero base gain. The signed depth limits are 20,000 Hz, 96 dB, and
4 octaves. The live width range is 0.01 through 12 octaves. Predefined
and custom curves, held-value steps, controller defaults, and per-part
smoothing use the shared continuous CC profile. A band with live center
or width changes keeps its width in octaves so Q follows the current
settings.

The importer checks the combined range over note velocities and the
controller curves. It retains the static band and already accepted routes
when adding a route would cross the verified DSP bounds. Export writes the
velocity depths, effective controller curves, and smoothing with the
MIDI binding. Held controller values are qualified against pinned sfizz.
The portable ramp updates coefficients per sample in enge.
Select `eq_cc_response="sfizz_callback"` to apply callback timing to
ordinary MIDI controllers for frequency, gain, and bandwidth. Export
preserves the effective curve, step, and smoothing with the MIDI binding.
enge updates filter and EQ coefficients every sample. Pinned sfizz holds
coefficients for 16 frames, so the reference checks compare callback
timing and block RMS during transitions.

`lfoN_eqXfreq`, `lfoN_eqXgain`, and `lfoN_eqXbw` add modulation at the
same destinations. Select `eq_lfo_response="sfizz_waveforms"` for the
portable numbered waveforms, or `"portable_seeded"` for seeded
sample-and-hold. These profiles share the numbered oscillator, including
its phase, subwaves, delay, and fade, when it also drives another supported
destination. The same signed depth limits and combined DSP bounds apply.
Export writes the numbered LFO once with every representable depth.

With `lfo_depth_response="portable_step"`, the plain `_onccK` form of each
numbered EQ depth adds the normalized CC value times the authored amount.
Each destination has its own depth, with zero as the default. The profile
uses a single centered wave with no delay or fade. CC events change the
depth at their event frame and preserve oscillator phase. The importer
checks the combined EQ bounds, including the bandwidth of the moving band.

Pinned sfizz's within-block coefficient smoothing and native pre-amplitude
EQ remain outside the qualified profile.

## Flexible envelopes

With `flex_envelope_response="portable_linear"`, supported destinations
use up to four fixed voice envelopes with
up to eight points indexed from zero. Omitted point times and levels are
zero. Times are 0 through 100 seconds and levels are −1 through 1. The
sustain point defaults to zero and must be followed by at least one release
point. A zero-duration sustain holds its target immediately. The final
release level must be zero. Release
starts from the current level whether the voice was still approaching
sustain or already holding it. Export preserves the points, sustain index,
and shared depths. The portable timing uses continuous segment boundaries.

With `flex_envelope_response="portable_sampled"`, each stage also accepts
`egN_shapeX` in the range −100 through 100. Omitted and zero shapes stay
linear. Positive and negative shapes use the convex and concave sfizz
power laws respectively, with linear interpolation between 128 equally
spaced binary32 knots. Release captures the envelope level at the exact
portable event time. Pinned sfizz advances its stage clock in binary32
and captures the last emitted sample. Export recovers a canonical SFZ
coefficient when a unique effective signed shape recreates all 128
knots. Different source coefficients that round to the same binary32
exponent share the same curve. Nonzero shapes that round to a unit
exponent and tables without a unique matching SFZ shape are diagnosed. enge
verifies shaped amplitude and filter playback and release replay with both
offline backends and native live playback.

One envelope can drive `egN_pitch` and `egN_volume`, both filters'
`egN_cutoff`/`egN_cutoff2` and `egN_resonance`/`egN_resonance2`, and
`egN_eqXfreq`, `egN_eqXgain`, and `egN_eqXbw`. Pitch and cutoff depths are
in cents. Volume and resonance are in dB, and the EQ depths use Hz, dB,
and octaves respectively. Filters and EQ use their existing response
profiles and combined modulation bounds. `egN_amplitude` multiplies gain by
the envelope level times its signed percentage depth, independently of the
voice amplitude envelope. Bipolar levels and negative depths preserve their
sign through fixed held and release stages. A zero amplitude depth explicitly
mutes the route's voice.

The fixed-stage profiles also round-trip `egN_<destination>_onccK`
with a shared MIDI binding on ordinary note-on regions. Each 7-bit CC adds
its depth to the destination's authored depth, except for
`egN_amplitude`, where the CC contributes a nonnegative multiplicative
percentage. An omitted base depth is zero, so an amplitude CC alone leaves
the voice silent. Controller updates begin at the event frame and continue
through release. Filter and EQ routes still have to fit their combined
modulation bounds.

`_curveccK` selects built-in or authored curves. With positive CC depth,
`_stepccK` truncates the depth at each MIDI value toward zero in the
destination's units. With nonpositive CC depth, the step is ignored. The
portable route interpolates between the resulting MIDI values.
`_smoothccK` ramps the normalized controller input over the specified whole
milliseconds before mapping it to depth. Pinned sfizz smooths the mapped
result with the player's block timing. Export writes an equivalent
128-point curve for stepped depths and other shapes that need a table.
Amplitude curve factors must stay nonnegative. A named stage-controlled
envelope can use signed live depth on pitch, volume, spatial, filter, and
EQ destinations. The depth scales the route input and leaves the captured
stage levels unipolar. Plain
`_oncc129` and `_oncc130` depth controls follow channel and key pressure
under the fixed-stage profiles. The portable key-pressure control follows
the triggering key at the event frame. Pinned sfizz can share the value
from the first requesting voice across a render block.

The sfizz extension `egN_ampeg` replaces the voice amplitude envelope.
The lowest enabled index wins. The flag accepts on/off and integer
booleans. The selected envelope uses the same fixed stages, with
nonnegative levels, and ends the voice when its release finishes. Legacy
`ampeg_*` stages and their velocity modifiers do not apply to a successful
replacement. Export can share an envelope index with its other modulation
destinations. For ordinary note-on voices, the same stages govern note,
pedal, and choke release. A flexible envelope keeps its own release under
fast, normal, and timed choking. Export writes normal choking
for flexible-envelope victims. A triggering group can still choke
conventional fast-choke victims immediately.

With `flex_envelope_response="portable_stage_entry"`, an ordinary note-on
region can use `egN_timeX_onccN` and `egN_levelX_onccN` with a shared MIDI
channel binding. The controlled envelope can replace the amplitude envelope
or drive one or more modulation destinations. A segment captures
its normalized part controls at entry and adds the specified seconds
and level depths to its authored duration and target. Fixed linear and
sampled shapes apply to the resulting segment. All control combinations
must produce nonnegative durations, targets in [0, 1], and a final release
target of zero. Export writes canonical `_onccN` declarations when the
envelope and MIDI binding are representable. Each voice captures a named
envelope once per stage and shares its output across the destination routes.
Named envelope release starts from the generator's own current level, and the
amplitude envelope governs the voice's lifetime.

The portable clock reads controls at the exact stage boundary. Pinned
sfizz's fixed stage-entry path can read the callback-start value when a
CC changes earlier in the same callback.

With `flex_envelope_response="portable_dynamic"` and `egN_dynamic=1`, the
active stage also refreshes on a 16-frame grid measured from voice onset,
including during release. The envelope retains the stage entry level and
elapsed time. A shortened positive duration that has elapsed advances
from the last emitted level. A duration of zero applies the refreshed
target before advancing. Note-off captures the last emitted level before
refreshing the stage it leaves. The grid survives render partitioning and
snapshot restore. Pinned sfizz restarts the grid with each callback.
Export writes `egN_dynamic=1` on dynamic controlled envelopes. With no
stage control depths, safaz can use fixed stages and omit the flag.

With `flex_envelope_response="sfizz_callback"`, the same bounded CC stage
controls use pinned sfizz callback timing. This profile covers both fixed
stage capture and `egN_dynamic=1`. Every callback must supply its complete
ordered action batch. A refresh can read a CC scheduled later in that
callback. Both enge offline backends accept the callback's exclusive end
frame and the control-to-MIDI-number map from the performance binding.
To restore inside a callback, preserve the sampler snapshot and continue
with its queued actions. Export uses SFZ envelope declarations.
Select `sfizz_callback` again on reimport to recover the timing profile.

For native live, supply the same control map to enge's `PersistentSampler`.
Each call to `NativeLiveEngine.advance_into` defines one callback. A live
snapshot preserves the envelope and carried controls at callback boundaries.

The callback profile also maps ordinary 7-bit destination-depth CCs through
their built-in or custom curves before interpolating within the callback.
Steps divide the interpolation into held levels. A positive authored depth
normalizes the step, and negative depths use continuous interpolation.
Smoothing follows interpolation on groups of up to 16 frames from the
callback start. Shared controller trajectories advance through callbacks
without sounding voices. Depth CCs use the same callback bounds and
snapshot rules as stage controls. They carry their curves in the score and
need a controller-number map only when the instrument also uses stage controls.
Export writes the effective curve, step, and smoothing opcodes. Reimport
with `sfizz_callback` for the same timing. The portable profiles apply
event-time input ramps before mapping the depth.

With `sfizz_callback`, envelope depth `oncc129` applies the same interpolation,
stepping, and smoothing to raw channel pressure. sfizz bypasses the authored
curve for pressure events but uses its zero-pressure value to initialize the
smoother. safaz stores that initial value separately from the pressure curve.
The smoother advances through silent callbacks before the first note. Export
writes a curve with the same initial value and retains the effective step and
smoothing. Select both `flex_envelope_response="sfizz_callback"` and
`direct_key_pressure_response="sfizz_callback"` to apply the shared sfizz
callback source to envelope depth `oncc130`. When the curve, normalized step,
and smoothing match, a direct route and an envelope depth can share the
same pressure source across voices. Pass
`direct_key_pressure_response="sfizz_callback"` to export the callback
curve, step, and smoothing. The other import profile combinations keep
plain polyphonic pressure key-local.

Combined amplitude replacement and modulation on one stage-controlled
envelope, and stage bindings outside ordinary 7-bit CCs, retain diagnostics.

## Timed chokes

`off_time` selects timed choking for a victim declared with `off_by`.
A later `off_mode` can override that choice. Explicit `off_mode=time`
uses the last declared `off_time`, or 0.006 seconds if it is omitted.
For a conventional amplitude envelope, safaz preserves sfizz's captured
release when both positive times resolve to the same duration after the
0.006-second minimum and the release has no velocity time modifier.
With the default profile, export expresses this as `off_mode=normal` and
a zero timed release retains a diagnostic.

With `timed_choke_response="portable_fade"`, positive times up to 100
seconds use a linear fade to silence. The fade starts when the choking
region triggers and playback continues along its current traversal during
the fade. Use the same profile for export and re-import. Pinned sfizz
uses an exponential amplitude release and releases sample traversal.
Flexible-envelope victims keep their authored release in either profile.

With `timed_choke_response="portable_captured"`, independent timed chokes
capture the current amplitude and override the first exponential release
stage. Positive values retain the 6 ms minimum. Zero skips the exponential
and enters the 50 ms linear tail. Fast choking uses the 6 ms release and
normal choking uses the authored release. SFZ declaration order determines
which mode applies. Export with the same profile writes the time override
as `off_time`. Flexible-envelope victims retain their authored release.
Playback requires a consumer that supports the uFor captured choke release.
enge outputs the captured level on the choking frame. The pinned sfizz
envelope applies its first release decrement on that frame.

## Amplifier envelope velocity

The `ampeg_vel2delay`, `ampeg_vel2attack`, `ampeg_vel2hold`,
`ampeg_vel2decay` and `ampeg_vel2release` routes round-trip when their
linear velocity domains and time bounds match the original envelope.
Release targets the exponential time constant before the positive release
floor. Export recovers its seconds value from the native base and delta.

## Filter envelopes

`filter_envelope_response="portable_exponential"`, together with
`filter_response="sfizz_rbj"`, accepts first-filter `fileg_delay`, `fileg_attack`,
`fileg_hold`, `fileg_decay`, `fileg_release`, `fileg_start`, `fileg_sustain` and
`fileg_depth`. Defaults are zero except sustain (100 percent) and release
(0.001 seconds). Times are 0–100 seconds, levels 0–100 percent, and signed depth
is -12000–12000 cents. Zero depth is inactive. Unsupported triggers and richer
modifiers retain diagnostics.

Delay and hold truncate to output frames. Attack has constant unit slope,
so its duration is `attack * (1-start)`. Positive decay/release times use
`max(time, 0.006)/9` as the exponential time constant. Decay approaches zero
until `min(1, sustain+0.001)`, then settles to sustain over 50 ms. Zero decay
jumps directly to sustain. Sustain at or below 0.0032 runs freely into release.
Release approaches `1e-4`, then fades to zero with a 50 ms nominal duration
and a `1e-4` minimum transition-distance rule; zero release retains that fade.

Crossings are continuous and derived durations round once to nearest nanoseconds
before frame conversion. They do not reproduce sfizz's advance-before-output,
previous-sample release capture or block-observed decay threshold. This explicit
convention must not be described as exact sfizz envelope equivalence.

The voice-scoped named Envelope follows the voice release gate. Its cutoff ratio
is `2**(depth * value / 1200)`. Keyboard, velocity, LFO and envelope ratios
multiply. An out-of-range combined cutoff diagnoses every active first-filter
route and retains its static settings. The second filter remains independent.
Export writes `fileg_*` for a single voice-release envelope that shapes the first
filter and can be rebuilt by the importer. Re-import with `sfizz_rbj`,
`portable_exponential` and the same output rate. Delay and hold use canonical
decimal values in the original frame buckets. Positive decay times below the
floor export at the floor, and attack from 100 percent exports as zero because
its native duration is zero. A shape, route, or combination that cannot be
recreated retains a diagnostic. See the
[design and audit](filter-envelope-design.md) and
[qualification findings](../reference_test/findings.md).

Regenerate the support catalog with
`uv run --no-editable python doc/generate-support.py`.

## Performance bindings

For program-selected instruments, request a MIDI binding and pass the returned
binding to export. `loprog` and `hiprog` are inclusive, defaulting to 0 and
127. The part starts on program 0. For example, `hiprog=0` selects the first
layer at startup and `loprog=1 hiprog=1` selects another after Program Change
1. The binding delivers the program number divided by 127 to the part's
`program` control. All bound channels share that part's latest value.

SFZ import can return a `ufor.performance_binding.PerformanceBindingScore`
alongside the instrument when the caller supplies
`safaz.model.SfzMidiBindingRequest` with the destination instrument reference,
part, and repeated-key release rule. The import maps SFZ's shared inclusive
`lochan`/`hichan` range, the standard sustain pedal CC 64, and the CCs used by
`loccN`/`hiccN` note-on conditions. Those conditions become inclusive native
control ranges; a missing CC begins at the declared control default of zero.
Without a request, channel opcodes and controller conditions remain
source-located diagnostics. Different channel ranges in
different regions cannot be represented by one instrument-level MIDI channel
filter, so they also remain diagnostics rather than being silently merged.

`<control> set_ccN` imports an initial MIDI CC value (integer 0 through 127)
as a named-control default divided by 127; CC numbers must also be 0 through
127. CC 64 initializes `sustain`. Controllers declared only by `set_ccN` are
also declared and included in the requested MIDI binding. Initial values apply
independently to each part until overridden by an explicit native control event.
They do not send MIDI messages or synthesize controller-triggered voices.
Hosts carrying controller state across instrument loads must emit that state
explicitly.

Without a MIDI binding request, or with mixed per-region channel ranges, initial
values are retained with source-located binding diagnostics. Repeated identical
values are accepted across `<control>` sections. Conflicting values diagnose
every declaration and leave the controller at its existing default rather than
choosing a value. Declarations outside `<control>` are diagnosed and omitted.
Pass the corresponding `PerformanceBindingScore` as
`write(score, midi_binding=...)` to export the shared channel range,
7-bit initial values, note-on controller conditions and the verified
pitch-bend curve. One contiguous channel range and unscaled inputs are
required. Without the binding, named controls retain diagnostics.

Use `pitch_bend_response="sfizz_symmetric"` for unsmoothed bend or
`"portable_ramp"` for `bend_smooth` from 0 to 65535 milliseconds.
The portable profile linearly ramps wheel position from its current value to the
new target, independently in each part. Each region applies its signed
`bend_up` and `bend_down` depths to the ramped position. Pinned sfizz first
converts wheel position to cents and smooths its block-interpolated pitch
envelope. Export preserves the portable ramp duration in `bend_smooth`.
With `bend_step` greater than one cent, the portable profile truncates the
resolved cents toward zero to a multiple of the step. This matches the
held levels in pinned sfizz. Portable changes occur at the wheel-position
thresholds. sfizz spaces steps within its render block. Export recovers
an SFZ bend range that reproduces the quantized curve, including when
several authored ranges produce the same held values.

## Live pitch and volume CC modulation

`pitch_cc_response="portable_ramp"` maps `pitch_onccN` and the legacy
`pitch_ccN` and `tune_ccN` spellings to signed pitch depths of −12000 to
12000 cents. It requires the shared MIDI binding. Multiple controller
contributions add to tuning, pitch bend, and pitch LFOs.

`pitch_curveccN` selects one of the seven predefined sfizz curves or a
custom `<curve>` table with `v000` through `v127` points. Sparse tables
interpolate linearly and default to 0 and 1 at the endpoints. Implicit table
indices start at 7. An explicit `curve_index` can replace a predefined curve
and switches the remaining declarations to explicit indexing. An undefined
index uses the unipolar linear curve.

`pitch_smoothccN` applies
a part-local ramp to the controller before evaluating its curve. Held values
follow sfizz; the portable transition is independent of renderer block size.
Explicit `set_ccN` values override the implicit controller defaults. An
uninitialized pitch CC starts at zero except for CC 7, 10, and 11, which use
100/127, 0.5, and 1 respectively. Export preserves the effective curve, depth,
duration, and MIDI controller. It writes custom tables with explicit indices
and shares identical tables across regions.

Select `pitch_cc_response="sfizz_callback"` for direct pitch controlled by
ordinary MIDI CCs 0 through 127. Each callback resolves the individual CC
curves, steps, and smoothing before adding the resulting pitch changes in
cents. The trajectory continues through note release. Export with the MIDI
binding preserves the effective timing settings and controller curve.

`volume_cc_response="portable_ramp"` maps `volume_onccN` and its legacy
`gain_ccN` spelling to depths from −144 to +48 dB. The same MIDI defaults,
custom tables, predefined curves, and per-part smoothing apply. Contributions
add in dB and multiply velocity gain, crossfades, and other amplitude routes.
The portable ramp interpolates the volume curve in dB before converting to
linear gain. Export preserves representable curves and smoothing times.

Select `volume_cc_response="sfizz_callback"` for ordinary MIDI controllers
0 through 127 whose changes should follow the render callback schedule.
It resolves each controller's curve, step interpolation, and smoothing
before applying its dB contribution. Export with the MIDI binding preserves
those settings. Negative depth keeps the unstepped curve, as in sfizz.

`amplitude_cc_response="portable_ramp"` maps sfizz's `amplitude_onccN`
and `amplitude_ccN` to signed linear gain. It accepts depths from −10000
to 10000 percent and uses the same MIDI defaults, controller curves, and
part-local smoothing. Each route multiplies the other gain terms, including
dB volume CC routes. An explicit zero depth gives zero gain.
`amplitude_stepccN` truncates effective held levels toward zero in percent
before conversion to gain, for positive depths. Negative depths keep the
unstepped curve. Export preserves the effective curve and smoothing with the
MIDI binding.

Select `amplitude_cc_response="sfizz_callback"` to apply callback timing to
ordinary MIDI controllers 0 through 127 on direct amplitude. Each part uses
the carried MIDI value, the authored curve, and the callback's controller
events to build the gain trajectory. Positive depths support callback step
interpolation, and negative depths stay continuous. Smoothing runs on the
controller trajectory before the signed gain is applied. Export with the
MIDI binding preserves the effective curve, step, and smoothing.
The callback profiles reproduce the pinned arm64 build's binary32 ramp
endpoints and the resulting smoother retarget at a callback boundary.
Ordinary MIDI controllers use the pinned build's 128-knot tables for
predefined curves 0 through 3. The bipolar amplitude and legacy LFO depth
fixtures verify both the retarget and the surrounding callbacks.

Under the portable ramp profiles, `pitch_stepccN` and `volume_stepccN`
truncate the 128 held MIDI levels toward zero to a multiple of the step in
cents or dB. As in pinned sfizz, the step
applies only when the modulation depth is positive. The portable ramp
interpolates those resolved levels in cents or dB. Export writes the
effective curve table so re-import preserves both the held levels and the
portable ramp. Pinned sfizz distributes steps within the render block.

`pan_cc_response="portable_ramp"` maps `pan_onccN` and `pan_ccN` to mono
pan or stereo input balance. Both can use a selected pair with
`output_response="stereo_pairs"`. Depths from −200 to 200 percent add to the static pan.
The sfizz pan law saturates the sum at −100 and 100 percent.
CC curves, steps in percent, and per-part smoothing use the same portable
rules. Held levels agree with pinned sfizz. Export preserves the effective
curve and smoothing with the MIDI binding.

The same profile maps `width_onccN` and `width_ccN` to stereo width,
and `position_onccN` and `position_ccN` to stereo output position. Each
accepts a static base, depths from −200 to 200 percent, and the same predefined
or custom curves, steps and smoothing. Stereo sources can combine all three
stages on one pair. Processing applies input balance first, then width mixing,
then output position. Each stage saturates its own sum at ±100 percent.

Select `pan_cc_response="sfizz_callback"` to apply callback timing to
ordinary MIDI CCs 0 through 127 on any of these stages. The controller curve,
steps, and smoothing determine the per-frame contribution before each stage
saturates. Export with the MIDI binding preserves the effective timing
settings and the selected output pair.

`pan_lfo_response="sfizz_waveforms"` maps numbered `lfoN_pan` to the same
mono pan or stereo balance, and maps `lfoN_width` and `lfoN_position` to
the other two stereo stages. The LFO can share its waveform and timing with
other destinations. Plain depth CCs and fixed beat periods follow the same
profiles as pan. Delay and fade apply before adding the waveform's
contribution. `portable_seeded` also accepts the shared seeded sample-and-hold
waveform. Export retains the numbered LFO and its destinations.

`flex_envelope_response="portable_linear"` also maps `egN_pan` to mono
pan or stereo balance, and `egN_width` and `egN_position` to the other two
stereo stages. The envelope follows voice release, and export retains its stage times,
levels, and depth. The release comparison allows for sfizz's pan lookup
quantization.

`filter_cc_response="portable_ramp"` maps `cutoff_onccN`,
`cutoff2_onccN`, `resonance_onccN`, and `resonance2_onccN` with
`filter_response="sfizz_rbj"`. Cutoff depths range from −12000 to 12000 cents.
Resonance depths range from 0 to 96 dB and scale the filter's Q. The same
predefined and custom curves, steps, and smoothing apply. All routes for a
destination multiply, including any key or velocity tracking, filter
envelope, or LFO. If their combined range exceeds the verified bounds,
safaz retains the static setting and diagnoses the affected routes.
Export preserves the effective CC curve and ramp with a MIDI binding.
`filter_cc_response="sfizz_callback"` applies the callback trajectory to
ordinary MIDI controllers 0 through 127 on both filters. Cutoff changes
map from cents and resonance changes map from dB after step interpolation
and smoothing. Export preserves the same settings with the MIDI binding.

`filter_pressure_response="portable_step"` maps `cutoff_chanaft` and
`cutoff2_chanaft` with `filter_response="sfizz_rbj"` and the shared MIDI
binding. The default pressure is zero. A value of 127 applies the full
declared cutoff depth, from −12000 to 12000 cents, and intermediate
values scale that depth linearly in cents. The routes multiply with
other cutoff modifiers and share their bounds. The portable profile
applies each change at its event frame. Pinned sfizz interpolates pressure
within the render block. Held levels agree on both enge backends, and
the MIDI binding lets export preserve the cutoff depths.
`cutoff_polyaft` and `cutoff2_polyaft` use the same profile with
polyphonic pressure. Each voice reads pressure for its part and key.
Pressure received before note-on sets the initial cutoff, and later
changes affect held voices and release tails.

## Live CC layer crossfades

`xfin_loccN`/`xfin_hiccN` and `xfout_loccN`/`xfout_hiccN` can
round-trip with `cc_crossfade_response="portable_ramp"` and the shared
MIDI binding. Import requires `xf_cccurve=gain` and two explicit,
strictly increasing 7-bit endpoints for each fade. Controllers used only by
a fade are included in the binding. CC 64 uses the sustain control.

The portable profile ramps each part-local control over 5 ms, maps it to
linear gain across the fade interval, and multiplies the active fade
weights. A silent layer still starts and responds to subsequent CC values.
Initial values come from the named-control defaults, including any
`set_ccN` declarations. The pinned sfizz player smooths the combined gain
after applying its crossfade curves. Its default `power` curve uses
square roots. This profile diagnoses power fades and missing or degenerate ranges.

Export requires a matching MIDI binding and the same explicit profile.
Native fades with other smoothing, curve, scope, or endpoint values retain
diagnostics.

Select `cc_crossfade_response="sfizz_endpoints"` for pinned sfizz's held MIDI
gains. Omitted incoming bounds default to 0, and omitted outgoing bounds default
to 127. An upper endpoint of 127 reaches its final gain at CC 126. A degenerate
incoming range switches on at its lower bound. A degenerate outgoing range
stays at unity. Both `gain` and the default `power` law are supported.

This profile uses the same 5 ms part-local input ramp. It evaluates square-root
gains at the 7-bit MIDI levels and linearly interpolates between those gains
while the control moves. Each fade multiplies the other voice gain factors.
Export with `sfizz_endpoints` writes bounds that reconstruct the effective fade.
Pinned sfizz's block-dependent gain smoothing remains a separate playback behavior.

## Held and previous-note conditions

`sw_down` requires a physically pressed key and `sw_up` requires a physically
released key. They combine independently with each other and sticky `sw_last`;
all conditions on a region must pass. A shared `sw_lokey`/`sw_hikey` range is
required and consumed. Missing or inconsistent ranges and switch keys outside
the range are not approximated. Overlapping presses are tracked by trigger ID,
and sustain does not keep a key physically pressed. The native state updates
before selection and changing a switch does not alter existing voices.

`sw_previous` selects by the previous note-on in the part, including consumed
switches and unmatched notes. Selection precedes the history update. History
starts empty and survives note releases and silence. Export writes one shared contiguous
range for consumed latched switches. Each sticky articulation must have one
switch key and appear in an exported region. A note-on region can export one
pressed condition, one released condition and one previous key.

## Aftertouch conditions

`lochanaft` and `hichanaft` select regions using the latest MIDI 1 channel
pressure on the part. With an explicit MIDI binding request, safaz adds a
separate unipolar control named `channel-pressure`. Its initial value is
zero. Bounds are inclusive integers from 0 through 127. Missing lower and
upper bounds default to 0 and 127 respectively. Export requires the MIDI
binding and writes both bounds.

Note-on regions read pressure as they start. Release regions require the
corresponding release history profile below. With `sfizz_note_off`, a
logical release uses the pressure at physical note-off even if sustain
delays playback. The pinned sfizz comparison uses the
[MIDI pressure probe](../reference_test/envelope_probe/README.md#channel-pressure).

`lopolyaft` and `hipolyaft` read MIDI 1 polyphonic pressure for the
triggering key in its part. They use the same inclusive 7-bit bounds,
defaults, and release profiles. Pressure starts at zero for each key and
can arrive before note-on. The binding enables polyphonic pressure
explicitly. Export writes both bounds with that binding enabled.

Plain `pitch_oncc129`, `volume_oncc129`, `amplitude_oncc129`, and
`pan_oncc129` use the shared MIDI 1 channel pressure binding. Each uses
its existing `portable_ramp` profile, including the sample and routing
requirements of the pan profile. At pressure zero, pitch and pan add zero,
volume contributes unity gain, and amplitude multiplies by zero. At 127 each
uses the full authored depth. Export writes the extended CC129 spellings.
Curve, step, and smoothing modifiers on CC129 remain diagnosed.

`direct_key_pressure_response="portable_step"` admits `*_oncc130`
for the same four targets, with each target's existing `portable_ramp` profile
and a shared MIDI binding. Ordinary note-on regions start from the latest
pressure for their part and key, which defaults to zero. Later events retarget
all matching voices at the event frame, including release tails.
`*_smoothcc130` sets the duration of a linear pressure ramp before mapping.
`*_curvecc130` uses the ordinary controller curves and `*_stepcc130` quantizes
the mapped values on the MIDI pressure grid for positive depths. Export
requires the same explicit profile and may write a custom curve for the
effective stepped mapping. Pinned sfizz caches CC130 from the first voice
requesting it in each render block and can share that value across keys.
The default profile diagnoses those routes.

`direct_key_pressure_response="sfizz_callback"` imports and exports those
same four CC130 destinations with callback timing. The first requesting
voice in reusable slot order selects the key for each part, curve index,
normalized step, and smoothing duration. Its final queued pressure for the
callback is mapped and quantized before smoothing. The first requester can
change the signal before its own onset inside that callback. Use the same
profile for export. A zero-depth route keeps its place in source selection.
Custom curves at indices 7 through 255 retain their identities, including
distinct indices with equal values. Overrides of built-in curves move to free
custom indices when possible. Overrides of curve 1 or 4 also affect sfizz's
implicit MIDI pan or gain. safaz diagnoses that effect when CC10 or CC7 and
CC11, respectively, still use the implicit routes.

## Release conditions

`release_key_response="sfizz_live"` enables `loccN`/`hiccN`,
`sw_previous`, and held switch conditions on `trigger=release_key`.
The region reads the controller values and switch state at physical
note-off, even while sustain is held. The played note can start a physical
release region without a matching attack region. Previous-note history
includes note-ons after the released note started. `sw_down` or `sw_up` can share
the region with `sw_previous`. Combining `sw_down`, `sw_up`, and
`sw_last` updates a single region latch. A physical edge takes precedence
over a sticky change on the same event. A sparse sticky range also needs
`controller_trigger_response="sfizz_changes"`. Use the same profiles for
export.

`logical_release_response="sfizz_note_off"` enables the same conditions on
`trigger=release`. uFor records eligible regions for each trigger at physical
note-off. Sustain can delay playback until pedal-up, and later changes to
controllers, held switches or previous-note history leave that selection intact.
Use this profile for both import and export. The logical-release reference
fixtures cover matching attack voices and distinct played keys. With this
profile, `rt_dead=on` allows a release region to sound when its note never
started an attack. It still uses the authored release conditions and waits
for pedal-up when sustain holds the note. Export preserves `rt_dead=on`.

`logical_release_response="sfizz_callback"` also imports and exports the
callback attack check for `rt_dead=off` and omitted `rt_dead`. A release
needs an allocated note-on voice in its part whose key and velocity match
the release region. `rt_dead=on` bypasses that check. For offline or live
playback, prepare each host callback with enge's `prepare_trace_window` and
pass the sampler's `callback_voices()` at its start. Save the trace
checkpoint alongside the renderer snapshot. Match the reference callback
schedule when comparing release timing. Attack lifetime also depends on the
selected sample-end profile and the renderer's release envelope.
The callback profile applies note-off to all attack voices on the released
key in its part. One-shots continue playing, and an attack held by sustain
or captured by sostenuto waits for its own pedal conditions to clear. The
MIDI binding still pairs notes by trigger for release-layer selection.
An eligible immediate release dispatches its group chokes at note-off.
When sustain delays the release, the voice starts at pedal-up without
dispatching its group chokes. The callback profile preserves this rule
alongside the selected timed choke profile.
Under the callback profile, a note-triggered group choke can also start
release layers for the choked attack's key and velocity. `trigger=release_key`
starts at the choke. `trigger=release` still obeys its attack check and pedal
state. The physical key stays held, so its later note-off still dispatches
release layers normally. Controller-triggered chokes skip this dispatch.

`sostenuto_response="sfizz_default"` adds the default sostenuto pedal to
`sfizz_callback` with a shared MIDI binding. CC66 captures attacks already
started and separately captures release regions' pressed keys. CC64 and
CC66 use the pinned player's threshold of MIDI value 1. Pedal-up can start
a captured release while its key is still held. If sustain is already down,
the captured release waits for sustain to come up. Checkpoints retain both
captures and transferred releases. The profile also accepts shared
`sustain_cc`, `sustain_lo`, `sostenuto_cc` and `sostenuto_lo`, and explicit
`on` for both switches. Thresholds must be greater than zero and at most
127. Export writes the first 7-bit CC value that reaches each authored
threshold in pinned sfizz. The pedals use distinct CCs from
0–119, excluding CC7, CC10 and CC11, and their settings must agree across
all regions. Disabled pedals and conflicting region settings produce
source-located diagnostics. Use the same profile for export.

`release_velocity_response="sfizz_latest_key"` uses the latest note-on
velocity for the released key in its part. Physical note-off captures the
velocity for region selection and playback, including tails delayed by
sustain. The MIDI binding still pairs note-offs by its declared `oldest` or
`newest` policy. The default `paired_onset` uses the matched onset's velocity.
Use the same velocity profile for export. The pinned sfizz fixture checks
overlapping presses with separate velocity layers.

## Controller-triggered regions

`on_loccN`/`on_hiccN` and their `start_loccN`/`start_hiccN` aliases use
inclusive ranges on 7-bit CCs. The `sfizz_changes` profile also accepts 129
for MIDI channel pressure and 128 for the nonnegative half of the MIDI pitch
wheel. The pitch-wheel trigger accepts explicit `bend_up=0` and
`bend_down=0` with omitted bend smoothing and step opcodes. With
`pitch_bend_response="sfizz_symmetric"` and an explicit bend range, a
wheel-started voice follows unsmoothed pitch bend through playback. The
same region can use `pitch_bend_response="portable_ramp"` for stepped or
smoothed bend. Smoothing affects the pitch of sounding voices. The
trigger reads the raw incoming wheel position and its upper limit includes the
14-bit positions below the next 7-bit step. Both inputs use
their dedicated MIDI bindings and the same range, changed-value, and sequence
rules. Controller 130 uses the polyphonic pressure binding and requires a
playable key range. A pressure message must match that key range and the
trigger range. Every matching message can start a voice, including repeated
values. Pressure starts use the region's pitch center and share its sequence
with mapped notes and ordinary controllers. The default `portable_message`
profile imports one triggering CC per region with both endpoints explicitly
assigned.
The `sfizz_changes` profile accepts several triggering CCs per region and
defaults an omitted lower or upper endpoint to 0 or 127. Either range can
start the region when its CC value changes. Controller-only regions require
`key=-1`, `loop_mode=one_shot`, `pitch_keytrack=0`, and `amp_veltrack=0`,
with no other note-dependent processing, selection, or explicit `trigger`
declaration. Ordinary `loccN`/`hiccN` conditions
use the updated part-control values. Uncertain combinations are located
diagnostics, and their regions are omitted rather than becoming note regions.
The registry keeps controller triggers classified as `controller_binding`.

Under `portable_message`, every matching part-scoped control message starts a
voice, including repeated identical values. Under `sfizz_changes`, repeats
compare with the last value for that CC in the part, including a message
blocked by an ordinary condition. Before the first message, comparison uses
the initial default. Initial defaults do not trigger voices. The native trigger
rule records the region's pitch-center frequency and unit velocity, which do
not influence note-independent processing. It creates no note key or note
identity, and does not update physical presses, previous-note history, or
note-on sequence counters. Voices finish naturally; existing chokes and voice
limits can retire them. Note release, sustain, and leaving the controller range
do not release them. The binding request and shared channel-range requirements
match other imported controller conditions. With that binding, export
round-trips the note-independent one-shot using the same profile.
With `sfizz_changes`, an attack region using explicit `one_shot`,
`no_loop`, `loop_continuous`, or `loop_sustain` can start from either
its note mapping or its controller ranges.
In `no_loop`, note-off releases the note-started voice. A controller
start has no note to release and continues to the end of the sample.
With a loop, the controller-started voice stays in the loop when the matching
note is released. A finite `loop_count` still limits wrapping. The loop
must follow the sample's playback direction. Reverse loops require
`reverse_coordinates="sfizz_stream"`.
The note start uses
the played note and velocity. The controller start has no note identity
and uses the region's pitch center and unity velocity gain. Mixed starts
support disabled velocity gain or a note velocity curve, and either fixed
pitch or ordinary 100-cent tracking.
An explicit bend range under either bend profile also applies to voices
started by ordinary CC or pressure. Those voices follow the wheel while
they sound.
`amp_veltrack` and custom `amp_velcurve_N` points can shape the note gain.
Export preserves the resulting 7-bit curve independently of controller gain.
With `sfizz_changes`, mixed and controller-only regions can use
`sw_last`, `sw_down`, and `sw_up` gates in the shared consumed switch
range. Together they update one latch per region and part. A physical key
edge wins over a sticky switch on the same event. When both held switches
use the same key, `sw_down` wins. A key in the shared range without a sticky
assignment preserves the current articulation. Press and release edges on
that key still update a held switch. A controller start can also test
`sw_previous`. It reads the
latest note-on in the part, even if the note did not start a voice, and
note-off does not clear the history. `sw_lolast` and `sw_hilast` select
every sticky key in an inclusive interval and take precedence over `sw_last`.
A single endpoint initializes both bounds. Use the same shared switch range
for every region. Controller and release regions that combine sticky and
held switches require a single sticky key. A mixed region can have
key and velocity fade bounds outside its note mapping. Key fades default
omitted incoming bounds to 0 and outgoing bounds to 127. An incoming key
step starts at its lower bound and exports as a one-key interval. A reversed
outgoing key interval uses sfizz's wrapped 8-bit span. A degenerate outgoing
fade has unity gain. Incoming velocity fades default
omitted bounds to zero and step at the lower bound when the bounds coincide
or are reversed. An omitted outgoing upper velocity bound and an explicit
127 both use a portable zero-gain endpoint at approximately velocity 126.
With a lower bound of 126 or 127 the fade stays at unity.
The linear `gain` curve or the default square-root `power` curve
applies only at note onset. The `sfizz_endpoints` CC crossfade profile
applies the same live gain to note and controller starts. The fade changes
gain while the voice sounds and does not change trigger eligibility.
Triggers above extended CC 130 have no MIDI binding. Pinned sfizz does
not dispatch controller starts when MIDI notes update its note-derived
controller state.

## Sequence counters

For note-only slots, SFZ import reports `seq_length` and `seq_position` as
unsupported by default. Callers must request `sequence_counter='all_note_ons'`.
That rule advances once for every note-on in the part, even when no slot is
eligible. Export writes the corresponding opcodes and retains the
player-dependent diagnostic unless the caller selects
`sequence_counter='all_note_ons'`. Re-import with the same profile.

Under `sfizz_changes`, a sequenced controller-enabled region has its own
position per part. Mapped note-ons and in-range controller messages advance
that same position, including unchanged messages that cannot start a voice.
Re-import and export controller sequences with `sfizz_changes`.

With `variation_response="portable_seeded"`, controller-enabled regions
can also use `lorand` and `hirand`. All regions share the seeded draw for an
event. A failed gate leaves the region's sequence position unchanged for
a controller message. A mapped note-on advances its position before the
gate. The portable seed determines the selected starts independently of
sfizz's random generator.

Numeric group polyphony uses the separately selected
`polyphony_overflow='oldest_immediate'` profile on import and export.
Export recognizes stacked-note pools using oldest replacement and one
shared SFZ group per pool. Groups that could reject simultaneous layers
retain diagnostics. The profile does not select a retirement rule for
other SFZ players.

`polyphony_overflow="oldest_release"` selects authored envelope release
for an evicted layer. Use it with numeric groups containing only
`trigger=release` layers or only `trigger=release_key` layers. All members
must use effective `off_mode=normal` and be free of group chokes. Export
writes that mode on each pooled member. A fading victim leaves the pool
when its replacement starts, so another replacement can retire the next
member while the first tail is still audible. The reference fixtures
qualify a one-voice pool at note-off and sustain-up, including live replay.

Repeated-note limits use `note_polyphony_response="portable_release"` on
import and export. A numeric group shares one limit from 1 through 256 and
one mask rule. Omitting `group` means group zero. An onset can select one
region participating in a note pool and can also start unpooled sibling
layers. `note_selfmask` defaults to `on`, which protects louder voices and
selects the quietest eligible victim. `off` selects the oldest voice. Victims
and their sibling layers enter their authored release.

Export assigns numeric groups to the pools. Pass `result.fast_note_pool_slots`
as `fast_note_pool_slots` to `write` to preserve regions whose SFZ cutoff was
explicitly fast or used the SFZ default. Other pooled regions export with
`off_mode=normal`. The native portable profile plays the authored envelope
release in both cases.
Simultaneous pooled layers, mixed limits within a group, non-note triggers
inside a pool, group polyphony, chokes, and explicit custom off modes
retain diagnostics. The reference tests compare surviving audio after the
retirement tails on both enge backends.

## Seeded variation

`read` and `compile_instrument` accept
`variation_response="portable_seeded"` for ordinary note-on regions.
Omitted or zero depths are inactive. Without the explicit profile, nonzero
declarations retain source diagnostics.

| Opcode | Bounds | Native behavior |
| --- | --- | --- |
| `amp_random` | -24 to 24 dB | Uniform gain in dB over the interval from zero to the declared value. |
| `pitch_random` | -12000 to 12000 cents | Uniform tuning shift over the interval from zero to the declared value. |
| `offset_random` | 0 to 2147483647 frames | Inclusive integer offset for forward, unlooped playback that stays inside the slice. |
| `delay_random` | 0 to 100 seconds | Uniform added delay when the maximum total delay is at most 100 seconds and the note-off rule is verified. |

The compiler recenters gain and pitch in the native base settings because the
variation model draws symmetrically around zero. uFor resolves independent
draws using the caller's seed, part, event identity and slot identity. Native
playback uses the resulting voice values. The focused reference regression
checks pending and active sampler snapshot continuation on enge's NumPy
and native offline backends.

Export uses the same explicit `variation_response="portable_seeded"` profile.
It writes representable distributions and chooses authored gain and pitch
endpoints that reconstruct the exact native midpoints. Either signed interval
orientation may produce the same midpoint and range. The default writer
diagnoses nonzero variation, since SFZ carries no seed or shared random
stream. Re-import with safaz and supply the same seed and event identities
to reproduce native draws. Out-of-range windows and base values retain
diagnostics.
One-shot delayed note-off, release regions and controller triggers are outside
this profile.

## Changes to authored documents

Use the [conversion instructions](https://github.com/rec/ufor/blob/main/doc/instrument-format.md#updating-old-declarations).
Move metadata to the common root, replace sample paths with sealed assets and
slice IDs, and declare output clocks/channels. Envelope overrides are complete
segment definitions. Playback overrides use explicit nullable fields so
inheritance survives serialization. Routes use structured targets and declared
source bindings. Unit strings such as `10ms` are authoring input, not native
data: normalize them before constructing uFor models.

This changes instrument documents, not recording descriptors or production
sessions. Creating instruments from edits and hosting playback belong outside
recs; the sampler engine is in enge.
