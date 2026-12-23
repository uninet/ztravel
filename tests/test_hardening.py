from __future__ import annotations

import asyncio
import json
import uuid

from .conftest import auth_headers


def travel_payload():
    return json.dumps({
        "assistant_message": "ok",
        "phase": "intake",
        "roadbook_markdown": None,
        "warnings": [],
    })


def test_internal_active_sessions_requires_token(client):
    assert client.get("/internal/active-sessions").status_code == 401
    assert client.get("/internal/active-sessions", headers=auth_headers()).status_code == 200


def test_metrics_escape_labels_and_emit_inf_bucket(client):
    from app.services import metrics

    metrics.request_duration.observe(('bad"path\\x',), 0.01)
    body = metrics.registry.render()
    assert 'endpoint="bad\\"path\\\\x"' in body
    assert 'dsh_request_duration_seconds_bucket{endpoint="bad\\"path\\\\x",le="+Inf"} 1' in body


def test_rate_limiter_memory_is_bounded():
    from app.services import ratelimit

    class _S:
        rate_limit_enabled = True
        rate_limit_per_minute = 5
        rate_limit_max_keys = 2

    original = ratelimit.get_settings
    ratelimit.get_settings = lambda: _S()
    try:
        limiter = ratelimit.SlidingWindowLimiter()
        for i in range(50):
            limiter.allow(f"key-{i}")
        assert len(limiter._hits) <= 2
    finally:
        ratelimit.get_settings = original


def test_rate_limit_key_is_independent_of_client_address(client, monkeypatch):
    # Two different sessions from the same socket are bucket separately.
    from app.services import ratelimit

    settings = client.manager.settings.model_copy(update={
        "rate_limit_enabled": True,
        "rate_limit_per_minute": 1,
    })
    monkeypatch.setattr(ratelimit, "get_settings", lambda: settings)
    client.manager.next_response = travel_payload()
    first = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": str(uuid.uuid4())},
    )
    second = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": str(uuid.uuid4())},
    )
    assert first.status_code == 200
    assert second.status_code == 200


def test_stream_error_does_not_leak_internal_exception():
    from app.services.streaming import event_stream

    async def run_coro(on_notification):
        raise RuntimeError("internal path /opt/secret/endpoint exploded")

    async def scenario():
        response = event_stream(run_coro, lambda r: r)
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk)
        return "".join(chunks)

    body = asyncio.run(scenario())
    assert "STREAM_FAILED" in body
    assert "/opt/secret" not in body
    assert "exploded" not in body


def test_system_prompt_research_protocol_follows_web_search_switch():
    from app.config import Settings, compose_system_prompt

    off = Settings(_env_file=None, dsh_api_token="x", DSH_WEB_SEARCH_AVAILABLE=False)
    prompt_off = compose_system_prompt(off)
    assert "do NOT call web_search" in prompt_off
    assert "Research protocol" not in prompt_off

    on = Settings(_env_file=None, dsh_api_token="x", DSH_WEB_SEARCH_AVAILABLE=True)
    prompt_on = compose_system_prompt(on)
    assert "Research protocol" in prompt_on
    assert "do NOT call web_search" not in prompt_on


def test_owner_claim_conflict_returns_403(client):
    session_id = str(uuid.uuid4())
    client.manager.next_response = travel_payload()
    first = client.post(
        "/v1/travel-itinerary/turns",
        headers={**auth_headers(), "X-Session-Owner": "alice"},
        json={"message": "想去京都", "session_id": session_id},
    )
    assert first.status_code == 200
    client.manager.next_response = travel_payload()
    second = client.post(
        "/v1/travel-itinerary/turns",
        headers={**auth_headers(), "X-Session-Owner": "bob"},
        json={"message": "想去京都", "session_id": session_id},
    )
    assert second.status_code == 403


def test_history_requires_owner_when_configured(client):
    from app.services.session_store import claim_session_owner

    client.manager.settings.session_owner_required = True
    response = client.get("/v1/sessions?namespace=travel", headers=auth_headers())
    assert response.status_code == 403
    with_owner = client.get(
        "/v1/sessions?namespace=travel",
        headers={**auth_headers(), "X-Session-Owner": "alice"},
    )
    assert with_owner.status_code == 200
