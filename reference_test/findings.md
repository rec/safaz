# Initial reference findings

## Expected failures for frozen sfizz differences, 2026-11-21

The reference workflow still builds the same pinned sfizz revision and measures
the same comparisons at their original limits. The waveform expectations name
53 fixtures that failed on both native backends in run 44923385625. A measured
mismatch in those fixtures can be an expected failure. A passing measurement
passes normally. Reports keep the original `passed` flag, actual error,
applicable limit and signed difference WAV. JUnit records the expectation
reason separately. For the listed waveform fixtures this is a case-level
expectation. Changes in their residual magnitude remain visible in the
artifacts.

An audible note whose onset is within one sample of the authored event and
whose last audible sample falls at the 8,192-frame preload boundary or within
the following 256 frames can qualify as a cutoff, provided the authored note
would continue past that window. This allows for the observed filter tail.
A wholly inaudible note lacks that timing evidence and remains a failure.
Missing or malformed WAVs, unavailable comparisons, native regressions and
unlisted waveform mismatches remain failures.

The 64-frame repeatability comparison expects the two previously measured
peak residuals, `0.10699462890625` and `0.10693359375`. Unexpected results in
the 256-frame repeat or at 257 frames still fail unless the compared renders
exhibit the documented cutoff. One expected comparison cannot suppress an
unexpected comparison in the same repeatability test.

Local qualification reports **414 unit tests passed** and **425 passed,
216 expected failures, 121 skips** in the full reference suite, with zero
ordinary failures. The same-block 256-frame repeat differs by
`0.053466796875` in that run and shows the preload cutoff. The standalone
repeatability invocation has exact same-block agreement. Both retain their
original measurements and difference WAVs.

[Run 44928633924](https://github.com/rec/safaz/actions/runs/44928633924) tested
safaz `7de5e79` and passed on all three platforms. All evidence uploads
succeeded.

| Platform | Passed | Expected failures | Skips | Failures / errors |
| --- | ---: | ---: | ---: | ---: |
| Linux x86_64 | 426 | 215 | 121 | 0 / 0 |
| macOS arm64 | 428 | 213 | 121 | 0 / 0 |
| Windows x86_64 | 428 | 213 | 121 | 0 / 0 |

All 128 native render reports on each platform pass with the same maximum
native/authored error, **2.604e-8**. Each platform records 212 expected waveform
failures and the expected 64-frame repeatability result. Linux also records
two expected filter response failures after audible preload cutoffs, in
`filter-static-lpf_2p-0-native` and `filter-tracking-key-numpy`. The two
256-frame renders match exactly on every runner. The 257-frame comparison
is exact on Linux and Windows and differs by one PCM16 step on macOS, within
the original limit.

The downloaded evidence is under
`/tmp/safaz-reference-44928633924/{linux,macos,windows}`. JUnit represents
expected failures as `skipped` elements with type `pytest.xfail`, which
the table counts separately from ordinary skips. The upstream report remains
on hold.

## Windows asset loading and locked reference rerun, 2026-11-21

reccy `4757c0a` supplies a Windows asset opener for the path that previously
failed on `os.O_DIRECTORY`. Windows opens each asset component relative to an
already open directory handle and checks the opened object for reparse points,
including symlinks and junctions. POSIX uses its existing directory-fd walk.
The reccy suite passed 629 tests locally, including nested binary import and
file and directory symlink rejection. safaz passed 414 tests with the new pin.

[First run 44922246111](https://github.com/rec/safaz/actions/runs/44922246111)
uses safaz `bd57d93`. Linux and macOS each report 421 passed, 213 failed,
121 skipped and zero errors, with all 128 native render reports passing.
Windows still could not produce native renders. It replaced the original
missing-constant error with an aggregated `AssetCacheError` during sample
import. Its JUnit totals are 50 passed, 220 failed, 121 skipped and 364 errors.

reccy `878920f` supplies the expanded access mask for synchronous Windows
file reads, with the explicit `SYNCHRONIZE` bit required by
[`NtCreateFile`](https://learn.microsoft.com/windows/win32/api/winternl/nf-winternl-ntcreatefile).
safaz pins that revision and adds a focused installed-wheel snapshot check that
exposes the failing operation directly if the error recurs.
[Run 44923385625](https://github.com/rec/safaz/actions/runs/44923385625)
uses safaz `b40108b`. Both runs use unmodified sfizz
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b` and existing comparison limits.

| Platform | Passed | Failed | Skipped | Errors | Native reports passing |
| --- | ---: | ---: | ---: | ---: | ---: |
| Linux x86_64 | 422 | 213 | 121 | 0 | 128/128 |
| macOS arm64 | 419 | 216 | 121 | 0 | 128/128 |
| Windows x86_64 | 422 | 213 | 121 | 0 | 128/128 |

The binary snapshot check passes on all three platforms. Native audio agrees
with the authored oracle to a maximum error of **2.604e-8** on every runner.
Decoded float32 PCM hashes agree across the three platforms for the unity and
attack-release native WAVs, and for the attack-release NumPy WAV. This closes
the Windows asset-loading blocker and qualifies the bounded native matrix
with the amplifier-release correction on all three platforms.

The workflows still conclude with failure because external comparison
assertions remain active. Windows and Linux have the same 212 external
waveform failures and one block-repeatability failure. For the captured
filter-envelope cases the native/sfizz maximum errors range from **0.00756 to
0.02934** on all three platforms, against the existing **6.303515625e-5**
waveform limit. Repeated 256-frame sfizz renders agree exactly in this run.
The 64-frame render differs by **0.10699463** on Linux/Windows and
**0.10693359** on macOS. The 257-frame comparison stays within the limit:
zero error on Linux/Windows and one PCM16 step on macOS.

On macOS this rerun adds three external failures compared with Linux.
`filter-amplitude-order-native-256` has no audible sfizz note and fails both
waveform assertions. The sfizz notch render `filter-static-brf_2p-6-native-256`
ends at frame 8,561, versus 24,388 on Linux. That is consistent with the known
early cutoff and leaves the 12,000–24,000-frame response window without signal,
adding one response failure. Both native renders pass their authored checks.

All three final artifacts contain JUnit, case reports and WAVs. The downloaded
evidence is under `/tmp/safaz-reference-44923385625/{linux,macos,windows}`; the
first run's evidence is under `/tmp/safaz-reference-44922246111`. The
intermittent-cutoff reproducer remains held for human review before reporting
upstream.

## Amplifier-release mapping correction, 2026-11-14

The amplifier compatibility gap identified below is now corrected at the SFZ
import boundary. `ampeg_release=R` captures the current gain `L`, approaches zero
with time constant `max(R, 0.006)/9` for positive `R`, and switches at `1e-4` to
the 50 ms terminal fade. Zero release skips the exponential stage but retains
the fade; starting below the threshold shortens that fade in proportion to the
entry level. Velocity release modulation targets the time constant before its
positive floor. The exporter recognizes this captured shape, and diagnoses the
former normalized fixed-duration release as unrepresentable.

This changes imported SFZ playback. Existing authored native release curves,
onset/decay mappings, sfizz and every existing acceptance tolerance are unchanged.
uFor expresses the positive time-constant floor; enveLFO evaluates the same
captured stage in Python and Rust. enge's main amplitude adapters support that
stage for synth, sampler, FM and noise. Prepared command and continuation storage
preserves the native callback contract: the focused 18-test allocation-audit run
recorded 100 successful callbacks and zero allocations, reallocations or frees.
The evidence covers main amplitude commands, not all named-generator/Patch paths.

The direct frozen-class comparison retains enge's event/sample convention. At
100 ms, the isolated gain maximum falls from **0.21016455** to **0.001873255**;
the attack-release profile's amplifier-only filtered audio maximum falls from
**0.01482387** to **0.0001193832**. This remaining error still exceeds the
unchanged **0.00006303515625** waveform limit. Frozen sfizz advances the release
before output; a separate source-defined one-sample advance prediction reduces
that audio residual to **1.7925e-7**. No offset is applied to acceptance or native
playback. With a 1 ms authored release, the 6 ms positive floor makes this sample
convention more visible: gain error **0.030766785**, filtered audio error
**0.0014568163**, predicted residual **1.57685e-7**. Zero release gives filtered
audio error **3.19579e-5** and predicted residual **2.49072e-6**. These are
256-frame direct-class measurements with the same source and TPT filter.

The dynamic filter realization, filter-envelope event conventions, player MIDI
clock/sample traversal and intermittent frozen-source cutoff documented below
remain separate factors. The correction does not establish waveform equivalence
and does not reclassify deliberate native conventions as sfizz bugs.

Qualification on macOS arm64 used a noneditable candidate enge wheel built from
the isolated integration worktree. safaz's **414 unit tests pass**. Fourteen
imported-control profiles and **42 direct probes** cover blocks 64, 256 and 257;
all 42 amplifier advance predictions pass, with maximum audio error
**2.49072e-6**. Imported amplifier control error is at most **2.77556e-15**.
The eight-profile external filter batch records **48 native checks passed,
32 external waveform assertions failed and 16 static-response checks skipped**;
maximum native/oracle error is **2.60397e-8**. This includes the combined LFO case,
whose independent native triangle convention is retained.
The full candidate native reference matrix reports **389 passed, 366 skipped**;
the skips require an external renderer/probe or apply only to static filters.

The seven full-player reconstructions record **six passed and one failed**.
Successful predictions differ from actual frozen output by at most **4.67971e-5**.
The failed sustain-release render cuts its first note off early: last audible
frame **8,542**, versus native **42,448**, while its second note plays through.
The first onset is frame 274, placing this near the known 8,192-source-frame
cutoff plus filter tail. Prediction error is **0.0719670**. This render is retained
without retry; it is separate from the release mapping. The combined run totals
**54 passed, 33 failed, 16 skipped, 323 deselected**.

Disposable generated evidence is under
`/tmp/safaz-amplitude-release-law-20261114` (direct traces and three-channel
amplifier WAVs) and `/tmp/safaz-amplitude-candidate-20261114` (ordinary comparison
reports, WAVs and full-player reconstructions), with the latter's JUnit report
alongside the directory. The tracked probe/test commands reproduce these outputs;
sfizz remains clean at `f5c6e29f23b8057867c08e88f5f6ac6738baa30b`.
The candidate native matrix and JUnit output use
`/tmp/safaz-amplitude-native-candidate-20261114` and its adjacent XML file.

Final qualification replaces the candidate with the normal noneditable wheel
from the committed lock: uFor `fcf6f59`, enveLFO `181bad8`, enge `2c73c32`.
The locked safaz unit suite again reports **414 passed**. All **62 targeted
native filter and imported-control checks pass**; artifacts and JUnit are under
`/tmp/safaz-amplitude-locked-20261114` and its adjacent XML file. enge's full
suite reports **3,505 passed, 29 skipped**, followed by **22 passing** release
and newly landed de-esser tests together with allocation auditing. uFor's
suite reports **1,613 passed**, enveLFO's Python suite **217 passed**, and the
shared Rust snapshot/preallocated-command tests pass. Ruff, formatting, typing,
pyupgrade and diff checks pass for the changed Python code.

## Filter-envelope isolation, 2026-11-14

**No implementation defect was found in the bounded portable filter-envelope
profile. A pre-existing amplifier-release mismatch on our side of sfizz
compatibility was isolated.**
The latter belongs to our conversion boundary, not to sfizz: the importer maps
`ampeg_release` to a normalized fixed-duration curve, which is not sfizz's
captured exponential release plus terminal fade. Rendering that declared native
curve is correct; it does not reproduce the frozen reference's release. Playback,
import diagnostics, dependency pins, sfizz and all existing limits remain
unchanged in this investigation.

The previous mixed-case residuals did not isolate `fileg_*`. A new
[diagnostic client](envelope_probe/README.md) links directly to unchanged frozen
sfizz classes, without copying their envelope or filter implementations. Twelve
profiles at block sizes 64, 256 and 257 hold the source, gain, cutoff depth and
amplifier policy fixed while independently exchanging envelope values and
filter realizations. This removes MIDI timing, source loading and pan from the
component comparisons. A constant-cutoff control checks the static response.
The existing independent TPT solve is extracted into one reusable function;
its equations and the original full-waveform acceptance tests are unchanged.

### Component results

All twelve imported filter-envelope profiles agree with the independent
continuous equations at the sampled rational observation times: maximum error
is **8.604228440844963e-16**. The imported amplifier agrees with its declared
normalized curve within **2.55351295663786e-15**. Together with the original
NumPy/native audio and snapshot regressions, this places the discrepancies in
the compatibility conventions, rather than an error executing the portable
filter envelope. This is evidence for the bounded tested profile, not proof
about every possible envelope or future extension.

The following audio differences use the same held 500 Hz source, declared
master/mono-center gain and 48 kHz rate, with blocks of 256. Only the named
factor changes; maxima from separate experiments must not be added together.

| Profile | Envelope law only, same TPT filter | Filter realization only, same portable envelope | Amplifier law only, same TPT/filter envelope |
| --- | ---: | ---: | ---: |
| Release during delay | 0.01071219 | 0.00090047 | 0.01485146 |
| Release during attack | 0.00005963 | 0.00248852 | 0.01482387 |
| Release during decay | 0.00003664 | 0.00202190 | 0.01483400 |
| Release during sustain | 0.00006039 | 0.00138823 | 0.01483392 |
| Negative depth | 0.00007160 | 0.00295600 | 0.01498370 |
| Zero release | 0.00002436 | 0.00119888 | 0.01492249 |
| Free-running | 0.00005636 | 0.00287521 | 0.01487828 |
| Constant cutoff | 0 | 0.00000000572 | 0 |

Classification:

- **Portable filter-envelope convention:** sfizz advances before output and
  can defer release during onset delay. The portable envelope releases
  immediately from its observed level. Releasing during a 100 ms delay at
  50 ms therefore gives a level difference as large as **0.19777403**; this is
  an explicit event-semantics difference, not roundoff. Other cases expose
  float accumulation, threshold/terminal-transition rules and block-sensitive
  release timing. For example, the attack-release envelope level difference
  is about `4.17e-5` with 64-frame blocks and `9.58e-4` with 256-frame blocks.
  The portable state is block independent by design.
- **Dynamic filter convention:** frozen sfizz's
  [SfzFilter.cpp](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/SfzFilter.cpp)
  samples cutoff every **16 frames**; its
  [generated low-pass](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/gen/filters/sfzLpf2p.hxx)
  smooths coefficients with a **1 ms** time constant and uses a transposed
  biquad realization. The declared native filter is TPT with per-sample cutoff
  updates. Their static RBJ transfer functions agree, but their changing-state
  behavior differs. Identical envelope values still produce the errors in the
  middle column; the constant control reduces that to `5.72e-9`. This is not
  an envelope, gain or Q conversion defect.
- **Our existing amplifier-release compatibility gap:** at a nominal 100 ms,
  the native gain is `1 - expm1(-5*t/0.1)/expm1(-5)` until it reaches zero at
  100 ms. The frozen sfizz release instead multiplies by `exp(-9/(0.1*48000))`
  each sample until `1e-4`, then applies its terminal fade. The gain difference
  peaks at **0.21016455**, about **14.48 ms after note-off**. The isolated
  audio error of about `0.0148` explains why the mixed tests can differ at the
  `0.015` scale without a filter-envelope implementation error. This mapping
  predates the new filter envelopes and has no explicit alternate-law selector.
  It must not be described as a sfizz bug or dismissed as numerical noise.
  Correcting it would change playback and needs a separate decision.

The combined profile's 600-cent envelope component also passes the independent
control check. Its full LFO comparison retains the separately documented native
triangle versus sfizz parabolic convention; that is deliberately excluded from
the envelope-only factor experiment.

### Full player reconstruction

The diagnostic also predicts the entire signed sfizz output for the seven
profiles without LFOs. It uses the source-audited fmidi double clock and strict
event comparison, the single repeated source sample after a voice's first
block, and the actual frozen sfizz amplifier, filter envelope and filter
classes. There is **no fitted gain, event-offset search, time alignment or
threshold change**. This explanatory prediction is separate from the unchanged
native/reference acceptance measurement, which remains a failure.

Six fresh upstream renders match the prediction over the full authored horizon
within **4.66108e-5 to 4.67971e-5**, below the existing **6.303515625e-5** limit.
The seventh, decay-release, has both notes cut off near 8,192 source frames:
the first last exceeds the audibility threshold at **8,542**, and the second
at **133,293**. Its normal-output prediction fails by **0.07196711** and is
retained as a failed test, without retry or exclusion. This is consistent with
the previously investigated preload-length truncation and filter tail; no new
claim about the precise thread interleaving is needed for this isolation.

For that seventh profile, the SFZ, sample and MIDI bytes were compared with the
retained normal Linux evidence from run 43600333721 and are identical. The same
prediction agrees with that normal reference at about **4.7e-5** over all
250,000 authored frames, using the documented float-decoded difference command.
Thus every normal non-LFO profile is accounted for within the existing budget
once the known client/source behavior, sfizz amplifier law and filter realization
are used. There is no unexplained normal-output residual requiring a change to
the portable filter-envelope implementation.

Verification: **48 direct/control checks pass**; the seven fresh full-player
checks give **6 passes and the retained cutoff failure**. The original **399
safaz unit tests pass**, along with Ruff, formatting, type checking and pyupgrade.
The complete local native matrix passes **387 tests**, with **360 external or
probe-related skips** and zero failures/errors; its 128 native/authored case
comparisons all pass. Evidence is retained under
`/tmp/safaz-envelope-isolation-full-native-20261114`.
No additional CI workflow was dispatched for this diagnostic-only change.
Windows remains blocked by the previously recorded reccy asset-import defect;
these new direct measurements were made locally on macOS arm64 with AppleClang
16, CMake 3.31.10 and the unchanged pinned source/submodules.

Generated traces, nine-channel control/audio WAVs, paired amplifier WAVs and
component reports are in `/tmp/safaz-envelope-isolation-qualified-20261114`.
Fresh player evidence and predictions are in
`/tmp/safaz-envelope-player-resynthesis-20261114`; earlier exploratory outputs
are disposable as well. The C++ client, CMake build, pytest driver and exact
reproduction instructions are tracked under `reference_test/`. No development
source or irreplaceable instructions live only in temporary directories.

## Captured filter-envelope implementation, 2026-11-14

The approved bounded implementation now spans uFor `8046380`, enveLFO
`ea35332` and enge `af2c476`. safaz pins those revisions and exposes the explicit
`filter_envelope_response="portable_exponential"` import convention. The default
continues to diagnose active filter envelopes. The eight basic `fileg_*` fields
map to a named voice modulation Envelope and a signed exponential cutoff route.
Combined key, velocity, LFO and envelope cutoff bounds are checked together.

The generic stage captures its incoming level, resolves the threshold crossing
and terminal fade once per phase, and retains ordinary resolved segments in
continuation state. Derived durations round to nearest nanoseconds, ties to
even, before conversion to a native frame clock. Python and Rust share
conformance vectors; enge tests cover release during delay, attack and sustain,
partitioned rendering and JSON snapshot restoration, using two-second 48 kHz
WAVs. Voice-amplitude integration, effects, nested Stages and repeated envelopes
remain outside this bounded implementation.

Local verification: uFor **1,598 passed**; enveLFO **217 passed** plus its Rust
core tests; enge **3,466 passed, 29 skipped** with one development-tool collection
error subsequently fixed and verified by its six passing tests. The final enge
focused run passes all **12** captured-envelope and development-tool cases.
safaz's **399** unit tests pass. Changed Python passes Ruff, formatting, type
checking and pyupgrade; Rust formatting and diff checks pass.

Eight new reference profiles exercise release during delay, attack, decay and
sustain, negative depth, zero release, free-running decay, and combined cutoff
modulation. Both installed-wheel backends pass all **48** local native assertions
against independent continuous equations. Maximum waveform residuals range from
`1.793833696951199e-6` to `2.0479600224145355e-6`, below the unchanged
`2/32768 + 2e-6` limit. The **48** external assertions were skipped locally
because no sfizz build was configured. Generated evidence is in
`/tmp/safaz-filter-envelope-native-20261114`; these WAVs and reports are disposable
outputs, and all fixture generation and measurement code is tracked.

This establishes the portable convention, not sample-exact sfizz equivalence.
The pinned source advances envelopes before output, retains a pre-crossing
release level and observes some decay transitions at processing boundaries.
The portable convention uses continuous, block-independent crossings and
immediate release from the observed value, including during onset delay.
The dedicated three-platform run below retains these differences; sfizz
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b` and all existing tolerances remain
unchanged.

### Installed-wheel reference qualification

The complete local native matrix reports **375 passed, 317 external-reference
skips**, with zero failures/errors. Its 128 case/backend reports all pass their
native/authored comparison. Evidence is retained under
`/tmp/safaz-filter-envelope-full-native-20261114`.

[Run 43600333721](https://github.com/rec/safaz/actions/runs/43600333721) tests
safaz `586f0de0af88cf3d76bcbb4d1b9f4432025b8cbf` with non-editable installations:

| Platform | Passed | Failed | Skipped | Errors |
| --- | ---: | ---: | ---: | ---: |
| Linux x86_64 | 407 | 213 | 72 | 0 |
| macOS arm64 | 407 | 213 | 72 | 0 |
| Windows x86_64 | 6 | 6 | 0 | 680 |

Linux and macOS complete all 128 native renders; every authored comparison
passes, including all existing cases. Their decoded float32 native WAV samples
are identical across platforms. Container hashes differ, so the comparison uses
FFmpeg's decoded PCM SHA-256, rather than whole-file hashes. The eight new
profiles contribute **48 passes, 32 external waveform failures and 16
inapplicable static-response skips** on each platform. The other 181 failures
are the retained older comparison/repeatability categories. Corrected
parabolic pitch/amplitude LFOs now have macOS comparison evidence too.

For the new envelopes, normal sfizz/authored maximum errors range from
`0.014912269911333133` to `0.029344978386185765`, well above the unchanged
`6.303515625e-5` limit. Both new waveform assertions fail for every profile and
backend. One macOS `filter-envelope-zero-release-native-256` reference render
has a larger `0.07201005947368476` residual: its first note last exceeds the
audibility threshold at frame **8,541**, versus **23,393** in Linux's normal
reference render and **24,164** in the authored render. Its second note ends
at frame **148,144**, matching the normal reference. This is consistent with
the previously investigated intermittent preload cutoff plus filter/release
tail; this run does not independently prove the thread interleaving. The bad
render is retained, without retry or exclusion.

The remaining differences are not all first-onset or cutoff effects. In the
Linux attack-release case, the second note begins at the authored frame
125,025 in both renderers. Inspecting the retained
`reference-authored-difference.wav` with
`ffmpeg -i FILE -af 'atrim=start_sample=125025:end_sample=137025,astats=metadata=0:reset=0' -f null -`
gives a peak residual of **-39.340060 dBFS** before note-off. The following
6,000-frame release window gives **-36.529125 dBFS**. These are diagnostic
windows with no alignment or gain fitting; full-horizon failures remain the
acceptance result. They contain the existing sample traversal/amplifier
conventions as well as filter-envelope behavior, so their residuals do not
isolate an envelope implementation bug. The declared continuous convention
and existing triangle/parabolic filter-LFO difference are deliberate choices;
attributing every residual to sfizz or to sample-update rounding would be
unsupported. Isolating the remaining external differences is separate work.

Repeated 256-frame sfizz renders agree in this invocation on all three
platforms. The 64-frame comparison still fails: maximum difference is
`0.10699462890625` on Linux/Windows and `0.10693359375` on macOS. The 257-frame
comparison passes, at zero difference on Linux/Windows and one PCM16 step on
macOS. This does not establish general reference repeatability.

Windows builds the native dependencies and unmodified sfizz successfully, but
the pinned reccy `b44b643832ce02ed16154c6e728bdfd0f0277c9d` asset import calls
`os.open(root, os.O_RDONLY | os.O_DIRECTORY)` before rendering. Windows has no
`os.O_DIRECTORY`, so `AttributeError` blocks all 128 native cases and their
dependent reference fixtures. Three diagnostic cases and two pitch-bend checks
also fail there; the sixth failure is the independent repeatability assertion.
The six passes are measurement checks. Windows has **no native audio
qualification**, and its pending case reports must not be counted as successful
renders. This pre-existing reccy portability defect also affects old profiles;
fixing that fifth repository and refreshing its pin requires separate scope.

All three artifacts were downloaded to
`/tmp/safaz-filter-envelope-ci-43600333721/{linux,macos,windows}`. They retain
JUnit, inputs, manifests, WAVs where rendering completed, signed differences
and compiler metadata. The tracked workflow retains uploads for 14 days.
These directories and generated hashes are disposable evidence; no handwritten
development code is stored there. Implementation, tests and reproducible
generation commands are committed in the four owning repositories.

The harness is implemented, but baseline audio equivalence is **not established**.
The envelope and sample-velocity binding blockers are fixed in enge. Both
backends now complete every baseline render and match the authored oracle;
comparisons with sfizz still fail. Earlier pinned runs below are retained for
comparison. Upstream sfizz remains unchanged; the accepted SFZ pan convention
is explicit in the later implementation and qualification records.

The latest batch and LFO waveform correction are recorded under "Modulation
batch and waveform correction" below. Earlier filter CI evidence is recorded under "Key event binding follow-up"
below; "Filter, tracking and triangle LFO qualification" records the initial
filter matrix; the preceding "Independent authored checks and pan
qualification" records the pan matrix. "Gain and off-center pan equation audit" separates
conventions, numerical differences and implementation defects. "Per-instrument pan-law
implementation" records the accepted convention and local verification;
earlier baseline numbers used the previous gain model.
"Intermittent gain-output investigation" below traces the anomalous first-note
cutoff to output from the pinned sfizz executable, independently of our harness.
Earlier access failures and pending-build statements describe
their original sessions and are superseded by the follow-ups.

## Local run, 2026-10-09

Environment: macOS 14.5 arm64, Python 3.13.12, AppleClang 15, CMake 3.31.10.
sfizz revision: `f5c6e29f23b8057867c08e88f5f6ac6738baa30b`, clean tracked tree
and matching recursive submodules. enge revision:
`0292931487bcee6a7bae32f16e1f6b7712739b43`. uFor revision:
`e24e9aea1323c998c17f855f8ba5c776d8506da0`.

The external suite reports **4 passed, 9 failed**:

- Four injected measurement faults are correctly rejected.
- All eight conversion fixtures import completely and produce the authored
  native region-selection actions. Both backend variants then fail preparation
  with `Only held linear envelopes are implemented`. SFZ decay/release segments
  have curve −5 even at zero duration; enge rejects those shapes. No native audio
  or native/reference difference is available until preparation succeeds.
- The reference repeatability test fails its block-size comparison. Identical
  256-frame renders agree in this invocation, but 64-frame output differs by
  a maximum of 0.10693359375 over the declared interval. The 257-frame comparison
  passes this invocation at one PCM16 step. Earlier invocations also showed a
  larger 257-frame difference. Stability remains unverified.

The unity reference and authored oracle both begin at frame 275 and last exceed
the audibility threshold at frame 24274. Reference left peak is
0.053497314453125; authored left peak is 0.05363027365486068. Their full waveform
maximum difference is 0.10712758810798567, exceeding the predeclared limit
`2/32768 + 2e-6`. Correct onset alone does not establish matching playback.
No gain fitting, time shifting or threshold relaxation was used to accept it.
Investigate the remaining source traversal, gain/pan and block differences before
asserting which implementation is wrong.

## Audited client constraints

- Output is stereo PCM16. The bundled dr_wav conversion maps zero to −1;
  its equation bounds unclipped error by two PCM16 steps.
- Master volume defaults to −7.35 dB and has no client override. Native output
  uses that declared multiplier, not a scale inferred from a reference render.
- sfizz automatically connects default CC7/CC10/CC11 when unused. Default CC7
  is 100, causing extra attenuation. Fixtures explicitly set CC7=127 through
  supported SFZ syntax and request a native MIDI binding. CC10 retains its
  default 0.5 and CC11 its default 1.0.
- Linear interpolation is quality 1. The client enables freewheeling and
  loads the SFZ before starting its MIDI player.
- fmidi terminates at the final channel event, ignoring a delayed EOT marker.
  A final unused CC1 reset establishes the authored horizon without inventing
  a note. Output still rounds to a whole block; raw lengths are recorded.
- Velocity 1's relative gain cannot be meaningfully verified at PCM16 precision.
  Its absolute residual can be recorded, but its gain ratio remains unresolved.

The dedicated Linux/Windows/macOS workflow is manual and retains failing
comparison artifacts. Its matrix has not yet been executed. Cross-platform
audio consistency and the native rendering stage remain outstanding.

## Zero-duration envelope follow-up, 2026-10-09

enge revision: `1bcb76566b813a1566afe0bdf1ed3092e40ed278`. uFor revision:
`5cea0275f1e3cac05540a1d6c8561063a2c94ab1`, matching enge's existing dependency
lock. The compatible uFor pin is required by the current enge Latch imports.

enge now accepts curve metadata on amplitude-envelope phases whose duration is
exactly zero. Those phases already jump immediately to their endpoints in both
renderers; the fix changes only their validation. Held voice/seconds envelopes
and linear nonzero-duration phases remain the accepted profile. Positive-duration
curved attack or release phases still raise an error.

Six focused cases pass, covering zero-duration jumps between linear phases,
linear and instant releases on NumPy/native backends, and positive-duration curve
rejection. WAV regressions contain one second of 48 kHz audio. The full enge run
reported 1,067 passes, 21 optional Rubber Band skips, and one outdated rejection
fixture. That fixture now uses a nonzero duration; its corrected case passes
on rerun. Ruff, formatting, type checking and pyupgrade checks pass.

safaz's 334 unit tests pass with the new pins. The unchanged reference fixtures
still report **4 passed, 9 failed**, but the eight native preparation failures
are now `Only control and envelfo bindings are implemented`. Imported velocity
uses an EventBinding, which enge does not yet consume. Complete import and
authored region selection continue to pass; native audio remains unavailable.

The reference-only repeatability failure also remains: identical 256-frame
renders agree in this invocation, the 64-frame render differs by a maximum of
0.10693359375, and the 257-frame comparison differs by one PCM16 step. Reference
source, fixtures, settings, oracle equations and acceptance thresholds were not
changed for this rerun. Cross-platform execution remains unverified.

## Sample velocity binding follow-up, 2026-10-15

enge revision: `06cdefe51cd5743cf8829eeff869a0c84e2442b9`. Its tested Python
dependency revisions are now pinned in safaz: Ufor
`9b3b0cd6cd65f3af1015ae5b333e1c2e0ee681d6` and enveLFO
`a9213ce9d99602866022339975ae5469e7784985`.

Offline sample instruments now accept voice-scoped velocity EventBindings.
Each declared source captures the prepared VoiceStart's velocity as an
unsmoothed constant. Existing routes determine its effect; no automatic gain
is added. Voice identity and the value survive snapshot/restore, later notes
and controller changes. Key EventBindings and bindings in other offline engines
or native live registration retain their validation restrictions.

Five focused cases cover instrument/slot declarations on both backends,
overlapping voices, controller-name collisions, velocities 0/1/64/127 in MIDI
units, releases, snapshot round trips and rejected key bindings. Audio
regressions write two-second 48 kHz WAVs. The full enge suite passes 1,146 tests,
with 21 optional Rubber Band skips. Changed production files pass type checking;
the whole-package check still reports two pre-existing return-type errors in
unchanged `enge/native.py`. Ruff, formatting and pyupgrade checks pass.

safaz's 340 unit tests pass with these pins. The unchanged reference suite still
reports **4 passed, 9 failed**, now entirely at comparison assertions:

- All eight imports, authored selections and native renders complete. Reference,
  native and signed difference WAVs are retained for every case.
- All eight native-versus-authored comparisons pass. Maximum errors below apply
  to both NumPy and native backends, before WAV output quantization.
- All eight native-versus-sfizz waveform comparisons fail the unchanged
  `2/32768 + 2e-6` limit. The four injected measurement faults remain detected.

| Fixture | Native vs authored maximum error | Native vs sfizz maximum error |
| --- | --- | --- |
| Unity | 0 | 0.10712758810798567 |
| Gain/velocity | 6.98e-19 | 0.21375695224626184 |
| Pitch | 0 | 0.10712758810798567 |
| Regions | 1.73e-18 | 0.10712758810798567 |

Reference repeatability also still fails: the repeated 256-frame render agrees
exactly, the 64-frame comparison has maximum error 0.10693359375, and the
257-frame comparison differs by one PCM16 step. Raw output lengths remain
150016/150016/150016/150088 frames for the declared 150000-frame interval.

sfizz was rebuilt from the same clean pinned tree and recursive submodules,
using the original build settings. No fixture, reference setting, authored
equation, alignment rule or tolerance changed. These results establish native
agreement with the authored baseline, not SFZ playback equivalence. Velocity 1's
relative gain and cross-platform reference consistency remain unresolved.

## Unity investigation, 2026-10-16

The unity disagreement is explained locally by the pinned reference's MIDI
dispatch, voice-age bookkeeping and stereo panning. A diagnostic calculation
from those source equations reproduces **every decoded PCM16 sample**, including
padding, in all four retained and four freshly rendered repeatability WAVs.
This calculation is evidence about sfizz, not a replacement acceptance oracle.
The authored equations, native rendering, fixtures and tolerances are unchanged;
the reference comparisons still fail.

The platform, compiler, sfizz revision and build remain those recorded above.
The executable SHA-256 is
`9cfe47514f8e968aa1660a3f06e8d4c8b446b42a6b421afc8b210818be2a59d0`.
Tracked sfizz source and recursive submodules were checked again and are clean.

### Event placement and the first block

The authored onset is frame 275. The actual reference onset is **274**.
`sfizz_render.cpp:210-211` advances fmidi by one sample before dispatching events
with the current zero-based output-frame delay. In
`external/fmidi/sources/fmidi/fmidi_mini.cpp:55-78`, the player first increments
its time, then dispatches while that time is strictly greater than the event's
timestamp. At this fixture's onset, 275 repeated double-precision additions of
`1/48000` give `0.005729166666666685`, exceeding `11 * 0.5 / 960`,
`0.005729166666666666`. The callback therefore dispatches at output frame 274.
This result is specific to the tested timestamp and arithmetic; a universal
one-frame correction is not justified.

The earlier reported onset of 275 was misleading: `harness.measure_notes`
only searches from the authored onset. Its window excludes frame 274.
The existing whole-horizon waveform comparison does include that frame and
correctly fails. The reporting gap does not invalidate its residual measurement.

There is a second timing effect in
[Voice.cpp](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Voice.cpp#L819).
The first render increments `age_` by the full block length, then assigns
`min(age_ - triggerDelay_, 0)`. For this note that sets the age back to zero.
`fillWithData` at lines 1106-1112 consequently clears the first source-position
jump again on the next block. Since the previous block saved its final source
position, that sample is repeated once. At block size 256 this happens at output
frame 512, cancelling the initial one-frame lead for subsequent source edges.

| Block size | Reference onset | Repeated-source frame | Reference edges near onset |
| --- | --- | --- | --- |
| 64 | 274 | 320 | 274, 323, 371, 419, 467, 515 |
| 256 | 274 | 512 | 274, 322, 370, 418, 466, 515 |
| 257 | 274 | 514 | 274, 322, 370, 418, 466, 515 |
| Authored | 275 | None | 275, 323, 371, 419, 467, 515 |

At 256 frames, the only native/reference residuals exceeding 0.001 occur at
frames **274, 322, 370, 418 and 466**. At 64 versus 256 frames, they occur at
322, 370, 418 and 466. Linear interpolation at this fixture's integer source
positions introduces no fractional-position error. A global time shift would
make the already aligned later edges incorrect.

### Stereo level and the odd block size

[Voice.cpp:989-1030](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Voice.cpp#L989)
applies both pan and position stages to stereo data, then multiplies by
`1.9952623149688797` (+6 dB). Even ideal center coefficients of `sqrt(0.5)`
would leave a multiplier of `0.9976311574844399`, rather than unity.

The ARM path adds a small channel imbalance.
[Panning.cpp:18-98](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Panning.cpp#L18)
builds its table using `cos(i * pi / (2 * 4094))`. At center, the scalar path
indexes 2047 for both channels. The NEON vector path instead indexes 2048 for
left and 2046 for right, using 4095 in its index calculation. Rounded to
float32, these coefficients are `0.7068354487419128` and
`0.7073780298233032`. Applying each twice and the fixed +6 dB multiplier gives
approximately `0.9968656301498413` left and `0.9983966946601868` right.
The default full stereo width preserves the channels here.

Apply those source-derived stages, the existing -7.35 dB master gain and the
audited dr_wav conversion in float32. The resulting plateau integers match
the reference exactly:

| Source left/right | Reference PCM16 left/right |
| --- | --- |
| +0.125 / -0.0625 | 1751 / -878 |
| -0.125 / +0.0625 | -1753 / 876 |
| 0 / 0 | -1 / -1 |

For 257-frame blocks, each block's final frame takes the scalar pan path while
its first 256 frames take the vector path. Those tail samples explain the
one-PCM16-step difference from 256-frame output in these runs. No measured gain
ratio was fitted. These are implementation-specific stereo factors, not an
SFZ import rule or justification for changing enge's generic gain semantics.

### Reproduction and remaining limits

Run the existing repeatability test with a fresh output directory:

```sh
uv run --no-sync pytest -q \
  reference_test/test_reference.py::test_reference_repeatability_across_blocks \
  --require-reference \
  --sfizz-source /private/tmp/safaz-reference-velocity/sfizz \
  --sfizz-build /private/tmp/safaz-reference-velocity/build \
  --sfizz-render /private/tmp/safaz-reference-velocity/build/library/bin/sfizz_render \
  --reference-output /private/tmp/safaz-unity-investigation --tb=short
```

The fresh test fails the unchanged across-block assertion, with the same raw
lengths and errors as October 15. Repeated 256-frame PCM is identical; 64 versus
256 has maximum error `0.10693359375`; 257 versus 256 has maximum error
`3.0517578125e-05`. Local diagnostic script/output are retained alongside these
WAVs as `analysis.py` and `analysis.txt`; the original manifests and WAVs remain
under `/private/tmp/safaz-reference-velocity/results`.

The diagnostic reconstruction uses source index `frame - 274` until the first
block boundary after onset, then `frame - 275`; indices outside `[0, 24000)`
produce silence. Use the original 96-frame square period and channel ratio,
apply the two per-channel pan coefficients, compensation and master gain with
float32 multiplication, then the audited PCM16 conversion. For odd blocks use
the scalar center coefficient on the final `block_size % 4` frames. This
predicts all samples in the eight inspected WAVs with zero decoded mismatch.
It does not alter any harness comparison or acceptance status.

This establishes causes for the inspected local unity renders. It does not
explain every other fixture, qualify Linux/Windows, or resolve the previously
observed larger 257-frame differences from older invocations. Those remain
unverified. No upstream patch or importer/renderer behavior change was made.

## Onset reporting follow-up, 2026-10-19

The reporting fix in safaz revision `92b5848` searches timing windows separated
by midpoints between authored note starts, beginning at frame zero and ending
at the declared horizon. Reports include each expected onset and the half-open
timing window. These fixtures have separated audible notes; the method does
not claim to attribute overlapping voices. Existing channel-level windows,
audibility threshold and whole-horizon acceptance limits are unchanged.

The new focused case covers an early first note, a later note, PCM16 silence,
window boundaries and unchanged RMS measurement. It writes a 150000-frame,
48 kHz WAV. That case and the four injected measurement-fault cases pass.
All 340 normal unit tests, Ruff, formatting, type checking, pyupgrade and
`git diff --check` pass.

A fresh local run, retaining the same sfizz build, reports **5 passed, 9 failed**.
The unity report now correctly records reference onset **274**, authored onset
**275**, and final audible frame 24274 for both. Its native/reference maximum
error remains `0.10712758810798567` and RMS error `0.00045428488903197543`.
All eight native/authored comparisons still pass; the eight reference waveform
comparisons and across-block repeatability still fail. Reports and WAVs are
retained under `/private/tmp/safaz-onset-reporting-20261019`.

The fix was pushed before attempting the existing Linux/Windows/macOS workflow
on `main`. GitHub rejected `gh workflow run reference-test.yml --ref main` with
HTTP 401, `Requires authentication`. No matrix run was created, and the workflow
run list remains empty. Restoring Actions dispatch access, or manually running
[SFZ reference comparisons](https://github.com/rec/safaz/actions/workflows/reference-test.yml)
on this revision, is required to collect that evidence. No cross-platform
qualification is claimed. sfizz, fixtures, dependency pins and tolerances
remain unchanged.

## First matrix run, 2026-10-19

The user manually started
[run 39245504713](https://github.com/rec/safaz/actions/runs/39245504713)
at safaz revision `b89d091736f2f3bc535d23247fa7dad51a38c5fc`, which includes
the onset-reporting fix. All three jobs completed with failure:

| Platform | Last successful stage | Failed stage |
| --- | --- | --- |
| [Linux](https://github.com/rec/safaz/actions/runs/39245504713/job/118036328922) | Build upstream offline client | Compare and preserve findings, exit 1 |
| [Windows](https://github.com/rec/safaz/actions/runs/39245504713/job/118036329148) | Install locked reference dependencies | Configure unmodified sfizz, exit 1 |
| [macOS](https://github.com/rec/safaz/actions/runs/39245504713/job/118036329289) | Configure unmodified sfizz | Build upstream offline client, exit 2 |

Every job successfully uploaded its evidence artifact. However, this session
can read run/job metadata and annotations but cannot retrieve the evidence:
artifact downloads return HTTP 401, `Requires authentication`, and job-log
requests return HTTP 403, `Must have admin rights to Repository`. Check-run
annotations contain generic exit codes without the underlying errors.

Windows and macOS did not reach audio comparisons. Linux reached the comparison
step, but without its output or artifacts, no test counts, render completion,
onset coordinates or waveform measurements can be established. Its failed step
alone does not establish that the known local waveform assertions were the
cause. No cross-platform audio agreement or disagreement is inferred from
these job conclusions.

Run, job and artifact metadata are retained locally as
`/private/tmp/safaz-reference-ci-39245504713-{run,jobs,artifacts}.json`.
Failed-step output and access to the uploaded reports are needed before fixing
the setup failures or comparing platform results. sfizz, the workflow, fixtures
and tolerances remain unchanged.

## Windows generator follow-up, 2026-10-19

The user supplied the Windows configuration failure from run 39245504713.
CMake selected `NMake Makefiles`, but `nmake -?` failed because the executable
was unavailable; CMake then reported unset C and C++ compilers. This failure
occurred before sfizz compilation or audio comparisons.

The workflow now explicitly passes `-G "Visual Studio 17 2022" -A x64` on
Windows, using the installed Visual Studio build system and the existing
`--config Release` build command and `Release/sfizz_render.exe` path. Linux
and macOS retain their existing generator selection. The installed generator
is listed in the
[Windows 2025 image inventory](https://github.com/actions/runner-images/blob/main/images/windows/Windows2025-Readme.md#visual-studio-enterprise-2022),
and its platform flag is documented by
[CMake 3.31](https://cmake.org/cmake/help/v3.31/generator/Visual%20Studio%2017%202022.html).

YAML parsing and `git diff --check` pass. Windows execution remains pending a
new workflow run; these local checks do not establish that sfizz builds or
renders successfully on that platform. No sfizz source, dependency pin,
comparison fixture or tolerance changed.

## macOS compiler follow-up, 2026-10-19

The supplied macOS log identifies four fatal errors in the pinned bundled
`external/atomic_queue/include/atomic_queue/atomic_queue.h`, at lines 403, 409,
532 and 538: `template` precedes a function name without a template argument
list. The same header is included by multiple translation units, repeating
these errors. The unused-variable and NaN warnings did not stop the build.
[Clang 19's release notes](https://releases.llvm.org/19.1.0/tools/clang/docs/ReleaseNotes.html#resolutions-to-c-defect-reports)
document the stricter template syntax check.

The workflow now selects the installed Xcode 16.2 developer directory before
sfizz configuration. `xcrun --find clang` and `xcrun --find clang++` set `CC` and
`CXX`, while `DEVELOPER_DIR` keeps SDK discovery on that Xcode installation.
The compiler version is printed in the job log. This selection happens after
installing the locked Python dependencies; it applies to the reference build
without changing its source or disabling the diagnostic. Xcode 16.2 is listed
in the
[macOS 15 ARM64 runner inventory](https://github.com/actions/runner-images/blob/main/images/macos/macos-15-arm64-Readme.md#xcode).

Local verification compiles the unchanged atomic_queue header in syntax-only
C++17 mode: Apple Clang 15 accepts it, while Homebrew Clang 23.1.3 reproduces
the same four errors. The existing complete local sfizz build also uses Apple
Clang 15. Xcode 16.2 is unavailable locally, so its complete hosted build remains
pending a fresh workflow run. YAML parsing, shell syntax and `git diff --check`
pass; no Python or fixture data changed, so pytest was not rerun. sfizz and
submodules, dependency pins, DSP build options, fixtures and comparison
tolerances remain unchanged.

## Evidence collection and matrix rerun, 2026-10-19

GitHub CLI access works with the existing macOS Keychain credentials when run
outside the execution sandbox. Logs and all three artifacts from
[run 39264689528](https://github.com/rec/safaz/actions/runs/39264689528) were
retrieved. Linux and macOS both built sfizz and reported **9 failed, 5 passed**.
Windows failed during configuration: its actual image was
`windows-2025-vs2026`, version `20261007.264.1`, and the requested Visual Studio
2022 installation was absent. This corrects the earlier inventory assumption.

The old artifacts contain only CMake cache/compiler metadata, with no reports
or WAVs. The macOS ZIP passed integrity verification. Job logs show
`include-hidden-files: false`; the pinned
[upload-artifact action](https://github.com/actions/upload-artifact/tree/ea165f8d65b6e75b540449e92b4886f43607fa02#inputs)
excludes hidden files by default, omitting `.reference-artifacts/` even though
the upload succeeds.

Revision `e8fd52bab0a66cbe1e304ded2359ccca35436bae` enables hidden-file upload
only for the existing explicit evidence paths, selects `windows-2022` with
the existing Visual Studio 2022 generator, and chooses the Windows executable
path by `runner.os`. The observed Windows 2025
[image inventory](https://github.com/actions/runner-images/blob/win25-vs2026/20261007.264/images/windows/Windows2025-VS2026-Readme.md)
lists Visual Studio 2026; the
[Windows 2022 inventory](https://github.com/actions/runner-images/blob/main/images/windows/Windows2022-Readme.md#visual-studio-enterprise-2022)
lists Visual Studio 2022. CMake remains pinned to 3.31.10. No sfizz source,
submodule, dependency pin, DSP option, fixture, authored equation or tolerance
changed.

The corrected workflow was dispatched as
[run 39267848388](https://github.com/rec/safaz/actions/runs/39267848388).
All three platforms now configure and compile sfizz successfully, upload
comparison evidence, and report **9 failed, 5 passed**. The failure counts have
different causes: Linux/macOS fail eight waveform comparisons and repeatability;
Windows fails eight native preparations and repeatability.
Downloaded Linux and macOS artifacts now each contain eight comparison reports,
75 readable 48 kHz WAVs, repeatability results, manifests and compiler metadata.
Every decoded WAV contains finite samples. Both backends pass authored region
selection and native/authored comparisons in all four fixture families; all
eight native/sfizz comparisons fail the unchanged `2/32768 + 2e-6` limit.
Windows has eight partial reports, eight failure tracebacks and 59 readable
48 kHz WAVs, including all reference renders and reference/authored differences.
It has no native renders or native/reference differences. All five passing
tests are the timing-report test and four injected measurement-fault tests.

Windows fails in `ufor.samples.trace.prepare` when
`SampleInstrument.model_validate(instrument.model_dump())` validates quantities
such as `0 s`. The underlying message is `Invalid quantity: 'charmap' codec
can't decode byte 0x81 in position 1794: character maps to <undefined>`.
This occurs before authored selection or native rendering, so Windows native
agreement is unverified. The retained traceback identifies the preparation
boundary but does not identify which underlying file is decoded incorrectly.
No dependency or encoding workaround was introduced to bypass this failure.

### Unity evidence

Linux uses x86_64 and GCC 13.3.0; macOS uses arm64 and AppleClang
16.0.0.16000026 from Xcode 16.2. Both use the clean pinned sfizz revision
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b` and matching recursive submodules.
Windows uses x86_64 MSVC 19.44.35229.0 with the same clean source and submodules.

| Measurement | Linux | macOS |
| --- | --- | --- |
| Native vs authored maximum error | 0 | 0 |
| Native vs sfizz maximum error | 0.10715810568611067 | 0.10712758810798567 |
| Native vs sfizz RMS error | 0.00045359593259165423 | 0.00045428488903197543 |
| Reference first / last audible frame | 274 / 24274 | 274 / 24274 |
| Reference absolute left / right peaks | 0.05352783203125 / 0.02679443359375 | 0.053497314453125 / 0.02679443359375 |
| Reference PCM16 at frame 280, left / right | 1752 / -878 | 1751 / -878 |
| Repeated 256-frame maximum error | 0 | 0 |
| 64 vs 256 maximum error | 0.10699462890625 | 0.10693359375 |
| 257 vs 256 maximum error | 0 | 0.000030517578125 |

Windows reference/authored unity maximum error is `0.10715810568611067`, with
RMS error `0.00045362001423154233`. Its 256-frame unity reference PCM matches
Linux exactly, including padding. Its reference onset, final audible frame,
channel levels and repeatability errors also match Linux. No Windows
native/authored or native/reference measurement is available.

The authored onset is 275 and last audible frame is 24274. All platforms have
unity residuals greater than 0.001 only at frames 274, 322, 370, 418 and 466.
Raw repeatability lengths are 150016/150016/150016/150088 frames for the
150000-frame declared horizon. The reference WAVs from both backend-parameterized
cases agree exactly within each platform, including Windows cases whose native
preparation later failed. Linux and macOS unity reference PCM
differ by at most one PCM16 step; they are not identical. The odd-block macOS
residual and channel-level difference are consistent with the previously
diagnosed architecture-specific panning path, rather than evidence for a
universal timing or gain correction.

All platforms have identical source WAV and MIDI hashes. The checked-out
Windows SFZ has a different byte hash due to line endings; decoded authored
unity WAV samples agree exactly across all three platforms despite differing
WAV file hashes. No conclusion rests on matching test counts alone.

Artifacts are retained for 14 days by the workflow. Downloaded evidence is at
`/private/tmp/safaz-ci-39267848388/{linux,macos,windows}`; these local paths are
temporary conveniences. Executable hashes and all input hashes are in each case
manifest.
YAML parsing and `git diff --check` pass. Only workflow and documentation files
changed, so the Python unit suite was not rerun.

## Windows unit-decoding fix and rerun, 2026-10-19

The Windows preparation failure originates in
`reccy.configuration.units._registry`, which reads Pint's `default_en.txt` and
`constants_en.txt` resources without specifying an encoding. Those files are
UTF-8; decoding them with Windows' default `cp1252` can fail before any quantity
is parsed. The unit parser wraps that decoding failure as `Invalid quantity`,
which becomes a Pydantic validation error when uFor revalidates an instrument.
This is not an SFZ sample-path or sfizz decoding problem.

A local diagnostic made unspecified `Path.read_text` calls use `cp1252` and
reproduced the exact CI error for `0 s`: byte `0x81` at position `1794`.
reccy commit `dd24bf880bca44a83903c58ac3780f3939751ecc` changes only those two
resource reads to `read_text(encoding='utf-8')`. The same diagnostic then parses
`0 s`, `1 μs` and `1 µs`, preserving exact rational magnitudes. It also passes
against safaz's installed updated dependency, without a local source override.
No process-wide encoding setting or parser fallback is added.

reccy's focused unit suite passes 90 tests; its full suite passes 503 tests
with one skip. Ruff, formatting, `ty check reccy`, changed-file pyupgrade and
`git diff --check` pass. safaz's separate lockfile commit
`e43862d` advances only reccy's locked revision to that fix, plus uv's generated
resolution cutoff timestamp. safaz's 340 unit tests, Ruff, formatting and
`ty check safaz` pass. No other package version, sfizz source/submodule, build
option, fixture, oracle equation or comparison tolerance changes.

The updated lockfile was pushed and the unchanged three-platform reference
workflow was dispatched as
[run 39269720084](https://github.com/rec/safaz/actions/runs/39269720084).
All three jobs completed and uploaded their evidence. Each reports **9 failed,
5 passed**, now with the same causes: eight native/sfizz waveform comparisons
and the across-block repeatability assertion. The Windows quantity-decoding
error is gone. All eight Windows native preparations and renders complete,
both backends pass authored selection and native/authored comparisons, and no
`failure.json` is present on any platform.

Every platform's artifact contains eight complete reports and 75 readable,
finite 48 kHz WAVs, including native renders and signed native/reference
differences. Across all three platforms and both backends, native/authored
maximum errors are 0 for unity and pitch, `6.979551485375435e-19` for
gain/velocity, and `1.734723475976807e-18` for regions.

| Unity measurement | Linux | Windows | macOS |
| --- | --- | --- | --- |
| Native vs authored maximum error | 0 | 0 | 0 |
| Native vs sfizz maximum error | 0.10715810568611067 | 0.10715810568611067 | 0.10712758810798567 |
| Native vs sfizz RMS error | 0.00045359593259165423 | 0.00045359593259165423 | 0.00045428488903197543 |
| 64 vs 256 reference maximum error | 0.10699462890625 | 0.10699462890625 | 0.10693359375 |
| 257 vs 256 reference maximum error | 0 | 0 | 0.000030517578125 |

Repeated 256-frame renders agree exactly on each platform. Reference onset and
last audible frame remain 274 and 24274, versus authored onset 275. Raw lengths
remain 150016/150016/150016/150088 for the 150000-frame horizon. Unity reference
PCM is unchanged from the prior run on each platform. Linux and Windows agree
exactly; macOS differs from them by at most one PCM16 step. Source WAV, MIDI
and SFZ hashes are unchanged from each platform's previous run, decoded
authored unity WAV samples are unchanged, and manifests confirm identical sfizz
revision and submodule state.

Downloaded evidence is at
`/private/tmp/safaz-ci-39269720084/{linux,macos,windows}`. Artifacts retain the
workflow's 14-day expiry. This establishes that the Windows encoding blocker
is fixed and native rendering matches the authored baseline on all three
platforms. Baseline sfizz equivalence remains unestablished; neither the
waveform limit nor repeatability checks were relaxed to accept these results.

## Gain and off-center pan equation audit, 2026-10-19

This audit compares the current safaz importer and the pinned uFor/enge used
by the reference suite with unchanged sfizz
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b`. It changes no renderer, fixture,
comparison equation or tolerance. The earlier suggestion that we already had
two implemented off-center pan laws to compare was incorrect: the pinned
native sample renderer rejects nonzero pan and stereo balance.

### Gain equations

For authored volume `d` in dB, native preparation uses `10 ** (d / 20)`.
sfizz's `MathHelpers.h::db2mag` uses `pow(10, d * 0.05)`. These are the same
amplitude convention, with different floating-point evaluation. This is not
a power/amplitude exponent disagreement. The harness separately applies the
declared -7.35 dB master gain to native output, matching sfizz's client setting.

For normalized velocity `v` and `t = amp_veltrack / 100`, both implementations
use the following real-valued default curve:

```text
q(v) = v * v
gain(v, t) = 1 - t * (1 - q(v))     when t >= 0
gain(v, t) = abs(t) * (1 - q(v))    when t < 0
```

The importer constructs 128 route points at `v = MIDI_velocity / 127` in
`safaz/compiler.py::_velocity_modulation`; sfizz computes the default square
directly in `RegionStateful.cpp::velocityCurve`. At MIDI velocity knots these
have the same intended exponent. Diagnostic equation checks covered every
velocity 0 through 127 at tracking -100, -50, 0, 50 and 100. At tracking zero
the importer omits the multiplicative route, giving unity, as does sfizz.
Explicit `amp_velcurve_N` values produce linear interpolation between authored
knots in both implementations (`_interpolated_velocity_curve` versus
`Curve::buildFromVelcurvePoints` and `Curve::evalNormalized`).

There are numerical and representation qualifications:

- sfizz evaluates velocity gain in float32. At tracking 100 its expression
  reduces through `1 - (1 - v*v)`, losing some precision near zero. At MIDI
  velocity 1 the source-equation result is `0.00006198883056640625`, versus
  authored `0.00006200012400024799`, a relative difference of approximately
  -0.0182%. This is cancellation/rounding, not a different velocity exponent.
  The existing PCM16 fixture still cannot establish velocity 1's relative gain.
- Between MIDI knots, our default route linearly interpolates the sampled
  square, whereas sfizz's default equation squares the continuous input. For
  tracking 100 the largest mathematical gap is `1 / (4 * 127**2)`, approximately
  `0.000015500031` in gain. Standard 7-bit MIDI note velocities are at the knots;
  do not generalize their agreement to arbitrary fractional event velocities.
- Other gain factors, controller mappings and custom curves need their own
  declared settings. This audit does not establish agreement for arbitrary
  SFZ modulation or explain every gain-fixture waveform residual.

### Which native pan behavior actually exists

`safaz/compiler.py::_processing` maps SFZ `pan / 100` to `processing.pan` for
mono sources and `processing.stereo_balance` for stereo sources. uFor validates
the corresponding channel layouts. Neither model field specifies an executed
off-center curve in the pinned enge sample renderer.

`enge/sample_instrument.py::_validate_settings` accepts only volume, tuning
and filters in sample processing. Nonzero `pan` or `stereo_balance` raises
`Only sample volume, tuning, and filter processing are implemented` before
either rendering backend runs. Centered mono instead uses the static channel
routes from `safaz/model.py::_channel_routes`: each output receives
`source / sqrt(2)`. Centered stereo uses identity routes with gain 1 per channel.
The reference harness's authored waveform contains no variable-pan equation;
all existing baseline sources are stereo and all fixtures specify `pan=0`.

`enge/presets.py::Patch.prepare_score` separately uses unboosted cosine/sine
routes for its generated mono presets. That is an existing equation elsewhere
in enge, not the implementation of imported SFZ sample pan. It must not be used
to claim imported off-center playback agreement.

### sfizz's off-center equations

Let `p = SFZ_pan / 100`, `a = (p + 1) * pi / 4`, `C3 = 10**(3/20)` and
`C6 = 10**(6/20)`. Ignoring lookup quantization and floating-point rounding,
`Panning.cpp` and `Voice.cpp::panStageMono/panStageStereo` give:

```text
mono: L_out = mono * C3 * cos(a)
      R_out = mono * C3 * sin(a)

stereo, width=100 and position=0:
      L_out = L_in * C6 / sqrt(2) * cos(a)
      R_out = R_in * C6 / sqrt(2) * sin(a)
```

The stereo equations preserve channels at full width; pan attenuates/boosts
each original channel rather than moving the removed channel into the other.
They include both the variable pan stage and the centered position stage.
Nondefault stereo width or position introduces additional operations outside
this diagnostic. The table lists ideal source-to-output coefficients before
volume, velocity, master gain and PCM conversion:

| SFZ pan | sfizz mono L / R | sfizz stereo L / R | Imported native sample |
| --- | --- | --- | --- |
| -100 | 1.412538 / 0 | 1.410864 / 0 | Rejected |
| -50 | 1.305015 / 0.540555 | 1.303468 / 0.539914 | Rejected |
| 0 | 0.998815 / 0.998815 | 0.997631 / 0.997631 | Mono 0.707107 / 0.707107; stereo 1 / 1 |
| 50 | 0.540555 / 1.305015 | 0.539914 / 1.303468 | Rejected |
| 100 | 0 / 1.412538 | 0 / 1.410864 | Rejected |

The core sine/cosine law is equal-power, with a fixed compensation multiplier;
there is no evidence here for an alternate adjustable pan exponent. A square-
root interpolation law can share its center and endpoints while differing
off-center, so centered fixtures alone cannot determine that shape.

### Conventions, implementation defects and limits

The +3 dB mono and +6 dB stereo compensation is explicit in sfizz's source,
including comments describing its intent. That is a convention difference
from unboosted equal-power mono routing and unity stereo routing, not evidence
of a wrong gain exponent. Exact unity compensation would use factors
`sqrt(2)` and `2`, approximately +3.0103 and +6.0206 dB. sfizz's rounded dB
choices leave centered mono at -0.0103 dB relative to a unity-per-output
convention, and stereo at -0.0206 dB. This deliberate normalization must be
distinguished from an implementation defect; no SFZ-spec compliance verdict
is established by this audit.

There is a separate implementation inconsistency in the lookup paths.
The table contains `cos(i*pi/(2*4094))`. Scalar pan rounds each channel's
normalized coordinate using 4094; ARM NEON uses 4095 when calculating its
index, then uses `4094 - left_index` for the other channel. For example:

| SFZ pan | Scalar L / R coefficients for one stage | NEON L / R coefficients for one stage |
| --- | --- | --- |
| -50 | 0.923806 / 0.382506 | 0.923806 / 0.382861 |
| 0 | 0.707107 / 0.707107 | 0.706835 / 0.707378 |
| 50 | 0.382506 / 0.923806 | 0.382506 / 0.923953 |

This is not a deliberately different pan law: two execution paths implement
the same operation with inconsistent lookup coordinates. It is the source
of the diagnosed center imbalance and scalar/vector tail differences. Scalar
lookup quantization and ordinary float32 rounding are separate numerical
approximations; neither alone implies a semantic bug. The native renderer's
rejection of off-center pan is an implementation gap, not a competing curve.

Local macOS arm64 diagnostics rendered unchanged sfizz at pan -100, -75, -50,
-25, 0, 25, 50, 75 and 100 for both mono and stereo one-second 48 kHz sources.
All 18 imported documents were complete; native preparation accepted only the
two centered cases and rejected all 16 off-center cases. For every reference
render, the decoded plateau at frame 280 matched a prediction from sfizz's
scalar or NEON lookup equations, declared compensation/master gain and PCM16
conversion. Centered mono matched the scalar prediction at that frame; stereo
center matched NEON. This checks a plateau, not a reconstruction of every
sample or instrumentation proving which branch executed. Off-center renders
were local only; the scalar off-center table is source-derived, not a new
Linux/Windows CI result.

Inputs, MIDI, process arguments/logs, reference WAVs and `analysis.json` are
retained under `/private/tmp/safaz-pan-equations-20261019`; the diagnostic script
is `/private/tmp/safaz-pan-audit.py`. These are temporary evidence paths.
Only this findings document changed in the repository. No accepted baseline,
sfizz source/build, native playback, dependency pin or tolerance was changed;
the Python suites were not rerun for this documentation-only update.

## Per-instrument pan-law implementation, 2026-10-19

The user selected explicit per-instrument laws, native defaults and the sfizz
convention for SFZ import. uFor commit `b109c59` adds serialized
`SampleInstrument.pan_law`, default `native`, and the portable `PanLaw` equations
and conformance examples. Native mono uses unboosted cosine/sine pan; native
stereo uses unity-centered attenuation-only linear balance. `sfizz` selects the
audited +3 dB mono and +6 dB stereo mathematical equations. It does not select
the pinned renderer's quantization, architecture differences or timing defects.

enge commit `8c93502` supports static pan and balance through those equations.
Instrument and effective slot/group positions add before one application of
the law. Prepared channel gains are shared by NumPy/native offline rendering,
persistent rendering and the native live block engine. Canonical centered mono
routes are accounted for rather than attenuated twice. Snapshot restoration
retains the serialized law. Position modulation remains explicitly unsupported;
no new width or position controls were added.

safaz imports explicitly select `pan_law="sfizz"`; SFZ `pan` remains mono pan
or stereo balance according to source layout. Export of `pan_law="native"`
reports a located diagnostic instead of silently claiming equivalent SFZ
playback. Metadata comment syntax is unchanged. The dependency update also
brings enge's existing meedee-based MIDI reader; the reference harness now uses
its explicit `MidiConverter` with safaz's generated performance binding,
replacing the obsolete oscillator-initializer projection path.

The authored reference equation deliberately changes for the accepted SFZ
convention: centered stereo now includes `10**(6/20)/2`. This factor is derived
from the declared pan/position stages and compensation, not fitted to output.
The SFZ fixtures, upstream source/build, event alignment rules, master gain and
comparison limits remain unchanged. Historical pre-convention error values
are not directly interchangeable with the following local rerun.

Local macOS arm64 verification uses the existing unmodified pinned sfizz build
and retains evidence at `/private/tmp/safaz-pan-laws-reference-20261019`:

- All eight native renders complete, pass authored selection and match the new
  independently authored gain equations; maximum native/authored error across
  the cases is `6.938893903907228e-18`.
- The reference suite still reports **9 failed, 5 passed**: all eight
  native/reference waveform assertions and across-block repeatability fail.
- Unity native/reference maximum error is `0.10700054643563092`, RMS error
  `0.00045132311630947394`; the maximum-error limit remains
  `0.00006303515625`. sfizz onset remains frame 274 versus authored 275.
- The unity reference WAV is byte-identical to the previously retained local
  reference WAV. No upstream output was changed to achieve these results.

uFor's full suite passes 1,284 tests. enge's full suite passes 1,241 tests with
21 optional skips, including 44 focused one-second 48 kHz audio tests for both
laws, mono/stereo, endpoints/off-center positions, composition, restoration and
persistent/native-live consistency. Its dependency-only state separately passes
1,197 tests with 21 skips. uFor and changed enge files pass Ruff, formatting,
type checking and pyupgrade. Whole-package `ty check enge` still reports the two
previously recorded return-type errors in unchanged `enge/native.py`; they were
not broadened into this task. These are local mathematical/audio checks, not a
new three-platform qualification or a claim of sfizz waveform equivalence.
safaz's full suite passes 351 tests, including mono/stereo SFZ law selection
and round trips at both endpoints, center and off-center positions. Ruff,
formatting, `ty check safaz`, changed-file pyupgrade and `git diff --check` pass.

## Three-platform pan-law rerun, 2026-10-19

[Run 39301752498](https://github.com/rec/safaz/actions/runs/39301752498) tested
the new pan-law implementation at `cd1e6dde3b950a5972fd5d896a9d6c3cbe880a9a`.
All three platforms failed at `Install locked reference dependencies` before
sfizz configuration or comparisons. The newly locked meedee revision
`579e661ebd19537762e1bde339a3b8ddb86e012f` declares `rust-version = "1.87"`
in its root Cargo manifest. Linux, Windows and macOS logs all report that
the workflow's Rust 1.85.0 cannot build `meedee`/`meedee-python`.

The upload steps ran but found no evidence paths, and `gh run download`
confirmed there were no valid artifacts. This run produced no reports or WAVs;
it provides no new audio agreement or disagreement evidence.

Commit `fa3b1b9` raises only the reference workflow's Rust build toolchain pin
and its README to 1.87.0, the locked dependency's declared minimum. YAML parsing
and `git diff --check` pass; no Python or fixture data changed, so the Python
suite was not rerun. Dependency revisions, sfizz source/submodules, CMake,
sfizz compiler selection and DSP options, fixtures, master gain, accepted
equations and tolerances remain unchanged. The corrected workflow was dispatched
as [run 39302089462](https://github.com/rec/safaz/actions/runs/39302089462), at
`fa3b1b97c32d9970ed90bf32be44c121947a5656`.

That run exposed two further dependency-build prerequisites. Linux lacked
ALSA headers, which the locked meedee build requires. Windows configured
WinMM successfully, but MSBuild failed to open libremidi source files with
paths beginning `///?/D:/...`. Rust's `canonicalize()` supplied the extended
Windows path prefix through `MEEDEE_VENDOR`; the generated project could not
consume it. Neither platform reached sfizz configuration or produced reports
or WAVs. These are build blockers, separate from the audio failures.

macOS completed comparisons: **9 failed, 5 passed**, eight complete reports,
75 finite 48 kHz WAVs and no renderer-exception reports. Both native backends
pass selection and the accepted authored equations in every fixture; their
largest native/authored error is `6.938893903907228e-18`. Unity's maximum
native/reference error remains `0.10700054643563092`, RMS
`0.00045132311630947394`. Unity onset is 274 in sfizz versus authored 275.
The unchanged sfizz source, submodules and fixture hashes were checked against
the previous three-platform evidence.

This run also provides a same-block-size variability observation outside the
explicit unity repeat test. The separately invoked sfizz gain-fixture WAVs for
the two native-backend cases differ at 15,809 frames, from 8,466 through 24,274,
with maximum difference `0.02679443359375`. Their SFZ, MIDI and sample hashes
and renderer options match; input/output paths use separate case directories.
The backend selects enge's implementation, not sfizz's rendering.
Seven of the eight reference WAVs exactly match their earlier platform
counterparts; `gain-native-256` does not. This establishes an observed output
difference, not its root cause or frequency. The explicit unity repeat is exact
at block size 256, fails 64-versus-256 at `0.10693359375`, and passes
257-versus-256 at `0.000030517578125`.

The Linux workflow now installs `libasound2-dev` and `pkg-config`. With explicit
user approval, meedee commit `26e3891` fixes only its build-script vendor path:
CMake normalizes the absolute path's parent components, without Rust adding
the extended prefix. It retains the missing-vendor check. The commit is based
directly on locked revision `579e661`, isolating unrelated meedee work, and
passes local `cargo check --locked -p meedee`, rustfmt and diff checks. safaz
overrides only this transitive dependency to the fixed revision; uFor, enge,
sfizz, fixture equations and tolerances are unchanged. The dependency state
passes safaz's 351 tests, Ruff, formatting and `ty check safaz`; no Python source
changed, so changed-file pyupgrade has no targets. The following CI rerun
verifies the Windows build correction.

[Run 39303334993](https://github.com/rec/safaz/actions/runs/39303334993), at
`2bff0452859078ec4ba45d9cd939acfa6eaa2dfa`, includes both build corrections.
Its locked meedee revision is `26e3891546efeb3cda8c570f0d4fdb72b74985b7`;
uFor remains `b109c591dac9b87249afa945b571b20985fc09d2` and enge remains
`8c93502e4efbecbaf84741aede8f5704c22e8dab`.

All three jobs build successfully through comparison and artifact upload. Each
reports **9 failed, 5 passed**, with eight complete reports, 75 finite 48 kHz
WAVs and no `failure.json`. All 24 native renders pass selection and the accepted
authored equations. The maximum native/authored error is
`6.938893903907228e-18` on Linux/macOS and `6.962610826430349e-19` on Windows.
The failures are the eight native/reference waveform comparisons and the
across-block repeatability assertion on each platform, not setup failures.

Both native backends give the same following native/reference measurements
within each platform. Values are maximum absolute error / RMS error; the
unchanged maximum-error limit is `0.00006303515625`.

| Platform | Unity | Gain / velocity | Pitch | Region boundaries |
| --- | --- | --- | --- | --- |
| Linux x86_64 | 0.1070310640 / 0.0004513171 | 0.2135339884 / 0.0048998488 | 0.1070310640 / 0.0045064706 | 0.1070310640 / 0.0035459192 |
| Windows x86_64 | 0.1070310640 / 0.0004513171 | 0.2135339884 / 0.0048998488 | 0.1070310640 / 0.0045064706 | 0.1070310640 / 0.0035459192 |
| macOS arm64 | 0.1070005464 / 0.0004513231 | 0.2135034708 / 0.0048995785 | 0.1070005464 / 0.0045054586 | 0.1070005464 / 0.0035451353 |

Compilers recorded by the artifacts are GCC 13.3.0, MSVC 19.44.35229.0 and
AppleClang 16.0.0.16000026, respectively. Every manifest retains sfizz revision
`f5c6e29f23b8057867c08e88f5f6ac6738baa30b`, clean source/submodule evidence
and the earlier SFZ/MIDI/sample input hashes. All eight decoded reference WAVs
on each platform exactly match the corresponding earlier pre-pan-law baseline.
The anomalous gain invocation in run 39302089462 did not recur in this run.

Decoded native and authored unity WAVs are identical across all three platforms.
Linux and Windows sfizz unity WAVs also match exactly; macOS differs from those
by at most one PCM16 step, `0.000030517578125`. sfizz onset remains 274 versus
authored/native 275. The large unity residuals occur at frames 274, 322, 370,
418 and 466. Outside those frames, maximum decoded-WAV residual is
`0.00004281848669052124` on Linux/Windows and `0.00006695091724395752` on macOS.
These are direct FLOAT-WAV inspections, distinct from the reports' float64
native comparisons. They separate the large edge/timing errors from smaller
platform-dependent numerical differences; adopting the explicit compensation
convention did not remove the previously diagnosed timing/lookup behavior.

| Platform | Repeated 256 | 64 versus 256 | 257 versus 256 |
| --- | --- | --- | --- |
| Linux / Windows | Exact | Fail: max 0.10699462890625 | Exact |
| macOS | Exact | Fail: max 0.10693359375 | Pass: max 0.000030517578125 |

Repeat lengths are 150,016, 150,016, 150,016 and 150,088 frames for the declared
150,000-frame horizon. Comparisons retain the original horizon and silent-tail
checks, without aligning or trimming attacks. Complete reports, inputs, process
records and WAVs are in the run's three artifacts; downloaded evidence and
`analysis.json` are under `/private/tmp/safaz-ci-39303334993`. The numerical
inspection script is `/private/tmp/safaz-pan-ci-audit.py`, invoked with that
directory and the run's full safaz revision. These are temporary local paths;
the uploaded evidence has the workflow's 14-day retention.

This completes three-platform qualification of the existing centered-stereo
reference fixtures under the new explicit SFZ convention. It does not qualify
off-center or mono behavior against upstream on all platforms: those remain
covered by the focused local law tests and earlier local equation audit.
No sfizz source, submodule, DSP setting, fixture, authored equation, alignment
rule or tolerance changed during this rerun.

## Intermittent gain-output investigation, 2026-10-20

**The intermittent difference originates in the pinned sfizz client/core output,
not safaz's comparison harness or enge's gain/pan implementation.** It is a
premature first-note cutoff, not a variable gain curve. Direct subprocess
repetition without importing safaz, enge or the reference harness reproduced
both CI output files byte-for-byte from identical inputs.

The original case directories in run 39302089462 have identical SFZ, MIDI and
sample bytes, verified against their manifests. Both native-backend WAVs also
match exactly. The harness closes generated inputs before invoking sfizz,
uses distinct output paths for cases, waits for successful process termination,
and only reads `reference.wav`; enge runs afterward and writes `native.wav`.
There is no shared writable output, background Python render, fitted gain or
residual calculation that can explain the already-different reference WAVs.

The local experiment copied those four CI inputs into one fixed directory and
launched the retained unmodified sfizz executable 60 times serially, with fresh
output filenames and the same options: 48 kHz, block 256, quality 1, polyphony
64 and `--use-eot`. Inputs were hashed before and after every invocation. The
standalone script imports NumPy and soundfile for inspection, but no project
or harness modules; sfizz itself performs every render in a separate process.
59 outputs match the usual CI WAV; invocation 12 (zero-based) exactly matches
the anomalous CI WAV. A further 60 launches directly from a shell, without
Python launching or capturing the renderer, all match the usual WAV. These
counts establish reproduction, not a stable failure-rate estimate.

| Output | Full WAV SHA-256, matching both local repetition and CI |
| --- | --- |
| Usual | `2cd305ad9abe5c20bcdc1a7cd55c04b1158840670a2a40aecce3fb883a8d533a` |
| Truncated | `a69a01977f8152ccaa7d9082c611d36f443ba26a584c1846c0eaffbc49918d8d` |

The retained local executable SHA-256 is
`9cfe47514f8e968aa1660a3f06e8d4c8b446b42a6b421afc8b210818be2a59d0`, verified
against the earlier local pan-law manifest. That manifest records the same
pinned sfizz revision/submodules and macOS 14.5 arm64 build provenance. This is
not a rebuilt executable or the macOS CI binary; reproducing the exact CI WAV
bytes with this separate retained build strengthens the attribution. It does
not establish incidence on other architectures or other sfizz revisions.

Both reference files match through frame 8,465 and again from frame 24,275
onward. Only frames 8,466 through 24,274 differ, in both channels: 15,809 frames,
maximum difference `0.02679443359375`. The anomalous interval is constant
`-1/32768`, the pinned client's PCM16 encoding of digital silence. The first
note starts at frame 274; frame 8,466 is exactly 8,192 samples later. The normal
first note remains audible through frame 24,274. All later notes are unchanged.

The pinned source contains a matching loading/synchronization defect:

- [`Config.h`](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Config.h#L29)
  sets the default preload to 8,192 frames with full RAM loading disabled.
- [`getFilePromise` and `dispatchingJob`](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/FilePool.cpp)
  enqueue a request, then a separate dispatcher creates the loading future.
  `waitForBackgroundLoading` at lines 593-600 locks the jobs mutex and waits
  only for futures already in `loadingJobs`. It does not drain or wait for
  requests still in `filesToLoad`. An empty jobs vector can therefore let an
  offline render continue before its queued request has been dispatched.
- [`Synth::renderBlock`](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Synth.cpp#L1117)
  calls that wait in freewheeling mode. The upstream offline client already
  enables freewheeling; this is not a harness omission of an offline flag.
- [`FileData::getData`](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/FilePool.h#L77)
  can still return the preload alone. [`Voice::Impl::fillWithData`](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Voice.cpp#L1165)
  bounds `sampleEnd` by the currently available source length and calls `off`
  when a one-shot reaches that boundary. It can terminate the voice instead
  of waiting for the remaining sample data.

That mechanism explains the exact preload-boundary cutoff and intermittency.
The output attribution is demonstrated by reproduction; the specific thread
interleaving is inferred from source and the boundary measurement, not proved
by a debugger trace or an instrumented/patched sfizz build. It is separate from
the deliberate compensation convention and the earlier scalar/NEON lookup and
MIDI/block timing differences. The harness correctly preserves and rejects the
bad output. Its unity-only repeat test is limited coverage, not the cause.

Evidence is retained under `/private/tmp/safaz-gain-investigation-20261020`:
the copied inputs, 120 full WAVs, `repeat-analysis.json`, channel/provenance
analysis and three listening excerpts. Reproduction and inspection scripts are
`/private/tmp/safaz-gain-repeat-20261020.py` and
`/private/tmp/safaz-gain-inspect-20261020.py`. The excerpts retain the first
48,000 frames at 48 kHz, without gain normalization or time shifting. They
compare the existing safaz-imported/enge-rendered first note with normal and
truncated sfizz output. Expect a 500 Hz square-wave tone lasting approximately
half a second, followed by silence; the anomalous sfizz note lasts only about
0.171 seconds. No hearing judgment is needed to establish the cutoff, but these
files make its audible consequence directly checkable.

Only this findings document changed in the repository. sfizz, playback code,
fixtures, dependencies, accepted equations and tolerances remain unchanged.
No new unit tests were added for an external renderer; the Python suites were
not rerun for a documentation-only change. `git diff --check` passes.

## Reduced upstream reproducer, 2026-10-20

The suggested single-region case now reproduces with a simpler sample and MIDI.
The complete verified SFZ is:

```sfz
<region> sample=a.wav key=60 loop_mode=one_shot
```

It uses a generated one-second, mono PCM16 500 Hz square wave at 48 kHz and a
35-byte format-0 MIDI file containing one C4 note from tick 0 to 960 at 480 PPQN
and the implicit standard tempo. There are no controllers, gain/pan settings,
envelope overrides or extra regions. One of the first 200 serial invocations
of the same retained unmodified sfizz executable produces a cutoff. Invocation
81 (zero-based) matches the normal WAV through frame 8,191, then becomes
constant `-1/32768` in both channels from frame 8,192 through 48,127. Both raw
WAVs contain 48,128 frames; the sound, not the file length, is truncated.
The normal result remains audible through frame 48,127, including the
end-of-sample release in the final block. Maximum difference is `0.033203125`.

Further reductions were tested with the same sample, MIDI and renderer options:
`<region> sample=a.wav` gave 1,000 identical normal outputs; adding only
`loop_mode=one_shot` gave 300 normal outputs, and adding only `key=60` also gave
300 normal outputs. Thus the three-opcode form is the smallest **verified**
reproducer in this experiment. These finite negative batches do not establish
that either extra opcode is necessary. Another 200 runs from the packaged
directory were normal; a direct shell render also matched the usual output.
No stable failure-rate estimate or deterministic reproduction is claimed.

The self-contained [upstream report package](reproducers/sfizz-preload-cutoff/README.md)
includes the SFZ, sample, MIDI, exact render command/repetition loop, unmodified
normal and failing output WAVs, source/build provenance, hashes, reduction
counts and measurements in `verification.json`. It needs only upstream
`sfizz_render` to run. The uploadable archive is retained at
`/private/tmp/sfizz-preload-cutoff-20261020.zip`; its seven members were checked
byte-for-byte against the committed package files. Full experiment outputs and
batch records remain under `/private/tmp/safaz-minimal-20261020`.

The sample, MIDI messages, SFZ bytes, output layouts, finite samples, exact
8,192-frame agreement boundary, silent truncated tail and executable hash
were independently checked while packaging. No sfizz source/binary, playback
behavior, dependency or comparison tolerance changed. No renderer test was
added to the unit suite; the external reproducer remains an explicit manual
experiment. The existing 351 unit tests, Ruff, formatting, `ty check safaz`
and `git diff --check` pass. No Python source changed, so changed-file
pyupgrade has no targets.

## Independent authored checks and pan qualification, 2026-10-20

The first two follow-up slices separate our correctness contract from external
equivalence, and extend pan coverage without changing playback behavior.
Native cases render from the independently authored horizon before any sfizz
invocation. Separate tests assert selection, waveform and audible timing with
silent block padding. The two external waveform comparisons share one sfizz
invocation but have independent assertions; known mismatches remain ordinary
failures. Exceptions during native rendering or reference invocation record
their stage and cannot short-circuit independent authored tests. No xfail, retry,
outlier removal, alignment, gain fitting or tolerance change was introduced.
JUnit results are retained with the existing artifacts.

Twenty additional cases cover source mono/stereo and positions -100, -50, 0,
50 and 100 under each declared law, through both enge backends. The 40 new
native renders use independently written cosine/sine, dB compensation and
linear stereo-balance equations, not uFor's pan helper. SFZ conversion must
explicitly select the sfizz convention. Generic native-law cases then select
that law in their test instrument, with the original import retained separately;
their external tests are explicitly inapplicable because they make no SFZ
equivalence claim. No failed sfizz comparison is skipped on that account.

Local execution without a configured sfizz runner passes **150 tests**, with
97 external tests skipped. This includes all 144 native checks over 48 renders
(eight original baseline and 40 new pan variants), five deliberate measurement
mutations including channel routing, and the timing-measurement check. This
establishes that missing reference configuration does not gate native checks.
The existing unit suite passes 351 tests. Ruff, formatting, type checks for
safaz and the reference harness, changed-file pyupgrade, workflow YAML parsing
and diff checks pass. The optional dependencies and upstream build pins are
unchanged.

[Run 39422527853](https://github.com/rec/safaz/actions/runs/39422527853) tests
commit `7760a747b77f0f27e857328b24218d774c42f6e4` on Linux x86_64, Windows x86_64
and macOS arm64. All three jobs complete rendering and artifact upload. Each
reports **150 passed, 57 failed, 40 skipped**, with no test-setup/renderer errors:

| Independent result, per platform | Passed | Failed | Inapplicable |
| --- | ---: | ---: | ---: |
| Native region selection | 48 | 0 | 0 |
| Native/authored waveform | 48 | 0 | 0 |
| Native authored timing and silent padding | 48 | 0 | 0 |
| Native/reference waveform | 0 | 28 | 20 |
| Authored/reference waveform | 0 | 28 | 20 |
| Reference block repeatability | 0 | 1 | 0 |
| Measurement fault/timing checks | 6 | 0 | 0 |

The 40 skips are exclusively the two external assertions on each generic
native-law variant. All 28 sfizz case-comparison invocations per platform have both
waveform assertions evaluated. The higher failure count than the earlier
nine-failure suite reflects added cases and two independent external assertions
instead of one short-circuiting test, not an inferred playback regression.

Each artifact contains 48 complete reports and 295 readable, finite 48 kHz
WAVs, with no `failure.json`: 144 native renders and 885 inspected WAVs across
the platforms. The maximum native/authored error is
`3.469446951953614e-18` on each platform. Both backends' decoded native WAVs
match exactly for every case, and all 48 decoded native WAVs also match exactly
between platforms. For the eight original baseline variants, both native and
sfizz decoded WAVs match run 39303334993 on their respective platforms. Their
SFZ, MIDI and sample hashes are unchanged.

Every SFZ-convention manifest records the unchanged sfizz source/submodule
revisions; uFor remains `b109c591dac9b87249afa945b571b20985fc09d2`, enge remains
`8c93502e4efbecbaf84741aede8f5704c22e8dab`, and the meedee/toolchain pins remain
unchanged. All waveform limits remain `0.00006303515625`. No renderer or
importer playback code changed.

The pan comparisons retain the previously diagnosed timing difference: all
20 pan reference renders on each platform first exceed the existing audibility
threshold at frame 274, versus authored/native 275, and last exceed it at
24,274. No preload-boundary cutoff was observed in these pan invocations.
Full-waveform pan maximum errors range from approximately 0.0699 to 0.15153;
all remain failing. These are separate from much smaller absolute channel-peak
differences:

| Platform | Largest pan channel-peak difference from authored | Case |
| --- | --- | --- |
| Linux / Windows | `0.00004955562350905662` | Mono, sfizz law, pan -50 |
| macOS | `0.00005099140460925605` | Stereo, sfizz law, pan +50 |

Those peak differences are diagnostics from the retained levels, not new
acceptance limits or a fitted compensation curve. They preserve visibility of
lookup/quantization differences apart from the large timing/edge residuals.
The new failures have not been assigned wholesale to the intermittent loader
bug. Reference repeatability remains unchanged: repeated 256-frame output is
exact; 64 versus 256 fails at `0.10699462890625` on Linux/Windows and
`0.10693359375` on macOS; 257 versus 256 is exact on Linux/Windows and differs
by one PCM16 step on macOS, within the unchanged limit.

The run's artifacts retain JUnit results, equations/gains, imported and rendered
instruments, reports, WAVs, source/build manifests and subprocess records.
Downloaded evidence and `analysis.json` are under
`/private/tmp/safaz-ci-39422527853`; the numerical inspection script is
`/private/tmp/safaz-pan-qualification-audit-20261020.py`. These are temporary
paths; CI artifacts retain the workflow's 14-day lifetime. This qualifies the
declared static mono/stereo laws at the tested center, endpoints and off-center
positions on both backends and all three platforms. It does not claim sfizz
waveform equivalence, dynamic pan modulation, width/position controls or arbitrary
voice interactions. The upstream report remains parked for the user's review.

## Filter, tracking and triangle LFO qualification, 2026-11-02

The next three families now have a shared qualification matrix: ten static/order
profiles, five tracking profiles and four triangle-LFO profiles, each on both
enge backends. The independent oracle and predeclared response criteria are
documented in the [reference README](README.md#filters-tracking-and-triangle-lfo-qualification).
No production DSP or importer behavior was changed.

The matrix checks full native/authored audio, selection/timing, static RBJ
frequency response and amplitude/filter order independently from sfizz.
Keyboard/velocity cutoffs use explicit cents equations; dynamic filter state
uses an independent trapezoidal matrix solve. The 2/5 Hz signed LFO cases have
two note onsets at different global phases, checking the accepted zero-rising
phase, depth and voice-relative restart. The static-response defaults remain
`1e-6` dB and `1e-12` null gain. The reference amplitude-projection bound is
derived as twice the existing PCM/float waveform budget; no existing numerical
limit is changed or fitted to output. Full-waveform mismatches remain failures.

Local execution without sfizz configuration reports **243 passed, 211 skipped,
24 errors**. All original baseline/pan checks and all supported new native
renders pass. The 24 errors are three native checks on eight variants requiring
a key event binding: key tracking, combined key/velocity tracking, second-filter
tracking and the combined tracking/LFO profile, on both backends. safaz imports
them completely, but pinned enge's `synth.validate_generators` permits velocity
event bindings only and raises `Unsupported binding for this renderer` for
`EventBinding(kind="key")`. This is a native renderer limitation, not a sfizz
failure or a test that has been waived. No binding removal, route flattening,
dependency update or playback fix was applied.

Native failures are preserved in `native-failure.json`; reference invocation
failures have their own `reference-failure.json`. The shared setup retains the
independent authored signal even if native preparation fails, so sfizz/authored
waveforms and feature measurements can still be collected. No native WAV is
fabricated, and native/reference comparison explicitly reports unavailability.
Three diagnostic regressions pass for combined low/high tracking violations
and an out-of-range LFO, preserving the static filter and located diagnostics.
The existing 351 unit tests, Ruff, formatting, type checks and changed-file
pyupgrade pass.

[Run 41438715332](https://github.com/rec/safaz/actions/runs/41438715332), at
`0d43fa8f405cbcc4c3fea02cad33b16bc2ee8234`, completes on Linux x86_64, Windows
x86_64 and macOS arm64. Each platform reports **275 passed, 129 failed,
50 skipped, 24 errors**. The jobs remain red; no known error is xfailed or
retried. All three produce 86 case reports, 78 native WAVs and 66 case-reference
WAVs, with eight native preparation failures and no reference subprocess/setup
failures. All 1,635 WAVs across the three artifacts decode as finite 48 kHz
audio. Source/submodule revisions and the uFor/enge/meedee dependency pins
remain unchanged.

| New family, per platform and both backends | Native checks passed | Native checks blocked |
| --- | ---: | ---: |
| Static responses, cascade and amplitude order | 60 | 0 |
| Positive/negative velocity tracking | 12 | 0 |
| Keyboard, combined and second-filter tracking | 0 | 18 |
| Standalone signed triangle LFOs | 18 | 0 |
| Combined keyboard/velocity/LFO/cascade | 0 | 6 |

Each variant has independent waveform, selection/timing and processing/response
checks. The 24 blocked checks are the same eight key-binding preparation
failures observed locally, not 24 different DSP defects. All original 144
baseline/pan native checks and all three new cutoff-diagnostic regressions pass
on every platform. Every supported native render agrees with its independent
oracle; the largest native/authored error is `3.885780586188048e-16`.

Native spectral checks use float64 arrays before WAV serialization. Across all
platforms, maximum static-response error is `9.839129574045571e-11` dB against
the existing `1e-6` dB limit, and maximum gain at an analytical notch is
`2.4548418416535968e-15` against `1e-12`. The largest repeated-voice LFO residual
is `9.020562075079397e-17` at the unchanged waveform limit. Thus the supported
frequency/phase/depth and voice-relative restart cases pass without using the
production generator/filter helpers to construct their oracle.

Both backends' decoded native WAVs match exactly within each platform, and all
78 supported decoded native WAVs match exactly across platforms. All 48 earlier
baseline/pan native WAVs and all 28 earlier case-reference WAVs also match run
39422527853 on their respective platforms. Their SFZ, MIDI and source-WAV
hashes are unchanged. This separates the new coverage from any playback change.

The new reference results are deliberately more qualified than "all filters
match sfizz":

- All 28 applicable steady-response tests pass the predeclared absolute
  output-amplitude bound, including reference cases whose native key bindings
  could not prepare. These cover 48 note-response measurements at four probe
  frequencies each. Of those 192 frequency measurements, 26 have authored
  amplitudes at or below the reference uncertainty bound and are **unresolved
  for relative gain**, including analytical notches and strongly attenuated
  high harmonics. Passing their absolute bound does not validate deep-notch
  attenuation or a precise dB response. The native dB/null limits are not used
  as reference acceptance thresholds.
- The amplitude-order probe passes both native/reference and authored/reference
  waveform comparisons, through both backends on all platforms. Its changing
  envelope distinguishes amplitude-before-filter behavior at the original
  limit. A static linear cascade alone cannot establish filter order by audio;
  its imported declaration order is asserted separately.
- Of 30 new cases with native WAVs, two pass and 28 fail the native/reference
  waveform assertion. Eight further native/reference checks are unavailable
  because preparation failed; their failed tests carry that explicit status
  rather than a fabricated residual. The 38 authored/reference waveform checks
  independently produce two passes and 36 failures. Dynamic/order profiles have
  no steady-response claim, so their ten spectral checks are inapplicable.
  These failures remain distinct from successful static response checks; they
  have not all been attributed to the intermittent loader cutoff or treated as
  proof of equivalent dynamic algorithms.

The 129 failed tests comprise the earlier 57 waveform/repeatability assertions
and the new 72 failed/unavailable waveform assertions. The 50 skips comprise
the earlier 40 generic-native-law comparisons with no SFZ equivalence claim
and ten inapplicable steady-response checks. No supported native check is
skipped. Reference block-repeatability measurements are unchanged from the
pan qualification. The result qualifies the tested static, velocity-only and
standalone-LFO native contracts; keyboard-based combinations are not qualified.

The final ordered response/cutoff/Q assertions were also checked against every
new imported document from all three artifacts and exercised locally on the
cascade; this assertion strengthening changes no generated input or audio.

JUnit results, import/render documents, original native exceptions, reports,
waveforms, equations and reference process/build manifests are retained in the
run's artifacts. Downloaded evidence and `analysis.json` are under
`/private/tmp/safaz-ci-41438715332`; the inspection script is
`/private/tmp/safaz-filter-audit-20261102.py`. Previous artifacts were downloaded
for comparison under `/private/tmp/safaz-filter-prior-39422527853`. These are
temporary paths; uploaded evidence retains the workflow's 14-day lifetime.

## Key event binding follow-up, 2026-11-02

The sampler gap is fixed in enge `e879eb642378b71da919fc24190fd4e5e194523b`.
The offline sampler accepts key EventBindings in instrument and slot settings.
Each voice captures its prepared onset key, exposes it to routes in MIDI units
(0 through 127), and retains it across controller changes, later notes and
snapshot restoration. The existing unit-range control snapshot stores key/127;
route evaluation restores the key units. Velocity retains its original path.
Other engines do not gain key-binding support from this change.

The existing velocity regression now also covers keys on both backends and
both settings locations, with overlapping voices, keys 0/1/64/127, a competing
control of the same name, independent velocity and fixed pitch, releases, and
snapshot restoration across rendering partitions. It writes two-second 48 kHz
WAVs. enge's suite reports **1,244 passed, 21 skipped**. Ruff, formatting,
changed-file pyupgrade and type checking of the changed production files pass.
The full enge type check still reports two return-type errors in unchanged
`enge/native.py` at lines 150 and 170; this task does not repair those unrelated
annotations.

Safaz `ae412ffbed0d7dacd61c4e1e8473f9fe28180e25` pins that enge revision in a
separate dependency commit. No other package revision changed; the lock's
resolver date metadata advanced. The enge revision also includes a preceding
documentation-only plan reconciliation. sfizz, uFor, meedee, envelfo, reference
fixtures, DSP equations, workflow configuration and numerical tolerances are
unchanged. No sfizz workaround was added and no upstream report was sent.

Safaz's unit suite reports **351 passed**, and Ruff, formatting and type checks
pass. The full local reference suite against the installed locked dependency,
without configured sfizz, reports **267 passed, 211 skipped, zero errors**.
All 114 native filter checks now pass, including the previously blocked 24;
the three cutoff-bound diagnostic regressions also pass. Skipped comparisons
are not evidence of sfizz equivalence.

### Three-platform rerun

[Run 41442241577](https://github.com/rec/safaz/actions/runs/41442241577) ran at
safaz `ae412ffbed0d7dacd61c4e1e8473f9fe28180e25`. All platforms built and
rendered successfully and uploaded complete evidence. The workflows remain red
because external comparison failures remain failures.

| Platform | Passed | Failed | Skipped | Errors | Native filter checks |
| --- | ---: | ---: | ---: | ---: | ---: |
| Linux | 299 | 129 | 50 | 0 | 114 passed |
| Windows | 299 | 129 | 50 | 0 | 114 passed |
| macOS | 298 | 130 | 50 | 0 | 114 passed |

The original 144 native baseline/pan checks also pass on every platform. The
previous 24 setup errors are now passes. All 86 native WAVs are identical
between backends and across platforms, and the 78 previously supported native
WAVs are unchanged from run 41438715332. There are no native or reference
rendering-failure records. Each artifact contains 86 case reports and 561 WAVs;
all **1,683 WAVs** were decoded and checked for 48 kHz rate and finite samples.
The largest absolute sample across these files is below 0.214.

The maximum native/authored error remains `3.885780586188048e-16`. The largest
static-response error is `9.839129574045571e-11` dB against `1e-6` dB, the
largest analytical-null gain is `2.4548418416535968e-15` against `1e-12`, and
the largest repeated-LFO error is `9.020562075079397e-17` against the unchanged
waveform bound `6.303515625e-5`. These metrics use float64 render arrays before
WAV serialization. Keyboard tracking, combined key/velocity tracking,
second-filter tracking and the combined key/velocity/LFO profile now satisfy
the authored contract on both backends on all three platforms.

Linux and Windows retain the earlier 129 external failures: 56 baseline/pan
waveform comparisons, 72 filter waveform comparisons and one repeatability
comparison. The eight previously unavailable native/reference filter
comparisons now execute and fail their waveform assertions. Only the two
amplitude-order filter variants pass full reference waveform comparisons;
none of the remaining failures has been waived. All 28 applicable reference
response cases pass on Linux and Windows; macOS passes 27 and fails one.
The same 50 intentional skips remain: 40 generic native-law comparisons with
no SFZ-equivalence claim and ten non-steady filter response cases. The earlier
PCM16 relative-response resolution limits still apply.

### Additional macOS sfizz cutoff observation

Of 70 reference WAVs compared with the previous filter run on each platform,
all Linux and Windows files and 69 macOS files are identical. The one changed
file is `filter-tracking-velocity-up-native-256/reference.wav`. Its first note,
key 60 at velocity 32, diverges at frame 8466, 8191 frames after the authored
onset at 275. Its audible filter tail ends at 8490. The steady-response window
12275:24275 contains only a one-PCM16-step floor (peak `3.0517578125e-5`),
whereas the normal reference render peaks at `0.004547119140625` in that window.
The resulting projection fails the unchanged absolute amplitude bound. Later
notes are unchanged.

The independent sfizz invocation for the NumPy-labelled case in the same run
matches the earlier normal output. The backend label does not select a sfizz
DSP backend: these are separate upstream render invocations on identical
inputs. This near-8192-frame truncation is consistent with the previously
reproduced preload cutoff, rather than evidence of a native tracking defect.
The loading-race mechanism remains an inference, not a debugger-proven cause.
The failed render was retained without retrying or replacing it.

The separate block-size repeatability probe is unchanged: repeated 256-frame
renders agree, 64 versus 256 fails (maximum error about 0.107), and 257 versus
256 passes, exactly on Linux/Windows and within one PCM16 step on macOS.
No tolerance, timing alignment, gain fit or reference modification was added.

Downloaded artifacts and `analysis.json` are under
`/private/tmp/safaz-ci-41442241577`; the audit script is
`/private/tmp/safaz-key-audit-20261102.py`. It checks input hashes, pinned source
manifests, ordered filter imports, all WAVs, numerical criteria and prior-run
comparisons. These local paths are temporary and the workflow artifact
retention remains 14 days.

### Remaining boundary

The native keyboard-binding gap is closed. Full sfizz waveform equivalence and
reference repeatability remain unestablished. Keep the upstream report parked
for human review. Any further waveform investigation should distinguish stable
filter/transient differences from intermittent truncated reference renders;
the successful authored native contracts do not prove that sfizz is wrong.

## Flexible envelope destination-depth timing

Pinned sfizz amplitude renders at 48 kHz recover the depth signal by
dividing a controlled render by the corresponding neutral render. The
fixtures cover 256- and 257-frame callbacks, continuous and 25% stepped
depth, and zero and 1 ms smoothing during both sustain and release. The
recovered trajectories agree with the expected signal to within `2e-5`.

- The controller curve maps each CC value before linear interpolation. The
  first point carries the previous callback's value. A later point within
  the callback can affect frames before its MIDI timestamp.
- Step quantization operates on the mapped endpoints. In the tested
  transitions, sfizz divides each transition into equal integer frame spans
  for the intervening levels. Leftover frames can move the start of the
  following transition earlier than the authored CC offset. Volume depths
  of 6 dB and 12 dB produce the same normalized trajectory with steps of
  1.5 dB and 3 dB, respectively. A depth of -12 dB with a 3 dB step
  produces the same continuous waveform as -12 dB with no step.
- Smoothing follows interpolation. From the start of each callback, sfizz
  processes groups of up to 16 frames and uses the last input in each group
  as its target. A changed target sets a linear slope over the greater of
  the group length and the smoothing duration in frames. The first output
  advances by one increment. An unchanged target preserves the slope across
  groups and callbacks.
- A voice joining during a transition observes the same running signal as
  an existing voice with the same controller settings. Changing only the
  second voice's smoothing duration produces a distinct signal. Both
  configurations advance the smoother through an entire callback with no
  voices. From onset, the joining voice matches its render with an existing
  voice sample for sample. The existing voice also matches its solo render.

These results cover destination-depth CCs. Stage duration and level controls
use separate callback timing.

Reimporting with `flex_envelope_response="sfizz_callback"` after exporting
the supported SFZ restores the same sampler slots. Both enge offline
backends and native live match the pinned normalized amplitude trajectories
within `2e-5` in all 16 cases above.

The 16 corresponding CC129 cases send channel pressure in place of CC1.
Pinned sfizz bypasses the authored square curve for these events. It still
steps and smooths the interpolated pressure, and all three enge renderers
match within `2e-5` through sustain and release. Export retains step and
smoothing and reimports to the same sampler slots. An additional fixture
sends no pressure and triggers during the first callback. A reverse curve
with 10 ms smoothing produces an audible tail from its initial value of
one, while the linear curve with the same smoothing stays silent. Both enge
offline backends and native live reproduce this tail, including when the
first callback is silent. The reverse and custom startup curves round-trip.

## Moving pitch and pan with envelope depth CCs

The callback-profile fixtures change a curved, smoothed depth CC while
the envelope is rising and again during release. They cover pitch, mono
pan, and stereo balance with 256- and 257-frame callbacks. Export followed
by reimport preserves the sampler slots. Both enge offline backends and
native live replay the release callback sample for sample after a restore.

An affine PCM source and a dry render recover fractional source position
independently of the voice gain. All enge renders agree with pinned sfizz
within one source frame in the attack and release windows. sfizz integrates
the current pitch increment before reading the frame, except at onset.
enge reads the frame before advancing. Gain-normalized pan angle matches
within two cosine-table intervals for mono and three for stereo. The
pinned stereo path applies both pan and position table lookups. These
bounds leave source traversal order and pan-table rounding visible in the
comparison.

## Additional work beyond the prompt

None for this follow-up. The preceding three-platform rerun separately
included the user-approved meedee Windows build-path fix and safaz lock update.

## Modulation batch and waveform correction, 2026-11-02

The approved batch implemented filter LFO delay/fade, signed pitch and amplitude
LFOs, and explicit continuous pitch bend. Filter-envelope import remains
unimplemented: the user requested a portable design proposal before any shared
model/runtime changes. See [the envelope design](../plan/filter-envelope-design.md).

The sampler needed to expand composed Patch generators and preserve their state
in snapshots. enge `5a7c2bce6fcbffbaa667058dc9ed108b312010c8` implements this using
its existing Patch preparation path. safaz pins that revision; uFor, enveLFO,
meedee and sfizz remain at their previous revisions. The enge suite reported
1248 passed and 21 skipped. The safaz unit suite reports 386 passed.

### First expanded three-platform run

[Run 41453952151](https://github.com/rec/safaz/actions/runs/41453952151) used safaz
`a944c997ffab56f9264eff0527a9de20991029d5`. Linux, Windows and macOS each report
**359 passed, 181 failed, 56 skipped and zero errors**. Each platform retains
112 case reports and 753 WAV files. All WAVs are finite and 48 kHz.

- All 132 native filter assertions, 40 native modulation assertions, two
  held-note/part-isolation/snapshot checks, and 144 baseline/pan native checks
  pass. The 112 native case WAVs are identical across platforms, and all 56
  backend pairs agree exactly. All 86 pre-batch native WAVs remain identical.
- The maximum native/authored waveform error is below `7.78e-10`. The separate
  two-part pitch-bend regression's maximum error is below `1.86e-10`.
- The 181 failures consist of 84 filter waveform comparisons, 40 new modulation
  waveform comparisons, 56 baseline/pan waveform comparisons, and one
  repeatability assertion. No native failure is hidden by an external failure.
- Linux and Windows retain the previous reference WAVs for all 66 comparable
  older cases. macOS has two baseline/pan changes beginning at frame 8466,
  consistent with the previously observed first-note cutoff, and an extra
  repeat-render difference. This run does not resolve reference repeatability.

These native passes verified our authored equations, not the chosen waveform's
agreement with sfizz. Inspection between LFO peaks exposed an implementation
mistake in the new pitch/amplitude profiles: they used a triangle.

### Pinned-source waveform audit and correction

Pinned sfizz's `Region::parseLFOOpcode` selects `LFOWave::Sine` for the v1
`pitchlfo_*`, `amplfo_*`, and `fillfo_*` families. Its `LFO::eval<Sine>` is a
parabolic approximation, **not an exact sine and not a triangle**:

`x = 2 * phase - 1; signal = -4 * x * (1 - abs(x))`.

Source: [Region.cpp](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/Region.cpp)
and [LFO.cpp](https://github.com/sfztools/sfizz/blob/f5c6e29f23b8057867c08e88f5f6ac6738baa30b/src/sfizz/LFO.cpp).

safaz `f535c4af43801cfebf360eac68ab7c5108f27802` corrects the new pitch/amplitude
choices to `sfizz_parabolic`. Existing triangle, affine and product generators
express the equation without shared model or DSP changes. Delay freezes the
initial audible phase; fade multiplies the signal before cents/dB conversion.
Unit checks now include between-peak positions. The independent audio oracle
uses the pinned-source phase equation, not the importer's composition formula.

As an explanatory diagnostic only, compare absolute sample magnitudes over
first-note relative frames 1024 through 22999 against the Linux run above:

| Amplitude profile | Previous maximum magnitude error | Corrected maximum magnitude error |
| --- | ---: | ---: |
| +6 dB | 0.01470564 | 0.00005745 |
| -6 dB | 0.01470189 | 0.00005421 |
| +10 dB, 100 ms delay, 200 ms fade | 0.02851710 | 0.00005987 |

There is no gain fit or time shift. This magnitude diagnostic removes sign and
excludes boundaries, so it is **not** a replacement for the full signed waveform
acceptance test. It demonstrates why checking only peaks missed the waveform
mistake. Remaining signed waveform failures must still be retained.

The older explicit `filter_lfo_response="sfizz_triangle"` behavior is unchanged.
It selects a convention different from the default v1 sfizz waveform. Its
reference mismatch is therefore partly a known convention difference and must
not be presented as evidence that sfizz is wrong. Changing that existing filter
profile is a separate playback decision.

After correction, the local matrix reports **327 passed, 269 reference-related
skips and zero failures/errors**; focused modulation audio checks report 40
passed and 40 external-reference skips. Ruff, formatting, safaz type checking,
pyupgrade and whitespace checks pass. The replacement three-platform run is
[41456697605](https://github.com/rec/safaz/actions/runs/41456697605), at the
correction revision above. Its results will be recorded below.

The corrected Linux job has completed and its reports and WAVs are inspected:
359 passed, 181 failed, 56 skipped, zero errors. All 112 native cases pass their
authored checks, 56 backend pairs agree exactly, and all 86 older native WAVs
remain identical. All 66 comparable older reference WAVs are also unchanged.
The maximum native/authored error remains below `7.78e-10`; no native or
reference render failures are present. The 181 external failures retain the
same categories listed above. Correcting the LFO shape does not by itself fix
the full signed waveform differences. At this checkpoint Windows is building
and macOS is queued; their corrected results are not yet qualified.

Follow-up checkpoint: corrected Windows evidence is now downloaded and audited.
It also reports 359 passed, 181 failed, 56 skipped and zero errors. Its 753 WAVs
are finite and 48 kHz, all 112 native case WAVs match Linux exactly, all 56
backend pairs agree, and all 86 older native WAVs remain identical. Maximum
native/authored error is below `7.78e-10`. The sfizz pin, input hashes and
numerical limits are verified by the artifact audit. macOS remains queued.

The user authorized further work up to, but not including, enge changes, then
requested a stop for coordination with enge's separate work. The envelope
proposal now includes the captured-duration and observation contract, one-shot
restrictions, interruption/snapshot rules and analytic conformance examples.
Shared model/runtime implementation and safaz filter-envelope import remain
pending that coordinated consumer integration; no enge files were changed.

## Completed enge integration review, 2026-11-02

The user confirmed enge was ready for review. Its clean head is
`a853abcbd654cd7b92d82e78e301f389e547803d`; `cc3aeaf` now preserves envelope
curves across NumPy, native spans and persistent runtime amplitude conversion.
The proposed exponential approach can resolve at stage entry into an existing
curved segment and a terminal linear segment. A 5,005-point local comparison
against the direct exponential equation has maximum error
`2.220446049250313e-16`. This is mathematical validation, not an audio or
snapshot qualification. See [the envelope design](../plan/filter-envelope-design.md) for the revised design,
adapter touchpoints, rational-time boundary issue and authored/resolved index
requirements. No shared runtime, dependency pin or enge code changed.

The corrected reference workflow's macOS job ultimately finished as
**cancelled**, without producing corrected comparison evidence. The reason for
cancellation was not established. Linux/Windows qualification above remains
valid; corrected three-platform qualification is incomplete.

sfizz, its source inputs, and all numerical tolerances remain unchanged. The
upstream cutoff report remains parked for the user's human review.
## Parabolic first-filter LFO qualification

The `filter-lfo-parabolic` fixture selects the pinned player's v1 parabolic
waveform in safaz. Both enge backends agree with the independent authored
cutoff and filter oracle to within `2.23e-16` peak. The frozen sfizz output
starts and ends both notes one frame earlier. Unshifted comparisons show
`0.0110851` peak and `0.000290621` RMS residuals. The existing waveform
budget remains unchanged, and the fixture reports the disagreement using
the suite's named expected-failure policy. The observed frame difference
does not establish the cause of the entire residual.

The [onset and source-traversal experiment](test_filter_lfo_residual.py)
compares the first 8,192 source frames with blocks of 64, 256 and 257. The
audited fmidi clock gives frame 274 for the note authored at 275, and sfizz
repeats one source sample after the first voice block, at frames 320, 512
and 514 respectively. Predicting both events from the client and voice
rules gives a constant-cutoff peak error of `4.612e-5` for all three blocks,
within the existing `6.304e-5` limit.

With the same onset and traversal, the independently authored parabolic
profile leaves a peak residual of `0.001145`–`0.001148`, versus `0.015059`
for the triangle profile. Before accounting for those two events, the
parabolic residual is `0.005692` with blocks of 64 and `0.011085` with blocks
of 256 and 257. The constant-cutoff control isolates a remaining difference
in the modulated path.

The optional [direct class probe](envelope_probe/README.md) reproduces the
renderer within `4.675e-5` over that window across all three block sizes.
Exchanging only the oscillator output in the frozen filter changes the
audio peak by `3.417e-6`. Exchanging only the TPT filter for the frozen
biquad with the same authored oscillator changes it by `0.001121`–`0.001124`.
The dynamic filter realization accounts for the parabolic profile's remaining
error in this window. The triangle profile also has the deliberate waveform
difference measured above. The full signed comparisons retain their original
clocks, inputs and limits.

## Direct CC130 callback sharing

The [two-key pressure fixture](test_direct_pressure_source.py) isolates
volume on opposite stereo channels. Depths of 6 and 12 dB share a source
when their steps are 1.5 and 3 dB. Raising the second step to 6 dB gives
it a separate source that reads its own requesting voice. Both cases use
the same custom curve and are verified without smoothing and with a 2 ms
ramp. The last pressure event queued for the selected key supplies the
whole callback, including frames before the event. The player applies
the curve and normalized quantization before smoothing. A silent callback
advances the smoother toward the quantized value of zero raw pressure.

In the shared case, note-off at frame 1024 leaves the first voice in control
through its terminal fade. The surviving voice supplies pressure beginning
at frame 3840 in the 256-frame fixture. The smoother continues from the
previous source value when ownership changes.

A new key-60 note at frame 4160 reuses the first render slot. Its shared
route already controls the right channel at frame 4096, even though its
own left-channel audio starts at 4160. With separate normalized steps,
the right channel continues to read the surviving key-61 voice.

The `sfizz_callback` import and export round trip renders identically in
pinned sfizz in all four cases. Both offline backends and native live match
the surviving voice through release handover and pre-onset slot reuse.
The portable amplitude envelope emits the captured level on the note-off
frame, one frame later in its release progression than the pinned player.
The released-channel comparison accounts for that frame. The shared
pressure signal and the surviving-channel comparison use the original clock.

A separate moving fixture applies the same stepped and smoothed callback
source to pitch, amplitude, and mono pan. Its SFZ export again renders
identically in pinned sfizz. Both offline backends and native live agree
with the first 1,536 stereo frames within `5e-4` peak, covering changing
source positions, gain, and stereo balance.

An earlier voice with `volume_oncc130=0` still requests the shared source.
Its zero key pressure holds the second voice at unity even though the
second key has full pressure. Import, playback, and export preserve that
request in the callback profile.

The two-key fixture also tests overrides at built-in indices 0, 1, and 4.
Index 0 is selected through the default CC130 curve. The cases for indices
1 and 4 author explicit CC10 or CC7 and CC11 routes to suppress sfizz's
implicit pan and gain controls. Renumbering the override to a custom index
keeps the pinned re-export sample-for-sample identical in all cases.
