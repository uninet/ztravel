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


def _wait_for_task(client, task_id, headers=None):
    import time

    deadline = time.time() + 8.0
    payload = None
    while time.time() < deadline:
        response = client.get(
            f"/v1/travel-itinerary/tasks/{task_id}",
            headers=headers or auth_headers(),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in ("completed", "failed", "cancelled"):
            return payload
        time.sleep(0.05)
    raise AssertionError(f"task did not finish: {payload}")


def test_async_task_is_scoped_to_owner(client):
    session_id = str(uuid.uuid4())
    alice = {**auth_headers(), "X-Session-Owner": "alice"}
    bob = {**auth_headers(), "X-Session-Owner": "bob"}
    client.manager.next_response = travel_payload()
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=alice,
        json={"message": "想去京都", "session_id": session_id},
    )
    assert submit.status_code == 200
    task_id = submit.json()["task_id"]

    # Another owner must not read or cancel someone else's task.
    assert client.get(
        f"/v1/travel-itinerary/tasks/{task_id}", headers=bob
    ).status_code == 404
    assert client.post(
        f"/v1/travel-itinerary/tasks/{task_id}/cancel", headers=bob
    ).status_code == 404

    payload = _wait_for_task(client, task_id, headers=alice)
    assert payload["status"] == "completed"


def test_async_task_requires_owner_when_configured(client):
    client.manager.settings.session_owner_required = True
    session_id = str(uuid.uuid4())
    alice = {**auth_headers(), "X-Session-Owner": "alice"}
    client.manager.next_response = travel_payload()
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=alice,
        json={"message": "想去京都", "session_id": session_id},
    )
    assert submit.status_code == 200
    task_id = submit.json()["task_id"]

    assert client.get(
        f"/v1/travel-itinerary/tasks/{task_id}", headers=auth_headers()
    ).status_code == 403
    assert client.post(
        f"/v1/travel-itinerary/tasks/{task_id}/cancel", headers=auth_headers()
    ).status_code == 403

    payload = _wait_for_task(client, task_id, headers=alice)
    assert payload["status"] == "completed"


def test_async_task_error_does_not_leak_internal_text(client):
    client.manager.next_response = RuntimeError(
        "connect to http://10.0.0.5:8080 failed at /opt/secret/app.py"
    )
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert submit.status_code == 200
    payload = _wait_for_task(client, submit.json()["task_id"])
    assert payload["status"] == "failed"
    assert payload["error"] == "DeepSeek Harness request failed"
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "/opt/secret" not in dumped
    assert "10.0.0.5" not in dumped


def test_async_task_invalid_output_error_is_generic(client):
    client.manager.next_response = ["not json", "still not json", "never json"]
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "json"},
    )
    assert submit.status_code == 200
    payload = _wait_for_task(client, submit.json()["task_id"])
    assert payload["status"] == "failed"
    assert payload["error"] == "Travel planner returned an invalid API envelope"


def test_rate_limit_key_canonicalizes_token_spelling(client, monkeypatch):
    from app.services import ratelimit

    limited = client.manager.settings.model_copy(update={
        "rate_limit_enabled": True,
        "rate_limit_per_minute": 1,
    })
    monkeypatch.setattr(ratelimit, "get_settings", lambda: limited)
    session_id = str(uuid.uuid4())
    client.manager.next_response = travel_payload()
    first = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": session_id},
    )
    assert first.status_code == 200
    # Same credential with a different header spelling must share the bucket.
    variant = client.post(
        "/v1/travel-itinerary/turns",
        headers={"Authorization": "Bearer  test-token"},
        json={"message": "想去京都", "session_id": session_id},
    )
    assert variant.status_code == 429


def test_rate_limit_key_canonicalizes_session_id(client, monkeypatch):
    from app.services import ratelimit

    limited = client.manager.settings.model_copy(update={
        "rate_limit_enabled": True,
        "rate_limit_per_minute": 1,
    })
    monkeypatch.setattr(ratelimit, "get_settings", lambda: limited)
    session_id = str(uuid.uuid4())
    client.manager.next_response = travel_payload()
    first = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": session_id},
    )
    assert first.status_code == 200
    # Uppercase spelling of the same UUID is still the same session bucket.
    variant = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": session_id.upper()},
    )
    assert variant.status_code == 429


def test_delete_foreign_owned_session_is_404(client):
    from app.services.session_store import claim_session_owner
    from .test_session_history import write_session

    session_id = str(uuid.uuid4())
    settings = client.manager.settings
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145015425},
    ])
    claim_session_owner(settings, "travel", session_id, "alice")

    response = client.delete(
        f"/v1/sessions/travel/{session_id}",
        headers={**auth_headers(), "X-Session-Owner": "bob"},
    )
    assert response.status_code == 404
    # Alice's session is untouched.
    history = client.get(
        f"/v1/sessions/travel/{session_id}/history",
        headers={**auth_headers(), "X-Session-Owner": "alice"},
    )
    assert history.status_code == 200


def _wait_for_task(client, task_id, headers=None):
    import time

    deadline = time.time() + 8.0
    payload = None
    while time.time() < deadline:
        response = client.get(
            f"/v1/travel-itinerary/tasks/{task_id}",
            headers=headers or auth_headers(),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in ("completed", "failed", "cancelled"):
            return payload
        time.sleep(0.05)
    raise AssertionError(f"task did not finish: {payload}")


def test_async_task_is_scoped_to_owner(client):
    session_id = str(uuid.uuid4())
    alice = {**auth_headers(), "X-Session-Owner": "alice"}
    bob = {**auth_headers(), "X-Session-Owner": "bob"}
    client.manager.next_response = travel_payload()
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=alice,
        json={"message": "想去京都", "session_id": session_id},
    )
    assert submit.status_code == 200
    task_id = submit.json()["task_id"]

    # Another owner must not read or cancel someone else's task.
    assert client.get(
        f"/v1/travel-itinerary/tasks/{task_id}", headers=bob
    ).status_code == 404
    assert client.post(
        f"/v1/travel-itinerary/tasks/{task_id}/cancel", headers=bob
    ).status_code == 404

    payload = _wait_for_task(client, task_id, headers=alice)
    assert payload["status"] == "completed"


def test_async_task_requires_owner_when_configured(client):
    client.manager.settings.session_owner_required = True
    session_id = str(uuid.uuid4())
    alice = {**auth_headers(), "X-Session-Owner": "alice"}
    client.manager.next_response = travel_payload()
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=alice,
        json={"message": "想去京都", "session_id": session_id},
    )
    assert submit.status_code == 200
    task_id = submit.json()["task_id"]

    assert client.get(
        f"/v1/travel-itinerary/tasks/{task_id}", headers=auth_headers()
    ).status_code == 403
    assert client.post(
        f"/v1/travel-itinerary/tasks/{task_id}/cancel", headers=auth_headers()
    ).status_code == 403

    payload = _wait_for_task(client, task_id, headers=alice)
    assert payload["status"] == "completed"


def test_async_task_error_does_not_leak_internal_text(client):
    client.manager.next_response = RuntimeError(
        "connect to http://10.0.0.5:8080 failed at /opt/secret/app.py"
    )
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "想去京都"},
    )
    assert submit.status_code == 200
    payload = _wait_for_task(client, submit.json()["task_id"])
    assert payload["status"] == "failed"
    assert payload["error"] == "DeepSeek Harness request failed"
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "/opt/secret" not in dumped
    assert "10.0.0.5" not in dumped


def test_async_task_invalid_output_error_is_generic(client):
    client.manager.next_response = ["not json", "still not json", "never json"]
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "想去京都", "roadbook_format": "json"},
    )
    assert submit.status_code == 200
    payload = _wait_for_task(client, submit.json()["task_id"])
    assert payload["status"] == "failed"
    assert payload["error"] == "Travel planner returned an invalid API envelope"


def test_rate_limit_key_canonicalizes_token_spelling(client, monkeypatch):
    from app.services import ratelimit

    limited = client.manager.settings.model_copy(update={
        "rate_limit_enabled": True,
        "rate_limit_per_minute": 1,
    })
    monkeypatch.setattr(ratelimit, "get_settings", lambda: limited)
    session_id = str(uuid.uuid4())
    client.manager.next_response = travel_payload()
    first = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": session_id},
    )
    assert first.status_code == 200
    # Same credential with a different header spelling must share the bucket.
    variant = client.post(
        "/v1/travel-itinerary/turns",
        headers={"Authorization": "Bearer  test-token"},
        json={"message": "想去京都", "session_id": session_id},
    )
    assert variant.status_code == 429


def test_rate_limit_key_canonicalizes_session_id(client, monkeypatch):
    from app.services import ratelimit

    limited = client.manager.settings.model_copy(update={
        "rate_limit_enabled": True,
        "rate_limit_per_minute": 1,
    })
    monkeypatch.setattr(ratelimit, "get_settings", lambda: limited)
    session_id = str(uuid.uuid4())
    client.manager.next_response = travel_payload()
    first = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": session_id},
    )
    assert first.status_code == 200
    # Uppercase spelling of the same UUID is still the same session bucket.
    variant = client.post(
        "/v1/travel-itinerary/turns",
        headers=auth_headers(),
        json={"message": "想去京都", "session_id": session_id.upper()},
    )
    assert variant.status_code == 429


def test_delete_foreign_owned_session_is_404(client):
    from app.services.session_store import claim_session_owner
    from .test_session_history import write_session

    session_id = str(uuid.uuid4())
    settings = client.manager.settings
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145015425},
    ])
    claim_session_owner(settings, "travel", session_id, "alice")

    response = client.delete(
        f"/v1/sessions/travel/{session_id}",
        headers={**auth_headers(), "X-Session-Owner": "bob"},
    )
    assert response.status_code == 404
    # Alice's session is untouched.
    history = client.get(
        f"/v1/sessions/travel/{session_id}/history",
        headers={**auth_headers(), "X-Session-Owner": "alice"},
    )
    assert history.status_code == 200
