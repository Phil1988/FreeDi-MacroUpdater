# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Download and validate remote manifest data and macro payloads.

This module is intentionally strict about URL shape, repository paths, and JSON structure
because its outputs are fed directly into the updater workflow.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable
from urllib import request
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from .config import DEFAULT_MAKRO_UPDATES_REPO

MAX_BYTES = 2 * 1024 * 1024
MAX_RETRIES = 2
RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


class SourceError(RuntimeError):
    """Raised when remote manifest or macro payload retrieval fails validation."""

    pass


@dataclass(frozen=True)
class ManifestMacro:
    macro_name: str
    path: str
    version: str
    checksum_sha256: str


@dataclass(frozen=True)
class ModelManifest:
    macros: list[ManifestMacro]


def _normalize_repo_path(path_in_repo: str) -> str:
    if not isinstance(path_in_repo, str) or not path_in_repo.strip():
        raise SourceError("Invalid repository path")

    if "\\" in path_in_repo:
        raise SourceError("Invalid repository path")

    normalized = str(PurePosixPath(path_in_repo.strip().lstrip("/")))
    if normalized in {"", ".", ".."}:
        raise SourceError("Invalid repository path")

    parts = PurePosixPath(normalized).parts
    if any(part == ".." for part in parts):
        raise SourceError("Path traversal is not allowed")

    return normalized


def _download_text(url: str, timeout: float = 8.0) -> str:
    if not url.startswith("https://"):
        raise SourceError("Only https URLs are allowed")

    req = request.Request(url, headers={"User-Agent": "FreeDi-MacroUpdater/1.0"})
    for attempt in range(MAX_RETRIES + 1):
        try:
            with request.urlopen(req, timeout=timeout) as response:
                payload = response.read(MAX_BYTES + 1)
                if len(payload) > MAX_BYTES:
                    raise SourceError(f"File too large from {url}")
                charset = response.headers.get_content_charset() or "utf-8"
                return payload.decode(charset, errors="replace")
        except HTTPError as exc:
            should_retry = exc.code in RETRYABLE_HTTP_STATUS and attempt < MAX_RETRIES
            if should_retry:
                time.sleep(0.25 * (attempt + 1))
                continue
            raise SourceError(f"HTTP error {exc.code} for {url}") from exc
        except URLError as exc:
            if attempt < MAX_RETRIES:
                time.sleep(0.25 * (attempt + 1))
                continue
            raise SourceError(f"Network error for {url}: {exc.reason}") from exc

    raise SourceError(f"Network error for {url}")


def _raw_base_from_repo_url(repo_url: str) -> str:
    parsed = urlparse((repo_url or "").strip())
    if parsed.scheme != "https" or parsed.netloc != "github.com":
        raise SourceError("makro_updates_repo must be a GitHub https repository URL")

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2:
        raise SourceError("makro_updates_repo must look like https://github.com/<owner>/<repo>")

    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        raise SourceError("makro_updates_repo must look like https://github.com/<owner>/<repo>")

    return f"https://raw.githubusercontent.com/{owner}/{repo}/main"


def _manifest_url(model: str, repo_url: str) -> str:
    raw_base = _raw_base_from_repo_url(repo_url)
    return f"{raw_base}/freedi/{model}/manifest.json"


def fetch_manifest(model: str, repo_url: str = DEFAULT_MAKRO_UPDATES_REPO) -> ModelManifest:
    """Fetch and validate the manifest for a printer model."""

    data = json.loads(_download_text(_manifest_url(model, repo_url)))
    if not isinstance(data, dict):
        raise SourceError("Invalid manifest JSON")

    entries = data.get("macros", [])
    if not isinstance(entries, list):
        raise SourceError("Invalid manifest format: macros must be an array")

    macros: list[ManifestMacro] = []

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise SourceError(f"Invalid manifest entry at index {idx}")

        macro_name = entry.get("macro_name")
        macro_path = entry.get("path")
        if not isinstance(macro_name, str) or not macro_name.strip():
            raise SourceError(f"Invalid macro_name at index {idx}")
        if not isinstance(macro_path, str) or not macro_path.strip():
            raise SourceError(f"Invalid path at index {idx}")

        macros.append(
            ManifestMacro(
                macro_name=macro_name.strip(),
                path=_normalize_repo_path(macro_path),
                version=str(entry.get("version", "")),
                checksum_sha256=str(entry.get("checksum_sha256", "")),
            )
        )

    return ModelManifest(macros=macros)


def fetch_macro_json(
    path_in_repo: str,
    repo_url: str = DEFAULT_MAKRO_UPDATES_REPO,
) -> Dict[str, Any]:
    """Fetch a single macro JSON payload and require an embedded `section_text`."""

    safe_path = _normalize_repo_path(path_in_repo)
    raw_base = _raw_base_from_repo_url(repo_url)
    url = f"{raw_base}/{safe_path}"
    payload = json.loads(_download_text(url))
    if not isinstance(payload, dict):
        raise SourceError(f"Invalid macro JSON for {safe_path}")
    if not isinstance(payload.get("section_text"), str):
        raise SourceError(f"Missing section_text in {safe_path}")
    return payload


def write_temp_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def iter_manifest_macros(manifest: ModelManifest) -> Iterable[ManifestMacro]:
    """Expose manifest entries behind a stable helper for updater iteration."""

    return manifest.macros
