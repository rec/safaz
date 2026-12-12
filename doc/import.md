# Import a patch

Keep the samples in the locations named by the SFZ. Use UTF-8 for the
patch and match filename case exactly.

```python
from pathlib import Path
from safaz.reader import read
from ufor.codec import score_toml

result = read(Path('Piano.sfz'))
if result.complete and result.instrument is not None:
    Path('Piano.toml').write_text(score_toml(result.instrument), encoding='utf-8')
```

The instrument refers to the original audio. Keep the TOML file beside
the patch, or at the [library root](libraries.md) if you supplied one.
Choose a new filename to avoid overwriting an existing instrument.

If the patch uses quoted `#include` directives, enable them explicitly.

```python
result = read(Path('Piano.sfz'), resolve_includes=True)
```

Check [diagnostics](diagnostics.md) if the import is incomplete. For patches
that select layers by program or controller, [request a MIDI binding](midi.md).
