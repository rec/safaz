# Find samples and package a library

Suppose `Library/Programs/Piano.sfz` uses `sample=../Samples/C4.wav`.
Choose the folder containing both `Programs` and `Samples` as the root.

```python
from pathlib import Path
from safaz.reader import read

root = Path('Library')
patch = root / 'Programs' / 'Piano.sfz'
result = read(patch, library_root=root)
```

Sample paths start at the main patch directory and must stay inside the
library. Save an exported patch in `Library/` because it will refer to
`Samples/C4.wav`.

Quoted includes always start at the main patch directory, even when nested.
They cannot use `..` to reach a sibling directory. Pass
`resolve_includes=True` to load them.

## Copy the library

Use the paths above and choose a destination that does not exist.

```python
from safaz.reader import package

package(patch, Path('Piano-copy'), library_root=root, resolve_includes=True)
```

Open `Piano-copy/Programs/Piano.sfz` to use the copy. Packaging keeps
the original patch, included files and referenced samples together.
It stops if a required file cannot be resolved.
