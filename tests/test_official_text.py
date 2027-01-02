# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Official texts that this updater did not install itself, and skipping the user's own edit."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from freedi_updater.config import RuntimePaths
from freedi_updater.git_source import ManifestMacro, ModelManifest, SourceError, _download_text
from freedi_updater.updater import UpdaterService

OLD = "[gcode_macro A]\ngcode:\n    G28\n"
NEW = "[gcode_macro A]\ngcode:\n    G28 X\n"
OWN = "[gcode_macro A]\ngcode:\n    G28 Y\n"


class OfficialTextTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.cfg = base / "macros.cfg"
        (base / "freedi.cfg").write_text("printer_model: q1_pro\n", encoding="utf-8")
        self.service = UpdaterService(
            RuntimePaths(
                freedi_cfg=base / "freedi.cfg",
                macros_cfg=self.cfg,
                backup_dir=base / "backups",
                temp_dir=base / "tmp",
                config_dir=base / "conf",
            )
        )
        sha = self.service._sha256
        macro = ManifestMacro("A", "a.macro", "2", sha(NEW), previous_checksums=(sha(OLD),))
        for name, value in (
            ("fetch_manifest", ModelManifest(macros=[macro])),
            ("fetch_macro_json", {"section_text": NEW}),
        ):
            patcher = patch(f"freedi_updater.updater.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def scan(self, text: str):
        self.cfg.write_text(text, encoding="utf-8")
        return self.service.scan()

    def test_older_official_text_is_offered_without_warning(self) -> None:
        self.scan(NEW)
        found = self.scan(OLD).modified
        self.assertEqual([(m["name"], m["local_modified"]) for m in found], [("A", False)])
        self.assertNotIn("merge_preview", found[0])

    def test_own_edit_of_the_current_version_can_be_skipped(self) -> None:
        self.scan(NEW)
        result = self.scan(OWN)
        self.assertTrue(result.modified[0]["local_modified"])
        self.service.apply(result.scan_id, [{"name": "A", "action": "skip"}])
        self.assertEqual(self.service.scan().modified, [])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), OWN)

    def test_skip_is_kept_after_going_back_to_an_older_official_text(self) -> None:
        self.scan(NEW)
        result = self.scan(OLD)
        self.service.apply(result.scan_id, [{"name": "A", "action": "skip"}])
        self.assertEqual(self.service.scan().modified, [])

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_apply_keeps_the_file_mode(self) -> None:
        result = self.scan(OLD)
        self.cfg.chmod(0o644)
        self.service.apply(result.scan_id, [{"name": "A", "action": "update"}])
        self.assertEqual(self.cfg.stat().st_mode & 0o777, 0o644)

    def test_full_disk_leaves_no_temporary_file(self) -> None:
        result = self.scan(OLD)
        with patch("freedi_updater.updater.os.fsync", side_effect=OSError(28, "full")):
            with self.assertRaises(ValueError):
                self.service.apply(result.scan_id, [{"name": "A", "action": "update"}])
        self.assertEqual(list(self.cfg.parent.glob("tmp?*")), [])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), OLD)

    def test_timeout_is_a_network_error(self) -> None:
        with patch("freedi_updater.git_source.request.urlopen", side_effect=TimeoutError("slow")):
            with patch("freedi_updater.git_source.time.sleep"):
                with self.assertRaises(SourceError):
                    _download_text("https://example.invalid/x")


class CommentMergeTest(unittest.TestCase):
    base = "# upstream description\n[gcode_macro TEST]\ngcode:\n    RESPOND MSG=old\n"
    incoming = "# upstream description\n[gcode_macro TEST]\ngcode:\n    RESPOND MSG=new\n"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "freedi.cfg").write_text("printer_model: q1_pro\n", encoding="utf-8")
        self.cfg = root / "macros.cfg"
        self.cfg.write_text(self.base, encoding="utf-8")
        self.state = root / "state" / "macro_state.json"
        self.service = UpdaterService(RuntimePaths(
            freedi_cfg=root / "freedi.cfg",
            macros_cfg=self.cfg,
            backup_dir=root / "backups",
            temp_dir=root / "tmp",
            config_dir=root / "config",
            macro_state_file=self.state,
        ))
        self.remote = self.base
        self.version = "1"
        self.kind = "gcode_macro"
        manifest = patch("freedi_updater.updater.fetch_manifest", side_effect=self.manifest)
        payload = patch(
            "freedi_updater.updater.fetch_macro_json",
            side_effect=lambda *args: {"section_text": self.remote},
        )
        manifest.start()
        payload.start()
        self.addCleanup(manifest.stop)
        self.addCleanup(payload.stop)
        self.service.scan()
        self.remote = self.incoming
        self.version = "2"

    def manifest(self, *_args):
        checksum = self.service._sha256(self.service._normalize_macro_text(self.remote))
        old = self.service._sha256(self.service._normalize_macro_text(self.base))
        return ModelManifest(macros=[
            ManifestMacro(
                "TEST", "test.macro", self.version, checksum,
                kind=self.kind, previous_checksums=(old,),
            )
        ])

    def local_edit(self) -> None:
        self.cfg.write_text(
            self.base.replace("[gcode_macro", "# my note\n[gcode_macro"), encoding="utf-8"
        )

    def test_preview_apply_and_repeat_merge(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        entry = scan.modified[0]
        expected = self.incoming.replace("[gcode_macro", "# my note\n[gcode_macro")
        self.assertTrue(entry["local_modified"])
        self.assertEqual(entry["merge_preview"], expected)
        self.assertIn("RESPOND MSG=new", entry["merge_diff"])
        result = self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(result["applied"], 1)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), expected)
        self.assertTrue(Path(result["backup"]).is_file())
        state = json.loads(self.state.read_text(encoding="utf-8"))["macros"]["TEST"]
        self.assertEqual(state["base"]["text"], self.incoming)
        self.assertEqual(state["installed_checksum_sha256"], self.service._sha256(expected))
        self.service = UpdaterService(self.service.paths)
        self.assertEqual(self.service.scan().modified, [])
        self.remote = self.incoming.replace("MSG=new", "MSG=next")
        self.version = "3"
        next_scan = self.service.scan()
        self.assertIn("# my note", next_scan.modified[0]["merge_preview"])
        self.service.apply(next_scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(
            self.cfg.read_text(encoding="utf-8"), expected.replace("MSG=new", "MSG=next")
        )

    def test_non_overlapping_executable_changes_are_combined_and_retained(self) -> None:
        self.base = (
            "[gcode_macro TEST]\ngcode:\n"
            "    RESPOND MSG=first\n"
            "    RESPOND MSG=middle\n"
            "    RESPOND MSG=last\n"
        )
        self.service.reset_macro_state()
        self.cfg.write_text(self.base, encoding="utf-8")
        self.remote, self.version = self.base, "1"
        self.service.scan()
        local = self.base.replace("MSG=first", "MSG=local")
        self.remote = self.base.replace("MSG=last", "MSG=upstream")
        self.version = "2"
        self.cfg.write_text(local, encoding="utf-8")

        scan = self.service.scan()
        expected = local.replace("MSG=last", "MSG=upstream")
        self.assertEqual(scan.modified[0]["merge_preview"], expected)
        self.assertIn("MSG=upstream", scan.modified[0]["merge_diff"])
        self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), expected)

        self.remote = self.remote.replace("MSG=upstream", "MSG=next")
        self.version = "3"
        scan = self.service.scan()
        next_expected = expected.replace("MSG=upstream", "MSG=next")
        self.assertEqual(scan.modified[0]["merge_preview"], next_expected)
        self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), next_expected)

    def test_combined_local_edit_is_protected_when_next_version_conflicts(self) -> None:
        self.base = (
            "[gcode_macro TEST]\ngcode:\n"
            "    RESPOND MSG=first\n"
            "    RESPOND MSG=middle\n"
            "    RESPOND MSG=last\n"
        )
        self.service.reset_macro_state()
        self.cfg.write_text(self.base, encoding="utf-8")
        self.remote, self.version = self.base, "1"
        self.service.scan()
        self.cfg.write_text(self.base.replace("MSG=first", "MSG=local"), encoding="utf-8")
        self.remote, self.version = self.base.replace("MSG=last", "MSG=upstream"), "2"
        scan = self.service.scan()
        self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.service.scan().modified, [])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertTrue(state["macros"]["TEST"].pop("installed_locally_modified"))
        self.state.write_text(json.dumps(state), encoding="utf-8")

        self.service = UpdaterService(self.service.paths)
        self.remote = self.remote.replace("MSG=first", "MSG=conflict")
        self.version = "3"
        entry = self.service.scan().modified[0]
        self.assertTrue(entry["local_modified"])
        self.assertNotIn("merge_preview", entry)
        macro = ManifestMacro(
            "TEST", "test.macro", "3",
            self.service._sha256(self.service._normalize_macro_text(self.remote)),
            previous_checksums=None,
        )
        with patch("freedi_updater.updater.fetch_manifest", return_value=ModelManifest(macros=[macro])):
            entry = self.service.scan().modified[0]
            self.assertTrue(entry["local_modified"])
            self.assertNotIn("merge_preview", entry)

    def test_restoring_pre_combine_backup_invalidates_merge_base(self) -> None:
        self.base = (
            "[gcode_macro TEST]\ngcode:\n"
            "    RESPOND MSG=first\n"
            "    RESPOND MSG=before\n"
            "    RESPOND MSG=middle\n"
            "    RESPOND MSG=after\n"
            "    RESPOND MSG=last\n"
        )
        self.service.reset_macro_state()
        self.cfg.write_text(self.base, encoding="utf-8")
        self.remote, self.version = self.base, "1"
        self.service.scan()
        local = self.base.replace("MSG=first", "MSG=local")
        self.cfg.write_text(local, encoding="utf-8")
        self.remote, self.version = self.base.replace("MSG=last", "MSG=upstream"), "2"
        scan = self.service.scan()
        result = self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        before_state = json.loads(self.state.read_text(encoding="utf-8"))["macros"]["TEST"]
        self.service.restore_backup(Path(result["backup"]).name)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), local)
        after_state = json.loads(self.state.read_text(encoding="utf-8"))["macros"]["TEST"]
        self.assertNotIn("base", after_state)
        self.assertEqual(
            after_state,
            {key: value for key, value in before_state.items() if key != "base"},
        )

        self.remote = self.remote.replace("MSG=middle", "MSG=next")
        self.version = "3"
        scan = self.service.scan()
        self.assertTrue(scan.modified[0]["local_modified"])
        self.assertNotIn("merge_preview", scan.modified[0])
        with self.assertRaisesRegex(ValueError, "Merge is unavailable"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), local)

    def test_same_line_added_at_different_positions_is_ineligible(self) -> None:
        self.base = (
            "[gcode_macro TEST]\ngcode:\n"
            "    G28\n"
            "    M400\n"
            "    G4 P100\n"
            "    M117 Done\n"
        )
        self.service.reset_macro_state()
        self.cfg.write_text(self.base, encoding="utf-8")
        self.remote, self.version = self.base, "1"
        self.service.scan()
        local = self.base.replace("    G28\n", "    G28\n    G1 E-5\n")
        self.cfg.write_text(local, encoding="utf-8")
        for line in ("G1 E-5", "g1  E-5"):
            with self.subTest(line=line):
                self.remote = self.base.replace("    G4 P100\n", f"    G4 P100\n    {line}\n")
                self.version = "2"
                scan = self.service.scan()
                self.assertNotIn("merge_preview", scan.modified[0])
                with self.assertRaisesRegex(ValueError, "Merge is unavailable"):
                    self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
                self.assertEqual(self.cfg.read_text(encoding="utf-8"), local)

    def test_distinct_added_lines_and_blank_lines_remain_eligible(self) -> None:
        base = (
            "[gcode_macro TEST]\ngcode:\n"
            "    G28\n"
            "    M400\n"
            "    G4 P100\n"
            "    M117 Done\n"
        )
        local = base.replace("    G28\n", "    G28\n\n    G1 E-5\n")
        remote = base.replace("    G4 P100\n", "    G4 P100\n\n    G4 P200\n")
        candidate = self.service._merge_candidate("TEST", base, local, remote)
        assert candidate is not None
        self.assertIn("G1 E-5", candidate)
        self.assertIn("G4 P200", candidate)

    def test_description_merge_rejects_shared_added_line(self) -> None:
        local = self.base.replace("[gcode_macro", "# my note\n[gcode_macro")
        remote = self.base.replace("gcode:\n", "gcode:\n    # my note\n")
        self.assertIsNone(self.service._merge_candidate("TEST", self.base, local, remote))

    def test_restore_does_not_write_macros_if_base_invalidation_fails(self) -> None:
        backup_dir = self.service._backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / "macros-20000101-000000.cfg"
        backup.write_text(self.incoming, encoding="utf-8")
        state_before = self.state.read_text(encoding="utf-8")
        with patch.object(self.service, "_save_macro_state", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(ValueError, "Could not clear merge bases"):
                self.service.restore_backup(backup.name)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), self.base)
        self.assertEqual(self.state.read_text(encoding="utf-8"), state_before)

    def test_restoring_combined_file_preserves_legacy_local_edit_provenance(self) -> None:
        self.base = (
            "[gcode_macro TEST]\ngcode:\n"
            "    RESPOND MSG=first\n"
            "    RESPOND MSG=middle\n"
            "    RESPOND MSG=last\n"
        )
        self.service.reset_macro_state()
        self.cfg.write_text(self.base, encoding="utf-8")
        self.remote, self.version = self.base, "1"
        self.service.scan()
        self.cfg.write_text(self.base.replace("MSG=first", "MSG=local"), encoding="utf-8")
        self.remote, self.version = self.base.replace("MSG=last", "MSG=upstream"), "2"
        scan = self.service.scan()
        self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        combined = self.cfg.read_text(encoding="utf-8")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["macros"]["TEST"].pop("installed_locally_modified", None)
        self.state.write_text(json.dumps(state), encoding="utf-8")

        backup_dir = self.service._backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / "macros-20000101-000000.cfg"
        backup.write_text(combined, encoding="utf-8")
        self.service.restore_backup(backup.name)
        state = json.loads(self.state.read_text(encoding="utf-8"))["macros"]["TEST"]
        self.assertNotIn("base", state)
        self.assertTrue(state["installed_locally_modified"])
        self.remote = self.remote.replace("MSG=first", "MSG=conflict")
        self.version = "3"
        entry = self.service.scan().modified[0]
        self.assertTrue(entry["local_modified"])
        self.assertNotIn("merge_preview", entry)

    def test_restoring_identical_file_invalidates_existing_merge_preview(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        local = self.cfg.read_text(encoding="utf-8")
        backup_dir = self.service._backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / "macros-20000101-000000.cfg"
        backup.write_text(local, encoding="utf-8")
        self.service.restore_backup(backup.name)
        with self.assertRaisesRegex(ValueError, "Merge is unavailable"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), local)

    def test_description_only_merge_accepts_upstream_template_changes(self) -> None:
        self.local_edit()
        self.remote = self.base.replace(
            "    RESPOND MSG=old\n",
            "    {% if enabled %}\n    RESPOND MSG=new\n    {% endif %}\n",
        )
        scan = self.service.scan()
        expected = self.remote.replace("[gcode_macro", "# my note\n[gcode_macro")
        self.assertEqual(scan.modified[0]["merge_preview"], expected)
        self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), expected)

    def test_conflicting_insertions_and_duplicate_options_are_rejected(self) -> None:
        base = (
            "[gcode_macro TEST]\nvariable_a: 1\nvariable_b: 2\nvariable_c: 3\n"
            "gcode:\n    RESPOND MSG=first\n    RESPOND MSG=last\n"
        )
        cases = [
            (
                base.replace("    RESPOND MSG=last", "    RESPOND MSG=local\n    RESPOND MSG=last"),
                base.replace(
                    "    RESPOND MSG=last", "    RESPOND MSG=remote\n    RESPOND MSG=last"
                ),
            ),
            (
                base.replace("variable_b: 2", "variable_same: local\nvariable_b: 2"),
                base.replace("gcode:", "variable_same: remote\ngcode:"),
            ),
            (
                base.replace("RESPOND MSG=first", "{% if enabled %}"),
                base.replace("RESPOND MSG=last", "RESPOND MSG=remote"),
            ),
        ]
        for local, remote in cases:
            with self.subTest(local=local, remote=remote):
                self.assertIsNone(self.service._merge_candidate("TEST", base, local, remote))

    def test_ambiguous_repeated_lines_are_rejected(self) -> None:
        base = (
            "[gcode_macro TEST]\ngcode:\n    RESPOND MSG=repeated\n"
            "    RESPOND MSG=middle\n    RESPOND MSG=repeated\n    RESPOND MSG=last\n"
        )
        local = base.replace("MSG=repeated", "MSG=local", 1)
        remote = base.replace("MSG=last", "MSG=remote")
        self.assertIsNone(self.service._merge_candidate("TEST", base, local, remote))

    def test_ambiguous_or_conflicting_changes_are_ineligible(self) -> None:
        cases = [
            (self.base.replace("MSG=old", "MSG=local"), self.incoming),
            (self.base.replace("[gcode_macro", "# {{ template }}\n[gcode_macro"), self.incoming),
            (self.base.replace("[gcode_macro", "# my note\n[gcode_macro"),
             self.incoming.replace("# upstream description", "# changed upstream")),
        ]
        for local, remote in cases:
            with self.subTest(local=local, remote=remote):
                self.cfg.write_text(local, encoding="utf-8")
                self.remote = remote
                scan = self.service.scan()
                self.assertNotIn("merge_preview", scan.modified[0])
                with self.assertRaisesRegex(ValueError, "Merge is unavailable"):
                    self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
                self.assertEqual(self.cfg.read_text(encoding="utf-8"), local)

    def test_stale_file_and_reset_base_are_rejected(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        changed = self.cfg.read_text(encoding="utf-8") + "\n# external edit\n"
        self.cfg.write_text(changed, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), changed)
        self.local_edit()
        scan = self.service.scan()
        self.service.reset_macro_state()
        with self.assertRaisesRegex(ValueError, "Merge is unavailable"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])

    def test_missing_base_and_duplicate_actions_are_rejected(self) -> None:
        self.service.reset_macro_state()
        self.local_edit()
        scan = self.service.scan()
        self.assertNotIn("merge_preview", scan.modified[0])
        with self.assertRaisesRegex(ValueError, "Merge is unavailable"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.service.apply(scan.scan_id, [
                {"name": "TEST", "action": "merge"},
                {"name": "TEST", "action": "update"},
            ])

    def test_external_change_during_backup_is_not_overwritten(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        original_backup = self.service._create_backup
        changed = self.cfg.read_text(encoding="utf-8") + "\n# external edit\n"

        def change_during_backup(content: str) -> str:
            path = original_backup(content)
            self.cfg.write_text(changed, encoding="utf-8")
            return path

        with patch.object(self.service, "_create_backup", side_effect=change_during_backup):
            with self.assertRaisesRegex(ValueError, "stale"):
                self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), changed)

    def test_external_change_during_temporary_write_is_not_overwritten(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        changed = self.cfg.read_text(encoding="utf-8") + "\n# external edit\n"
        real_fsync = os.fsync

        def change_during_write(fd: int) -> None:
            real_fsync(fd)
            self.cfg.write_text(changed, encoding="utf-8")

        with patch("freedi_updater.updater.os.fsync", side_effect=change_during_write):
            with self.assertRaisesRegex(ValueError, "stale"):
                self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), changed)
        self.assertEqual(list(self.cfg.parent.glob("tmp?*")), [])

    def test_duplicate_macro_and_changed_source_are_rejected(self) -> None:
        self.local_edit()
        edited = self.cfg.read_text(encoding="utf-8")
        self.cfg.write_text(edited + "\n" + edited, encoding="utf-8")
        scan = self.service.scan()
        self.assertNotIn("merge_preview", scan.modified[0])
        self.local_edit()
        scan = self.service.scan()
        self.service.set_makro_updates_repo("https://github.com/example/other")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])

    def test_restore_invalidates_preview(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        backup_dir = self.service._backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / "macros-20000101-000000.cfg"
        backup.write_text(self.base, encoding="utf-8")
        self.service.restore_backup(backup.name)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), self.base)

    def test_expired_scan_cannot_be_merged(self) -> None:
        self.local_edit()
        scan = self.service.scan()
        self.service._scan_cache[scan.scan_id]["created_at"] = 0
        with self.assertRaisesRegex(ValueError, "scan_id not found"):
            self.service.apply(scan.scan_id, [{"name": "TEST", "action": "merge"}])

    def test_delayed_gcode_is_eligible_with_a_verified_base(self) -> None:
        self.base = self.base.replace("gcode_macro", "delayed_gcode")
        self.incoming = self.incoming.replace("gcode_macro", "delayed_gcode")
        self.cfg.write_text(self.base, encoding="utf-8")
        self.service.reset_macro_state()
        self.kind = "delayed_gcode"
        self.remote, self.version = self.base, "1"
        self.service.scan()
        self.remote, self.version = self.incoming, "2"
        self.cfg.write_text(
            self.base.replace("[delayed_gcode", "# my note\n[delayed_gcode"), encoding="utf-8"
        )
        scan = self.service.scan()
        self.assertIn("# my note", scan.modified[0]["merge_preview"])
        self.service.apply(scan.scan_id, [{"name": "delayed_gcode TEST", "action": "merge"}])
        self.assertIn("# my note\n[delayed_gcode TEST]", self.cfg.read_text(encoding="utf-8"))
