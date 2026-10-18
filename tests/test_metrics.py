from __future__ import annotations

import json

from .conftest import auth_headers


def travel_payload():
    return json.dumps({
        "assistant_message": "ok",
        "phase": "intake",
        "roadbook_markdown": None,
        "warnings": [],
    })


def test_metrics_endpoint_renders_prometheus_text(client):
    client.manager.next_response = travel_payload()
    client.post("/v1/travel-itinerary/turns", headers=auth_headers(), json={"message": "想去京都"})

    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert "# TYPE dsh_requests_total counter" in body
    assert 'dsh_requests_total{endpoint="/v1/travel-itinerary/turns",method="POST",status="200"}' in body
    assert "# TYPE dsh_request_duration_seconds histogram" in body
    assert "dsh_request_duration_seconds_count" in body


def test_metrics_tracks_tool_calls(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif("session.event", sessionId="s", event={"type": "tool/call", "data": {"callId": "c1", "name": "web_search", "arguments": "{}"}}),
    ]
    client.post("/v1/travel-itinerary/turns", headers=auth_headers(), json={"message": "想去京都"})

    body = client.get("/metrics").text
    assert 'dsh_tool_calls_total{tool="web"} 1' in body
