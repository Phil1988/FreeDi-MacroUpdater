# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

from __future__ import annotations

import configparser
import logging
import re
from dataclasses import dataclass
from pathlib import Path

PRINTER_MODEL_PATTERN = re.compile(r"^\s*printer_model\s*:\s*([^#\n\r]+)")
MAKRO_UPDATES_REPO_PATTERN = re.compile(r"^\s*makro_updates_repo\s*:\s*([^#\n\r]+)")
SECTION_HEADER_PATTERN = re.compile(r"^\s*\[([^\]]+)\]\s*$")
UPDATE_DIALOG_HEADER_PATTERN = re.compile(r"^\s*\[gcode_macro\s+UPDATE_DIALOG\]\s*$", re.IGNORECASE)
DEFAULT_MAKRO_UPDATES_REPO = "https://github.com/Shadowrom2020/KlipperVault-Online-Updates"
MACRO_UPDATER_CONFIG_SECTION = "macro_updater"
MACRO_UPDATER_CONFIG_KEY = "makro_updates_repo"
DEFAULT_UPDATE_DIALOG_MACRO = (
    "[gcode_macro UPDATE_DIALOG]\n"
    "gcode:\n"
    "    RESPOND TYPE=command MSG=\"action:prompt_begin Macro Updates available.\"\n"
    "    RESPOND TYPE=command "
    "MSG=\"action:prompt_text There are updated macros available online.\"\n"
    "    RESPOND TYPE=command MSG=\"action:prompt_text Check FreeDi Macros for details.\"\n"
    "    RESPOND TYPE=command "
    "MSG=\"action:prompt_button "
    "OK|RESPOND TYPE=command MSG=action:prompt_end|primary\"\n"
    "    RESPOND TYPE=command MSG=\"action:prompt_show\"\n"
)
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RuntimePaths:
    freedi_cfg: Path
    macros_cfg: Path
    backup_dir: Path
    temp_dir: Path
    config_dir: Path | None = None
    macro_updater_config: Path | None = None


def default_runtime_paths() -> RuntimePaths:
    base = Path.home() / "printer_data" / "config"
    runtime_base = Path.home() / ".cache" / "freedi-macro-updater"
    config_base = Path.home() / ".config" / "macro_updater"
    return RuntimePaths(
        freedi_cfg=base / "freedi.cfg",
        macros_cfg=base / "macros.cfg",
        backup_dir=runtime_base / "backups",
        temp_dir=runtime_base / "tmp",
        config_dir=config_base,
        macro_updater_config=config_base / "config.ini",
    )


def resolve_config_dir(paths: RuntimePaths) -> Path:
    return (
        paths.config_dir
        if paths.config_dir is not None
        else Path.home() / ".config" / "macro_updater"
    )


def resolve_macro_updater_config_path(paths: RuntimePaths) -> Path:
    return (
        paths.macro_updater_config
        if paths.macro_updater_config is not None
        else resolve_config_dir(paths) / "config.ini"
    )


def _build_macro_updater_config(repo_url: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser[MACRO_UPDATER_CONFIG_SECTION] = {MACRO_UPDATER_CONFIG_KEY: repo_url}
    return parser


def _write_macro_updater_config(config_path: Path, repo_url: str) -> None:
    parser = _build_macro_updater_config(repo_url)
    with config_path.open("w", encoding="utf-8") as handle:
        parser.write(handle)


def ensure_macro_updater_config_file(config_path: Path) -> None:
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)

    if config_path.exists() and not config_path.is_file():
        raise OSError(f"{config_path} is not a regular file")

    if not config_path.exists():
        _write_macro_updater_config(config_path, DEFAULT_MAKRO_UPDATES_REPO)


def read_makro_updates_repo_from_updater_config(config_path: Path) -> str:
    ensure_macro_updater_config_file(config_path)

    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_path, encoding="utf-8")

    repo_url = parser.get(
        MACRO_UPDATER_CONFIG_SECTION,
        MACRO_UPDATER_CONFIG_KEY,
        fallback=DEFAULT_MAKRO_UPDATES_REPO,
    ).strip()
    if repo_url:
        return repo_url

    _write_macro_updater_config(config_path, DEFAULT_MAKRO_UPDATES_REPO)
    return DEFAULT_MAKRO_UPDATES_REPO


def write_makro_updates_repo_to_updater_config(config_path: Path, repo_url: str) -> str:
    normalized = repo_url.strip()
    if not normalized:
        raise ValueError("makro_updates_repo must be a non-empty string")

    ensure_macro_updater_config_file(config_path)
    _write_macro_updater_config(config_path, normalized)
    return normalized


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


def ensure_update_dialog_macro(freedi_cfg_path: Path) -> bool:
    """Append the UPDATE_DIALOG macro to freedi.cfg when it is missing."""

    if not freedi_cfg_path.exists() or not freedi_cfg_path.is_file():
        return False

    content = freedi_cfg_path.read_text(encoding="utf-8")
    if any(UPDATE_DIALOG_HEADER_PATTERN.match(line) for line in content.splitlines()):
        return False

    prefix = content
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"

    updated = f"{prefix}{DEFAULT_UPDATE_DIALOG_MACRO}"
    freedi_cfg_path.write_text(updated, encoding="utf-8")
    return True


def ensure_makro_updates_repo_entry(freedi_cfg_path: Path) -> bool:
    """Ensure the default makro_updates_repo exists in the [freedi] section.

    Returns True when a new line was inserted, False when the key already exists,
    the target config file does not exist, or a [freedi] section is missing.
    """

    if not freedi_cfg_path.exists() or not freedi_cfg_path.is_file():
        return False

    content = freedi_cfg_path.read_text(encoding="utf-8")
    if any(MAKRO_UPDATES_REPO_PATTERN.match(line) for line in content.splitlines()):
        return False

    lines = content.splitlines(keepends=True)
    freedi_section_start: int | None = None
    freedi_section_end = len(lines)

    for idx, line in enumerate(lines):
        section_match = SECTION_HEADER_PATTERN.match(line)
        if section_match and section_match.group(1).strip().lower() == "freedi":
            freedi_section_start = idx
            continue

        if freedi_section_start is not None and section_match:
            freedi_section_end = idx
            break

    if freedi_section_start is None:
        LOGGER.warning(
            "Skipping makro_updates_repo insertion: missing [freedi] section in %s",
            freedi_cfg_path,
        )
        return False

    insert_line = f"makro_updates_repo: {DEFAULT_MAKRO_UPDATES_REPO}\n"
    lines.insert(freedi_section_end, insert_line)
    updated = "".join(lines)
    freedi_cfg_path.write_text(updated, encoding="utf-8")
    return True
