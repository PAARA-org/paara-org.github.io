#!/usr/bin/env python3
"""Build PAARA's static BM25F search index from rendered HTML in _site/.

Writes:
  <output-dir>/manifest.json
  <output-dir>/core.json

Uses Python 3 standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import html.parser
import json
import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

# BM25F parameters shared with assets/js/search.js
BM25F_PARAMS = {
    "k1": 1.2,
    "b": {"t": 0.75, "h": 0.75, "m": 0.5, "b": 0.75},
    "w": {"t": 5.0, "h": 3.0, "m": 2.5, "b": 1.0},
}

SECTIONS = [
    {"id": "club", "label": "Club Info"},
    {"id": "meetings", "label": "Meetings"},
    {"id": "events", "label": "Events"},
    {"id": "guides", "label": "Setup Guides"},
]

MONTH_NAMES = {
    "01": "January",
    "02": "February",
    "03": "March",
    "04": "April",
    "05": "May",
    "06": "June",
    "07": "July",
    "08": "August",
    "09": "September",
    "10": "October",
    "11": "November",
    "12": "December",
}

MONTH_ABBRS = {
    "01": "Jan",
    "02": "Feb",
    "03": "Mar",
    "04": "Apr",
    "05": "May",
    "06": "Jun",
    "07": "Jul",
    "08": "Aug",
    "09": "Sep",
    "10": "Oct",
    "11": "Nov",
    "12": "Dec",
}

# Small English stopword list; intentionally excludes ham-radio 2-char terms
# such as "am", "fm", "cw", "hf", "pl", "tx", "rx", "tg", "dx", "2m", "6m".
STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
        "has", "have", "in", "is", "it", "its", "of", "on", "or", "that",
        "the", "to", "was", "were", "will", "with", "this", "these", "those",
        "but", "not", "you", "your", "our", "we", "they", "their", "can",
        "into", "about", "more", "all", "any", "been", "being", "do", "does",
        "did", "had", "here", "there", "when", "where", "which", "who",
        "what", "how", "than", "then", "them", "also", "just", "very",
        "some", "such", "only", "other", "over", "after", "before",
        "between", "through", "during", "each", "most", "should", "would",
        "could",
    }
)

EXCLUDED_URLS = frozenset(
    {
        "/search.html",
        "/google39b1e89a4bce5086.html",
    }
)

EXCLUDED_URL_PATTERNS = (
    re.compile(r"^/events/.*-payment\.html$"),
)

# 3-tier prior boost hierarchy:
#   Tier 1 (1.60): Core club reference pages
#   Tier 2 (1.22, current canonical Field Day 1.35): Setup guides, resource/hub pages & current Field Day
#   Tier 3 (0.78-0.97): Calendar (0.78), historical bylaws (0.85), meetings & past events (0.82-0.97)
TIER1_BOOST = 1.60
TIER2_BOOST = 1.22
CURRENT_FIELDDAY_BOOST = 1.35
CALENDAR_BOOST = 0.78
HISTORICAL_BYLAWS_BOOST = 0.85

TIER1_CORE_URLS = frozenset(
    {
        "/officers.html",
        "/membership.html",
        "/membership/pay.html",
        "/pages/dmr-and-fm-repeaters.html",
        "/pages/res-repeater.html",
        "/nets.html",
        "/aboutus.html",
        "/bylaws.html",
        "/constitution.html",
        "/incorporation.html",
        "/newham.html",
        "/meeting-info.html",
        "/badges.html",
        "/loan.html",
        "/ontheair.html",
        "/donate.html",
    }
)

SITE_TITLE_SUFFIX_RE = re.compile(
    r"\s*\|\s*Palo Alto Amateur Radio Association\s*$", re.IGNORECASE
)
PLACEHOLDER_RE = re.compile(r"__[A-Z0-9_]+__")
RAW_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[./-][a-z0-9]+)*")
FREQ_RE = re.compile(r"^\d{1,4}\.\d{1,4}$")
CALLSIGN_SLASH_RE = re.compile(r"^(?=[a-z0-9]*[a-z])(?=[a-z0-9]*\d)[a-z0-9]{3,7}/[a-z0-9]{1,4}$")
FILENAME_ALT_RE = re.compile(
    r"^(?:img|pxl|dsc|vid|mov)[_-]|.+\.(?:jpe?g|png|gif|heic|webp|mp4|mov)$",
    re.IGNORECASE,
)

VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }
)

BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "details",
        "div", "dl", "dt", "figcaption", "figure", "footer", "h1", "h2",
        "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
        "p", "pre", "section", "summary", "table", "tbody", "td", "tfoot",
        "th", "thead", "tr", "ul",
    }
)

IGNORE_TAGS = frozenset({"script", "style", "noscript", "iframe", "svg", "template"})
IGNORE_IDS = frozenset({"markdown-toc"})
IGNORE_CLASSES = frozenset(
    {
        "gallery-container",
        "meetings-archive",
        "meetings-callout",
        "meetings-toolbar",
        "meetings-years-list",
    }
)

SNIPPET_MAX_CHARS = 6000


def clean_whitespace(text: str) -> str:
    text = PLACEHOLDER_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_frequency(token: str) -> str:
    """Strip trailing zeros from a decimal frequency (145.230 -> 145.23, 144.000 -> 144)."""
    if "." not in token:
        return token
    stripped = token.rstrip("0").rstrip(".")
    return stripped or token


def expand_raw_token(raw: str) -> list[str]:
    """Expand one raw regex token into index tokens (order-preserving, deduplicated)."""
    tokens: list[str] = []

    def add(tok: str) -> None:
        if len(tok) < 2 or len(tok) > 32 or tok in STOPWORDS:
            return
        if tok not in tokens:
            tokens.append(tok)

    if "/" in raw:
        if CALLSIGN_SLASH_RE.fullmatch(raw):
            add(raw)
            base, suffix = raw.split("/", 1)
            add(base)
            if len(suffix) >= 2:
                add(suffix)
            return tokens
        for part in raw.split("/"):
            if part:
                for sub in expand_raw_token(part):
                    add(sub)
        return tokens

    if FREQ_RE.fullmatch(raw):
        add(raw)
        norm = normalize_frequency(raw)
        add(norm)
        int_part = raw.split(".", 1)[0]
        if len(int_part) >= 2:
            add(int_part)
        return tokens

    if "-" in raw:
        add(raw)
        joined = raw.replace("-", "")
        add(joined)
        for part in raw.split("-"):
            if part:
                for sub in expand_raw_token(part):
                    add(sub)
        return tokens

    if "." in raw:
        for part in raw.split("."):
            if part:
                for sub in expand_raw_token(part):
                    add(sub)
        return tokens

    add(raw)
    return tokens


def tokenize_field(text: str) -> tuple[Counter[str], int]:
    """Tokenize text for indexing.

    Returns (term_frequencies, base_token_length) where base_token_length counts
    raw non-stopword occurrences so field lengths are not inflated by synthetic
    dual-indexed aliases.
    """
    if not text:
        return Counter(), 0

    cleaned = PLACEHOLDER_RE.sub(" ", text).lower()
    cleaned = re.sub(r"['\u2019]s\b", "", cleaned)

    counts: Counter[str] = Counter()
    base_len = 0
    for match in RAW_TOKEN_RE.finditer(cleaned):
        raw = match.group(0)
        expanded = expand_raw_token(raw)
        if not expanded:
            continue
        base_len += 1
        for tok in expanded:
            counts[tok] += 1
    return counts, base_len


def tokenize_query(query: str) -> list[str]:
    """Tokenize a user query into normalized search terms (aligned with assets/js/search.js)."""
    if not query:
        return []
    cleaned = query.lower()
    cleaned = re.sub(r"['\u2019]s\b", "", cleaned)
    terms: list[str] = []

    def push(tok: str) -> None:
        if len(tok) < 2 or tok in STOPWORDS:
            return
        if tok not in terms:
            terms.append(tok)

    for match in RAW_TOKEN_RE.finditer(cleaned):
        raw = match.group(0)
        if "/" in raw:
            if CALLSIGN_SLASH_RE.fullmatch(raw):
                push(raw)
            else:
                for part in raw.split("/"):
                    if part:
                        if FREQ_RE.fullmatch(part):
                            push(normalize_frequency(part))
                        else:
                            push(part)
        elif FREQ_RE.fullmatch(raw):
            push(normalize_frequency(raw))
        elif "." in raw:
            for part in raw.split("."):
                if part:
                    push(part)
        else:
            push(raw)
    return terms


class MainContentExtractor(html.parser.HTMLParser):
    """Extract title, headings, and clean body text from <section id="main-content">."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_head_title = False
        self.head_title_parts: list[str] = []

        self.in_main = False
        self.found_main = False
        self.main_depth = 0
        self.ignore_depth = 0

        self.active_heading: str | None = None
        self.heading_buf: list[str] = []
        self.li_stack: list[list[str]] = []

        self.h1_list: list[str] = []
        self.headings: list[str] = []
        self.list_items: list[str] = []
        self.body_parts: list[str] = []
        self.snippet_parts: list[str] = []

    def _should_ignore(self, tag: str, attrs_dict: dict[str, str | None]) -> bool:
        if tag in IGNORE_TAGS:
            return True
        if "data-search-ignore" in attrs_dict:
            val = attrs_dict["data-search-ignore"]
            if val is None or val.lower() != "false":
                return True
        el_id = (attrs_dict.get("id") or "").strip()
        if el_id in IGNORE_IDS:
            return True
        classes = (attrs_dict.get("class") or "").split()
        if any(cls in IGNORE_CLASSES for cls in classes):
            return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs_dict = {k.lower(): v for k, v in attrs}
        is_void = tag in VOID_TAGS

        if tag == "title" and not self.in_main:
            self.in_head_title = True
            return

        if not self.in_main:
            if tag == "section" and (attrs_dict.get("id") or "").strip() == "main-content":
                self.in_main = True
                self.found_main = True
                self.main_depth = 1
            return

        if not is_void:
            self.main_depth += 1

        if self.ignore_depth > 0:
            if not is_void:
                self.ignore_depth += 1
            return

        if self._should_ignore(tag, attrs_dict):
            if not is_void:
                self.ignore_depth = 1
            return

        if tag in BLOCK_TAGS:
            self.body_parts.append(" ")
            self.snippet_parts.append(" ")

        if tag == "img":
            alt = (attrs_dict.get("alt") or "").strip()
            if alt and not FILENAME_ALT_RE.match(alt):
                self.body_parts.append(f" {alt} ")
                self.snippet_parts.append(f" {alt} ")
            return

        if tag in ("h1", "h2", "h3") and not is_void:
            self.active_heading = tag
            self.heading_buf = []
        elif tag == "li" and not is_void:
            self.li_stack.append([])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if not self.in_main or self.ignore_depth > 0:
            return
        attrs_dict = {k.lower(): v for k, v in attrs}
        if self._should_ignore(tag, attrs_dict):
            return
        if tag in BLOCK_TAGS:
            self.body_parts.append(" ")
            self.snippet_parts.append(" ")
        if tag == "img":
            alt = (attrs_dict.get("alt") or "").strip()
            if alt and not FILENAME_ALT_RE.match(alt):
                self.body_parts.append(f" {alt} ")
                self.snippet_parts.append(f" {alt} ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title" and self.in_head_title:
            self.in_head_title = False
            return

        if not self.in_main or tag in VOID_TAGS:
            return

        if self.ignore_depth > 0:
            self.ignore_depth -= 1
            self.main_depth -= 1
            if self.main_depth <= 0:
                self.in_main = False
            return

        if self.active_heading == tag:
            heading_text = clean_whitespace("".join(self.heading_buf))
            if heading_text:
                if tag == "h1":
                    self.h1_list.append(heading_text)
                else:
                    self.headings.append(heading_text)
                    self.snippet_parts.append(f" {heading_text} ")
            self.active_heading = None
            self.heading_buf = []
        elif tag == "li" and self.li_stack:
            li_text = clean_whitespace("".join(self.li_stack.pop()))
            if li_text:
                self.list_items.append(li_text)

        if tag in BLOCK_TAGS:
            self.body_parts.append(" ")
            self.snippet_parts.append(" ")

        self.main_depth -= 1
        if self.main_depth <= 0:
            self.in_main = False

    def handle_data(self, data: str) -> None:
        if self.in_head_title:
            self.head_title_parts.append(data)
            return
        if not self.in_main or self.ignore_depth > 0:
            return
        if self.active_heading is not None:
            self.heading_buf.append(data)
            return
        if self.li_stack:
            self.li_stack[-1].append(data)
        self.body_parts.append(data)
        self.snippet_parts.append(data)

    @property
    def head_title(self) -> str:
        raw = clean_whitespace("".join(self.head_title_parts))
        return SITE_TITLE_SUFFIX_RE.sub("", raw).strip()

    @property
    def h1(self) -> str:
        return self.h1_list[0] if self.h1_list else ""

    @property
    def body_text(self) -> str:
        return clean_whitespace("".join(self.body_parts))

    @property
    def snippet_text(self) -> str:
        text = clean_whitespace("".join(self.snippet_parts))
        if len(text) <= SNIPPET_MAX_CHARS:
            return text
        cut = text.rfind(" ", 0, SNIPPET_MAX_CHARS)
        if cut < SNIPPET_MAX_CHARS // 2:
            cut = SNIPPET_MAX_CHARS
        return text[:cut].rstrip(" ,;:-")


def detect_root_symlinks(repo_root: Path) -> dict[str, str]:
    """Return mapping of root symlink URL -> target canonical URL.

    For example: {"/meetings.html": "/meetings/2027/202701.html",
                  "/fieldday.html": "/fieldday/2026.html"}
    """
    mapping: dict[str, str] = {}
    if not repo_root.is_dir():
        return mapping
    resolved_root = repo_root.resolve()
    for entry in sorted(repo_root.glob("*.md")):
        if not entry.is_symlink():
            continue
        try:
            target = entry.resolve().relative_to(resolved_root)
        except ValueError:
            continue
        src_url = f"/{entry.with_suffix('.html').name}"
        dst_url = f"/{target.with_suffix('.html').as_posix()}"
        mapping[src_url] = dst_url
    return mapping


def load_meetings_metadata(repo_root: Path) -> dict[str, dict[str, Any]]:
    """Load _data/meetings.json indexed by meeting URL."""
    path = repo_root / "_data" / "meetings.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    by_url: dict[str, dict[str, Any]] = {}
    for year_entry in data.get("years", []):
        year = year_entry.get("year")
        for meeting in year_entry.get("meetings", []):
            url = meeting.get("url")
            if url:
                by_url[url] = {
                    "year": year,
                    "month": meeting.get("month", ""),
                    "topic": meeting.get("topic", ""),
                    "presenter": meeting.get("presenter", ""),
                    "has_video": bool(meeting.get("has_video", False)),
                }
    return by_url


def extract_meeting_fields(list_items: list[str], body_text: str) -> tuple[str, str]:
    """Fallback extraction of Topic and Presenter from meeting <li> elements or body text."""
    topic = ""
    presenter = ""
    for item in list_items:
        if not topic:
            m = re.match(r"^Topic\s*:\s*(.+)$", item, re.IGNORECASE)
            if m:
                topic = clean_whitespace(m.group(1))
        if not presenter:
            m = re.match(r"^Presenter\s*:\s*(.+)$", item, re.IGNORECASE)
            if m:
                presenter = clean_whitespace(m.group(1))
    if not topic:
        m_topic = re.search(
            r"\bTopic\s*:\s*(.+?)(?=\s+(?:Presenter|Date|Time|Zoom|Details|Presentation|Raffle)\b|$)",
            body_text,
        )
        if m_topic:
            topic = clean_whitespace(m_topic.group(1))
    if not presenter:
        m_presenter = re.search(
            r"\bPresenter\s*:\s*(.+?)(?=\s+(?:Zoom|Details|Presentation|Raffle|Date|Time|Topic)\b|$)",
            body_text,
        )
        if m_presenter:
            presenter = clean_whitespace(m_presenter.group(1))
    return topic, presenter


def classify_section(url: str) -> str:
    if url.startswith("/meetings/"):
        return "meetings"
    if url.startswith("/events/") or url.startswith("/fieldday/"):
        return "events"
    if url.startswith("/setup-guides/"):
        return "guides"
    return "club"


def compute_year_recency_boost(year: int | None, reference_year: int) -> float:
    """Tier 3 smooth recency boost from 0.97 (current/upcoming year) down to 0.82 (2010)."""
    if year is None:
        return 0.88
    if year >= reference_year:
        return 0.97
    span = max(reference_year - 2010, 1)
    ratio = max(0.0, min(1.0, (year - 2010) / span))
    return round(0.82 + 0.15 * ratio, 3)


def enrich_document_metadata(
    url: str,
    extractor: MainContentExtractor,
    meetings_meta: dict[str, dict[str, Any]],
    canonical_targets: set[str],
    reference_year: int,
) -> tuple[str, str, str, str, float, list[str]]:
    """Return (title, section, date_str, presenter, prior_boost, extra_meta_tokens)."""
    section = classify_section(url)
    date_str = ""
    presenter = ""
    extra_meta: list[str] = []

    h1 = extractor.h1
    title = h1 or extractor.head_title

    # Meeting pages: /meetings/YYYY/YYYYMM.html (Tier 3: 0.75-0.95)
    m_meeting = re.fullmatch(r"/meetings/(20\d{2})/(20\d{2})(\d{2})\.html", url)
    if m_meeting:
        year = int(m_meeting.group(1))
        mm = m_meeting.group(3)
        date_str = f"{year}-{mm}"
        month_abbr = MONTH_ABBRS.get(mm, mm)
        month_full = MONTH_NAMES.get(mm, mm)

        meta = meetings_meta.get(url, {})
        topic = (meta.get("topic") or "").strip()
        presenter = (meta.get("presenter") or "").strip()

        if not topic or not presenter:
            body_topic, body_presenter = extract_meeting_fields(extractor.list_items, extractor.body_text)
            if not topic:
                topic = body_topic
            if not presenter:
                presenter = body_presenter

        if topic and topic.lower() != "monthly meeting":
            title = f"{topic} — {month_abbr} {year} Meeting"
        elif h1:
            title = h1 if str(year) in h1 else f"{h1} ({month_abbr} {year})"
        else:
            title = f"{month_full} {year} Monthly Meeting"

        extra_meta.extend([month_full, month_abbr, str(year), "meeting", "meetings"])
        prior = 0.97 if url in canonical_targets else compute_year_recency_boost(year, reference_year)
        return title, section, date_str, presenter, prior, extra_meta

    # Field Day pages: canonical current Field Day is Tier 2 (1.4); older/subpages are Tier 3
    m_fd = re.fullmatch(r"/fieldday/(20\d{2})\.html", url)
    if m_fd:
        year = int(m_fd.group(1))
        date_str = str(year)
        if not title:
            title = f"Field Day {year}"
        elif str(year) not in title:
            title = f"{title} {year}"
        extra_meta.extend([str(year), "field day", "event"])
        prior = CURRENT_FIELDDAY_BOOST if url in canonical_targets else compute_year_recency_boost(year, reference_year)
        return title, section, date_str, presenter, prior, extra_meta

    m_fd_sub = re.match(r"^/fieldday/(20\d{2})-", url)
    if m_fd_sub:
        year = int(m_fd_sub.group(1))
        date_str = str(year)
        extra_meta.extend([str(year), "field day"])
        prior = compute_year_recency_boost(year, reference_year)
        return title or f"Field Day {year}", section, date_str, presenter, prior, extra_meta

    if url.startswith("/fieldday/"):
        extra_meta.append("field day")
        return title or "Field Day", section, date_str, presenter, 0.92, extra_meta

    # Events pages: /events/YYYYMMDD.html or /events/pacificon-YYYY.html (Tier 3)
    m_ev_date = re.fullmatch(r"/events/(20\d{2})(\d{2})(\d{2})\.html", url)
    if m_ev_date:
        year = int(m_ev_date.group(1))
        mm = m_ev_date.group(2)
        dd = m_ev_date.group(3)
        date_str = f"{year}-{mm}-{dd}"
        if (not title or title.lower() == "events") and extractor.headings:
            title = f"{year}/{mm}/{dd} {extractor.headings[0]}"
        elif not title:
            title = f"Event {date_str}"
        extra_meta.extend([str(year), MONTH_NAMES.get(mm, ""), "event"])
        prior = compute_year_recency_boost(year, reference_year)
        return title, section, date_str, presenter, prior, extra_meta

    m_ev_year = re.search(r"(20\d{2})", url)
    if section == "events":
        year = int(m_ev_year.group(1)) if m_ev_year else None
        if year:
            date_str = str(year)
            extra_meta.append(str(year))
        extra_meta.append("event")
        prior = compute_year_recency_boost(year, reference_year)
        return title or "PAARA Event", section, date_str, presenter, prior, extra_meta

    # Setup Guides (Tier 2: 1.4)
    if section == "guides":
        if not title:
            title = "Setup Guide"
        extra_meta.extend(["setup", "guide"])
        return title, section, date_str, presenter, TIER2_BOOST, extra_meta

    # Club pages (root, /pages/, /bylaws/, /membership/)
    if url == "/index.html":
        title = "PAARA — Palo Alto Amateur Radio Association"
        prior = TIER2_BOOST
    elif url == "/badges.html":
        title = h1 or "PAARA Club Badges"
        extra_meta.extend(["badge", "badges", "nametag"])
        prior = TIER1_BOOST
    elif url == "/calendar.html":
        prior = CALENDAR_BOOST
    elif re.fullmatch(r"/bylaws/\d{4}\.html", url):
        m_yr = re.search(r"(\d{4})", url)
        date_str = m_yr.group(1) if m_yr else ""
        prior = HISTORICAL_BYLAWS_BOOST
    elif url in TIER1_CORE_URLS:
        prior = TIER1_BOOST
    else:
        prior = TIER2_BOOST

    if not title:
        if extractor.headings:
            title = extractor.headings[0]
        else:
            stem = Path(url).stem.replace("-", " ").replace("_", " ").title()
            title = stem or "PAARA"

    return title, section, date_str, presenter, prior, extra_meta


def url_keywords(url: str) -> str:
    """Turn a URL path into space-separated keywords for the metadata field."""
    cleaned = url.removesuffix("/index.html").removesuffix(".html")
    parts = [p for p in cleaned.split("/") if p and p != "pages"]
    return " ".join(parts)


def is_excluded_url(url: str, symlink_urls: set[str]) -> bool:
    if url in EXCLUDED_URLS or url in symlink_urls:
        return True
    return any(pat.match(url) for pat in EXCLUDED_URL_PATTERNS)


def build_index(
    site_dir: Path,
    repo_root: Path,
    output_dir: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build manifest and core BM25F index dicts from site_dir and write JSON files."""
    if not site_dir.is_dir():
        raise FileNotFoundError(f"Built site directory not found: {site_dir}")

    symlinks = detect_root_symlinks(repo_root)
    symlink_urls = set(symlinks.keys())
    canonical_targets = set(symlinks.values())
    meetings_meta = load_meetings_metadata(repo_root)

    # Determine reference year dynamically from indexed meetings/events and clock.
    current_year = datetime.datetime.now(datetime.timezone.utc).year
    max_meeting_year = max(
        (int(m["year"]) for m in meetings_meta.values() if m.get("year")),
        default=current_year,
    )
    reference_year = max(current_year, max_meeting_year)

    html_files = sorted(site_dir.rglob("*.html"))
    docs: list[dict[str, Any]] = []
    inv: dict[str, list[list[int]]] = {}
    total_lens = {"t": 0, "h": 0, "m": 0, "b": 0}

    for html_path in html_files:
        rel = html_path.relative_to(site_dir).as_posix()
        url = f"/{rel}"
        if is_excluded_url(url, symlink_urls):
            continue

        raw_html = html_path.read_text(encoding="utf-8", errors="replace")
        extractor = MainContentExtractor()
        extractor.feed(raw_html)
        extractor.close()

        if not extractor.found_main:
            continue

        title, section, date_str, presenter, prior, extra_meta = enrich_document_metadata(
            url=url,
            extractor=extractor,
            meetings_meta=meetings_meta,
            canonical_targets=canonical_targets,
            reference_year=reference_year,
        )

        headings_text = " ".join(extractor.headings)
        meta_parts = [presenter, url_keywords(url), section, date_str, *extra_meta]
        meta_text = " ".join(p for p in meta_parts if p)
        body_text = extractor.body_text
        snippet_text = extractor.snippet_text or body_text[:SNIPPET_MAX_CHARS]

        tf_t, len_t = tokenize_field(title)
        tf_h, len_h = tokenize_field(headings_text)
        tf_m, len_m = tokenize_field(meta_text)
        tf_b, len_b = tokenize_field(body_text)

        if len_t == 0 and len_h == 0 and len_b == 0:
            continue

        doc_id = len(docs)
        docs.append(
            {
                "u": url,
                "t": title,
                "s": section,
                "d": date_str,
                "p": presenter,
                "b": round(prior, 3),
                "x": snippet_text,
                "l": [len_t, len_h, len_m, len_b],
            }
        )

        total_lens["t"] += len_t
        total_lens["h"] += len_h
        total_lens["m"] += len_m
        total_lens["b"] += len_b

        all_tokens = set(tf_t) | set(tf_h) | set(tf_m) | set(tf_b)
        for tok in all_tokens:
            inv.setdefault(tok, []).append(
                [
                    doc_id,
                    tf_t.get(tok, 0),
                    tf_h.get(tok, 0),
                    tf_m.get(tok, 0),
                    tf_b.get(tok, 0),
                ]
            )

    doc_count = len(docs)
    avgdl = {
        field: round(total_lens[field] / doc_count, 4) if doc_count and total_lens[field] > 0 else 1.0
        for field in ("t", "h", "m", "b")
    }

    sorted_inv = {tok: inv[tok] for tok in sorted(inv)}

    core = {
        "params": {
            "k1": BM25F_PARAMS["k1"],
            "b": BM25F_PARAMS["b"],
            "w": BM25F_PARAMS["w"],
            "avgdl": avgdl,
            "N": doc_count,
        },
        "docs": docs,
        "inv": sorted_inv,
    }

    manifest = {
        "version": 1,
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sections": SECTIONS,
        "shards": [
            {"id": "core", "kind": "full", "url": "core.json"},
        ],
    }

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (output_dir / "core.json").write_text(
            json.dumps(core, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

    return manifest, core


def damerau_levenshtein_is_one(a: str, b: str) -> bool:
    """Return True iff Damerau-Levenshtein distance between a and b is exactly 1."""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        if len(diffs) == 2:
            i, j = diffs
            return j == i + 1 and a[i] == b[j] and a[j] == b[i]
        return False
    # Insertion or deletion
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = 0
    found_diff = False
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        elif found_diff:
            return False
        else:
            found_diff = True
            j += 1
    return True


def score_index(
    core: dict[str, Any],
    query: str,
    section: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Reference BM25F query scorer matching assets/js/search.js for tests and CLI checks."""
    terms = tokenize_query(query)
    if not terms:
        return []

    params = core["params"]
    k1 = params["k1"]
    b_map = params["b"]
    w_map = params["w"]
    avgdl = params["avgdl"]
    n_docs = params["N"]
    docs = core["docs"]
    inv = core["inv"]
    vocab = list(inv.keys())

    # Accumulate best score per query term per doc
    doc_scores: dict[int, float] = {}
    doc_matched_terms: dict[int, int] = {}

    for term in terms:
        matched_tokens: list[tuple[str, float]] = []
        if term in inv:
            matched_tokens.append((term, 1.0))

        # Prefix expansion for terms >= 2 chars (skip pure exact-only when very long? No, prefix always helps)
        if len(term) >= 2:
            for tok in vocab:
                if tok != term and tok.startswith(term):
                    matched_tokens.append((tok, 0.75))

        # For callsigns with slash suffix (e.g. n6nfi/r), also match base callsign
        # so Python score_index matches assets/js/search.js behavior.
        if "/" in term:
            base = term.split("/", 1)[0]
            if base in inv and base != term:
                matched_tokens.append((base, 0.9))

        # Fallback for hyphenated query if no exact match
        if not matched_tokens and "-" in term:
            joined = term.replace("-", "")
            if joined in inv:
                matched_tokens.append((joined, 0.9))

        # 1-edit fuzzy match ONLY for all-alpha terms >= 5 chars when no exact match exists
        if term not in inv and re.fullmatch(r"[a-z]{5,}", term):
            for tok in vocab:
                if tok[0] == term[0] and re.fullmatch(r"[a-z]{4,}", tok) and damerau_levenshtein_is_one(term, tok):
                    matched_tokens.append((tok, 0.55))

        best_for_term: dict[int, float] = {}
        for tok, alpha in matched_tokens:
            postings = inv[tok]
            df = len(postings)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for doc_id, tf_t, tf_h, tf_m, tf_b in postings:
                doc = docs[doc_id]
                if section and doc["s"] != section:
                    continue
                lt, lh, lm, lb = doc["l"]
                tf_norm = 0.0
                if tf_t:
                    tf_norm += w_map["t"] * tf_t / (1.0 - b_map["t"] + b_map["t"] * lt / avgdl["t"])
                if tf_h:
                    tf_norm += w_map["h"] * tf_h / (1.0 - b_map["h"] + b_map["h"] * lh / avgdl["h"])
                if tf_m:
                    tf_norm += w_map["m"] * tf_m / (1.0 - b_map["m"] + b_map["m"] * lm / avgdl["m"])
                if tf_b:
                    tf_norm += w_map["b"] * tf_b / (1.0 - b_map["b"] + b_map["b"] * lb / avgdl["b"])
                s = alpha * idf * (tf_norm * (k1 + 1.0)) / (tf_norm + k1)
                if s > best_for_term.get(doc_id, 0.0):
                    best_for_term[doc_id] = s

        for doc_id, s in best_for_term.items():
            doc_scores[doc_id] = doc_scores.get(doc_id, 0.0) + s
            doc_matched_terms[doc_id] = doc_matched_terms.get(doc_id, 0) + 1

    results: list[tuple[float, str, str, dict[str, Any]]] = []
    raw_query_lower = clean_whitespace(query).lower()
    for doc_id, base_score in doc_scores.items():
        doc = docs[doc_id]
        score = base_score
        if len(terms) > 1:
            coverage = doc_matched_terms[doc_id] / len(terms)
            if coverage >= 1.0:
                score *= 1.25
                if raw_query_lower in doc["t"].lower():
                    score *= 1.15
                elif raw_query_lower in doc["x"].lower():
                    score *= 1.08
            else:
                score *= 0.6 + 0.4 * coverage
        score *= doc["b"]
        results.append((score, doc["d"], doc["t"], doc))

    # Sort descending by score, then descending by date (dated before undated), then ascending by title
    results.sort(
        key=lambda item: (
            -round(item[0], 6),
            1 if not item[1] else 0,
            tuple(-ord(c) for c in item[1]),
            item[2],
        )
    )
    return [{"score": round(r[0], 4), **r[3]} for r in results[:limit]]


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Build static BM25F search index from built Jekyll HTML in _site/."
    )
    parser.add_argument(
        "--site-dir",
        type=Path,
        default=repo_root / "_site",
        help="Path to built Jekyll _site directory (default: <repo>/_site).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=repo_root,
        help="Path to repository root (default: parent of script/).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Output directory for manifest.json and core.json (default: <site-dir>/assets/data/search).",
    )
    args = parser.parse_args()

    out_dir = args.output_dir or (args.site_dir / "assets" / "data" / "search")
    _, core = build_index(args.site_dir, args.repo_root, out_dir)
    core_bytes = (out_dir / "core.json").stat().st_size
    print(
        f"Built search index: {core['params']['N']} docs, "
        f"{len(core['inv'])} tokens, {core_bytes / 1024:.1f} KB -> {out_dir}"
    )


if __name__ == "__main__":
    main()
