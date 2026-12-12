# safaz audit

## Resolution log

All 15 numbered findings are resolved. The original findings below refer to
the audited revision and preserve reproduction steps.

- Cost and maintainability. The polyphony check sweeps key boundaries per
  trigger and counts inclusive MIDI velocity ranges. For 128 single-key slots
  and a limit of one, the best of three local timings fell from 560 ms to
  0.42 ms. This measures the check alone. Region compilation names its
  response arguments. Channel labels and binary32 rounding each have one
  implementation.
- Public names. Keep the existing release policy imports to avoid breaking
  clients. The module now describes all of its playback policies. Neither
  uFor nor enge uses `read_audio_metadata` directly, but it remains a useful
  public entry point and has a snapshot equivalence test.
- Documentation. The README example was checked with a sibling sample
  directory, including export and packaging. The guide separates include
  and sample roots, distinguishes static volume from modulation limits and
  links to diagnostic help. Historical qualification and measurements live
  under `plan/`.

- Fixed 15. Optional uFor and enge bindings carry Program Change. The
  combined jRhodes3c patch imports all 150 regions without diagnostics.
  An offline trace selects mono, stereo, silence and mono for programs
  0, 1, 2 and 0. A separate pinned sfizz fixture checks startup and changes.

- Fixed 12–14. The three sfizz clients check output closure, bound requests
  and reject truncated events. The reference harness checks source provenance
  once per worker and enforces each selected comparison's probe requirements.
  The manual workflow builds all four executables in one CMake tree.

- Fixed 7, 8 and 10. Patch, include and sample acquisition use reccy's
  confined nonblocking opens. Each verified snapshot is closed after
  inspection and optional staging. Inspection reuses the measured identity.
  Regression cases cover a swapped parent, FIFOs and a 32-descriptor limit.

- Fixed 6, 9 and 11. Both containers validate loop counts and payload sizes
  with bounded reads. Parse-wide budgets cover repeated and empty includes,
  nested macros, substitutions and generated text.

- Fixed 1–5. The reader and mapping regressions cover controller spelling,
  unresolved packages, unsafe exports, region identity and comment handling.
  Import and export now deduplicate diagnostics in insertion order, sample
  paths use ordered keys, and the unused preprocessor pattern is gone.

## Original review

Reviewed main at `0fe031a` on 2026-12-12. Start with silent changes to
instruments and incomplete packages. The next group covers stalls, resource
exhaustion and access to changing files. Each entry gives a way to check a fix.

**Reproduced** means a small local example exercised the Python code.
**Inspection** means the finding follows from the indicated code path.
**Risk** identifies a condition to test before claiming an observed failure.
The review covered the converter, local asset handling, selected reference
tests, all three C++ probes and the user guides. It did not run renderers,
stress tests, race detectors or sanitizers.

## Silent changes and missing data

### 1. Zero-padded controller numbers lose their bounds · Reproduced

`safaz/registry.py:927`, `safaz/compiler.py:460,1566,1833`. With a MIDI
binding, `<region> sample=sample.wav locc074=64 hicc074=90` compiles with
`complete=True` and a CC 74 condition spanning 0 through 1. The intended
limits are 64/127 and 90/127. The compiler parses the number as an integer,
then looks up `locc74` and `hicc74` in a dictionary keyed by authored spelling.
Both lookups fall back to defaults. A layer can sound at every controller value.

Canonicalize the numeric suffix when collecting effective declarations.
Keep the original opcode for diagnostics. Test padded and unpadded spellings
across global and region overrides, with values 63, 64, 90 and 91. Check the
trigger and crossfade families for the same key reconstruction.

### 2. A verified package can omit the instrument's dependencies · Inspection

`safaz/reader.py:196–245`, `safaz/parser.py:63,513–580`. A patch containing
only `#include "layers.sfzh"` parses with an unresolved directive and zero
regions under the default options. Packaging ignores the diagnostic, finds
no samples and publishes a manifest containing only the entry file. Verification
checks the bytes listed in that manifest. A mixed patch can lose just one layer.

Fail before publication on unresolved includes and identify the directive and
`resolve_includes=True`. Keep unrelated musical diagnostics separate from
dependency discovery. Check include-only and mixed patches, verify that failure
leaves the destination absent, then reload the resolved package in isolation.

### 3. Complete exports can contain unreadable or altered sample names · Reproduced

`safaz/exporter.py:5686–5699`, `safaz/parser.py:334,618–640`. A valid uFor
relative path `$take.wav` exports as `sample=$take.wav` with no diagnostic.
Parsing the output raises `Undefined SFZ variable $take`. The output guard
also permits leading or trailing whitespace that the parser strips.

Check file names against the actual variable syntax and whitespace handling.
Report the native sample path when literal round-trip is impossible. Test
`$take.wav`, `$1.wav` under the inline profile, surrounding whitespace,
ordinary internal spaces and the already supported `F#2.wav`.

### 4. Slot metadata can move to another region · Reproduced

`safaz/parser.py:120–191,263–283`, `safaz/compiler.py:656`. Put a valid
`// recs:slot` line naming the first slot immediately above
`<region> sample=a.wav <region> sample=b.wav`. The parser returns metadata
keyed by 2. It counts every literal header on the line before assigning the
pending metadata. The independent counter also misses uppercase headers and
counts header text inside trailing comments. Two pending slot records silently
overwrite one another.

Attach metadata to the next actual region token. Reject competing records
with their source lines. Check multiple headers, mixed case, commented headers
and an intervening include, keeping the existing metadata syntax.

### 5. Enabling includes changes ordinary metadata · Reproduced

`safaz/parser.py:59–62,235–238,462–472`. Export a title of `a /* b */ c`.
Parsing preserves it by default. Supplying an include loader blanks the middle
of the title even when there are no includes. A delimiter in the title paired
with one in the description can erase JSON fields and raise a validation error.
Block comments are removed before the include pass recognizes line comments.

Recognize comments in source order. Preserve the original metadata line and
use a position-preserving view for directive detection. Parse the same export
with include loading on and off and compare all metadata fields.

### 6. Multiple embedded loops collapse silently to the first · Inspection

`safaz/assets.py:79,102,108–120`, `safaz/compiler.py:3599–3671`.
The shared WAV/FLAC decoder treats the loop count as a boolean. A chunk
declaring two loops with only one record can pass. A valid second record
disappears before the compiler can report a representational limit.

Validate the declared record count against the chunk length. Distinguish a
truncated table from an unsupported multi-loop sample. Test a valid pair, a
missing second record and an explicit SFZ loop override. Use format-neutral
wording for the compiler's current “WAV smpl loop type” diagnostic on FLAC.

## File access, memory and progress

### 7. A path can change after the containment check · Risk

`safaz/reader.py:117–138,210–230,248–279`, `safaz/assets.py:23–39`.
The reader resolves a sample and checks it against the authorized root, then
opens it later. The snapshot passes the sample's immediate parent as the root
to reccy. If that parent is replaced with a symlink after the check, reccy's
POSIX opener follows the replacement when opening its root. Its no-follow
checks apply to components below that root. Includes also use a separate
resolve/check/read sequence. Snapshot integrity protects bytes after opening.

Keep the authorized directory as the anchor through acquisition. Reuse
reccy's confined relative open for the checked target and preserve supported
in-tree symlinks. Test a deterministic parent swap between checking and
opening for reads and packages. Verify that outside bytes never appear.

### 8. A FIFO can block import indefinitely · Risk on POSIX

`safaz/assets.py:23–39`, `safaz/reader.py:123–128`, pinned reccy
`runtime/assets.py:1163–1204`. Opening a named pipe for reading can wait
for a writer before the descriptor's regular-file check runs. The size limit
cannot bound this wait. Direct text reads also accept special files.

Use a nonblocking open followed by a regular-file check at the shared
acquisition boundary. Exercise patch, include and sample FIFOs in a child
process with a short deadline and no writer. Require a prompt path-specific
error. A pre-open stat alone leaves a replacement race.

### 9. Expansion has no total work or memory limit · Inspection

`safaz/parser.py:235–242,427–510,618–640`. The depth limit of 32 and
cycle checks allow each file to include the next twice. Twenty such levels
produce over a million leaf copies. Caching source reads still leaves repeated
expansion, source locations, token matches and inherited opcode lists.
Successive macros that each concatenate two copies of the previous macro
have the same growth. Long acyclic macro chains can reach Python recursion
limits. Empty include trees can consume work without emitting bytes.

Bound include visits, expanded text and macro substitution work per parse.
Check before constructing large intermediates. Use small test budgets to
exercise wide, deep and empty expansions and report the originating directive.

### 10. Large libraries exhaust descriptors and temporary storage · Inspection

`safaz/reader.py:137–138,208–245`, `safaz/assets.py:23–46`, reccy
`runtime/asset_sets.py:69–104`. Each sample gets a temporary store and
snapshot. The shared preparation stack holds every stream until the last
sample opens. Packaging also retains include streams. Peak descriptors grow
with file count and temporary bytes with the entire library. These resources
are released on exit. A large import can fail before reaching that point.

For reading, inspect one snapshot at a time and retain metadata plus collected
failures. For packaging, stage verified bytes incrementally and preserve
exclusive publication. Avoid reopening mutable originals. Check with more
small files than the process descriptor limit, including two missing samples.

### 11. WAV loop inspection reads the entire declared payload · Inspection

`safaz/assets.py:74–102`. WAV calls `fp.read(size)` using an unsigned
32-bit chunk length even though only 60 bytes are decoded. A large chunk can
cause a large allocation. A short physical chunk can pass when its first
record fits. FLAC already checks the enclosing block and limits the read.

Check the WAV extent against the snapshot length, then read the header and
required records with bounded requests. Test declared lengths exceeding the
file and a valid chunk with a large sampler-data tail using a recording stream.

### 12. Native probe arithmetic and output errors · Risk

`reference_test/envelope_probe/main.cpp:22–37,48–76,92–133`. Positive
frame and block counts are accepted without practical upper bounds. Multiple
frame-sized vectors are allocated before reading samples. With a sufficiently
large request, signed `at += block` can overflow after a short final block.
The envelope path also lacks the LFO path's trigger-delay validation.

Bound the diagnostic request before allocation, advance by the processed
count and test invalid sizes without allocating huge buffers. In all three
probes, explicitly close and check the output before returning success so a
final buffered write failure is observable.

No concrete lock cycle, dangling pointer, use-after-free, persistent allocation
leak or ordinary-size out-of-bounds access emerged in the reviewed paths.
The probe channel pointers refer to vectors that stay alive and retain their
storage during processing. External renderer and decoder internals remain
outside this review.

## Correctness of verification and remaining behavior

### 13. A required reference run can skip the requested comparison · Inspection

`reference_test/conftest.py:104–122` checks three paths. For example,
`reference_test/test_controller_trigger_source.py:41–43` skips a missing
MIDI probe even under `--require-reference`. That test also bypasses
`harness.verify_source`, which other tests invoke individually. The same
green result can therefore cover different checks or a different source tree.

Verify the source once per reference session or worker. Require each selected
test's own probe when qualification is mandatory. Keep optional runs skippable.
Check missing probe, wrong revision and a selected test needing no probe.
Bound the three Git subprocesses in `harness.py:79–96` as well.

### 14. A truncated final MIDI event can pass · Inspection

`reference_test/envelope_probe/midi_pressure.cpp:52–65,94–95`.
`readEvent` returns false for both clean EOF and a missing field. A final
`100 n 60` without velocity sets EOF, clears pending and can produce a
successful render with the note silently dropped. Distinguish clean EOF
before a record from extraction failure inside one. Exercise incomplete
note and beat records, a complete record without a newline and an empty file.

### 15. Program-selected layers need a MIDI binding · Known gap

`safaz/registry.py:1176,1235`, `safaz/compiler.py:1408–1480`.
The combined jRhodes3c patch selects mono on program 0 and stereo on 1.
The current four diagnostics are legitimate. The pinned uFor MIDI input
has no Program Change source and enge ignores that message. Retain the
diagnostics until the binding and playback contract is settled. Check startup,
0 to 1 switching, program 2 selecting neither layer, channel scope and export.

## Cost and maintainability

- **Repeated hashing.** `prepare_assets` hashes every snapshot, then
  `inspect_audio` immediately hashes it again. Pass the already measured
  identity through the internal inspection path. Keep standalone inspection
  self-contained. Count full reads of one large sample and check its digest.
- **Quadratic lookups.** `parser.py:79–93` scans a list for each sample.
  Both the reader and compiler call it. Use insertion-ordered dictionary
  keys to preserve asset numbering. `exporter.py:5699–5709` similarly
  scans every prior issue. Index by location, value and reason while retaining
  first occurrence order.
- **Repeated diagnostics.** Reproduced two identical diagnostics for
  `<global> cutoff=500 <region> sample=sample.wav <region> sample=sample.wav`.
  The compiler appends per region and sorts at line 868. Deduplicate identical
  source findings while retaining different reasons and include occurrences.
  Check one inherited declaration across thousands of regions.
- **Polyphony cost.** `polyphony.py:25–43` scans all slots at each of
  16,384 key/velocity pairs per trigger when the limit is smaller than the
  slot count. Group by trigger, stop counting on overflow, and benchmark
  sparse layers. If still costly, accumulate rectangular coverage with a
  two-dimensional difference array. Preserve inclusive velocity boundaries.
- **Conversion code is difficult to review in pairs.** `compiler.py` and
  `exporter.py` total 10,971 lines. The call at `compiler.py:607` passes
  dozens of positional arguments, including similar response selectors.
  Start by naming the easily transposed arguments. Keep corresponding import
  and export rules together when changing a feature, as in `spatial.py`.
  Avoid splitting solely to reduce line counts.
- **Duplicated conventions.** Channel labels are constructed in
  `compiler.py:419` and `model.py:140`. Binary32 rounding is repeated in
  `compiler.py:1399`, `modulators.py:1576` and `flex_envelope.py:1142`.
  Use one implementation per convention and preserve the exact rounding
  points. Keep reccy's snapshot and exclusive publication primitives.
- **Names and unused code.** Remove the unused `PREPROCESSOR` pattern in
  `parser.py:650`. Its “Lossless” module description overpromises because
  parsing discards layout and flattens inheritance. `release.py` also owns
  repeat windows and synchronization policies. Move those beside traversal
  rules when editing them. `midi_pressure.cpp` handles notes, transport,
  CCs and pitch wheel too. Describe it as the MIDI event probe in setup
  instructions. No in-tree caller of `read_audio_metadata` was found, but
  it is a public convenience function. Check downstream use before removal.

## User documentation

1. Correct `doc/import-status.md:28`. Static region volume accepts finite
   values without the former cap (`compiler.py:3808`, `exporter.py:2772`).
   Keep the separate EQ and modulation limits clear.
2. Put one working import, diagnostic and export example in the README.
   Show how to inspect a partial result and where to save a library-relative
   export. Explain that the root is the base for its sample references. Show
   when to enable includes and how to pass the returned MIDI binding and
   applicable conversion metadata back to export. The current example stops
   before checking export and the three metadata requirements are scattered
   across `doc/conversion.md:184,303,1616`.
3. Replace the blanket parent-traversal statement in
   `doc/conversion.md:452–460` with separate sample and include rules.
   An explicit library root allows sibling samples. Includes stay relative to
   the main patch directory. Replace “Vendor-specific #include preprocessing
   is not implemented” with guidance on enabling the available loader.
4. Make `doc/index.md` lead to file import, packaging, conversion choices,
   diagnostics and the support table. Link the prerelease scope directly.
   Move worker timings, historical proposals, approval dates, extraction
   history and maintainer commands out of the user's reading path. Remove
   the empty project-planning section from `doc/prerelease.md`.
5. Keep one task-oriented account of defaults and fidelity limits. The
   1,670-line conversion guide and 289-line import summary repeat behavior
   and have already diverged on volume. Replace module inventories, obsolete
   Recsam migration details and duplicated signatures with API links. Retain
   examples that explain audible differences, required options and how to
   handle a diagnostic.

## Additional work beyond the prompt

None.
