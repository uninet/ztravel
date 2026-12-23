from __future__ import annotations

import re
from typing import Any

"""Normalize model-declared structured_days without inventing any facts.

乙方案：模型直接输出逐日结构化条目，替代下游对 Markdown 的关键词推断。
这里只做类型/长度/范围清洗；缺失的 time、durationMin、type 一律保持空值，
绝不按相邻条目补时间或按文字猜类别（那属于虚构，是旧链路的缺陷）。
"""

ALLOWED_TYPES = frozenset({"sight", "food", "hotel", "transit", "free"})
MAX_DAYS = 15
MAX_ITEMS_PER_DAY = 12
MAX_TITLE = 60
MAX_NOTE = 200
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _int_or_zero(value: Any, maximum: int) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if 0 <= n <= maximum else 0


def normalize_structured_days(raw: Any) -> list[dict[str, Any]] | None:
    """Return cleaned structured days, or None when no valid day/item exists."""
    if not isinstance(raw, list):
        return None

    merged: dict[int, dict[str, Any]] = {}
    for day in raw:
        if not isinstance(day, dict):
            continue
        try:
            index = int(day.get("day"))
        except (TypeError, ValueError):
            continue
        if index < 1 or index > MAX_DAYS:
            continue
        slot = merged.get(index)
        if slot is None:
            slot = {"day": index, "title": _text(day.get("title"), MAX_TITLE), "items": []}
            merged[index] = slot
        elif not slot["title"]:
            slot["title"] = _text(day.get("title"), MAX_TITLE)

        items = day.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or len(slot["items"]) >= MAX_ITEMS_PER_DAY:
                continue
            title = _text(item.get("title"), MAX_TITLE)
            note = _text(item.get("note"), MAX_NOTE)
            if not title and not note:
                continue
            time = _text(item.get("time"), 5)
            if not _HHMM_RE.match(time):
                time = ""
            kind = _text(item.get("type"), 20).lower()
            if kind not in ALLOWED_TYPES:
                kind = ""
            slot["items"].append({
                "time": time or None,
                "type": kind or None,
                "title": title,
                "durationMin": _int_or_zero(item.get("durationMin"), 480),
                "note": note,
            })

    out = [merged[k] for k in sorted(merged) if merged[k]["items"]]
    return out or None
