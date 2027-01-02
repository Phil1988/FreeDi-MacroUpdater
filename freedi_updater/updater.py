# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Core scan/apply workflow for synchronizing local macros with remote updates.

The updater keeps two caches:
- an on-disk cache of downloaded remote macro JSON payloads keyed by printer model
- an in-memory scan cache keyed by scan id so the UI can review and apply a scan later

The code deliberately compares macro bodies after normalizing whitespace and removing
comment-only lines. That lets operators keep local comments without re-triggering an
update every time upstream formatting changes.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict

from .config import (
    DEFAULT_MAKRO_UPDATES_REPO,
    RuntimePaths,
    ensure_macro_updater_config_dir,
    parse_freedi_version,
    read_freedi_version,
    read_printer_model,
    read_updater_config_values,
    resolve_macro_updater_config_path,
    write_backup_dir_to_updater_config,
    write_makro_updates_repo_to_updater_config,
)
from .git_source import (
    ManifestMacro,
    SourceError,
    fetch_macro_json,
    fetch_manifest,
    iter_manifest_macros,
    write_temp_json,
)
from .macro_parser import (
    GCODE_MACRO_PATTERN,
    SECTION_HEADER_PATTERN,
    macro_key,
    parse_macros_from_cfg,
)

logger = logging.getLogger(__name__)


class CacheMetadataEntry(TypedDict):
    checksum_sha256: str
    version: str
    path: str


class ScanCacheOptional(TypedDict, total=False):
    local_checksum: str
    printer_model: str
    repo: str
    paths: dict[str, str]
    merge_candidates: dict[str, str]


class ScanCacheEntry(ScanCacheOptional):
    created_at: float
    sections: dict[str, str]
    versions: dict[str, str]


class MacroStateOptional(TypedDict, total=False):
    base: dict[str, str]
    installed_locally_modified: bool


class MacroStateEntry(MacroStateOptional):
    installed_version: str
    skipped_version: str
    installed_checksum_sha256: str


@dataclass
class ScanResult:
    """Serializable scan result returned to the API layer."""

    scan_id: str
    printer_model: str
    modified: list[dict[str, Any]]
    new: list[dict[str, Any]]
    warnings: list[dict[str, Any]]


class UpdaterService:
    """Coordinate scan, apply, backup, and cache lifecycle operations."""

    def __init__(self, paths: RuntimePaths):
        self.paths = paths
        self._write_lock = threading.RLock()
        self._scan_cache: dict[str, ScanCacheEntry] = {}
        self._app_version = self._detect_app_version()
        self._makro_updates_repo, self._backup_dir = self._resolve_updater_settings()
        self._updates_available = False

    def _resolve_updater_settings(self) -> tuple[str, Path]:
        # freedi.cfg is only read. FreeDi owns that file and rewrites it (wizard, settings on
        # the display); a second writer appending UPDATE_DIALOG there raced with FreeDi and left
        # a macro in a file that is not meant for macros. FreeDi shows available macro updates
        # on its own Updates page.
        fallback_backup_dir = self.paths.backup_dir
        try:
            config_path = resolve_macro_updater_config_path(self.paths)
            # Ensure the config directory exists first, before attempting file operations
            # This way the directory will exist even if config file operations fail below
            ensure_macro_updater_config_dir(config_path)
            values = read_updater_config_values(
                config_path,
                {
                    "makro_updates_repo": DEFAULT_MAKRO_UPDATES_REPO,
                    "backup_dir": str(self.paths.backup_dir),
                },
            )
            return values["makro_updates_repo"], Path(values["backup_dir"]).expanduser()
        except (OSError, ValueError):
            return DEFAULT_MAKRO_UPDATES_REPO, fallback_backup_dir

    def get_makro_updates_repo(self) -> str:
        return self._makro_updates_repo

    def get_backup_dir(self) -> str:
        return str(self._backup_dir)

    def set_makro_updates_repo(self, repo_url: str) -> str:
        with self._write_lock:
            return self._set_makro_updates_repo(repo_url)

    def _set_makro_updates_repo(self, repo_url: str) -> str:
        config_path = resolve_macro_updater_config_path(self.paths)
        try:
            resolved = write_makro_updates_repo_to_updater_config(config_path, repo_url)
        except OSError as exc:
            raise ValueError(
                f"Could not persist settings to {config_path}: {exc}"
            ) from exc
        self._makro_updates_repo = resolved
        return resolved

    def set_backup_dir(self, backup_dir: str) -> str:
        config_path = resolve_macro_updater_config_path(self.paths)
        try:
            resolved = write_backup_dir_to_updater_config(config_path, backup_dir)
        except OSError as exc:
            raise ValueError(
                f"Could not persist settings to {config_path}: {exc}"
            ) from exc
        self._backup_dir = Path(resolved).expanduser()
        return str(self._backup_dir)

    def set_updates_available(self, available: bool) -> None:
        """Set the flag indicating whether updates are available."""
        self._updates_available = available

    def get_navi_title(self) -> str:
        """Return the Mainsail navigation link title with badge if updates are available."""
        if self._updates_available:
            return "🟡 FreeDi Macros"
        return "FreeDi Macros"

    def update_navi_json(self) -> None:
        """Update the Mainsail navigation link in navi.json with the current title.
        
        This is called after the startup scan to reflect the current update availability status
        in Mainsail's navigation sidebar.
        """
        navi_json_path = self.paths.freedi_cfg.parent / ".theme" / "navi.json"
        title = self.get_navi_title()
        entry = {
            "title": title,
            "href": "/freedi-macros/",
            "target": "_blank",
            "position": 100,
        }

        try:
            if navi_json_path.exists():
                with open(navi_json_path, "r") as f:
                    links = json.load(f)
                if not isinstance(links, list):
                    links = []
            else:
                links = []

            # Replace existing entry with same href, or append
            idx = next(
                (i for i, e in enumerate(links) if e.get("href") == entry["href"]),
                None,
            )
            if idx is not None:
                links[idx] = entry
            else:
                links.append(entry)

            # Ensure parent directory exists
            navi_json_path.parent.mkdir(parents=True, exist_ok=True)

            with open(navi_json_path, "w") as f:
                json.dump(links, f, indent=2)
                f.write("\n")

            logger.info(f"Updated Mainsail navigation title: '{title}'")
        except Exception as exc:
            logger.warning(f"Failed to update navi.json: {exc}")

    @staticmethod
    def _find_repo_root(start: Path) -> Path | None:
        for current in [start, *start.parents]:
            if (current / ".git").exists():
                return current
        return None

    @staticmethod
    def _normalize_git_describe(raw: str) -> str:
        describe = (raw or "").strip()
        if not describe:
            return "unknown"

        if describe.endswith("-dirty"):
            describe = describe[: -len("-dirty")]

        # Convert describe output like v1.2.3-4-gabc1234 to v1.2.3 - 4.
        match = re.match(r"^(?P<tag>.+)-(?P<count>\d+)-g(?P<sha>[0-9a-fA-F]+)$", describe)
        if match:
            describe = f"{match.group('tag')} - {match.group('count')}"
        else:
            return "unknown"

        return describe or "unknown"

    @classmethod
    def _detect_app_version(cls) -> str:
        repo_root = cls._find_repo_root(Path(__file__).resolve().parent)
        if repo_root is None:
            return "unknown"

        try:
            result = subprocess.run(
                ["git", "describe", "--tags", "--long", "--dirty", "--always"],
                cwd=repo_root,
                check=False,
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            return "unknown"

        if result.returncode != 0:
            return "unknown"

        return cls._normalize_git_describe(result.stdout)

    def status(self) -> dict[str, Any]:
        """Return runtime status and prune expired in-memory scan state."""

        scan_cache_stats = self.cleanup_scan_cache(max_entries=20, ttl_minutes=30)
        info: dict[str, Any] = {
            "freedi_cfg_exists": self.paths.freedi_cfg.exists(),
            "macros_cfg_exists": self.paths.macros_cfg.exists(),
            "temp_dir": str(self.paths.temp_dir),
            "backup_dir": str(self._backup_dir),
            "scan_cache_entries": len(self._scan_cache),
            "scan_cache_pruned": scan_cache_stats["removed"],
            "app_version": self._app_version,
            "makro_updates_repo": self._makro_updates_repo,
        }

        if self.paths.freedi_cfg.exists():
            try:
                info["printer_model"] = read_printer_model(self.paths.freedi_cfg)
            except Exception as exc:  # pragma: no cover - surfaced to API
                info["printer_model_error"] = str(exc)
        return info

    @staticmethod
    def _normalize_macro_text(text: str) -> str:
        normalized = text.replace("\r\n", "\n").split("\n")
        return "\n".join(line.rstrip() for line in normalized).strip() + "\n"

    @staticmethod
    def _is_comment_line(line: str) -> bool:
        return line.lstrip().startswith("#")

    @staticmethod
    def _is_top_level_comment(line: str) -> bool:
        return line.startswith("#")

    @classmethod
    def _normalize_without_comments(cls, text: str) -> str:
        lines = text.replace("\r\n", "\n").split("\n")
        filtered = [line for line in lines if not cls._is_comment_line(line)]
        return "\n".join(line.rstrip() for line in filtered).strip() + "\n"

    @staticmethod
    def _section_parts(text: str, name: str) -> tuple[list[str], list[str]] | None:
        lines = text.replace("\r\n", "\n").splitlines()
        sections = parse_macros_from_cfg("\n".join(lines) + "\n")
        if len(sections) != 1 or name not in sections:
            return None
        section = sections[name]
        if section.start_line != 0 or section.end_line != len(lines) - 1:
            return None
        header = next((i for i, line in enumerate(lines) if not line.startswith("#")), len(lines))
        if header == len(lines):
            return None
        return lines[:header], lines[header:]

    @staticmethod
    def _macro_occurrences(content: str, name: str) -> int:
        count = 0
        for line in content.splitlines():
            header = SECTION_HEADER_PATTERN.match(line.strip())
            macro = GCODE_MACRO_PATTERN.match(header.group(1)) if header else None
            if macro and macro_key(macro.group(1).lower(), macro.group(2).strip()) == name:
                count += 1
        return count

    @staticmethod
    def _merge_edits(
        base: list[str], variant: list[str]
    ) -> list[tuple[int, int, list[str]]] | None:
        counts = Counter(base)
        edits: list[tuple[int, int, list[str]]] = []
        matcher = difflib.SequenceMatcher(None, base, variant, autojunk=False)
        for tag, start, end, new_start, new_end in matcher.get_opcodes():
            if tag == "equal":
                continue
            removed = base[start:end]
            added = variant[new_start:new_end]
            # Repeated or moved base lines can make the chosen diff alignment ambiguous.
            if any(counts[line] > 1 for line in removed):
                return None
            if any(line in counts and line not in removed for line in added):
                return None
            if start == end:
                before = base[start - 1] if start else None
                after = base[start] if start < len(base) else None
                if sum(
                    (base[index - 1] if index else None) == before
                    and (base[index] if index < len(base) else None) == after
                    for index in range(len(base) + 1)
                ) != 1:
                    return None
            if any(
                "{%" in line or "%}" in line or "{#" in line or "#}" in line
                or (line.startswith("#") and (
                    re.match(r"^#{10,}\s*$", line) or "{{" in line
                ))
                for line in removed + added
            ):
                return None
            edits.append((start, end, added))
        return edits

    @classmethod
    def _merge_candidate(
        cls, name: str, base: str, local: str, remote: str
    ) -> str | None:
        """Combine unambiguous, non-overlapping line edits against a verified base."""
        base_parts = cls._section_parts(base, name)
        local_parts = cls._section_parts(local, name)
        remote_parts = cls._section_parts(remote, name)
        if base_parts is None or local_parts is None or remote_parts is None:
            return None
        if local_parts[1][0] != base_parts[1][0] or remote_parts[1][0] != base_parts[1][0]:
            return None
        base_comments, base_body = base_parts
        local_comments, local_body = local_parts
        remote_comments, remote_body = remote_parts
        base_lines = base_comments + base_body

        def added_lines(lines: list[str]) -> set[str]:
            matcher = difflib.SequenceMatcher(None, base_lines, lines, autojunk=False)
            return {
                " ".join(line.split()).casefold()
                for tag, _, _, start, end in matcher.get_opcodes()
                if tag != "equal"
                for line in lines[start:end]
                if line.strip()
            }

        if added_lines(local_comments + local_body) & added_lines(remote_comments + remote_body):
            return None
        additions = local_comments[len(base_comments):]
        if (
            local_body == base_body
            and remote_comments == base_comments
            and local_comments[:len(base_comments)] == base_comments
            and additions
            and all(
                line.startswith("#")
                and not re.match(r"^#{10,}\s*$", line)
                and not any(delimiter in line for delimiter in ("{{", "{%", "{#"))
                and line not in base_comments
                for line in additions
            )
        ):
            candidate = "\n".join(remote_comments + additions + remote_body) + "\n"
            return candidate if cls._section_parts(candidate, name) is not None else None
        local_edits = cls._merge_edits(base_lines, local_parts[0] + local_parts[1])
        remote_edits = cls._merge_edits(base_lines, remote_parts[0] + remote_parts[1])
        if not local_edits or remote_edits is None:
            return None
        # Touching boundaries are conflicts too, including insertions at the same position.
        if any(
            local_start <= remote_end and remote_start <= local_end
            for local_start, local_end, _ in local_edits
            for remote_start, remote_end, _ in remote_edits
        ):
            return None
        result: list[str] = []
        cursor = 0
        for start, end, replacement in sorted(local_edits + remote_edits):
            result.extend(base_lines[cursor:start])
            result.extend(replacement)
            cursor = end
        result.extend(base_lines[cursor:])
        candidate = "\n".join(result) + "\n"
        parts = cls._section_parts(candidate, name)
        if parts is None:
            return None
        options: set[str] = set()
        for line in parts[1][1:]:
            if not line or line[0].isspace() or line.startswith("#"):
                continue
            option = re.match(r"([^:=]+)\s*[:=]", line)
            if option:
                key = option.group(1).strip().lower()
                if key in options:
                    return None
                options.add(key)
        return candidate

    @classmethod
    def _merge_remote_with_local_comments(cls, local_text: str, remote_text: str) -> str:
        """Preserve local comment lines by re-inserting them near their original offsets.

        This keeps operator notes across updates without trying to semantically merge the
        surrounding gcode. The strategy is intentionally simple: comment lines that do not
        already exist upstream are inserted at their original line index within the section.
        """

        local_lines = local_text.splitlines(keepends=True)
        remote_lines = remote_text.splitlines(keepends=True)

        result_lines = list(remote_lines)
        existing = set(result_lines)

        for idx, line in enumerate(local_lines):
            if not cls._is_comment_line(line):
                continue
            if line in existing:
                continue

            insert_at = idx if idx < len(result_lines) else len(result_lines)
            result_lines.insert(insert_at, line)
            existing.add(line)

        merged = "".join(result_lines)
        return merged if merged.endswith("\n") else f"{merged}\n"

    @staticmethod
    def _is_macro_header_line(line: str) -> bool:
        stripped = line.strip().lower()
        return (
            stripped.startswith("[gcode_macro ") or stripped.startswith("[delayed_gcode ")
        ) and stripped.endswith("]")

    @classmethod
    def _ensure_blank_line_between_macros(cls, text: str) -> str:
        """Put a blank line before each macro after the first, above its comment block.

        The comment lines directly above a header belong to the macro (`macro_parser`), so the
        blank line goes above them, never between them and the header.
        """

        lines = text.splitlines(keepends=True)
        if not lines:
            return text

        result: list[str] = []
        seen_macro = False
        for line in lines:
            if cls._is_macro_header_line(line):
                block = len(result)
                while block > 0 and cls._is_top_level_comment(result[block - 1]):
                    block -= 1
                if seen_macro and block > 0 and result[block - 1].strip() != "":
                    result.insert(block, "\n")
                seen_macro = True
            result.append(line)

        merged = "".join(result)
        return merged if merged.endswith("\n") else f"{merged}\n"

    @staticmethod
    def _sha256(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _cache_metadata_path(download_dir: Path) -> Path:
        return download_dir / "metadata.json"

    @classmethod
    def _coerce_cache_metadata(cls, payload: Any) -> dict[str, CacheMetadataEntry]:
        if not isinstance(payload, dict):
            return {}

        metadata: dict[str, CacheMetadataEntry] = {}
        for macro_name, entry in payload.items():
            if not isinstance(macro_name, str) or not isinstance(entry, dict):
                continue

            checksum = entry.get("checksum_sha256")
            version = entry.get("version")
            path = entry.get("path")
            if not isinstance(checksum, str):
                continue
            if not isinstance(version, str):
                continue
            if not isinstance(path, str):
                continue

            metadata[macro_name] = {
                "checksum_sha256": checksum,
                "version": version,
                "path": path,
            }

        return metadata

    @classmethod
    def _load_cache_metadata(cls, download_dir: Path) -> dict[str, CacheMetadataEntry]:
        metadata_path = cls._cache_metadata_path(download_dir)
        if not metadata_path.exists():
            return {}
        try:
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
        return cls._coerce_cache_metadata(payload)

    @classmethod
    def _save_cache_metadata(
        cls,
        download_dir: Path,
        metadata: dict[str, CacheMetadataEntry],
    ) -> None:
        """Persist validated cache metadata for a printer-model download directory."""

        metadata_path = cls._cache_metadata_path(download_dir)
        metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")

    @staticmethod
    def _read_cached_payload(path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        return payload

    def _checksum_matches(self, expected_checksum: str, payload: dict[str, Any]) -> bool:
        """Accept legacy checksum styles while preferring normalized section text.

        Existing manifests may have been generated from either the normalized macro body,
        the raw section text, or the canonical JSON payload. Keeping all three candidates
        avoids breaking older manifests while still normalizing new comparisons.
        """

        expected = (expected_checksum or "").strip().lower()
        if not expected:
            # Checksums are mandatory: an unverifiable text is never applied.
            return False

        section_text = payload.get("section_text", "")
        if not isinstance(section_text, str):
            return False

        normalized_section = self._normalize_macro_text(section_text)
        canonical_payload = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

        candidates = {
            self._sha256(normalized_section),
            self._sha256(section_text),
            self._sha256(canonical_payload),
        }
        return expected in candidates

    def _build_scan_cache_entry(self, sections: dict[str, str]) -> ScanCacheEntry:
        return {
            "created_at": time.time(),
            "sections": sections,
            "versions": {},
        }

    def _macro_state_path(self) -> Path:
        if self.paths.macro_state_file is not None:
            return self.paths.macro_state_file
        if self.paths.config_dir is not None:
            return self.paths.config_dir / "macro_state.json"
        if self.paths.macro_updater_config is not None:
            return self.paths.macro_updater_config.parent / "macro_state.json"
        return self.paths.temp_dir.parent / "state" / "macro_state.json"

    @staticmethod
    def _normalize_macro_state(payload: Any) -> dict[str, MacroStateEntry]:
        if not isinstance(payload, dict):
            return {}

        macros = payload.get("macros", {})
        if not isinstance(macros, dict):
            return {}

        normalized: dict[str, MacroStateEntry] = {}
        for macro_name, raw_entry in macros.items():
            if not isinstance(macro_name, str) or not isinstance(raw_entry, dict):
                continue

            installed_version = raw_entry.get("installed_version", "")
            skipped_version = raw_entry.get("skipped_version", "")
            installed_checksum_sha256 = raw_entry.get("installed_checksum_sha256", "")
            if not isinstance(installed_version, str):
                installed_version = ""
            if not isinstance(skipped_version, str):
                skipped_version = ""
            if not isinstance(installed_checksum_sha256, str):
                installed_checksum_sha256 = ""

            normalized[macro_name] = {
                "installed_version": installed_version,
                "skipped_version": skipped_version,
                "installed_checksum_sha256": installed_checksum_sha256,
            }
            if raw_entry.get("installed_locally_modified") is True:
                normalized[macro_name]["installed_locally_modified"] = True
            base = raw_entry.get("base")
            if isinstance(base, dict) and all(
                isinstance(base.get(key), str) and base[key]
                for key in ("text", "checksum", "model", "repo", "path")
            ):
                normalized[macro_name]["base"] = {
                    key: base[key] for key in ("text", "checksum", "model", "repo", "path")
                }

        return normalized

    def _load_macro_state(self) -> dict[str, MacroStateEntry]:
        state_path = self._macro_state_path()
        if not state_path.exists():
            return {}

        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

        return self._normalize_macro_state(payload)

    def _save_macro_state(self, state: dict[str, MacroStateEntry]) -> None:
        state_path = self._macro_state_path()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "macros": state,
        }
        self._atomic_write(state_path, json.dumps(payload, indent=2, sort_keys=True))

    @classmethod
    def _merge_base(
        cls, state: MacroStateEntry | None, model: str, repo: str, path: str
    ) -> str | None:
        base = state.get("base") if state else None
        if not base or any(base.get(key) != value for key, value in (
            ("model", model), ("repo", repo), ("path", path)
        )):
            return None
        text = base.get("text", "")
        return text if text and base.get("checksum") == cls._sha256(text) else None

    @classmethod
    def _new_merge_base(cls, text: str, model: str, repo: str, path: str) -> dict[str, str]:
        return {
            "text": text,
            "checksum": cls._sha256(text),
            "model": model,
            "repo": repo,
            "path": path,
        }

    def reset_macro_state(self) -> None:
        """Reset persisted macro install/skip/checksum state.

        After reset, the next scan treats all macros as unmanaged by local state and
        therefore performs a full update check.
        """

        with self._write_lock:
            self._save_macro_state({})

    def reset_state_and_scan(self) -> ScanResult:
        """Reset local macro state and immediately perform a full scan."""
        with self._write_lock:
            self.reset_macro_state()
            return self.scan()

    @staticmethod
    def _get_state_versions(
        state: dict[str, MacroStateEntry],
        macro_name: str,
    ) -> tuple[str, str, str]:
        entry = state.get(macro_name)
        if not entry:
            return "", "", ""
        installed_version = str(entry.get("installed_version", "") or "")
        skipped_version = str(entry.get("skipped_version", "") or "")
        installed_checksum_sha256 = str(entry.get("installed_checksum_sha256", "") or "")
        return installed_version, skipped_version, installed_checksum_sha256

    @staticmethod
    def _metadata_matches_manifest(
        cached_item: CacheMetadataEntry | None,
        manifest_macro: ManifestMacro,
    ) -> bool:
        if cached_item is None:
            return False

        if cached_item.get("version") != manifest_macro.version:
            return False
        if cached_item.get("path") != manifest_macro.path:
            return False

        expected_checksum = (manifest_macro.checksum_sha256 or "").strip().lower()
        if not expected_checksum:
            # The manifest parser rejects entries without a checksum; never trust a cache
            # entry that cannot be verified.
            return False

        return cached_item.get("checksum_sha256") == manifest_macro.checksum_sha256

    def _cached_remote_text(
        self,
        manifest_macro: ManifestMacro,
        cached_item: CacheMetadataEntry | None,
        macro_cache_path: Path,
    ) -> str | None:
        if not self._metadata_matches_manifest(cached_item, manifest_macro):
            return None

        cached_payload = self._read_cached_payload(macro_cache_path)
        if not cached_payload:
            return None
        if not self._checksum_matches(manifest_macro.checksum_sha256, cached_payload):
            return None

        section_text = cached_payload.get("section_text", "")
        return section_text if isinstance(section_text, str) else None

    def _fetch_and_cache_remote_text(
        self,
        manifest_macro: ManifestMacro,
        macro_cache_path: Path,
    ) -> tuple[str | None, str | None]:
        macro_payload = fetch_macro_json(manifest_macro.path, self._makro_updates_repo)
        if not self._checksum_matches(manifest_macro.checksum_sha256, macro_payload):
            return None, "checksum_mismatch"

        write_temp_json(macro_cache_path, macro_payload)
        section_text = macro_payload.get("section_text", "")
        return (section_text if isinstance(section_text, str) else ""), None

    def _resolve_remote_text(
        self,
        manifest_macro: ManifestMacro,
        cached_item: CacheMetadataEntry | None,
        macro_cache_path: Path,
    ) -> tuple[str | None, str | None]:
        cached_text = self._cached_remote_text(manifest_macro, cached_item, macro_cache_path)
        if cached_text is not None:
            return cached_text, None
        return self._fetch_and_cache_remote_text(manifest_macro, macro_cache_path)

    @staticmethod
    def _differs_from_official(manifest_macro: ManifestMacro, local_checksum: str) -> bool:
        """Whether the local text is none of the texts the repository ever shipped.

        Without an installed checksum in `macro_state.json` (a fresh printer, or one that never
        applied through the updater) a local edit used to look like an ordinary update and was
        replaced without the "locally modified" warning. The manifest lists the current and all
        earlier official checksums of a macro; a local text matching none of them is the user's
        own. Manifests without the field `previous_checksums` keep the old behaviour, because
        without the list every outdated official text would be reported as the user's own; an
        empty list is valid (a macro that never changed).
        """

        current = (manifest_macro.checksum_sha256 or "").strip().lower()
        if not current or manifest_macro.previous_checksums is None:
            return False
        return local_checksum not in {current, *manifest_macro.previous_checksums}

    @staticmethod
    def _needs_newer_freedi(
        manifest_macro: ManifestMacro, freedi_version: tuple[int, ...] | None
    ) -> bool:
        """Whether the macro's current text needs a newer FreeDi than the installed one.

        A macro may call code that only exists from a FreeDi version on (the Happy Hare hooks
        of `PRINT_START` need FreeDi v3.00), so offering it to an older FreeDi would break
        printing. A printer without a VERSION file (FreeDi v2) is older than any `min_freedi`;
        an unreadable `min_freedi` is held back too, because guessing could break the printer.
        """

        if not manifest_macro.min_freedi:
            return False
        needed = parse_freedi_version(manifest_macro.min_freedi)
        if needed is None or freedi_version is None:
            return True
        return freedi_version < needed

    @staticmethod
    def _needs_freedi_payload(manifest_macro: ManifestMacro) -> dict[str, str]:
        return {
            "name": manifest_macro.key,
            "path": manifest_macro.path,
            "reason": "needs_freedi",
            "min_freedi": manifest_macro.min_freedi,
        }

    @staticmethod
    def _warning_payload(manifest_macro: ManifestMacro) -> dict[str, str]:
        return {
            "name": manifest_macro.key,
            "path": manifest_macro.path,
            "reason": "checksum_mismatch",
        }

    def _macro_diff(self, macro_name: str, local_text: str, remote_text: str) -> str:
        local_compare = self._normalize_without_comments(local_text)
        remote_compare = self._normalize_without_comments(remote_text)
        return "".join(
            difflib.unified_diff(
                local_compare.splitlines(keepends=True),
                remote_compare.splitlines(keepends=True),
                fromfile=f"local/{macro_name}",
                tofile=f"remote/{macro_name}",
                n=3,
            )
        )

    def _append_scan_entry(
        self,
        manifest_macro: ManifestMacro,
        local_entry: Any,
        remote_text: str,
        is_locally_modified: bool,
        modified: list[dict[str, Any]],
        new_macros: list[dict[str, Any]],
    ) -> None:
        if local_entry is None:
            new_macros.append(
                {
                    "name": manifest_macro.key,
                    "version": manifest_macro.version,
                    "path": manifest_macro.path,
                }
            )
            return

        diff = self._macro_diff(manifest_macro.key, local_entry.text, remote_text)
        if not diff and not is_locally_modified:
            return

        modified.append(
            {
                "name": manifest_macro.key,
                "version": manifest_macro.version,
                "path": manifest_macro.path,
                "diff": diff,
                "local_modified": is_locally_modified,
            }
        )

    def _iter_cache_files(self) -> list[tuple[Path, os.stat_result]]:
        files: list[tuple[Path, os.stat_result]] = []
        for file_path in self.paths.temp_dir.rglob("*"):
            if not file_path.is_file():
                continue
            try:
                files.append((file_path, file_path.stat()))
            except OSError:
                continue
        return files

    def _remove_empty_cache_dirs(self) -> int:
        removed_dirs = 0
        all_dirs = [path for path in self.paths.temp_dir.rglob("*") if path.is_dir()]
        for dir_path in sorted(all_dirs, key=lambda path: len(path.parts), reverse=True):
            try:
                dir_path.rmdir()
                removed_dirs += 1
            except OSError:
                continue
        return removed_dirs

    def list_backups(self) -> list[dict[str, Any]]:
        if not self._backup_dir.exists():
            return []

        items: list[dict[str, Any]] = []
        for path in self._backup_dir.glob("macros-*.cfg"):
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append(
                {
                    "name": path.name,
                    "size": stat.st_size,
                    "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                }
            )

        items.sort(key=lambda item: item["name"], reverse=True)
        return items

    def _create_backup(self, original_content: str) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_name = f"macros-{ts}.cfg"
        backup_candidates = [
            self._backup_dir,
            self.paths.backup_dir,
            self.paths.temp_dir / "backups",
        ]

        deduped_candidates: list[Path] = []
        seen: set[str] = set()
        for candidate in backup_candidates:
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            deduped_candidates.append(candidate)

        last_error: OSError | None = None
        for candidate_dir in deduped_candidates:
            try:
                candidate_dir.mkdir(parents=True, exist_ok=True)
                backup_path = candidate_dir / backup_name
                backup_path.write_text(original_content, encoding="utf-8")

                if candidate_dir != self._backup_dir:
                    logger.warning(
                        "Backup dir '%s' is unavailable; using fallback '%s'",
                        self._backup_dir,
                        candidate_dir,
                    )
                    self._backup_dir = candidate_dir

                self._prune_old_backups(max_backups=5)
                return str(backup_path)
            except OSError as exc:
                last_error = exc
                continue

        raise OSError("Failed to create backup in all candidate locations") from last_error

    def _prune_old_backups(self, max_backups: int) -> None:
        if max_backups < 1:
            return

        backup_files = [
            path
            for path in self._backup_dir.glob("macros-*.cfg")
            if path.is_file()
        ]
        backup_files.sort(key=lambda path: path.name, reverse=True)

        for stale_backup in backup_files[max_backups:]:
            try:
                stale_backup.unlink()
            except OSError:
                continue

    def restore_backup(self, backup_name: str) -> dict[str, Any]:
        """Restore a named backup and capture a safety snapshot of the current file."""
        with self._write_lock:
            return self._restore_backup(backup_name)

    def _restore_backup(self, backup_name: str) -> dict[str, Any]:
        if not isinstance(backup_name, str) or not backup_name.strip():
            raise ValueError("backup_name must be a non-empty string")
        if "/" in backup_name or "\\" in backup_name:
            raise ValueError("Invalid backup_name")
        if not backup_name.endswith(".cfg"):
            raise ValueError("Invalid backup_name")

        backup_path = (self._backup_dir / backup_name).resolve()
        backup_root = self._backup_dir.resolve()
        try:
            backup_path.relative_to(backup_root)
        except ValueError as exc:
            raise ValueError("Invalid backup_name") from exc

        if not backup_path.exists() or not backup_path.is_file():
            raise ValueError("Backup file not found")

        current_content = self.paths.macros_cfg.read_text(encoding="utf-8")
        restore_content = backup_path.read_text(encoding="utf-8")

        safety_backup = self._create_backup(current_content)
        state_path = self._macro_state_path()
        try:
            state_text = state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            state = {}
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"Could not read macro state before restore: {exc}") from exc
        else:
            try:
                state = self._normalize_macro_state(json.loads(state_text))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Could not read macro state before restore: {exc}") from exc
        if any("base" in entry for entry in state.values()):
            for entry in state.values():
                base = entry.get("base")
                installed_checksum = entry["installed_checksum_sha256"]
                if (
                    base
                    and base["checksum"] == self._sha256(base["text"])
                    and installed_checksum
                    and installed_checksum != base["checksum"]
                ):
                    entry["installed_locally_modified"] = True
                entry.pop("base", None)
            try:
                self._save_macro_state(state)
            except OSError as exc:
                raise ValueError(f"Could not clear merge bases before restore: {exc}") from exc
        self._atomic_write(self.paths.macros_cfg, restore_content)

        return {
            "restored": backup_name,
            "safety_backup": safety_backup,
        }

    def scan(self) -> ScanResult:
        """Compare the local macro file with the current remote manifest for the printer.

        The scan result stores normalized remote section text in memory so the subsequent
        apply step can operate on exactly the reviewed data.
        """
        with self._write_lock:
            return self._scan()

    def _scan(self) -> ScanResult:
        self.cleanup_temp_cache()
        self.cleanup_scan_cache(max_entries=20, ttl_minutes=30)
        printer_model = read_printer_model(self.paths.freedi_cfg)
        local_content = self.paths.macros_cfg.read_text(encoding="utf-8")
        local_macros = parse_macros_from_cfg(local_content)

        try:
            manifest = fetch_manifest(printer_model, self._makro_updates_repo)
        except SourceError as exc:
            msg = str(exc)
            if "404" in msg:
                raise SourceError(
                    f"Printer model '{printer_model}' was not found in the update repository. "
                    "Check that the model name in freedi.cfg is correct and that updates are "
                    "available for it."
                ) from exc
            raise
        modified: list[dict[str, Any]] = []
        new_macros: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        remote_section_cache: dict[str, str] = {}
        remote_version_cache: dict[str, str] = {}
        remote_path_cache: dict[str, str] = {}
        merge_candidates: dict[str, str] = {}
        download_dir = self.paths.temp_dir / printer_model
        download_dir.mkdir(parents=True, exist_ok=True)
        metadata = self._load_cache_metadata(download_dir)
        refreshed_metadata: dict[str, CacheMetadataEntry] = {}
        macro_state = self._load_macro_state()
        macro_state_changed = False
        freedi_version = read_freedi_version(self.paths.freedi_version_file)

        for manifest_macro in iter_manifest_macros(manifest):
            name = manifest_macro.key
            if self._needs_newer_freedi(manifest_macro, freedi_version):
                warnings.append(self._needs_freedi_payload(manifest_macro))
                continue
            local_entry = local_macros.get(name)
            base_text = self._merge_base(
                macro_state.get(name), printer_model, self._makro_updates_repo, manifest_macro.path
            )
            installed_version, skipped_version, installed_checksum_sha256 = (
                self._get_state_versions(macro_state, name)
            )
            target_version = manifest_macro.version

            local_checksum_sha256 = ""
            is_locally_modified = False
            if local_entry is not None:
                local_checksum_sha256 = self._sha256(self._normalize_macro_text(local_entry.text))
                if installed_checksum_sha256:
                    # An official text is never the user's own edit, even if it is not the one
                    # this updater installed last (another model chosen, macros.cfg replaced
                    # by FreeDi, backup restored).
                    is_locally_modified = (
                        installed_checksum_sha256 != local_checksum_sha256
                        and (
                            manifest_macro.previous_checksums is None
                            or self._differs_from_official(manifest_macro, local_checksum_sha256)
                        )
                    )
                else:
                    is_locally_modified = self._differs_from_official(
                        manifest_macro, local_checksum_sha256
                    )
                if (
                    not is_locally_modified
                    and target_version != installed_version
                    and installed_checksum_sha256 == local_checksum_sha256
                    and (
                        macro_state.get(name, {}).get("installed_locally_modified", False)
                        or (
                            base_text is not None
                            and self._sha256(self._normalize_macro_text(base_text))
                            != local_checksum_sha256
                        )
                    )
                    and (
                        manifest_macro.previous_checksums is None
                        or self._differs_from_official(manifest_macro, local_checksum_sha256)
                    )
                ):
                    is_locally_modified = True

            # The saved version only counts while the text is still the one it was saved for.
            text_replaced = (
                local_entry is not None
                and bool(installed_checksum_sha256)
                and installed_checksum_sha256 != local_checksum_sha256
            )
            if (
                target_version
                and installed_version == target_version
                and not is_locally_modified
                and not text_replaced
            ):
                continue
            if target_version and skipped_version == target_version:
                continue

            macro_cache_path = download_dir / f"{name}.json"
            cached_item = metadata.get(name)
            remote_text_raw, warning_reason = self._resolve_remote_text(
                manifest_macro,
                cached_item,
                macro_cache_path,
            )
            if warning_reason:
                warnings.append(self._warning_payload(manifest_macro))
                continue
            if remote_text_raw is None:
                continue

            remote_text = self._normalize_macro_text(remote_text_raw)
            refreshed_metadata[name] = {
                "checksum_sha256": manifest_macro.checksum_sha256,
                "version": manifest_macro.version,
                "path": manifest_macro.path,
            }

            if local_entry is not None:
                candidate = (
                    self._merge_candidate(name, base_text, local_entry.text, remote_text)
                    if (
                        base_text is not None
                        and local_checksum_sha256 not in {
                            manifest_macro.checksum_sha256,
                            *(manifest_macro.previous_checksums or ()),
                        }
                        and self._macro_occurrences(local_content, name) == 1
                    )
                    else None
                )
                if candidate is not None:
                    merge_candidates[name] = candidate
                    is_locally_modified = True
                diff = self._macro_diff(name, local_entry.text, remote_text)
                if not diff and not is_locally_modified:
                    current = macro_state.get(
                        name,
                        {
                            "installed_version": "",
                            "skipped_version": "",
                            "installed_checksum_sha256": "",
                        },
                    )
                    installed_current = str(current.get("installed_version", "") or "")
                    skipped_current = str(current.get("skipped_version", "") or "")
                    checksum_current = str(current.get("installed_checksum_sha256", "") or "")
                    remote_checksum = self._sha256(remote_text)
                    matches_remote = (
                        local_entry.text.replace("\r\n", "\n").rstrip("\n")
                        == remote_text.rstrip("\n")
                    )
                    new_base = self._new_merge_base(
                        remote_text, printer_model, self._makro_updates_repo, manifest_macro.path
                    )
                    if (
                        installed_current != manifest_macro.version
                        or skipped_current
                        or checksum_current != remote_checksum
                        or (matches_remote and current.get("base") != new_base)
                    ):
                        current.update({
                            "installed_version": manifest_macro.version,
                            "skipped_version": "",
                            "installed_checksum_sha256": remote_checksum,
                        })
                        current.pop("installed_locally_modified", None)
                        if matches_remote:
                            current["base"] = new_base
                        macro_state[name] = current
                        macro_state_changed = True
                    continue

            remote_section_cache[name] = remote_text
            remote_version_cache[name] = manifest_macro.version
            remote_path_cache[name] = manifest_macro.path

            self._append_scan_entry(
                manifest_macro,
                local_entry,
                remote_text,
                is_locally_modified,
                modified,
                new_macros,
            )
            if local_entry is not None and name in merge_candidates:
                modified[-1]["merge_preview"] = merge_candidates[name]
                modified[-1]["merge_diff"] = "".join(difflib.unified_diff(
                    local_entry.text.splitlines(keepends=True),
                    merge_candidates[name].splitlines(keepends=True),
                    fromfile=f"local/{name}",
                    tofile=f"merged/{name}",
                ))

        self._save_cache_metadata(download_dir, refreshed_metadata)
        if macro_state_changed:
            self._save_macro_state(macro_state)
        scan_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
        self._scan_cache[scan_id] = {
            "created_at": time.time(),
            "sections": remote_section_cache,
            "versions": remote_version_cache,
            "paths": remote_path_cache,
            "printer_model": printer_model,
            "repo": self._makro_updates_repo,
            "local_checksum": self._sha256(local_content),
            "merge_candidates": merge_candidates,
        }
        return ScanResult(
            scan_id=scan_id,
            printer_model=printer_model,
            modified=sorted(modified, key=lambda x: x["name"]),
            new=sorted(new_macros, key=lambda x: x["name"]),
            warnings=warnings,
        )

    def apply(self, scan_id: str, updates: list[dict[str, str]]) -> dict[str, Any]:
        """Apply selected updates from a previously generated scan result.

        Updates replace existing macro sections in place or append new sections. A backup is
        always created before the rewritten file is committed.
        """
        with self._write_lock:
            return self._apply(scan_id, updates)

    def _apply(self, scan_id: str, updates: list[dict[str, str]]) -> dict[str, Any]:
        if any(item.get("action") == "merge" for item in updates):
            self.cleanup_scan_cache()
        if scan_id not in self._scan_cache:
            raise ValueError("scan_id not found. Run scan again.")

        selected_names = {
            item["name"]
            for item in updates
            if item.get("action") in {"update", "add", "merge"} and item.get("name")
        }
        selected_skips = {
            item["name"]
            for item in updates
            if item.get("action") == "skip" and item.get("name")
        }
        if not selected_names and not selected_skips:
            return {"applied": 0, "skipped": 0, "backup": None}

        merge_names = {item["name"] for item in updates if item.get("action") == "merge"}
        if merge_names and len({item.get("name") for item in updates}) != len(updates):
            raise ValueError("Duplicate macro actions are not allowed when merging.")
        backup_path: str | None = None
        applied_count = 0
        skipped_count = 0
        try:
            if selected_names:
                original_content = self.paths.macros_cfg.read_text(encoding="utf-8")
                current_macros = parse_macros_from_cfg(original_content)
                lines = original_content.splitlines(keepends=True)

                scan_cache = self._scan_cache[scan_id]
                remote_cache = scan_cache["sections"]
                if merge_names:
                    if (
                        scan_cache.get("local_checksum") != self._sha256(original_content)
                        or scan_cache.get("repo") != self._makro_updates_repo
                        or scan_cache.get("printer_model")
                        != read_printer_model(self.paths.freedi_cfg)
                    ):
                        raise ValueError("Merge preview is stale. Run scan again.")
                    state = self._load_macro_state()
                    for name in merge_names:
                        section = current_macros.get(name)
                        base = self._merge_base(
                            state.get(name),
                            scan_cache.get("printer_model", ""),
                            scan_cache.get("repo", ""),
                            scan_cache.get("paths", {}).get(name, ""),
                        )
                        remote = remote_cache.get(name)
                        candidate = scan_cache.get("merge_candidates", {}).get(name)
                        if (
                            section is None or base is None or not remote or not candidate
                            or self._macro_occurrences(original_content, name) != 1
                            or self._merge_candidate(name, base, section.text, remote)
                            != candidate
                        ):
                            raise ValueError(f"Merge is unavailable for {name}. Run scan again.")
                replacements: list[tuple[int, int, str]] = []
                appends: list[str] = []

                for name in selected_names:
                    remote_text = remote_cache.get(name)
                    if not remote_text:
                        continue

                    local_section = current_macros.get(name)
                    if local_section is None:
                        appends.append(
                            remote_text if remote_text.endswith("\n") else f"{remote_text}\n"
                        )
                    else:
                        preserved = (
                            scan_cache.get("merge_candidates", {})[name]
                            if name in merge_names
                            else self._merge_remote_with_local_comments(
                                local_section.text, remote_text
                            )
                        )
                        replacements.append(
                            (local_section.start_line, local_section.end_line, preserved)
                        )

                replacements.sort(key=lambda item: item[0], reverse=True)
                for start, end, replacement_text in replacements:
                    replacement_lines = replacement_text.splitlines(keepends=True)
                    if replacement_lines and not replacement_lines[-1].endswith("\n"):
                        replacement_lines[-1] += "\n"
                    lines[start : end + 1] = replacement_lines

                merged = "".join(lines)
                if appends:
                    appended_text = "\n".join(text.strip("\n") for text in appends)
                    merged = merged.rstrip("\n") + "\n\n" + appended_text + "\n"
                merged = self._ensure_blank_line_between_macros(merged)
                if merge_names:
                    final_sections = parse_macros_from_cfg(merged)
                    for name in merge_names:
                        section = final_sections.get(name)
                        candidate = scan_cache.get("merge_candidates", {}).get(name, "")
                        if (
                            section is None
                            or self._macro_occurrences(merged, name) != 1
                            or section.text.rstrip("\n") != candidate.rstrip("\n")
                        ):
                            raise ValueError(f"Merge preview changed for {name}. Run scan again.")

                backup_path = self._create_backup(original_content)
                if merge_names and (
                    self.paths.macros_cfg.read_text(encoding="utf-8") != original_content
                    or scan_cache.get("repo") != self._makro_updates_repo
                    or scan_cache.get("printer_model") != read_printer_model(self.paths.freedi_cfg)
                ):
                    raise ValueError("Merge preview is stale. Run scan again.")
                self._atomic_write(
                    self.paths.macros_cfg, merged, original_content if merge_names else None
                )
                applied_count = len(replacements) + len(appends)

            state = self._load_macro_state()
            version_cache = self._scan_cache[scan_id].get("versions", {})
            for item in updates:
                item_name = item.get("name")
                action = item.get("action")
                if not isinstance(item_name, str) or not item_name:
                    continue
                if action not in {"update", "add", "merge", "skip"}:
                    continue

                target_version = version_cache.get(item_name, "")
                if not target_version:
                    continue

                current = state.get(
                    item_name,
                    {
                        "installed_version": "",
                        "skipped_version": "",
                        "installed_checksum_sha256": "",
                    },
                )
                installed_version = str(current.get("installed_version", "") or "")
                skipped_version = str(current.get("skipped_version", "") or "")
                installed_checksum = str(current.get("installed_checksum_sha256", "") or "")

                if action in {"update", "add", "merge"}:
                    current.update({
                        "installed_version": target_version,
                        "skipped_version": (
                            "" if skipped_version == target_version else skipped_version
                        ),
                        "installed_checksum_sha256": installed_checksum,
                    })
                else:
                    current.update({
                        "installed_version": installed_version,
                        "skipped_version": target_version,
                        "installed_checksum_sha256": installed_checksum,
                    })
                    skipped_count += 1
                state[item_name] = current

            if selected_names:
                updated_content = self.paths.macros_cfg.read_text(encoding="utf-8")
                updated_macros = parse_macros_from_cfg(updated_content)
                for name in selected_names:
                    target_version = version_cache.get(name, "")
                    if not target_version:
                        continue
                    section = updated_macros.get(name)
                    if section is None:
                        continue

                    normalized_text = self._normalize_macro_text(section.text)
                    checksum = self._sha256(normalized_text)
                    current = state.get(
                        name,
                        {
                            "installed_version": "",
                            "skipped_version": "",
                            "installed_checksum_sha256": "",
                        },
                    )
                    skipped_version = str(current.get("skipped_version", "") or "")
                    current.update({
                        "installed_version": target_version,
                        "skipped_version": (
                            "" if skipped_version == target_version else skipped_version
                        ),
                        "installed_checksum_sha256": checksum,
                    })
                    scan_cache = self._scan_cache[scan_id]
                    remote = scan_cache["sections"].get(name, "")
                    model = scan_cache.get("printer_model", "")
                    repo = scan_cache.get("repo", "")
                    path = scan_cache.get("paths", {}).get(name, "")
                    if remote and model and repo and path:
                        current["base"] = self._new_merge_base(remote, model, repo, path)
                    else:
                        current.pop("base", None)
                    if remote:
                        if checksum != self._sha256(self._normalize_macro_text(remote)):
                            current["installed_locally_modified"] = True
                        else:
                            current.pop("installed_locally_modified", None)
                    state[name] = current

            self._save_macro_state(state)
        except OSError as exc:
            raise ValueError(f"Failed to apply updates due to file system error: {exc}") from exc

        # Clear the updates available flag after successfully applying updates
        self._updates_available = False
        self.update_navi_json()

        return {
            "applied": applied_count,
            "skipped": skipped_count,
            "backup": backup_path,
        }

    def cleanup_scan_cache(self, max_entries: int = 20, ttl_minutes: int = 30) -> dict[str, int]:
        """Drop expired or excess in-memory scan entries."""
        with self._write_lock:
            return self._cleanup_scan_cache(max_entries, ttl_minutes)

    def _cleanup_scan_cache(self, max_entries: int, ttl_minutes: int) -> dict[str, int]:
        cutoff = time.time() - (ttl_minutes * 60)
        removed = 0

        stale_ids = [
            scan_id
            for scan_id, item in self._scan_cache.items()
            if float(item.get("created_at", 0)) < cutoff
        ]
        for scan_id in stale_ids:
            self._scan_cache.pop(scan_id, None)
            removed += 1

        if len(self._scan_cache) > max_entries:
            ordered = sorted(
                self._scan_cache.items(),
                key=lambda kv: float(kv[1].get("created_at", 0)),
            )
            extra = len(self._scan_cache) - max_entries
            for scan_id, _ in ordered[:extra]:
                self._scan_cache.pop(scan_id, None)
                removed += 1

        return {"removed": removed, "remaining": len(self._scan_cache)}

    def cleanup_temp_cache(
        self,
        ttl_days: int = 14,
        max_bytes: int = 50 * 1024 * 1024,
    ) -> dict[str, int]:
        """Remove expired cached downloads and prune the cache back under the size limit."""

        now = time.time()
        cutoff = now - (ttl_days * 24 * 60 * 60)

        removed_files = 0
        removed_dirs = 0
        freed_bytes = 0

        if not self.paths.temp_dir.exists():
            return {
                "removed_files": 0,
                "removed_dirs": 0,
                "freed_bytes": 0,
                "remaining_bytes": 0,
            }

        remaining_files: list[tuple[Path, os.stat_result]] = []
        for file_path, stat in self._iter_cache_files():
            if stat.st_mtime < cutoff:
                try:
                    file_path.unlink()
                    removed_files += 1
                    freed_bytes += stat.st_size
                except OSError:
                    remaining_files.append((file_path, stat))
                continue

            remaining_files.append((file_path, stat))

        total_size = sum(stat.st_size for _, stat in remaining_files)

        if total_size > max_bytes:
            for file_path, stat in sorted(remaining_files, key=lambda item: item[1].st_mtime):
                if total_size <= max_bytes:
                    break
                try:
                    file_path.unlink()
                    removed_files += 1
                    freed_bytes += stat.st_size
                    total_size -= stat.st_size
                except OSError:
                    continue

        removed_dirs = self._remove_empty_cache_dirs()

        return {
            "removed_files": removed_files,
            "removed_dirs": removed_dirs,
            "freed_bytes": freed_bytes,
            "remaining_bytes": total_size,
        }

    @staticmethod
    def _atomic_write(path: Path, content: str, expected_content: str | None = None) -> None:
        """Write a file via a temporary sibling and replace it atomically on success."""

        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(path.parent),
                delete=False,
            ) as temp_file:
                # Set before writing: a full disk must not leave the temporary file behind.
                temp_path = Path(temp_file.name)
                temp_file.write(content)
                temp_file.flush()
                os.fsync(temp_file.fileno())

            if (
                expected_content is not None
                and path.read_text(encoding="utf-8") != expected_content
            ):
                raise ValueError("Merge preview is stale. Run scan again.")

            # The temporary file is 0600; keep the mode the user's file had.
            if path.exists():
                os.chmod(temp_path, path.stat().st_mode & 0o777)
            temp_path.replace(path)
        except Exception:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
