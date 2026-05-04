# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

PRINTER_MODEL_PATTERN = re.compile(r"^\s*printer_model\s*:\s*([^#\n\r]+)")


@dataclass(frozen=True)
class RuntimePaths:
    freedi_cfg: Path
    macros_cfg: Path
    backup_dir: Path
    temp_dir: Path


def default_runtime_paths() -> RuntimePaths:
    base = Path.home() / "printer_data" / "config"
    runtime_base = Path.home() / ".cache" / "freedi-macro-updater"
    return RuntimePaths(
        freedi_cfg=base / "freedi.cfg",
        macros_cfg=base / "macros.cfg",
        backup_dir=runtime_base / "backups",
        temp_dir=runtime_base / "tmp",
    )


def extract_printer_model(freedi_cfg_content: str) -> str:
    for line in freedi_cfg_content.splitlines():
        match = PRINTER_MODEL_PATTERN.match(line)
        if match:
            model = match.group(1).strip()
            if model:
                return model
    raise ValueError("printer_model was not found in freedi.cfg")


def read_printer_model(freedi_cfg_path: Path) -> str:
    content = freedi_cfg_path.read_text(encoding="utf-8")
    return extract_printer_model(content)
