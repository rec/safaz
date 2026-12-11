# safaz 0.3.0rc1

This prerelease candidate covers import, export, and playback of file-backed
SFZ instruments. The qualification uses local mono and stereo WAV samples at
48 kHz. safaz converts the instrument and its MIDI binding to uFor data.
enge renders the resulting data through its NumPy and native offline
samplers and its native live sampler.

## Qualified profiles

Use the named options on both `safaz.reader.read` and `safaz.exporter.write`
where applicable. For MIDI-driven behavior, request a binding on import and
pass the returned binding to export.

| Area | Qualified behavior | Reference fixtures |
| --- | --- | --- |
| File-backed regions | Key and velocity selection, pitch center and key tracking, static region gain and pan. The fixture checks rejected velocity, octave transposition, and the gain ratio at the mapped starts. | [Mapping, pitch, and gain](../reference_test/test_controller_trigger_source.py) |
| Sample traversal | One-shot and unlooped starts, directional continuous and sustain loops, finite repeats, and reflected reverse coordinates with `reverse_coordinates="sfizz_stream"`. `sample_count_response="sfizz_repeat"` preserves the qualified repeat seam and declaration order. `sample_end_response="portable_hold"` preserves the terminal frame on qualified one-shots and repeats. | [Controller starts and sample traversal](../reference_test/test_controller_trigger_source.py), [sustain-loop timing](../reference_test/test_sustain_loop_release_source.py) |
| Amplitude and pitch | Static region gain and octave tracking, and the portable mappings for amplitude, pan, and pitch in the named pressure and envelope fixtures. The comparisons check held values or moving behavior within each fixture's declared tolerance. | [Channel pressure amplitude and pan](../reference_test/test_direct_amplitude_pan_pressure.py), [flexible pitch and pan envelopes](../reference_test/test_flex_pitch_pan_depth.py) |
| Keyswitches | A shared consumed range, sticky single keys and intervals, held switch edges, and their precedence under `controller_trigger_response="sfizz_changes"`. A physical note-off can capture these conditions for a later release. | [Keyswitch starts](../reference_test/test_controller_trigger_source.py), [release keyswitches](../reference_test/test_release_key_reference.py) |
| Sustain and releases | `release_key_response="sfizz_live"` selects physical releases. `logical_release_response="sfizz_note_off"` captures conditions at note-off for pedal-delayed release. The `sfizz_callback` logical release profile has separate tests for surviving attacks and pedal behavior. The qualified custom sostenuto configuration uses `sostenuto_response="sfizz_default"`. | [Physical and logical release](../reference_test/test_release_key_reference.py), [surviving attacks and pedals](../reference_test/test_logical_release_survivor_source.py) |
| Controller starts | `controller_trigger_response="sfizz_changes"` covers qualified MIDI controller changes, channel and keyed pressure, and mixed note/CC starts. The fixtures cover independent release, fixed delay, and direction and repeat rules for the supported sample traversal. | [Controller-trigger qualification](../reference_test/test_controller_trigger_source.py) |

## Known gaps

- Sample traversal is qualified on the stated fixtures and render schedules.
  Pinned sfizz's streaming preload cutoff, callback-boundary behavior, and
  terminal tails can produce documented waveform differences. The
  [reference findings](../reference_test/findings.md) describe the comparisons.
- Arbitrary combinations of loop direction, very large playback advances,
  modulated source windows, and sample delays have separate qualification
  limits. Mixed one-shot regions with delayed note-offs remain diagnosed.
- The candidate scope leaves out generated sources, effects and bus routing,
  beat-synchronized controls, and vendor extensions. The [SFZ plan](../plan/sfz.md)
  records experimental profiles and remaining limitations.
- An unknown opcode or an unsupported use of a known opcode can yield a
  partial instrument. Check `result.complete` and inspect
  `result.unimplemented` before using it. SFZ diagnostics retain the source
  file, line, column, and opcode where available, including expanded includes.
  Invalid syntax and malformed values can raise errors instead.

## Reproduce the candidate checks

The wheel is built from this checkout for review. The qualification uses
the revisions in [uv.lock](../uv.lock), including uFor
`7d485b2f6c435e6996510a93031fe57c2e9499ab`, enge
`12af5f6596c94929c521e5190762134983391936`, and the repository's pinned
sfizz sources at `f5c6e29f23b8057867c08e88f5f6ac6738baa30b`.
Use an environment prepared from that lockfile when installing the candidate.
The [reference setup guide](../reference_test/README.md) defines the renderer
and MIDI probe paths. Use a fresh reference output directory for each run.

```text
uv sync --frozen --group reference --no-editable
uv build --wheel --out-dir dist
uv pip install --reinstall --no-deps dist/safaz-0.3.0rc1-py3-none-any.whl
.venv/bin/pytest -q -n 0 test
.venv/bin/pytest -q -n 2 --dist loadfile --require-reference --sfizz-source SFIZZ_SOURCE --sfizz-build SFIZZ_BUILD --sfizz-render SFIZZ_EXECUTABLE --sfizz-pressure-probe MIDI_PROBE --sfizz-envelope-probe ENVELOPE_PROBE --reference-output RESULTS reference_test/test_controller_trigger_source.py reference_test/test_release_key_reference.py reference_test/test_logical_release_survivor_source.py reference_test/test_sustain_loop_release_source.py reference_test/test_direct_amplitude_pan_pressure.py reference_test/test_flex_pitch_pan_depth.py
```

The unit suite includes unknown and unsupported opcodes with source locations
from the main document and included files. Reference qualification uses the
installed wheel and runs at most two workers, with the unit and reference
suites run sequentially.

## Candidate results

On arm64 macOS 14.5 with Python 3.13.12, the installed wheel passed all
1,072 unit tests and all 157 selected pinned-sfizz reference tests. The
reference run took 65 seconds with two workers. Ruff, formatting, type
checking, pyupgrade, and the lockfile check passed. The candidate results
cover this local environment.

## Additional work beyond the prompt

None.
