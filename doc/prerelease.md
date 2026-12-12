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
