#!/usr/bin/env python3
"""Scan meetings/YYYY/YYYYMM.md and write past meetings metadata to _data/meetings.json."""

import argparse
import datetime
import json
import re
from pathlib import Path

MONTH_ABBRS = {
    "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr",
    "05": "May", "06": "Jun", "07": "Jul", "08": "Aug",
    "09": "Sep", "10": "Oct", "11": "Nov", "12": "Dec",
}


def clean_field(raw: str) -> str:
    """Strip markdown links/formatting and collapse whitespace."""
    s = raw.strip()
    # Remove Kramdown inline attribute lists like {:target="_blank"}
    s = re.sub(r"\{:[^}]*\}", "", s)
    # Replace markdown links [label](url) with label
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    # Strip backticks and bold markers
    s = s.replace("`", "").replace("**", "")
    # Collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_placeholder(val: str) -> bool:
    return not val or bool(re.fullmatch(r"__[^_]*__", val))


def parse_meeting(path: Path) -> tuple[str, str, bool]:
    presenter = ""
    topic = ""
    has_video = False
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not presenter and "**Presenter**:" in line:
                presenter = clean_field(line.split("**Presenter**:", 1)[1])
            elif not topic and "**Topic**:" in line:
                topic = clean_field(line.split("**Topic**:", 1)[1])
            if not has_video and ("youtube.com" in line.lower() or "youtu.be" in line.lower()):
                has_video = True
    if is_placeholder(presenter):
        presenter = ""
    if is_placeholder(topic):
        topic = "Monthly meeting"
    return presenter, topic, has_video


def collect_meetings(meetings_dir: Path, current_date: str) -> dict:
    years = []
    if meetings_dir.is_dir():
        year_dirs = sorted(
            (d for d in meetings_dir.iterdir()
             if d.is_dir() and re.fullmatch(r"20\d{2}", d.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        for year_dir in year_dirs:
            year = year_dir.name
            md_files = sorted(
                (p for p in year_dir.iterdir()
                 if p.is_file() and re.fullmatch(r"\d{6}\.md", p.name) and p.stem <= current_date),
                key=lambda p: p.name,
                reverse=True,
            )
            if not md_files:
                continue
            entries = []
            video_count = 0
            for md_path in md_files:
                yyyymm = md_path.stem
                mm = yyyymm[4:6]
                month_label = MONTH_ABBRS.get(mm, mm)
                presenter, topic, has_video = parse_meeting(md_path)
                if has_video:
                    video_count += 1
                entry = {
                    "month": month_label,
                    "url": f"/meetings/{year}/{yyyymm}.html",
                    "topic": topic,
                    "has_video": has_video,
                }
                if presenter:
                    entry["presenter"] = presenter
                entries.append(entry)
            years.append({
                "year": int(year),
                "video_count": video_count,
                "meetings": entries,
            })
    return {"years": years}


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Generate _data/meetings.json from meetings/YYYY/YYYYMM.md.")
    parser.add_argument(
        "--meetings-dir",
        type=Path,
        default=repo_root / "meetings",
        help="Path to the meetings directory (default: <repo>/meetings).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=repo_root / "_data" / "meetings.json",
        help="Output JSON path (default: <repo>/_data/meetings.json).",
    )
    args = parser.parse_args()

    current_date = datetime.date.today().strftime("%Y%m")
    data = collect_meetings(args.meetings_dir, current_date)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
