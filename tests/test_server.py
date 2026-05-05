# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

import io
import json
import unittest
from unittest.mock import patch

from freedi_updater.server import app


class ServerTests(unittest.TestCase):
    def test_root_serves_ui_html(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response)).decode("utf-8")

        self.assertEqual(status["code"], "200 OK")
        self.assertIn("FreeDi Macro Updater", body)

    def test_ui_blocks_path_traversal(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/../secret",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response)).decode("utf-8")

        self.assertEqual(status["code"], "403 Forbidden")
        self.assertIn("Forbidden", body)

    def test_status_endpoint(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/status",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch("freedi_updater.server.service.status", return_value={"ok": True}):
            body = b"".join(app(environ, start_response))

        self.assertEqual(status["code"], "200 OK")
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": True})

    def test_config_endpoint(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/config",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "200 OK")
        self.assertEqual(decoded["cleanup_defaults"]["ttl_days"], 14)
        self.assertEqual(decoded["cleanup_defaults"]["scan_ttl_minutes"], 30)

    def test_get_settings_endpoint(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/settings",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch(
            "freedi_updater.server.service.get_makro_updates_repo",
            return_value="https://github.com/acme/repo",
        ), patch(
            "freedi_updater.server.service.get_backup_dir",
            return_value="/tmp/backups",
        ):
            body = b"".join(app(environ, start_response))

        self.assertEqual(status["code"], "200 OK")
        decoded = json.loads(body.decode("utf-8"))
        self.assertEqual(decoded["makro_updates_repo"], "https://github.com/acme/repo")
        self.assertEqual(decoded["backup_dir"], "/tmp/backups")

    def test_put_settings_endpoint(self):
        payload = json.dumps(
            {
                "makro_updates_repo": "https://github.com/acme/repo",
                "backup_dir": "/tmp/backups",
            }
        ).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "PUT",
            "PATH_INFO": "/api/settings",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch(
            "freedi_updater.server.service.set_makro_updates_repo",
            return_value="https://github.com/acme/repo",
        ) as repo_setter, patch(
            "freedi_updater.server.service.set_backup_dir",
            return_value="/tmp/backups",
        ) as setter:
            body = b"".join(app(environ, start_response))

        self.assertEqual(status["code"], "200 OK")
        repo_setter.assert_called_once_with("https://github.com/acme/repo")
        setter.assert_called_once_with("/tmp/backups")
        decoded = json.loads(body.decode("utf-8"))
        self.assertEqual(decoded["makro_updates_repo"], "https://github.com/acme/repo")
        self.assertEqual(decoded["backup_dir"], "/tmp/backups")

    def test_put_settings_rejects_empty_repo(self):
        payload = json.dumps(
            {"makro_updates_repo": "   ", "backup_dir": "/tmp/backups"}
        ).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "PUT",
            "PATH_INFO": "/api/settings",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "400 Bad Request")
        self.assertIn("makro_updates_repo", decoded["error"])

    def test_put_settings_rejects_empty_backup_dir(self):
        payload = json.dumps(
            {"makro_updates_repo": "https://github.com/acme/repo", "backup_dir": "   "}
        ).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "PUT",
            "PATH_INFO": "/api/settings",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "400 Bad Request")
        self.assertIn("backup_dir", decoded["error"])

    def test_backups_list_endpoint(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/backups",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch(
            "freedi_updater.server.service.list_backups",
            return_value=[{"name": "macros-1.cfg"}],
        ):
            body = b"".join(app(environ, start_response))

        self.assertEqual(status["code"], "200 OK")
        self.assertEqual(json.loads(body.decode("utf-8"))["backups"][0]["name"], "macros-1.cfg")

    def test_restore_backup_endpoint(self):
        payload = json.dumps({"backup_name": "macros-1.cfg"}).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/backups/restore",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch(
            "freedi_updater.server.service.restore_backup",
            return_value={"restored": "macros-1.cfg", "safety_backup": "macros-now.cfg"},
        ):
            body = b"".join(app(environ, start_response))

        self.assertEqual(status["code"], "200 OK")
        decoded = json.loads(body.decode("utf-8"))
        self.assertEqual(decoded["restored"], "macros-1.cfg")

    def test_cache_cleanup_endpoint(self):
        payload = json.dumps({"ttl_days": 1, "max_bytes": 2 * 1024 * 1024}).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/cache/cleanup",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch(
            "freedi_updater.server.service.cleanup_temp_cache",
            return_value={
                "removed_files": 1,
                "removed_dirs": 1,
                "freed_bytes": 5,
                "remaining_bytes": 10,
            },
        ), patch(
            "freedi_updater.server.service.cleanup_scan_cache",
            return_value={"removed": 2, "remaining": 3},
        ):
            body = b"".join(app(environ, start_response))

        self.assertEqual(status["code"], "200 OK")
        decoded = json.loads(body.decode("utf-8"))
        self.assertEqual(decoded["removed_files"], 1)
        self.assertEqual(decoded["scan_removed"], 2)

    def test_cache_cleanup_rejects_invalid_bounds(self):
        payload = json.dumps({"ttl_days": 0}).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/cache/cleanup",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "400 Bad Request")
        self.assertIn("ttl_days", decoded["error"])

    def test_apply_rejects_non_array_updates(self):
        payload = json.dumps({"scan_id": "abc", "updates": {}}).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/apply",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "400 Bad Request")
        self.assertIn("updates", decoded["error"])

    def test_apply_rejects_missing_scan_id(self):
        payload = json.dumps({"updates": []}).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/apply",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "400 Bad Request")
        self.assertIn("scan_id", decoded["error"])

    def test_apply_rejects_invalid_update_action(self):
        payload = json.dumps(
            {
                "scan_id": "abc",
                "updates": [{"name": "PRINT_START", "action": "delete"}],
            }
        ).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/api/apply",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        body = b"".join(app(environ, start_response))
        decoded = json.loads(body.decode("utf-8"))

        self.assertEqual(status["code"], "400 Bad Request")
        self.assertIn("action", decoded["error"])

    def test_unhandled_errors_return_generic_server_message(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/status",
            "wsgi.input": io.BytesIO(b""),
            "CONTENT_LENGTH": "0",
        }
        status = {}

        def start_response(code, headers):
            status["code"] = code
            status["headers"] = headers

        with patch("freedi_updater.server.service.status", side_effect=RuntimeError("boom")):
            body = b"".join(app(environ, start_response))

        decoded = json.loads(body.decode("utf-8"))
        self.assertEqual(status["code"], "500 Internal Server Error")
        self.assertEqual(decoded["error"], "internal server error")


if __name__ == "__main__":
    unittest.main()
