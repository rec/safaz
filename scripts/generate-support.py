"""Regenerate the SFZ support catalog from the installed safaz registry."""

from pathlib import Path

from safaz.registry import support_table


def generate() -> None:
    catalog = Path(__file__).resolve().parents[1] / 'conformance' / 'sfz-support.md'
    catalog.write_text(support_table())


if __name__ == '__main__':
    generate()
