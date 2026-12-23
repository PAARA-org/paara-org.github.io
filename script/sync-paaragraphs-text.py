#!/usr/bin/env python3
"""Synchronize extracted page text for PAARAgraphs PDFs (2011–present).

Reads `_data/newsletters.json`, incrementally downloads and extracts any missing
monthly PDFs from `PAARA-org/PAARAgraphs` (using `pdftotext` when available, with
automatic fallback to macOS's built-in `PDFKit` via `/usr/bin/osascript`), cleans
column-wrap hyphenation, mastheads, running headers, and standing back-matter
boilerplate pages, prunes entries removed from `_data/newsletters.json`, and
writes deterministic per-year corpus files to `_data/paaragraphs/<year>.jsonl`.

Uses Python 3 standard library only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_MIN_YEAR = 2011
DEFAULT_REPO = "PAARA-org/PAARAgraphs"
DEFAULT_BRANCH = "main"
USER_AGENT = "PAARA-Newsletter-Text-Sync/1.0"

CTRL_CHAR_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ue000-\uf8ff\ufeff\ufffc-\uffff\U000f0000-\U0010ffff]"
)
HYPHEN_WRAP_RE = re.compile(r"([A-Za-z]{2,})-\s*\n\s*([a-z]{2,})")

MASTHEAD_LINE_RES = (
    re.compile(r"^(?:W6ARA|K6OTA|W6OTX|K6YQT)(?:\s+(?:W6ARA|K6OTA|W6OTX|K6YQT))*$", re.IGNORECASE),
    re.compile(r"^PAARA\s+NEWSLETTER$", re.IGNORECASE),
    re.compile(r"^VOLUME\s+\d+\s*,\s*NUMBER\s+\d+\b.*$", re.IGNORECASE),
    re.compile(r"^PAARAgraphs(?:\s*[—–-]\s*[A-Za-z]+\s+\d{4})?$", re.IGNORECASE),
    re.compile(r"^The\s+Official\s+Newsletter\s+of\s+the$", re.IGNORECASE),
    re.compile(r"^Palo\s+Alto\s+Amateur\s+Radio\s+Association,?\s*Inc\.?$", re.IGNORECASE),
    re.compile(
        r"^(?:PAARA\s+)?[\"'“”]?The\s+Friendliest\s+(?:Ham\s+Radio\s+)?Club\s+Around[\"'“”!]?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^Celebrating\s+\d+\s+years\s+as\s+an\s+active\s+(?:amateur|ham)\s+radio\s+club\s*[—–-]\s*Since\s+1937$",
        re.IGNORECASE,
    ),
    re.compile(r"^https?://(?:www\.)?paara\.org/?$", re.IGNORECASE),
)

INLINE_MASTHEAD_RE = re.compile(
    r"\b(?:W6ARA\s+)?PAARA\s+NEWSLETTER\b.*?\bPalo\s+Alto\s+Amateur\s+Radio\s+Association,?\s*Inc\.?"
    r"(?:\s+(?:PAARA\s+)?[\"'“”]?The\s+Friendliest\s+(?:Ham\s+Radio\s+)?Club\s+Around[\"'“”!]?)?"
    r"(?:\s+Celebrating\s+\d+\s+years\s+as\s+an\s+active\s+(?:amateur|ham)\s+radio\s+club\s*[—–-]\s*Since\s+1937)?"
    r"(?:\s+https?://(?:www\.)?paara\.org/?)?",
    re.IGNORECASE,
)

RUNNING_HEADER_RE = re.compile(
    r"(?:^\s*\d{1,2}\s+)?"
    r"PAARAgraphs\s*[—–-]\s*[A-Za-z]+\s+\d{4}"
    r"(?:\s+\d{1,2})?"
    r"(?:\s+Celebrating\s+\d+\s+years\s+as\s+an\s+active\s+(?:ham|amateur)\s+radio\s+club\s*[—–-]\s*Since\s+1937)?"
    r"(?:\s+\d{1,2}\b)?",
    re.IGNORECASE,
)

STANDALONE_CELEBRATING_RE = re.compile(
    r"\bCelebrating\s+\d+\s+years\s+as\s+an\s+active\s+(?:ham|amateur)\s+radio\s+club\s*[—–-]\s*Since\s+1937\b",
    re.IGNORECASE,
)

SIDEBAR_LINE_RES = (
    re.compile(r"^(?:[A-Za-z]+\s+)?(?:Upcoming\s+Events|CALENDAR)$", re.IGNORECASE),
    re.compile(
        r"^(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
        r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+"
        r"\d{1,2}(?:-\d{1,2})?\*{0,4}(?:,.*|\s+.*)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
        r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4}$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:PAARA\s+General\s+Meeting|Board\s+Meeting|In-Person\s+and\s+Zoom|"
        r"Zoom\s+and\s+In[\s-]Person|\*{2,}|Everyone\s+welcome|All\s+are\s+welcome|"
        r"eMail\s+President|Cubberl(?:ey|y)\s+Community\s+Center|Menlo\s+Park\s+Rec|"
        r"Palo\s+Alto\s+Red\s+Cross|Round\s+Table\s+Pizza|lor\s+in\s+Menlo\s+Park|"
        r"Room\s+H-?6|H-?6,?\s+400\d?\s+Middlefield|\d{3,4}\s+(?:Alma|Middlefield|Mitchell)|"
        r"Palo\s+Alto(?:,\s+CA.*)?$|Location:|DEADLINE\s+for\s+PAARAgraphs|Send\s+items\s+to|"
        r"See\s+http|for\s+details\s+and\s+signup|This\s+meeting\s+will\s+be\s+held|"
        r"\(See\s+Ad\s+Section|7:00\s*(?:pm|p\.m\.|PM)|Electronic\s+Flea\s+Market).*$",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:Abstract|Bio|President[’']?s(?:\s+Corner)?|Corner)\s*:?$", re.IGNORECASE),
    re.compile(r"^\(.*Continued\s+(?:on|from)\s+page\s+\d+.*\)$", re.IGNORECASE),
)

TITLE_SMALL_WORDS = frozenset(
    {
        "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "nor",
        "of", "on", "onto", "or", "over", "per", "the", "to", "up", "via", "vs",
        "vs.", "with",
    }
)

PROSE_FINITE_VERBS = frozenset(
    {
        "is", "are", "was", "were", "will", "would", "has", "have", "had",
        "feels", "depend", "tell", "joined", "started", "licensed", "held",
        "grew", "discovered", "visiting", "welcome",
        "i'm", "i’m", "i've", "i’ve", "i'll", "i’ll",
        "we're", "we’re", "we've", "we’ve", "you're", "you’re",
    }
)

TRAILING_CONTINUATION_WORDS = frozenset(
    {"to", "in", "into", "for", "and", "or", "of", "on", "with", "from", "at", "by", "the", "a", "an"}
)

BYLINE_RE = re.compile(
    r"^(?:By\s+)?[A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+(?:,\s*[A-Z0-9]{4,7})?$"
)


def issue_rel_path(year: int, month: int) -> str:
    return f"{year}/graph{month:02d}{year % 100:02d}.pdf"


def collapse_ws(text: str) -> str:
    return " ".join(text.split())


def normalize_page_raw(raw_page: str) -> str:
    """Strip control/placeholder characters and join column-wrap hyphenated words."""
    text = raw_page.replace("\r\n", "\n").replace("\r", "\n")
    text = CTRL_CHAR_RE.sub(" ", text)
    for _ in range(3):
        updated = HYPHEN_WRAP_RE.sub(r"\1\2", text)
        if updated == text:
            break
        text = updated
    return text


def _is_masthead_line(line: str) -> bool:
    return any(rx.match(line) for rx in MASTHEAD_LINE_RES)


def _is_sidebar_line(line: str) -> bool:
    return any(rx.match(line) for rx in SIDEBAR_LINE_RES)


def _is_title_like_line(line: str) -> bool:
    if len(line) > 64 or line.endswith("-"):
        return False
    tokens = re.findall(r"[A-Za-z0-9'’]+", line)
    if not tokens:
        return False
    lower_tokens = [tok.lower() for tok in tokens]
    if any(v in PROSE_FINITE_VERBS for v in lower_tokens):
        return False
    significant = [
        tok for idx, tok in enumerate(tokens) if idx == 0 or tok.lower() not in TITLE_SMALL_WORDS
    ]
    if not significant:
        return False
    capitalized = sum(1 for tok in significant if tok[0].isupper() or tok[0].isdigit())
    return (capitalized / len(significant)) >= 0.72


def extract_cover_headings(raw_p1: str) -> list[str]:
    """Extract up to 3 clean cover headline strings from page 1."""
    norm = normalize_page_raw(raw_p1)
    lines = [collapse_ws(ln) for ln in norm.splitlines()]
    lines = [ln for ln in lines if ln]

    last_masthead_idx = -1
    for idx, ln in enumerate(lines[:35]):
        if _is_masthead_line(ln):
            last_masthead_idx = idx

    candidates: list[str] = []
    for ln in lines[last_masthead_idx + 1 : last_masthead_idx + 28]:
        if _is_masthead_line(ln) or _is_sidebar_line(ln) or RUNNING_HEADER_RE.fullmatch(ln):
            continue
        candidates.append(ln)

    headings: list[str] = []
    buf: list[str] = []
    prose_streak = 0

    def _finalize_heading(parts: list[str]) -> str:
        h = " ".join(parts).strip(" :,-")
        words = h.split()
        while len(words) > 1 and words[-1].lower().rstrip(",;:") in TRAILING_CONTINUATION_WORDS:
            words.pop()
        return " ".join(words).strip(" :,-")

    for idx, ln in enumerate(candidates):
        buf_continues = bool(
            buf and buf[-1].split()[-1].lower().rstrip(",;:") in TRAILING_CONTINUATION_WORDS
        )
        if not _is_title_like_line(ln):
            if buf:
                heading = _finalize_heading(buf)
                if len(heading) >= 5:
                    headings.append(heading)
                buf = []
                if len(headings) >= 3:
                    break
            prose_streak += 1
            if headings or prose_streak >= 2:
                break
            continue

        # Guard against gluing the opening line of a body sentence onto an already
        # buffered headline when the next line continues into prose with finite verbs.
        if (
            buf
            and not buf_continues
            and not ln.endswith((".", "!", "?", '"', "”"))
            and idx + 1 < len(candidates)
        ):
            nxt = candidates[idx + 1]
            nxt_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9'’]+", nxt)]
            if not _is_title_like_line(nxt) and any(v in PROSE_FINITE_VERBS for v in nxt_tokens):
                heading = _finalize_heading(buf)
                if len(heading) >= 5:
                    headings.append(heading)
                buf = []
                break

        prose_streak = 0
        if BYLINE_RE.match(ln) and not buf_continues:
            if buf:
                heading = _finalize_heading(buf)
                if len(heading) >= 5:
                    headings.append(heading)
                buf = []
                if len(headings) >= 3:
                    break
            headings.append(ln)
            if len(headings) >= 3:
                break
            continue

        buf.append(ln)
        if ln.endswith((".", "!", "?")) or len(" ".join(buf)) >= 110:
            heading = _finalize_heading(buf)
            if len(heading) >= 5:
                headings.append(heading)
            buf = []
            if len(headings) >= 3:
                break

    if buf and len(headings) < 3:
        heading = _finalize_heading(buf)
        if 5 <= len(heading) <= 140:
            headings.append(heading)

    return headings[:3]


def clean_page_1(raw_p1: str) -> str:
    """Clean page 1 text: strip masthead lines/banner while keeping cover articles."""
    norm = normalize_page_raw(raw_p1)
    kept_lines: list[str] = []
    for idx, line in enumerate(norm.splitlines()):
        s = collapse_ws(line)
        if not s:
            continue
        if idx < 40 and _is_masthead_line(s):
            continue
        kept_lines.append(s)

    joined = " ".join(kept_lines)
    joined = INLINE_MASTHEAD_RE.sub(" ", joined)
    joined = RUNNING_HEADER_RE.sub(" ", joined)
    joined = STANDALONE_CELEBRATING_RE.sub(" ", joined)
    cleaned = collapse_ws(joined)
    if cleaned:
        return cleaned
    return collapse_ws(norm)


def clean_inner_page(raw_page: str) -> str:
    """Clean page 2..N text: strip running headers and leading page numbers."""
    norm = normalize_page_raw(raw_page)
    without_hdr = RUNNING_HEADER_RE.sub(" ", norm)
    without_hdr = STANDALONE_CELEBRATING_RE.sub(" ", without_hdr)
    cleaned = collapse_ws(without_hdr)
    cleaned = re.sub(r"^\d{1,2}\s+(?=[A-Z(“\"'(])", "", cleaned).strip()
    if re.fullmatch(r"\d{1,2}", cleaned):
        return ""
    return cleaned


def classify_standing_boilerplate(page_num: int, page_count: int, cleaned_text: str) -> str | None:
    """Classify one of the 4 standing PAARAgraphs back-matter pages on p > 1.

    Returns a short category label if the page should be dropped, or None to keep.
    Page 1 is never classified as standing back-matter boilerplate.
    """
    if page_num <= 1:
        return None

    low = cleaned_text.lower()

    # 4. Mailer back cover on the final page
    if page_num == page_count and (
        len(cleaned_text) < 500
        or "address service requested" in low
        or ("accept no substitutes" in low and len(cleaned_text) < 800)
    ):
        return "mailer_back_cover"

    # 1. Officers / Appointed Positions + Membership & Local Club directory page
    if (
        ("appointed positions" in low or ("appointed" in low and "officers" in low))
        and ("po box 911" in low or "p.o. box 911" in low)
        and (
            "145.230" in low
            or "145.23" in low
            or "please send changes to paaragraphs editor" in low
            or "membership" in low
        )
    ):
        return "officers_directory"

    # 2. Weekly Radio Net + 145.230 + P.O. Box 911 / HF Rig Loaner / reprint colophon page
    if (
        (
            "weekly radio net" in low
            or "hf rig loaner" in low
            or "permission is granted to reprint from this publication" in low
        )
        and ("145.230" in low or "145.23" in low or "permission is granted to reprint" in low)
        and ("p.o. box 911" in low or "po box 911" in low)
        and len(cleaned_text) < 3600
    ):
        return "net_colophon_loaner"

    # 3. Ad Rates / WA6UUT Wednesday Ham Radio Luncheon standing page
    if (
        (
            "ad rates" in low
            or "advertising rates" in low
            or "scanner-ready" in low
            or "payable in advance by the year" in low
        )
        and (
            "wa6uut" in low
            or "wednesday ham radio luncheon" in low
            or "submissions for paaragraphs" in low
            or "best interest of the association" in low
            or "text-only ads" in low
        )
        and len(cleaned_text) < 3800
    ):
        return "ad_rates_luncheon"

    return None


def build_issue_record(
    year: int,
    month: int,
    raw_pages: list[str],
    drop_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Transform raw extracted PDF pages into a clean per-issue JSONL dict."""
    file_rel = issue_rel_path(year, month)
    page_count = len(raw_pages)
    if page_count == 0:
        raise ValueError(f"PDF {file_rel} produced 0 pages")

    headings = extract_cover_headings(raw_pages[0])
    p1_text = clean_page_1(raw_pages[0])

    kept_pages: list[dict[str, Any]] = []
    if p1_text and re.search(r"[A-Za-z0-9]{2,}", p1_text):
        kept_pages.append({"p": 1, "text": p1_text})

    for idx in range(1, page_count):
        pno = idx + 1
        cleaned = clean_inner_page(raw_pages[idx])
        if not cleaned or not re.search(r"[A-Za-z0-9]{2,}", cleaned):
            if drop_counts is not None:
                drop_counts["empty_after_header"] = drop_counts.get("empty_after_header", 0) + 1
            continue
        reason = classify_standing_boilerplate(pno, page_count, cleaned)
        if reason is not None:
            if drop_counts is not None:
                drop_counts[reason] = drop_counts.get(reason, 0) + 1
            continue
        kept_pages.append({"p": pno, "text": cleaned})

    # Fallback: guarantee page 1 is retained if all pages were filtered out.
    if not kept_pages:
        fallback = p1_text or collapse_ws(normalize_page_raw(raw_pages[0]))
        kept_pages.append({"p": 1, "text": fallback})

    return {
        "year": year,
        "month": month,
        "file": file_rel,
        "page_count": page_count,
        "headings": headings,
        "pages": kept_pages,
    }


# ============================================================================
# PDF Extraction Backends (`pdftotext` + macOS `PDFKit` fallback)
# ============================================================================


def detect_extractor(preferred: str = "auto") -> str:
    if preferred in ("pdftotext", "pdfkit"):
        return preferred
    if shutil.which("pdftotext"):
        return "pdftotext"
    if sys.platform == "darwin" and Path("/usr/bin/osascript").is_file():
        return "pdfkit"
    raise RuntimeError(
        "No PDF text extractor available: install 'poppler-utils' (pdftotext) "
        "or run on macOS with /usr/bin/osascript (PDFKit)."
    )


def extract_pages_pdftotext(pdf_path: Path) -> list[str]:
    proc = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(pdf_path), "-"],
        check=True,
        capture_output=True,
    )
    raw = proc.stdout.decode("utf-8", errors="replace")
    pages = raw.split("\f")
    # pdftotext emits a trailing form-feed after the final page.
    if len(pages) > 1 and pages[-1] == "":
        pages.pop()
    return pages


PDFKIT_JXA_SCRIPT = """
ObjC.import("PDFKit");
ObjC.import("Foundation");

function run(argv) {
  var inPath = argv[0];
  var outPath = argv[1];
  var rawIn = $.NSString.stringWithContentsOfFileEncodingError(inPath, $.NSUTF8StringEncoding, null);
  var files = JSON.parse(ObjC.unwrap(rawIn));
  var results = {};
  for (var i = 0; i < files.length; i++) {
    var path = files[i];
    var url = $.NSURL.fileURLWithPath(path);
    var doc = $.PDFDocument.alloc.initWithURL(url);
    if (!doc || doc.isNil()) {
      throw new Error("PDFKit failed to open " + path);
    }
    var pc = Number(doc.pageCount);
    var pages = [];
    for (var p = 0; p < pc; p++) {
      var pg = doc.pageAtIndex(p);
      var s = pg && !pg.isNil() ? (ObjC.unwrap(pg.string) || "") : "";
      pages.push(s);
    }
    results[path] = pages;
  }
  var jsonStr = $.NSString.alloc.initWithUTF8String(JSON.stringify(results));
  var ok = jsonStr.writeToFileAtomicallyEncodingError(outPath, true, $.NSUTF8StringEncoding, null);
  if (!ok) {
    throw new Error("Failed writing PDFKit output to " + outPath);
  }
  return "ok";
}
"""


def extract_batch_pdfkit(pdf_paths: list[Path], batch_size: int = 20) -> dict[Path, list[str]]:
    out: dict[Path, list[str]] = {}
    if not pdf_paths:
        return out
    with tempfile.TemporaryDirectory(prefix="paaragraphs_pdfkit_") as tmp:
        tmp_dir = Path(tmp)
        in_json = tmp_dir / "in.json"
        out_json = tmp_dir / "out.json"
        for start in range(0, len(pdf_paths), batch_size):
            chunk = pdf_paths[start : start + batch_size]
            str_paths = [str(p.resolve()) for p in chunk]
            in_json.write_text(json.dumps(str_paths), encoding="utf-8")
            subprocess.run(
                ["/usr/bin/osascript", "-l", "JavaScript", "-e", PDFKIT_JXA_SCRIPT, str(in_json), str(out_json)],
                check=True,
                capture_output=True,
            )
            parsed = json.loads(out_json.read_text(encoding="utf-8"))
            for orig, resolved in zip(chunk, str_paths):
                out[orig] = parsed[resolved]
    return out


def extract_pdfs(pdf_paths: list[Path], extractor: str = "auto") -> dict[Path, list[str]]:
    backend = detect_extractor(extractor)
    if backend == "pdfkit":
        return extract_batch_pdfkit(pdf_paths)
    results: dict[Path, list[str]] = {}
    for p in pdf_paths:
        results[p] = extract_pages_pdftotext(p)
    return results


# ============================================================================
# Corpus Loading, Downloading & Incremental Sync
# ============================================================================


def load_target_issues(
    newsletters_json: Path,
    min_year: int = DEFAULT_MIN_YEAR,
    max_year: int | None = None,
) -> tuple[str, str, dict[int, list[int]]]:
    data = json.loads(newsletters_json.read_text(encoding="utf-8"))
    repo = (data.get("repo") or DEFAULT_REPO).strip()
    branch = (data.get("branch") or DEFAULT_BRANCH).strip()
    by_year: dict[int, list[int]] = {}
    for entry in data.get("years", []):
        year = int(entry["year"])
        if year < min_year:
            continue
        if max_year is not None and year > max_year:
            continue
        months = sorted({int(m) for m in entry.get("months", []) if 1 <= int(m) <= 12})
        if months:
            by_year[year] = months
    return repo, branch, by_year


def load_existing_year_jsonl(path: Path) -> dict[int, dict[str, Any]]:
    if not path.is_file():
        return {}
    records: dict[int, dict[str, Any]] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        obj = json.loads(line)
        month = int(obj["month"])
        records[month] = obj
    return records


def serialize_year_jsonl(records_by_month: dict[int, dict[str, Any]]) -> str:
    lines: list[str] = []
    for month in sorted(records_by_month):
        rec = records_by_month[month]
        ordered = {
            "year": int(rec["year"]),
            "month": int(rec["month"]),
            "file": str(rec["file"]),
            "page_count": int(rec["page_count"]),
            "headings": list(rec.get("headings", [])),
            "pages": [{"p": int(pg["p"]), "text": str(pg["text"])} for pg in rec["pages"]],
        }
        lines.append(json.dumps(ordered, ensure_ascii=False, separators=(",", ":")))
    return "\n".join(lines) + ("\n" if lines else "")


def download_pdf(
    repo: str,
    branch: str,
    rel_path: str,
    dest_path: Path,
    timeout: float = 45.0,
    retries: int = 3,
) -> Path:
    if dest_path.is_file() and dest_path.stat().st_size > 100:
        return dest_path
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://raw.githubusercontent.com/{repo}/{branch}/{rel_path}"
    headers = {"User-Agent": USER_AGENT}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
            if not payload.startswith(b"%PDF"):
                raise ValueError(f"Downloaded content from {url} is not a valid PDF")
            tmp_dest = dest_path.with_suffix(".pdf.part")
            tmp_dest.write_bytes(payload)
            tmp_dest.replace(dest_path)
            return dest_path
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed downloading {url} after {retries} attempts: {last_err}")


def sync_corpus(
    newsletters_json: Path,
    output_dir: Path,
    min_year: int = DEFAULT_MIN_YEAR,
    max_year: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    extractor: str = "auto",
    workers: int = 6,
    pdf_cache_dir: Path | None = None,
    fetch_and_extract_fn: Callable[[str, str, list[tuple[int, int]]], dict[tuple[int, int], list[str]]] | None = None,
) -> dict[str, Any]:
    """Synchronize `_data/paaragraphs/<year>.jsonl` against `_data/newsletters.json`."""
    repo, branch, target_by_year = load_target_issues(
        newsletters_json, min_year=min_year, max_year=max_year
    )

    existing_by_year: dict[int, dict[int, dict[str, Any]]] = {}
    if output_dir.is_dir():
        for p in sorted(output_dir.glob("*.jsonl")):
            if re.fullmatch(r"\d{4}\.jsonl", p.name):
                yr = int(p.stem)
                if yr >= min_year and (max_year is None or yr <= max_year):
                    existing_by_year[yr] = load_existing_year_jsonl(p)

    to_fetch: list[tuple[int, int]] = []
    pruned: list[str] = []
    kept_existing = 0

    all_years = sorted(set(target_by_year) | set(existing_by_year))
    for yr in all_years:
        target_months = set(target_by_year.get(yr, []))
        existing_months = existing_by_year.get(yr, {})
        for mo in sorted(existing_months):
            if mo not in target_months:
                pruned.append(issue_rel_path(yr, mo))
        for mo in sorted(target_months):
            rec = existing_months.get(mo)
            expected_file = issue_rel_path(yr, mo)
            if (
                not force
                and rec is not None
                and rec.get("file") == expected_file
                and isinstance(rec.get("pages"), list)
                and len(rec["pages"]) > 0
            ):
                kept_existing += 1
            else:
                to_fetch.append((yr, mo))

    drop_counts: dict[str, int] = {}
    newly_built: dict[tuple[int, int], dict[str, Any]] = {}

    if to_fetch and not dry_run:
        if fetch_and_extract_fn is not None:
            raw_pages_map = fetch_and_extract_fn(repo, branch, to_fetch)
        else:
            raw_pages_map = _default_fetch_and_extract(
                repo=repo,
                branch=branch,
                issues=to_fetch,
                extractor=extractor,
                workers=workers,
                pdf_cache_dir=pdf_cache_dir,
            )
        for yr, mo in to_fetch:
            newly_built[(yr, mo)] = build_issue_record(
                yr, mo, raw_pages_map[(yr, mo)], drop_counts=drop_counts
            )

    written_years: list[int] = []
    removed_year_files: list[int] = []
    total_issues = 0
    total_pdf_pages = 0
    total_kept_pages = 0

    if not dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    for yr in all_years:
        target_months = target_by_year.get(yr, [])
        year_path = output_dir / f"{yr}.jsonl"
        if not target_months:
            if year_path.is_file():
                removed_year_files.append(yr)
                if not dry_run:
                    year_path.unlink()
            continue

        merged_months: dict[int, dict[str, Any]] = {}
        existing_months = existing_by_year.get(yr, {})
        for mo in target_months:
            if (yr, mo) in newly_built:
                rec = newly_built[(yr, mo)]
            elif mo in existing_months:
                rec = existing_months[mo]
            else:
                # dry_run placeholder
                continue
            merged_months[mo] = rec
            total_issues += 1
            total_pdf_pages += int(rec["page_count"])
            total_kept_pages += len(rec["pages"])

        if not dry_run:
            rendered = serialize_year_jsonl(merged_months)
            prior = year_path.read_text(encoding="utf-8") if year_path.is_file() else None
            if prior != rendered:
                year_path.write_text(rendered, encoding="utf-8")
                written_years.append(yr)

    return {
        "repo": repo,
        "branch": branch,
        "fetched": [issue_rel_path(y, m) for y, m in to_fetch],
        "pruned": pruned,
        "kept_existing": kept_existing,
        "written_years": written_years,
        "removed_year_files": removed_year_files,
        "total_issues": total_issues if not dry_run else kept_existing + len(to_fetch),
        "total_pdf_pages": total_pdf_pages,
        "total_kept_pages": total_kept_pages,
        "drop_counts": drop_counts,
    }


def _default_fetch_and_extract(
    repo: str,
    branch: str,
    issues: list[tuple[int, int]],
    extractor: str,
    workers: int,
    pdf_cache_dir: Path | None,
) -> dict[tuple[int, int], list[str]]:
    backend = detect_extractor(extractor)

    def _run_in_dir(cache_root: Path) -> dict[tuple[int, int], list[str]]:
        dest_map: dict[tuple[int, int], Path] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            fut_to_issue = {}
            for yr, mo in issues:
                rel = issue_rel_path(yr, mo)
                dest = cache_root / rel
                dest_map[(yr, mo)] = dest
                fut = pool.submit(download_pdf, repo, branch, rel, dest)
                fut_to_issue[fut] = (yr, mo)
            for fut in concurrent.futures.as_completed(fut_to_issue):
                fut.result()

        ordered_paths = [dest_map[item] for item in issues]
        extracted_by_path = extract_pdfs(ordered_paths, extractor=backend)
        return {item: extracted_by_path[dest_map[item]] for item in issues}

    if pdf_cache_dir is not None:
        pdf_cache_dir.mkdir(parents=True, exist_ok=True)
        return _run_in_dir(pdf_cache_dir)

    with tempfile.TemporaryDirectory(prefix="paaragraphs_pdfs_") as tmp:
        return _run_in_dir(Path(tmp))


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Incrementally sync extracted PAARAgraphs PDF text into _data/paaragraphs/<year>.jsonl."
    )
    parser.add_argument(
        "--newsletters-json",
        type=Path,
        default=repo_root / "_data" / "newsletters.json",
        help="Path to _data/newsletters.json (default: <repo>/_data/newsletters.json).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=repo_root / "_data" / "paaragraphs",
        help="Directory for per-year <year>.jsonl files (default: <repo>/_data/paaragraphs).",
    )
    parser.add_argument(
        "--min-year",
        type=int,
        default=DEFAULT_MIN_YEAR,
        help=f"Minimum issue year to sync (default: {DEFAULT_MIN_YEAR}).",
    )
    parser.add_argument(
        "--max-year",
        type=int,
        default=None,
        help="Optional maximum issue year to sync.",
    )
    parser.add_argument(
        "--extractor",
        choices=("auto", "pdftotext", "pdfkit"),
        default="auto",
        help="PDF text extraction backend (default: auto).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Parallel download worker threads when fetching missing PDFs (default: 6).",
    )
    parser.add_argument(
        "--pdf-cache-dir",
        type=Path,
        default=None,
        help="Optional directory to cache downloaded PDFs across runs.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and re-extract all issues in range even if already cached in JSONL.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report issues to fetch or prune without downloading or writing files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print sync summary as JSON.",
    )
    args = parser.parse_args()

    summary = sync_corpus(
        newsletters_json=args.newsletters_json,
        output_dir=args.output_dir,
        min_year=args.min_year,
        max_year=args.max_year,
        force=args.force,
        dry_run=args.dry_run,
        extractor=args.extractor,
        workers=args.workers,
        pdf_cache_dir=args.pdf_cache_dir,
    )

    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        mode = "Dry run: " if args.dry_run else ""
        print(
            f"{mode}PAARAgraphs corpus sync ({args.min_year}+): "
            f"{summary['total_issues']} issues, "
            f"fetched {len(summary['fetched'])}, "
            f"pruned {len(summary['pruned'])}, "
            f"kept {summary['kept_existing']} existing "
            f"({summary['total_kept_pages']}/{summary['total_pdf_pages']} pages retained) -> {args.output_dir}"
        )


if __name__ == "__main__":
    main()
