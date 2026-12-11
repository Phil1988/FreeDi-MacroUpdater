# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Parse Klipper config files into macro section ranges.

Macro sections must end at the next section header of any kind, not only the next
`gcode_macro` header. Klipper config files often mix macro and non-macro sections, so
stopping only at the next macro would incorrectly absorb unrelated configuration.

Two section kinds are macros: `[gcode_macro NAME]` and `[delayed_gcode NAME]`. A
`delayed_gcode` that the parser did not know was never found locally, counted as "new" on
every scan and was appended to `macros.cfg` a second time on apply.

The comment lines at column 0 directly above a header (no blank line between) belong to that
macro: they are its description. Before, a section ran from its header to the next header, so
the comment above a macro belonged to the macro before it and moved with the wrong macro on
every update. A banner above the description (a line of ten or more `#`, title lines, a line
of ten or more `#`) and everything above it stay outside: the banner names the category of the
macros below it. A section ends before the next header and its comment block, without trailing
blank lines. A comment after the body that stands apart (blank line before the next header)
stays with the macro above it, as before.

The macro repository generator in FreeDi splits files with the same rule; both must stay equal,
otherwise every macro shows a false difference.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List

SECTION_HEADER_PATTERN = re.compile(r"^\[([^\]]+)\]\s*$")
GCODE_MACRO_PATTERN = re.compile(r"^(gcode_macro|delayed_gcode)\s+(.+)$", re.IGNORECASE)
BANNER_RULE_PATTERN = re.compile(r"^#{10,}\s*$")

GCODE_MACRO = "gcode_macro"
DELAYED_GCODE = "delayed_gcode"


@dataclass
class MacroSection:
    name: str
    start_line: int
    end_line: int
    text: str
    kind: str = GCODE_MACRO


def macro_key(kind: str, name: str) -> str:
    """Key of a macro in parse results, scan results and the saved state.

    A `gcode_macro` keeps its bare name, so existing state files and manifests stay valid.
    A `delayed_gcode` is keyed with its kind, because Klipper allows a `delayed_gcode` and a
    `gcode_macro` of the same name side by side.
    """

    if kind.lower() == DELAYED_GCODE:
        return f"{DELAYED_GCODE} {name}"
    return name


def _normalize_name(raw_name: str) -> str:
    return raw_name.strip()


def _is_top_level_comment(line: str) -> bool:
    return line.startswith("#")


def _comment_block_start(lines: List[str], header_line: int) -> int:
    """First line of the comment block directly above a header (the header without one)."""

    idx = header_line
    while idx > 0 and _is_top_level_comment(lines[idx - 1]):
        idx -= 1
    return idx


def _description_start(lines: List[str], header_line: int) -> int:
    """First line that belongs to the macro: its comment block below the last banner rule."""

    block_start = _comment_block_start(lines, header_line)
    start = block_start
    for idx in range(block_start, header_line):
        if BANNER_RULE_PATTERN.match(lines[idx]):
            start = idx + 1
    return start


def parse_macros_from_cfg(content: str) -> Dict[str, MacroSection]:
    """Return macro sections keyed by `macro_key` with their line boundaries preserved."""

    lines = content.splitlines(keepends=True)
    headers: List[tuple[int, str]] = []

    for idx, line in enumerate(lines):
        match = SECTION_HEADER_PATTERN.match(line.strip())
        if not match:
            continue
        headers.append((idx, match.group(1)))

    macros: Dict[str, MacroSection] = {}
    for header_idx, (header_line, header) in enumerate(headers):
        macro_match = GCODE_MACRO_PATTERN.match(header)
        if not macro_match:
            continue

        stop = len(lines)
        if header_idx + 1 < len(headers):
            stop = _comment_block_start(lines, headers[header_idx + 1][0])
        end_line = stop - 1
        while end_line > header_line and not lines[end_line].strip():
            end_line -= 1

        start_line = _description_start(lines, header_line)
        kind = macro_match.group(1).lower()
        name = _normalize_name(macro_match.group(2))
        macros[macro_key(kind, name)] = MacroSection(
            name=name,
            start_line=start_line,
            end_line=end_line,
            text="".join(lines[start_line : end_line + 1]),
            kind=kind,
        )

    return macros
