from __future__ import annotations

import time
from typing import Any

from ..config import Settings
from . import metrics
from .db import get_db


def record_turn_usage(
    settings: Settings,
    session_id: str,
    task_id: str | None,
    usage: dict[str, Any] | None,
) -> None:
    if not usage:
        return
    conn = get_db(settings)
    conn.execute(
        "INSERT INTO usage (ts, session_id, task_id, input_tokens, output_tokens,"
        " reasoning_tokens, total_tokens, web_calls) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            time.time(),
            session_id,
            task_id,
            int(usage.get("input_tokens", 0)),
            int(usage.get("output_tokens", 0)),
            int(usage.get("reasoning_tokens", 0)),
            int(usage.get("total_tokens", 0)),
            int(usage.get("web_calls", 0)),
        ),
    )
    conn.commit()
    metrics.tokens_total.inc(("input",), usage.get("input_tokens", 0))
    metrics.tokens_total.inc(("output",), usage.get("output_tokens", 0))
    metrics.tokens_total.inc(("reasoning",), usage.get("reasoning_tokens", 0))
    metrics.tool_calls_total.inc(("web",), usage.get("web_calls", 0))


def usage_summary(settings: Settings) -> dict[str, Any]:
    conn = get_db(settings)
    row = conn.execute(
        "SELECT COUNT(*) AS turns, COUNT(DISTINCT session_id) AS sessions,"
        " COALESCE(SUM(input_tokens),0) AS input_tokens,"
        " COALESCE(SUM(output_tokens),0) AS output_tokens,"
        " COALESCE(SUM(reasoning_tokens),0) AS reasoning_tokens,"
        " COALESCE(SUM(total_tokens),0) AS total_tokens,"
        " COALESCE(SUM(web_calls),0) AS web_calls"
        " FROM usage"
    ).fetchone()
    return dict(row)
