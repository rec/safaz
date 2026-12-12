# SFZ support

Generated from `safaz.registry` using the [SFZ Format catalog](https://sfzformat.com/opcodes/) at revision `2f933f593895f92dcc2fc78a1ca4110158250272`.

`supported` entries may have value-specific constraints. `asset_metadata` requires measured or verified sample facts. `ambiguous` requires an explicit player-semantics choice. The other classifications are reported as unsupported.

Numeric `polyphony` imports as a group-scoped voice pool using oldest-immediate retirement and a default diagnostic. `polyphony_overflow="oldest_immediate"` accepts that rule. `oldest_release` keeps the evicted layer's normal envelope release for release-only groups with one trigger kind and no chokes. Conflicting limits, legato values, and limits that may reject simultaneous layers remain diagnosed. Export preserves eligible pools with the same explicit retirement profile.

`note_polyphony_response="portable_release"` imports and exports uniform numeric groups with limits from 1 to 256 and one pooled region per onset. `note_selfmask=on` is the default and selects the quietest eligible voice. `off` selects the oldest voice. Victims and their sibling layers enter authored release.

`off_time` preserves a conventional release when its duration matches `ampeg_release`. The explicit `timed_choke_response="portable_fade"` profile round-trips positive durations as linear fades. `timed_choke_response="portable_captured"` maps timed and fast chokes to captured amplitude releases with the victim envelope minimum and tail. Flexible amplitude envelopes keep their authored release.

`generated_source_response="sfizz_fixed_phase"` imports and exports `sample=*sine` and `sample=*silence` on note-on regions. Fixed sine phase accepts zero through one cycle with the pinned half-cycle offset. `generated_source_response="portable_band_limited"` also maps `*tri`/`*triangle`, `*square`, and `*saw` to portable band-limited waves with fixed phase from zero through one cycle. Export spells the triangle `*triangle`. Negative phase selects one seeded phase per periodic voice. `oscillator_multi` from 3 through 9 and `oscillator_detune` select a stereo periodic stack with shared onset phase. `oscillator_detune_onccN` adds common pitch modulation across the stack with the selected pitch CC response. In two-operator ring and frequency modulation, detune CCs shift only the modulator. Modulation-depth CCs multiply the authored depth with the selected amplitude CC response. `generated_source_response="portable_noise"` adds `*noise` and `*gnoise` with seeded per-voice streams. `oscillator_multi` from 3 through 9 selects independent stereo streams for these generators. Generated slots participate in note release and chokes without a file asset. Other waveforms and file traversal remain diagnosed.

Static two-pole `lpf_2p`, `hpf_2p`, `bpf_2p`, and `brf_2p` filters require `filter_response="sfizz_rbj"` to accept the verified sfizz static response. Without that choice, the filter is omitted with a diagnostic. `fil_type`/`cutoff`/`resonance` and their second-filter counterparts map to ordered native filters with Q = 10^(resonance/20). `fil_keytrack`/`fil_keycenter` and their second-filter counterparts map exact integer-key cutoff ratios over each region's playable keys. Tracking is 0-1200 cents per key, with center key 60 by default. `fil_veltrack`/`fil2_veltrack` map exact continuous exponential velocity ratios from -9600 to 9600 cents. Export recognizes exact keyboard and velocity routes on either filter. Keyboard and velocity ratios multiply; an out-of-range combination retains only the static filter. Controller and release-trigger velocity tracking remain diagnosed. Unverified tracking and tracked cutoff outside the verified range retain the static filter with a diagnostic. Declared filters without cutoff, explicit zero, unsupported types, other modulation, and cutoff outside the unclamped native/output-rate bounds remain diagnosed. Accepted static responses use native `filter_order=after_amplitude` to match the sfizz voice pipeline. Export writes up to two supported static filters in this order. Static peaking and shelf EQ require `eq_response="sfizz_rbj"`. Up to three ordered bands use digital octave-bandwidth correction and run after the amplitude envelope and resonant filters. Frequency and gain can latch from velocity. With `eq_cc_response="portable_ramp"` and a MIDI binding, CCs add live frequency, gain, and width within the combined EQ bounds. `eq_cc_response="sfizz_callback"` interpolates ordinary MIDI controllers within each render block. Export preserves effective curves and smoothing. Numbered LFOs can drive the same destinations with `eq_lfo_response="sfizz_waveforms"` or `"portable_seeded"`. With `flex_envelope_response="portable_linear"`, fixed envelope stages can drive EQ, both filters, pitch, volume, pan, and signed amplitude modulation. With `flex_envelope_response="portable_sampled"`, `egN_shapeX` additionally uses the 128 sampled-power knots for that stage. The stage-entry and dynamic profiles support CC control of stage duration and level for amplitude replacement or named envelope modulation. `flex_envelope_response="portable_dynamic"` refreshes `egN_dynamic=1` on a voice-relative 16-frame grid. `flex_envelope_response="sfizz_callback"` uses the declared callback and its queued CC events for fixed and dynamic stage controls. The sfizz extension `egN_ampeg` can replace the voice amplitude envelope for note, pedal, and choke release. Destination depth CCs require a shared MIDI binding and apply through release. Depths add across CCs except for amplitude, where the CC depth is a multiplicative percentage. Built-in and custom CC curves and steps map MIDI values to depths. Portable profiles ramp the input from the event frame before depth mapping. The callback profile transforms ordinary 7-bit CC values before interpolation and applies smoothing in groups of up to 16 frames from the callback start. It exports curves, steps and smoothing. Callback CC129 interpolates raw channel pressure and supports steps and smoothing. A curve can initialize its smoother before the first callback. Plain CC130 depth follows the triggering key. Export recovers representable widths at the same rate. Basic first-filter LFOs additionally require `filter_lfo_response="sfizz_parabolic"` or `"sfizz_triangle"`. Fixed frequency and signed depth use a voice-local waveform starting at zero rising after its delay. Fade scales the signal before cutoff exponentiation. Nonordinary triggers remain diagnosed. Combined cutoff modulation outside bounds retains only the static filter. Export recognizes the verified first-filter waveforms, including delay and fade. First-filter envelopes additionally require `filter_envelope_response="portable_exponential"`: fixed DAHDSR/start and signed depth use captured exponential approaches and terminal fades. The convention uses continuous crossings, rather than sfizz sample/block threshold observation. Combined modulation must stay within cutoff bounds. Only ordinary note-on triggers are supported. Export writes the bounded first-filter envelope if it can recreate the native shape at the same rate, including combinations with supported tracking. Richer modifiers and other cutoff modulation remain diagnosed.

Pitch LFOs require `pitch_lfo_response="sfizz_parabolic"`. Fixed frequency (0-20 Hz), signed depth (-1200 to 1200 cents), delay and fade use the delayed zero-rising parabolic sine approximation. Pitch, key and velocity contributions add in cents. Export recognizes the verified key and velocity routes with or without the pitch LFO. Other triggers remain diagnosed for the LFO.

Amplitude LFOs require `amplitude_lfo_response="sfizz_parabolic"`. Signed depth (-10 to 10 dB) becomes multiplicative gain, including velocity gain. Delay and fade shape the parabolic signal before dB-to-gain conversion. Export recognizes the exact shape with or without a representable velocity gain route. Other triggers remain diagnosed.
The `sfizz_waveforms` option on each LFO response handles explicit sfizz `fillfo_wave`, `pitchlfo_wave` and `amplfo_wave` values 0–7. This includes bipolar triangle, parabolic, ramp and saw, and unipolar pulses. The `portable_seeded` LFO option also accepts wave 12 with initial silence and seeded half-cycle sample-and-hold.
Numbered `lfoN_pitch` and `lfoN_volume` routes use the same explicit waveform choice with an SFZ 2 triangle default, authored phase and fixed timing. `lfoN_cutoff` and `lfoN_cutoff2` target supported static filters with the numbered waveform profile. `lfoN_resonance` and `lfoN_resonance2` map resonance modulation to Q. One oscillator can drive multiple destinations. Plain cutoff depth CCs use `lfoN_cutoff_onccC` or `lfoN_cutoff2_onccC` with `lfo_depth_response="portable_step"`. Up to eight deterministic subwaves sum before delay and fade. Use `lfoN_waveX`, `lfoN_ratioX`, `lfoN_scaleX`, and `lfoN_offsetX`. `lfoN_steps` and `lfoN_stepX` replace the first subwave with up to 128 equal-duration steps. Numbered wave 12 requires the `portable_seeded` profile and uses an independent sample-and-hold stream for each subwave. `lfoN_amplitude` supports direct linear gain when the resulting multiplier cannot be negative. Other numbered destinations and oscillator modifiers retain diagnostics.

`lfo_rate_response="portable_step"` maps plain frequency CCs for supported numbered and legacy single-wave LFOs without delay or fade. Legacy LFOs accept `freqccK` aliases and can start from a zero or omitted base frequency when a supported control can advance the oscillator. Legacy `freqchanaft` and `freqpolyaft` add part and key pressure in Hz alongside plain CCs, with nonnegative rate bounds and event-timed steps. Export with the same profile preserves the rate routes. Numbered rate and depth accept plain CC129 and CC130 for channel pressure and the triggering key. The `sfizz_callback` rate and depth profiles apply callback interpolation, stepping, and smoothing to MIDI CCs. Numbered CC129 and legacy named channel pressure also support callback timing. Legacy named polyphonic pressure interpolates independently for each key on ordinary note-on regions under those profiles. Select `direct_key_pressure_response="sfizz_callback"` for shared callback key selection and curve processing on numbered CC130.

`lfo_depth_response="portable_step"` maps legacy depth CCs and pressure for `amplfo`, `pitchlfo`, and `fillfo` with a single zero-centered wave without delay or fade. It applies additive event-timed dB or cents changes through zero, including a zero base depth. First-filter cutoff keeps the verified bounds.
The same profile maps independent numbered `lfoN_pitch_onccX`, `lfoN_volume_onccX`, and `lfoN_pan_onccX` depths on a shared zero-centered single wave, including an omitted base and changes crossing zero.
Numbered `lfoN_amplitude` preserves signed gain on deterministic single waves, composite waves, and step tables, including delay and fade. `portable_seeded` also supports signed sample-and-hold amplitude.
Plain `lfoN_amplitude_onccX` depths multiply the authored base on an untimed triangle, parabolic, ramp or saw and on signed timed or composite waveforms, including seeded subwaves under `portable_seeded`. A zero factor or omitted base silences the route.
Plain `lfoN_resonance_onccX` and `lfoN_resonance2_onccX` add depth independently on both filters within the verified Q range.
Plain `lfoN_eqXfreq_onccN`, `lfoN_eqXgain_onccN`, and `lfoN_eqXbw_onccN` add independent depths within the verified EQ bounds.

`lfo_beat_response="portable_transport"` maps fixed positive `lfoN_beats` periods for numbered pitch, volume, linear amplitude, pan, filter cutoff, resonance, and EQ frequency, gain and bandwidth on an untimed deterministic wave (0 through 7) with the corresponding waveform profiles. A host tempo map supplies playing phase. `lfoN_freq` supplies the per-voice Hz fallback while stopped and defaults to zero.

Pitch bend requires an explicit MIDI binding and `pitch_bend_response="sfizz_symmetric"`. `bend_up` and `bend_down` map signed cents with center zero; the bottom two MIDI wheel values share the negative endpoint, matching sfizz. Unsmoothed continuous bend (`bend_smooth=0`, `bend_step=1`) is supported. `pitch_bend_response="portable_ramp"` accepts integer `bend_smooth` times in milliseconds using a linear ramp in wheel position. This profile also truncates cents toward zero for `bend_step` above one. Nonordinary triggers and mixed channel ranges remain diagnosed. No bend is added to instruments without explicit bend declarations.
Export with the MIDI binding preserves the verified bend curve.
`pitch_cc_response="portable_ramp"` accepts `pitch_onccN` with the shared MIDI binding, predefined curves 0–6, and integer smoothing times in milliseconds. It also resolves sparse `<curve>` tables for pitch CCs. Positive depths support CC steps through a held-value lookup table. `pitch_cc_response="sfizz_callback"` interpolates ordinary controllers within each render block and preserves steps and smoothing.
`volume_cc_response="portable_ramp"` maps `volume_onccN` to dB gain with the same curves and portable controller ramp. `volume_cc_response="sfizz_callback"` interpolates ordinary MIDI controllers within each render block and preserves steps and smoothing.
`amplitude_cc_response="portable_ramp"` maps sfizz linear amplitude CCs with signed gains, including explicit zero depth. `amplitude_cc_response="sfizz_callback"` uses block interpolation for ordinary MIDI CCs and preserves controller steps and smoothing.
`pan_cc_response="portable_ramp"` maps pan CCs to mono pan or stereo input balance. Stereo width and output position CCs use independent stages. Each stage saturates its summed value at the endpoints. `pan_cc_response="sfizz_callback"` applies callback timing to ordinary MIDI controllers for each of these stages.
`pan_lfo_response="sfizz_waveforms"` maps numbered LFOs to those same stages. Fixed linear envelopes can also drive each stage. The generators can share a waveform or envelope across destinations.
`filter_cc_response="portable_ramp"` maps live CCs to cutoff and Q on both supported filters, subject to the combined modulation bounds. `filter_cc_response="sfizz_callback"` preserves callback timing, steps, and smoothing for ordinary MIDI controllers.
`filter_pressure_response="portable_step"` maps the sfizz opcodes `cutoff_chanaft` and `cutoff2_chanaft` with event-timed steps and verified sfizz held values.
`cutoff_polyaft` and `cutoff2_polyaft` use per-key pressure through the same profile.

`set_ccN` imports under `<control>` as a named-control default, including sustain for CC 64. It remains classified as `controller_binding`: without an explicit MIDI binding request or a shared channel range, the default is retained with a diagnostic. Conflicting initial values remain diagnosed. Export with a MIDI binding preserves exact 7-bit defaults.

`loprog` and `hiprog` select inclusive MIDI programs 0 through 127 with a MIDI binding. Program 0 is active at startup.

`lochanaft` and `hichanaft` use the latest MIDI channel pressure through a part control with a MIDI binding. Both 7-bit endpoints are inclusive. The matching release history profile is required for either release trigger.
`lopolyaft` and `hipolyaft` use the same bounds and release profiles, with the latest pressure tracked separately for each part and key.

`sw_down` and `sw_up` require a shared consumed switch range; `sw_previous` tracks every prior note-on in the part. `release_key_response="sfizz_live"` supports current controller conditions, previous-note history, and sticky and held switches at physical note-off, including played notes with no matching attack region. Combined release switches update a single region latch. `logical_release_response="sfizz_note_off"` captures the same conditions at physical note-off for pedal-delayed logical releases. `rt_dead=on` allows a logical release without an attack. `logical_release_response="sfizz_callback"` checks allocated attacks against the release region for omitted `rt_dead` and `rt_dead=off`. `sostenuto_response="sfizz_default"` also imports shared `sostenuto_cc`, `sostenuto_lo`, `sustain_cc`, and `sustain_lo`. `release_velocity_response="sfizz_latest_key"` captures the latest onset velocity for each released key. Export preserves the shared switch range, sticky default, held conditions and previous note for representable regions. `on_loccN`/`on_hiccN` import note-independent one-shots with a MIDI binding. The same applies to `start_loccN`/`start_hiccN`. The `sfizz_changes` controller trigger profile accepts several triggering CCs, omitted endpoints, and changed values only. It also supports mixed note and controller starts with explicit one_shot, no_loop, loop_continuous, or loop_sustain. Under `sfizz_repeat`, a trailing `count` can select one-shot playback. Whole-sample repeats also round-trip on controller-only regions. Fixed delay is available on controller-only starts and on mixed regions without one-shot playback. Loops can be finite and must follow the sample playback direction. Reverse loops require `reverse_coordinates="sfizz_stream"`. Region-local sequence positions are shared by mapped notes and in-range CC messages, channel pressure (129), keyed polyphonic pressure (130), or pitch wheel (128) with pitch bending disabled or an explicit bend range under `sfizz_symmetric` or `portable_ramp`. An explicit range can also bend voices started by other controllers. Matching polyphonic pressure repeats can start the region. Custom mixed-start velocity curves shape note gain independently of controller gain. Either type of controller-enabled region can use sticky and held switches in one latch and a shared consumed range, and can test the previous note-on. `sw_lolast` and `sw_hilast` select an inclusive sticky interval. A sticky interval can share a latch with held switch edges. `sfizz_changes` also applies that latch to note-only attack regions. Unassigned keys in sticky ranges preserve the selected articulation. Live CC fades use `cc_crossfade_response="sfizz_endpoints"`. Key and velocity fades shape only note starts in mixed regions. They support omitted bounds, incoming steps and wrapped outgoing key spans. Seeded random gates use `variation_response="portable_seeded"`. Export preserves exact 7-bit ranges under the matching profile.

Live CC crossfades require a shared MIDI binding, explicit 7-bit endpoints, `xf_cccurve=gain`, and `cc_crossfade_response="portable_ramp"`. The profile uses a 5 ms part-local linear controller ramp; SFZ power and player smoothing remain outside this profile. Export uses the same explicit choice.
`cc_crossfade_response="sfizz_endpoints"` uses pinned sfizz held MIDI endpoints and power gains, with portable interpolation and a 5 ms input ramp.

Static stereo `width` and `position` use the mathematical sfizz pan law. Input pan precedes width mixing and output position follows it. Export verifies the reconstructed channel matrix.

Plain `pitch_oncc129`, `volume_oncc129`, `amplitude_oncc129`, and `pan_oncc129` use the shared MIDI channel pressure binding with their existing portable ramp profiles. With `direct_key_pressure_response="portable_step"`, the equivalent CC130 opcodes follow timed MIDI key pressure for each note-on voice and its release tail, with controller curves, steps and input smoothing. The same choice enables export. `direct_key_pressure_response="sfizz_callback"` shares the first requesting voice’s key pressure for each callback group, applies the curve and step before smoothing, and preserves custom curve identity on export. Built-in overrides move to free custom indices. Overrides that affect implicit MIDI pan or gain remain diagnosed. The default diagnoses CC130.

`output_response="stereo_pairs"` imports and exports dry mono and stereo regions over the caller’s ordered stereo pairs. Static pan, width and position can be represented by routes to the selected pair.
With either pan CC profile, mono pan and all three independent stereo stages can be modulated within the selected pair.
`output_response="sfizz_static_buses"` adds the Main dry path and parallel buses `fx1` through `fx256` per pair with ordered static `type=gain`, `type=width`, two-pole `type=filter`, peaking or shelving `type=eq`, `type=rectify`, `type=lofi`, `type=apan`, `type=limiter`, and linked or independent `type=gate` and `type=comp` stages. It also supports static `type=disto`, `type=fverb`, and `type=strings` stages. Strings accept fixed `strings_number` and `strings_wet`. Buses accept inherited `effectN` sends and independent `directtomain`, `fxNtomain` and `fxNtomix` gains.

`variation_response="portable_seeded"` accepts bounded random gain, pitch, offset and delay in ordinary note-on regions. It preserves the variation ranges using independent, deterministic native draws. Export with the same profile preserves representable distributions. Unsafe offsets, ambiguous delays and seed portability retain diagnostics.

`reverse_coordinates="sfizz_stream"` reflects reverse offsets and loop bounds from the end of the source. Pinned sfizz ignores embedded reverse loops. Forward loops in the playback stream use the sfizz `loop_crossfade` duration, with a 1 ms default and minimum. The fade is clipped to the source audio before loop entry.

`sample_count_response="sfizz_order"` respects the order of `count` and `loop_mode` and accepts `count=0` without additional plays. A later `no_loop` with multiple plays requires a diagnostic.

`sample_count_response="sfizz_repeat"` preserves the restart seam for eligible finite whole-sample repeats, including a later `no_loop` and controller starts with `controller_trigger_response="sfizz_changes"`.

`sample_end_response="portable_hold"` round-trips a held final frame and fast release for eligible conventional one-shots, finite repeats, controller starts under `sfizz_changes`, and controller-adjusted loop exits.

`sample_window_response="portable_onset"` imports and exports controller-dependent offset and end on note-on regions with a shared MIDI binding. Backward traversal uses `sfizz_stream`. Empty unlooped windows apply their choke rules without starting a voice. Directional windows can capture both bounds around a complete authored loop. Indefinite continuous loops capture eligible offsets and retain their authored end.

`loop_point_response="sfizz_callback"` imports and exports `loop_start_onccN` and `loop_end_onccN` on indefinite directional continuous note-on loops with shared 7-bit MIDI bindings. Legacy aliases export in their canonical form. Reverse playback uses `sfizz_stream`. The final controller values in each callback resolve the loop and its pre-entry fade for the whole callback.

`loop_point_response="portable_callback"` also supports finite wrap counts and sustain loops. The cursor applies the remaining wrap count per frame and enters release at the note-off frame.

`sample_sync_response="portable_grid"` round-trips `sync_beats` and `sync_offset` on file-backed note-on regions without start delays or controller-dependent source windows. Playback requires a predeclared host clock.

| Kind | Name | Version | Classification |
| --- | --- | --- | --- |
| Header | `<region>` | SFZ v1 | supported |
| Header | `<group>` | SFZ v1 | supported |
| Header | `<control>` | SFZ v2 | supported |
| Header | `<global>` | SFZ v2 | supported |
| Header | `<curve>` | SFZ v2 | controller_binding |
| Header | `<effect>` | SFZ v2 | new_model |
| Header | `<sample>` | SFZ v2 | new_model |
| Opcode | `#define` | SFZ v2 | supported |
| Opcode | `amp_attack` | SFZ v2 | supported |
| Opcode | `amp_decay` | SFZ v2 | supported |
| Opcode | `amp_delay` | SFZ v2 | supported |
| Opcode | `amp_hold` | SFZ v2 | supported |
| Opcode | `amp_keycenter` | SFZ v1 | supported |
| Opcode | `amp_keytrack` | SFZ v1 | supported |
| Opcode | `amp_random` | SFZ v1 | ambiguous |
| Opcode | `amp_release` | SFZ v2 | supported |
| Opcode | `amp_sustain` | SFZ v2 | supported |
| Opcode | `amp_vel2attack` | SFZ v2 | supported |
| Opcode | `amp_vel2decay` | SFZ v2 | supported |
| Opcode | `amp_vel2delay` | SFZ v2 | supported |
| Opcode | `amp_vel2hold` | SFZ v2 | supported |
| Opcode | `amp_vel2release` | SFZ v2 | supported |
| Opcode | `amp_vel2sustain` | SFZ v2 | new_model |
| Opcode | `amp_velcurve_N` | SFZ v1 | supported |
| Opcode | `amp_veltrack` | SFZ v1 | supported |
| Opcode | `ampeg_attack` | SFZ v1 | supported |
| Opcode | `ampeg_attack_onccN` | SFZ v2 | controller_binding |
| Opcode | `ampeg_decay` | SFZ v1 | supported |
| Opcode | `ampeg_decay_onccN` | SFZ v2 | controller_binding |
| Opcode | `ampeg_delay` | SFZ v1 | supported |
| Opcode | `ampeg_delay_onccN` | SFZ v2 | controller_binding |
| Opcode | `ampeg_hold` | SFZ v1 | supported |
| Opcode | `ampeg_hold_onccN` | SFZ v2 | controller_binding |
| Opcode | `ampeg_release` | SFZ v1 | supported |
| Opcode | `ampeg_release_onccN` | SFZ v2 | controller_binding |
| Opcode | `ampeg_start` | SFZ v1 | supported |
| Opcode | `ampeg_start_onccN` | SFZ v2 | controller_binding |
| Opcode | `ampeg_sustain` | SFZ v1 | supported |
| Opcode | `ampeg_sustain_onccN` | SFZ v2 | controller_binding |
| Opcode | `amplfo_delay` | SFZ v1 | ambiguous |
| Opcode | `amplfo_depth` | SFZ v1 | ambiguous |
| Opcode | `amplfo_depth_onccN` | SFZ v2 | controller_binding |
| Opcode | `amplfo_fade` | SFZ v1 | ambiguous |
| Opcode | `amplfo_freq` | SFZ v1 | ambiguous |
| Opcode | `apan_depth` | SFZ v2 | new_model |
| Opcode | `apan_dry` | SFZ v2 | new_model |
| Opcode | `apan_freq` | SFZ v2 | new_model |
| Opcode | `apan_phase` | SFZ v2 | new_model |
| Opcode | `apan_waveform` | SFZ v2 | new_model |
| Opcode | `apan_wet` | SFZ v2 | new_model |
| Opcode | `apf_1p` | SFZ v2 | new_model |
| Opcode | `bend_down` | SFZ v1 | controller_binding |
| Opcode | `bend_smooth` | SFZ v2 | controller_binding |
| Opcode | `bend_step` | SFZ v1 | controller_binding |
| Opcode | `bend_stepdown` | SFZ v2 | controller_binding |
| Opcode | `bend_stepup` | SFZ v2 | controller_binding |
| Opcode | `bend_up` | SFZ v1 | controller_binding |
| Opcode | `bitred` | SFZ v2 | new_model |
| Opcode | `bpf_1p` | SFZ v2 | new_model |
| Opcode | `bpf_2p_sv` | SFZ v2 | new_model |
| Opcode | `brf_1p` | SFZ v2 | new_model |
| Opcode | `brf_2p_sv` | SFZ v2 | new_model |
| Opcode | `bus` | SFZ v2 | new_model |
| Opcode | `bypass_onccN` | SFZ v2 | new_model |
| Opcode | `comb` | SFZ v2 | new_model |
| Opcode | `comp_attack` | SFZ v2 | new_model |
| Opcode | `comp_gain` | SFZ v2 | new_model |
| Opcode | `comp_ratio` | SFZ v2 | new_model |
| Opcode | `comp_release` | SFZ v2 | new_model |
| Opcode | `comp_stlink` | SFZ v2 | new_model |
| Opcode | `comp_threshold` | SFZ v2 | new_model |
| Opcode | `count` | SFZ v1 | supported |
| Opcode | `cutoff` | SFZ v1 | ambiguous |
| Opcode | `cutoff_curveccN` | SFZ v2 | controller_binding |
| Opcode | `cutoff_onccN` | SFZ v2 | controller_binding |
| Opcode | `cutoff_random` | SFZ v2 | new_model |
| Opcode | `cutoff_smoothccN` | SFZ v2 | controller_binding |
| Opcode | `cutoff_stepccN` | SFZ v2 | controller_binding |
| Opcode | `cutoff2` | SFZ v2 | ambiguous |
| Opcode | `decim` | SFZ v2 | new_model |
| Opcode | `default_path` | SFZ v2 | supported |
| Opcode | `delay` | SFZ v1 | supported |
| Opcode | `delay_beats` | SFZ v2 | new_model |
| Opcode | `delay_cutoff` | SFZ v2 | new_model |
| Opcode | `delay_damphi` | SFZ v2 | new_model |
| Opcode | `delay_damplo` | SFZ v2 | new_model |
| Opcode | `delay_dry` | SFZ v2 | new_model |
| Opcode | `delay_feedback` | SFZ v2 | new_model |
| Opcode | `delay_filter` | SFZ v2 | new_model |
| Opcode | `delay_input` | SFZ v2 | new_model |
| Opcode | `delay_levelc` | SFZ v2 | new_model |
| Opcode | `delay_levell` | SFZ v2 | new_model |
| Opcode | `delay_levelr` | SFZ v2 | new_model |
| Opcode | `delay_lfofreq` | SFZ v2 | new_model |
| Opcode | `delay_moddepth` | SFZ v2 | new_model |
| Opcode | `delay_mode` | SFZ v2 | new_model |
| Opcode | `delay_onccN` | SFZ v2 | controller_binding |
| Opcode | `delay_panc` | SFZ v2 | new_model |
| Opcode | `delay_panl` | SFZ v2 | new_model |
| Opcode | `delay_panr` | SFZ v2 | new_model |
| Opcode | `delay_random` | SFZ v1 | ambiguous |
| Opcode | `delay_resonance` | SFZ v2 | new_model |
| Opcode | `delay_samples` | SFZ v2 | new_model |
| Opcode | `delay_spread` | SFZ v2 | new_model |
| Opcode | `delay_syncc_onccN` | SFZ v2 | new_model |
| Opcode | `delay_syncl_onccN` | SFZ v2 | new_model |
| Opcode | `delay_syncr_onccN` | SFZ v2 | new_model |
| Opcode | `delay_time_tap` | SFZ v2 | new_model |
| Opcode | `delay_timec` | SFZ v2 | new_model |
| Opcode | `delay_timel` | SFZ v2 | new_model |
| Opcode | `delay_timer` | SFZ v2 | new_model |
| Opcode | `delay_wet` | SFZ v2 | new_model |
| Opcode | `direction` | SFZ v2 | supported |
| Opcode | `directtomain` | SFZ v2 | new_model |
| Opcode | `disto_depth` | SFZ v2 | new_model |
| Opcode | `disto_dry` | SFZ v2 | new_model |
| Opcode | `disto_stages` | SFZ v2 | new_model |
| Opcode | `disto_tone` | SFZ v2 | new_model |
| Opcode | `disto_wet` | SFZ v2 | new_model |
| Opcode | `dsp_order` | SFZ v2 | new_model |
| Opcode | `effect1` | SFZ v1 | new_model |
| Opcode | `effect2` | SFZ v1 | new_model |
| Opcode | `effect3` | SFZ v2 | new_model |
| Opcode | `effect4` | SFZ v2 | new_model |
| Opcode | `egN_amplitude` | SFZ v2 | ambiguous |
| Opcode | `egN_bitred` | SFZ v2 | new_model |
| Opcode | `egN_curveX` | SFZ v2 | new_model |
| Opcode | `egN_cutoff` | SFZ v2 | ambiguous |
| Opcode | `egN_cutoff2` | SFZ v2 | ambiguous |
| Opcode | `egN_decim` | SFZ v2 | new_model |
| Opcode | `egN_depth_lfoX` | SFZ v2 | new_model |
| Opcode | `egN_depthadd_lfoX` | SFZ v2 | new_model |
| Opcode | `egN_driveshape` | SFZ v2 | new_model |
| Opcode | `egN_eqXbw` | SFZ v2 | ambiguous |
| Opcode | `egN_eqXfreq` | SFZ v2 | ambiguous |
| Opcode | `egN_eqXgain` | SFZ v2 | ambiguous |
| Opcode | `egN_freq_lfoX` | SFZ v2 | new_model |
| Opcode | `egN_levelX` | SFZ v2 | ambiguous |
| Opcode | `egN_loop` | SFZ v2 | new_model |
| Opcode | `egN_loop_count` | SFZ v2 | new_model |
| Opcode | `egN_noiselevel` | SFZ v2 | new_model |
| Opcode | `egN_noisestep` | SFZ v2 | new_model |
| Opcode | `egN_noisetone` | SFZ v2 | new_model |
| Opcode | `egN_pan` | SFZ v2 | ambiguous |
| Opcode | `egN_pan_curve` | SFZ v2 | new_model |
| Opcode | `egN_pitch` | SFZ v2 | ambiguous |
| Opcode | `egN_points` | SFZ v2 | new_model |
| Opcode | `egN_rectify` | SFZ v2 | new_model |
| Opcode | `egN_resonance` | SFZ v2 | ambiguous |
| Opcode | `egN_resonance2` | SFZ v2 | ambiguous |
| Opcode | `egN_ringmod` | SFZ v2 | new_model |
| Opcode | `egN_shapeX` | SFZ v2 | ambiguous |
| Opcode | `egN_sustain` | SFZ v2 | ambiguous |
| Opcode | `egN_timeX` | SFZ v2 | ambiguous |
| Opcode | `egN_volume` | SFZ v2 | ambiguous |
| Opcode | `egN_width` | SFZ v2 | ambiguous |
| Opcode | `end` | SFZ v1 | asset_metadata |
| Opcode | `eq_bw` | SFZ v2 | new_model |
| Opcode | `eq_freq` | SFZ v2 | new_model |
| Opcode | `eq_gain` | SFZ v2 | new_model |
| Opcode | `eq_type` | SFZ v2 | new_model |
| Opcode | `eqN_bw` | SFZ v1 | ambiguous |
| Opcode | `eqN_bw_onccX` | SFZ v2 | controller_binding |
| Opcode | `eqN_freq` | SFZ v1 | ambiguous |
| Opcode | `eqN_freq_onccX` | SFZ v2 | controller_binding |
| Opcode | `eqN_gain` | SFZ v1 | ambiguous |
| Opcode | `eqN_gain_onccX` | SFZ v2 | controller_binding |
| Opcode | `eqN_type` | SFZ v2 | ambiguous |
| Opcode | `eqN_vel2freq` | SFZ v2 | ambiguous |
| Opcode | `eqN_vel2gain` | SFZ v2 | ambiguous |
| Opcode | `eqN_veltofreq` | SFZ v1 | ambiguous |
| Opcode | `eqN_veltogain` | SFZ v1 | ambiguous |
| Opcode | `fil_attack` | SFZ v2 | new_model |
| Opcode | `fil_decay` | SFZ v2 | new_model |
| Opcode | `fil_delay` | SFZ v2 | new_model |
| Opcode | `fil_depth` | SFZ v2 | new_model |
| Opcode | `fil_hold` | SFZ v2 | new_model |
| Opcode | `fil_keycenter` | SFZ v1 | ambiguous |
| Opcode | `fil_keytrack` | SFZ v1 | ambiguous |
| Opcode | `fil_random` | SFZ v1 | new_model |
| Opcode | `fil_release` | SFZ v2 | new_model |
| Opcode | `fil_sustain` | SFZ v2 | new_model |
| Opcode | `fil_type` | SFZ v1 | ambiguous |
| Opcode | `fil_vel2attack` | SFZ v2 | new_model |
| Opcode | `fil_vel2decay` | SFZ v2 | new_model |
| Opcode | `fil_vel2delay` | SFZ v2 | new_model |
| Opcode | `fil_vel2depth` | SFZ v2 | new_model |
| Opcode | `fil_vel2hold` | SFZ v2 | new_model |
| Opcode | `fil_vel2release` | SFZ v2 | new_model |
| Opcode | `fil_vel2sustain` | SFZ v2 | new_model |
| Opcode | `fil_veltrack` | SFZ v1 | ambiguous |
| Opcode | `fil2_keycenter` | SFZ v2 | ambiguous |
| Opcode | `fil2_keytrack` | SFZ v2 | ambiguous |
| Opcode | `fil2_type` | SFZ v2 | ambiguous |
| Opcode | `fil2_veltrack` | SFZ v2 | ambiguous |
| Opcode | `fileg_attack` | SFZ v1 | ambiguous |
| Opcode | `fileg_decay` | SFZ v1 | ambiguous |
| Opcode | `fileg_delay` | SFZ v1 | ambiguous |
| Opcode | `fileg_depth` | SFZ v1 | ambiguous |
| Opcode | `fileg_hold` | SFZ v1 | ambiguous |
| Opcode | `fileg_release` | SFZ v1 | ambiguous |
| Opcode | `fileg_start` | SFZ v1 | ambiguous |
| Opcode | `fileg_sustain` | SFZ v1 | ambiguous |
| Opcode | `fillfo_delay` | SFZ v1 | ambiguous |
| Opcode | `fillfo_depth` | SFZ v1 | ambiguous |
| Opcode | `fillfo_depth_onccN` | SFZ v2 | controller_binding |
| Opcode | `fillfo_fade` | SFZ v1 | ambiguous |
| Opcode | `fillfo_freq` | SFZ v1 | ambiguous |
| Opcode | `filter_cutoff` | SFZ v2 | new_model |
| Opcode | `filter_resonance` | SFZ v2 | new_model |
| Opcode | `filter_type` | SFZ v2 | new_model |
| Opcode | `fxNtomain` | SFZ v2 | new_model |
| Opcode | `fxNtomix` | SFZ v2 | new_model |
| Opcode | `gain_onccN` | SFZ v2 | controller_binding |
| Opcode | `gain_random` | SFZ v2 | new_model |
| Opcode | `gate_attack` | SFZ v2 | new_model |
| Opcode | `gate_onccN` | SFZ v2 | new_model |
| Opcode | `gate_release` | SFZ v2 | new_model |
| Opcode | `gate_stlink` | SFZ v2 | new_model |
| Opcode | `gate_threshold` | SFZ v2 | new_model |
| Opcode | `group` | SFZ v1 | supported |
| Opcode | `hibend` | SFZ v1 | controller_binding |
| Opcode | `hibpm` | SFZ v1 | new_model |
| Opcode | `hiccN` | SFZ v1 | controller_binding |
| Opcode | `hichan` | SFZ v1 | controller_binding |
| Opcode | `hichanaft` | SFZ v1 | controller_binding |
| Opcode | `hikey` | SFZ v1 | supported |
| Opcode | `hipolyaft` | SFZ v1 | controller_binding |
| Opcode | `hiprog` | SFZ v2 | controller_binding |
| Opcode | `hirand` | SFZ v1 | supported |
| Opcode | `hitimer` | SFZ v2 | new_model |
| Opcode | `hivel` | SFZ v1 | supported |
| Opcode | `hpf_2p_sv` | SFZ v2 | new_model |
| Opcode | `hpf_4p` | SFZ v2 | new_model |
| Opcode | `hpf_6p` | SFZ v2 | new_model |
| Opcode | `image` | SFZ v2 | new_model |
| Opcode | `internal` | SFZ v2 | new_model |
| Opcode | `key` | SFZ v1 | supported |
| Opcode | `lfoN_amplitude` | SFZ v2 | ambiguous |
| Opcode | `lfoN_bitred` | SFZ v2 | new_model |
| Opcode | `lfoN_count` | SFZ v2 | new_model |
| Opcode | `lfoN_cutoff` | SFZ v2 | ambiguous |
| Opcode | `lfoN_cutoff2` | SFZ v2 | ambiguous |
| Opcode | `lfoN_decim` | SFZ v2 | new_model |
| Opcode | `lfoN_delay` | SFZ v2 | ambiguous |
| Opcode | `lfoN_depth_lfoX` | SFZ v2 | new_model |
| Opcode | `lfoN_depthadd_lfoX` | SFZ v2 | new_model |
| Opcode | `lfoN_drive` | SFZ v2 | new_model |
| Opcode | `lfoN_eqXbw` | SFZ v2 | ambiguous |
| Opcode | `lfoN_eqXfreq` | SFZ v2 | ambiguous |
| Opcode | `lfoN_eqXgain` | SFZ v2 | ambiguous |
| Opcode | `lfoN_fade` | SFZ v2 | ambiguous |
| Opcode | `lfoN_freq` | SFZ v2 | ambiguous |
| Opcode | `lfoN_freq_lfoX` | SFZ v2 | new_model |
| Opcode | `lfoN_noiselevel` | SFZ v2 | new_model |
| Opcode | `lfoN_noisestep` | SFZ v2 | new_model |
| Opcode | `lfoN_noisetone` | SFZ v2 | new_model |
| Opcode | `lfoN_pan` | SFZ v2 | ambiguous |
| Opcode | `lfoN_phase` | SFZ v2 | ambiguous |
| Opcode | `lfoN_pitch` | SFZ v2 | ambiguous |
| Opcode | `lfoN_resonance` | SFZ v2 | ambiguous |
| Opcode | `lfoN_resonance2` | SFZ v2 | ambiguous |
| Opcode | `lfoN_smooth` | SFZ v2 | new_model |
| Opcode | `lfoN_steps` | SFZ v2 | ambiguous |
| Opcode | `lfoN_stepX` | SFZ v2 | ambiguous |
| Opcode | `lfoN_volume` | SFZ v2 | ambiguous |
| Opcode | `lfoN_wave` | SFZ v2 | ambiguous |
| Opcode | `lfoN_width` | SFZ v2 | ambiguous |
| Opcode | `load_end` | SFZ v2 | new_model |
| Opcode | `load_mode` | SFZ v2 | new_model |
| Opcode | `load_start` | SFZ v2 | new_model |
| Opcode | `lobend` | SFZ v1 | controller_binding |
| Opcode | `lobpm` | SFZ v1 | new_model |
| Opcode | `loccN` | SFZ v1 | controller_binding |
| Opcode | `lochan` | SFZ v1 | controller_binding |
| Opcode | `lochanaft` | SFZ v1 | controller_binding |
| Opcode | `lokey` | SFZ v1 | supported |
| Opcode | `loop_count` | SFZ v2 | supported |
| Opcode | `loop_crossfade` | SFZ v2 | supported |
| Opcode | `loop_end` | SFZ v1 | asset_metadata |
| Opcode | `loop_lengthccN` | SFZ v2 | controller_binding |
| Opcode | `loop_mode` | SFZ v1 | asset_metadata |
| Opcode | `loop_start` | SFZ v1 | asset_metadata |
| Opcode | `loop_startccN` | SFZ v2 | controller_binding |
| Opcode | `loop_tune` | SFZ v2 | new_model |
| Opcode | `loop_type` | SFZ v2 | supported |
| Opcode | `lopolyaft` | SFZ v1 | controller_binding |
| Opcode | `loprog` | SFZ v2 | controller_binding |
| Opcode | `lorand` | SFZ v1 | supported |
| Opcode | `lotimer` | SFZ v2 | new_model |
| Opcode | `lovel` | SFZ v1 | supported |
| Opcode | `lpf_2p_sv` | SFZ v2 | new_model |
| Opcode | `lpf_4p` | SFZ v2 | new_model |
| Opcode | `lpf_6p` | SFZ v2 | new_model |
| Opcode | `md5` | SFZ v2 | asset_metadata |
| Opcode | `noise_filter` | SFZ v2 | new_model |
| Opcode | `noise_level` | SFZ v2 | new_model |
| Opcode | `noise_step` | SFZ v2 | new_model |
| Opcode | `noise_stereo` | SFZ v2 | new_model |
| Opcode | `noise_tone` | SFZ v2 | new_model |
| Opcode | `note_offset` | SFZ v2 | controller_binding |
| Opcode | `note_polyphony` | SFZ v2 | ambiguous |
| Opcode | `note_selfmask` | SFZ v2 | ambiguous |
| Opcode | `octave_offset` | SFZ v2 | controller_binding |
| Opcode | `off_by` | SFZ v1 | supported |
| Opcode | `off_mode` | SFZ v1 | supported |
| Opcode | `offset` | SFZ v1 | asset_metadata |
| Opcode | `offset_onccN` | SFZ v2 | controller_binding |
| Opcode | `offset_random` | SFZ v1 | ambiguous |
| Opcode | `on_hiccN` | SFZ v1 | controller_binding |
| Opcode | `on_loccN` | SFZ v1 | controller_binding |
| Opcode | `oscillator` | SFZ v2 | new_model |
| Opcode | `oscillator_detune` | SFZ v2 | ambiguous |
| Opcode | `oscillator_mod_depth` | SFZ v2 | ambiguous |
| Opcode | `oscillator_mode` | SFZ v2 | ambiguous |
| Opcode | `oscillator_multi` | SFZ v2 | ambiguous |
| Opcode | `oscillator_phase` | SFZ v2 | ambiguous |
| Opcode | `oscillator_quality` | SFZ v2 | new_model |
| Opcode | `oscillator_table_size` | SFZ v2 | new_model |
| Opcode | `output` | SFZ v1 | supported |
| Opcode | `pan` | SFZ v1 | supported |
| Opcode | `pan_curveccN` | SFZ v2 | controller_binding |
| Opcode | `pan_keycenter` | SFZ v2 | new_model |
| Opcode | `pan_keytrack` | SFZ v2 | new_model |
| Opcode | `pan_onccN` | SFZ v2 | controller_binding |
| Opcode | `pan_smoothccN` | SFZ v2 | controller_binding |
| Opcode | `pan_stepccN` | SFZ v2 | controller_binding |
| Opcode | `pan_veltrack` | SFZ v2 | new_model |
| Opcode | `phase` | SFZ v2 | supported |
| Opcode | `phaser_depth` | SFZ v2 | new_model |
| Opcode | `phaser_feedback` | SFZ v2 | new_model |
| Opcode | `phaser_freq` | SFZ v2 | new_model |
| Opcode | `phaser_phase_onccN` | SFZ v2 | new_model |
| Opcode | `phaser_stages` | SFZ v2 | new_model |
| Opcode | `phaser_waveform` | SFZ v2 | new_model |
| Opcode | `phaser_wet` | SFZ v2 | new_model |
| Opcode | `pink` | SFZ v2 | new_model |
| Opcode | `pitch_attack` | SFZ v2 | new_model |
| Opcode | `pitch_curveccN` | SFZ v2 | controller_binding |
| Opcode | `pitch_decay` | SFZ v2 | new_model |
| Opcode | `pitch_delay` | SFZ v2 | new_model |
| Opcode | `pitch_depth` | SFZ v2 | new_model |
| Opcode | `pitch_hold` | SFZ v2 | new_model |
| Opcode | `pitch_keycenter` | SFZ v1 | supported |
| Opcode | `pitch_keytrack` | SFZ v1 | supported |
| Opcode | `pitch_onccN` | SFZ v2 | controller_binding |
| Opcode | `pitch_random` | SFZ v1 | ambiguous |
| Opcode | `pitch_release` | SFZ v2 | new_model |
| Opcode | `pitch_smoothccN` | SFZ v2 | controller_binding |
| Opcode | `pitch_stepccN` | SFZ v2 | controller_binding |
| Opcode | `pitch_sustain` | SFZ v2 | new_model |
| Opcode | `pitch_vel2attack` | SFZ v2 | new_model |
| Opcode | `pitch_vel2decay` | SFZ v2 | new_model |
| Opcode | `pitch_vel2delay` | SFZ v2 | new_model |
| Opcode | `pitch_vel2depth` | SFZ v2 | new_model |
| Opcode | `pitch_vel2hold` | SFZ v2 | new_model |
| Opcode | `pitch_vel2release` | SFZ v2 | new_model |
| Opcode | `pitch_vel2sustain` | SFZ v2 | new_model |
| Opcode | `pitch_veltrack` | SFZ v1 | supported |
| Opcode | `pitcheg_attack` | SFZ v1 | new_model |
| Opcode | `pitcheg_decay` | SFZ v1 | new_model |
| Opcode | `pitcheg_delay` | SFZ v1 | new_model |
| Opcode | `pitcheg_depth` | SFZ v1 | new_model |
| Opcode | `pitcheg_hold` | SFZ v1 | new_model |
| Opcode | `pitcheg_release` | SFZ v1 | new_model |
| Opcode | `pitcheg_start` | SFZ v1 | new_model |
| Opcode | `pitcheg_sustain` | SFZ v1 | new_model |
| Opcode | `pitchlfo_delay` | SFZ v1 | ambiguous |
| Opcode | `pitchlfo_depth` | SFZ v1 | ambiguous |
| Opcode | `pitchlfo_depth_onccN` | SFZ v2 | controller_binding |
| Opcode | `pitchlfo_fade` | SFZ v1 | ambiguous |
| Opcode | `pitchlfo_freq` | SFZ v1 | ambiguous |
| Opcode | `pkf_2p` | SFZ v2 | new_model |
| Opcode | `polyphony` | SFZ v2 | ambiguous |
| Opcode | `position` | SFZ v1 | supported |
| Opcode | `release_key` | SFZ v2 | new_model |
| Opcode | `resonance` | SFZ v1 | ambiguous |
| Opcode | `resonance_curveccN` | SFZ v2 | controller_binding |
| Opcode | `resonance_onccN` | SFZ v2 | controller_binding |
| Opcode | `resonance_smoothccN` | SFZ v2 | controller_binding |
| Opcode | `resonance_stepccN` | SFZ v2 | controller_binding |
| Opcode | `resonance2` | SFZ v2 | ambiguous |
| Opcode | `resonance2_ccN` | SFZ v2 | controller_binding |
| Opcode | `reverb_damp` | SFZ v2 | new_model |
| Opcode | `reverb_dry` | SFZ v2 | new_model |
| Opcode | `reverb_input` | SFZ v2 | new_model |
| Opcode | `reverb_predelay` | SFZ v2 | new_model |
| Opcode | `reverb_size` | SFZ v2 | new_model |
| Opcode | `reverb_tone` | SFZ v2 | new_model |
| Opcode | `reverb_type` | SFZ v2 | new_model |
| Opcode | `reverb_wet` | SFZ v2 | new_model |
| Opcode | `reverse_hiccN` | SFZ v2 | controller_binding |
| Opcode | `reverse_loccN` | SFZ v2 | controller_binding |
| Opcode | `rt_dead` | SFZ v2 | supported |
| Opcode | `rt_decay` | SFZ v1 | new_model |
| Opcode | `sample` | SFZ v1 | asset_metadata |
| Opcode | `sample_fadeout` | SFZ v2 | supported |
| Opcode | `sample_quality` | SFZ v2 | new_model |
| Opcode | `seq_length` | SFZ v1 | ambiguous |
| Opcode | `seq_position` | SFZ v1 | ambiguous |
| Opcode | `set_ccN` | SFZ v2 | controller_binding |
| Opcode | `sostenuto_cc` | ARIA | controller_binding |
| Opcode | `sostenuto_lo` | ARIA | controller_binding |
| Opcode | `sostenuto_sw` | SFZ v2 | controller_binding |
| Opcode | `start_hiccN` | SFZ v2 | controller_binding |
| Opcode | `start_loccN` | SFZ v2 | controller_binding |
| Opcode | `static_cyclic_level` | SFZ v2 | new_model |
| Opcode | `static_cyclic_time` | SFZ v2 | new_model |
| Opcode | `static_filter` | SFZ v2 | new_model |
| Opcode | `static_level` | SFZ v2 | new_model |
| Opcode | `static_random_level` | SFZ v2 | new_model |
| Opcode | `static_random_maxtime` | SFZ v2 | new_model |
| Opcode | `static_random_mintime` | SFZ v2 | new_model |
| Opcode | `static_stereo` | SFZ v2 | new_model |
| Opcode | `static_tone` | SFZ v2 | new_model |
| Opcode | `stop_beats` | SFZ v2 | new_model |
| Opcode | `stop_hiccN` | SFZ v2 | controller_binding |
| Opcode | `stop_loccN` | SFZ v2 | controller_binding |
| Opcode | `strings_number` | SFZ v2 | new_model |
| Opcode | `strings_wet_onccN` | SFZ v2 | new_model |
| Opcode | `sustain_cc` | ARIA | controller_binding |
| Opcode | `sustain_lo` | ARIA | controller_binding |
| Opcode | `sustain_sw` | SFZ v2 | controller_binding |
| Opcode | `sw_default` | SFZ v2 | supported |
| Opcode | `sw_down` | SFZ v1 | supported |
| Opcode | `sw_hikey` | SFZ v1 | supported |
| Opcode | `sw_last` | SFZ v1 | supported |
| Opcode | `sw_lokey` | SFZ v1 | supported |
| Opcode | `sw_previous` | SFZ v1 | supported |
| Opcode | `sw_up` | SFZ v1 | supported |
| Opcode | `sw_vel` | SFZ v1 | controller_binding |
| Opcode | `sync_beats` | SFZ v1 | ambiguous |
| Opcode | `sync_offset` | SFZ v1 | ambiguous |
| Opcode | `tdfir_dry` | SFZ v2 | new_model |
| Opcode | `tdfir_gain` | SFZ v2 | new_model |
| Opcode | `tdfir_impulse` | SFZ v2 | new_model |
| Opcode | `tdfir_wet` | SFZ v2 | new_model |
| Opcode | `transpose` | SFZ v1 | supported |
| Opcode | `trigger` | SFZ v1 | supported |
| Opcode | `tune` | SFZ v1 | supported |
| Opcode | `type` | SFZ v2 | new_model |
| Opcode | `vNNN` | SFZ v2 | controller_binding |
| Opcode | `volume` | SFZ v1 | supported |
| Opcode | `volume_curveccN` | SFZ v2 | controller_binding |
| Opcode | `volume_onccN` | SFZ v2 | controller_binding |
| Opcode | `volume_smoothccN` | SFZ v2 | controller_binding |
| Opcode | `volume_stepccN` | SFZ v2 | controller_binding |
| Opcode | `waveguide` | SFZ v2 | new_model |
| Opcode | `width` | SFZ v1 | supported |
| Opcode | `width_curveccN` | SFZ v2 | controller_binding |
| Opcode | `width_onccN` | SFZ v2 | controller_binding |
| Opcode | `width_smoothccN` | SFZ v2 | controller_binding |
| Opcode | `width_stepccN` | SFZ v2 | controller_binding |
| Opcode | `xf_cccurve` | SFZ v1 | controller_binding |
| Opcode | `xf_keycurve` | SFZ v1 | supported |
| Opcode | `xf_velcurve` | SFZ v1 | supported |
| Opcode | `xfin_hiccN` | SFZ v1 | controller_binding |
| Opcode | `xfin_hikey` | SFZ v1 | supported |
| Opcode | `xfin_hivel` | SFZ v1 | supported |
| Opcode | `xfin_loccN` | SFZ v1 | controller_binding |
| Opcode | `xfin_lokey` | SFZ v1 | supported |
| Opcode | `xfin_lovel` | SFZ v1 | supported |
| Opcode | `xfout_hiccN` | SFZ v1 | controller_binding |
| Opcode | `xfout_hikey` | SFZ v1 | supported |
| Opcode | `xfout_hivel` | SFZ v1 | supported |
| Opcode | `xfout_loccN` | SFZ v1 | controller_binding |
| Opcode | `xfout_lokey` | SFZ v1 | supported |
| Opcode | `xfout_lovel` | SFZ v1 | supported |
