#!/usr/bin/env python3
"""Offline unit tests for script/sync-paaragraphs-text.py.

Run with:
  python3 -B -m unittest script/test_sync_paaragraphs_text.py
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "script" / "sync-paaragraphs-text.py"


def _load_sync_module():
    spec = importlib.util.spec_from_file_location("sync_paaragraphs_text", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


spt = _load_sync_module()


class TestTextCleaningAndDehyphenation(unittest.TestCase):
    def test_dehyphenates_column_wraps_and_strips_control_chars(self) -> None:
        raw = (
            "PAARAgraphs — June 2026 3 Celebrating 89 years as an active ham radio club—Since 1937\n"
            "I twist-\ned around my tape measure Yagi to check perpendicu-\n"
            "lar polarization\ufffc\x07 on a spark-gap and behind-the-scenes W6REK-R setup."
        )
        cleaned = spt.clean_inner_page(raw)
        self.assertIn("twisted around", cleaned)
        self.assertIn("perpendicular polarization", cleaned)
        self.assertIn("spark-gap", cleaned)
        self.assertIn("behind-the-scenes", cleaned)
        self.assertIn("W6REK-R", cleaned)
        self.assertNotIn("\ufffc", cleaned)
        self.assertNotIn("\x07", cleaned)
        self.assertNotIn("Celebrating 89 years", cleaned)

    def test_strips_pua_wingdings_bullets_and_replacement_chars(self) -> None:
        raw_p1 = (
            "PAARA NEWSLETTER\n"
            "\uf0b7 Field Day Setup Checklist\n"
            "\uf0a8\uf020 Bring coax   \uf06f\uf020 Bring battery \ufffd\ue000 extra gear."
        )
        headings = spt.extract_cover_headings(raw_p1)
        self.assertEqual(headings, ["Field Day Setup Checklist"])
        cleaned_p1 = spt.clean_page_1(raw_p1)
        self.assertEqual(
            cleaned_p1,
            "Field Day Setup Checklist Bring coax Bring battery extra gear.",
        )
        cleaned_inner = spt.clean_inner_page("2 PAARAgraphs — April 2026\n\uf0b7\uf020Item one   \uf0be Item two")
        self.assertEqual(cleaned_inner, "Item one Item two")

    def test_strips_page1_masthead_and_extracts_headings(self) -> None:
        raw_p1 = "\n".join(
            [
                "W6ARA",
                "PAARA NEWSLETTER",
                "K6OTA",
                "W6OTX K6YQT",
                "VOLUME 77, NUMBER 6, June 2026",
                "PAARAgraphs",
                "The Official Newsletter of the",
                "Palo Alto Amateur Radio Association, Inc.",
                "The Friendliest Club Around",
                "Celebrating 89 years as an active amateur radio club—Since 1937",
                "https://www.paara.org/",
                "The California Historical Radio Society:",
                "Preserving the Foundations of",
                "Modern Communication.",
                "Rachel Lee",
                "Rachel Lee is the Executive Director of the Cali-",
                "fornia Historical Radio Society (CHRS), where",
                "she leads the mission to preserve electronic communication.",
            ]
        )
        headings = spt.extract_cover_headings(raw_p1)
        self.assertEqual(
            headings,
            [
                "The California Historical Radio Society: Preserving the Foundations of Modern Communication.",
                "Rachel Lee",
            ],
        )
        cleaned_p1 = spt.clean_page_1(raw_p1)
        self.assertNotIn("W6ARA", cleaned_p1)
        self.assertNotIn("K6YQT", cleaned_p1)
        self.assertNotIn("The Official Newsletter", cleaned_p1)
        self.assertIn("California Historical Radio Society (CHRS)", cleaned_p1)

    def test_joins_preposition_wrapped_place_names_and_rejects_contraction_prose(self) -> None:
        dx_p1 = "\n".join(
            [
                "PAARA NEWSLETTER",
                "The KH1/KH7Z DXpedition to",
                "Baker Island",
                "Don Greenbaum, N1DG",
                "The team operated from Baker Island for ten days.",
            ]
        )
        self.assertEqual(
            spt.extract_cover_headings(dx_p1),
            ["The KH1/KH7Z DXpedition to Baker Island", "Don Greenbaum, N1DG"],
        )
        prose_only_p1 = "\n".join(
            [
                "PAARA NEWSLETTER",
                "Welcome to the January 2012 edition of PAARAgraphs. Unbelievably I’m",
                "writing my very first column as President.",
            ]
        )
        self.assertEqual(spt.extract_cover_headings(prose_only_p1), [])


class TestBoilerplateFilteringAndPage1Preservation(unittest.TestCase):
    def test_drops_all_four_standing_back_matter_pages_and_blank_filler(self) -> None:
        p1_elections = "\n".join(
            [
                "W6ARA",
                "PAARA NEWSLETTER",
                "K6OTA",
                "W6OTX K6YQT",
                "VOLUME 75, NUMBER 1, January 2024",
                "PAARAgraphs",
                "The Official Newsletter of the",
                "Palo Alto Amateur Radio Association, Inc.",
                "PAARA Annual Officers Election Results",
                "Congratulations to our newly elected Officers and Board of Directors! "
                "Even if page 1 mentions Appointed Positions, PO Box 911, 145.230, "
                "Weekly Radio Net, Ad Rates, WA6UUT, and Address Service Requested, "
                "page 1 must NEVER be dropped.",
            ]
        )
        p2_article = (
            "2 PAARAgraphs — January 2024 Celebrating 87 years as an active ham radio club—Since 1937\n"
            "Building a Portable 20m Dipole Antenna\n"
            "We tested SWR across the band and checked into local clubs and 145.230 during Field Day."
        )
        p3_blank_header_only = (
            "PAARAgraphs — January 2024 3 Celebrating 87 years as an active ham radio club—Since 1937"
        )
        p4_officers_dir = (
            "PAARAgraphs — January 2024 4 Celebrating 87 years as an active ham radio club—Since 1937\n"
            "Palo Alto Amateur Radio Association, Inc. PO Box 911 Menlo Park, CA 94026\n"
            "Officers President Vice President Appointed Positions Membership Repeater 145.230\n"
            "(Please send changes to PAARAgraphs editor)"
        )
        p5_net_colophon = (
            "5 PAARAgraphs — January 2024 Celebrating 87 years as an active ham radio club—Since 1937\n"
            "HF Rig Loaner Program and PAARA Weekly Radio Net Info every Monday at 8:30 PM on 145.230 MHz.\n"
            "Palo Alto Amateur Radio Association, P.O. Box 911, Menlo Park, CA 94026-0911 "
            "Permission is granted to reprint from this publication with appropriate source credit."
        )
        p6_ad_rates_luncheon = (
            "PAARAgraphs — January 2024 6 Celebrating 87 years as an active ham radio club—Since 1937\n"
            "ARV'S, WA6UUT (SK) WEDNESDAY HAM RADIO LUNCHEON\n"
            "PAARAgraphs Ad Rates — All fees payable in advance by the year with scanner-ready copy or text-only ads."
        )
        p7_mailer_cover = (
            "PAARAgraphs — January 2024 Accept no substitutes. Address Service Requested STAMP"
        )

        drops: dict[str, int] = {}
        rec = spt.build_issue_record(
            2024,
            1,
            [
                p1_elections,
                p2_article,
                p3_blank_header_only,
                p4_officers_dir,
                p5_net_colophon,
                p6_ad_rates_luncheon,
                p7_mailer_cover,
            ],
            drop_counts=drops,
        )
        self.assertEqual(rec["year"], 2024)
        self.assertEqual(rec["month"], 1)
        self.assertEqual(rec["file"], "2024/graph0124.pdf")
        self.assertEqual(rec["page_count"], 7)
        self.assertEqual([pg["p"] for pg in rec["pages"]], [1, 2])
        self.assertIn("PAARA Annual Officers Election Results", rec["headings"])
        self.assertIn("newly elected Officers", rec["pages"][0]["text"])
        self.assertIn("Portable 20m Dipole Antenna", rec["pages"][1]["text"])
        self.assertEqual(drops["empty_after_header"], 1)
        self.assertEqual(drops["officers_directory"], 1)
        self.assertEqual(drops["net_colophon_loaner"], 1)
        self.assertEqual(drops["ad_rates_luncheon"], 1)
        self.assertEqual(drops["mailer_back_cover"], 1)

    def test_fallback_keeps_page1_if_all_pages_empty_after_header_strip(self) -> None:
        raw_pages = [
            "PAARAgraphs — May 2024",
            "PAARAgraphs — May 2024 Address Service Requested STAMP",
        ]
        rec = spt.build_issue_record(2024, 5, raw_pages)
        self.assertEqual(len(rec["pages"]), 1)
        self.assertEqual(rec["pages"][0]["p"], 1)
        self.assertTrue(len(rec["pages"][0]["text"]) > 0)


class TestIncrementalSyncAndPrune(unittest.TestCase):
    def test_incremental_sync_fetches_only_missing_and_prunes_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            nl_json = tmp_path / "newsletters.json"
            out_dir = tmp_path / "paaragraphs"

            nl_json.write_text(
                json.dumps(
                    {
                        "repo": "PAARA-org/PAARAgraphs",
                        "branch": "main",
                        "years": [
                            {"year": 2026, "months": [2, 1]},
                            {"year": 2025, "months": [12]},
                            {"year": 2010, "months": [12]},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            calls: list[list[tuple[int, int]]] = []

            def fake_fetch(repo: str, branch: str, issues: list[tuple[int, int]]):
                self.assertEqual(repo, "PAARA-org/PAARAgraphs")
                self.assertEqual(branch, "main")
                calls.append(list(issues))
                return {
                    (y, m): [
                        f"PAARA NEWSLETTER\nIssue {y}-{m:02d} Cover Story\nBody text for {y}-{m:02d}.",
                        "PAARAgraphs — Test 2026 Address Service Requested STAMP",
                    ]
                    for (y, m) in issues
                }

            # 1. Initial sync: fetches 2025-12, 2026-01, 2026-02 (ignores 2010 < min_year=2011)
            res1 = spt.sync_corpus(
                newsletters_json=nl_json,
                output_dir=out_dir,
                min_year=2011,
                fetch_and_extract_fn=fake_fetch,
            )
            self.assertEqual(res1["total_issues"], 3)
            self.assertEqual(len(calls), 1)
            self.assertEqual(sorted(calls[0]), [(2025, 12), (2026, 1), (2026, 2)])
            self.assertFalse((out_dir / "2010.jsonl").exists())

            # Verify ascending month order in 2026.jsonl
            lines_2026 = [
                json.loads(line)
                for line in (out_dir / "2026.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual([r["month"] for r in lines_2026], [1, 2])

            # 2. Second sync with unchanged newsletters.json: zero network fetches
            res2 = spt.sync_corpus(
                newsletters_json=nl_json,
                output_dir=out_dir,
                min_year=2011,
                fetch_and_extract_fn=fake_fetch,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(res2["fetched"], [])
            self.assertEqual(res2["kept_existing"], 3)

            # 3. Add 2026-03, remove 2026-01, and remove all of 2025
            nl_json.write_text(
                json.dumps(
                    {
                        "repo": "PAARA-org/PAARAgraphs",
                        "branch": "main",
                        "years": [
                            {"year": 2026, "months": [2, 3]},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            res3 = spt.sync_corpus(
                newsletters_json=nl_json,
                output_dir=out_dir,
                min_year=2011,
                fetch_and_extract_fn=fake_fetch,
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], [(2026, 3)])
            self.assertEqual(res3["fetched"], ["2026/graph0326.pdf"])
            self.assertEqual(sorted(res3["pruned"]), ["2025/graph1225.pdf", "2026/graph0126.pdf"])
            self.assertFalse((out_dir / "2025.jsonl").exists())

            updated_2026 = [
                json.loads(line)
                for line in (out_dir / "2026.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual([r["month"] for r in updated_2026], [2, 3])


if __name__ == "__main__":
    unittest.main()
