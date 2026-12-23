from __future__ import annotations

import json
from types import SimpleNamespace

from app.services.progress import ProgressTranslator


def notif(method: str, **payload):
    return SimpleNamespace(method=method, payload=payload)


def sev(event_type: str, data=None):
    return notif(
        "session.event",
        sessionId="test-session",
        event={"type": event_type, "seq": 1, "time": 0, "data": data or {}},
    )


def tool_call(name: str, arguments: str):
    return sev(
        "tool/call",
        {"turn": 1, "step": 1, "callId": "call-1", "name": name, "arguments": arguments},
    )


def assistant_message(content_blocks, data_extra=None):
    data = {"turn": 1, "step": 1, "message": {"content": content_blocks}}
    if data_extra:
        data.update(data_extra)
    return sev("assistant/message", data)


def test_turn_start_emits_intake_phase():
    translator = ProgressTranslator()
    event = translator.consume(sev("turn/start", {"turn": 1}))
    assert event is not None
    assert event["kind"] == "phase"
    assert event["phase"] == "intake"
    assert "理解" in event["label"]
    assert event["step_no"] == 0


def test_web_search_emits_researching_step_with_queries():
    translator = ProgressTranslator(web_search_available=True)
    translator.consume(sev("turn/start", {"turn": 1}))
    event = translator.consume(tool_call(
        "web_search",
        json.dumps({"queries": ["成都博物馆 开放时间", "成都川菜博物馆 门票"]}, ensure_ascii=False),
    ))
    assert event is not None
    assert event["kind"] == "step"
    assert event["phase"] == "researching"
    assert event["tool"] == "web_search"
    assert "搜索" in event["label"]
    assert "成都博物馆 开放时间" in event["detail"]
    assert "成都川菜博物馆 门票" in event["detail"]
    assert event["step_no"] == 1
    assert event["elapsed_ms"] >= 0


def test_web_fetch_emits_verifying_step_with_host_only():
    translator = ProgressTranslator(web_search_available=True)
    translator.consume(sev("turn/start", {"turn": 1}))
    event = translator.consume(tool_call(
        "web_fetch",
        json.dumps({"url": "https://www.panda.org.cn/cn/service/?token=secret#x"}),
    ))
    assert event is not None
    assert event["kind"] == "step"
    assert event["phase"] == "verifying"
    assert event["tool"] == "web_fetch"
    assert "核验" in event["label"]
    assert event["detail"] == "www.panda.org.cn"
    assert "token=secret" not in event["detail"]


def test_skill_read_glob_hide_internal_paths():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    event = translator.consume(tool_call(
        "read",
        json.dumps({"file_path": "/app/skills/travel-itinerary-planner/playbooks/x.md"}),
    ))
    assert event is not None
    assert event["kind"] == "step"
    assert "查阅" in event["label"]
    assert "detail" not in event  # internal paths must not leak


def test_noisy_events_are_ignored():
    translator = ProgressTranslator()
    noisy = [
        sev("agent/inbox/spliced", {"target": "next-turn"}),
        sev("system/message", {"message": {"role": "system", "content": [{"text": "SECRET_SYSTEM_PROMPT"}]}}),
        sev("user/message", {"content": [{"text": "hello"}]}),
        sev("request/header", {"header": {"tools": []}}),
        sev("request/context", {"provider": "deepseek-official"}),
        sev("session/title", {"title": "hi"}),
        sev("step/start", {"turn": 1, "step": 1}),
        sev("step/end", {"turn": 1, "step": 1}),
        sev("web/deepseek-search-llm-request", {"endpoint": "https://api.deepseek.com/anthropic/v1/messages"}),
        notif("session.status", sessionId="s", status="running"),
    ]
    for item in noisy:
        assert translator.consume(item) is None


def test_tool_result_content_is_never_forwarded():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    result = sev(
        "tool/result",
        {
            "message": {
                "content": [{
                    "type": "tool-result",
                    "content": [{"type": "text", "text": "External web content follows... SECRET_PAGE_BODY"}],
                }],
            },
        },
    )
    assert translator.consume(result) is None


def test_invalid_arguments_fall_back_without_crashing():
    translator = ProgressTranslator(web_search_available=True)
    translator.consume(sev("turn/start", {"turn": 1}))
    event = translator.consume(tool_call("web_search", "not valid json {{"))
    assert event is not None
    assert event["kind"] == "step"
    assert event["tool"] == "web_search"
    assert "detail" not in event
    assert "搜索" in event["label"]


def test_unknown_tool_uses_generic_label():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    event = translator.consume(tool_call("some_internal_tool", "{}"))
    assert event is not None
    assert event["kind"] == "step"
    assert "处理" in event["label"]


def test_writing_phase_after_research():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    translator.consume(tool_call("web_search", json.dumps({"queries": ["成都 攻略"]})))
    event = translator.consume(assistant_message([{"type": "reasoning", "text": "let me plan..."}]))
    assert event is not None
    assert event["kind"] == "phase"
    assert event["phase"] == "writing"
    assert "编排" in event["label"]


def test_no_writing_phase_before_any_research():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    event = translator.consume(assistant_message([{"type": "reasoning", "text": "ok"}]))
    assert event is None


def test_assistant_message_with_tool_call_does_not_switch_to_writing():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    translator.consume(tool_call("web_search", json.dumps({"queries": ["成都 攻略"]})))
    event = translator.consume(assistant_message([
        {"type": "reasoning", "text": "plan"},
        {"type": "tool-call", "name": "web_fetch", "arguments": "{}"},
    ]))
    assert event is None


def test_turn_end_without_tools_emits_synthetic_step_then_done():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    events = translator.consume(sev("turn/end", {"turn": 1, "reason": {"kind": "completed"}}))
    assert isinstance(events, list) and len(events) == 2
    assert events[0]["kind"] == "step"
    assert "调整" in events[0]["label"]
    assert events[0]["phase"] == "writing"
    assert events[1]["kind"] == "done"
    assert "完成" in events[1]["label"]


def test_turn_end_with_tools_emits_only_done():
    translator = ProgressTranslator()
    translator.consume(sev("turn/start", {"turn": 1}))
    translator.consume(tool_call("web_search", json.dumps({"queries": ["成都"]})))
    events = translator.consume(sev("turn/end", {"turn": 1, "reason": {"kind": "completed"}}))
    assert isinstance(events, list) and len(events) == 1
    assert events[0]["kind"] == "done"


def test_step_no_increments_across_calls():
    translator = ProgressTranslator(web_search_available=True)
    translator.consume(sev("turn/start", {"turn": 1}))
    first = translator.consume(tool_call("web_search", json.dumps({"queries": ["a"]})))
    second = translator.consume(tool_call("web_fetch", json.dumps({"url": "https://x.com/"})))
    assert first["step_no"] == 1
    assert second["step_no"] == 2
    assert second["phase"] == "verifying"


def test_web_fetch_without_verification_never_says_verified():
    translator = ProgressTranslator(web_search_available=False)
    translator.consume(sev("turn/start", {"turn": 1}))
    translator.consume(tool_call("web_search", json.dumps({"queries": ["成都 攻略"]})))
    event = translator.consume(tool_call("web_fetch", json.dumps({"url": "https://example.com/a"})))
    assert event is not None
    assert event["phase"] != "verifying"
    assert "核验" not in event["label"].replace("未核验", "")
    assert "未核验" in event["label"]
    assert event["detail"] == "example.com"


def test_web_fetch_without_verification_never_says_verified():
    translator = ProgressTranslator(web_search_available=False)
    translator.consume(sev("turn/start", {"turn": 1}))
    translator.consume(tool_call("web_search", json.dumps({"queries": ["成都 攻略"]})))
    event = translator.consume(tool_call("web_fetch", json.dumps({"url": "https://example.com/a"})))
    assert event is not None
    assert event["phase"] != "verifying"
    assert "核验" not in event["label"].replace("未核验", "")
    assert "未核验" in event["label"]
    assert event["detail"] == "example.com"
