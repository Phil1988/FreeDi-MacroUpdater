# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

from __future__ import annotations

import difflib
import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import RuntimePaths, read_printer_model
from .git_source import (
    fetch_macro_json,
    fetch_manifest,
    iter_manifest_macros,
    write_temp_json,
)
from .macro_parser import parse_macros_from_cfg


@dataclass
class ScanResult:
    scan_id: str
    printer_model: str
    modified: list[dict[str, Any]]
    new: list[dict[str, Any]]
    warnings: list[dict[str, Any]]


class UpdaterService:
    def __init__(self, paths: RuntimePaths):
        self.paths = paths
        self._scan_cache: dict[str, dict[str, Any]] = {}

    def status(self) -> dict[str, Any]:
        scan_cache_stats = self.cleanup_scan_cache(max_entries=20, ttl_minutes=30)
        info: dict[str, Any] = {
            "freedi_cfg_exists": self.paths.freedi_cfg.exists(),
            "macros_cfg_exists": self.paths.macros_cfg.exists(),
            "temp_dir": str(self.paths.temp_dir),
            "backup_dir": str(self.paths.backup_dir),
            "scan_cache_entries": len(self._scan_cache),
            "scan_cache_pruned": scan_cache_stats["removed"],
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

    @classmethod
    def _normalize_without_comments(cls, text: str) -> str:
        lines = text.replace("\r\n", "\n").split("\n")
        filtered = [line for line in lines if not cls._is_comment_line(line)]
        return "\n".join(line.rstrip() for line in filtered).strip() + "\n"

    @classmethod
    def _merge_remote_with_local_comments(cls, local_text: str, remote_text: str) -> str:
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
        return stripped.startswith("[gcode_macro ") and stripped.endswith("]")

    @classmethod
    def _ensure_blank_line_between_macros(cls, text: str) -> str:
        lines = text.splitlines(keepends=True)
        if not lines:
            return text

        result: list[str] = []
        seen_macro = False
        for line in lines:
            if cls._is_macro_header_line(line):
                if seen_macro and result and result[-1].strip() != "":
                    result.append("\n")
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
    def _load_cache_metadata(cls, download_dir: Path) -> dict[str, dict[str, str]]:
        metadata_path = cls._cache_metadata_path(download_dir)
        if not metadata_path.exists():
            return {}
        try:
            return json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    @classmethod
    def _save_cache_metadata(cls, download_dir: Path, metadata: dict[str, dict[str, str]]) -> None:
        metadata_path = cls._cache_metadata_path(download_dir)
        metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")

    @staticmethod
    def _read_remote_section_from_cache(path: Path) -> str | None:
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
        return payload.get("section_text")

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
        expected = (expected_checksum or "").strip().lower()
        if not expected:
            return True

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

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.paths.backup_dir.exists():
            return []

        items: list[dict[str, Any]] = []
        for path in self.paths.backup_dir.glob("macros-*.cfg"):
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
        self.paths.backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_path = self.paths.backup_dir / f"macros-{ts}.cfg"
        backup_path.write_text(original_content, encoding="utf-8")
        return str(backup_path)

    def restore_backup(self, backup_name: str) -> dict[str, Any]:
        if not isinstance(backup_name, str) or not backup_name.strip():
            raise ValueError("backup_name must be a non-empty string")
        if "/" in backup_name or "\\" in backup_name:
            raise ValueError("Invalid backup_name")
        if not backup_name.endswith(".cfg"):
            raise ValueError("Invalid backup_name")

        backup_path = (self.paths.backup_dir / backup_name).resolve()
        backup_root = self.paths.backup_dir.resolve()
        try:
            backup_path.relative_to(backup_root)
        except ValueError as exc:
            raise ValueError("Invalid backup_name") from exc

        if not backup_path.exists() or not backup_path.is_file():
            raise ValueError("Backup file not found")

        current_content = self.paths.macros_cfg.read_text(encoding="utf-8")
        restore_content = backup_path.read_text(encoding="utf-8")

        safety_backup = self._create_backup(current_content)
        self._atomic_write(self.paths.macros_cfg, restore_content)

        return {
            "restored": backup_name,
            "safety_backup": safety_backup,
        }

    def scan(self) -> ScanResult:
        self.cleanup_temp_cache()
        self.cleanup_scan_cache(max_entries=20, ttl_minutes=30)
        printer_model = read_printer_model(self.paths.freedi_cfg)
        local_content = self.paths.macros_cfg.read_text(encoding="utf-8")
        local_macros = parse_macros_from_cfg(local_content)

        manifest = fetch_manifest(printer_model)
        modified: list[dict[str, Any]] = []
        new_macros: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        remote_section_cache: dict[str, str] = {}
        download_dir = self.paths.temp_dir / printer_model
        download_dir.mkdir(parents=True, exist_ok=True)
        metadata = self._load_cache_metadata(download_dir)
        refreshed_metadata: dict[str, dict[str, str]] = {}

        for manifest_macro in iter_manifest_macros(manifest):
            name = manifest_macro.macro_name
            local_entry = local_macros.get(name)

            macro_cache_path = download_dir / f"{name}.json"
            cached_item = metadata.get(name, {})
            remote_text_raw: str | None = None
            cached_payload: dict[str, Any] | None = None
            if (
                cached_item.get("checksum_sha256") == manifest_macro.checksum_sha256
                and cached_item.get("version") == manifest_macro.version
            ):
                cached_payload = self._read_cached_payload(macro_cache_path)
                if cached_payload and self._checksum_matches(
                    manifest_macro.checksum_sha256,
                    cached_payload,
                ):
                    remote_text_raw = cached_payload.get("section_text", "")

            if remote_text_raw is None:
                macro_payload = fetch_macro_json(manifest_macro.path)
                if not self._checksum_matches(manifest_macro.checksum_sha256, macro_payload):
                    warnings.append(
                        {
                            "name": name,
                            "path": manifest_macro.path,
                            "reason": "checksum_mismatch",
                        }
                    )
                    continue
                write_temp_json(macro_cache_path, macro_payload)
                remote_text_raw = macro_payload.get("section_text", "")

            remote_text = self._normalize_macro_text(remote_text_raw)
            remote_section_cache[name] = remote_text
            refreshed_metadata[name] = {
                "checksum_sha256": manifest_macro.checksum_sha256,
                "version": manifest_macro.version,
                "path": manifest_macro.path,
            }

            if local_entry is None:
                new_macros.append(
                    {
                        "name": name,
                        "version": manifest_macro.version,
                        "path": manifest_macro.path,
                    }
                )
                continue

            local_compare = self._normalize_without_comments(local_entry.text)
            remote_compare = self._normalize_without_comments(remote_text)
            if local_compare != remote_compare:
                diff = "".join(
                    difflib.unified_diff(
                        local_compare.splitlines(keepends=True),
                        remote_compare.splitlines(keepends=True),
                        fromfile=f"local/{name}",
                        tofile=f"remote/{name}",
                        n=3,
                    )
                )
                modified.append(
                    {
                        "name": name,
                        "version": manifest_macro.version,
                        "path": manifest_macro.path,
                        "diff": diff,
                    }
                )

        self._save_cache_metadata(download_dir, refreshed_metadata)
        scan_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
        self._scan_cache[scan_id] = {
            "created_at": time.time(),
            "sections": remote_section_cache,
        }
        return ScanResult(
            scan_id=scan_id,
            printer_model=printer_model,
            modified=sorted(modified, key=lambda x: x["name"]),
            new=sorted(new_macros, key=lambda x: x["name"]),
            warnings=warnings,
        )

    def apply(self, scan_id: str, updates: list[dict[str, str]]) -> dict[str, Any]:
        if scan_id not in self._scan_cache:
            raise ValueError("scan_id not found. Run scan again.")

        selected_names = {
            item["name"]
            for item in updates
            if item.get("action") in {"update", "add"} and item.get("name")
        }
        if not selected_names:
            return {"applied": 0, "backup": None}

        original_content = self.paths.macros_cfg.read_text(encoding="utf-8")
        current_macros = parse_macros_from_cfg(original_content)
        lines = original_content.splitlines(keepends=True)

        remote_cache = self._scan_cache[scan_id]["sections"]
        replacements: list[tuple[int, int, str]] = []
        appends: list[str] = []

        for name in selected_names:
            remote_text = remote_cache.get(name)
            if not remote_text:
                continue

            local_section = current_macros.get(name)
            if local_section is None:
                appends.append(remote_text if remote_text.endswith("\n") else f"{remote_text}\n")
            else:
                preserved = self._merge_remote_with_local_comments(local_section.text, remote_text)
                replacements.append((local_section.start_line, local_section.end_line, preserved))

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

        backup_path = self._create_backup(original_content)

        self._atomic_write(self.paths.macros_cfg, merged)

        return {
            "applied": len(replacements) + len(appends),
            "backup": backup_path,
        }

    def cleanup_scan_cache(self, max_entries: int = 20, ttl_minutes: int = 30) -> dict[str, int]:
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

        # First pass: remove old files.
        for file_path in self.paths.temp_dir.rglob("*"):
            if not file_path.is_file():
                continue
            try:
                stat = file_path.stat()
            except OSError:
                continue
            if stat.st_mtime < cutoff:
                try:
                    file_path.unlink()
                    removed_files += 1
                    freed_bytes += stat.st_size
                except OSError:
                    continue

        # Second pass: enforce total cache size by pruning oldest files.
        files: list[tuple[float, int, Path]] = []
        total_size = 0
        for file_path in self.paths.temp_dir.rglob("*"):
            if not file_path.is_file():
                continue
            try:
                stat = file_path.stat()
            except OSError:
                continue
            total_size += stat.st_size
            files.append((stat.st_mtime, stat.st_size, file_path))

        if total_size > max_bytes:
            files.sort(key=lambda item: item[0])
            for _, size, file_path in files:
                if total_size <= max_bytes:
                    break
                try:
                    file_path.unlink()
                    removed_files += 1
                    freed_bytes += size
                    total_size -= size
                except OSError:
                    continue

        # Final pass: remove empty directories.
        all_dirs = [p for p in self.paths.temp_dir.rglob("*") if p.is_dir()]
        for dir_path in sorted(all_dirs, key=lambda p: len(p.parts), reverse=True):
            try:
                dir_path.rmdir()
                removed_dirs += 1
            except OSError:
                continue

        remaining_bytes = 0
        for file_path in self.paths.temp_dir.rglob("*"):
            if not file_path.is_file():
                continue
            try:
                remaining_bytes += file_path.stat().st_size
            except OSError:
                continue

        return {
            "removed_files": removed_files,
            "removed_dirs": removed_dirs,
            "freed_bytes": freed_bytes,
            "remaining_bytes": remaining_bytes,
        }

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            delete=False,
        ) as temp_file:
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())
            temp_path = Path(temp_file.name)

        temp_path.replace(path)
