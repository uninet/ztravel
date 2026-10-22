from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

from ..config import get_settings
from ..runtime.manager import SessionWorker
from ..schemas.travel import TravelPhase
from .breaker import get_breaker
from .guardrails import screen_output
from .roadbook_parser import parse_roadbook

logger = logging.getLogger(__name__)

# 联网核验不可用时，模型必须知道的实话。
# 这句话同时进 prompt（让模型别声称已核验）与产出 warnings（让用户看得见），
# 两处缺一不可：只改 prompt，用户看不到；只改 warnings，模型仍会写「已核验」。
WEB_SEARCH_UNAVAILABLE_NOTE = (
    "[联网核验服务当前不可用。本次没有任何信息经过联网检索或核验，"
    "开放时间、门票、预约要求、季节性关闭与交通接驳均未核实。"
    "请不要声称已核验、已联网或实时确认；凡涉及上述信息的地方，"
    "请直接写明「需出行前自行核实」，并在 warnings 中说明联网核验未生效。]"
)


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

        # warnings is advisory metadata, not a required output field. It was
        # previously validated with the same strictness as assistant_message,
        # using payload.get("warnings", []) — but that default only applies
        # when the key is absent. When the model writes "warnings": null it
        # becomes None, and when it writes a single string it becomes a str;
        # both raise, and a 1461-character, already-complete itinerary gets
        # thrown away along with it.
        # Now: None → [], a string → a single-element list, other non-list
        # types → [], and non-string entries are discarded individually.
        raw_warnings = payload.get("warnings")
        if raw_warnings is None:
            raw_warnings = []
        elif isinstance(raw_warnings, str):
            raw_warnings = [raw_warnings]
        elif not isinstance(raw_warnings, list):
            raw_warnings = []
        warnings = [
            item.strip()
            for item in raw_warnings
            if isinstance(item, str) and item.strip()
        ]

        return cls(
            assistant_message=message.strip(),
            phase=phase,
            roadbook_markdown=roadbook_markdown,
            warnings=warnings,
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
        "Do not include Markdown fences, explanations, or any text outside JSON. "
        "Fix only the field named in the error above and keep the other fields "
        "exactly as they were; do not rewrite the itinerary. "
        "The warnings field must be an array of strings (use [] if there are none)."
    )


def _log_failed_output(result: Any, problem: str) -> None:
    """最后一轮纠正仍然不合规时，把模型原文落日志。

    没有这段，线上只能看到二手的 "Invalid JSON: ..."，排查时拿不到
    模型究竟写了什么。
    """
    raw = getattr(result, "final_response", None)
    if not isinstance(raw, str):
        logger.warning("travel output failed validation: %s (no raw response)", problem)
        return
    logger.warning(
        "travel output failed validation: %s | raw=%s",
        problem,
        raw[:2000].replace("\n", "\\n"),
    )


def _salvage_envelope(payload: Any, problem: str) -> TravelEnvelope | None:
    """最后一轮纠正仍不合规时，尽量保住已经产出的路书。

    原先这条路径是「整条丢弃」——路书明明已经完整生成（实测 1461 字），
    却因为一个元数据字段的格式问题被扔掉，用户看到的是一句「生成失败」。
    这里只做降级保底：roadbook_markdown 缺失时救不回来，返回 None 走原来的抛错路径。
    """
    if not isinstance(payload, dict):
        return None
    markdown = payload.get("roadbook_markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        return None

    message = payload.get("assistant_message")
    if not isinstance(message, str) or not message.strip():
        message = "已生成行程草稿，部分信息未通过格式校验，请以行程内容为准。"

    phase = payload.get("phase")
    if not isinstance(phase, str) or phase not in TravelEnvelope.allowed_phases:
        phase = "daily_planning"

    return TravelEnvelope(
        assistant_message=message.strip(),
        phase=phase,
        roadbook_markdown=markdown,
        warnings=[
            f"Output did not fully pass validation ({problem}); "
            "the itinerary itself was kept as-is."
        ],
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
    head = (
        f"[今日日期：{today}。进行联网检索、核验开放时间/门票/预约/演出时间等"
        "实时信息时，请使用当前年份，不要使用过时的历史年份。]"
    )
    if not _web_search_available():
        head = f"{head}\n{WEB_SEARCH_UNAVAILABLE_NOTE}"
    return f"{head}\n\n{message}"


def _web_search_available() -> bool:
    """联网核验是否真的可用。取不到配置时按「不可用」处理 —— 宁可少说，不能说假话。"""
    try:
        return bool(get_settings().web_search_available)
    except Exception:  # 配置异常时不能把「不可用」误判成「可用」
        logger.warning("cannot read web_search_available; treating web search as unavailable")
        return False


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

    # 纠正额度是 2 次，不是 1 次。
    # 原先只有 1 次，那唯一一次额度被「两个不同违规串行挤占」消耗掉，
    # 于是「本轮再错一次」就直接终态 failed —— 实测里 92 条远端任务只有 1 条成功，
    # 而其中不少是「路书已完整生成，却因为一个元数据字段的格式问题被整条丢弃」。
    problem: str | None = None
    payload: Any = None
    result: Any = None
    envelope: TravelEnvelope | None = None

    for attempt in range(3):  # 1 次首发 + 2 次纠正
        try:
            result = await _guarded_run(
                worker,
                dated_message if attempt == 0 else _correction_message(problem or ""),
                watch,
            )
            payload = _extract_json_object(result.final_response)
            envelope = TravelEnvelope.from_payload(payload)
            break
        except (TravelOutputError, ValueError) as exc:
            problem = str(exc)
            if attempt == 2:
                # 最后一轮仍不合规：把模型原文落日志（排查要用第一手信息），
                # 再尽力保住已经产出的路书，而不是整条丢弃。
                _log_failed_output(result, problem)
                envelope = _salvage_envelope(payload, problem)
                if envelope is None:
                    raise
                break

    assert envelope is not None  # 循环内必然 break 或 raise

    if getattr(result, "finish_reason", None) == "max-tokens":
        envelope.warnings.append("The final response hit the token limit and may be truncated.")
    if not _web_search_available():
        # 联网核验实际不可用 → 产出的可信度必须如实标注。
        # 之前这里没有任何标记，于是「已核验」这类结论会随分享链接公开出去。
        envelope.warnings.append(
            "Web research/verification was NOT performed in this session: "
            "opening hours, tickets, reservation requirements, seasonal closures and "
            "transport connections have not been verified."
        )
    envelope.usage = usage
    envelope.warnings = _warnings_for_response(envelope)
    return envelope


def phase_literal(phase: str) -> TravelPhase:
    # Runtime validation has already constrained the value.
    return phase  # type: ignore[no-any-return]
