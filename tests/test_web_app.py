# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

"""Web review sections and macro selections (selection tests need Node.js)."""

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

HARNESS = Path(__file__).with_name("web_harness.js")
INDEX = Path(__file__).resolve().parents[1] / "web" / "index.html"
NODE = shutil.which("node")


class ReviewSectionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.details: list[dict[str, object]] = []
        self.containers: dict[str, list[dict[str, object]]] = {}
        self.in_summary = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "details":
            self.details.append({"open": "open" in attributes, "heading": None})
        elif tag == "summary":
            self.in_summary = True
        elif tag == "h2" and self.in_summary and self.details:
            self.details[-1]["heading"] = attributes.get("data-i18n")
        element_id = attributes.get("id")
        if element_id is not None and element_id in {"modified", "new", "apply"}:
            self.containers[element_id] = list(self.details)

    def handle_endtag(self, tag: str) -> None:
        if tag == "summary":
            self.in_summary = False
        elif tag == "details":
            self.details.pop()


class WebReviewSectionsTest(unittest.TestCase):
    def test_review_sections_are_independently_collapsible_and_open_by_default(self) -> None:
        parser = ReviewSectionParser()
        parser.feed(INDEX.read_text(encoding="utf-8"))
        for container, heading in (("modified", "modified.heading"), ("new", "additions.heading")):
            sections = parser.containers[container]
            self.assertEqual(
                [section["heading"] for section in sections], ["changes.heading", heading]
            )
            self.assertTrue(all(section["open"] for section in sections))
        self.assertEqual(parser.containers["apply"], [])


@unittest.skipIf(NODE is None, "Node.js is not installed")
class WebSelectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        done = subprocess.run(
            [str(NODE), str(HARNESS)], capture_output=True, encoding="utf-8", timeout=60
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.page = json.loads(done.stdout)

    def test_section_counters_follow_selections_and_ignore_skips(self) -> None:
        self.assertEqual(self.page["initial"]["sectionCounts"], ["2", "1", "1"])
        self.assertEqual(self.page["replaceTicked"]["sectionCounts"], ["3", "2", "1"])
        self.assertEqual(self.page["keepTicked"]["sectionCounts"], ["2", "1", "1"])
        self.assertEqual(self.page["officialUnticked"]["sectionCounts"], ["1", "0", "1"])
        self.assertEqual(self.page["freshUnticked"]["sectionCounts"], ["0", "0", "0"])

    def test_section_counters_reset_on_invalidation_rescan_and_error(self) -> None:
        invalidated = self.page["invalidated"]
        self.assertEqual(invalidated["state"]["sectionCounts"], ["0", "0", "0"])
        self.assertEqual(invalidated["state"]["updates"], {})
        self.assertFalse(invalidated["officialChecked"])
        self.assertFalse(invalidated["freshChecked"])
        self.assertEqual(self.page["rescanCounts"], ["1", "1", "0"])
        self.assertEqual(self.page["emptyRescan"]["sectionCounts"], ["0", "0", "0"])
        self.assertEqual(self.page["emptyRescan"]["updates"], {})
        self.assertEqual(self.page["errorCounts"], ["0", "0", "0"])

    def test_successful_apply_clears_results_and_delayed_refresh_does_not_rescan(self) -> None:
        for view in (self.page["applied"], self.page["afterRepoll"]["view"], self.page["skipped"]):
            self.assertEqual(view["counts"], ["0", "0", "0", "0"])
            self.assertEqual(view["sectionCounts"], ["0", "0", "0"])
            self.assertEqual(view["warnings"], 0)
            self.assertIsNone(view["scanId"])
            self.assertEqual(view["updates"], {})
            self.assertIn("scan.initialEmpty.title", view["modified"])
            self.assertIn("scan.initialEmpty.title", view["additions"])
            self.assertNotIn("official", view["modified"])
            self.assertNotIn("fresh", view["additions"])
        self.assertFalse(self.page["afterRepoll"]["reloaded"])
        self.assertCountEqual(self.page["afterRepoll"]["refreshes"], ["status", "backups"])

    def test_failed_apply_keeps_results_available(self) -> None:
        view = self.page["failed"]
        self.assertEqual(view["counts"], ["2", "1", "1", "2"])
        self.assertEqual(view["sectionCounts"], ["2", "1", "1"])
        self.assertEqual(view["warnings"], 1)
        self.assertEqual(view["scanId"], "s")
        self.assertEqual(view["updates"], {"official": "update", "fresh": "add"})
        self.assertIn("official", view["modified"])
        self.assertIn("fresh", view["additions"])

    def test_own_edit_is_not_ticked_and_nothing_is_sent_for_it(self) -> None:
        self.assertTrue(self.page["initialOfficialChecked"])
        self.assertEqual(self.page["initial"]["checked"], [False, False])
        self.assertEqual(self.page["initial"]["updates"], {"official": "update", "fresh": "add"})
        self.assertEqual(self.page["initial"]["count"], "2")

    def test_own_edit_says_why_it_is_not_ticked(self) -> None:
        self.assertIn("macro.ownEditHint", self.page["ownTexts"])
        self.assertNotIn("macro.selectionHint", self.page["ownTexts"])
        self.assertIn("macro.selectionHint", self.page["officialTexts"])

    def test_own_edit_is_replaced_only_while_ticked(self) -> None:
        self.assertEqual(self.page["replaceTicked"]["updates"]["own"], "update")
        self.assertEqual(self.page["replaceTicked"]["count"], "3")
        self.assertNotIn("own", self.page["replaceUnticked"]["updates"])
        self.assertEqual(self.page["replaceUnticked"]["count"], "2")

    def test_own_edit_is_skipped_only_on_request(self) -> None:
        self.assertEqual(self.page["keepTicked"]["updates"]["own"], "skip")
        self.assertEqual(self.page["keepTicked"]["count"], "2")
        self.assertNotIn("own", self.page["keepUnticked"]["updates"])

    def test_replace_and_keep_exclude_each_other(self) -> None:
        self.assertEqual(self.page["replaceAfterKeep"]["checked"], [True, False])
        self.assertEqual(self.page["replaceAfterKeep"]["updates"]["own"], "update")
        self.assertEqual(self.page["keepAfterReplace"]["checked"], [False, True])
        self.assertEqual(self.page["keepAfterReplace"]["updates"]["own"], "skip")

    def test_unticking_an_official_change_still_skips_it(self) -> None:
        self.assertEqual(
            self.page["officialUnticked"]["updates"], {"official": "skip", "fresh": "add"}
        )

    def test_new_macro_has_its_own_hint_and_unticking_skips_it(self) -> None:
        self.assertIn("macro.addHint", self.page["freshTexts"])
        self.assertNotIn("macro.selectionHint", self.page["freshTexts"])
        self.assertEqual(self.page["freshUnticked"]["updates"]["fresh"], "skip")

    def test_merge_requires_selection_and_shows_preview(self) -> None:
        self.assertEqual(self.page["mergeInitial"]["checked"], [False, False, False])
        self.assertEqual(self.page["mergeInitial"]["updates"], {})
        self.assertIn("macro.mergeHint", self.page["mergeTexts"])
        self.assertIn("# my note\n[gcode_macro mergeable]\n", self.page["mergeTexts"])
        self.assertEqual(self.page["mergeSelected"]["updates"], {"mergeable": "merge"})
        self.assertEqual(self.page["mergeSelected"]["count"], "1")
        self.assertEqual(self.page["mergeDeselected"]["updates"], {})

    def test_merge_replace_and_keep_are_mutually_exclusive(self) -> None:
        self.assertEqual(self.page["keepAfterMerge"]["checked"], [False, True, False])
        self.assertEqual(self.page["keepAfterMerge"]["updates"], {"mergeable": "skip"})
        self.assertEqual(self.page["mergeAfterKeep"]["checked"], [False, False, True])
        self.assertEqual(self.page["replaceAfterMerge"]["checked"], [True, False, False])
        self.assertEqual(self.page["replaceAfterMerge"]["updates"], {"mergeable": "update"})
