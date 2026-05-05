# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

import tempfile
import unittest
from pathlib import Path

from freedi_updater.config import (
    DEFAULT_MAKRO_UPDATES_REPO,
    ensure_makro_updates_repo_entry,
    extract_makro_updates_repo,
    extract_printer_model,
    read_makro_updates_repo,
    read_printer_model,
)
from freedi_updater.macro_parser import parse_macros_from_cfg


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

    def test_ensure_makro_updates_repo_entry_appends_default_when_missing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text("printer_model: q1_pro\n", encoding="utf-8")

            changed = ensure_makro_updates_repo_entry(path)

            self.assertTrue(changed)
            updated = path.read_text(encoding="utf-8")
            self.assertIn(
                f"makro_updates_repo: {DEFAULT_MAKRO_UPDATES_REPO}\n",
                updated,
            )

    def test_ensure_makro_updates_repo_entry_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "freedi.cfg"
            path.write_text(
                "printer_model: q1_pro\n"
                "makro_updates_repo: https://github.com/acme/repo\n",
                encoding="utf-8",
            )

            changed = ensure_makro_updates_repo_entry(path)

            self.assertFalse(changed)
            updated = path.read_text(encoding="utf-8")
            self.assertEqual(updated.count("makro_updates_repo:"), 1)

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


if __name__ == "__main__":
    unittest.main()
