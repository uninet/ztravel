from __future__ import annotations

import asyncio
import json
import time

from .conftest import auth_headers


def travel_payload():
    return json.dumps({
        "assistant_message": "行程完成。",
        "phase": "delivered",
        "roadbook_markdown": "## 行程 Overview\n\n| Day 1 | 成都 | 宽窄巷子 |",
        "warnings": [],
    })


def _wait_for_status(client, task_id, statuses, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/v1/travel-itinerary/tasks/{task_id}", headers=auth_headers())
        assert response.status_code == 200
        payload = response.json()
        if payload["status"] in statuses:
            return payload
        time.sleep(0.1)
    raise AssertionError(f"Task did not reach {statuses} within {timeout}s: {payload}")


def test_async_submit_poll_complete(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif("session.event", sessionId="s", event={"type": "turn/start", "data": {"turn": 1}}),
        notif("session.event", sessionId="s", event={"type": "tool/call", "data": {"callId": "c1", "name": "web_search", "arguments": "{}"}}),
    ]
    response = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending"
    assert body["poll_url"] == f"/v1/travel-itinerary/tasks/{body['task_id']}"

    payload = _wait_for_status(client, body["task_id"], {"completed"})
    assert payload["result"]["message"] == "行程完成。"
    assert payload["result"]["roadbook"]["overview"][0]["day"] == "Day 1"
    assert any(p.get("kind") == "phase" for p in payload["progress"])


def test_async_task_persisted_and_recoverable(client):
    client.manager.next_response = travel_payload()
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    task_id = submit.json()["task_id"]
    _wait_for_status(client, task_id, {"completed"})

    # Simulate a restart: task manager state is rebuilt from the DB.
    from app.services.tasks import get_task_manager, reset_task_manager
    reset_task_manager()
    record = get_task_manager(client.manager.settings).get(task_id)
    assert record is not None
    assert record.status == "completed"


def test_cancel_unknown_task_is_404(client):
    response = client.post(
        "/v1/travel-itinerary/tasks/nonexistent/cancel",
        headers=auth_headers(),
    )
    assert response.status_code == 404


def test_cancel_completed_task_is_409(client):
    client.manager.next_response = travel_payload()
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    task_id = submit.json()["task_id"]
    _wait_for_status(client, task_id, {"completed"})
    response = client.post(f"/v1/travel-itinerary/tasks/{task_id}/cancel", headers=auth_headers())
    assert response.status_code == 409


def test_task_manager_cancels_running_task(settings):
    from app.services.tasks import TaskManager

    async def scenario():
        manager = TaskManager(settings)
        started = asyncio.Event()

        async def job(on_notification):
            started.set()
            await asyncio.sleep(10)
            return {}

        record = manager.submit("session-1", "msg", "both", job)
        await asyncio.wait_for(started.wait(), timeout=2)
        cancelled = manager.cancel(record.task_id)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        await asyncio.sleep(0.1)
        assert record.status == "cancelled"

    asyncio.run(scenario())


def test_concurrent_task_limit(settings):
    from app.services.tasks import TaskManager

    async def scenario():
        manager = TaskManager(settings.model_copy(update={"max_concurrent_tasks": 1}))

        async def job(on_notification):
            await asyncio.sleep(5)
            return {}

        manager.submit("s1", "m1", "both", job)
        try:
            manager.submit("s2", "m2", "both", job)
            raised = False
        except RuntimeError:
            raised = True
        assert raised is True

    asyncio.run(scenario())


def test_cancelled_task_is_not_overwritten_by_background_job(settings):
    from app.services.tasks import TaskManager

    async def scenario():
        manager = TaskManager(settings)
        started = asyncio.Event()

        async def job(on_notification):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                raise
            return {"answer": "stale result"}

        record = manager.submit("session-1", "msg", "both", job)
        await asyncio.wait_for(started.wait(), timeout=2)
        manager.cancel(record.task_id)
        await asyncio.sleep(0.2)
        fetched = manager.get(record.task_id)
        assert fetched is not None
        assert fetched.status == "cancelled"
        assert fetched.result is None

    asyncio.run(scenario())


def test_task_progress_survives_manager_restart(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif("session.event", sessionId="s", event={"type": "turn/start", "data": {"turn": 1}}),
    ]
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    task_id = submit.json()["task_id"]
    _wait_for_status(client, task_id, {"completed"})

    from app.services.tasks import get_task_manager, reset_task_manager

    reset_task_manager()
    record = get_task_manager(client.manager.settings).get(task_id)
    assert record is not None
    assert record.progress, "progress should be persisted and reloaded"


def test_usage_record_links_to_task_id(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif(
            "session.event",
            sessionId="s",
            event={
                "type": "assistant/message",
                "data": {"usage": {"inputTokens": 11, "outputTokens": 7, "totalTokens": 18}},
            },
        ),
    ]
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    task_id = submit.json()["task_id"]
    _wait_for_status(client, task_id, {"completed"})

    from app.services.db import get_db

    row = get_db(client.manager.settings).execute(
        "SELECT task_id, total_tokens FROM usage WHERE session_id = ?",
        (submit.json()["session_id"],),
    ).fetchone()
    assert row is not None
    assert row["task_id"] == task_id
    assert row["total_tokens"] == 18


def test_cancelled_task_is_not_overwritten_by_background_job(settings):
    from app.services.tasks import TaskManager

    async def scenario():
        manager = TaskManager(settings)
        started = asyncio.Event()

        async def job(on_notification):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                raise
            return {"answer": "stale result"}

        record = manager.submit("session-1", "msg", "both", job)
        await asyncio.wait_for(started.wait(), timeout=2)
        manager.cancel(record.task_id)
        await asyncio.sleep(0.2)
        fetched = manager.get(record.task_id)
        assert fetched is not None
        assert fetched.status == "cancelled"
        assert fetched.result is None

    asyncio.run(scenario())


def test_task_progress_survives_manager_restart(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif("session.event", sessionId="s", event={"type": "turn/start", "data": {"turn": 1}}),
    ]
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    task_id = submit.json()["task_id"]
    _wait_for_status(client, task_id, {"completed"})

    from app.services.tasks import get_task_manager, reset_task_manager

    reset_task_manager()
    record = get_task_manager(client.manager.settings).get(task_id)
    assert record is not None
    assert record.progress, "progress should be persisted and reloaded"


def test_usage_record_links_to_task_id(client):
    from types import SimpleNamespace

    def notif(method, **payload):
        return SimpleNamespace(method=method, payload=payload)

    client.manager.next_response = travel_payload()
    client.manager.next_notifications = [
        notif(
            "session.event",
            sessionId="s",
            event={
                "type": "assistant/message",
                "data": {"usage": {"inputTokens": 11, "outputTokens": 7, "totalTokens": 18}},
            },
        ),
    ]
    submit = client.post(
        "/v1/travel-itinerary/turns/async",
        headers=auth_headers(),
        json={"message": "帮我规划成都一日游"},
    )
    task_id = submit.json()["task_id"]
    _wait_for_status(client, task_id, {"completed"})

    from app.services.db import get_db

    row = get_db(client.manager.settings).execute(
        "SELECT task_id, total_tokens FROM usage WHERE session_id = ?",
        (submit.json()["session_id"],),
    ).fetchone()
    assert row is not None
    assert row["task_id"] == task_id
    assert row["total_tokens"] == 18
