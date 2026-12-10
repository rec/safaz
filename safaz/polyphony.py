"""Validation shared by SFZ polyphony import and export."""

from typing import Literal

from ufor.samples.enums import TriggerKind
from ufor.samples.instrument import Slot

MAX_NOTE_VOICES = 256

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
    for trigger in {s.trigger for s in slots}:
        for key in range(128):
            for velocity in range(128):
                if (
                    sum(
                        s.trigger == trigger
                        and s.mapping.lowest_key <= key <= s.mapping.highest_key
                        and s.mapping.minimum_velocity
                        <= velocity / 127
                        <= s.mapping.maximum_velocity
                        for s in slots
                    )
                    > maximum
                ):
                    return True
    return False
