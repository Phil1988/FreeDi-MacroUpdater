# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

import unittest
from unittest.mock import patch

from freedi_updater.git_source import SourceError, fetch_macro_json, fetch_manifest

H = "0" * 64  # any well-formed checksum


class GitSourceTests(unittest.TestCase):
    def test_fetch_manifest_parses_valid_payload(self):
        manifest_payload = (
            '{"macros": ['
            '{"macro_name": "BEEP", "file": "freedi/q1_pro/BEEP.macro", '
            '"version": "2026-05-03",'
            '"checksum_sha256": "' + H + '"}'
            ']}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            manifest = fetch_manifest("q1_pro", "https://github.com/acme/repo")

        self.assertEqual(len(manifest.macros), 1)
        self.assertEqual(manifest.macros[0].macro_name, "BEEP")
        self.assertEqual(manifest.macros[0].path, "freedi/q1_pro/BEEP.macro")

    def test_fetch_manifest_reads_the_macro_type(self):
        manifest_payload = (
            '{"macros": ['
            '{"macro_name": "LOOP", "type": "delayed_gcode", "file": "freedi/q1_pro/LOOP.macro",'
            '"checksum_sha256": "' + H + '"},'
            '{"macro_name": "BEEP", "file": "freedi/q1_pro/BEEP.macro",'
            '"checksum_sha256": "' + H + '"}'
            ']}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            manifest = fetch_manifest("q1_pro", "https://github.com/acme/repo")

        self.assertEqual(manifest.macros[0].kind, "delayed_gcode")
        self.assertEqual(manifest.macros[0].key, "delayed_gcode LOOP")
        self.assertEqual(manifest.macros[1].kind, "gcode_macro")
        self.assertEqual(manifest.macros[1].key, "BEEP")

    def test_fetch_manifest_rejects_an_unknown_type(self):
        manifest_payload = (
            '{"macros": [{"macro_name": "X", "type": "printer", "file": "freedi/q1_pro/X.macro"}]}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            with self.assertRaises(SourceError):
                fetch_manifest("q1_pro", "https://github.com/acme/repo")

    def test_fetch_manifest_rejects_an_entry_without_checksum(self):
        manifest_payload = '{"macros": [{"macro_name": "X", "file": "freedi/q1_pro/X.macro"}]}'

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            with self.assertRaises(SourceError):
                fetch_manifest("q1_pro", "https://github.com/acme/repo")

    def test_fetch_manifest_rejects_a_malformed_checksum(self):
        manifest_payload = (
            '{"macros": [{"macro_name": "X", "file": "freedi/q1_pro/X.macro", '
            '"checksum_sha256": "abc"}]}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            with self.assertRaises(SourceError):
                fetch_manifest("q1_pro", "https://github.com/acme/repo")

    def test_fetch_manifest_lowercases_the_checksum(self):
        manifest_payload = (
            '{"macros": [{"macro_name": "X", "file": "freedi/q1_pro/X.macro", '
            '"checksum_sha256": "' + "AB" * 32 + '"}]}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            manifest = fetch_manifest("q1_pro", "https://github.com/acme/repo")

        self.assertEqual(manifest.macros[0].checksum_sha256, "ab" * 32)

    def test_fetch_manifest_reads_previous_checksums(self):
        manifest_payload = (
            '{"macros": ['
            '{"macro_name": "A", "file": "freedi/q1_pro/A.macro",'
            '"checksum_sha256": "' + H + '", "previous_checksums": ["AB"]},'
            '{"macro_name": "B", "file": "freedi/q1_pro/B.macro",'
            '"checksum_sha256": "' + H + '", "previous_checksums": []},'
            '{"macro_name": "C", "file": "freedi/q1_pro/C.macro",'
            '"checksum_sha256": "' + H + '"}'
            ']}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            manifest = fetch_manifest("q1_pro", "https://github.com/acme/repo")

        self.assertEqual(
            [m.previous_checksums for m in manifest.macros], [("ab",), (), None]
        )

    def test_fetch_manifest_accepts_legacy_path_key(self):
        manifest_payload = (
            '{"macros": ['
            '{"macro_name": "BEEP", "path": "freedi/q1_pro/BEEP.json", '
            '"version": "2026-05-03",'
            '"checksum_sha256": "' + H + '"}'
            ']}'
        )

        with patch("freedi_updater.git_source._download_text", return_value=manifest_payload):
            manifest = fetch_manifest("q1_pro", "https://github.com/acme/repo")

        self.assertEqual(manifest.macros[0].path, "freedi/q1_pro/BEEP.json")

    def test_fetch_manifest_uses_configured_repo_url(self):
        with patch(
            "freedi_updater.git_source._download_text",
            return_value='{"macros": []}',
        ) as download:
            fetch_manifest("q1_pro", "https://github.com/acme/repo")

        download.assert_called_once_with(
            "https://raw.githubusercontent.com/acme/repo/main/freedi/q1_pro/manifest.json"
        )

    def test_fetch_manifest_rejects_invalid_macros_shape(self):
        with patch("freedi_updater.git_source._download_text", return_value='{"macros": {}}'):
            with self.assertRaises(SourceError):
                fetch_manifest("q1_pro")

    def test_fetch_macro_json_rejects_traversal_path(self):
        with self.assertRaises(SourceError):
            fetch_macro_json("../secrets.json")

    def test_fetch_macro_json_requires_section_text(self):
        with patch(
            "freedi_updater.git_source._download_text",
            return_value='{"macro_name": "BEEP"}',
        ):
            with self.assertRaises(SourceError):
                fetch_macro_json("freedi/q1_pro/BEEP.json", "https://github.com/acme/repo")

    def test_fetch_macro_json_wraps_macro_text_payload(self):
        with patch(
            "freedi_updater.git_source._download_text",
            return_value="[gcode_macro BEEP]\ngcode:\n  M300\n",
        ):
            payload = fetch_macro_json("freedi/q1_pro/BEEP.macro", "https://github.com/acme/repo")

        self.assertIn("section_text", payload)
        self.assertIn("[gcode_macro BEEP]", payload["section_text"])

    def test_fetch_macro_json_rejects_non_github_repo(self):
        with self.assertRaises(SourceError):
            fetch_macro_json("freedi/q1_pro/BEEP.json", "https://example.com/acme/repo")


if __name__ == "__main__":
    unittest.main()
