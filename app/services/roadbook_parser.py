from __future__ import annotations

import re
from typing import Any

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_TABLE_ROW_RE = re.compile(r"^\|.*\|\s*$")
_BULLET_RE = re.compile(r"^(?:[-*]|\d+[.)])\s+(.+)$")
_TIMED_ITEM_RE = re.compile(
    r"^(\d{1,2}):(\d{2})(?:\s*[-–—~至]\s*(\d{1,2}):(\d{2}))?\s*[·•\-—]\s*(.+)$"
)
_DAY_HEADING_RE = re.compile(r"^day\s*(\d+)\s*[｜|:：\-—]?\s*(.*)$", re.IGNORECASE)
_SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")
_DAY_NUMBER_RE = re.compile(r"day\s*(\d+)", re.IGNORECASE)

_HEADER_LABELS = {"日期", "date", "day"}

# Full-width digits and colon show up in model output; normalise before matching.
_HALF_WIDTH = str.maketrans("０１２３４５６７８９：", "0123456789:")


def _normalize_line(text: str) -> str:
    return text.translate(_HALF_WIDTH)


def _split_table_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(cell) or not cell for cell in cells)


def _is_header_row(cells: list[str]) -> bool:
    if not cells:
        return True
    return cells[0].strip().casefold() in _HEADER_LABELS


def _section_kind(heading: str) -> str | None:
    # A Day heading always wins: "### Day 1｜Overview 与清水寺" is a day title,
    # not the overview section merely because the title contains "Overview".
    if _DAY_HEADING_RE.match(heading.strip()):
        return "day"
    lowered = heading.lower()
    if "overview" in lowered:
        return "overview"
    if "出发前" in heading or "需要确认" in heading:
        return "confirmations"
    if "tips" in lowered or "提示" in heading:
        return "tips"
    return None


def _valid_time(hour: str, minute: str) -> bool:
    try:
        return 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59
    except ValueError:
        return False


def _match_timed_item(text: str) -> tuple[str, str] | None:
    """Return (time, text) for a timeline line, or None when it is not valid.

    Supports a single time (``09:00``) and a range (``09:00-11:00``); invalid
    clock values are rejected instead of being accepted as a "time".
    """
    normalized = _normalize_line(text)
    match = _TIMED_ITEM_RE.match(normalized)
    if not match:
        return None
    start_h, start_m, end_h, end_m, remainder = match.groups()
    if not _valid_time(start_h, start_m):
        return None
    if end_h is not None and not _valid_time(end_h, end_m):
        return None
    time_text = f"{start_h}:{start_m}"
    if end_h is not None:
        time_text = f"{time_text}-{end_h}:{end_m}"
    return time_text, remainder.strip()


def parse_roadbook(markdown: str | None) -> dict[str, Any] | None:
    """Deterministically parse the skill's markdown roadbook into a structure.

    The skill's playbook prescribes the format: a ``行程 Overview`` table, per-day
    sections headed ``### Day N｜标题`` with ``- HH:MM · 安排`` timeline items, an
    ``出发前需要确认`` section and a ``Tips`` section. Returns None when nothing
    could be recognized (the caller then falls back to the raw markdown).

    The result carries a ``warnings`` list when the parsed structure looks
    incomplete (unparseable timeline lines, overview/day count mismatch, ...).
    """
    if not isinstance(markdown, str) or not markdown.strip():
        return None

    intro_lines: list[str] = []
    overview: list[dict[str, str]] = []
    days: list[dict[str, Any]] = []
    confirmations: list[str] = []
    tips: list[str] = []
    unparsed_lines: list[str] = []

    section: str | None = None
    current_day: dict[str, Any] | None = None

    for raw_line in markdown.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            heading_text = heading_match.group(2).strip()
            kind = _section_kind(heading_text)
            if kind == "day":
                match = _DAY_HEADING_RE.match(heading_text)
                assert match is not None
                current_day = {
                    "day": f"Day {match.group(1)}",
                    "title": match.group(2).strip() or None,
                    "items": [],
                }
                days.append(current_day)
                section = "day"
            elif kind is not None:
                section = kind
                current_day = None
            else:
                section = None
                current_day = None
            continue

        if section is None:
            if not _TABLE_ROW_RE.match(stripped):
                intro_lines.append(stripped)
            continue

        if section == "overview":
            if _TABLE_ROW_RE.match(stripped):
                cells = _split_table_row(stripped)
                if _is_separator_row(cells) or _is_header_row(cells):
                    continue
                overview.append({
                    "day": cells[0] if len(cells) > 0 else "",
                    "region": cells[1] if len(cells) > 1 else "",
                    "summary": cells[2] if len(cells) > 2 else "",
                })
            continue

        if section == "day" and current_day is not None:
            bullet = _BULLET_RE.match(stripped)
            if bullet:
                text = bullet.group(1).strip()
                timed = _match_timed_item(text)
                if timed is not None:
                    time_text, remainder = timed
                    current_day["items"].append({
                        "time": time_text,
                        "text": remainder,
                    })
                else:
                    current_day["items"].append({"time": None, "text": text})
            elif not _TABLE_ROW_RE.match(stripped):
                unparsed_lines.append(stripped)
            continue

        if section in ("confirmations", "tips"):
            target = confirmations if section == "confirmations" else tips
            bullet = _BULLET_RE.match(stripped)
            if bullet:
                target.append(bullet.group(1).strip())
            elif not _TABLE_ROW_RE.match(stripped):
                target.append(stripped)
            continue

    if not (overview or days or confirmations or tips):
        return None

    warnings = _structure_warnings(overview, days, unparsed_lines)
    return {
        "intro": "\n".join(intro_lines) if intro_lines else None,
        "overview": overview,
        "days": days,
        "confirmations": confirmations,
        "tips": tips,
        "warnings": warnings,
    }


def _structure_warnings(
    overview: list[dict[str, str]],
    days: list[dict[str, Any]],
    unparsed_lines: list[str],
) -> list[str]:
    warnings: list[str] = []
    if unparsed_lines:
        sample = "、".join(unparsed_lines[:3])
        warnings.append(
            f"行程正文有 {len(unparsed_lines)} 行未能解析为时间线条目：{sample}"
        )

    day_numbers = [int(day["day"].split()[1]) for day in days]
    if day_numbers:
        expected = list(range(1, len(day_numbers) + 1))
        if day_numbers != expected:
            warnings.append(
                f"天次编号不连续：解析到 {', '.join('Day ' + str(n) for n in day_numbers)}"
            )

    if overview:
        overview_days: list[int] = []
        for row in overview:
            match = _DAY_NUMBER_RE.search(row.get("day", ""))
            if match:
                overview_days.append(int(match.group(1)))
        if len(overview_days) != len(days) or overview_days != day_numbers:
            warnings.append(
                f"行程概览列出 {len(overview)} 天，正文解析到 {len(days)} 天，请核对是否缺天"
            )
    return warnings
