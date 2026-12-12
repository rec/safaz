# Resolve conversion diagnostics

A partial import can still contain an instrument. A partial export can still
contain SFZ text. Check which features would be lost before using either.

```python
from pathlib import Path
from safaz.reader import read

result = read(Path('Piano.sfz'))
for issue in result.unimplemented:
    print(issue.location, issue.value, issue.reason)
```

On import, go to the reported file, line and column. On export, follow the
path into the uFor instrument. Missing files and malformed values can raise
exceptions before you get a result.

| Problem | What to try |
| --- | --- |
| Missing samples or includes | Check the [library layout](libraries.md) and enable quoted includes. |
| Wrong layer sounds | Check [MIDI channels and program numbering](midi.md). |
| Filter or EQ omitted | If you want sfizz's response, select `filter_response='sfizz_rbj'` or `eq_response='sfizz_rbj'` on import. |
| Output is too loud | Check region `volume` and your player's startup gain. Static volume has no dB cap. |

## Check an opcode

```python
from safaz.registry import opcode_support

print(opcode_support('amp_velcurve_64')[0])
```

Use the [opcode catalog](https://github.com/rec/safaz/blob/main/conformance/sfz-support.md)
to check available options. A supported opcode can still have restrictions
on values or combinations. The patch diagnostics take precedence.
