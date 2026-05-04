# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Parse Klipper config files into macro section ranges.

Macro sections must end at the next section header of any kind, not only the next
`gcode_macro` header. Klipper config files often mix macro and non-macro sections, so
stopping only at the next macro would incorrectly absorb unrelated configuration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List

SECTION_HEADER_PATTERN = re.compile(r"^\[([^\]]+)\]\s*$")
GCODE_MACRO_PATTERN = re.compile(r"^gcode_macro\s+(.+)$", re.IGNORECASE)


@dataclass
class MacroSection:
    name: str
    start_line: int
    end_line: int
    text: str


def _normalize_name(raw_name: str) -> str:
    return raw_name.strip()


def parse_macros_from_cfg(content: str) -> Dict[str, MacroSection]:
    """Return macro sections keyed by macro name with their line boundaries preserved."""

    lines = content.splitlines(keepends=True)
    sections: List[tuple[str, int, int]] = []
    headers: List[tuple[int, str]] = []

    for idx, line in enumerate(lines):
        match = SECTION_HEADER_PATTERN.match(line.strip())
        if not match:
            continue
        headers.append((idx, match.group(1)))

    for header_idx, (start_line, header) in enumerate(headers):
        macro_match = GCODE_MACRO_PATTERN.match(header)
        if not macro_match:
            continue

        next_header_line = len(lines)
        if header_idx + 1 < len(headers):
            next_header_line = headers[header_idx + 1][0]

        sections.append(
            (
                _normalize_name(macro_match.group(1)),
                start_line,
                next_header_line - 1,
            )
        )

    macros: Dict[str, MacroSection] = {}
    for name, start_line, end_line in sections:
        text = "".join(lines[start_line : end_line + 1])
        macros[name] = MacroSection(
            name=name,
            start_line=start_line,
            end_line=end_line,
            text=text,
        )

    return macros
