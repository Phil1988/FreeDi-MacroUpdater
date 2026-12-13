# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

import dataclasses
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from freedi_updater.config import (
    DEFAULT_MAKRO_UPDATES_REPO,
    DEFAULT_UPDATE_DIALOG_MACRO,
    RuntimePaths,
    read_backup_dir_from_updater_config,
    read_makro_updates_repo_from_updater_config,
    write_backup_dir_to_updater_config,
    write_makro_updates_repo_to_updater_config,
)
from freedi_updater.git_source import ManifestMacro, ModelManifest
from freedi_updater.updater import ScanResult, UpdaterService


def _checksum(text: str) -> str:
    """Checksum as the macro repo generator writes it."""
    return UpdaterService._sha256(UpdaterService._normalize_macro_text(text))

class UpdaterTests(unittest.TestCase):
    def test_normalize_git_describe_exact_tag(self):
        self.assertEqual(UpdaterService._normalize_git_describe("v1.2.3-0-gabc1234"), "v1.2.3 - 0")

    def test_normalize_git_describe_commit_and_dirty_marker(self):
        self.assertEqual(
            UpdaterService._normalize_git_describe("v1.2.3-4-gAbC1234-dirty"),
            "v1.2.3 - 4",
        )

    def test_detect_app_version_uses_git_describe_output(self):
        with patch(
            "freedi_updater.updater.UpdaterService._find_repo_root",
            return_value=Path("/tmp/repo"),
        ), patch(
            "freedi_updater.updater.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=["git", "describe", "--tags", "--long", "--dirty", "--always"],
                returncode=0,
                stdout="v1.2.3-4-gabc1234-dirty\n",
                stderr="",
            ),
        ):
            self.assertEqual(UpdaterService._detect_app_version(), "v1.2.3 - 4")

    def test_detect_app_version_falls_back_when_git_fails(self):
        with patch(
            "freedi_updater.updater.UpdaterService._find_repo_root",
            return_value=Path("/tmp/repo"),
        ), patch(
            "freedi_updater.updater.subprocess.run",
            side_effect=FileNotFoundError,
        ):
            self.assertEqual(UpdaterService._detect_app_version(), "unknown")

    def test_status_includes_app_version(self):
        with tempfile.TemporaryDirectory() as td, patch(
            "freedi_updater.updater.UpdaterService._detect_app_version",
            return_value="v1.2.3 - 4",
        ):
            temp = Path(td)
            paths = RuntimePaths(
                freedi_cfg=temp / "config" / "freedi.cfg",
                macros_cfg=temp / "config" / "macros.cfg",
                backup_dir=temp / "backups",
                temp_dir=temp / "tmp",
            )
            service = UpdaterService(paths)

            status = service.status()

            self.assertIn("app_version", status)
            self.assertEqual(status["app_version"], "v1.2.3 - 4")

    def test_service_creates_dedicated_config_ini_on_init(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            self.assertTrue(config_path.exists())
            self.assertEqual(service.status()["makro_updates_repo"], DEFAULT_MAKRO_UPDATES_REPO)
            self.assertEqual(
                read_makro_updates_repo_from_updater_config(config_path),
                DEFAULT_MAKRO_UPDATES_REPO,
            )
            self.assertEqual(
                service.status()["backup_dir"],
                read_backup_dir_from_updater_config(config_path),
            )

    def test_service_uses_default_repo_when_freedi_section_missing(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            self.assertEqual(service.status()["makro_updates_repo"], DEFAULT_MAKRO_UPDATES_REPO)
            self.assertNotIn("makro_updates_repo:", freedi_cfg.read_text(encoding="utf-8"))

    def test_service_leaves_freedi_cfg_untouched_on_init(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            content = freedi_cfg.read_text(encoding="utf-8")
            self.assertEqual(content, "[freedi]\nprinter_model: q1_pro\n")
            self.assertNotIn(DEFAULT_UPDATE_DIALOG_MACRO, content)

    def test_scan_uses_configured_makro_updates_repo(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")
            write_makro_updates_repo_to_updater_config(config_path, "https://github.com/acme/repo")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            manifest = ModelManifest(macros=[])
            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest) as fetch:
                service.scan()

            fetch.assert_called_once_with("q1_pro", "https://github.com/acme/repo")

    def test_set_makro_updates_repo_updates_runtime_and_config(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            updated = service.set_makro_updates_repo("https://github.com/acme/updated")

            self.assertEqual(updated, "https://github.com/acme/updated")
            self.assertEqual(service.get_makro_updates_repo(), "https://github.com/acme/updated")
            self.assertEqual(
                read_makro_updates_repo_from_updater_config(config_path),
                "https://github.com/acme/updated",
            )

    def test_set_makro_updates_repo_surfaces_filesystem_error(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            with patch(
                "freedi_updater.updater.write_makro_updates_repo_to_updater_config",
                side_effect=OSError("read-only file system"),
            ):
                with self.assertRaisesRegex(ValueError, "Could not persist settings"):
                    service.set_makro_updates_repo("https://github.com/acme/updated")

    def test_set_backup_dir_updates_runtime_and_config(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            updated = service.set_backup_dir(str(temp / "custom-backups"))

            self.assertEqual(updated, str((temp / "custom-backups")))
            self.assertEqual(service.get_backup_dir(), str((temp / "custom-backups")))
            self.assertEqual(
                read_backup_dir_from_updater_config(config_path),
                str((temp / "custom-backups")),
            )

    def test_set_backup_dir_surfaces_filesystem_error(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"
            freedi_cfg = cfg_dir / "freedi.cfg"
            freedi_cfg.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            with patch(
                "freedi_updater.updater.write_backup_dir_to_updater_config",
                side_effect=OSError("read-only file system"),
            ):
                with self.assertRaisesRegex(ValueError, "Could not persist settings"):
                    service.set_backup_dir(str(temp / "custom-backups"))

    def test_list_backups_uses_configured_backup_dir(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            config_dir = temp / "app-config"
            config_path = config_dir / "config.ini"
            configured_backup_dir = temp / "configured-backups"
            configured_backup_dir.mkdir(parents=True)
            (configured_backup_dir / "macros-20260505-000000.cfg").write_text(
                "content",
                encoding="utf-8",
            )
            write_backup_dir_to_updater_config(config_path, str(configured_backup_dir))

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=cfg_dir / "freedi.cfg",
                    macros_cfg=cfg_dir / "macros.cfg",
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_path,
                )
            )

            backups = service.list_backups()

            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0]["name"], "macros-20260505-000000.cfg")

    def test_scan_returns_modified_and_new(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            payloads = {
                "freedi/q1_pro/PRINT_START.macro": {
                    "section_text": "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 Updated\n"
                },
                "freedi/q1_pro/BEEP.macro": {
                    "section_text": "[gcode_macro BEEP]\ngcode:\n  M300\n"
                },
            }

            print_start_checksum = service._sha256(
                service._normalize_macro_text(payloads["freedi/q1_pro/PRINT_START.macro"]["section_text"])
            )
            beep_checksum = service._sha256(
                service._normalize_macro_text(payloads["freedi/q1_pro/BEEP.macro"]["section_text"])
            )
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-03",
                        checksum_sha256=print_start_checksum,
                    ),
                    ManifestMacro(
                        macro_name="BEEP",
                        path="freedi/q1_pro/BEEP.macro",
                        version="2026-05-03",
                        checksum_sha256=beep_checksum,
                    ),
                ]
            )

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                side_effect=lambda path, _repo: payloads[path],
            ):
                scan = service.scan()

            self.assertEqual(len(scan.modified), 1)
            self.assertEqual(len(scan.new), 1)

    def test_scan_skips_macro_on_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="BEEP",
                        path="freedi/q1_pro/BEEP.macro",
                        version="2026-05-03",
                        checksum_sha256="does-not-match",
                    )
                ]
            )

            payload = {"section_text": "[gcode_macro BEEP]\ngcode:\n  M300\n"}

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json", return_value=payload
            ):
                scan = service.scan()

            self.assertEqual(len(scan.new), 0)
            self.assertEqual(len(scan.warnings), 1)
            self.assertEqual(scan.warnings[0]["reason"], "checksum_mismatch")

    def test_scan_accepts_macro_when_checksum_matches_normalized_section(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            section_text = "[gcode_macro BEEP]\ngcode:\n  M300\n"
            checksum = service._sha256(service._normalize_macro_text(section_text))
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="BEEP",
                        path="freedi/q1_pro/BEEP.macro",
                        version="2026-05-03",
                        checksum_sha256=checksum,
                    )
                ]
            )

            payload = {"section_text": section_text}

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json", return_value=payload
            ):
                scan = service.scan()

            self.assertEqual(len(scan.new), 1)
            self.assertEqual(len(scan.warnings), 0)

    def test_scan_reuses_cached_download_when_manifest_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            payload = {
                "section_text": "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 Updated\n"
            }
            checksum = service._sha256(service._normalize_macro_text(payload["section_text"]))
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-03",
                        checksum_sha256=checksum,
                    )
                ]
            )

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json", return_value=payload
            ) as fetch_remote:
                service.scan()
                self.assertEqual(fetch_remote.call_count, 1)

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                side_effect=AssertionError("network should not be used"),
            ):
                second = service.scan()

            self.assertEqual(len(second.modified), 1)

    def test_scan_ignores_comment_only_changes(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "# local comment should be ignored for compare\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "macros": {
                            "PRINT_START": {
                                "installed_version": "2026-05-03",
                                "skipped_version": "",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            section_text = (
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
            )
            checksum = service._sha256(service._normalize_macro_text(section_text))
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-03",
                        checksum_sha256=checksum,
                    )
                ]
            )

            payload = {"section_text": section_text}

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json", return_value=payload
            ):
                scan = service.scan()

            self.assertEqual(len(scan.modified), 0)

    def test_scan_auto_updates_state_for_version_only_change(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "macros": {
                            "PRINT_START": {
                                "installed_version": "2026-05-01",
                                "skipped_version": "2026-05-08",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            section_text = (
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
            )
            checksum = service._sha256(service._normalize_macro_text(section_text))
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-09",
                        checksum_sha256=checksum,
                    )
                ]
            )

            payload = {"section_text": section_text}

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json", return_value=payload
            ):
                scan = service.scan()

            self.assertEqual(len(scan.modified), 0)
            self.assertEqual(len(scan.new), 0)

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(
                saved["macros"]["PRINT_START"]["installed_version"],
                "2026-05-09",
            )
            self.assertEqual(
                saved["macros"]["PRINT_START"]["skipped_version"],
                "",
            )

    def test_scan_detects_local_manual_change_even_when_version_matches(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            local_section = (
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
                "  M117 local tweak\n"
            )
            macros_cfg.write_text(local_section, encoding="utf-8")

            stored_checksum = "not-the-local-checksum"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "macros": {
                            "PRINT_START": {
                                "installed_version": "2026-05-09",
                                "skipped_version": "",
                                "installed_checksum_sha256": stored_checksum,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            remote_section = (
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
            )
            checksum = service._sha256(service._normalize_macro_text(remote_section))
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-09",
                        checksum_sha256=checksum,
                    )
                ]
            )

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                return_value={"section_text": remote_section},
            ):
                scan = service.scan()

            self.assertEqual(len(scan.modified), 1)
            self.assertEqual(scan.modified[0]["name"], "PRINT_START")
            self.assertTrue(scan.modified[0]["local_modified"])

    def _scan_once(
        self, local_section: str, remote_section: str, previous: tuple[str, ...] | None
    ) -> ScanResult:
        with tempfile.TemporaryDirectory() as td:
            service, _ = self._service_with(Path(td), local_section)
            checksum = service._sha256(service._normalize_macro_text(remote_section))
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2027-01-05",
                        checksum_sha256=checksum,
                        previous_checksums=previous,
                    )
                ]
            )
            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                return_value={"section_text": remote_section},
            ):
                return service.scan()

    def test_scan_without_state_reports_own_edit_as_local_modified(self):
        old = "[gcode_macro PRINT_START]\ngcode:\n  G28\n"
        own = "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 mine\n"
        new = "[gcode_macro PRINT_START]\ngcode:\n  G28\n  BED_MESH_CALIBRATE\n"
        old_checksum = UpdaterService._sha256(UpdaterService._normalize_macro_text(old))

        scan = self._scan_once(own, new, (old_checksum,))

        self.assertEqual(len(scan.modified), 1)
        self.assertTrue(scan.modified[0]["local_modified"])

    def test_scan_without_state_offers_old_official_text_as_plain_update(self):
        old = "[gcode_macro PRINT_START]\ngcode:\n  G28\n"
        new = "[gcode_macro PRINT_START]\ngcode:\n  G28\n  BED_MESH_CALIBRATE\n"
        old_checksum = UpdaterService._sha256(UpdaterService._normalize_macro_text(old))

        scan = self._scan_once(old, new, (old_checksum,))

        self.assertEqual(len(scan.modified), 1)
        self.assertFalse(scan.modified[0]["local_modified"])

    def test_scan_with_empty_official_list_still_detects_own_edit(self):
        own = "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 mine\n"
        shipped = "[gcode_macro PRINT_START]\ngcode:\n  G28\n"

        scan = self._scan_once(own, shipped, ())

        self.assertTrue(scan.modified[0]["local_modified"])

    def test_scan_with_manifest_without_official_list_keeps_old_behaviour(self):
        own = "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 mine\n"
        shipped = "[gcode_macro PRINT_START]\ngcode:\n  G28\n"

        scan = self._scan_once(own, shipped, None)

        self.assertFalse(scan.modified[0]["local_modified"])

    def _scan_min_freedi(self, installed: str | None, min_freedi: str) -> ScanResult:
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            service, _ = self._service_with(temp, "[gcode_macro PRINT_START]\ngcode:\n  G28\n")
            version_file = temp / "FreeDi" / "FreeDiLCD" / "VERSION"
            if installed is not None:
                version_file.parent.mkdir(parents=True)
                version_file.write_text(installed + "\n", encoding="utf-8")
            service.paths = dataclasses.replace(service.paths, freedi_version_file=version_file)
            remote = "[gcode_macro PRINT_START]\ngcode:\n  G28\n  _FREEDI_MMU_PRINT_START\n"
            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-12-12",
                        checksum_sha256=_checksum(remote),
                        min_freedi=min_freedi,
                    )
                ]
            )
            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                return_value={"section_text": remote},
            ) as fetch:
                scan = service.scan()
            if scan.warnings:
                fetch.assert_not_called()
            return scan

    def test_scan_holds_back_macro_for_freedi_without_version_file(self):
        scan = self._scan_min_freedi(None, "3.00")

        self.assertEqual(scan.modified, [])
        self.assertEqual(scan.warnings[0]["reason"], "needs_freedi")
        self.assertEqual(scan.warnings[0]["min_freedi"], "3.00")

    def test_scan_offers_macro_when_freedi_is_new_enough(self):
        scan = self._scan_min_freedi("v3.00", "3.00")

        self.assertEqual(scan.warnings, [])
        self.assertEqual(scan.modified[0]["name"], "PRINT_START")

    def test_scan_holds_back_macro_for_older_freedi(self):
        scan = self._scan_min_freedi("v3.00", "3.01")

        self.assertEqual(scan.modified, [])
        self.assertEqual(scan.warnings[0]["reason"], "needs_freedi")

    def test_scan_without_min_freedi_offers_to_every_freedi(self):
        scan = self._scan_min_freedi(None, "")

        self.assertEqual(len(scan.modified), 1)

    def test_scan_marks_comment_only_local_edits_as_local_modified(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")

            remote_section = (
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
            )
            local_comment_edited = (
                "[gcode_macro PRINT_START]\n"
                "# local operator note\n"
                "gcode:\n"
                "  G28\n"
            )
            macros_cfg.write_text(local_comment_edited, encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            installed_checksum = service._sha256(service._normalize_macro_text(remote_section))
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "macros": {
                            "PRINT_START": {
                                "installed_version": "2026-05-09",
                                "skipped_version": "",
                                "installed_checksum_sha256": installed_checksum,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-09",
                        checksum_sha256=installed_checksum,
                    )
                ]
            )

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                return_value={"section_text": remote_section},
            ):
                scan = service.scan()

            self.assertEqual(len(scan.modified), 1)
            self.assertEqual(scan.modified[0]["name"], "PRINT_START")
            self.assertTrue(scan.modified[0]["local_modified"])

    def test_apply_persists_installed_checksum_for_updated_macro(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            new_section = (
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
                "  M117 Updated\n"
            )
            expected_checksum = service._sha256(service._normalize_macro_text(new_section))

            scan_id = "scan-checksum"
            service._scan_cache[scan_id] = {
                "created_at": time.time(),
                "sections": {"PRINT_START": new_section},
                "versions": {"PRINT_START": "2026-05-10"},
            }

            result = service.apply(scan_id, [{"name": "PRINT_START", "action": "update"}])

            self.assertEqual(result["applied"], 1)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["macros"]["PRINT_START"]["installed_version"], "2026-05-10")
            self.assertEqual(
                saved["macros"]["PRINT_START"]["installed_checksum_sha256"],
                expected_checksum,
            )

    def test_reset_state_and_scan_clears_macro_state_before_scan(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "macros": {
                            "BEEP": {
                                "installed_version": "2026-05-08",
                                "skipped_version": "",
                                "installed_checksum_sha256": "abc",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            with patch.object(
                service,
                "scan",
                return_value=ScanResult(
                    scan_id="1",
                    printer_model="q1_pro",
                    modified=[],
                    new=[],
                    warnings=[],
                ),
            ) as scan_call:
                service.reset_state_and_scan()

            scan_call.assert_called_once()
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(payload.get("macros"), {})

    def test_apply_preserves_local_comment_lines(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "# keep this local comment\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            scan_id = "scan-1"
            service._scan_cache[scan_id] = {
                "created_at": time.time(),
                "sections": {
                    "PRINT_START": "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 Updated\n",
                },
                "versions": {"PRINT_START": "2026-05-10"},
            }

            result = service.apply(scan_id, [{"name": "PRINT_START", "action": "update"}])

            self.assertEqual(result["applied"], 1)
            updated = macros_cfg.read_text(encoding="utf-8")
            self.assertIn("# keep this local comment", updated)
            self.assertIn("M117 Updated", updated)

    def test_apply_replaces_macro_in_place_and_leaves_blank_line_before_next_macro(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n"
                "[gcode_macro PRINT_END]\n"
                "gcode:\n"
                "  M84\n",
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            scan_id = "scan-1"
            service._scan_cache[scan_id] = {
                "created_at": time.time(),
                "sections": {
                    "PRINT_START": "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 Updated\n",
                },
                "versions": {"PRINT_START": "2026-05-10"},
            }

            result = service.apply(scan_id, [{"name": "PRINT_START", "action": "update"}])

            self.assertEqual(result["applied"], 1)
            updated = macros_cfg.read_text(encoding="utf-8")
            self.assertLess(
                updated.index("[gcode_macro PRINT_START]"),
                updated.index("[gcode_macro PRINT_END]"),
            )
            self.assertIn("M117 Updated\n\n[gcode_macro PRINT_END]", updated)

    def _service_with(self, temp: Path, content: str) -> tuple[UpdaterService, Path]:
        cfg_dir = temp / "config"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "freedi.cfg").write_text("printer_model: q1_pro\n", encoding="utf-8")
        macros_cfg = cfg_dir / "macros.cfg"
        macros_cfg.write_text(content, encoding="utf-8")
        service = UpdaterService(
            RuntimePaths(
                freedi_cfg=cfg_dir / "freedi.cfg",
                macros_cfg=macros_cfg,
                backup_dir=temp / "backups",
                temp_dir=temp / "tmp",
            )
        )
        return service, macros_cfg

    def test_apply_replaces_delayed_gcode_in_place_instead_of_appending_it(self):
        with tempfile.TemporaryDirectory() as td:
            service, macros_cfg = self._service_with(
                Path(td),
                "[delayed_gcode LOOP]\n"
                "initial_duration: 1\n"
                "gcode:\n"
                "  M117 old\n",
            )
            key = "delayed_gcode LOOP"
            service._scan_cache["scan-1"] = {
                "created_at": time.time(),
                "sections": {
                    key: "[delayed_gcode LOOP]\ninitial_duration: 1\ngcode:\n  M117 new\n"
                },
                "versions": {key: "2026-12-12"},
            }

            service.apply("scan-1", [{"name": key, "action": "update"}])

            updated = macros_cfg.read_text(encoding="utf-8")
            self.assertEqual(updated.count("[delayed_gcode LOOP]"), 1)
            self.assertIn("M117 new", updated)
            self.assertNotIn("M117 old", updated)

    def test_apply_moves_the_comment_with_its_own_macro(self):
        with tempfile.TemporaryDirectory() as td:
            service, macros_cfg = self._service_with(
                Path(td),
                "# Unconditional stop\n"
                "[gcode_macro M0]\n"
                "gcode:\n"
                "  PAUSE\n"
                "\n"
                "# Pause SD print\n"
                "[gcode_macro M25]\n"
                "gcode:\n"
                "  PAUSE\n",
            )
            service._scan_cache["scan-1"] = {
                "created_at": time.time(),
                "sections": {"M0": "# Unconditional stop\n[gcode_macro M0]\ngcode:\n  M400\n"},
                "versions": {"M0": "2026-12-12"},
            }

            service.apply("scan-1", [{"name": "M0", "action": "update"}])

            self.assertEqual(
                macros_cfg.read_text(encoding="utf-8"),
                "# Unconditional stop\n"
                "[gcode_macro M0]\n"
                "gcode:\n"
                "  M400\n"
                "\n"
                "# Pause SD print\n"
                "[gcode_macro M25]\n"
                "gcode:\n"
                "  PAUSE\n",
            )

    def test_apply_writes_only_macros_cfg_and_its_backup(self):
        """Includes (Happy Hare's mmu/ files, printer.cfg) are never written.

        Happy Hare's own config comes with FreeDi releases only; an update through this tool
        must not reach it even when macros.cfg includes it. (The Mainsail link .theme/navi.json
        is no Klipper config and not part of this check.)
        """

        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            service, macros_cfg = self._service_with(
                temp,
                "[include mmu/base/*.cfg]\n"
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
            )
            cfg_dir = macros_cfg.parent
            (cfg_dir / "mmu" / "base").mkdir(parents=True)
            mmu_cfg = cfg_dir / "mmu" / "base" / "mmu_macro_vars.cfg"
            mmu_cfg.write_text("[gcode_macro PRINT_START]\ngcode:\n  MMU\n", encoding="utf-8")
            printer_cfg = cfg_dir / "printer.cfg"
            printer_cfg.write_text("[include macros.cfg]\n", encoding="utf-8")
            before = {p: p.read_bytes() for p in cfg_dir.rglob("*.cfg")}
            service._scan_cache["scan-1"] = {
                "created_at": time.time(),
                "sections": {"PRINT_START": "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M400\n"},
                "versions": {"PRINT_START": "2026-12-12"},
            }

            service.apply("scan-1", [{"name": "PRINT_START", "action": "update"}])

            after = {p: p.read_bytes() for p in cfg_dir.rglob("*.cfg")}
            changed = {p for p in after if before.get(p) != after[p]}
            self.assertEqual(changed, {macros_cfg})
            self.assertIn("[include mmu/base/*.cfg]", macros_cfg.read_text(encoding="utf-8"))

    def test_apply_updates_file_and_creates_backup(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text(
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            scan_id = "scan-1"
            service._scan_cache[scan_id] = {
                "created_at": time.time(),
                "sections": {
                    "PRINT_START": "[gcode_macro PRINT_START]\ngcode:\n  G28\n  M117 Updated\n",
                    "BEEP": "[gcode_macro BEEP]\ngcode:\n  M300\n",
                },
                "versions": {"PRINT_START": "2026-05-10", "BEEP": "2026-05-10"},
            }

            result = service.apply(
                scan_id,
                [{"name": "PRINT_START", "action": "update"}, {"name": "BEEP", "action": "add"}],
            )

            self.assertEqual(result["applied"], 2)
            updated = macros_cfg.read_text(encoding="utf-8")
            self.assertIn("M117 Updated", updated)
            self.assertIn("[gcode_macro BEEP]", updated)
            self.assertTrue(Path(result["backup"]).exists())

    def test_scan_skips_download_for_installed_or_skipped_versions(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                '{\n'
                '  "macros": {\n'
                '    "BEEP": {"installed_version": "2026-05-08", "skipped_version": ""},\n'
                '    "PRINT_START": {"installed_version": "", "skipped_version": "2026-05-08"}\n'
                '  }\n'
                '}\n',
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            manifest = ModelManifest(
                macros=[
                    ManifestMacro(
                        macro_name="BEEP",
                        path="freedi/q1_pro/BEEP.macro",
                        version="2026-05-08",
                        checksum_sha256="0" * 64,
                    ),
                    ManifestMacro(
                        macro_name="PRINT_START",
                        path="freedi/q1_pro/PRINT_START.macro",
                        version="2026-05-08",
                        checksum_sha256="0" * 64,
                    ),
                    ManifestMacro(
                        macro_name="M900",
                        path="freedi/q1_pro/M900.macro",
                        version="2026-05-08",
                        checksum_sha256=_checksum("[gcode_macro M900]\ngcode:\n  M900\n"),
                    ),
                ]
            )

            with patch("freedi_updater.updater.fetch_manifest", return_value=manifest), patch(
                "freedi_updater.updater.fetch_macro_json",
                return_value={"section_text": "[gcode_macro M900]\ngcode:\n  M900\n"},
            ) as fetch_remote:
                scan = service.scan()

            self.assertEqual(fetch_remote.call_count, 1)
            self.assertEqual(scan.new[0]["name"], "M900")

    def test_apply_skip_marks_version_in_macro_state(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            scan_id = "scan-skip"
            service._scan_cache[scan_id] = {
                "created_at": time.time(),
                "sections": {"BEEP": "[gcode_macro BEEP]\ngcode:\n  M300\n"},
                "versions": {"BEEP": "2026-05-08"},
            }

            result = service.apply(scan_id, [{"name": "BEEP", "action": "skip"}])

            self.assertEqual(result["applied"], 0)
            self.assertEqual(result["skipped"], 1)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["macros"]["BEEP"]["skipped_version"], "2026-05-08")

    def test_apply_install_updates_installed_version_and_clears_skip(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            state_path = temp / "state" / "macro_state.json"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                '{"macros": {"BEEP": {"installed_version": "", "skipped_version": "2026-05-08"}}}',
                encoding="utf-8",
            )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                    macro_state_file=state_path,
                )
            )

            scan_id = "scan-install"
            service._scan_cache[scan_id] = {
                "created_at": time.time(),
                "sections": {"BEEP": "[gcode_macro BEEP]\ngcode:\n  M300\n"},
                "versions": {"BEEP": "2026-05-08"},
            }

            result = service.apply(scan_id, [{"name": "BEEP", "action": "add"}])

            self.assertEqual(result["applied"], 1)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["macros"]["BEEP"]["installed_version"], "2026-05-08")
            self.assertEqual(saved["macros"]["BEEP"]["skipped_version"], "")

    def test_cleanup_temp_cache_removes_old_files(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            stale_dir = temp / "tmp" / "q1_pro"
            stale_dir.mkdir(parents=True)
            stale_file = stale_dir / "old.json"
            stale_file.write_text("{}", encoding="utf-8")

            old_time = time.time() - (20 * 24 * 60 * 60)
            os.utime(stale_file, (old_time, old_time))

            result = service.cleanup_temp_cache(ttl_days=14, max_bytes=1024)

            self.assertGreaterEqual(result["removed_files"], 1)
            self.assertFalse(stale_file.exists())

    def test_cleanup_temp_cache_prunes_oldest_files_to_fit_size_limit(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            cache_dir = temp / "tmp" / "q1_pro"
            cache_dir.mkdir(parents=True)
            oldest = cache_dir / "one.json"
            middle = cache_dir / "two.json"
            newest = cache_dir / "three.json"

            oldest.write_text("1" * 10, encoding="utf-8")
            middle.write_text("2" * 10, encoding="utf-8")
            newest.write_text("3" * 10, encoding="utf-8")

            now = time.time()
            os.utime(oldest, (now - 30, now - 30))
            os.utime(middle, (now - 20, now - 20))
            os.utime(newest, (now - 10, now - 10))

            result = service.cleanup_temp_cache(ttl_days=14, max_bytes=20)

            self.assertEqual(result["removed_files"], 1)
            self.assertLessEqual(result["remaining_bytes"], 20)
            self.assertFalse(oldest.exists())
            self.assertTrue(middle.exists())
            self.assertTrue(newest.exists())

    def test_cleanup_scan_cache_prunes_old_entries(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=temp / "backups",
                    temp_dir=temp / "tmp",
                )
            )

            now = time.time()
            service._scan_cache = {
                "old": {"created_at": now - 7200, "sections": {}, "versions": {}},
                "new": {"created_at": now, "sections": {}, "versions": {}},
            }

            result = service.cleanup_scan_cache(max_entries=10, ttl_minutes=30)
            self.assertEqual(result["removed"], 1)
            self.assertIn("new", service._scan_cache)
            self.assertNotIn("old", service._scan_cache)

    def test_list_backups_sorted_newest_first(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            backup_dir = temp / "backups"
            backup_dir.mkdir(parents=True)
            config_dir = temp / "updater_config"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            (backup_dir / "macros-20260101-010101.cfg").write_text("a", encoding="utf-8")
            (backup_dir / "macros-20260101-010102.cfg").write_text("b", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=backup_dir,
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_dir / "config.ini",
                )
            )

            backups = service.list_backups()
            self.assertEqual(backups[0]["name"], "macros-20260101-010102.cfg")
            self.assertEqual(backups[1]["name"], "macros-20260101-010101.cfg")

    def test_restore_backup_restores_file_and_creates_safety_backup(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            backup_dir = temp / "backups"
            backup_dir.mkdir(parents=True)
            config_dir = temp / "updater_config"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("current", encoding="utf-8")

            restore_name = "macros-20260101-010101.cfg"
            (backup_dir / restore_name).write_text("restored", encoding="utf-8")

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=backup_dir,
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_dir / "config.ini",
                )
            )

            result = service.restore_backup(restore_name)

            self.assertEqual(result["restored"], restore_name)
            self.assertIn("safety_backup", result)
            self.assertEqual(macros_cfg.read_text(encoding="utf-8"), "restored")
            self.assertTrue(Path(result["safety_backup"]).exists())

    def test_create_backup_keeps_only_five_newest_backups(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            cfg_dir = temp / "config"
            cfg_dir.mkdir(parents=True)
            backup_dir = temp / "backups"
            backup_dir.mkdir(parents=True)
            config_dir = temp / "updater_config"

            freedi_cfg = cfg_dir / "freedi.cfg"
            macros_cfg = cfg_dir / "macros.cfg"
            freedi_cfg.write_text("printer_model: q1_pro\n", encoding="utf-8")
            macros_cfg.write_text("", encoding="utf-8")

            for idx in range(6):
                (backup_dir / f"macros-20260101-01010{idx}.cfg").write_text(
                    str(idx),
                    encoding="utf-8",
                )

            service = UpdaterService(
                RuntimePaths(
                    freedi_cfg=freedi_cfg,
                    macros_cfg=macros_cfg,
                    backup_dir=backup_dir,
                    temp_dir=temp / "tmp",
                    config_dir=config_dir,
                    macro_updater_config=config_dir / "config.ini",
                )
            )

            created = Path(service._create_backup("new content"))

            remaining = sorted(
                (path.name for path in backup_dir.glob("macros-*.cfg")),
                reverse=True,
            )
            self.assertEqual(len(remaining), 5)
            self.assertIn(created.name, remaining)
            self.assertNotIn("macros-20260101-010100.cfg", remaining)
            self.assertNotIn("macros-20260101-010101.cfg", remaining)

    def test_atomic_write_cleans_up_temp_file_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as td:
            output_path = Path(td) / "macros.cfg"

            with patch("pathlib.Path.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    UpdaterService._atomic_write(output_path, "new content")

            self.assertFalse(output_path.exists())
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_backup_dir_created_on_fresh_install_even_if_config_read_fails(self):
        """Regression test: backup dir should exist even if config file operations fail.
        
        On fresh install, the config file might fail to be created/read, but we should
        still ensure the backup directory exists so that backup operations work.
        """
        with tempfile.TemporaryDirectory() as td:
            config_dir = Path(td) / ".config" / "macro_updater"
            backup_dir = config_dir / "backups"
            
            paths = RuntimePaths(
                freedi_cfg=Path(td) / "freedi.cfg",
                macros_cfg=Path(td) / "macros.cfg",
                backup_dir=backup_dir,
                temp_dir=Path(td) / "tmp",
                config_dir=config_dir,
                macro_updater_config=config_dir / "config.ini",
            )
            
            # Create freedi.cfg so ensure_update_dialog_macro doesn't fail
            paths.freedi_cfg.write_text("[freedi]\n")
            
            # Simulate config file read failure by mocking read_updater_config_values to throw
            with patch(
                "freedi_updater.updater.read_updater_config_values",
                side_effect=OSError("Permission denied"),
            ):
                # Initialize service - should handle config read failure gracefully
                service = UpdaterService(paths)
                
                # Backup dir should exist even though config read failed
                self.assertTrue(config_dir.exists(), "Config directory should exist")
                
                # Try to create a backup - should succeed now
                backup_path = service._create_backup("test content")
                self.assertTrue(Path(backup_path).exists(), "Backup file should be created")
                self.assertEqual(
                    Path(backup_path).read_text(encoding="utf-8"),
                    "test content",
                )


if __name__ == "__main__":
    unittest.main()
