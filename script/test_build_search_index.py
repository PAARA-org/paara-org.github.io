#!/usr/bin/env python3
"""Unit and golden-query integration tests for script/build-search-index.py.

Run all tests (including golden-query checks against built _site/):
  python3 -m unittest script/test_build_search_index.py

Run unit tests only (skip built _site/ check):
  python3 script/test_build_search_index.py --unit-only
  SEARCH_TEST_UNIT_ONLY=1 python3 -m unittest script/test_build_search_index.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEXER_PATH = REPO_ROOT / "script" / "build-search-index.py"
UNIT_ONLY = os.environ.get("SEARCH_TEST_UNIT_ONLY", "") == "1"


def _load_indexer():
    spec = importlib.util.spec_from_file_location("build_search_index", INDEXER_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


idx = _load_indexer()


def _wrap_page(main_html: str, title: str = "PAARA") -> str:
    return (
        "<!DOCTYPE html><html lang='en-US'><head>"
        f"<title>{title} | Palo Alto Amateur Radio Association</title>"
        "</head><body>"
        "<header><img src='/images/bannersub-900.jpg' alt='PAARA banner'></header>"
        "<div id='content-wrapper'>"
        "<div class='weekly-net'>Weekly net every Monday 8:30pm on N6NFI 145.230 MHz (-) 100Hz</div>"
        "<aside id='sidebar'><nav class='site-navigation'><a href='/nets.html'>Nets</a></nav></aside>"
        f"<section id='main-content'><hr>{main_html}</section>"
        "<section id='footer'><p>PAARA footer boilerplate W6ZZZ</p></section>"
        "</div></body></html>"
    )


class TestTokenizer(unittest.TestCase):
    def test_callsigns_and_suffixes(self) -> None:
        tf, base_len = idx.tokenize_field("Contact W6ARA, N6NFI/R, and W6REK-R or W6ARA-3A-SCV")
        self.assertIn("w6ara", tf)
        self.assertIn("n6nfi/r", tf)
        self.assertIn("n6nfi", tf)
        self.assertIn("w6rek-r", tf)
        self.assertIn("w6rek", tf)
        self.assertIn("w6ara-3a-scv", tf)
        self.assertGreater(base_len, 0)

    def test_frequencies_and_slash_pairs(self) -> None:
        tf, _ = idx.tokenize_field("Repeaters on 145.230 MHz, 144.000, and 147.450/100Hz")
        self.assertIn("145.230", tf)
        self.assertIn("145.23", tf)
        self.assertIn("145", tf)
        self.assertIn("144.000", tf)
        self.assertIn("144", tf)
        self.assertIn("147.450", tf)
        self.assertIn("147.45", tf)
        self.assertIn("147", tf)
        self.assertIn("100hz", tf)

    def test_short_ham_tokens_preserved(self) -> None:
        tokens = "2m 6m cw hf fm am pl tx rx tg 70cm ft8 swr pota sota dmr"
        tf, _ = idx.tokenize_field(tokens)
        for expected in tokens.split():
            self.assertIn(expected, tf, f"Expected ham token {expected!r} to be kept")

    def test_hyphenated_models_and_compounds(self) -> None:
        tf, _ = idx.tokenize_field("Using an IC-7300 with an end-fed antenna")
        for expected in ("ic-7300", "ic7300", "ic", "7300", "end-fed", "endfed", "end", "fed"):
            self.assertIn(expected, tf)

    def test_stopwords_and_possessives_and_placeholders(self) -> None:
        tf, _ = idx.tokenize_field("The Doug's __TOPIC__ AM radio is on the air")
        self.assertNotIn("the", tf)
        self.assertNotIn("is", tf)
        self.assertNotIn("on", tf)
        self.assertNotIn("__topic__", tf)
        self.assertNotIn("topic", tf)
        self.assertIn("doug", tf)
        self.assertIn("am", tf)
        self.assertIn("radio", tf)

    def test_query_frequency_normalization(self) -> None:
        self.assertEqual(idx.tokenize_query("145.230"), ["145.23"])
        self.assertEqual(idx.tokenize_query("145.23"), ["145.23"])
        self.assertEqual(idx.tokenize_query("N6NFI/R"), ["n6nfi/r"])
        self.assertEqual(idx.tokenize_query("POTA/SOTA"), ["pota", "sota"])


class TestExtractionAndBuild(unittest.TestCase):
    def test_strips_boilerplate_and_outside_main(self) -> None:
        html = _wrap_page(
            """
            <h1>Monday Night PAARA Club Net</h1>
            <ul id="markdown-toc"><li><a href="#schedule">TOCONLYWORD</a></li></ul>
            <p>Check in at 8:30pm with Doug KG6LWE. __PLACEHOLDER__</p>
            <img src="/fieldday/flyer.png" alt="W6ARA-3A-SCV Field Day Flyer">
            <div class="gallery-container">
              <img src="/thumb.jpg" alt="IMG_9833.HEIC">
              <p>Showing a fresh selection View all 142</p>
            </div>
            <div class="meetings-archive" data-search-ignore="">
              <h2>Past Meetings</h2>
              <div class="meetings-years-list">W6AWO Richard Dillman</div>
            </div>
            <div class="events-footer" data-search-ignore="true">
              <h2>Past events</h2>
              <ul><li>Computer History Museum</li></ul>
            </div>
            <div class="events-footer">
              <p>KeepableEventsFooterContent</p>
            </div>
            <script>var secretScriptToken = "SCRIPTSHOULDNOTAPPEAR";</script>
            <style>.hidden { content: "STYLESHOULDNOTAPPEAR"; }</style>
            <iframe title="video">IFRAMESHOULDNOTAPPEAR</iframe>
            """
        )
        ext = idx.MainContentExtractor()
        ext.feed(html)
        ext.close()

        self.assertEqual(ext.h1, "Monday Night PAARA Club Net")
        body = ext.body_text
        self.assertIn("KG6LWE", body)
        self.assertIn("W6ARA-3A-SCV", body)
        self.assertIn("KeepableEventsFooterContent", body)
        for forbidden in (
            "145.230",  # from .weekly-net outside #main-content
            "W6ZZZ",  # from #footer
            "TOCONLYWORD",
            "IMG_9833",
            "W6AWO",
            "Computer History Museum",
            "SCRIPTSHOULDNOTAPPEAR",
            "STYLESHOULDNOTAPPEAR",
            "IFRAMESHOULDNOTAPPEAR",
            "__PLACEHOLDER__",
        ):
            self.assertNotIn(forbidden, body)

    def test_symlink_dedup_exclusions_enrichment_and_bm25f(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "_site"
            (root / "_data").mkdir()
            (root / "meetings" / "2026").mkdir(parents=True)
            (root / "meetings" / "2027").mkdir(parents=True)
            (root / "fieldday").mkdir()

            # Source markdown files and symlinks
            (root / "meetings" / "2027" / "202701.md").write_text("# January Monthly Meeting\n", encoding="utf-8")
            (root / "fieldday" / "2026.md").write_text("# Field Day\n", encoding="utf-8")
            os.symlink("meetings/2027/202701.md", root / "meetings.md")
            os.symlink("fieldday/2026.md", root / "fieldday.md")

            (root / "_data" / "meetings.json").write_text(
                json.dumps(
                    {
                        "years": [
                            {
                                "year": 2026,
                                "video_count": 1,
                                "meetings": [
                                    {
                                        "month": "May",
                                        "url": "/meetings/2026/202605.html",
                                        "topic": "Pushing FT8 Decoding Further",
                                        "presenter": "David KD0BTO",
                                        "has_video": True,
                                    }
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Built HTML files in _site
            pages = {
                "index.html": _wrap_page("<p>Welcome to PAARA amateur radio club.</p>"),
                "badges.html": _wrap_page("<h2>How can I order a badge?</h2><p>Order a club name badge.</p>"),
                "search.html": _wrap_page("<h1>Search</h1><div id='site-search'></div>"),
                "google39b1e89a4bce5086.html": "google-site-verification: google39b1e89a4bce5086.html",
                "meetings.html": _wrap_page("<h1>January Monthly Meeting</h1><p>Duplicate symlink copy</p>"),
                "meetings/2027/202701.html": _wrap_page(
                    "<h1>January Monthly Meeting</h1>"
                    "<ul><li><strong>Topic</strong>: How Not to Build a VHF/UHF Receiver</li>"
                    "<li><strong>Presenter</strong>: Justin Giorgi, AI6YM</li></ul>"
                    "<p>Building a VHF/UHF receiver from scratch.</p>"
                ),
                "meetings/2026/202605.html": _wrap_page(
                    "<h1>May Monthly Meeting</h1>"
                    "<p>Deep dive into FT8 weak-signal decoding and WSJT-X.</p>"
                ),
                "fieldday.html": _wrap_page("<h1>Field Day</h1><p>Duplicate symlink copy</p>"),
                "fieldday/2026.html": _wrap_page(
                    "<h1>Field Day</h1><p>Annual Field Day 2026 at Radio Ranch with W6ARA and FT8.</p>"
                ),
                "fieldday/2019.html": _wrap_page(
                    "<h1>Field Day</h1><p>Annual Field Day 2019 operating event.</p>"
                ),
                "events/20261003-payment.html": _wrap_page("<h1>Payment</h1><p>PayPal checkout</p>"),
                "standalone-no-main.html": "<!DOCTYPE html><html><head><title>Standalone Fragment</title></head><body><p>Not a site layout page</p></body></html>",
                "membership/pay.html": _wrap_page("<h1>Membership dues</h1><p>Pay annual PAARA dues via Zelle or PayPal.</p>"),
                "membership.html": _wrap_page(
                    "<h1>Membership Information and Badges</h1>"
                    "<p>Become a PAARA member. Club members enjoy meetings, nets, and membership privileges.</p>"
                ),
                "officers.html": _wrap_page(
                    "<h1>Board Of Directors &amp; Staff</h1>"
                    "<p>PAARA club officers, board members, and appointed directors.</p>"
                ),
                "calendar.html": _wrap_page(
                    "<h1>Calendar</h1>"
                    "<p>Board meetings, club officers, members, and repeater nets on 145.230 MHz.</p>"
                ),
                "pages/dmr-and-fm-repeaters.html": _wrap_page(
                    "<h1>DMR and FM Repeaters</h1>"
                    "<h2>N6NFI/R</h2><p>FM 145.230 MHz (-600 Hz), PL 100 Hz repeater on 2m.</p>"
                    "<h2>W6OTX</h2><p>DMR repeater on 444.475 MHz 70cm.</p>"
                ),
                "setup-guides/equipment/ic-7300.html": _wrap_page(
                    "<h1>IC-7300 Setup Guide</h1><p>Configure the Icom IC-7300 transceiver for CW and FT8.</p>"
                ),
            }
            for rel, content in pages.items():
                p = site / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")

            out_dir = site / "assets" / "data" / "search"
            manifest, core = idx.build_index(site, root, out_dir)

            # Verify output files & schema contract
            self.assertTrue((out_dir / "manifest.json").is_file())
            self.assertTrue((out_dir / "core.json").is_file())
            self.assertEqual(manifest["version"], 1)
            self.assertEqual(
                [s["id"] for s in manifest["sections"]],
                ["club", "meetings", "events", "guides", "newsletters"],
            )
            self.assertEqual(manifest["shards"], [{"id": "core", "kind": "full", "url": "core.json"}])
            self.assertEqual(set(core.keys()), {"params", "docs", "inv"})
            self.assertEqual(set(core["params"].keys()), {"k1", "b", "w", "avgdl", "N"})

            by_url = {d["u"]: d for d in core["docs"]}

            # Exclusions & symlink deduplication
            self.assertNotIn("/meetings.html", by_url)
            self.assertNotIn("/fieldday.html", by_url)
            self.assertNotIn("/search.html", by_url)
            self.assertNotIn("/google39b1e89a4bce5086.html", by_url)
            self.assertNotIn("/events/20261003-payment.html", by_url)
            self.assertNotIn("/standalone-no-main.html", by_url)

            # Kept canonical targets & transactional membership pay page
            self.assertIn("/meetings/2027/202701.html", by_url)
            self.assertIn("/fieldday/2026.html", by_url)
            self.assertIn("/membership/pay.html", by_url)

            # Title & metadata enrichment
            self.assertEqual(
                by_url["/meetings/2026/202605.html"]["t"],
                "Pushing FT8 Decoding Further — May 2026 Meeting",
            )
            self.assertEqual(by_url["/meetings/2026/202605.html"]["p"], "David KD0BTO")
            self.assertEqual(by_url["/meetings/2026/202605.html"]["d"], "2026-05")
            self.assertIn("How Not to Build a VHF/UHF Receiver", by_url["/meetings/2027/202701.html"]["t"])
            self.assertEqual(by_url["/meetings/2027/202701.html"]["p"], "Justin Giorgi, AI6YM")
            self.assertEqual(by_url["/fieldday/2026.html"]["t"], "Field Day 2026")
            self.assertEqual(by_url["/fieldday/2019.html"]["t"], "Field Day 2019")
            self.assertEqual(by_url["/badges.html"]["t"], "PAARA Club Badges")
            self.assertIn("PAARA", by_url["/index.html"]["t"])

            # 3-tier prior boost hierarchy checks
            self.assertEqual(by_url["/officers.html"]["b"], idx.TIER1_BOOST)
            self.assertEqual(by_url["/membership.html"]["b"], idx.TIER1_BOOST)
            self.assertEqual(by_url["/membership/pay.html"]["b"], idx.TIER1_BOOST)
            self.assertEqual(by_url["/pages/dmr-and-fm-repeaters.html"]["b"], idx.TIER1_BOOST)
            self.assertEqual(by_url["/setup-guides/equipment/ic-7300.html"]["b"], idx.TIER2_BOOST)
            self.assertEqual(by_url["/index.html"]["b"], idx.TIER2_BOOST)
            self.assertEqual(by_url["/fieldday/2026.html"]["b"], idx.CURRENT_FIELDDAY_BOOST)
            self.assertEqual(by_url["/calendar.html"]["b"], idx.CALENDAR_BOOST)
            self.assertLessEqual(by_url["/meetings/2026/202605.html"]["b"], 0.97)
            self.assertGreaterEqual(by_url["/meetings/2026/202605.html"]["b"], 0.82)
            self.assertGreater(by_url["/officers.html"]["b"], by_url["/index.html"]["b"])
            self.assertGreater(by_url["/index.html"]["b"], by_url["/calendar.html"]["b"])

            # BM25F ranking checks: Tier 1 core pages outrank calendar & meetings
            for q in ("board", "officers"):
                urls = [r["u"] for r in idx.score_index(core, q)]
                self.assertEqual(urls[0], "/officers.html")
                if "/calendar.html" in urls:
                    self.assertLess(urls.index("/officers.html"), urls.index("/calendar.html"))

            for q in ("membership", "members"):
                urls = [r["u"] for r in idx.score_index(core, q)]
                self.assertIn(urls[0], ("/membership.html", "/membership/pay.html"))
                if "/calendar.html" in urls:
                    self.assertLess(urls.index("/membership.html"), urls.index("/calendar.html"))

            for q in ("repeater", "repeaters"):
                urls = [r["u"] for r in idx.score_index(core, q)]
                self.assertEqual(urls[0], "/pages/dmr-and-fm-repeaters.html")
                if "/calendar.html" in urls:
                    self.assertLess(urls.index("/pages/dmr-and-fm-repeaters.html"), urls.index("/calendar.html"))

            r_freq = idx.score_index(core, "145.23")
            self.assertEqual(r_freq[0]["u"], "/pages/dmr-and-fm-repeaters.html")

            r_fd = idx.score_index(core, "Field Day")
            fd_urls = [r["u"] for r in r_fd]
            self.assertLess(fd_urls.index("/fieldday/2026.html"), fd_urls.index("/fieldday/2019.html"))

            r_dues = idx.score_index(core, "dues")
            self.assertEqual(r_dues[0]["u"], "/membership/pay.html")

            r_model = idx.score_index(core, "IC7300")
            self.assertEqual(r_model[0]["u"], "/setup-guides/equipment/ic-7300.html")

            # Prefix matching
            r_prefix = idx.score_index(core, "repeat")
            self.assertEqual(r_prefix[0]["u"], "/pages/dmr-and-fm-repeaters.html")

            # Fuzzy 1-edit alpha typo works on words >= 5 chars
            r_fuzzy = idx.score_index(core, "repeter")
            self.assertTrue(any(r["u"] == "/pages/dmr-and-fm-repeaters.html" for r in r_fuzzy))

            # Guardrails: NEVER fuzzy-match callsigns or numeric frequencies
            self.assertEqual(idx.score_index(core, "W6ARB"), [])
            self.assertEqual(idx.score_index(core, "145.24"), [])


def _lookup_page_at_offset(po: list[list[int]], offset: int) -> int:
    """Binary-search helper matching search.js pageAtOffset(po, offset)."""
    page = po[0][1]
    for start_off, page_num in po:
        if start_off <= offset:
            page = page_num
        else:
            break
    return page


class TestPaaragraphsShardsAndMultiShardScoring(unittest.TestCase):
    def test_decade_sharding_schema_urls_and_po_offset_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "_site"
            pg_dir = root / "_data" / "paaragraphs"
            pg_dir.mkdir(parents=True)

            newsletters_file = root / "_data" / "newsletters.json"
            newsletters_file.write_text(
                json.dumps({"repo": "PAARA-org/PAARAgraphs", "branch": "main", "years": []}),
                encoding="utf-8",
            )

            # Minimal HTML site
            (site / "newsletter.html").parent.mkdir(parents=True, exist_ok=True)
            (site / "newsletter.html").write_text(
                _wrap_page("<h1>PAARAgraphs Newsletter</h1><p>Archive of PAARAgraphs club newsletters.</p>"),
                encoding="utf-8",
            )

            # Pre-2011 record must be ignored; 2010s and 2020s split into separate deferred shards newest-first.
            long_filler = " ".join(["oscilloscope calibration procedure"] * 220)  # >7,400 chars
            records_by_file = {
                "2010.jsonl": [
                    {
                        "year": 2010,
                        "month": 12,
                        "file": "2010/graph1210.pdf",
                        "page_count": 8,
                        "headings": ["Legacy Pre2011 Issue"],
                        "pages": [{"p": 1, "text": "LEGACY2010TOKEN should not be indexed."}],
                    }
                ],
                "2014.jsonl": [
                    {
                        "year": 2014,
                        "month": 5,
                        "file": "2014/graph0514.pdf",
                        "page_count": 8,
                        "headings": ["Homebrew Transverter Build"],
                        "pages": [{"p": 1, "text": "Building a 1296MHz microwave transverter."}],
                    }
                ],
                "2019.jsonl": [
                    {
                        "year": 2019,
                        "month": 11,
                        "file": "2019/graph1119.pdf",
                        "page_count": 10,
                        "headings": ["Foxhunt Antenna Workshop"],
                        "pages": [{"p": 1, "text": "Tape-measure Yagi attenuator foxhunt build."}],
                    }
                ],
                "2026.jsonl": [
                    {
                        "year": 2026,
                        "month": 1,
                        "file": "2026/graph0126.pdf",
                        "page_count": 10,
                        "headings": [],
                        "pages": [
                            {"p": 1, "text": "  President   Corner\n\nPAGE1MARKER   intro.  "},
                            {"p": 2, "text": "   "},  # empty page skipped cleanly
                            {"p": 3, "text": f"Power supply {long_filler} PAGE3MIDMARKER load tester."},
                            {"p": 6, "text": "Raffle winners and PAGE6TAILMARKER beyond six thousand chars."},
                        ],
                    },
                    {
                        "year": 2026,
                        "month": 6,
                        "file": "2026/graph0626.pdf",
                        "page_count": 10,
                        "headings": ["Field Day 2026 Preparation"],
                        "pages": [{"p": 1, "text": "June Field Day antenna preparation notes."}],
                    },
                ],
            }
            for fname, rows in records_by_file.items():
                (pg_dir / fname).write_text(
                    "\n".join(json.dumps(r) for r in rows) + "\n",
                    encoding="utf-8",
                )

            out_dir = site / "assets" / "data" / "search"
            manifest, core = idx.build_index(
                site,
                root,
                out_dir,
                paaragraphs_dir=pg_dir,
                newsletters_file=newsletters_file,
            )

            self.assertEqual(
                manifest["shards"],
                [
                    {"id": "core", "kind": "full", "url": "core.json"},
                    {"id": "paaragraphs-2020s", "kind": "deferred", "url": "paaragraphs-2020s.json"},
                    {"id": "paaragraphs-2010s", "kind": "deferred", "url": "paaragraphs-2010s.json"},
                ],
            )
            loaded_manifest, shards = idx.load_search_shards(out_dir)
            self.assertEqual(loaded_manifest["shards"], manifest["shards"])
            self.assertEqual(len(shards), 3)
            _, shard_2020s, shard_2010s = shards

            # Newest-first ordering and 2010 exclusion
            self.assertEqual([d["d"] for d in shard_2020s["docs"]], ["2026-06", "2026-01"])
            self.assertEqual([d["d"] for d in shard_2010s["docs"]], ["2019-11", "2014-05"])
            self.assertEqual(idx.score_index(shards, "LEGACY2010TOKEN"), [])

            # Verify exact contract fields on June 2026 doc
            doc_jun = shard_2020s["docs"][0]
            expected_raw = "https://github.com/PAARA-org/PAARAgraphs/blob/main/2026/graph0626.pdf?raw=true"
            self.assertEqual(doc_jun["du"], expected_raw)
            self.assertEqual(doc_jun["u"], f"https://docs.google.com/viewer?url={expected_raw}")
            self.assertEqual(doc_jun["ul"], "PAARAgraphs \u00b7 June 2026 \u00b7 PDF (graph0626.pdf)")
            self.assertEqual(doc_jun["t"], "June 2026 PAARAgraphs")
            self.assertEqual(doc_jun["s"], "newsletters")
            self.assertEqual(doc_jun["d"], "2026-06")
            self.assertEqual(doc_jun["p"], "")
            self.assertEqual(len(doc_jun["l"]), 4)

            # Verify uncapped doc.x (> SNIPPET_MAX_CHARS) and exact po character-offset mapping on Jan 2026 doc
            doc_jan = shard_2020s["docs"][1]
            self.assertGreater(len(doc_jan["x"]), idx.SNIPPET_MAX_CHARS + 1000)
            self.assertEqual([p[1] for p in doc_jan["po"]], [1, 3, 6])
            self.assertEqual(doc_jan["po"][0], [0, 1])

            off_p1 = doc_jan["x"].index("PAGE1MARKER")
            off_p3 = doc_jan["x"].index("PAGE3MIDMARKER")
            off_p6 = doc_jan["x"].index("PAGE6TAILMARKER")
            self.assertEqual(_lookup_page_at_offset(doc_jan["po"], off_p1), 1)
            self.assertEqual(_lookup_page_at_offset(doc_jan["po"], off_p3), 3)
            self.assertEqual(_lookup_page_at_offset(doc_jan["po"], off_p6), 6)
            # Token beyond 6,000 chars is both in doc.x and searchable in inv
            hits_tail = idx.score_index(shards, "PAGE6TAILMARKER")
            self.assertEqual(len(hits_tail), 1)
            self.assertEqual(hits_tail[0]["d"], "2026-01")

            # Rebuilding with only 2020s removes stale 2010s shard from manifest and disk
            (pg_dir / "2014.jsonl").unlink()
            (pg_dir / "2019.jsonl").unlink()
            manifest_2020_only, _ = idx.build_index(site, root, out_dir, paaragraphs_dir=pg_dir)
            self.assertEqual(
                [s["id"] for s in manifest_2020_only["shards"]],
                ["core", "paaragraphs-2020s"],
            )
            self.assertFalse((out_dir / "paaragraphs-2010s.json").exists())

    def test_negative_idf_regression_when_global_df_exceeds_core_n(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "_site"
            pg_dir = root / "_data" / "paaragraphs"
            pg_dir.mkdir(parents=True)

            # Only 2 HTML docs in core (core.params.N == 2)
            for name, body in (
                ("index.html", "<h1>PAARA</h1><p>PAARA radio club home.</p>"),
                ("aboutus.html", "<h1>About PAARA</h1><p>PAARA amateur radio club.</p>"),
            ):
                p = site / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(_wrap_page(body), encoding="utf-8")

            # 6 newsletter docs all containing "paara" and "radio" -> global df = 8 > core.N (2)
            rows = []
            for month in range(1, 7):
                extra = "SPECIALBEACON2026" if month == 4 else "routine"
                rows.append(
                    {
                        "year": 2026,
                        "month": month,
                        "file": f"2026/graph{month:02d}26.pdf",
                        "page_count": 8,
                        "headings": [],
                        "pages": [{"p": 1, "text": f"PAARA amateur radio monthly dispatch {extra}."}],
                    }
                )
            (pg_dir / "2026.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            out_dir = site / "assets" / "data" / "search"
            idx.build_index(site, root, out_dir, paaragraphs_dir=pg_dir)
            _, shards = idx.load_search_shards(out_dir)
            self.assertEqual(shards[0]["params"]["N"], 2)

            res_common = idx.score_index(shards, "PAARA radio")
            self.assertEqual(len(res_common), 8)
            for hit in res_common:
                self.assertGreater(hit["score"], 0.0, f"Expected positive score when df > core.N, got {hit}")

            # Adding high-df "PAARA" to rare "SPECIALBEACON2026" must increase, never subtract from, the hit's score
            rare_only = idx.score_index(shards, "SPECIALBEACON2026")[0]
            rare_plus_common = idx.score_index(shards, "PAARA SPECIALBEACON2026")[0]
            self.assertEqual(rare_only["d"], "2026-04")
            self.assertEqual(rare_plus_common["d"], "2026-04")
            self.assertGreater(rare_plus_common["score"], rare_only["score"])

    def test_per_shard_avgdl_preserves_html_relative_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "_site"
            pg_dir = root / "_data" / "paaragraphs"
            pg_dir.mkdir(parents=True)

            filler = " ".join(["background"] * 350)
            pages = {
                "pages/concise.html": _wrap_page("<h1>Guide Alpha</h1><p>Calibrate the VNA carefully.</p>"),
                "pages/verbose.html": _wrap_page(f"<h1>Guide Beta</h1><p>Calibrate the VNA {filler}.</p>"),
            }
            for rel, html in pages.items():
                p = site / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(html, encoding="utf-8")

            # Huge 2,500-word PDF issues that would skew a pooled avgdl.b by >10x
            pdf_filler = " ".join(["newsletterword"] * 2500)
            rows = [
                {
                    "year": 2025,
                    "month": m,
                    "file": f"2025/graph{m:02d}25.pdf",
                    "page_count": 10,
                    "headings": [],
                    "pages": [{"p": 1, "text": pdf_filler}],
                }
                for m in (1, 2, 3)
            ]
            (pg_dir / "2025.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            out_dir = site / "assets" / "data" / "search"
            idx.build_index(site, root, out_dir, paaragraphs_dir=pg_dir)
            _, shards = idx.load_search_shards(out_dir)
            core = shards[0]

            core_hits = idx.score_index(core, "VNA")
            multi_hits = idx.score_index(shards, "VNA")
            self.assertEqual([h["u"] for h in core_hits], ["/pages/concise.html", "/pages/verbose.html"])
            self.assertEqual([h["u"] for h in multi_hits], ["/pages/concise.html", "/pages/verbose.html"])

            # With per-shard avgdl, exact single-term score ratio between two HTML docs is invariant
            # (~2.35x, whereas pooling a single avgdl across 2,500-word PDFs would flatten it near ~1.1x).
            core_ratio = core_hits[0]["score"] / core_hits[1]["score"]
            multi_ratio = multi_hits[0]["score"] / multi_hits[1]["score"]
            self.assertGreater(multi_ratio, 2.2)
            self.assertAlmostEqual(core_ratio, multi_ratio, places=2)

    def test_synthetic_cross_shard_ranking_priorities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "_site"
            pg_dir = root / "_data" / "paaragraphs"
            (root / "_data").mkdir(parents=True)
            pg_dir.mkdir(parents=True)

            (root / "_data" / "meetings.json").write_text(
                json.dumps(
                    {
                        "years": [
                            {
                                "year": 2026,
                                "meetings": [
                                    {
                                        "month": "February",
                                        "url": "/meetings/2026/202602.html",
                                        "topic": "The Stanford AREDN Project",
                                        "presenter": "Rachel Kinoshita KK6DAC",
                                        "has_video": True,
                                    }
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            pages = {
                "newsletter.html": _wrap_page(
                    "<h1>PAARAgraphs Newsletter</h1><p>Read current and archived PAARAgraphs newsletters.</p>"
                ),
                "officers.html": _wrap_page(
                    "<h1>Board Of Directors &amp; Staff</h1><p>PAARA club officers and board directors.</p>"
                ),
                "pages/dmr-and-fm-repeaters.html": _wrap_page(
                    "<h1>DMR and FM Repeaters</h1><p>N6NFI repeater on 145.230 MHz and W6OTX DMR repeater.</p>"
                ),
                "loan.html": _wrap_page(
                    "<h1>Radio Loan Program</h1><p>HF rig loaner program for borrowing an IC-7300 or FT-920.</p>"
                ),
                "badges.html": _wrap_page(
                    "<h1>PAARA Club Badges</h1><p>Order your engraved PAARA callsign club badge.</p>"
                ),
                "meetings/2026/202602.html": _wrap_page(
                    "<h1>February Monthly Meeting</h1>"
                    "<p>The Stanford AREDN Project mesh network deployment by Rachel Kinoshita KK6DAC.</p>"
                ),
            }
            for rel, html in pages.items():
                p = site / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(html, encoding="utf-8")

            filler = " ".join(["circuit"] * 800)
            rows = [
                {
                    "year": 2026,
                    "month": 2,
                    "file": "2026/graph0226.pdf",
                    "page_count": 10,
                    "headings": ["The Stanford AREDN Project"],
                    "pages": [
                        {
                            "p": 1,
                            "text": (
                                "Upcoming meeting preview: The Stanford AREDN Project by Rachel Kinoshita KK6DAC. "
                                "Board officers met to discuss repeater maintenance, HF rig loaner program, and club badges."
                            ),
                        },
                        {
                            "p": 2,
                            "text": f"Quarter-wave 75-ohm coax impedance transformer with EL750B load tester. {filler}",
                        },
                    ],
                }
            ]
            (pg_dir / "2026.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            out_dir = site / "assets" / "data" / "search"
            idx.build_index(site, root, out_dir, paaragraphs_dir=pg_dir)
            _, shards = idx.load_search_shards(out_dir)

            self.assertEqual(idx.score_index(shards, "PAARAgraphs")[0]["u"], "/newsletter.html")
            self.assertEqual(idx.score_index(shards, "newsletter")[0]["u"], "/newsletter.html")
            self.assertEqual(idx.score_index(shards, "officers")[0]["u"], "/officers.html")
            self.assertEqual(idx.score_index(shards, "repeater")[0]["u"], "/pages/dmr-and-fm-repeaters.html")
            self.assertEqual(idx.score_index(shards, "loan")[0]["u"], "/loan.html")
            self.assertEqual(idx.score_index(shards, "badges")[0]["u"], "/badges.html")

            # Same-month meeting page outranks newsletter front-page preview
            aredn_hits = idx.score_index(shards, "Stanford AREDN")
            self.assertEqual(aredn_hits[0]["u"], "/meetings/2026/202602.html")
            self.assertEqual(aredn_hits[1]["s"], "newsletters")

            # Newsletter-exclusive technical article surfaces at #1
            excl_hits = idx.score_index(shards, "EL750B")
            self.assertEqual(len(excl_hits), 1)
            self.assertEqual(excl_hits[0]["s"], "newsletters")
            self.assertEqual(excl_hits[0]["d"], "2026-02")

            # Section filter isolates newsletter hits
            only_news = idx.score_index(shards, "Stanford AREDN", section="newsletters")
            self.assertEqual(len(only_news), 1)
            self.assertEqual(only_news[0]["s"], "newsletters")


class TestBuiltSiteGoldenQueries(unittest.TestCase):
    """Integration tests against the built _site/assets/data/search/ index."""

    @classmethod
    def setUpClass(cls) -> None:
        if UNIT_ONLY:
            raise unittest.SkipTest("Skipping built _site golden tests (--unit-only)")
        cls.search_dir = REPO_ROOT / "_site" / "assets" / "data" / "search"
        manifest_path = cls.search_dir / "manifest.json"
        core_path = cls.search_dir / "core.json"
        if not manifest_path.is_file() or not core_path.is_file():
            raise AssertionError(
                f"Built search index not found at {cls.search_dir}. "
                "Run `bundle exec jekyll build && python3 script/build-search-index.py` first "
                "(or pass --unit-only for offline unit tests)."
            )
        cls.manifest, cls.all_shards = idx.load_search_shards(cls.search_dir)
        cls.core = cls.all_shards[0]

    def test_manifest_and_core_sanity(self) -> None:
        self.assertEqual(self.manifest["version"], 1)
        self.assertGreater(self.core["params"]["N"], 150)
        urls = {d["u"] for d in self.core["docs"]}
        self.assertNotIn("/meetings.html", urls)
        self.assertNotIn("/fieldday.html", urls)
        self.assertNotIn("/search.html", urls)
        self.assertNotIn("/google39b1e89a4bce5086.html", urls)
        self.assertIn("/membership/pay.html", urls)
        self.assertFalse(any(u.startswith("/events/") and u.endswith("-payment.html") for u in urls))

    def test_all_tier1_urls_exist_in_index(self) -> None:
        urls = {d["u"] for d in self.core["docs"]}
        missing = sorted(idx.TIER1_CORE_URLS - urls)
        self.assertEqual(missing, [], f"Tier-1 core URL(s) missing from built index (renamed/deleted?): {missing}")

    def test_officers_snippet_retains_multiple_kn6_callsigns(self) -> None:
        officers = next((d for d in self.core["docs"] if d["u"] == "/officers.html"), None)
        self.assertIsNotNone(officers, "Expected /officers.html in built index")
        snippet = officers["x"]
        kn6_calls = sorted(set(m.upper() for m in re.findall(r"\bkn6[a-z]{1,3}\b", snippet, re.IGNORECASE)))
        self.assertGreaterEqual(
            len(kn6_calls),
            3,
            f"Expected >=3 distinct KN6* callsigns in /officers.html doc.x (len={len(snippet)}), got {kn6_calls}",
        )

    def test_no_meetings_template_cross_contamination(self) -> None:
        # A presenter from one meeting must not leak into all ~198 meeting pages via meetings-template.md.
        meeting_docs = [d for d in self.core["docs"] if d["s"] == "meetings"]
        hits = idx.score_index(self.core, "W6AWO", limit=200)
        self.assertGreaterEqual(len(hits), 1)
        self.assertLess(len(hits), max(15, len(meeting_docs) // 4))

    def _assert_ranks_above_calendar_and_meetings(self, query: str, target_urls: tuple[str, ...], top_k: int = 2) -> None:
        results = idx.score_index(self.core, query, limit=30)
        urls = [r["u"] for r in results]
        matching = [urls.index(u) for u in target_urls if u in urls]
        self.assertTrue(matching, f"Expected one of {target_urls} for {query!r}, got {urls[:10]}")
        best_rank = min(matching)
        self.assertLess(best_rank, top_k, f"Expected one of {target_urls} in top {top_k} for {query!r}, got {urls[:5]}")
        if "/calendar.html" in urls:
            self.assertLess(
                best_rank,
                urls.index("/calendar.html"),
                f"Expected {target_urls} above /calendar.html for {query!r}, got {urls[:10]}",
            )
        meeting_ranks = [i for i, u in enumerate(urls) if u.startswith("/meetings/")]
        if meeting_ranks:
            self.assertLess(
                best_rank,
                meeting_ranks[0],
                f"Expected {target_urls} above any /meetings/ page for {query!r}, got {urls[:10]}",
            )

    def test_golden_query_board_and_officers(self) -> None:
        self._assert_ranks_above_calendar_and_meetings("board", ("/officers.html",), top_k=2)
        self._assert_ranks_above_calendar_and_meetings("officers", ("/officers.html",), top_k=2)

    def test_golden_query_membership_and_members(self) -> None:
        self._assert_ranks_above_calendar_and_meetings("membership", ("/membership.html", "/membership/pay.html"), top_k=2)
        self._assert_ranks_above_calendar_and_meetings("members", ("/membership.html", "/membership/pay.html"), top_k=2)

    def test_golden_query_repeater_and_repeaters(self) -> None:
        self._assert_ranks_above_calendar_and_meetings("repeater", ("/pages/dmr-and-fm-repeaters.html",), top_k=3)
        self._assert_ranks_above_calendar_and_meetings("repeaters", ("/pages/dmr-and-fm-repeaters.html",), top_k=2)

    def test_golden_query_frequency_145_23(self) -> None:
        top3 = [r["u"] for r in idx.score_index(self.core, "145.23", limit=3)]
        self.assertTrue(
            "/nets.html" in top3 or "/pages/dmr-and-fm-repeaters.html" in top3,
            f"Expected /nets.html or /pages/dmr-and-fm-repeaters.html in top 3, got {top3}",
        )

    def test_golden_query_w6ara(self) -> None:
        top5 = [r["u"] for r in idx.score_index(self.core, "W6ARA", limit=5)]
        self.assertGreaterEqual(len(top5), 1)
        self.assertTrue(
            any(u in ("/aboutus.html", "/officers.html") or u.startswith("/fieldday/") for u in top5),
            f"Unexpected top 5 for W6ARA: {top5}",
        )

    def test_golden_query_field_day_recency(self) -> None:
        symlinks = idx.detect_root_symlinks(REPO_ROOT)
        latest_fd = symlinks.get("/fieldday.html", "/fieldday/2026.html")
        results = idx.score_index(self.core, "Field Day", limit=15)
        urls = [r["u"] for r in results]
        self.assertIn(latest_fd, urls[:5], f"Expected {latest_fd} in top 5, got {urls[:5]}")
        latest_rank = urls.index(latest_fd)
        older_fds = [u for u in urls if u.startswith("/fieldday/20") and u != latest_fd and "-safety-" not in u]
        for older in older_fds:
            self.assertLess(
                latest_rank,
                urls.index(older),
                f"Expected {latest_fd} above {older}, got {urls}",
            )

    def test_golden_query_dues(self) -> None:
        top3 = [r["u"] for r in idx.score_index(self.core, "dues", limit=3)]
        self.assertTrue(
            "/membership.html" in top3 or "/membership/pay.html" in top3,
            f"Expected /membership.html or /membership/pay.html in top 3, got {top3}",
        )

    def test_golden_query_ft8(self) -> None:
        top5 = [r["u"] for r in idx.score_index(self.core, "FT8", limit=5)]
        self.assertGreaterEqual(len(top5), 1)
        self.assertTrue(
            any(u.startswith("/meetings/") or u.startswith("/fieldday/") for u in top5),
            f"Expected a meeting or Field Day page in top 5 for FT8, got {top5}",
        )

    def test_manifest_and_paaragraphs_shards_contract(self) -> None:
        self.assertIn({"id": "newsletters", "label": "PAARAgraphs"}, self.manifest["sections"])
        self.assertEqual(
            self.manifest["shards"],
            [
                {"id": "core", "kind": "full", "url": "core.json"},
                {"id": "paaragraphs-2020s", "kind": "deferred", "url": "paaragraphs-2020s.json"},
                {"id": "paaragraphs-2010s", "kind": "deferred", "url": "paaragraphs-2010s.json"},
            ],
        )
        self.assertEqual(len(self.all_shards), 3)
        _, shard_2020s, shard_2010s = self.all_shards
        self.assertGreaterEqual(shard_2020s["params"]["N"], 78)
        self.assertEqual(shard_2010s["params"]["N"], 106)

        # Verify newest-first ordering anddecade bounds
        dates_2020s = [d["d"] for d in shard_2020s["docs"]]
        dates_2010s = [d["d"] for d in shard_2010s["docs"]]
        self.assertEqual(dates_2020s, sorted(dates_2020s, reverse=True))
        self.assertEqual(dates_2010s, sorted(dates_2010s, reverse=True))
        self.assertTrue(all(int(d[:4]) >= 2020 for d in dates_2020s))
        self.assertTrue(all(2011 <= int(d[:4]) <= 2019 for d in dates_2010s))

        # Check schema, URL format, uncapped x, and po offset invariants across all PAARAgraphs docs
        uncapped_count = 0
        for doc in shard_2020s["docs"] + shard_2010s["docs"]:
            self.assertEqual(doc["s"], "newsletters")
            self.assertEqual(doc["p"], "")
            self.assertTrue(doc["du"].startswith("https://github.com/PAARA-org/PAARAgraphs/blob/main/"))
            self.assertTrue(doc["du"].endswith(".pdf?raw=true"))
            self.assertEqual(doc["u"], f"https://docs.google.com/viewer?url={doc['du']}")
            self.assertRegex(doc["ul"], r"^PAARAgraphs · [A-Z][a-z]+ 20\d{2} · PDF \(graph\d{4}\.pdf\)$")
            self.assertGreaterEqual(doc["b"], 0.72)
            self.assertLessEqual(doc["b"], 0.88)
            self.assertGreater(len(doc["x"]), 0)
            if len(doc["x"]) > idx.SNIPPET_MAX_CHARS:
                uncapped_count += 1
            po = doc["po"]
            self.assertGreaterEqual(len(po), 1)
            self.assertEqual(po[0][0], 0)
            prev_off = -1
            prev_page = 0
            for start_off, page_num in po:
                self.assertGreater(start_off, prev_off)
                self.assertLess(start_off, len(doc["x"]))
                self.assertGreater(page_num, prev_page)
                prev_off = start_off
                prev_page = page_num
        self.assertGreater(uncapped_count, 100, "Expected most PAARAgraphs issues to have uncapped doc.x > 6000 chars")

        # Cross-check exact page text start offsets on 2026.jsonl against built shard_2020s docs
        by_date_2020s = {d["d"]: d for d in shard_2020s["docs"]}
        for line in (REPO_ROOT / "_data" / "paaragraphs" / "2026.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            doc = by_date_2020s[f"{rec['year']:04d}-{rec['month']:02d}"]
            kept_pages = [
                (int(p["p"]), idx.clean_whitespace(p["text"]))
                for p in rec["pages"]
                if idx.clean_whitespace(p["text"])
            ]
            self.assertEqual(len(doc["po"]), len(kept_pages))
            for (start_off, page_num), (expected_p, expected_text) in zip(doc["po"], kept_pages):
                self.assertEqual(page_num, expected_p)
                self.assertTrue(
                    doc["x"].startswith(expected_text, start_off),
                    f"Mismatch at {doc['d']} p.{page_num} offset {start_off}",
                )

    def test_multi_shard_high_df_terms_have_positive_scores(self) -> None:
        # Terms whose global df across 440 docs exceeds core.params.N (256) must never produce negative IDF.
        for q in ("PAARA", "amateur radio", "ham radio club", "meeting"):
            hits = idx.score_index(self.all_shards, q, limit=10)
            self.assertGreater(len(hits), 0, f"Expected hits for high-df query {q!r}")
            for h in hits:
                self.assertGreater(h["score"], 0.0, f"Negative or zero score for {q!r}: {h}")

    def test_per_shard_avgdl_preserves_html_score_ratios_on_built_site(self) -> None:
        # Find an exact token present in >=2 core HTML docs and 0 PAARAgraphs docs:
        # under per-shard avgdl, the relative score ratio of those HTML docs must match core-only scoring.
        pg_vocab = set(self.all_shards[1]["inv"]) | set(self.all_shards[2]["inv"])
        candidate_tok = None
        for tok, postings in self.core["inv"].items():
            if len(postings) >= 3 and tok not in pg_vocab and re.fullmatch(r"[a-z0-9]{6,}", tok):
                # Ensure no prefix collisions either
                if not any(other != tok and other.startswith(tok) for sh in self.all_shards for other in sh["inv"]):
                    candidate_tok = tok
                    break
        self.assertIsNotNone(candidate_tok, "Expected at least one core-only token with >=3 postings")
        core_hits = idx.score_index(self.core, candidate_tok, limit=5)
        multi_hits = idx.score_index(self.all_shards, candidate_tok, limit=5)
        self.assertEqual([h["u"] for h in core_hits], [h["u"] for h in multi_hits])
        self.assertAlmostEqual(
            core_hits[0]["score"] / core_hits[1]["score"],
            multi_hits[0]["score"] / multi_hits[1]["score"],
            places=3,
        )

    def test_golden_newsletter_hub_ranks_first_across_all_shards(self) -> None:
        for q in ("PAARAgraphs", "newsletter", "newsletters"):
            hits = idx.score_index(self.all_shards, q, limit=5)
            self.assertGreaterEqual(len(hits), 1)
            self.assertEqual(
                hits[0]["u"],
                "/newsletter.html",
                f"Expected /newsletter.html #1 for {q!r}, got {[h['u'] for h in hits[:3]]}",
            )

    def test_golden_tier1_core_pages_outrank_newsletters_across_all_shards(self) -> None:
        expectations = [
            ("officers", ("/officers.html",)),
            ("board", ("/officers.html",)),
            ("repeater", ("/pages/dmr-and-fm-repeaters.html",)),
            ("repeaters", ("/pages/dmr-and-fm-repeaters.html",)),
            ("loan", ("/loan.html",)),
            ("loaner", ("/loan.html",)),
            ("badge", ("/badges.html",)),
            ("badges", ("/badges.html",)),
            ("membership", ("/membership.html", "/membership/pay.html")),
            ("members", ("/membership.html", "/membership/pay.html")),
            ("dues", ("/membership/pay.html", "/membership.html")),
        ]
        for q, expected_top in expectations:
            hits = idx.score_index(self.all_shards, q, limit=10)
            self.assertGreaterEqual(len(hits), 1, f"No hits for {q!r}")
            self.assertIn(
                hits[0]["u"],
                expected_top,
                f"Expected #1 in {expected_top} for {q!r} across all shards, got {[(h['u'], h['score']) for h in hits[:4]]}",
            )

    def test_golden_same_month_meeting_outranks_newsletter_preview(self) -> None:
        cases = [
            ("Stanford AREDN", "/meetings/2026/202602.html", "2026-02"),
            ("Pushing FT8 Decoding Further", "/meetings/2026/202605.html", "2026-05"),
            ("30-Year Late QSO", "/meetings/2026/202601.html", "2026-01"),
            ("FT5ZM Amsterdam Island", "/meetings/2019/201902.html", "2019-02"),
        ]
        for query, meeting_url, month_date in cases:
            hits = idx.score_index(self.all_shards, query, limit=10)
            urls = [h["u"] for h in hits]
            self.assertEqual(
                urls[0],
                meeting_url,
                f"Expected {meeting_url} #1 for {query!r}, got {[(h['t'], h['u'], h['score']) for h in hits[:4]]}",
            )
            nl_ranks = [i for i, h in enumerate(hits) if h["s"] == "newsletters" and h["d"] == month_date]
            if nl_ranks:
                self.assertLess(0, nl_ranks[0])

    def test_golden_newsletter_exclusive_articles_surface_cleanly(self) -> None:
        cases = [
            ("EL750B", "2026-01"),
            ("MMANA-GAL", "2026-02"),
            ("nonmachinable surcharge", "2026-03"),
            ("Si Tous Les Gars Du Monde", "2018-02"),
            ("Motorcycle Mobile KM6LQZ", "2018-03"),
        ]
        for query, expected_date in cases:
            hits = idx.score_index(self.all_shards, query, limit=5)
            self.assertGreaterEqual(len(hits), 1, f"Expected newsletter hit for {query!r}")
            self.assertEqual(hits[0]["s"], "newsletters", f"Expected newsletter #1 for {query!r}, got {hits[0]}")
            self.assertEqual(hits[0]["d"], expected_date, f"Expected {expected_date} #1 for {query!r}, got {hits[:3]}")

    def test_built_site_boolean_phrase_and_exclusion_queries(self) -> None:
        # Strict AND-by-default prunes single-word tail when >=1 doc matches all words
        strict_hits, strict_meta = idx.score_index(self.all_shards, "Stanford AREDN", limit=50, return_meta=True)
        self.assertFalse(strict_meta["partial_fallback"])
        self.assertGreaterEqual(len(strict_hits), 2)
        for h in strict_hits:
            blob = f"{h['t']} {h['p']} {h['x']}".lower()
            self.assertIn("stanford", blob)
            self.assertIn("aredn", blob)

        # Unquoted 0-full-match multi-word query triggers graceful partial fallback, whereas uppercase AND returns 0
        fb_hits, fb_meta = idx.score_index(self.all_shards, "repeater unknownxyztoken99", limit=10, return_meta=True)
        self.assertTrue(fb_meta["partial_fallback"])
        self.assertEqual(fb_hits[0]["u"], "/pages/dmr-and-fm-repeaters.html")

        explicit_hits, explicit_meta = idx.score_index(
            self.all_shards, "repeater AND unknownxyztoken99", limit=10, return_meta=True
        )
        self.assertFalse(explicit_meta["partial_fallback"])
        self.assertEqual(explicit_hits, [])

        # Exact phrase + exclusion on real corpus
        fox_hits, fox_meta = idx.score_index(self.all_shards, '"fox hunt"', limit=10, return_meta=True)
        self.assertFalse(fox_meta["partial_fallback"])
        self.assertGreaterEqual(len(fox_hits), 1)
        for h in fox_hits:
            self.assertRegex(f"{h['t']} {h['x']}".lower(), r"(?<![a-z0-9])fox[^a-z0-9]+hunt(?![a-z0-9])")

        no_dmr = idx.score_index(self.all_shards, "repeater -dmr", limit=20)
        self.assertGreaterEqual(len(no_dmr), 1)
        self.assertNotIn("/pages/dmr-and-fm-repeaters.html", [h["u"] for h in no_dmr])


class TestDynamicDecadesAndBooleanPhraseQueries(unittest.TestCase):
    def test_dynamic_2030s_decade_rollover_and_stale_shard_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "_site"
            pg_dir = root / "_data" / "paaragraphs"
            pg_dir.mkdir(parents=True)

            (site / "index.html").parent.mkdir(parents=True, exist_ok=True)
            (site / "index.html").write_text(_wrap_page("<h1>PAARA</h1><p>Welcome to PAARA.</p>"), encoding="utf-8")

            records_by_file = {
                "2018.jsonl": [
                    {
                        "year": 2018,
                        "month": 4,
                        "file": "2018/graph0418.pdf",
                        "page_count": 8,
                        "headings": [],
                        "pages": [{"p": 1, "text": "April 2018 antenna workshop."}],
                    }
                ],
                "2026.jsonl": [
                    {
                        "year": 2026,
                        "month": 6,
                        "file": "2026/graph0626.pdf",
                        "page_count": 10,
                        "headings": [],
                        "pages": [{"p": 1, "text": "June 2026 Field Day report."}],
                    }
                ],
                "2030.jsonl": [
                    {
                        "year": 2030,
                        "month": 1,
                        "file": "2030/graph0130.pdf",
                        "page_count": 10,
                        "headings": ["Solar Cycle 26 Kickoff"],
                        "pages": [{"p": 1, "text": "January 2030 10-meter opening."}],
                    }
                ],
                "2034.jsonl": [
                    {
                        "year": 2034,
                        "month": 9,
                        "file": "2034/graph0934.pdf",
                        "page_count": 10,
                        "headings": ["Lunar Relay Experiment"],
                        "pages": [{"p": 1, "text": "September 2034 EME moonbounce experiment."}],
                    }
                ],
            }
            for fname, rows in records_by_file.items():
                (pg_dir / fname).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            out_dir = site / "assets" / "data" / "search"
            out_dir.mkdir(parents=True, exist_ok=True)
            # Pre-seed a stale future shard file to verify automatic cleanup
            (out_dir / "paaragraphs-2040s.json").write_text("{}", encoding="utf-8")

            manifest, _ = idx.build_index(site, root, out_dir, paaragraphs_dir=pg_dir)
            self.assertEqual(
                manifest["shards"],
                [
                    {"id": "core", "kind": "full", "url": "core.json"},
                    {"id": "paaragraphs-2030s", "kind": "deferred", "url": "paaragraphs-2030s.json"},
                    {"id": "paaragraphs-2020s", "kind": "deferred", "url": "paaragraphs-2020s.json"},
                    {"id": "paaragraphs-2010s", "kind": "deferred", "url": "paaragraphs-2010s.json"},
                ],
            )
            self.assertFalse((out_dir / "paaragraphs-2040s.json").exists())

            _, shards = idx.load_search_shards(out_dir)
            self.assertEqual(len(shards), 4)
            shard_2030s = shards[1]
            self.assertEqual([d["d"] for d in shard_2030s["docs"]], ["2034-09", "2030-01"])
            self.assertEqual(idx.score_index(shards, "moonbounce")[0]["d"], "2034-09")

            # Rebuilding with empty paaragraphs_dir cleans up all paaragraphs-*s.json shards
            for p in pg_dir.glob("*.jsonl"):
                p.unlink()
            manifest_empty, _ = idx.build_index(site, root, out_dir, paaragraphs_dir=pg_dir)
            self.assertEqual(manifest_empty["shards"], [{"id": "core", "kind": "full", "url": "core.json"}])
            self.assertEqual(list(out_dir.glob("paaragraphs-*s.json")), [])

    def _build_boolean_fixture(self, root: Path) -> dict[str, object]:
        site = root / "_site"
        pages = {
            "both-fox-hunt.html": _wrap_page(
                "<h1>Spring Picnic</h1><p>Join our multi-transmitter Fox Hunt in Cupertino Park.</p>"
            ),
            "hyphen-fox-hunt.html": _wrap_page(
                "<h1>Direction Finding</h1><p>Bring a tape-measure Yagi for the fox-hunt activity.</p>"
            ),
            "nonadjacent-fox-hunt.html": _wrap_page(
                "<h1>Wildlife Log</h1><p>A red fox walked past while we continued to hunt for signals.</p>"
            ),
            "only-fox.html": _wrap_page(
                "<h1>Transmitter Box</h1><p>PicoFox beacon telemetry controller battery check.</p>"
            ),
            "internet-only.html": _wrap_page(
                "<h1>Broadband Link</h1><p>High-speed internet access over wireless backhaul.</p>"
            ),
            "monday-net.html": _wrap_page(
                "<h1>Weekly Check-In</h1><p>Join the Monday evening radio net on 2 meters.</p>"
            ),
            "ic7300-guide.html": _wrap_page(
                "<h1>IC-7300 Transceiver</h1><p>Configure the Icom IC-7300 and UTF-8 cat control.</p>"
            ),
            "ft920-guide.html": _wrap_page(
                "<h1>FT-920 Transceiver</h1><p>Configure the Yaesu FT-920 HF radio for SSB and CW.</p>"
            ),
            "chirp-only.html": _wrap_page(
                "<h1>CHIRP Programming</h1><p>Program handheld repeater memories with CHIRP software.</p>"
            ),
            "radiosonde-only.html": _wrap_page(
                "<h1>Weather Balloon</h1><p>Tracking upper-air radiosonde telemetry payloads on UHF.</p>"
            ),
            "pota-and-sota.html": _wrap_page(
                "<h1>Portable Operating</h1><p>Activate both POTA parks and SOTA summits on QRP gear.</p>"
            ),
            "pota-only.html": _wrap_page(
                "<h1>Park Portable</h1><p>Weekend POTA park activation with a vertical antenna.</p>"
            ),
            "sota-only.html": _wrap_page(
                "<h1>Summit Portable</h1><p>Mountain hike SOTA summit activation on 20 meters.</p>"
            ),
        }
        for rel, html in pages.items():
            p = site / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(html, encoding="utf-8")

        _, core = idx.build_index(site, root)
        return core

    def test_strict_and_by_default_and_graceful_partial_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = self._build_boolean_fixture(Path(tmp))

            # >=1 doc matches both "fox" and "hunt": strict AND prunes single-word partial tail (/only-fox.html)
            hits, meta = idx.score_index(core, "fox hunt", return_meta=True)
            urls = [h["u"] for h in hits]
            self.assertFalse(meta["partial_fallback"])
            self.assertIn("/both-fox-hunt.html", urls)
            self.assertIn("/hyphen-fox-hunt.html", urls)
            self.assertIn("/nonadjacent-fox-hunt.html", urls)
            self.assertNotIn("/only-fox.html", urls)

            # 0 docs match both "chirp" and "radiosonde": unquoted query falls back to partial matches
            fb_hits, fb_meta = idx.score_index(core, "chirp radiosonde", return_meta=True)
            self.assertTrue(fb_meta["partial_fallback"])
            self.assertEqual({h["u"] for h in fb_hits}, {"/chirp-only.html", "/radiosonde-only.html"})

            # Lowercase "and" is natural prose stopword -> still allows partial fallback
            lower_hits, lower_meta = idx.score_index(core, "chirp and radiosonde", return_meta=True)
            self.assertTrue(lower_meta["partial_fallback"])
            self.assertEqual({h["u"] for h in lower_hits}, {"/chirp-only.html", "/radiosonde-only.html"})

            # Explicit uppercase AND disables partial fallback -> returns 0 hits when 0 docs match all clauses
            and_hits, and_meta = idx.score_index(core, "chirp AND radiosonde", return_meta=True)
            self.assertFalse(and_meta["partial_fallback"])
            self.assertTrue(and_meta["explicit_and"])
            self.assertEqual(and_hits, [])

            # Quoted phrase also disables partial fallback when combined with an unmatched clause
            q_hits, q_meta = idx.score_index(core, '"Fox Hunt" radiosonde', return_meta=True)
            self.assertFalse(q_meta["partial_fallback"])
            self.assertTrue(q_meta["has_quoted_phrase"])
            self.assertEqual(q_hits, [])

    def test_or_operator_union_precedence_and_multi_branch_boost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = self._build_boolean_fixture(Path(tmp))

            # POTA OR SOTA returns union and ranks doc containing BOTH above single-branch docs
            or_hits, or_meta = idx.score_index(core, "POTA OR SOTA", return_meta=True)
            or_urls = [h["u"] for h in or_hits]
            self.assertFalse(or_meta["partial_fallback"])
            self.assertEqual(set(or_urls), {"/pota-and-sota.html", "/pota-only.html", "/sota-only.html"})
            self.assertEqual(or_urls[0], "/pota-and-sota.html")

            # Case-insensitive "or" and conjunction precedence: `portable pota or sota` => portable AND (pota OR sota)
            prec_hits = idx.score_index(core, "summit pota or sota")
            self.assertEqual({h["u"] for h in prec_hits}, {"/pota-and-sota.html", "/sota-only.html"})

    def test_exact_phrase_word_boundaries_curly_quotes_and_no_fuzzy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = self._build_boolean_fixture(Path(tmp))

            # "fox hunt" matches "Fox Hunt" and "fox-hunt", but rejects non-adjacent "fox ... hunt"
            phrase_hits = idx.score_index(core, '"fox hunt"')
            self.assertEqual({h["u"] for h in phrase_hits}, {"/both-fox-hunt.html", "/hyphen-fox-hunt.html"})

            # Curly quotes and unclosed trailing quote (>=2 chars) behave as exact phrase
            curly_hits = idx.score_index(core, "\u201cfox hunt\u201d")
            self.assertEqual({h["u"] for h in curly_hits}, {"/both-fox-hunt.html", "/hyphen-fox-hunt.html"})
            unclosed_hits = idx.score_index(core, '"fox hunt')
            self.assertEqual({h["u"] for h in unclosed_hits}, {"/both-fox-hunt.html", "/hyphen-fox-hunt.html"})

            # Word-boundary check: "net" matches standalone "net" but NOT inside "internet"
            net_hits = idx.score_index(core, '"net"')
            self.assertEqual([h["u"] for h in net_hits], ["/monday-net.html"])

            # Typo-fuzzy expansion is NEVER applied inside quotes (whereas unquoted "radiosond" / "transciever" can fuzzy-match)
            self.assertTrue(len(idx.score_index(core, "transciever")) >= 1)
            self.assertEqual(idx.score_index(core, '"transciever"'), [])

    def test_exclusions_and_hyphenated_model_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = self._build_boolean_fixture(Path(tmp))

            # Hyphenated models IC-7300, FT-920, UTF-8 must NEVER be misinterpreted as exclusions!
            self.assertEqual(idx.score_index(core, "IC-7300")[0]["u"], "/ic7300-guide.html")
            self.assertEqual(idx.score_index(core, "FT-920")[0]["u"], "/ft920-guide.html")
            self.assertEqual(idx.score_index(core, "UTF-8")[0]["u"], "/ic7300-guide.html")

            # -word exclusion filters out matching doc
            trans_hits = idx.score_index(core, "transceiver -IC-7300")
            self.assertEqual([h["u"] for h in trans_hits], ["/ft920-guide.html"])

            # -"exact phrase" exclusion filters out matching phrase docs while keeping non-adjacent fox+hunt doc
            ex_phrase_hits = idx.score_index(core, 'fox hunt -"fox hunt"')
            self.assertEqual([h["u"] for h in ex_phrase_hits], ["/nonadjacent-fox-hunt.html"])

            # Exclusions remain strictly enforced during partial-match fallback
            fb_ex_hits, fb_ex_meta = idx.score_index(core, "chirp radiosonde -radiosonde", return_meta=True)
            self.assertTrue(fb_ex_meta["partial_fallback"])
            self.assertEqual([h["u"] for h in fb_ex_hits], ["/chirp-only.html"])

            # Exclusion-only query with zero positive clauses returns 0 hits
            self.assertEqual(idx.score_index(core, "-transceiver"), [])
            self.assertEqual(idx.score_index(core, '-"fox hunt"'), [])


if __name__ == "__main__":
    if "--unit-only" in sys.argv:
        UNIT_ONLY = True
        sys.argv.remove("--unit-only")
    unittest.main()
