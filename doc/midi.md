# Keep MIDI controls and program changes

Request a binding if the patch uses MIDI channels, controllers, pressure
or program changes. Set the instrument reference to the filename you
will use when [saving the instrument](import.md).

```python
from pathlib import Path
from safaz.model import SfzMidiBindingRequest
from safaz.reader import read
from ufor.interface import ScoreReference

binding = SfzMidiBindingRequest(
    instrument=ScoreReference(path='Piano.toml'),
    part='main',
    repeated_key_release='oldest',
)
result = read(Path('Piano.sfz'), midi_binding=binding)
```

With `oldest`, a note-off releases the earliest overlapping note on that
key. Choose `newest` to release the most recent one.

Keep the returned binding alongside the instrument for playback and
[export](export.md). After a complete import, save it with the same format.

```python
from ufor.codec import score_toml

if result.complete and result.binding is not None:
    Path('MIDI.toml').write_text(score_toml(result.binding), encoding='utf-8')
```

SFZ programs start at zero. If your keyboard displays programs 1 to 128,
select 2 for `loprog=1 hiprog=1`. All channels bound to the same part
share the latest program.
