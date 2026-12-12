"""Validation shared by SFZ polyphony import and export."""

from bisect import bisect_left, bisect_right
from itertools import accumulate
from typing import Literal

from ufor.samples.enums import TriggerKind
from ufor.samples.instrument import Slot

MAX_NOTE_VOICES = 256
_VELOCITIES = tuple(i / 127 for i in range(128))

PolyphonyOverflow = Literal['diagnose', 'oldest_immediate', 'oldest_release']


def is_release_pool(slots: list[Slot]) -> bool:
    """Check that the pool has a single release trigger kind and no chokes."""
    return (
        bool(slots)
        and slots[0].trigger in (TriggerKind.release, TriggerKind.logical_release)
        and all(
            s.trigger == slots[0].trigger and not s.chokes and s.choke_group is None
            for s in slots
        )
    )


def oversized_batch(slots: list[Slot], maximum: int) -> bool:
    if len(slots) <= maximum:
        return False
    groups: dict[TriggerKind, list[Slot]] = {}
    for slot in slots:
        groups.setdefault(slot.trigger, []).append(slot)
    for group in groups.values():
        if len(group) <= maximum:
            continue
        # Sweep key boundaries. Each active layer adds one inclusive MIDI
        # velocity interval, represented by changes at its start and stop.
        changes: dict[int, list[tuple[int, int, int]]] = {}
        for slot in group:
            mapping = slot.mapping
            start = bisect_left(_VELOCITIES, mapping.minimum_velocity)
            stop = bisect_right(_VELOCITIES, mapping.maximum_velocity)
            changes.setdefault(mapping.lowest_key, []).append((start, stop, 1))
            changes.setdefault(mapping.highest_key + 1, []).append((start, stop, -1))
        counts = [0] * 129
        for key in sorted(changes):
            for start, stop, delta in changes[key]:
                counts[start] += delta
                counts[stop] -= delta
            if max(accumulate(counts)) > maximum:
                return True
    return False
