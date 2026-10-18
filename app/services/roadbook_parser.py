from __future__ import annotations

import re
from typing import Any

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_TABLE_ROW_RE = re.compile(r"^\|.*\|\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(.+)$")
_TIMED_ITEM_RE = re.compile(r"^(\d{1,2}:\d{2})\s*[·•\-—]\s*(.+)$")
_DAY_HEADING_RE = re.compile(r"^day\s*(\d+)\s*[｜:：\-—]?\s*(.*)$", re.IGNORECASE)
_SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")

_HEADER_LABELS = {"日期", "date", "day"}


def _split_table_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(cell) or not cell for cell in cells)


def _is_header_row(cells: list[str]) -> bool:
    if not cells:
        return True
    return cells[0].strip() in _HEADER_LABELS


def _section_kind(heading: str) -> str | None:
    lowered = heading.lower()
    if "overview" in lowered:
        return "overview"
    if "出发前" in heading or "需要确认" in heading:
        return "confirmations"
    if "tips" in lowered or "提示" in heading:
        return "tips"
    if _DAY_HEADING_RE.match(heading.strip()):
        return "day"
    return None


def parse_roadbook(markdown: str | None) -> dict[str, Any] | None:
    """Deterministically parse the skill's markdown roadbook into a structure.

    The skill's playbook prescribes the format: a ``行程 Overview`` table, per-day
    sections headed ``### Day N｜标题`` with ``- HH:MM · 安排`` timeline items, an
    ``出发前需要确认`` section and a ``Tips`` section. Returns None when nothing
    could be recognized (the caller then falls back to the raw markdown).
    """
    if not isinstance(markdown, str) or not markdown.strip():
        return None

    intro_lines: list[str] = []
    overview: list[dict[str, str]] = []
    days: list[dict[str, Any]] = []
    confirmations: list[str] = []
    tips: list[str] = []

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
                timed = _TIMED_ITEM_RE.match(text)
                if timed:
                    current_day["items"].append({
                        "time": timed.group(1),
                        "text": timed.group(2).strip(),
                    })
                else:
                    current_day["items"].append({"time": None, "text": text})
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

    return {
        "intro": "\n".join(intro_lines) if intro_lines else None,
        "overview": overview,
        "days": days,
        "confirmations": confirmations,
        "tips": tips,
    }
