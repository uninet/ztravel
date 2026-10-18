from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app
from app.deps import current_settings, runtime_manager
from app.services.breaker import reset_breaker
from app.services.db import reset_db
from app.services.metrics import reset as reset_metrics
from app.services.ratelimit import reset_limiter
from app.services.tasks import reset_task_manager


@dataclass
class FakeRunResult:
    final_response: str
    finish_reason: str | None = "completed"


@dataclass
class FakeWorker:
    settings: Settings
    namespace: str
    session_id: str
    responses: list[str | Exception] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    notifications: list[Any] = field(default_factory=list)

    async def run(self, content: str, *, on_notification=None):
        self.calls.append(content)
        if on_notification is not None:
            for notification in self.notifications:
                on_notification(notification)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return FakeRunResult(final_response=response)


@dataclass
class FakeManager:
    settings: Settings
    workers: dict[tuple[str, str], FakeWorker] = field(default_factory=dict)
    next_response: str | Exception = ""
    next_notifications: list[Any] = field(default_factory=list)
    closed: list[tuple[str, str]] = field(default_factory=list)

    def get_worker(self, namespace: str, session_id: str) -> FakeWorker:
        worker = self.workers.get((namespace, session_id))
        if worker is None:
            response = self.next_response
            responses = response.copy() if isinstance(response, list) else [response]
            worker = FakeWorker(
                settings=self.settings,
                namespace=namespace,
                session_id=session_id,
                responses=responses,
                notifications=list(self.next_notifications),
            )
            self.workers[(namespace, session_id)] = worker
        return worker

    async def close_session(self, namespace: str, session_id: str) -> None:
        self.closed.append((namespace, session_id))
        self.workers.pop((namespace, session_id), None)


@pytest.fixture(autouse=True)
def isolate_globals(tmp_path: Path):
    reset_metrics()
    reset_breaker()
    reset_limiter()
    reset_db()
    reset_task_manager()
    yield
    reset_metrics()
    reset_breaker()
    reset_limiter()
    reset_db()
    reset_task_manager()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        dsh_api_token="test-token",
        deepseek_api_key="test-key",
        dsh_home=tmp_path / "dsh-home",
        dsh_workspace=tmp_path / "workspace",
        travel_skill_root=tmp_path / "skills",
        travel_patch=tmp_path / "travel.patch.yml",
        max_input_chars=20,
        api_db_path=tmp_path / "api.db",
        rate_limit_enabled=False,
        _env_file=None,
    )


@pytest.fixture(autouse=True)
def settings_env(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DSH_API_TOKEN", "test-token")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DSH_HOME", str(settings.dsh_home))
    monkeypatch.setenv("DSH_WORKSPACE", str(settings.dsh_workspace))
    monkeypatch.setenv("TRAVEL_SKILL_ROOT", str(settings.travel_skill_root))
    monkeypatch.setenv("TRAVEL_PATCH", str(settings.travel_patch))
    monkeypatch.setenv("MAX_INPUT_CHARS", "20")
    monkeypatch.setenv("DSH_API_DB", str(settings.api_db_path))
    monkeypatch.setenv("DSH_LOG_FORMAT", "text")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client(settings: Settings):
    manager = FakeManager(settings=settings)
    app.dependency_overrides[current_settings] = lambda: settings
    app.dependency_overrides[runtime_manager] = lambda: manager
    with TestClient(app) as test_client:
        test_client.manager = manager  # type: ignore[attr-defined]
        yield test_client
    app.dependency_overrides.clear()


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}
