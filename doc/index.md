# safaz

Use safaz to convert SFZ patches to [uFor](https://github.com/rec/ufor)
instruments and back. To move a patch with its samples intact, package
the original files instead.

```python
from pathlib import Path
from safaz.reader import read

patch = read(Path('Piano.sfz'))
print(patch.complete)
```

Check for unsupported features before using the result.

- [Import a patch and save a uFor instrument](import.md)
- [Export an instrument to SFZ](export.md)
- [Find samples and package a library](libraries.md)
- [Keep MIDI controls and program changes](midi.md)
- [Resolve diagnostics and check opcode support](diagnostics.md)
