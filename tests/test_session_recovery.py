from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.runtime.manager import SessionWorker, WorkerSpec


def make_worker(settings, session_id: str) -> SessionWorker:
    spec = WorkerSpec(
        namespace="travel",
        profile="sdk",
        patch=settings.travel_patch,
        system_prompt="test",
    )
    return SessionWorker(settings, spec, session_id)


def create_poisoned_session(settings, session_id: str):
    sessions_root = settings.dsh_home / "travel" / "sessions"
    poisoned = sessions_root / "workspace-mangled" / session_id
    poisoned.mkdir(parents=True, exist_ok=True)
    (poisoned / "session.v3.jsonl").write_text("{}", encoding="utf-8")
    return poisoned


def test_purge_persisted_session_removes_files(settings):
    session_id = str(uuid.uuid4())
    worker = make_worker(settings, session_id)
    poisoned = create_poisoned_session(settings, session_id)

    worker._purge_persisted_session()
    assert not poisoned.exists()


def test_purge_ignores_missing_session(settings):
    worker = make_worker(settings, str(uuid.uuid4()))
    worker._purge_persisted_session()  # no files, no error


def test_run_sync_recovers_from_already_exists(settings, monkeypatch):
    from deepseek_harness.errors import JsonRpcError

    session_id = str(uuid.uuid4())
    worker = make_worker(settings, session_id)
    poisoned = create_poisoned_session(settings, session_id)

    calls: list[str] = []

    class FakeHarness:
        def __init__(self) -> None:
            self.failed_once = False

        def run(self, content, session_id, on_notification=None):
            calls.append(session_id)
            if not self.failed_once:
                self.failed_once = True
                raise JsonRpcError(-32000, f'session "{session_id}" already exists')
            return SimpleNamespace(final_response="ok", finish_reason="completed")

    fake = FakeHarness()
    monkeypatch.setattr(worker, "_create_harness", lambda: fake)

    result = worker._run_sync("hello", None)
    assert result.final_response == "ok"
    assert len(calls) == 2  # first attempt failed, retry succeeded
    assert not poisoned.exists()  # poisoned state purged


def test_run_sync_raises_other_rpc_errors(settings, monkeypatch):
    from deepseek_harness.errors import JsonRpcError

    session_id = str(uuid.uuid4())
    worker = make_worker(settings, session_id)

    class FakeHarness:
        def run(self, content, session_id, on_notification=None):
            raise JsonRpcError(-32000, "some other runtime error")

    monkeypatch.setattr(worker, "_create_harness", lambda: FakeHarness())
    try:
        worker._run_sync("hello", None)
        raised = False
    except JsonRpcError as exc:
        raised = "some other runtime error" in str(exc)
    assert raised is True
