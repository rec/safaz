# Independent SFZ rendering comparisons

This opt-in suite uses **unmodified upstream sfizz_render**, pinned to
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b`, including its submodules.
There is no patched client or replacement driver. The normal `test/` suite
does not import or require enge or sfizz.

The harness currently reports real failures. It is not evidence that SFZ
playback already agrees. See [current findings](findings.md).

## Run locally

Install the optional group with `uv sync --frozen --group reference --no-editable`.
Building enge and its middy dependency requires Rust. CI uses Rust 1.87.0
and fetches public Cargo Git dependencies through the Git CLI.
Linux also requires ALSA development headers and pkg-config; the workflow
installs `libasound2-dev` and `pkg-config` before building the locked dependencies.
Check out sfizz separately at the revision above and initialize its recursive
submodules. Build outside its source tree, without changing upstream files:

```text
uv run --no-project --with cmake==3.31.10 cmake -S reference_test/envelope_probe -DSFIZZ_SOURCE=SFIZZ_SOURCE -B SFIZZ_BUILD -DCMAKE_BUILD_TYPE=Release -DSFIZZ_RENDER=ON -DENABLE_LTO=OFF -DCMAKE_CXX_STANDARD=17
uv run --no-project --with cmake==3.31.10 cmake --build SFIZZ_BUILD --config Release --target sfizz_render midi_pressure_probe effect_probe envelope_probe --parallel 2
uv run --no-sync pytest -q reference_test --require-reference --sfizz-source SFIZZ_SOURCE --sfizz-build SFIZZ_BUILD --sfizz-render SFIZZ_EXECUTABLE --sfizz-pressure-probe MIDI_PROBE --sfizz-effect-probe EFFECT_PROBE --sfizz-envelope-probe ENVELOPE_PROBE --reference-output RESULTS
```

Use an absolute sfizz source path. The three probes are built in
`SFIZZ_BUILD` (under `Release` with Visual Studio). The MIDI event probe
is named `midi_pressure_probe`. A required comparison fails if its probe
is missing. A focused run needs only the probes its selected cases use.
The default renderer is
`SFIZZ_BUILD/library/bin/sfizz_render`; with Visual Studio it is
`SFIZZ_BUILD/library/bin/Release/sfizz_render.exe`. Use a new output directory
for each run so evidence cannot be overwritten. No audio device is required.
On Windows with Visual Studio 2022, add `-G "Visual Studio 17 2022" -A x64` to
the configure command. The workflow selects this generator explicitly instead
of relying on NMake or a preinitialized compiler shell.
It uses the `windows-2022` runner, whose image includes Visual Studio 2022;
the observed `windows-2025` image instead contains Visual Studio 2026.
The macOS workflow selects the installed Xcode 16.2 toolchain and SDK through
`DEVELOPER_DIR`, `CC` and `CXX` before configuring sfizz. Newer Clang versions
reject template syntax in sfizz's pinned bundled `atomic_queue` header. No
third-party source is patched and no compiler diagnostic is disabled.
With the optional dependencies installed, omitting the runner options runs the
native/authored checks and skips only external comparisons locally.
`--require-reference` turns missing configuration
into a failure. Configured missing files, build failures, subprocess errors and
renderer exceptions always fail.

The manual [reference workflow](../.github/workflows/reference-test.yml) builds
the same upstream revision on Linux, Windows and macOS. Each job uploads its
inputs, logs and available comparison evidence, including on failure. It runs
serially and independently of the fast unit workflow.
Hidden-file upload is enabled for the explicitly listed evidence paths so
`.reference-artifacts/` reports and WAVs are included alongside build metadata.

## Fixtures and comparisons

Four handwritten SFZs cover unity playback, gain/velocity, octave transposition,
and inclusive key/velocity region boundaries. Sources are generated from exact
PCM16 values: stereo square waves with different periods, opposite channel
polarity, and a silent second half. Each source is one second at 48 kHz. MIDI
uses 960 PPQN and 500,000 microseconds per quarter note, giving exactly 25
frames per tick. An explicit final CC1 reset establishes the output horizon;
the pinned fmidi client ignores delayed end-of-track metadata.

The fixtures also explicitly initialize CC7 to 127; sfizz otherwise inserts a
volume controller at its default of 100. safaz imports this initialization with
an explicit MIDI binding request using the `channel-0` part and oldest matching
release identity. CC10 retains sfizz's center value 0.5 and CC11 its unity value.
The native path uses enge's MIDI reader with an explicit `MidiConverter` and
safaz's generated performance binding. Trigger velocity feeds the imported
native EventBinding; the unused horizon controller does not select a voice.
The input MIDI and converted native event list are retained. Wider controller
behavior remains outside these fixtures.

Native region selection is checked against authored note/sample expectations.
Audio uses safaz import, uFor preparation and enge's existing
OfflineSampler with `control_interval=1`, through both NumPy and native backends.
It does not edit the imported envelope to bypass renderer restrictions.

The client fixes master gain at −7.35 dB in `Defaults.h` and exposes no override.
The native output receives that same declared multiplier. Quality 1 selects
linear interpolation in the pinned `Voice.cpp`; capacity is 64 voices. These
baseline fixtures use stereo sources, default equal temperament, one-shot playback,
zero-duration envelope phases, and no authored effects or voice stealing.
The authored oracle uses source positions, dB equations and `(velocity/127)^2`,
independently of either engine. Disagreements with that contract remain failures.
Imported instruments explicitly select `body.pan_law="sfizz"`. For these
centered stereo fixtures the authored oracle includes `10**(6/20)/2`, derived
from the two centered pan stages and their declared +6 dB compensation. This
implements the selected convention without reproducing lookup quantization,
architecture-dependent coefficients or timing defects. Acceptance limits are
unchanged.

Twenty pan cases add mono/stereo sources at SFZ pan -100, -50, 0, 50 and 100
for both declared instrument laws, through both backends. One handwritten SFZ
template supplies the pan value; all source files still contain one second at
48 kHz with a silent second half. Every import must explicitly select the sfizz
law. Generic native-law cases then explicitly select `PanLaw.native` in the
test document; `import.json` retains the original SFZ conversion and
`instrument.json` records the instrument actually rendered. Native-law cases
make no SFZ equivalence claim, so their two external comparison tests are
explicitly inapplicable; no sfizz mismatch is skipped on this account.

The independent oracle uses `p = pan/100`, `a = (p+1)*pi/4`:

| Law | Mono source-to-L/R gains | Stereo L/R gains, retaining original channels |
| --- | --- | --- |
| Native | `cos(a), sin(a)` | `min(1,1-p), min(1,1+p)` |
| sfizz | `10**(3/20) * [cos(a), sin(a)]` | `10**(6/20)/sqrt(2) * [cos(a), sin(a)]` |

Hard-muted endpoints are exactly zero. The oracle does not call uFor/enge's
pan helper. Reports retain its gains and authored/native/reference channel
levels and timing, without estimating or fitting gains from sfizz output.

## Independent checks and reference status

Each case/backend renders natively once before any sfizz invocation. Native
length comes from the authored horizon rounded to the native block size,
independently of reference output. Separate tests assert prepared selection,
native/authored waveform agreement, and exact authored audible coordinates
with silent block padding. Missing or failing sfizz configuration does not
prevent those tests from running.

Two separate external tests measure native/reference and authored/reference
waveform agreement, sharing one sfizz invocation per case. The numerical
limits and signed differences stay the same. A failed measurement for a
case listed in `expectations.py` is reported as an expected failure. That list
records the waveform mismatch cases observed on both backends in run
44923385625. A comparison that meets its limit passes normally.

An audible note that ends at the documented 8,192-frame preload boundary,
allowing for the filter tail, can also explain an expected failure. Missing
notes, unavailable measurements and unexpected mismatches still fail. The
repeatability test checks both repeats at 256 frames and the 257-frame render
independently of the known 64-frame residual. The latter is expected only
when its measured peak matches a documented value. Static filter response
continues to enforce its limit when the measurement window has audio.

Exceptions are retained in `native-failure.json` and `reference-failure.json`;
one stage cannot overwrite the other's failure. Failed native preparation does
not suppress sfizz/authored evidence. Native/reference waveform comparison is
explicitly unavailable when no native WAV exists. The workflow retains JUnit
`results.xml` for the individual outcomes, including the reasons for expected
failures, and keeps the reports and WAVs with their raw measurements.

The original eight baseline variants and 40 pan variants provide 144 native
checks. The 28 SFZ-convention variants provide 56 external waveform checks;
40 generic-native-law external checks are explicitly inapplicable. One
reference-repeatability test and six measurement checks complete this baseline/pan section.
The workflow remains failing while genuine reference comparisons fail; native
correctness and sfizz waveform equivalence are distinct claims.

Reference WAVs retain their original block-rounded duration. Comparisons use
the explicitly authored MIDI horizon and separately check that remaining block
padding falls within the PCM16 silence bound. Nothing searches for an offset,
trims based on audio content, normalizes gain, or fits a threshold to a render.

Maximum waveform error is bounded by `2/32768 + 2e-6`. The two PCM16 steps follow
the pinned dr_wav equation `floor((x + 1) * 32767.5) - 32768`; its asymmetric
conversion maps zero to −1, and its unclipped error is less than two steps.
The additional absolute allowance is a declared float32 arithmetic budget,
not a tolerance for differing algorithms. Reports also include RMS residuals,
absolute channel levels and audible frame coordinates. Velocity 1's gain ratio
is explicitly unresolved at PCM16 precision, although its absolute residual is
still recorded. No passing residual establishes its relative gain accuracy.

Timing reports search from frame zero for the first note, then partition the
declared horizon at midpoints between expected note starts. These fixtures have
separated audible notes and intervening silence; this search includes early
starts without assigning a previous note's tail to the following note. Each
measurement records `expected_onset_frame` and the half-open
`timing_window_frames` alongside the first and last audible frames. These timing
windows are not an overlap-aware note detector. Channel levels retain their
original expected-onset-to-next-onset windows. Neither measurement changes the
whole-horizon waveform comparisons or their acceptance limits.

Case directories contain input hashes, instrument revisions, platform,
imported document, events, available actions, reports and native/authored WAVs.
External cases add pinned reference revisions, build cache, executable hash,
arguments, process logs, reference WAV and signed residual WAVs. Missing
reference evidence does not erase native results. Preparation failures preserve
their traceback instead of fabricated audio.
Differences retain their original signed scale.

Repeatability checks use two identical 256-frame renders and 64/257-frame
renders over the same declared interval. Five measurement tests deliberately
alter gain, pitch, onset, source eligibility or channel routing to ensure those
errors are caught, plus the existing early/late/silent timing measurement test.

## Filters, tracking and triangle LFO qualification

`filter_cases.py` adds 19 profiles through both backends:

- Four two-pole static responses (`lpf_2p`, `hpf_2p`, `bpf_2p`, `brf_2p`) at
  resonance 0 and 6 dB, a lowpass/highpass cascade, and an amplitude-order probe.
- Key tracking, positive and negative velocity tracking, their combination,
  and tracking on the second filter. Three separated notes exercise the
  authored keys/velocities without pitch transposition.
- Triangle LFOs at 2 Hz with depths +1200/-1200 cents and 5 Hz/+600 cents,
  plus a 3 Hz combined tracking/cascade profile. Repeated notes start at
  different global phases so a global oscillator cannot satisfy the declared
  voice-local restart. Full audio checks frequency, quarter-cycle initial
  phase, signed depth and restart; repeated-voice residuals are also retained.

The existing explicit `sfizz_rbj` and `sfizz_triangle` import choices are used.
`filter_oracle.py` does not call production coefficient, modulation, generator
or filter functions. It computes cutoff as
`base * 2**((keytrack*(key-keycenter) + veltrack*velocity + depth*triangle)/1200)`.
The triangle starts at zero rising. The time-domain oracle solves the coupled
trapezoidal equations by a 2x2 matrix inverse, retaining independent state for
each filter and voice. This is the declared native topology, not a claim that
time-varying RBJ coefficients have the same state behavior. Static response is
independently specified by the RBJ z-domain equations.

Static and tracking cases measure 500, 1500, 3500 and 7500 Hz in a fixed
quarter-to-half-second window relative to each authored note start. These are
integer-cycle harmonics of the source square wave, after settling. Source
amplitudes come from the exact decoded PCM input, not fitted output gain.
Native response uses the existing filter defaults of `1e-6` dB and `1e-12`
gain at analytical nulls. Reference output-amplitude uncertainty is derived
from the existing pointwise budget: a `2/N` complex projection has error at
most twice that budget. No waveform tolerance changes. Near-zero/absent
reference response is reported without infinite dB values. Expected output
amplitudes at or below that uncertainty bound are unresolved for relative gain:
an absolute-amplitude pass establishes compatibility with the PCM floor, not
precise attenuation in dB. The native dB/null limits do not gate reference rows.

The processing-order probe uses two impulses and a 10 ms linear amplitude
attack. Filtering and constant gain commute, so a constant-volume fixture
cannot establish amplitude/filter order. This probe demonstrably distinguishes
filtering before versus after amplitude at the existing waveform limit.
The import's ordered filter declarations are checked separately; exchanging
two static linear filters in a cascade would not be distinguished by audio.

Three reader-level regression cases verify combined low/high cutoff violations
and an LFO range violation: located diagnostics remain, the static filter is
retained, and unverified cutoff routes are absent. No clamping is introduced.

The pinned enge renderer now supports key event bindings for the offline sampler.
Keyboard, combined key/velocity, second-filter tracking and the combined LFO
profile execute their original routes. The earlier preparation failures and the
follow-up qualification are recorded in the findings. No bindings are removed or
pre-evaluated to bypass the renderer, and sfizz and tolerances remain unchanged.

Three additional filter LFO profiles cover delay, fade-in, and their combination
at two note onsets. The authored oracle gates a phase-shifted triangle before
the cutoff exponential, independently of the imported generator composition.
Delay rounds upward to an output frame; fade begins after that delay. Native
LFO contribution weights alone would apply the fade after exponentiation and
are not used for this SFZ convention.

Ten modulation profiles cover signed pitch LFOs, signed amplitude LFOs, their
delay/fade and combination, symmetric/asymmetric pitch bend, and bend combined
with both LFOs. The independent oracle integrates cents-derived playback
increments and linearly samples the authored PCM source; amplitude modulation
uses `10 ** (depth_db * signal / 20)`. Pitch wheel events occur during held
notes, covering both endpoints, center and intermediate negative/positive values.
The explicit `sfizz_symmetric` bend profile maps the native negative half-range
to sfizz's 8191-step denominator, including the bottom-end plateau. A separate
two-part audio regression checks held-note control isolation and snapshot restore,
with its WAVs and `parts-report.json` retained in the reference output folder.

The pitch and amplitude profiles explicitly select `sfizz_parabolic`: for cycle
phase `p`, the pinned sfizz v1 waveform is `-4*x*(1-abs(x))`, with `x=2*p-1`.
The importer composes this from two correlated triangles and an affine/product
operation, then applies the activation gate before cents/dB conversion. Its
conservative declared source interval is [-2, 2], because generic interval
analysis does not know the triangles are correlated; the actual signal is
bounded by [-1, 1]. Tests include positions between extrema.

The older filter choice remains explicitly `sfizz_triangle`. It is a different
waveform convention from sfizz's default v1 LFO, not evidence of a sfizz defect.

## Captured filter-envelope qualification

The filter matrix also includes eight captured-envelope profiles: release
during delay, attack, decay and sustain; negative depth; zero release; free
running; and combined key/velocity/LFO/envelope modulation. They use the
explicit `portable_exponential` convention. The independent oracle solves
continuous level equations, applies the captured SFZ amplifier release,
and feeds cutoff trajectories into the independent trapezoidal filter solve.
The new fixture uses a held sample so release modulation remains observable.
Existing fixtures and all comparison thresholds remain unchanged.

Shared Python/Rust control conformance and enge's separate two-second 48 kHz
gain regressions verify capture, partitioning and snapshots. Those checks do
not establish sfizz equivalence: its sample advance, terminal capture and
block-observed threshold behavior differ from the explicit portable convention.

The optional [direct-class isolation client](envelope_probe/README.md) separates
envelope values, dynamic filter realization and amplifier release timing,
and reconstructs the frozen player's output without fitted gains or offsets.
It preserves the original acceptance measurements and any truncated render.
Fourteen direct profiles at blocks 64, 256 and 257 include zero amplifier
release and the 6 ms positive release floor. The amplifier diagnostic predicts
sfizz's update-before-output sample convention separately from the unchanged
native/reference acceptance measurement.

## Additional work beyond the prompt

None. Event-binding support in other engines and an upstream float-output pull
request remain separate future work. Sample key/velocity bindings are implemented;
the remaining baseline differences are recorded in the findings.
