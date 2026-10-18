from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

from ..runtime.manager import SessionWorker
from ..schemas.travel import TravelPhase
from .breaker import get_breaker
from .guardrails import screen_output
from .roadbook_parser import parse_roadbook


class TravelOutputError(ValueError):
    """The Harness final response could not be converted to the API envelope."""


# Prefix shared with the session store so internal correction retries can be
# distinguished from real user turns and excluded from history.
CORRECTION_PROMPT_PREFIX = "The previous final response was not valid for this API."


class TravelEnvelope:
    """Validated shape of the model-facing travel API response."""

    allowed_phases: set[str] = {
        "intake",
        "interest_discovery",
        "daily_planning",
        "confirmation",
        "delivered",
    }

    def __init__(
        self,
        *,
        assistant_message: str,
        phase: str,
        roadbook_markdown: str | None,
        warnings: list[str],
    ) -> None:
        self.assistant_message = assistant_message
        self.phase = phase
        self.roadbook_markdown = roadbook_markdown
        self.roadbook = parse_roadbook(roadbook_markdown)
        self.warnings = warnings
        self.usage: dict[str, Any] | None = None

    @classmethod
    def from_payload(cls, payload: Any) -> "TravelEnvelope":
        if not isinstance(payload, dict):
            raise TravelOutputError("API envelope must be a JSON object")

        message = payload.get("assistant_message")
        if not isinstance(message, str) or not message.strip():
            raise TravelOutputError("assistant_message must be a non-empty string")

        phase = payload.get("phase")
        if not isinstance(phase, str) or phase not in cls.allowed_phases:
            raise TravelOutputError(
                "phase must be intake, interest_discovery, daily_planning, "
                "confirmation, or delivered"
            )

        roadbook_markdown = payload.get("roadbook_markdown")
        if roadbook_markdown is not None and not isinstance(roadbook_markdown, str):
            raise TravelOutputError("roadbook_markdown must be a string or null")

        raw_warnings = payload.get("warnings", [])
        if not isinstance(raw_warnings, list) or not all(
            isinstance(item, str) for item in raw_warnings
        ):
            raise TravelOutputError("warnings must be an array of strings")

        return cls(
            assistant_message=message.strip(),
            phase=phase,
            roadbook_markdown=roadbook_markdown,
            warnings=[item.strip() for item in raw_warnings if item.strip()],
        )


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        first_newline = cleaned.find("\n")
        if first_newline >= 0:
            cleaned = cleaned[first_newline + 1 :]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

    start = cleaned.find("{")
    if start < 0:
        raise TravelOutputError("No JSON object was found")
    end = cleaned.rfind("}")
    if end <= start:
        raise TravelOutputError("JSON object was not closed")

    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise TravelOutputError(f"Invalid JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise TravelOutputError("Response is not a JSON object")
    return payload


def _correction_message(problem: str) -> str:
    return (
        f"{CORRECTION_PROMPT_PREFIX} "
        f"{problem} Return only a valid JSON object with keys "
        'assistant_message, phase, roadbook_markdown, and warnings. '
        "Do not include Markdown fences, explanations, or any text outside JSON."
    )


def _warnings_for_response(envelope: TravelEnvelope) -> list[str]:
    warnings = list(envelope.warnings)
    warnings.extend(screen_output(envelope.assistant_message, envelope.roadbook_markdown))
    if envelope.phase == "delivered" and not envelope.roadbook_markdown:
        warnings.append("The delivered phase is missing roadbook_markdown.")
    if envelope.phase != "delivered" and envelope.roadbook_markdown:
        warnings.append("roadbook_markdown was returned before the delivered phase.")
    return warnings


def _dated_prompt(message: str) -> str:
    """Prepend the current date so research queries use the current year."""
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    return (
        f"[今日日期：{today}。进行联网检索、核验开放时间/门票/预约/演出时间等"
        "实时信息时，请使用当前年份，不要使用过时的历史年份。]\n\n"
        f"{message}"
    )


def _new_usage() -> dict[str, Any]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "web_calls": 0,
    }


def _notification_watcher(on_notification, usage: dict[str, Any]):
    def wrapped(notification: Any) -> None:
        if on_notification is not None:
            on_notification(notification)
        payload = getattr(notification, "payload", None)
        if not isinstance(payload, dict):
            return
        event = payload.get("event")
        if not isinstance(event, dict):
            return
        data = event.get("data")
        if not isinstance(data, dict):
            return
        if event.get("type") == "assistant/message":
            usage_data = data.get("usage")
            if isinstance(usage_data, dict):
                usage["input_tokens"] += int(usage_data.get("inputTokens", 0) or 0)
                usage["output_tokens"] += int(usage_data.get("outputTokens", 0) or 0)
                usage["reasoning_tokens"] += int(usage_data.get("reasoningTokens", 0) or 0)
                usage["total_tokens"] += int(usage_data.get("totalTokens", 0) or 0)
        elif event.get("type") == "tool/call":
            name = data.get("name")
            if name in ("web_search", "web_fetch"):
                usage["web_calls"] += 1

    return wrapped


async def _guarded_run(
    worker: SessionWorker,
    content: str,
    on_notification,
) -> Any:
    breaker = get_breaker()
    if not breaker.allow():
        raise CircuitOpenError(
            "DeepSeek Harness is temporarily unavailable (circuit open). Please retry shortly."
        )
    try:
        result = await worker.run(content, on_notification=on_notification)
    except asyncio.CancelledError:
        raise
    except Exception:
        breaker.record_failure()
        raise
    breaker.record_success()
    return result


from .breaker import CircuitOpenError  # noqa: E402


async def run_travel_turn(
    worker: SessionWorker,
    message: str,
    *,
    on_notification=None,
) -> TravelEnvelope:
    breaker = get_breaker()
    if not breaker.allow():
        raise CircuitOpenError(
            "DeepSeek Harness is temporarily unavailable (circuit open). Please retry shortly."
        )
    dated_message = _dated_prompt(message)
    usage = _new_usage()
    watch = _notification_watcher(on_notification, usage)
    try:
        result = await _guarded_run(worker, dated_message, watch)
        payload = _extract_json_object(result.final_response)
        envelope = TravelEnvelope.from_payload(payload)
    except (TravelOutputError, ValueError) as exc:
        result = await _guarded_run(worker, _correction_message(str(exc)), watch)
        payload = _extract_json_object(result.final_response)
        envelope = TravelEnvelope.from_payload(payload)

    if getattr(result, "finish_reason", None) == "max-tokens":
        envelope.warnings.append("The final response hit the token limit and may be truncated.")
    envelope.usage = usage
    envelope.warnings = _warnings_for_response(envelope)
    return envelope


def phase_literal(phase: str) -> TravelPhase:
    # Runtime validation has already constrained the value.
    return phase  # type: ignore[no-any-return]
