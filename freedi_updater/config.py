# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

PRINTER_MODEL_PATTERN = re.compile(r"^\s*printer_model\s*:\s*([^#\n\r]+)")
MAKRO_UPDATES_REPO_PATTERN = re.compile(r"^\s*makro_updates_repo\s*:\s*([^#\n\r]+)")
DEFAULT_MAKRO_UPDATES_REPO = "https://github.com/Shadowrom2020/KlipperVault-Online-Updates"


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


def extract_makro_updates_repo(freedi_cfg_content: str) -> str:
    for line in freedi_cfg_content.splitlines():
        match = MAKRO_UPDATES_REPO_PATTERN.match(line)
        if match:
            repo_url = match.group(1).strip()
            if repo_url:
                return repo_url
            break
    return DEFAULT_MAKRO_UPDATES_REPO


def read_makro_updates_repo(freedi_cfg_path: Path) -> str:
    content = freedi_cfg_path.read_text(encoding="utf-8")
    return extract_makro_updates_repo(content)


def ensure_makro_updates_repo_entry(freedi_cfg_path: Path) -> bool:
    """Append a default makro_updates_repo entry when it is missing.

    Returns True when a new line was appended, False when the key already exists
    or the target config file does not exist.
    """

    if not freedi_cfg_path.exists() or not freedi_cfg_path.is_file():
        return False

    content = freedi_cfg_path.read_text(encoding="utf-8")
    if any(MAKRO_UPDATES_REPO_PATTERN.match(line) for line in content.splitlines()):
        return False

    suffix = "" if not content or content.endswith("\n") else "\n"
    updated = (
        f"{content}{suffix}"
        f"makro_updates_repo: {DEFAULT_MAKRO_UPDATES_REPO}\n"
    )
    freedi_cfg_path.write_text(updated, encoding="utf-8")
    return True
