# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from wsgiref.simple_server import make_server
from wsgiref.util import setup_testing_defaults

from .config import default_runtime_paths
from .updater import UpdaterService

service = UpdaterService(default_runtime_paths())
WEB_ROOT = Path(__file__).resolve().parent.parent / "web"

MAX_BODY_BYTES = 256 * 1024
MAX_STATIC_BYTES = 4 * 1024 * 1024


def _read_json_body(environ) -> dict:
    body_len = int(environ.get("CONTENT_LENGTH") or "0")
    if body_len < 0 or body_len > MAX_BODY_BYTES:
        raise ValueError("Invalid request size")
    body = environ["wsgi.input"].read(body_len) if body_len else b"{}"
    try:
        payload = json.loads(body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("Invalid JSON payload") from exc
    if not isinstance(payload, dict):
        raise ValueError("JSON payload must be an object")
    return payload


def _get_bounded_int(payload: dict, key: str, default: int, min_value: int, max_value: int) -> int:
    value = payload.get(key, default)
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be an integer") from exc
    if parsed < min_value or parsed > max_value:
        raise ValueError(f"{key} must be between {min_value} and {max_value}")
    return parsed


def _validate_apply_payload(payload: dict) -> tuple[str, list[dict]]:
    scan_id = payload.get("scan_id", "")
    if not isinstance(scan_id, str) or not scan_id.strip():
        raise ValueError("scan_id must be a non-empty string")

    updates = payload.get("updates", [])
    if not isinstance(updates, list):
        raise ValueError("updates must be an array")

    allowed_actions = {"update", "add"}
    for idx, item in enumerate(updates):
        if not isinstance(item, dict):
            raise ValueError(f"updates[{idx}] must be an object")

        name = item.get("name")
        action = item.get("action")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"updates[{idx}].name must be a non-empty string")
        if not isinstance(action, str) or action not in allowed_actions:
            raise ValueError(f"updates[{idx}].action must be one of: add, update")

    return scan_id, updates


def _json_response(start_response, status: str, payload: dict):
    body = json.dumps(payload).encode("utf-8")
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
    ]
    start_response(status, headers)
    return [body]


def _serve_static_file(start_response, method: str, file_path: Path):
    if not file_path.exists() or not file_path.is_file():
        start_response("404 Not Found", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"Not found"]

    if file_path.stat().st_size > MAX_STATIC_BYTES:
        start_response("413 Payload Too Large", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"File too large"]

    content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    payload = file_path.read_bytes()
    headers = [
        ("Content-Type", content_type),
        ("Content-Length", str(len(payload))),
        ("Cache-Control", "no-store"),
    ]
    start_response("200 OK", headers)
    if method == "HEAD":
        return []
    return [payload]


def _serve_ui(environ, start_response, path: str, method: str):
    request_path = (path or "/").lstrip("/")
    if not request_path:
        request_path = "index.html"

    candidate = (WEB_ROOT / request_path).resolve()
    web_root_resolved = WEB_ROOT.resolve()
    try:
        candidate.relative_to(web_root_resolved)
    except ValueError:
        start_response("403 Forbidden", [("Content-Type", "text/plain; charset=utf-8")])
        return [b"Forbidden"]

    if candidate.is_dir():
        candidate = candidate / "index.html"

    if not candidate.exists() or not candidate.is_file():
        candidate = WEB_ROOT / "index.html"

    return _serve_static_file(start_response, method, candidate)


def app(environ, start_response):
    setup_testing_defaults(environ)

    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")

    try:
        if method == "GET" and path == "/api/status":
            return _json_response(start_response, "200 OK", service.status())

        if method == "GET" and path == "/api/backups":
            return _json_response(start_response, "200 OK", {"backups": service.list_backups()})

        if method == "POST" and path == "/api/scan":
            scan = service.scan()
            return _json_response(
                start_response,
                "200 OK",
                {
                    "scan_id": scan.scan_id,
                    "printer_model": scan.printer_model,
                    "modified": scan.modified,
                    "new": scan.new,
                    "warnings": scan.warnings,
                },
            )

        if method == "POST" and path == "/api/apply":
            payload = _read_json_body(environ)
            scan_id, updates = _validate_apply_payload(payload)
            result = service.apply(
                scan_id=scan_id,
                updates=updates,
            )
            return _json_response(start_response, "200 OK", result)

        if method == "POST" and path == "/api/cache/cleanup":
            payload = _read_json_body(environ)
            ttl_days = _get_bounded_int(payload, "ttl_days", 14, 1, 365)
            max_bytes = _get_bounded_int(
                payload,
                "max_bytes",
                50 * 1024 * 1024,
                1 * 1024 * 1024,
                200 * 1024 * 1024,
            )
            scan_max_entries = _get_bounded_int(payload, "scan_max_entries", 20, 1, 200)
            scan_ttl_minutes = _get_bounded_int(payload, "scan_ttl_minutes", 30, 1, 24 * 60)
            temp_result = service.cleanup_temp_cache(ttl_days=ttl_days, max_bytes=max_bytes)
            scan_result = service.cleanup_scan_cache(
                max_entries=scan_max_entries,
                ttl_minutes=scan_ttl_minutes,
            )
            result = {
                **temp_result,
                "scan_removed": scan_result["removed"],
                "scan_remaining": scan_result["remaining"],
            }
            return _json_response(start_response, "200 OK", result)

        if method == "POST" and path == "/api/backups/restore":
            payload = _read_json_body(environ)
            backup_name = payload.get("backup_name", "")
            result = service.restore_backup(backup_name)
            return _json_response(start_response, "200 OK", result)

        if method in {"GET", "HEAD"} and not path.startswith("/api/"):
            return _serve_ui(environ, start_response, path, method)

        return _json_response(start_response, "404 Not Found", {"error": "not found"})

    except ValueError as exc:
        return _json_response(start_response, "400 Bad Request", {"error": str(exc)})
    except Exception as exc:  # pragma: no cover
        return _json_response(start_response, "500 Internal Server Error", {"error": str(exc)})


def run(host: str = "0.0.0.0", port: int = 8000) -> None:
    with make_server(host, port, app) as httpd:
        print(f"Serving API on http://{host}:{port}")
        httpd.serve_forever()


if __name__ == "__main__":
    run()
