from __future__ import annotations

from types import SimpleNamespace

from .conftest import auth_headers


def travel_payload():
    import json
    return json.dumps({
        "assistant_message": "ok",
        "phase": "delivered",
        "roadbook_markdown": None,
        "warnings": [],
    })


def test_usage_recorded_from_notifications(client):
    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif("session.event", sessionId="s", event={"type": "assistant/message", "data": {
            "message": {"content": [{"type": "text", "text": "hi"}]},
            "usage": {"inputTokens": 100, "outputTokens": 50, "reasoningTokens": 20, "totalTokens": 170},
        }}),
        notif("session.event", sessionId="s", event={"type": "tool/call", "data": {"callId": "c1", "name": "web_search", "arguments": "{}"}}),
        notif("session.event", sessionId="s", event={"type": "tool/call", "data": {"callId": "c2", "name": "web_fetch", "arguments": "{}"}}),
    ]

    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert response.status_code == 200

    summary = client.get("/v1/usage/summary", headers=auth_headers()).json()
    assert summary["turns"] == 1
    assert summary["input_tokens"] == 100
    assert summary["output_tokens"] == 50
    assert summary["reasoning_tokens"] == 20
    assert summary["total_tokens"] == 170
    assert summary["web_calls"] == 2


def test_usage_summary_empty(client):
    summary = client.get("/v1/usage/summary", headers=auth_headers()).json()
    assert summary["turns"] == 0
    assert summary["total_tokens"] == 0
