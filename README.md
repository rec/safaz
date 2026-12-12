# safaz

safaz reads and writes SFZ instruments using [uFor](https://github.com/rec/ufor)
as the native instrument format. It reports unsupported features at the
source location on import and the native model path on export.

## Convert a library patch

Suppose `Library/Programs/Glass.sfz` uses `sample=../Samples/Glass.wav`.
Set the library root to the directory containing both folders. The exported
patch references `Samples/Glass.wav`, so save it **at the library root**.
For a standalone patch, use its own directory as the root.

```python
from pathlib import Path

from safaz.exporter import write
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read
from ufor.codec import score_toml
from ufor.interface import ScoreReference

root = Path('Library')
patch = root / 'Programs' / 'Glass.sfz'
result = read(
    patch,
    library_root=root,
    resolve_includes=True,
    midi_binding=SfzMidiBindingRequest(
        instrument=ScoreReference(path='instrument.toml'),
        part='main',
        repeated_key_release='oldest',
    ),
)
for issue in result.unimplemented:
    print(issue.location, issue.value, issue.reason)

if result.complete and result.instrument is not None:
    exported = write(
        result.instrument,
        midi_binding=result.binding,
        effect_routing=result.effect_routing,
        initial_cc7_gain_db=result.initial_cc7_gain_db,
        fast_note_pool_slots=result.fast_note_pool_slots,
    )
    for issue in exported.unimplemented:
        print(issue.location, issue.reason)
    if exported.complete:
        (root / 'instrument.toml').write_text(score_toml(result.instrument), encoding='utf-8')
        (root / 'Glass-export.sfz').write_text(exported.contents, encoding='utf-8')
```

Choose unused output names. The example writes both files only after both
conversions succeed. A partial result can still contain an instrument or
export text. Inspect each diagnostic before deciding whether a loss is
acceptable. Missing files and malformed values can raise exceptions.

Enable `resolve_includes` for quoted `#include` directives. Request a MIDI
binding for program changes, channel selection or controller input.
Keep the binding with the instrument for playback. Pass the returned
metadata back to export to preserve effect returns, startup gain and
note limits when those options were used.

## Copy a patch with its samples

To keep the original SFZ bytes and folder layout, use the same paths as above
and a new destination. Packaging stops if it cannot resolve an include.

```python
from safaz.reader import package

manifest = package(patch, Path('Glass-copy'), library_root=root, resolve_includes=True)
```

## Requirements and guides

Use Python 3.13 or newer on Linux, Windows or macOS. SoundFile wheels
include libsndfile. For source builds, see the
[installation instructions](https://python-soundfile.readthedocs.io/en/latest/#installation).
Save patches as UTF-8. Match sample filename case exactly for portability.

- [Resolve import diagnostics](doc/import-status.md)
- [Choose conversion options](doc/conversion.md)
- [Look up an opcode](doc/sfz-support.md)
- [Check prerelease coverage](doc/prerelease.md)
