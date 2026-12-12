# Resolve conversion diagnostics

Start with the [file conversion example](../README.md#convert-a-library-patch).
Check `complete` separately on import and export. A partial result may omit
a filter, skip a region or change which notes sound.

| Symptom | What to check |
| --- | --- |
| Missing samples | Match the filename case. If the patch uses sibling sample folders, pass their common parent as `library_root`. |
| Unresolved include | Enable [local includes](conversion.md#local-sfz-includes) and check the path from the main patch directory. |
| Unsupported opcode | Find the opcode and value at the reported file, line and column. The [catalog](sfz-support.md) distinguishes unsupported uses from features that need an option. |
| Wrong layer plays | Check the [MIDI binding](conversion.md#performance-bindings), including program numbering, allowed channels and initial controller values. |
| Filter missing | For supported filters, select [the static filter response](conversion.md#static-filter-responses) on import and export. |
| Level differs | Check [gain and pan](conversion.md#gain-and-pan) before applying normalization. |
| Export incomplete | Follow the reported path into the native instrument and confirm the same conversion options and MIDI binding were supplied. Keep the original until the differences are acceptable. |

For a sample alone, `safaz.assets.read_audio_metadata(path)` returns its
decoded layout, content identity and available loop information. For existing
in-memory assets, follow the [in-memory workflow](conversion.md#convert-in-memory).
