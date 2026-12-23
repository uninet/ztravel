from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from ..config import get_settings
from ..runtime.manager import SessionWorker
from ..schemas.travel import TravelPhase
from .breaker import CircuitOpenError, get_breaker
from .envelope import (
    CORRECTION_PROMPT_PREFIX,
    EnvelopeParseError,
    extract_json_object,
    normalize_warnings,
)
from .guardrails import screen_output
from .roadbook_parser import parse_roadbook
from .structured_days import normalize_structured_days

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

# 无联网模式下的研究协议：替换掉「按配额做 web 调用」的那套指令。
NO_WEB_RESEARCH_PROTOCOL = (
    "Web access is disabled for this deployment: do NOT call web_search or "
    "web_fetch. Never claim anything was verified, checked or looked up online. "
    "Write all opening hours, ticket prices, reservation rules, seasonal closures "
    "and transport connections under 出发前需要确认 as unverified items to check "
    "before departure. Everything else follows the same roadbook format rules."
)

# 联网核验实际不可用时的对外警示。保留英文括注，兼容既有下游关键词识别。
WEB_SEARCH_UNAVAILABLE_WARNING = (
    "本次未进行联网核验：开放时间、门票、预约要求、季节关闭与交通接驳均待出行前自行确认。"
    "（Web research/verification was NOT performed in this session.）"
)


class TravelOutputError(ValueError):
    """The Harness final response could not be converted to the API envelope."""


PHASE_ALIASES: dict[str, str] = {
    "intake": "intake",
    "onboarding": "intake",
    "questions": "intake",
    "clarification": "intake",
    "interest_discovery": "interest_discovery",
    "interest": "interest_discovery",
    "discovery": "interest_discovery",
    "daily_planning": "daily_planning",
    "planning": "daily_planning",
    "itinerary_planning": "daily_planning",
    "writing": "daily_planning",
    "confirmation": "confirmation",
    "confirming": "confirmation",
    "confirm": "confirmation",
    "delivered": "delivered",
    "delivery": "delivered",
    "deliver": "delivered",
    "complete": "delivered",
    "completed": "delivered",
    "final": "delivered",
    "done": "delivered",
    "roadbook_delivery": "delivered",
    "roadbook_delivered": "delivered",
    "ready": "delivered",
}


def _normalize_phase(raw: Any, has_roadbook: bool) -> str:
    """把模型常见的近义 phase 归一到 API 枚举。

    线上实测模型常把完整路书写成 delivery / roadbook_delivery / final，
    严格枚举校验会把整轮打回重跑（多耗 5–15s）。这里做同义归一；若已产出
    完整路书但仍无法识别，按 delivered 处理；没有路书时仍严格要求枚举。
    """
    key = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if key in PHASE_ALIASES:
        return PHASE_ALIASES[key]
    if has_roadbook:
        return "delivered"
    raise TravelOutputError(
        "phase must be intake, interest_discovery, daily_planning, "
        "confirmation, or delivered"
    )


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
        structured_days: list[dict[str, Any]] | None = None,
    ) -> None:
        self.assistant_message = assistant_message
        self.phase = phase
        self.roadbook_markdown = roadbook_markdown
        self.roadbook = parse_roadbook(roadbook_markdown)
        self.structured_days = structured_days
        self.warnings = warnings
        self.usage: dict[str, Any] | None = None

    @classmethod
    def from_payload(cls, payload: Any) -> "TravelEnvelope":
        if not isinstance(payload, dict):
            raise TravelOutputError("API envelope must be a JSON object")

        message = payload.get("assistant_message")
        if not isinstance(message, str) or not message.strip():
            raise TravelOutputError("assistant_message must be a non-empty string")

        roadbook_markdown = payload.get("roadbook_markdown")
        if roadbook_markdown is not None and not isinstance(roadbook_markdown, str):
            raise TravelOutputError("roadbook_markdown must be a string or null")

        has_roadbook = (
            isinstance(roadbook_markdown, str) and bool(roadbook_markdown.strip())
        )
        phase = _normalize_phase(payload.get("phase"), has_roadbook)

        return cls(
            assistant_message=message.strip(),
            phase=phase,
            roadbook_markdown=roadbook_markdown,
            warnings=normalize_warnings(payload.get("warnings")),
            structured_days=normalize_structured_days(payload.get("structured_days")),
        )


def _extract_json_object(text: str) -> dict[str, Any]:
    try:
        return extract_json_object(text)
    except EnvelopeParseError as exc:
        raise TravelOutputError(str(exc)) from exc


def _correction_message(
    problem: str,
    original_message: str = "",
    *,
    had_payload: bool = True,
) -> str:
    fix_instruction = (
        "Fix only the field named in the error above and keep the other fields "
        "exactly as they were; do not rewrite the itinerary. "
        if had_payload
        else "There was no valid JSON object to patch: regenerate the complete "
        "JSON object for the user's request below. "
    )
    parts = [
        f"{CORRECTION_PROMPT_PREFIX} {problem} Return only a valid JSON object with keys "
        "assistant_message, phase, roadbook_markdown, structured_days, and warnings. "
        "Do not include Markdown fences, explanations, or any text outside JSON. "
        f"{fix_instruction}"
        "The warnings field must be an array of strings (use [] if there are none)."
    ]
    if original_message.strip():
        snippet = original_message.strip()
        if len(snippet) > 500:
            snippet = snippet[:500] + "…"
        parts.append(f"The user's original request was: {snippet}")
    return " ".join(parts)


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


def _salvage_envelope(payload: Any, problem: str, *, round_no: int) -> TravelEnvelope | None:
    """最后一轮纠正仍不合规时，尽量保住本轮已经产出的路书。

    只接受「本轮」解析成功的 payload（由调用方在每轮开头重置）；路书缺失
    时救不回来，返回 None 走原来的抛错路径。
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
        structured_days=normalize_structured_days(payload.get("structured_days")),
        warnings=[
            f"Output did not fully pass validation ({problem}); "
            f"第 {round_no} 轮的行程内容已按原样保留，请核对是否为本轮结果。"
        ],
    )


def _warnings_for_response(envelope: TravelEnvelope) -> list[str]:
    warnings = list(envelope.warnings)
    warnings.extend(screen_output(envelope.assistant_message, envelope.roadbook_markdown))
    if envelope.phase == "delivered" and not envelope.roadbook_markdown:
        warnings.append(
            "The delivered phase is missing roadbook_markdown; 本次交付没有可渲染的路书。"
        )
    if envelope.phase == "delivered" and envelope.roadbook is None:
        warnings.append(
            "路书结构解析失败：roadbook_markdown 存在但无法识别为结构化行程，结构化数据不可用。"
        )
    if envelope.phase != "delivered" and envelope.roadbook_markdown:
        warnings.append("roadbook_markdown was returned before the delivered phase.")
    if envelope.roadbook is not None:
        warnings.extend(envelope.roadbook.get("warnings") or [])
    if (
        envelope.phase == "delivered"
        and envelope.roadbook_markdown
        and not envelope.structured_days
    ):
        warnings.append(
            "structured_days was missing; the client will fall back to parsing "
            "the Markdown roadbook."
        )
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


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0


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
                usage["input_tokens"] += _safe_int(usage_data.get("inputTokens"))
                usage["output_tokens"] += _safe_int(usage_data.get("outputTokens"))
                usage["reasoning_tokens"] += _safe_int(usage_data.get("reasoningTokens"))
                usage["total_tokens"] += _safe_int(usage_data.get("totalTokens"))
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
        return await worker.run(content, on_notification=on_notification)
    except asyncio.CancelledError:
        raise


TRUNCATION_FINISH_REASONS = {"max-tokens", "max_tokens", "length"}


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
    result: Any = None
    previous_had_payload = False

    try:
        for attempt in range(3):  # 1 次首发 + 2 次纠正
            # Reset per attempt: salvage must only ever rescue THIS round's payload.
            payload: Any = None
            try:
                result = await _guarded_run(
                    worker,
                    dated_message
                    if attempt == 0
                    else _correction_message(
                        problem or "",
                        message,
                        had_payload=previous_had_payload,
                    ),
                    watch,
                )
                payload = _extract_json_object(result.final_response)
                envelope = TravelEnvelope.from_payload(payload)
                break
            except (TravelOutputError, ValueError) as exc:
                problem = str(exc)
                previous_had_payload = payload is not None
                if attempt == 2:
                    # 最后一轮仍不合规：把模型原文落日志（排查要用第一手信息），
                    # 再尽力保住本轮已经产出的路书，而不是整条丢弃。
                    _log_failed_output(result, problem)
                    envelope = _salvage_envelope(payload, problem, round_no=attempt + 1)
                    if envelope is None:
                        raise
                    break
        else:  # pragma: no cover - loop always breaks or raises
            raise TravelOutputError("travel turn ended without an envelope")

        assert envelope is not None

        if getattr(result, "finish_reason", None) in TRUNCATION_FINISH_REASONS:
            envelope.warnings.append(
                "本次输出达到长度上限，行程末尾可能被截断"
                "（The final response hit the token limit and may be truncated.）。"
            )
        if not _web_search_available():
            # 联网核验实际不可用 → 产出的可信度必须如实标注。
            envelope.warnings.append(WEB_SEARCH_UNAVAILABLE_WARNING)
        envelope.usage = usage
        envelope.warnings = _warnings_for_response(envelope)
    except CircuitOpenError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:
        # 熔断按「一次 API 请求 = 一次失败」计数，避免单次请求 3 轮重试
        # 就把全局熔断打开 60 秒。
        breaker.record_failure()
        raise
    else:
        breaker.record_success()
        return envelope


def phase_literal(phase: str) -> TravelPhase:
    # Runtime validation has already constrained the value.
    return phase  # type: ignore[no-any-return]
