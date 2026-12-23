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
            self.assertEqual([s["id"] for s in manifest["sections"]], ["club", "meetings", "events", "guides"])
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
        cls.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        cls.core = json.loads(core_path.read_text(encoding="utf-8"))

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


if __name__ == "__main__":
    if "--unit-only" in sys.argv:
        UNIT_ONLY = True
        sys.argv.remove("--unit-only")
    unittest.main()
