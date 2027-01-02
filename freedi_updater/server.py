# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Small WSGI application serving the UI and JSON API endpoints.

The API intentionally keeps request/response validation close to the route handlers so the
contract is visible in one place for maintainers and test authors.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, TypedDict
from wsgiref.simple_server import make_server
from wsgiref.util import setup_testing_defaults

from .config import default_runtime_paths
from .git_source import SourceError
from .updater import UpdaterService

logger = logging.getLogger(__name__)

service = UpdaterService(default_runtime_paths())
WEB_ROOT = Path(__file__).resolve().parent.parent / "web"

MAX_BODY_BYTES = 256 * 1024
MAX_STATIC_BYTES = 4 * 1024 * 1024


class CleanupDefaults(TypedDict):
    ttl_days: int
    max_bytes: int
    scan_max_entries: int
    scan_ttl_minutes: int


class ConfigPayload(TypedDict):
    cleanup_defaults: CleanupDefaults


class SettingsPayload(TypedDict):
    makro_updates_repo: str
    backup_dir: str


class ApplyUpdate(TypedDict):
    name: str
    action: str


class ErrorPayload(TypedDict):
    error: str


RouteHandler = Callable[[Any, Any], list[bytes]]


@dataclass(frozen=True)
class RouteMatch:
    method: str
    path: str
    handler: RouteHandler


DEFAULT_CLEANUP_DEFAULTS: CleanupDefaults = {
    "ttl_days": 14,
    "max_bytes": 50 * 1024 * 1024,
    "scan_max_entries": 20,
    "scan_ttl_minutes": 30,
}

MOONRAKER_BASE_URL = "http://localhost:7125"

def _read_json_body(environ) -> dict:
    """Read a bounded JSON object request body from the WSGI environment."""

    raw_length = environ.get("CONTENT_LENGTH") or "0"
    try:
        body_len = int(raw_length)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid Content-Length") from exc
    if body_len < 0 or body_len > MAX_BODY_BYTES:
        raise ValueError("Invalid request size")

    body_stream = environ.get("wsgi.input")
    if body_stream is None:
        raise ValueError("Missing request body stream")

    body = body_stream.read(body_len) if body_len else b"{}"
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


def _validate_apply_payload(payload: dict[str, Any]) -> tuple[str, list[ApplyUpdate]]:
    """Validate the apply request shape expected by `UpdaterService.apply`."""

    scan_id = payload.get("scan_id", "")
    if not isinstance(scan_id, str) or not scan_id.strip():
        raise ValueError("scan_id must be a non-empty string")

    updates = payload.get("updates", [])
    if not isinstance(updates, list):
        raise ValueError("updates must be an array")

    allowed_actions = {"update", "add", "skip", "merge"}
    validated_updates: list[ApplyUpdate] = []
    for idx, item in enumerate(updates):
        if not isinstance(item, dict):
            raise ValueError(f"updates[{idx}] must be an object")

        name = item.get("name")
        action = item.get("action")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"updates[{idx}].name must be a non-empty string")
        if not isinstance(action, str) or action not in allowed_actions:
            raise ValueError(f"updates[{idx}].action must be one of: add, merge, skip, update")

        validated_updates.append({"name": name, "action": action})

    return scan_id, validated_updates


def _validate_settings_payload(payload: dict[str, Any]) -> tuple[str, str]:
    repo = payload.get("makro_updates_repo", "")
    backup_dir = payload.get("backup_dir", "")
    if not isinstance(repo, str) or not repo.strip():
        raise ValueError("makro_updates_repo must be a non-empty string")
    if not isinstance(backup_dir, str) or not backup_dir.strip():
        raise ValueError("backup_dir must be a non-empty string")
    return repo.strip(), backup_dir.strip()


def _cleanup_defaults_payload() -> ConfigPayload:
    """Return server-owned defaults that the frontend can reuse safely."""

    return {
        "cleanup_defaults": {
            "ttl_days": DEFAULT_CLEANUP_DEFAULTS["ttl_days"],
            "max_bytes": DEFAULT_CLEANUP_DEFAULTS["max_bytes"],
            "scan_max_entries": DEFAULT_CLEANUP_DEFAULTS["scan_max_entries"],
            "scan_ttl_minutes": DEFAULT_CLEANUP_DEFAULTS["scan_ttl_minutes"],
        }
    }


def _json_response(start_response, status: str, payload: Mapping[str, Any]):
    body = json.dumps(payload).encode("utf-8")
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
    ]
    start_response(status, headers)
    return [body]


def _error_response(start_response, status: str, message: str):
    return _json_response(start_response, status, {"error": message})


def _serve_static_file(start_response, method: str, file_path: Path):
    """Serve a bounded static asset and return an empty body for HEAD requests."""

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


def _handle_status(environ, start_response):
    return _json_response(start_response, "200 OK", service.status())


def _handle_printer_status(environ, start_response):
    """Proxy Moonraker /printer/info and return the printer state."""
    moonraker_url = "http://localhost:7125/printer/info"
    try:
        with urllib.request.urlopen(moonraker_url, timeout=3) as resp:  # noqa: S310
            body = resp.read(65536)
            payload = json.loads(body)
        result = payload.get("result", {})
        return _json_response(
            start_response,
            "200 OK",
            {
                "state": str(result.get("state", "unknown")),
                "state_message": str(result.get("state_message", "")),
            },
        )
    except Exception as exc:
        return _json_response(
            start_response,
            "200 OK",
            {"state": "unknown", "error": str(exc)},
        )


def _get_print_state() -> tuple[str, str | None]:
    """Read Moonraker print state from print_stats.

    Returns a normalized lower-case state and optional error message.
    """

    moonraker_url = f"{MOONRAKER_BASE_URL}/printer/objects/query?print_stats"
    try:
        with urllib.request.urlopen(moonraker_url, timeout=3) as resp:  # noqa: S310
            body = resp.read(65536)
            payload = json.loads(body)

        result = payload.get("result", {})
        status = result.get("status", {})
        print_stats = status.get("print_stats", {})
        state = print_stats.get("state", "unknown")
        if not isinstance(state, str) or not state.strip():
            return "unknown", "Moonraker response did not include a valid print state"
        return state.strip().lower(), None
    except Exception as exc:
        return "unknown", str(exc)


def _handle_klipper_restart(environ, start_response):
    """Restart Klipper only when Moonraker reports a safe print state."""

    print_state, state_error = _get_print_state()
    safe_states = {"standby", "complete", "cancelled", "canceled"}

    if print_state in safe_states:
        restart_url = f"{MOONRAKER_BASE_URL}/printer/restart"
        try:
            request = urllib.request.Request(
                restart_url,
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=3):  # noqa: S310
                pass
            return _json_response(
                start_response,
                "200 OK",
                {"restarted": True, "print_state": print_state},
            )
        except Exception as exc:
            return _json_response(
                start_response,
                "200 OK",
                {
                    "restarted": False,
                    "print_state": print_state,
                    "reason": "moonraker_unreachable",
                    "error": str(exc),
                },
            )

    if state_error:
        return _json_response(
            start_response,
            "200 OK",
            {
                "restarted": False,
                "print_state": print_state,
                "reason": "moonraker_unreachable",
                "error": state_error,
            },
        )

    return _json_response(
        start_response,
        "200 OK",
        {
            "restarted": False,
            "print_state": print_state,
            "reason": "unsafe_state",
        },
    )


def _handle_config(environ, start_response):
    return _json_response(start_response, "200 OK", _cleanup_defaults_payload())


def _handle_backups(environ, start_response):
    return _json_response(start_response, "200 OK", {"backups": service.list_backups()})


def _handle_get_settings(environ, start_response):
    payload: SettingsPayload = {
        "makro_updates_repo": service.get_makro_updates_repo(),
        "backup_dir": service.get_backup_dir(),
    }
    return _json_response(start_response, "200 OK", payload)


def _handle_put_settings(environ, start_response):
    payload = _read_json_body(environ)
    repo, backup_dir = _validate_settings_payload(payload)
    updated = service.set_makro_updates_repo(repo)
    updated_backup_dir = service.set_backup_dir(backup_dir)
    response_payload: SettingsPayload = {
        "makro_updates_repo": updated,
        "backup_dir": updated_backup_dir,
    }
    return _json_response(start_response, "200 OK", response_payload)


def _handle_scan(environ, start_response):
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


def _handle_reset_state_full_scan(environ, start_response):
    scan = service.reset_state_and_scan()
    return _json_response(
        start_response,
        "200 OK",
        {
            "scan_id": scan.scan_id,
            "printer_model": scan.printer_model,
            "modified": scan.modified,
            "new": scan.new,
            "warnings": scan.warnings,
            "state_reset": True,
        },
    )


def _handle_apply(environ, start_response):
    payload = _read_json_body(environ)
    scan_id, updates = _validate_apply_payload(payload)
    result = service.apply(
        scan_id=scan_id,
        updates=[{"name": item["name"], "action": item["action"]} for item in updates],
    )
    return _json_response(start_response, "200 OK", result)


def _handle_cleanup_cache(environ, start_response):
    payload = _read_json_body(environ)
    defaults = DEFAULT_CLEANUP_DEFAULTS
    ttl_days = _get_bounded_int(payload, "ttl_days", defaults["ttl_days"], 1, 365)
    max_bytes = _get_bounded_int(
        payload,
        "max_bytes",
        defaults["max_bytes"],
        1 * 1024 * 1024,
        200 * 1024 * 1024,
    )
    scan_max_entries = _get_bounded_int(
        payload,
        "scan_max_entries",
        defaults["scan_max_entries"],
        1,
        200,
    )
    scan_ttl_minutes = _get_bounded_int(
        payload,
        "scan_ttl_minutes",
        defaults["scan_ttl_minutes"],
        1,
        24 * 60,
    )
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


def _handle_restore_backup(environ, start_response):
    payload = _read_json_body(environ)
    backup_name = payload.get("backup_name", "")
    result = service.restore_backup(backup_name)
    return _json_response(start_response, "200 OK", result)


def _handle_navi_title(environ, start_response):
    """Return the current Mainsail navigation link title with update badge if available."""
    title = service.get_navi_title()
    return _json_response(start_response, "200 OK", {"title": title})


ROUTES = (
    RouteMatch("GET", "/api/status", _handle_status),
    RouteMatch("GET", "/api/printer-status", _handle_printer_status),
    RouteMatch("GET", "/api/config", _handle_config),
    RouteMatch("GET", "/api/settings", _handle_get_settings),
    RouteMatch("PUT", "/api/settings", _handle_put_settings),
    RouteMatch("GET", "/api/backups", _handle_backups),
    RouteMatch("GET", "/api/navi-title", _handle_navi_title),
    RouteMatch("POST", "/api/scan", _handle_scan),
    RouteMatch("POST", "/api/scan/reset-state", _handle_reset_state_full_scan),
    RouteMatch("POST", "/api/apply", _handle_apply),
    RouteMatch("POST", "/api/klipper-restart", _handle_klipper_restart),
    RouteMatch("POST", "/api/cache/cleanup", _handle_cleanup_cache),
    RouteMatch("POST", "/api/backups/restore", _handle_restore_backup),
)


def app(environ, start_response):
    """Route API requests and fall back to serving the embedded web UI."""

    setup_testing_defaults(environ)

    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")

    try:
        for route in ROUTES:
            if method == route.method and path == route.path:
                return route.handler(environ, start_response)

        if method in {"GET", "HEAD"} and not path.startswith("/api/"):
            return _serve_ui(environ, start_response, path, method)

        return _error_response(start_response, "404 Not Found", "not found")

    except ValueError as exc:
        return _error_response(start_response, "400 Bad Request", str(exc))
    except SourceError as exc:
        return _error_response(start_response, "422 Unprocessable Entity", str(exc))
    except Exception:  # pragma: no cover
        logger.exception("Unhandled server error while processing %s %s", method, path)
        return _error_response(start_response, "500 Internal Server Error", "internal server error")


def _perform_startup_scan() -> None:
    """Perform a scan on startup with a 5-second timeout.
    
    If the scan succeeds and finds updates, set the updates_available flag.
    If the scan fails or times out, the flag remains False (fail-safe).
    """
    def scan_with_timeout():
        try:
            logger.info("Starting automatic update scan on service startup...")
            scan_result = service.scan()
            has_updates = bool(scan_result.modified or scan_result.new)
            service.set_updates_available(has_updates)
            if has_updates:
                logger.info(
                    f"Updates available: {len(scan_result.modified)} modified, "
                    f"{len(scan_result.new)} new macros"
                )
            else:
                logger.info("No updates available")
        except Exception as exc:
            logger.warning(f"Startup scan failed (will not show update badge): {exc}")
            service.set_updates_available(False)
        finally:
            # Update navi.json with the current title (with or without badge)
            service.update_navi_json()

    # Run scan in a background thread with a 5-second timeout
    scan_thread = threading.Thread(target=scan_with_timeout, daemon=True)
    scan_thread.start()
    scan_thread.join(timeout=5.0)
    if scan_thread.is_alive():
        logger.warning("Startup scan exceeded 5-second timeout (will not show update badge)")
        service.set_updates_available(False)
        service.update_navi_json()


def run(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Serve the API and the UI on the printer itself.

    Only on 127.0.0.1: the API has no login and can rewrite macros.cfg and restart Klipper,
    so it must not be reachable from the network directly. nginx forwards /freedi-macros/
    from 127.0.0.1 (install.sh), which is the only way in from outside.
    """

    # Perform startup scan to check for available updates
    _perform_startup_scan()
    
    with make_server(host, port, app) as httpd:
        print(f"Serving API on http://{host}:{port}")
        httpd.serve_forever()


if __name__ == "__main__":
    run()
