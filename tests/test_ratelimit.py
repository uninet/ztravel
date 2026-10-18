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


def test_rate_limit_blocks_excess_requests(client, monkeypatch):
    from app.services import ratelimit

    settings = client.manager.settings
    limited = settings.model_copy(update={
        "rate_limit_enabled": True,
        "rate_limit_per_minute": 2,
    })
    monkeypatch.setattr(ratelimit, "get_settings", lambda: limited)

    client.manager.next_response = travel_payload()
    for _ in range(2):
        response = client.post(
            "/v1/travel-itinerary/turns",
            headers=auth_headers(),
            json={"message": "想去京都"},
        )
        assert response.status_code == 200

    response = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert response.status_code == 429
    assert response.headers.get("retry-after") == "60"


def test_rate_limit_disabled_by_default(client):
    client.manager.next_response = travel_payload()
    for _ in range(5):
        response = client.post(
            "/v1/travel-itinerary/turns",
            headers=auth_headers(),
            json={"message": "想去京都"},
        )
        assert response.status_code == 200
