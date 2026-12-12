"""Parse SFZ regions with inherited opcodes and source metadata."""

import json
import re
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import ValidationError
from ufor.assets import RelativeFileLocation

from .model import (
    InstrumentMetadata,
    ParsedEffect,
    ParsedOpcode,
    ParsedRegion,
    SfzLocation,
    SfzSource,
    SlotMetadata,
    SourceLine,
    UnimplementedFeature,
)
from .registry import (
    AMP_VELOCITY_CURVE,
    CONTINUOUS_CC,
    CONTROLLER_CONDITION,
    CONTROLLER_CROSSFADE,
    CONTROLLER_TRIGGER,
    EFFECT_SEND,
    EQUALIZER_BAND,
    FLEX_ENVELOPE,
    INITIAL_CONTROLLER,
    LOOP_POINT_CC,
    NUMBERED_LFO,
    OPCODE_ALIASES,
    PARSABLE_OPCODES,
    SAMPLE_WINDOW_CC,
    Support,
    diagnostic_reason,
    header_support,
    lfo_parameter_control,
)

PreprocessorResponse = Literal['line', 'sfizz_inline']


class _ExpansionBudget:
    def __init__(self) -> None:
        self.visits = MAX_INCLUDE_VISITS
        self.substitutions = MAX_SUBSTITUTIONS
        self.characters = MAX_EXPANSION_CHARACTERS

    def consume(self, count: int, location: str) -> None:
        self.characters -= count
        if self.characters < 0:
            raise ValueError(f'{location}: SFZ expansion character limit exceeded')


def parse(
    text: str,
    *,
    include_loader: Callable[[str], str] | None = None,
    source_name: str = '<instrument>',
    preprocessor_response: PreprocessorResponse = 'line',
) -> SfzSource:
    """Parse SFZ text; an optional caller-provided inventory resolves includes."""
    if preprocessor_response not in ('line', 'sfizz_inline'):
        raise ValueError(f'Unknown SFZ preprocessor response: {preprocessor_response}')
    inline = preprocessor_response == 'sfizz_inline'
    budget = _ExpansionBudget()
    source_lines: list[SourceLine] = []
    if include_loader is not None:
        text, source_lines = _expand_includes(
            text, source_name, include_loader, inline, budget
        )
    else:
        text = COMMENTS.sub(_blank_comment, text)
    regions, control_opcodes, curves, effects, issues = _parse(text, inline, budget)
    metadata, slots, metadata_issues = _metadata(text, regions)
    if not regions and not issues:
        raise ValueError('SFZ file contains no regions')
    return SfzSource(
        regions=regions,
        control_opcodes=control_opcodes,
        curves=curves,
        effects=effects,
        instrument_metadata=metadata or {},
        slot_metadata=slots,
        unimplemented=[
            _locate_feature(i, source_lines) for i in [*issues, *metadata_issues]
        ],
        source_lines=source_lines,
    )


def sample_paths(
    source: SfzSource, *, sample_base: PurePosixPath | None = None
) -> list[str]:
    """Return unique portable file references for the caller to inspect and seal."""
    result: dict[str, None] = {}
    for index, region in enumerate(source.regions, 1):
        samples = [o.value for o in region.opcodes if o.opcode == 'sample']
        if not samples:
            raise ValueError(f'Region {index}: sample is required')
        if samples[-1].startswith('*'):
            continue
        path = sample_reference(region, samples[-1], sample_base=sample_base)
        result[path] = None
    return list(result)


def sample_reference(
    region: ParsedRegion, sample: str, *, sample_base: PurePosixPath | None
) -> str:
    """Form the portable asset path from an authored default path and sample."""
    directory = PurePosixPath(region.default_path.replace('\\', '/'))
    filename = PurePosixPath(sample.replace('\\', '/'))
    path = directory / filename
    if sample_base is not None:
        if any(
            p.is_absolute() or PureWindowsPath(p).drive for p in (directory, filename)
        ):
            raise ValueError(f'SFZ sample path must be relative: {path}')
        parts: list[str] = []
        for part in (sample_base / path).parts:
            if part == '..':
                if not parts:
                    raise ValueError(f'SFZ sample escapes the library root: {path}')
                parts.pop()
            else:
                parts.append(part)
        path = PurePosixPath(*parts)
    return RelativeFileLocation(path=str(path)).path


def _metadata(
    text: str,
    regions: list[ParsedRegion],
) -> tuple[
    dict[str, object] | None, dict[int, dict[str, object]], list[UnimplementedFeature]
]:
    instrument: dict[str, object] | None = None
    slots: dict[int, dict[str, object]] = {}
    issues: list[UnimplementedFeature] = []
    pending: tuple[dict[str, object], int] | None = None
    first_region: dict[int, int] = {}
    for index, region in enumerate(regions, 1):
        first_region.setdefault(region.line, index)
    for line_number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        match = RECS_METADATA.fullmatch(stripped)
        if stripped.startswith(('// recs:instrument', '// recs:slot')) and not match:
            raise ValueError(f'Malformed recs metadata on line {line_number}')
        if match:
            kind, value = match.groups()
            try:
                data = json.loads(value)
            except json.JSONDecodeError as e:
                raise ValueError(
                    f'Malformed recs {kind} metadata on line {line_number}: {e}'
                ) from None
            if kind == 'instrument':
                if not isinstance(data, dict):
                    raise ValueError('Recs instrument metadata must be a JSON object')
                if data.get('version') != 2:
                    issues.append(
                        UnimplementedFeature(
                            location=SfzLocation(
                                header='recs',
                                opcode='instrument',
                                line=line_number,
                                column=line.index('//') + 1,
                            ),
                            value=str(data.get('version')),
                            reason='Recs SFZ metadata version is not implemented',
                        )
                    )
                    continue
                try:
                    parsed = InstrumentMetadata.model_validate(data)
                except ValidationError as e:
                    raise ValueError(
                        f'Malformed recs instrument metadata: {e}'
                    ) from None
                instrument = parsed.model_dump(exclude={'version'})
            else:
                if pending is not None:
                    raise ValueError(
                        f'Duplicate slot data on lines {pending[1]} and {line_number}'
                    )
                if not isinstance(data, dict):
                    raise ValueError('Recs slot metadata must be a JSON object')
                try:
                    pending = (
                        SlotMetadata.model_validate(data).model_dump(),
                        line_number,
                    )
                except ValidationError as e:
                    raise ValueError(f'Malformed recs slot metadata: {e}') from None
            continue
        if not stripped or stripped.startswith('//'):
            continue
        if pending is not None and line_number in first_region:
            slots[first_region[line_number]] = pending[0]
            pending = None
        elif pending is not None:
            raise ValueError(
                f'Recs slot metadata on line {pending[1]} must precede a region'
            )
    if pending is not None:
        raise ValueError(f'Recs slot metadata on line {pending[1]} has no region')
    return instrument, slots, issues


def _sfz_issue_position(feature: UnimplementedFeature) -> tuple[int, int]:
    assert isinstance(feature.location, SfzLocation)
    return (
        feature.location.expanded_line or feature.location.line,
        feature.location.column,
    )


def _locate_feature(
    feature: UnimplementedFeature, source_lines: list[SourceLine]
) -> UnimplementedFeature:
    location = feature.location
    if (
        not source_lines
        or not isinstance(location, SfzLocation)
        or location.file is not None
    ):
        return feature
    origin = source_lines[location.line - 1]
    return feature.model_copy(
        update={
            'location': location.model_copy(
                update={
                    'file': origin.file,
                    'line': origin.line,
                    'expanded_line': location.line,
                }
            )
        }
    )


def _parse(
    text: str,
    inline: bool,
    budget: _ExpansionBudget,
) -> tuple[
    list[ParsedRegion],
    list[ParsedOpcode],
    list[list[ParsedOpcode]],
    list[ParsedEffect],
    list[UnimplementedFeature],
]:
    unimplemented: list[UnimplementedFeature] = []
    text = LINE_COMMENT.sub('', text)
    text, definitions = _remove_preprocessors(text, unimplemented, inline)

    tokens = INLINE_TOKEN if inline else TOKEN
    matches = list(tokens.finditer(text))
    if not matches and text.strip():
        raise ValueError('SFZ file contains no headers or opcodes')

    current: str | None = None
    current_line = 0
    default_path = ''
    global_opcodes: list[ParsedOpcode] = []
    master_opcodes: list[ParsedOpcode] = []
    group_opcodes: list[ParsedOpcode] = []
    region_opcodes: list[ParsedOpcode] = []
    regions: list[ParsedRegion] = []
    control_opcodes: list[ParsedOpcode] = []
    curves: list[list[ParsedOpcode]] = []
    effects: list[ParsedEffect] = []
    variables: dict[str, str] = {}
    next_definition = 0

    def finish_region() -> None:
        if current == 'region':
            opcodes = [
                *global_opcodes,
                *master_opcodes,
                *group_opcodes,
                *region_opcodes,
            ]
            regions.append(
                ParsedRegion(
                    default_path=default_path,
                    opcodes=[o for o in opcodes if not EFFECT_SEND.fullmatch(o.opcode)],
                    line=current_line,
                    effect_sends=[
                        o for o in opcodes if EFFECT_SEND.fullmatch(o.opcode)
                    ],
                )
            )

    line = 1
    previous = 0
    for i, match in enumerate(matches):
        line += text[previous : match.start()].count('\n')
        previous = match.start()
        column = match.start() - text.rfind('\n', 0, match.start())
        while next_definition < len(definitions) and definitions[next_definition][
            :2
        ] <= (line, column):
            _, _, name, value = definitions[next_definition]
            variables[name] = value
            next_definition += 1
        if i == 0 and text[: match.start()].strip():
            raise ValueError('Unexpected text before first SFZ header')
        header, opcode = match.groups()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        if header is not None:
            if text[match.end() : end].strip():
                raise ValueError(f'Unexpected text after <{header}>')
            finish_region()
            current = header.lower()
            current_line = line
            if current == 'curve':
                curves.append([])
            elif current == 'effect':
                effects.append(ParsedEffect(line=line, column=column, opcodes=[]))
            if header_support(current) != Support.supported:
                unimplemented.append(
                    UnimplementedFeature(
                        location=SfzLocation(
                            header=current,
                            opcode=None,
                            line=line,
                            column=column,
                        ),
                        value=None,
                        reason=diagnostic_reason(current, header=True),
                    )
                )
                continue
            if current == 'global':
                global_opcodes = []
                master_opcodes = []
                group_opcodes = []
            elif current == 'master':
                master_opcodes = []
                group_opcodes = []
            elif current == 'group':
                group_opcodes = []
            elif current == 'region':
                region_opcodes = []
            continue

        if current is None:
            raise ValueError(f'SFZ opcode outside a header: {opcode}')
        value = _expand_variables(
            text[match.end() : end].strip(), variables, line, inline, budget
        )
        name = (
            _expand_variables(opcode, variables, line, inline, budget)
            if inline
            else opcode
        ).lower()
        if inline and IDENTIFIER.fullmatch(name) is None:
            raise ValueError(f'Invalid SFZ opcode name {name!r} on line {line}')
        item = ParsedOpcode(
            header=current,
            opcode=name,
            value=value,
            line=line,
            column=column,
        )
        if header_support(current) != Support.supported:
            if current == 'curve':
                curves[-1].append(item)
            elif current == 'effect':
                effects[-1].opcodes.append(item)
            _add_unimplemented(
                unimplemented,
                item,
                diagnostic_reason(name),
            )
            continue
        if not value and not (current == 'control' and name == 'default_path'):
            raise ValueError(f'SFZ opcode has no value: {opcode}')
        canonical = OPCODE_ALIASES.get(name, name)
        supported = (
            canonical in PARSABLE_OPCODES
            or AMP_VELOCITY_CURVE.fullmatch(canonical)
            or CONTROLLER_CONDITION.fullmatch(canonical)
            or CONTROLLER_TRIGGER.fullmatch(canonical)
            or CONTROLLER_CROSSFADE.fullmatch(canonical)
            or NUMBERED_LFO.fullmatch(canonical)
            or lfo_parameter_control(canonical) is not None
            or FLEX_ENVELOPE.fullmatch(canonical)
            or CONTINUOUS_CC.fullmatch(canonical)
            or SAMPLE_WINDOW_CC.fullmatch(canonical)
            or LOOP_POINT_CC.fullmatch(canonical)
            or (
                EQUALIZER_BAND.fullmatch(canonical) and not canonical.startswith('eqN_')
            )
        )
        if current == 'control':
            if INITIAL_CONTROLLER.fullmatch(name):
                control_opcodes.append(item)
            elif name == 'default_path':
                default_path = value
            else:
                _add_unimplemented(unimplemented, item, diagnostic_reason(name))
        elif INITIAL_CONTROLLER.fullmatch(name):
            _add_unimplemented(unimplemented, item, 'SFZ set_ccN requires <control>')
        elif not supported and not EFFECT_SEND.fullmatch(canonical):
            _add_unimplemented(unimplemented, item, diagnostic_reason(name))
        else:
            if not supported:
                _add_unimplemented(unimplemented, item, diagnostic_reason(name))
            if current == 'global':
                global_opcodes.append(item)
            elif current == 'master':
                master_opcodes.append(item)
            elif current == 'group':
                group_opcodes.append(item)
            else:
                region_opcodes.append(item)

    finish_region()
    return regions, control_opcodes, curves, effects, unimplemented


def _add_unimplemented(
    features: list[UnimplementedFeature], item: ParsedOpcode, reason: str
) -> None:
    features.append(
        UnimplementedFeature(
            location=SfzLocation(
                header=item.header,
                opcode=item.opcode,
                line=item.line,
                column=item.column,
            ),
            value=item.value,
            reason=reason,
        )
    )


def _blank_comment(match: re.Match[str]) -> str:
    if match.group().startswith('//'):
        return match.group()
    return ''.join('\n' if c == '\n' else ' ' for c in match.group())


def _expand_includes(
    text: str,
    source_name: str,
    loader: Callable[[str], str],
    inline: bool,
    budget: _ExpansionBudget,
) -> tuple[str, list[SourceLine]]:
    output: list[str] = []
    locations: list[SourceLine] = []
    variables: dict[str, str] = {}

    def include(match: re.Match[str], chain: tuple[str, ...], line: int) -> None:
        name = chain[-1]
        try:
            reference = _expand_variables(
                match.group(1), variables, line, inline, budget
            )
        except ValueError as error:
            raise ValueError(f'{name}:{line}: {error}') from error
        path = str(PurePosixPath(reference.replace('\\', '/')))
        try:
            RelativeFileLocation(path=path)
        except ValueError as error:
            raise ValueError(
                f'{name}:{line}: invalid SFZ include path {reference!r}'
            ) from error
        if path in chain:
            ancestry = ' -> '.join((*chain, path))
            raise ValueError(f'{name}:{line}: SFZ include cycle: {ancestry}')
        if len(chain) >= 32:
            raise ValueError(f'{name}:{line}: SFZ include depth exceeds 32')
        budget.visits -= 1
        if budget.visits < 0:
            raise ValueError(f'{name}:{line}: SFZ include visit limit exceeded')
        try:
            child = loader(path)
        except (KeyError, OSError) as error:
            raise ValueError(
                f'{name}:{line}: cannot read SFZ include {path!r}'
            ) from error
        except ValueError as error:
            raise ValueError(f'{name}:{line}: {error}') from error
        budget.consume(len(child), f'{name}:{line}')
        expand(child, (*chain, path))

    def expand(contents: str, chain: tuple[str, ...]) -> None:
        name = chain[-1]
        lines = contents.splitlines()
        if not lines:
            return
        without_blocks = COMMENTS.sub(_blank_comment, '\n'.join(lines))
        lines = without_blocks.split('\n')
        directives = LINE_COMMENT.sub('', without_blocks).split('\n')
        for line, (authored, visible) in enumerate(
            zip(lines, directives, strict=True), 1
        ):
            if inline:
                start = 0
                for prefix, match in _inline_directives(visible, f'{name}:{line}'):
                    if prefix.group(1) == 'define':
                        if match is not None:
                            variables[match.group(1)] = match.group(2)
                        continue
                    if match is None:
                        raise ValueError(
                            f'{name}:{line}: expected a quoted SFZ include path'
                        )
                    if visible[start : prefix.start()].strip():
                        budget.consume(start, f'{name}:{line}')
                        output.append(
                            ' ' * start + authored[start : prefix.start()] + '\n'
                        )
                        locations.append(SourceLine(file=name, line=line))
                    include(match, chain, line)
                    start = match.end()
                if start == 0 or visible[start:].strip():
                    budget.consume(start, f'{name}:{line}')
                    output.append(' ' * start + authored[start:] + '\n')
                    locations.append(SourceLine(file=name, line=line))
                continue
            directive = visible.strip()
            if define := DEFINE_LINE.fullmatch(directive):
                variables[define.group(1)] = define.group(2)
            if INCLUDE_DIRECTIVE.match(directive):
                match = INCLUDE_LINE.fullmatch(directive)
                if match is None:
                    raise ValueError(
                        f'{name}:{line}: expected a quoted SFZ include path'
                    )
                include(match, chain, line)
            else:
                output.append(authored + '\n')
                locations.append(SourceLine(file=name, line=line))

    expand(text, (source_name,))
    return ''.join(output), locations


def _remove_preprocessors(
    text: str, unimplemented: list[UnimplementedFeature], inline: bool
) -> tuple[str, list[tuple[int, int, str, str]]]:
    result: list[str] = []
    definitions: list[tuple[int, int, str, str]] = []
    for line, content in enumerate(text.splitlines(keepends=True), 1):
        if inline and (directives := list(_inline_directives(content, f'line {line}'))):
            chars = list(content)
            for prefix, match in directives:
                start = prefix.start()
                end = match.end() if match is not None else len(content.rstrip('\n'))
                chars[start:end] = ' ' * (end - start)
                if prefix.group(1) == 'define':
                    if match is None:
                        raise ValueError(f'Malformed SFZ #define on line {line}')
                    definitions.append(
                        (line, start + 1, match.group(1), match.group(2))
                    )
                else:
                    unimplemented.append(
                        UnimplementedFeature(
                            location=SfzLocation(
                                header='preprocessor',
                                opcode='#include',
                                line=line,
                                column=start + 1,
                            ),
                            value=content[prefix.end() : end].strip() or None,
                            reason=UNRESOLVED_INCLUDE_REASON,
                        )
                    )
            result.append(''.join(chars))
            continue
        stripped = content.lstrip()
        if not stripped.startswith('#'):
            result.append(content)
            continue
        body = stripped[1:].strip()
        parts = body.split(maxsplit=1)
        directive = parts[0] if parts else ''
        value = parts[1] if len(parts) == 2 else ''
        opcode = f'#{directive}' if directive else '#'
        if directive == 'define':
            match = DEFINE.fullmatch(value.strip())
            if match is None:
                raise ValueError(f'Malformed SFZ #define on line {line}')
            definitions.append((line, 1, match.group(1), match.group(2)))
            result.append('\n' if content.endswith('\n') else '')
            continue
        if directive == 'include':
            reason = UNRESOLVED_INCLUDE_REASON
        else:
            reason = 'SFZ preprocessing directive is not implemented'
        unimplemented.append(
            UnimplementedFeature(
                location=SfzLocation(
                    header='preprocessor',
                    opcode=opcode,
                    line=line,
                    column=len(content) - len(stripped) + 1,
                ),
                value=value or None,
                reason=reason,
            )
        )
        result.append('\n' if content.endswith('\n') else '')
    return ''.join(result), definitions


def _inline_directives(
    text: str, location: str
) -> Iterator[tuple[re.Match[str], re.Match[str] | None]]:
    first = len(text) - len(text.lstrip(' \t'))
    if text[first : first + 1] == '#':
        prefix = LEADING_INLINE_DIRECTIVE.match(text, first)
    elif INLINE_TOKEN.match(text, first) is not None:
        prefix = DELIMITED_INLINE_DIRECTIVE.search(text)
    else:
        return
    while prefix is not None:
        pattern = DEFINE_WORD if prefix.group(1) == 'define' else INCLUDE_LINE
        match = pattern.match(text, prefix.start())
        if match is None:
            yield prefix, None
            return
        end = match.end()
        _check_directive_suffix(text[end:], location)
        yield prefix, match
        prefix = INLINE_DIRECTIVE.match(text, end) or DELIMITED_INLINE_DIRECTIVE.search(
            text, end
        )


def _check_directive_suffix(text: str, location: str) -> None:
    suffix = text.lstrip()
    if (
        suffix
        and INLINE_TOKEN.match(suffix) is None
        and INLINE_DIRECTIVE.match(suffix) is None
    ):
        raise ValueError(
            f'{location}: expected an SFZ header or opcode or another directive'
        )


def _expand_variables(
    value: str,
    variables: dict[str, str],
    line: int,
    inline: bool,
    budget: _ExpansionBudget,
) -> str:
    pattern = INLINE_VARIABLE if inline else VARIABLE

    def expand(text: str, pending: tuple[str, ...]) -> str:
        def replace(match: re.Match[str]) -> str:
            raw = match.group()
            name = raw
            if inline:
                for end in range(2, len(raw) + 1):
                    if raw[:end] in variables:
                        name = raw[:end]
                        break
            if name not in variables:
                raise ValueError(f'Undefined SFZ variable {name} on line {line}')
            if name in pending:
                raise ValueError(f'Recursive SFZ variable {name} on line {line}')
            if len(pending) >= 64:
                raise ValueError(f'SFZ variable depth exceeds 64 on line {line}')
            budget.substitutions -= 1
            if budget.substitutions < 0:
                raise ValueError(f'SFZ substitution limit exceeded on line {line}')
            budget.consume(len(variables[name]) + len(raw) - len(name), f'line {line}')
            return expand(variables[name] + raw[len(name) :], (*pending, name))

        return pattern.sub(replace, text)

    return expand(value, ())


MAX_INCLUDE_VISITS = 16_384
MAX_SUBSTITUTIONS = 1_000_000
MAX_EXPANSION_CHARACTERS = 64 * 1024 * 1024
NOTES = {'c': 0, 'd': 2, 'e': 4, 'f': 5, 'g': 7, 'a': 9, 'b': 11}
NOTE = re.compile(r'([A-Ga-g])([#b]?)(-?\d+)')
TOKEN = re.compile(r'<([A-Za-z_][A-Za-z0-9_]*)>|([A-Za-z_][A-Za-z0-9_]*)=')
INLINE_TOKEN = re.compile(r'<([A-Za-z_][A-Za-z0-9_]*)>|([A-Za-z_][A-Za-z0-9_$]*)=')
IDENTIFIER = re.compile(r'[A-Za-z0-9_]+')
COMMENTS = re.compile(r'//[^\n]*|/\*.*?\*/', re.DOTALL)
LINE_COMMENT = re.compile(r'//.*$', re.MULTILINE)
DEFINE = re.compile(r'(\$[A-Za-z_][A-Za-z0-9_]*)\s+(.+)')
DEFINE_LINE = re.compile(r'#\s*define\s+' + DEFINE.pattern)
DEFINE_WORD = re.compile(r'#\s*define[ \t]+(\$[A-Za-z0-9_]+)[ \t]+(\S+)')
INCLUDE_DIRECTIVE = re.compile(r'#\s*include(?:\s|$)')
INCLUDE_LINE = re.compile(r'#\s*include\s+"([^"]+)"')
UNRESOLVED_INCLUDE_REASON = (
    'SFZ #include requires an include loader or resolve_includes=True'
)
INLINE_NAME = r'(define|include)(?![A-Za-z_0-9])'
INLINE_DIRECTIVE = re.compile('#' + INLINE_NAME)
DELIMITED_INLINE_DIRECTIVE = re.compile(r'(?<![^ \t])#' + INLINE_NAME)
LEADING_INLINE_DIRECTIVE = re.compile(r'#\s*' + INLINE_NAME)
VARIABLE = re.compile(r'\$[A-Za-z_][A-Za-z0-9_]*')
INLINE_VARIABLE = re.compile(r'\$[A-Za-z0-9_]+')
RECS_METADATA = re.compile(r'//\s*recs:(instrument|slot)\s+(\{.*\})')
