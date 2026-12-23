from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlsplit

from ..config import get_settings

# User-facing labels for the coarse planning stages.
PHASE_LABELS: dict[str, str] = {
    "intake": "正在理解你的旅行需求",
    "researching": "正在搜索景点、美食与玩法",
    "verifying": "正在核验开放时间与实时信息",
    "writing": "正在编排逐日行程",
}

# Fallback label per tool when no safe detail can be derived.
_TOOL_LABELS: dict[str, str] = {
    "skill": "正在加载行程规划方法论",
    "glob": "正在查阅行程规划规范",
    "read": "正在查阅行程规划规范",
    "web_search": "正在搜索并筛选相关攻略",
    "web_fetch": "正在核验实时信息",
}

# Labels used when web verification is unavailable: never imply verification.
_UNVERIFIED_TOOL_LABELS: dict[str, str] = {
    "web_search": "正在检索相关参考（未核验）",
    "web_fetch": "正在读取网页（未核验）",
}

_DEFAULT_TOOL_LABEL = "正在处理行程信息"

# Event types that carry no user-facing progress signal.
_IGNORED_EVENTS: frozenset[str] = frozenset({
    "agent/inbox/spliced",
    "system/message",
    "user/message",
    "request/header",
    "request/context",
    "session/title",
    "step/start",
    "step/end",
    "web/deepseek-search-llm-request",
})


def _parse_arguments(arguments: Any) -> dict[str, Any] | None:
    if not isinstance(arguments, str) or not arguments:
        return None
    try:
        parsed = json.loads(arguments)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _tool_detail(name: str, arguments: Any) -> str:
    """Derive a short, safe detail for a tool call (never raw fetch content)."""
    parsed = _parse_arguments(arguments)
    if parsed is None:
        return ""

    if name == "web_search":
        queries = parsed.get("queries")
        if isinstance(queries, list):
            texts = [q for q in queries if isinstance(q, str) and q.strip()]
            if texts:
                return "；".join(texts[:2])
        return ""

    if name == "web_fetch":
        url = parsed.get("url")
        if isinstance(url, str) and url.strip():
            host = urlsplit(url).netloc
            return host or url.strip()
        return ""

    # skill / glob / read may reference internal paths or skill names; hide them.
    return ""


def _tool_label(name: str, detail: str, *, web_search_available: bool = True) -> str:
    if not web_search_available and name in _UNVERIFIED_TOOL_LABELS:
        base = _UNVERIFIED_TOOL_LABELS[name]
        return f"{base}：" if detail else base
    if name == "web_search" and detail:
        return "正在搜索并筛选："
    if name == "web_fetch" and detail:
        return "正在核验实时信息："
    return _TOOL_LABELS.get(name, _DEFAULT_TOOL_LABEL)


class ProgressTranslator:
    """Translate raw DeepSeek Harness notifications into user-friendly progress events.

    The translator is stateful per API request: it tracks the current coarse
    planning stage, a monotonic step counter, and the elapsed time since the
    request began. It intentionally never forwards raw reasoning text, system
    prompts, internal paths, or fetched web content.
    """

    def __init__(self, web_search_available: bool | None = None) -> None:
        if web_search_available is None:
            try:
                web_search_available = bool(get_settings().web_search_available)
            except Exception:
                web_search_available = False
        self.web_search_available = web_search_available
        self._started = time.monotonic()
        self._phase: str | None = None
        self._step_no = 0
        self._saw_search = False
        self._saw_fetch = False

    def reset(self) -> None:
        self._started = time.monotonic()
        self._phase = None
        self._step_no = 0
        self._saw_search = False
        self._saw_fetch = False

    def consume(self, notification: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        if getattr(notification, "method", None) != "session.event":
            return None
        payload = getattr(notification, "payload", None)
        if not isinstance(payload, dict):
            return None
        event = payload.get("event")
        if not isinstance(event, dict):
            return None
        if event.get("type") in _IGNORED_EVENTS:
            return None
        data = event.get("data")
        if not isinstance(data, dict):
            data = {}

        event_type = event.get("type")
        if event_type == "turn/start":
            return self._phase_event("intake")
        if event_type == "turn/end":
            return self._end_events()
        if event_type == "tool/call":
            return self._tool_event(data)
        if event_type == "assistant/message":
            return self._assistant_event(data)
        return None

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self._started) * 1000)

    def _base(self, kind: str) -> dict[str, Any]:
        event: dict[str, Any] = {
            "kind": kind,
            "step_no": self._step_no,
            "elapsed_ms": self._elapsed_ms(),
        }
        if self._phase is not None:
            event["phase"] = self._phase
        return event

    def _phase_event(self, phase: str) -> dict[str, Any]:
        self._phase = phase
        event = self._base("phase")
        event["label"] = PHASE_LABELS[phase]
        return event

    def _end_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        if self._step_no == 0:
            # Follow-up turns often need no new research/tool work (the model
            # refines from the existing session context), so there are no tool
            # steps to show. Emit a synthetic step so the process panel is not
            # empty and the user sees the turn still did something.
            self._phase = "writing"
            self._step_no += 1
            event = self._base("step")
            event["label"] = "正在根据你的反馈调整行程"
            events.append(event)
        events.append(self._done_event())
        return events

    def _done_event(self) -> dict[str, Any]:
        event = self._base("done")
        event["label"] = "行程要点整理完成"
        return event

    def _assistant_event(self, data: dict[str, Any]) -> dict[str, Any] | None:
        message = data.get("message")
        content = message.get("content", []) if isinstance(message, dict) else []
        has_tool_call = any(
            isinstance(block, dict) and block.get("type") == "tool-call"
            for block in content
        )
        if not has_tool_call and (self._saw_search or self._saw_fetch):
            return self._phase_event("writing")
        return None

    def _tool_event(self, data: dict[str, Any]) -> dict[str, Any] | None:
        name = data.get("name")
        if not isinstance(name, str) or not name:
            return None

        if name == "web_search":
            self._saw_search = True
            self._phase = "researching"
        elif name == "web_fetch":
            self._saw_fetch = True
            if self.web_search_available:
                self._phase = "verifying"

        detail = _tool_detail(name, data.get("arguments"))
        self._step_no += 1
        event = self._base("step")
        event["label"] = _tool_label(
            name, detail, web_search_available=self.web_search_available
        )
        event["tool"] = name
        if detail:
            event["detail"] = detail
        return event
