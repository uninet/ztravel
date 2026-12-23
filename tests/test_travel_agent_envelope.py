"""travel_agent 输出契约 · 字段级测试（2026-10-22 补）

原先 `from_payload` 与 `run_travel_turn` **零覆盖**：
71 个测试全绿，却漏掉的正是「一条已生成完整的路书被整条作废」那条 P0。
这里把每个字段的负例、纠正额度、以及保底路径都钉住。

对应的线上事故：
- 模型把 `warnings` 写成字符串 → `payload.get("warnings", [])` 拿到 str → 抛
  "warnings must be an array of strings" → 已经写完的 1461 字路书整条丢弃。
- 纠正额度只有 1 次，被两个不同违规串行挤占 → 没有第二次机会 → 终态 failed。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.services.travel_agent import (
    TravelEnvelope,
    TravelOutputError,
    run_travel_turn,
)


@dataclass
class _Result:
    final_response: str
    finish_reason: str | None = "completed"


@dataclass
class _Worker:
    responses: list[Any] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)

    async def run(self, content: str, *, on_notification=None):
        self.calls.append(content)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _Result(final_response=item)


def _payload(**over) -> dict:
    base = {
        "assistant_message": "已按你的需求排好两日行程",
        "phase": "delivered",
        "roadbook_markdown": "# 成都两日\n\n## Day 1\n- 宽窄巷子",
        "warnings": [],
    }
    base.update(over)
    return base


def _json(**over) -> str:
    return json.dumps(_payload(**over), ensure_ascii=False)


# --------------------------------------------------------------------------
# warnings 是咨询性元数据：宽松处理，任何一种形状都不该让整条行程作废
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ([], []),
        (None, []),
        ("自动搜索接口配置异常", ["自动搜索接口配置异常"]),
        (["a", "", "   ", 3, None, "b"], ["a", "b"]),
        (5, []),
        ({"x": 1}, []),
        (True, []),
    ],
)
def test_warnings_按类型宽松处理(raw, expected):
    env = TravelEnvelope.from_payload(_payload(warnings=raw))
    assert env.warnings == expected


def test_warnings_字段缺失时为空列表():
    p = _payload()
    p.pop("warnings")
    assert TravelEnvelope.from_payload(p).warnings == []


# --------------------------------------------------------------------------
# 核心字段仍然严格校验：宽松只给元数据放宽，不给正文放宽
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {"assistant_message": ""},
        {"assistant_message": 123},
        {"roadbook_markdown": 123},
    ],
)
def test_核心字段不合规仍然抛错(over):
    with pytest.raises(TravelOutputError):
        TravelEnvelope.from_payload(_payload(**over))


def test_整个载荷不是对象时抛错():
    with pytest.raises(TravelOutputError):
        TravelEnvelope.from_payload(["not", "an", "object"])


# --------------------------------------------------------------------------
# run_travel_turn：纠正额度与保底路径
# --------------------------------------------------------------------------


def test_未知phase有完整路书时归一为delivered():
    env = TravelEnvelope.from_payload(_payload(phase="weird_phase"))
    assert env.phase == "delivered"


def test_近义phase别名归一():
    for alias, expected in (
        ("delivery", "delivered"),
        ("roadbook_delivery", "delivered"),
        ("final", "delivered"),
        ("writing", "daily_planning"),
    ):
        env = TravelEnvelope.from_payload(_payload(phase=alias))
        assert env.phase == expected


def test_无路书时非法phase仍然抛错():
    with pytest.raises(TravelOutputError):
        TravelEnvelope.from_payload(_payload(phase="weird_phase", roadbook_markdown=None))


def test_第一次就合规():
    worker = _Worker(responses=[_json()])
    env = asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert env.phase == "delivered"
    assert len(worker.calls) == 1


def test_字符串形式的warnings不再让整条行程作废():
    """这就是线上那条 P0：warnings 写成字符串 → 整条作废，路书丢了。"""
    worker = _Worker(
        responses=[_json(warnings="本次会话的自动搜索接口配置异常")]
    )
    env = asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert env.roadbook_markdown, "路书不该被丢掉"
    # 列表的 in 是元素匹配不是子串匹配，所以要 any(子串 in 元素)
    assert any("自动搜索接口配置异常" in w for w in env.warnings), env.warnings
    assert len(worker.calls) == 1, "不该触发纠正"


def test_纠正额度是两次而不是一次():
    """原先只有 1 次纠正额度，被两个不同违规串行挤占就没有第二次机会。"""
    bad_json = "这不是 JSON"
    bad_field = _json(roadbook_markdown=123)
    worker = _Worker(responses=[bad_json, bad_field, _json()])
    env = asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert env.phase == "delivered"
    assert len(worker.calls) == 3, "首发 + 2 次纠正"


def test_纠正提示里点名了出错的字段():
    bad_field = _json(roadbook_markdown=123)
    worker = _Worker(responses=[bad_field, _json()])
    asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert len(worker.calls) >= 2
    correction = worker.calls[1]
    assert "roadbook_markdown" in correction
    assert "warnings" in correction
    assert "structured_days" in correction


def test_最后仍不合规时保底救回路书():
    """三次都不合规，但路书一直在 → 不该整条丢弃。"""
    bad = _json(assistant_message="")
    worker = _Worker(responses=[bad, bad, bad])
    env = asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert env.roadbook_markdown, "路书该被保住"
    assert any("did not fully pass validation" in w for w in env.warnings)


def test_连路书都没有时仍然抛错():
    """保底不是无限的：连路书都没有，就该老老实实失败。"""
    bad = json.dumps({"assistant_message": "x", "phase": "weird"}, ensure_ascii=False)
    worker = _Worker(responses=[bad, bad, bad])
    with pytest.raises(TravelOutputError):
        asyncio.run(run_travel_turn(worker, "帮我排成都两日"))


# --------------------------------------------------------------------------
# 联网核验不可用 → 「未核实」必须同时进 prompt 与 warnings
# --------------------------------------------------------------------------


def test_联网核验不可用时产出带未核实警告():
    worker = _Worker(responses=[_json()])
    env = asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert any("未进行联网核验" in w for w in env.warnings), env.warnings
    # prompt 里也要告诉模型「别声称已核验」
    assert "联网核验服务当前不可用" in worker.calls[0]


def test_联网核验可用时不加未核实警告(monkeypatch):
    monkeypatch.setenv("DSH_WEB_SEARCH_AVAILABLE", "true")
    worker = _Worker(responses=[_json()])
    env = asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert not any("未进行联网核验" in w for w in env.warnings), env.warnings
    assert "联网核验服务当前不可用" not in worker.calls[0]


# --------------------------------------------------------------------------
# 2026-12-23 回归：salvage 只救本轮 / JSON 提取 / 截断告警 / 熔断计数
# --------------------------------------------------------------------------

def test_salvage_never_rescues_a_stale_round():
    bad_field = _json(assistant_message="")
    worker = _Worker(responses=[bad_field, "not json at all", "still not json"])
    with pytest.raises(TravelOutputError):
        asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert len(worker.calls) == 3


def test_extract_json_object_handles_prose_with_braces_and_fences():
    from app.services.envelope import extract_json_object, normalize_warnings

    text = '说明文字 {不是 JSON} 开头\n```json\n' + _json() + '\n```\n尾巴 {还有大括号}'
    payload = extract_json_object(text)
    assert payload["phase"] == "delivered"
    assert normalize_warnings("单条告警") == ["单条告警"]
    assert normalize_warnings(None) == []


@pytest.mark.parametrize("reason", ["max-tokens", "max_tokens", "length"])
def test_truncation_finish_reasons_warn(reason):
    @dataclass
    class _R:
        final_response: str
        finish_reason: str | None = reason

        async def run(self, content: str, *, on_notification=None):
            return self

    # Reuse _Worker shape with a custom finish_reason via small wrapper.
    @dataclass
    class _W:
        responses: list
        calls: list = field(default_factory=list)
        finish_reason: str | None = reason

        async def run(self, content, *, on_notification=None):
            self.calls.append(content)
            item = self.responses.pop(0)

            class Result:
                final_response = item

            Result.finish_reason = self.finish_reason
            return Result()

    env = asyncio.run(run_travel_turn(_W(responses=[_json()]), "规划成都"))
    assert any("truncated" in w for w in env.warnings), env.warnings


def test_single_request_with_three_invalid_outputs_counts_as_one_breaker_failure():
    from app.services.breaker import get_breaker, reset_breaker

    reset_breaker()
    worker = _Worker(responses=["not json", "not json", "not json"])
    with pytest.raises(TravelOutputError):
        asyncio.run(run_travel_turn(worker, "规划成都"))
    breaker = get_breaker()
    assert breaker.state == "closed"
    assert breaker._consecutive_failures == 1


def test_non_numeric_usage_tokens_do_not_crash(monkeypatch):
    from types import SimpleNamespace

    def notif(event):
        return SimpleNamespace(method="session.event", payload={"event": event})

    def _run():
        worker = _Worker(responses=[_json()])
        original_run = worker.run

        async def run(content, *, on_notification=None):
            if on_notification is not None:
                on_notification(notif({
                    "type": "assistant/message",
                    "data": {"usage": {"inputTokens": "not-a-number", "totalTokens": 12}},
                }))
            return await original_run(content, on_notification=None)

        worker.run = run  # type: ignore[method-assign]
        env = asyncio.run(run_travel_turn(worker, "规划成都", on_notification=lambda n: None))
        return env

    env = _run()
    assert env.usage is not None
    assert env.usage["input_tokens"] == 0


# --------------------------------------------------------------------------
# 2026-12-23 回归：salvage 只救本轮 / JSON 提取 / 截断告警 / 熔断计数
# --------------------------------------------------------------------------

def test_salvage_never_rescues_a_stale_round():
    bad_field = _json(assistant_message="")
    worker = _Worker(responses=[bad_field, "not json at all", "still not json"])
    with pytest.raises(TravelOutputError):
        asyncio.run(run_travel_turn(worker, "帮我排成都两日"))
    assert len(worker.calls) == 3


def test_extract_json_object_handles_prose_with_braces_and_fences():
    from app.services.envelope import extract_json_object, normalize_warnings

    text = '说明文字 {不是 JSON} 开头\n```json\n' + _json() + '\n```\n尾巴 {还有大括号}'
    payload = extract_json_object(text)
    assert payload["phase"] == "delivered"
    assert normalize_warnings("单条告警") == ["单条告警"]
    assert normalize_warnings(None) == []


@pytest.mark.parametrize("reason", ["max-tokens", "max_tokens", "length"])
def test_truncation_finish_reasons_warn(reason):
    @dataclass
    class _R:
        final_response: str
        finish_reason: str | None = reason

        async def run(self, content: str, *, on_notification=None):
            return self

    # Reuse _Worker shape with a custom finish_reason via small wrapper.
    @dataclass
    class _W:
        responses: list
        calls: list = field(default_factory=list)
        finish_reason: str | None = reason

        async def run(self, content, *, on_notification=None):
            self.calls.append(content)
            item = self.responses.pop(0)

            class Result:
                final_response = item

            Result.finish_reason = self.finish_reason
            return Result()

    env = asyncio.run(run_travel_turn(_W(responses=[_json()]), "规划成都"))
    assert any("truncated" in w for w in env.warnings), env.warnings


def test_single_request_with_three_invalid_outputs_counts_as_one_breaker_failure():
    from app.services.breaker import get_breaker, reset_breaker

    reset_breaker()
    worker = _Worker(responses=["not json", "not json", "not json"])
    with pytest.raises(TravelOutputError):
        asyncio.run(run_travel_turn(worker, "规划成都"))
    breaker = get_breaker()
    assert breaker.state == "closed"
    assert breaker._consecutive_failures == 1


def test_non_numeric_usage_tokens_do_not_crash(monkeypatch):
    from types import SimpleNamespace

    def notif(event):
        return SimpleNamespace(method="session.event", payload={"event": event})

    def _run():
        worker = _Worker(responses=[_json()])
        original_run = worker.run

        async def run(content, *, on_notification=None):
            if on_notification is not None:
                on_notification(notif({
                    "type": "assistant/message",
                    "data": {"usage": {"inputTokens": "not-a-number", "totalTokens": 12}},
                }))
            return await original_run(content, on_notification=None)

        worker.run = run  # type: ignore[method-assign]
        env = asyncio.run(run_travel_turn(worker, "规划成都", on_notification=lambda n: None))
        return env

    env = _run()
    assert env.usage is not None
    assert env.usage["input_tokens"] == 0
