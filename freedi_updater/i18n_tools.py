# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _iter_string_paths(payload: Any, prefix: tuple[str, ...] = ()):
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(key, str):
                yield from _iter_string_paths(value, (*prefix, key))
        return

    if isinstance(payload, str):
        yield prefix, payload


def _build_synced_payload(base_payload: Any, locale_payload: Any, todo_prefix: str) -> Any:
    if isinstance(base_payload, dict):
        locale_obj = locale_payload if isinstance(locale_payload, dict) else {}
        return {
            key: _build_synced_payload(base_value, locale_obj.get(key), todo_prefix)
            for key, base_value in base_payload.items()
        }

    if isinstance(base_payload, str):
        if isinstance(locale_payload, str) and locale_payload:
            return locale_payload
        return f"{todo_prefix}{base_payload}"

    return base_payload


def _path_to_key(path_parts: tuple[str, ...]) -> str:
    return ".".join(path_parts)


def _collect_path_map(payload: dict[str, Any]) -> dict[str, str]:
    return {_path_to_key(parts): value for parts, value in _iter_string_paths(payload)}


def _find_locale_files(locales_dir: Path, base_locale: str) -> tuple[Path, list[Path]]:
    base_path = locales_dir / f"{base_locale}.json"
    if not base_path.exists():
        raise FileNotFoundError(f"Base locale file not found: {base_path}")

    locale_paths = sorted(
        path
        for path in locales_dir.glob("*.json")
        if path.is_file() and path.name != base_path.name
    )
    return base_path, locale_paths


def sync_locales(
    locales_dir: Path,
    base_locale: str,
    todo_prefix: str,
    dry_run: bool,
    fail_on_change: bool,
) -> int:
    base_path, locale_paths = _find_locale_files(locales_dir, base_locale)
    base_payload = _load_json(base_path)
    base_map = _collect_path_map(base_payload)
    base_keys = set(base_map.keys())

    print(f"Base locale: {base_path.name}")
    print(f"Target locales: {', '.join(path.name for path in locale_paths) or '(none)'}")

    changed_files = 0
    for locale_path in locale_paths:
        locale_payload = _load_json(locale_path)
        locale_map_before = _collect_path_map(locale_payload)
        locale_keys_before = set(locale_map_before.keys())

        missing = sorted(base_keys - locale_keys_before)
        stale = sorted(locale_keys_before - base_keys)

        synced = _build_synced_payload(base_payload, locale_payload, todo_prefix)
        locale_map_after = _collect_path_map(synced)

        placeholders = sorted(
            key
            for key, value in locale_map_after.items()
            if value.startswith(todo_prefix)
        )

        has_changed = locale_payload != synced
        if has_changed:
            changed_files += 1
            if not dry_run:
                _write_json(locale_path, synced)

        action = "would update" if dry_run else "updated"
        unchanged_label = "no changes"
        state = action if has_changed else unchanged_label

        print(
            f"- {locale_path.name}: {state}; "
            f"missing={len(missing)} stale={len(stale)} placeholders={len(placeholders)}"
        )

    if dry_run:
        print(f"Dry run complete. {changed_files} file(s) would be updated.")
    else:
        print(f"Sync complete. {changed_files} file(s) updated.")

    if fail_on_change and changed_files > 0:
        print("Locale sync check failed: locale files are out of sync with the base locale.")
        return 1

    return 0


def report_locales(locales_dir: Path, base_locale: str, todo_prefix: str) -> int:
    base_path, locale_paths = _find_locale_files(locales_dir, base_locale)
    base_payload = _load_json(base_path)
    base_map = _collect_path_map(base_payload)
    base_keys = set(base_map.keys())

    print(f"Base locale: {base_path.name}")

    for locale_path in locale_paths:
        locale_payload = _load_json(locale_path)
        locale_map = _collect_path_map(locale_payload)
        locale_keys = set(locale_map.keys())

        missing = sorted(base_keys - locale_keys)
        stale = sorted(locale_keys - base_keys)
        placeholders = sorted(
            key
            for key, value in locale_map.items()
            if value.startswith(todo_prefix)
        )

        print(
            f"\n{locale_path.name}: missing={len(missing)} "
            f"stale={len(stale)} placeholders={len(placeholders)}"
        )

        if missing:
            print("  missing keys:")
            for key in missing:
                print(f"    - {key}")

        if stale:
            print("  stale keys:")
            for key in stale:
                print(f"    - {key}")

        if placeholders:
            print("  placeholder keys:")
            for key in placeholders:
                print(f"    - {key}")

    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync locale JSON files from an English source and report translation gaps.",
    )
    parser.add_argument(
        "--locales-dir",
        default="web/locales",
        type=Path,
        help="Directory containing locale JSON files (default: web/locales)",
    )
    parser.add_argument(
        "--base-locale",
        default="en",
        help="Base locale filename stem (default: en)",
    )
    parser.add_argument(
        "--todo-prefix",
        default="TODO: ",
        help="Prefix used for auto-added untranslated strings (default: 'TODO: ')",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    sync_parser = subparsers.add_parser("sync", help="Sync locale files against the base locale")
    sync_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without writing files",
    )
    sync_parser.add_argument(
        "--fail-on-change",
        action="store_true",
        help="Return exit code 1 when sync would change any file (useful for CI checks)",
    )

    subparsers.add_parser("report", help="Report missing/stale/placeholder translation keys")

    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()

    locales_dir = args.locales_dir
    if args.command == "sync":
        return sync_locales(
            locales_dir,
            args.base_locale,
            args.todo_prefix,
            args.dry_run,
            args.fail_on_change,
        )
    return report_locales(locales_dir, args.base_locale, args.todo_prefix)


if __name__ == "__main__":
    raise SystemExit(main())
