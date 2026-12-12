# Export to SFZ

Choose a new filename beside the original patch. If you imported with
`library_root`, save the SFZ at that root so it can find the samples.

```python
from pathlib import Path
from safaz.exporter import write
from safaz.reader import read

result = read(Path('Piano.sfz'))
if result.complete and result.instrument is not None:
    export = write(result.instrument)
    if export.complete:
        Path('Copy.sfz').write_text(export.contents, encoding='utf-8')
```

Export produces a single patch. It flattens includes and leaves audio files
in place. To keep the original layout, [package the files](libraries.md).

## Preserve import options

For a patch with MIDI controls, effects, a startup gain adjustment or note
limits, use this call in place of the simple `write` above.

```python
export = write(
    result.instrument,
    midi_binding=result.binding,
    effect_routing=result.effect_routing,
    initial_cc7_gain_db=result.initial_cc7_gain_db,
    fast_note_pool_slots=result.fast_note_pool_slots,
)
```

Use the same playback options on both conversions where available. For
example, pass `sample_count_response='sfizz_repeat'` to both calls to
preserve sfizz repeat timing. Check [export diagnostics](diagnostics.md)
before saving.
