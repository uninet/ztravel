from __future__ import annotations

import json

from .conftest import auth_headers


def travel_payload(**overrides):
    payload = {
        "assistant_message": "Here are two options.",
        "phase": "interest_discovery",
        "roadbook_markdown": None,
        "warnings": [],
    }
    payload.update(overrides)
    return payload


def test_travel_empty_message_is_unprocessable(client):
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": ""},
    )
    assert response.status_code == 422


def test_travel_too_long_message_is_too_large(client):
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "x" * 21},
    )
    assert response.status_code == 413


def test_travel_parses_json_envelope(client):
    client.manager.next_response = json.dumps(travel_payload())
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["message"] == "Here are two options."
    assert payload["phase"] == "interest_discovery"
    assert "roadbook" not in payload
    assert "roadbook_markdown" not in payload
    assert payload["roadbook_format"] == "both"
    # 当前部署的联网核验是关闭的（DSH_WEB_SEARCH_AVAILABLE 默认 false），
    # 所以每次产出都必须带一条「未做联网核验」的警告。
    # 这条以前不存在 —— 于是「已核验」这类结论会随分享链接公开出去。
    assert any("未进行联网核验" in w for w in payload["warnings"]), payload["warnings"]


def test_travel_invalid_json_is_retried_once(client):
    client.manager.next_response = [
        "not json",
        json.dumps(travel_payload()),
    ]
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert response.status_code == 200
    worker = next(iter(client.manager.workers.values()))
    assert len(worker.calls) == 2


def test_travel_invalid_json_three_times_is_502(client):
    client.manager.next_response = ["not json", "still not json", "never json"]
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert response.status_code == 502
    # The session worker is closed after the third invalid output is discarded.
    assert len(client.manager.closed) == 1


def test_travel_both_format_returns_roadbook_and_markdown(client):
    client.manager.next_response = json.dumps(travel_payload(
        roadbook_markdown="## 行程 Overview\n\n| Day 1 | 京都 | 伏见稻荷 |",
    ))
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "both"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["roadbook_format"] == "both"
    assert payload["roadbook"]["overview"][0]["day"] == "Day 1"
    assert payload["roadbook_markdown"].startswith("## 行程 Overview")


def test_travel_json_only_output_excludes_markdown(client):
    client.manager.next_response = json.dumps(travel_payload(
        roadbook_markdown="## 行程 Overview\n\n| Day 1 | 京都 | 伏见稻荷 |",
    ))
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "json"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["roadbook_format"] == "json"
    assert payload["roadbook"]["overview"][0]["region"] == "京都"
    assert "roadbook_markdown" not in payload


def test_travel_markdown_only_output_excludes_roadbook(client):
    client.manager.next_response = json.dumps(travel_payload(
        roadbook_markdown="## 行程 Overview\n\n| Day 1 | 京都 | 伏见稻荷 |",
    ))
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "markdown"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["roadbook_format"] == "markdown"
    assert payload["roadbook_markdown"].startswith("## 行程 Overview")
    assert "roadbook" not in payload


def test_travel_unparseable_markdown_omits_roadbook_but_keeps_markdown(client):
    client.manager.next_response = json.dumps(travel_payload(
        roadbook_markdown="随便一段没有路书结构的文字",
    ))
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "both"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert "roadbook" not in payload
    assert payload["roadbook_markdown"] == "随便一段没有路书结构的文字"


def test_travel_invalid_roadbook_format_is_unprocessable(client):
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "text"},
    )
    assert response.status_code == 422


def test_chat_endpoint_is_not_available(client):
    response = client.post(
        "/v1/chat/turns",
        headers=auth_headers(),
        json={"content": "hello"},
    )
    assert response.status_code == 404


def parse_sse(text: str):
    """Parse an SSE body into a list of (event_name, data_dict)."""
    events = []
    current_event = "message"
    current_lines = []
    for raw_line in text.splitlines():
        if not raw_line.strip():
            if current_lines:
                data_text = "".join(line[5:].strip() for line in current_lines if line.startswith("data:"))
                try:
                    data = json.loads(data_text) if data_text else None
                except json.JSONDecodeError:
                    data = None
                events.append((current_event, data))
            current_event = "message"
            current_lines = []
            continue
        if raw_line.startswith("event:"):
            current_event = raw_line[6:].strip()
        elif raw_line.startswith("data:"):
            current_lines.append(raw_line)
    if current_lines:
        data_text = "".join(line[5:].strip() for line in current_lines if line.startswith("data:"))
        try:
            data = json.loads(data_text) if data_text else None
        except json.JSONDecodeError:
            data = None
        events.append((current_event, data))
    return events


def test_travel_stream_emits_translated_progress_then_result(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    def sev(event_type, data):
        return notif("session.event", sessionId="s", event={"type": event_type, "data": data})

    client.manager.next_response = json.dumps(travel_payload(
        assistant_message="已生成成都行程。",
        phase="delivered",
        roadbook_markdown="## 行程 Overview",
    ))
    client.manager.next_notifications = [
        sev("turn/start", {"turn": 1}),
        sev("tool/call", {"turn": 1, "step": 1, "callId": "c1", "name": "skill", "arguments": '{"name":"travel-itinerary-planner"}'}),
        sev("tool/call", {"turn": 1, "step": 2, "callId": "c2", "name": "web_search", "arguments": '{"queries":["成都博物馆 开放时间"]}'}),
        sev("tool/call", {"turn": 1, "step": 3, "callId": "c3", "name": "web_fetch", "arguments": '{"url":"https://www.panda.org.cn/cn/service/"}'}),
        sev("assistant/message", {"turn": 1, "step": 4, "message": {"content": [{"type": "reasoning", "text": "plan"}]}}),
        sev("turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
    ]

    with client.stream("POST", "/v1/travel-itinerary/turns/stream", headers=auth_headers(),
                       json={"message": "帮我规划成都", "roadbook_format": "both"}) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())

    events = parse_sse(body)
    progress = [data for name, data in events if name == "progress"]
    results = [data for name, data in events if name == "result"]

    assert len(progress) == 6
    kinds = [p["kind"] for p in progress]
    assert kinds[0] == "phase" and progress[0]["phase"] == "intake"
    assert kinds[1] == "step" and progress[1]["tool"] == "skill"
    assert kinds[2] == "step" and progress[2]["tool"] == "web_search" and progress[2]["phase"] == "researching"
    # Default deployment has web verification disabled, so the fetch step must
    # not claim to be verifying anything.
    assert kinds[3] == "step" and progress[3]["tool"] == "web_fetch"
    assert progress[3]["phase"] != "verifying"
    assert "未核验" in progress[3]["label"]
    assert kinds[4] == "phase" and progress[4]["phase"] == "writing"
    assert kinds[5] == "done"

    # No raw DSH fields or sensitive content should leak through progress.
    for payload in progress:
        assert "sessionId" not in payload
        assert "event" not in payload
        assert "SECRET" not in json.dumps(payload, ensure_ascii=False)

    assert len(results) == 1
    assert results[0]["phase"] == "delivered"
    assert results[0]["roadbook_markdown"] == "## 行程 Overview"


def test_travel_primary_message_includes_current_date(client):
    from datetime import datetime

    client.manager.next_response = json.dumps(travel_payload())
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去成都"},
    )
    assert response.status_code == 200
    worker = next(iter(client.manager.workers.values()))
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    sent = worker.calls[0]
    assert today in sent
    assert "不要使用过时的历史年份" in sent
    assert "想去成都" in sent


def test_travel_blank_message_is_unprocessable(client):
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "   "},
    )
    assert response.status_code == 422


def test_travel_delivered_json_without_parseable_roadbook_is_502(client):
    client.manager.next_response = json.dumps(travel_payload(
        phase="delivered",
        roadbook_markdown="随便一段没有路书结构的文字",
    ))
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "json"},
    )
    assert response.status_code == 502


def test_travel_delivered_json_with_structured_days_is_200_even_if_markdown_unparseable(client):
    client.manager.next_response = json.dumps(travel_payload(
        phase="delivered",
        roadbook_markdown="随便一段没有路书结构的文字",
        structured_days=[{"day": 1, "title": "京都", "items": [
            {"time": "09:00", "type": "sight", "title": "清水寺", "durationMin": 90, "note": ""},
        ]}],
    ))
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "json"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["structured_days"][0]["items"][0]["title"] == "清水寺"
    assert not any("structured_days was missing" in w for w in payload["warnings"])


def test_correction_prompt_carries_original_request_and_regenerates_when_no_json(client):
    client.manager.next_response = [
        "not json at all",
        json.dumps(travel_payload()),
    ]
    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "成都三天两晚亲子游"},
    )
    assert response.status_code == 200
    worker = next(iter(client.manager.workers.values()))
    correction = worker.calls[1]
    assert "成都三天两晚亲子游" in correction
    assert "regenerate the complete JSON object" in correction
