"""SFZ data types and channel mapping shared by import and export."""

from typing import Annotated, Literal

from pydantic import Field
from reccy.checks import Outcome, Report, Result
from ufor import base
from ufor.interface import ScoreReference
from ufor.performance_binding import PerformanceBindingScore
from ufor.samples import processing
from ufor.samples.instrument import SampleInstrumentScore
from ufor.samples.metadata import EmbeddedLoop

from .spatial import canonical_pan_routes


class MultipleLoops(EmbeddedLoop):
    """First RIFF loop and the number of records in its validated table."""

    count: int


class SfzLocation(base.Model):
    kind: Literal['sfz'] = 'sfz'
    header: str
    opcode: str | None
    line: int
    column: int
    file: str | None = Field(default=None, exclude_if=lambda value: value is None)
    expanded_line: int | None = Field(default=None, exclude=True)


class InstrumentLocation(base.Model):
    kind: Literal['instrument'] = 'instrument'
    path: str


class UnimplementedFeature(base.Model):
    location: Annotated[SfzLocation | InstrumentLocation, Field(discriminator='kind')]
    value: str | None
    reason: str


class SfzEffectRouting(base.Model):
    """The two SFZ returns that sum into one portable bus return."""

    bus: base.Identifier
    main: base.UnitInterval
    mix: base.UnitInterval


class SfzCompileResult(base.Model):
    instrument: SampleInstrumentScore | None
    binding: PerformanceBindingScore | None = None
    effect_routing: list[SfzEffectRouting] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    initial_cc7_gain_db: float = Field(default=0, exclude_if=lambda v: not v)
    fast_note_pool_slots: list[str] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    unimplemented: list[UnimplementedFeature] = Field(default_factory=list)

    def readiness(self) -> Report:
        """A usable partial import may still lose features."""
        return Report(
            required=['instrument'],
            results=[
                Result(
                    key='instrument',
                    outcome=Outcome.passed
                    if self.instrument is not None
                    else Outcome.failed,
                    detail='Instrument available'
                    if self.instrument is not None
                    else 'No instrument produced',
                ),
                _coverage(self.unimplemented),
            ],
        )

    @property
    def complete(self) -> bool:
        return _coverage(self.unimplemented).outcome == Outcome.passed


class SfzExportResult(base.Model):
    contents: str
    unimplemented: list[UnimplementedFeature] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        return _coverage(self.unimplemented).outcome == Outcome.passed


def _coverage(features: list[UnimplementedFeature]) -> Result:
    return Result(
        key='coverage',
        outcome=Outcome.failed if features else Outcome.passed,
        detail=f'{len(features)} unsupported features',
    )


class ParsedOpcode(base.Model):
    header: str
    opcode: str
    value: str
    line: int
    column: int


class ParsedRegion(base.Model):
    default_path: str
    opcodes: list[ParsedOpcode]
    line: int
    effect_sends: list[ParsedOpcode] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )


class ParsedEffect(base.Model):
    line: int
    column: int
    opcodes: list[ParsedOpcode]


class Opcode(base.Model):
    name: str
    value: str


class InstrumentMetadata(base.Model):
    version: Literal[2]
    title: str
    description: str | None
    tags: list[str]


class SlotMetadata(base.Model):
    name: str
    title: str | None
    description: str | None
    tags: list[str]


class SourceLine(base.Model):
    file: str
    line: int


class SfzSource(base.Model):
    regions: list[ParsedRegion]
    control_opcodes: list[ParsedOpcode]
    instrument_metadata: dict[str, object]
    slot_metadata: dict[int, dict[str, object]]
    unimplemented: list[UnimplementedFeature]
    curves: list[list[ParsedOpcode]] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    effects: list[ParsedEffect] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    source_lines: list[SourceLine] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )


class SfzMidiBindingRequest(base.Model):
    instrument: ScoreReference
    part: base.Identifier
    repeated_key_release: Literal['oldest', 'newest']


def channel_names(channels: int) -> list[str]:
    return (
        ['mono']
        if channels == 1
        else ['left', 'right']
        if channels == 2
        else [f'channel-{i}' for i in range(1, channels + 1)]
    )


def _channel_routes(channels: int, outputs: list[str]) -> list[processing.ChannelRoute]:
    inputs = channel_names(channels)
    if inputs == outputs:
        return [processing.ChannelRoute(input=c, output=c, gain=1) for c in inputs]
    if inputs == ['mono'] and outputs == ['left', 'right']:
        return canonical_pan_routes(outputs, stereo=False)
    raise ValueError('SFZ import requires matching channels or mono-to-stereo output')
