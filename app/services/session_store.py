from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import zstandard

from ..config import Settings
from .travel_agent import CORRECTION_PROMPT_PREFIX
from .roadbook_parser import parse_roadbook

NAMESPACES = {"travel"}


def _safe_namespace(namespace: str) -> str:
    if namespace not in NAMESPACES:
        raise ValueError("namespace must be travel")
    return namespace


def _safe_session_id(session_id: str) -> str:
    try:
        return str(uuid.UUID(session_id))
    except (ValueError, TypeError) as exc:
        raise ValueError("session_id must be a UUID") from exc


def _text_content(content: Any) -> str:
    if not isinstance(content, list):
        return ""
    return "\n\n".join(
        block.get("text", "")
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ).strip()


def _event_time(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if path.suffix == ".zstd":
        with path.open("rb") as raw:
            with zstandard.ZstdDecompressor().stream_reader(raw) as reader:
                text = reader.read().decode("utf-8")
    else:
        text = path.read_text(encoding="utf-8")

    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            events.append(item)
    return events


def _session_file(settings: Settings, namespace: str, session_id: str) -> Path | None:
    root = settings.dsh_home / namespace / "sessions"
    if not root.exists():
        return None
    candidates = [
        *root.glob(f"**/{session_id}/session.v3.jsonl.zstd"),
        *root.glob(f"**/{session_id}/session.v3.jsonl"),
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _strip_injected_context(text: str) -> str:
    """Remove leading bracketed context lines the API injects (e.g. date)."""
    kept = [line for line in text.splitlines() if not (
        line.strip().startswith("[") and line.strip().endswith("]")
    )]
    return "\n".join(kept).strip()


def _is_internal_correction(text: str) -> bool:
    """True when the user message is an internal validation-correction retry.

    The API sends correction prompts to the Harness as user messages when the
    model's first response fails envelope validation. Those must not
    appear in history as if the user had actually sent them.
    """
    return text.startswith(CORRECTION_PROMPT_PREFIX)


def _title_from_text(text: str) -> str:
    """First meaningful line of the user message, skipping injected context.

    The API prepends a bracketed context line (e.g. "[今日日期：2026-10-17。...]")
    to the first user message; that must not become the conversation title.
    """
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            continue
        return stripped[:80]
    return "未命名会话"


def _summarize_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    session_id = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    title = "未命名会话"
    turns: list[dict[str, Any]] = []
    current_user = ""
    current_assistant = ""
    current_turn: int | None = None

    def finish_turn() -> None:
        nonlocal current_user, current_assistant, current_turn
        if current_turn is None or not current_user:
            current_user = ""
            current_assistant = ""
            current_turn = None
            return

        if not _is_internal_correction(current_user):
            turns.append({
                # Renumber sequentially so history only shows real user turns.
                "turn": len(turns) + 1,
                "user_message": current_user,
                "assistant_message": current_assistant or None,
            })
        current_user = ""
        current_assistant = ""
        current_turn = None

    for event in events:
        event_type = event.get("type")
        time_value = _event_time(event.get("time"))
        if time_value:
            updated_at = time_value
            if created_at is None:
                created_at = time_value

        if event_type == "session":
            session_id = str(event.get("id") or session_id)
            raw_created = _event_time(event.get("createdAt"))
            if raw_created:
                created_at = raw_created
            continue

        if event_type == "turn/start":
            finish_turn()
            data = event.get("data") or {}
            current_turn = data.get("turn") if isinstance(data, dict) else None
            continue

        if event_type == "user/message":
            data = event.get("data") or {}
            source = data.get("source") or {}
            if isinstance(data, dict) and isinstance(source, dict) and source.get("kind") == "user":
                text = _text_content(data.get("content"))
                if text:
                    if not current_user:
                        current_user = _strip_injected_context(text)
                        if title == "未命名会话":
                            title = _title_from_text(current_user)

        if event_type == "assistant/message":
            data = event.get("data") or {}
            message = data.get("message") if isinstance(data, dict) else None
            if isinstance(message, dict):
                text = _text_content(message.get("content"))
                if text:
                    current_assistant = text

    finish_turn()
    return {
        "session_id": session_id,
        "created_at": _iso(created_at),
        "updated_at": _iso(updated_at),
        "title": title,
        "turns": turns,
    }


def _travel_envelope(text: str) -> dict[str, Any]:
    try:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            payload = json.loads(text[start:end + 1])
            if isinstance(payload, dict) and "assistant_message" in payload:
                markdown = payload.get("roadbook_markdown")
                return {
                    "message": payload.get("assistant_message") or text,
                    "phase": payload.get("phase"),
                    # Derive the structured roadbook from the stored markdown so
                    # history always matches the live API response.
                    "roadbook": parse_roadbook(markdown),
                    "roadbook_markdown": markdown,
                    "warnings": payload.get("warnings") or [],
                }
    except (json.JSONDecodeError, TypeError):
        pass
    return {"message": text, "phase": None, "roadbook": None, "roadbook_markdown": None, "warnings": []}


def delete_session(settings: Settings, namespace: str, session_id: str) -> bool:
    """Delete a session's stored files. Returns True when a session existed."""
    namespace = _safe_namespace(namespace)
    session_id = _safe_session_id(session_id)

    path = _session_file(settings, namespace, session_id)
    if path is None:
        return False

    # Remove the harness session directory (session event files live here).
    shutil.rmtree(path.parent, ignore_errors=True)
    # Remove the session's harness workspace (files the agent created).
    workspace = settings.dsh_workspace / namespace / session_id
    shutil.rmtree(workspace, ignore_errors=True)
    return True


def list_sessions(settings: Settings, namespace: str) -> list[dict[str, Any]]:
    namespace = _safe_namespace(namespace)
    root = settings.dsh_home / namespace / "sessions"
    if not root.exists():
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pattern in ("**/session.v3.jsonl.zstd", "**/session.v3.jsonl"):
        for path in root.glob(pattern):
            session_id = path.parent.name
            if session_id in seen or not _safe_session_id(session_id):
                continue
            seen.add(session_id)
            try:
                events = _read_events(path)
                summary = _summarize_events(events)
            except (OSError, UnicodeError):
                continue
            if summary.get("session_id") and summary["session_id"] != session_id:
                session_id = summary["session_id"]
            items.append({
                "namespace": namespace,
                "session_id": session_id,
                "title": summary["title"],
                "created_at": summary["created_at"],
                "updated_at": summary["updated_at"],
                "turn_count": len(summary["turns"]),
            })

    items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return items


def get_history(settings: Settings, namespace: str, session_id: str) -> dict[str, Any]:
    namespace = _safe_namespace(namespace)
    session_id = _safe_session_id(session_id)
    path = _session_file(settings, namespace, session_id)
    if path is None:
        raise FileNotFoundError("session not found")

    events = _read_events(path)
    summary = _summarize_events(events)
    turns: list[dict[str, Any]] = []
    for turn in summary["turns"]:
        item: dict[str, Any] = {
            "turn": turn["turn"],
            "user_message": turn["user_message"],
            "assistant_message": turn["assistant_message"],
        }
        if namespace == "travel" and turn["assistant_message"]:
            item.update(_travel_envelope(turn["assistant_message"]))
        turns.append(item)

    return {
        "namespace": namespace,
        "session_id": session_id,
        "title": summary["title"],
        "created_at": summary["created_at"],
        "updated_at": summary["updated_at"],
        "turns": turns,
    }
