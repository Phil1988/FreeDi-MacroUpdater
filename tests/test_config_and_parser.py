# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

import tempfile
import unittest
from pathlib import Path

from freedi_updater.config import (
    DEFAULT_MAKRO_UPDATES_REPO,
    DEFAULT_UPDATE_DIALOG_MACRO,
    default_backup_dir,
    ensure_macro_updater_config_file,
    ensure_makro_updates_repo_entry,
    ensure_update_dialog_macro,
    extract_makro_updates_repo,
    extract_printer_model,
    parse_freedi_version,
    read_backup_dir_from_updater_config,
    read_freedi_version,
    read_makro_updates_repo,
    read_makro_updates_repo_from_updater_config,
    read_printer_model,
    write_backup_dir_to_updater_config,
    write_makro_updates_repo_to_updater_config,
)
from freedi_updater.macro_parser import macro_key, parse_macros_from_cfg


class ConfigAndParserTests(unittest.TestCase):
    def test_extract_printer_model(self):
        cfg = "# comment\nprinter_model: q1_pro\n"
        self.assertEqual(extract_printer_model(cfg), "q1_pro")

    def test_read_printer_model(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text("printer_model: x-max3\n", encoding="utf-8")
            self.assertEqual(read_printer_model(path), "x-max3")

    def test_extract_makro_updates_repo(self):
        cfg = "printer_model: q1_pro\nmakro_updates_repo: https://github.com/acme/repo\n"
        self.assertEqual(extract_makro_updates_repo(cfg), "https://github.com/acme/repo")

    def test_extract_makro_updates_repo_uses_default_when_missing(self):
        cfg = "printer_model: q1_pro\n"
        self.assertEqual(extract_makro_updates_repo(cfg), DEFAULT_MAKRO_UPDATES_REPO)

    def test_read_makro_updates_repo(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text(
                "printer_model: x-max3\n"
                "makro_updates_repo: https://github.com/acme/repo\n",
                encoding="utf-8",
            )
            self.assertEqual(read_makro_updates_repo(path), "https://github.com/acme/repo")

    def test_ensure_makro_updates_repo_entry_inserts_into_freedi_section(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text(
                "[freedi]\n"
                "printer_model: q1_pro\n"
                "\n"
                "[gcode_macro PRINT_START]\n"
                "gcode:\n"
                "  G28\n",
                encoding="utf-8",
            )

            changed = ensure_makro_updates_repo_entry(path)

            self.assertTrue(changed)
            updated_lines = path.read_text(encoding="utf-8").splitlines()
            repo_line = f"makro_updates_repo: {DEFAULT_MAKRO_UPDATES_REPO}"
            self.assertIn(repo_line, updated_lines)
            self.assertLess(
                updated_lines.index(repo_line),
                updated_lines.index("[gcode_macro PRINT_START]"),
            )

    def test_ensure_makro_updates_repo_entry_inserts_when_freedi_section_is_last(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            changed = ensure_makro_updates_repo_entry(path)

            self.assertTrue(changed)
            updated_lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                updated_lines,
                [
                    "[freedi]",
                    "printer_model: q1_pro",
                    f"makro_updates_repo: {DEFAULT_MAKRO_UPDATES_REPO}",
                ],
            )

    def test_ensure_makro_updates_repo_entry_warns_and_skips_without_freedi_section(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            original = "printer_model: q1_pro\n"
            path.write_text(original, encoding="utf-8")

            with self.assertLogs("freedi_updater.config", level="WARNING") as logs:
                changed = ensure_makro_updates_repo_entry(path)

            self.assertFalse(changed)
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertTrue(
                any("missing [freedi] section" in message for message in logs.output)
            )

    def test_ensure_makro_updates_repo_entry_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text(
                "[freedi]\n"
                "printer_model: q1_pro\n"
                "makro_updates_repo: https://github.com/acme/repo\n",
                encoding="utf-8",
            )

            changed = ensure_makro_updates_repo_entry(path)

            self.assertFalse(changed)
            updated = path.read_text(encoding="utf-8")
            self.assertEqual(updated.count("makro_updates_repo:"), 1)

    def test_ensure_update_dialog_macro_appends_to_end_when_missing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text("[freedi]\nprinter_model: q1_pro\n", encoding="utf-8")

            changed = ensure_update_dialog_macro(path)

            self.assertTrue(changed)
            updated = path.read_text(encoding="utf-8")
            self.assertTrue(updated.endswith(DEFAULT_UPDATE_DIALOG_MACRO))

    def test_ensure_update_dialog_macro_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text(
                "[freedi]\nprinter_model: q1_pro\n\n"
                f"{DEFAULT_UPDATE_DIALOG_MACRO}",
                encoding="utf-8",
            )

            changed = ensure_update_dialog_macro(path)

            self.assertFalse(changed)
            updated = path.read_text(encoding="utf-8")
            self.assertEqual(updated.count("[gcode_macro UPDATE_DIALOG]"), 1)

    def test_ensure_macro_updater_config_file_creates_missing_paths(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "nested" / "config" / "config.ini"

            ensure_macro_updater_config_file(config_path)

            self.assertTrue(config_path.exists())
            self.assertTrue(config_path.is_file())

    def test_read_makro_updates_repo_from_updater_config_uses_default_on_first_run(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "macro_updater" / "config.ini"

            repo = read_makro_updates_repo_from_updater_config(config_path)
            backup_dir = read_backup_dir_from_updater_config(config_path)

            self.assertEqual(repo, DEFAULT_MAKRO_UPDATES_REPO)
            self.assertEqual(backup_dir, str(default_backup_dir()))
            self.assertIn("makro_updates_repo", config_path.read_text(encoding="utf-8"))
            self.assertIn("backup_dir", config_path.read_text(encoding="utf-8"))

    def test_write_makro_updates_repo_to_updater_config_persists_value(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "macro_updater" / "config.ini"

            write_makro_updates_repo_to_updater_config(config_path, "https://github.com/acme/repo")
            repo = read_makro_updates_repo_from_updater_config(config_path)

            self.assertEqual(repo, "https://github.com/acme/repo")

    def test_write_makro_updates_repo_to_updater_config_rejects_empty_value(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "macro_updater" / "config.ini"

            with self.assertRaises(ValueError):
                write_makro_updates_repo_to_updater_config(config_path, "   ")

    def test_write_backup_dir_to_updater_config_persists_value(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "macro_updater" / "config.ini"

            write_backup_dir_to_updater_config(config_path, "/tmp/custom-backups")
            backup_dir = read_backup_dir_from_updater_config(config_path)

            self.assertEqual(backup_dir, "/tmp/custom-backups")

    def test_write_backup_dir_to_updater_config_rejects_empty_value(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "macro_updater" / "config.ini"

            with self.assertRaises(ValueError):
                write_backup_dir_to_updater_config(config_path, "   ")

    def test_parse_macros(self):
        content = (
            "[gcode_macro PRINT_START]\n"
            "gcode:\n"
            "  G28\n"
            "\n"
            "[gcode_macro BEEP]\n"
            "gcode:\n"
            "  M300\n"
        )
        parsed = parse_macros_from_cfg(content)
        self.assertEqual(set(parsed.keys()), {"PRINT_START", "BEEP"})
        self.assertIn("G28", parsed["PRINT_START"].text)

    def test_parse_macro_stops_at_next_non_macro_section(self):
        content = (
            "[gcode_macro PRINT_START]\n"
            "gcode:\n"
            "  G28\n"
            "[temperature_sensor enclosure]\n"
            "sensor_type: Generic 3950\n"
            "[gcode_macro BEEP]\n"
            "gcode:\n"
            "  M300\n"
        )
        parsed = parse_macros_from_cfg(content)
        self.assertNotIn("temperature_sensor", parsed["PRINT_START"].text)
        self.assertIn("[gcode_macro PRINT_START]", parsed["PRINT_START"].text)

    def test_parse_comment_above_macro_belongs_to_that_macro(self):
        content = (
            "[gcode_macro M0]\n"
            "gcode:\n"
            "  PAUSE\n"
            "\n"
            "# Pause SD print\n"
            "[gcode_macro M25]\n"
            "gcode:\n"
            "  PAUSE\n"
        )
        parsed = parse_macros_from_cfg(content)
        self.assertEqual(parsed["M0"].text, "[gcode_macro M0]\ngcode:\n  PAUSE\n")
        self.assertTrue(parsed["M25"].text.startswith("# Pause SD print\n[gcode_macro M25]"))
        self.assertEqual(parsed["M25"].start_line, 4)

    def test_parse_banner_stays_outside_of_the_macro(self):
        content = (
            "[gcode_macro M0]\n"
            "gcode:\n"
            "  PAUSE\n"
            "\n"
            "########################################\n"
            "# Sound Macros\n"
            "########################################\n"
            "# Beep once\n"
            "[gcode_macro BEEP]\n"
            "gcode:\n"
            "  M300\n"
        )
        parsed = parse_macros_from_cfg(content)
        self.assertEqual(parsed["BEEP"].text, "# Beep once\n[gcode_macro BEEP]\ngcode:\n  M300\n")
        self.assertNotIn("Sound Macros", parsed["M0"].text)

    def test_parse_delayed_gcode_as_its_own_kind(self):
        content = (
            "[gcode_macro LOOP]\n"
            "gcode:\n"
            "  M117 macro\n"
            "[delayed_gcode LOOP]\n"
            "initial_duration: 1\n"
            "gcode:\n"
            "  LOOP\n"
        )
        parsed = parse_macros_from_cfg(content)
        delayed = parsed[macro_key("delayed_gcode", "LOOP")]
        self.assertEqual(delayed.kind, "delayed_gcode")
        self.assertEqual(delayed.name, "LOOP")
        self.assertIn("initial_duration", delayed.text)
        self.assertNotIn("initial_duration", parsed["LOOP"].text)

    def test_parse_indented_comment_stays_in_the_body(self):
        content = (
            "[gcode_macro A]\n"
            "gcode:\n"
            "    # keep me\n"
            "[gcode_macro B]\n"
            "gcode:\n"
        )
        parsed = parse_macros_from_cfg(content)
        self.assertIn("# keep me", parsed["A"].text)

    def test_parse_freedi_version(self):
        self.assertEqual(parse_freedi_version("v3.00"), (3,))
        self.assertEqual(parse_freedi_version("3.0"), (3,))
        self.assertEqual(parse_freedi_version("v3.01"), (3, 1))
        self.assertEqual(parse_freedi_version("3.10"), (3, 10))
        self.assertIsNone(parse_freedi_version("three"))

    def test_read_freedi_version_without_file_is_none(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(read_freedi_version(Path(td) / "VERSION"))
            self.assertIsNone(read_freedi_version(None))


if __name__ == "__main__":
    unittest.main()
