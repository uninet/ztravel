from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..config import Settings
from . import metrics
from .db import get_db


@dataclass
class TaskRecord:
    task_id: str
    session_id: str | None
    status: str
    message: str
    roadbook_format: str
    created_at: float
    updated_at: float
    result: dict[str, Any] | None = None
    error: str | None = None
    progress: list[dict[str, Any]] = field(default_factory=list)

    def public(self, include_progress: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "task_id": self.task_id,
            "status": self.status,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "result": self.result,
            "error": self.error,
        }
        if include_progress:
            payload["progress"] = self.progress
        return payload


class TaskManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._records: dict[str, TaskRecord] = {}
        self._running: dict[str, asyncio.Task] = {}

    def submit(
        self,
        session_id: str,
        message: str,
        roadbook_format: str,
        job: Callable[[Callable[[Any], None]], Awaitable[dict[str, Any]]],
    ) -> TaskRecord:
        running = sum(1 for r in self._records.values() if r.status in ("pending", "running"))
        if running >= self.settings.max_concurrent_tasks:
            raise RuntimeError("Too many concurrent tasks")
        now = time.time()
        record = TaskRecord(
            task_id=uuid.uuid4().hex,
            session_id=session_id,
            status="pending",
            message=message,
            roadbook_format=roadbook_format,
            created_at=now,
            updated_at=now,
        )
        self._records[record.task_id] = record
        self._persist(record)
        self._cleanup_expired()
        task = asyncio.get_running_loop().create_task(self._execute(record, job))
        self._running[record.task_id] = task
        task.add_done_callback(
            lambda _task, task_id=record.task_id: self._running.pop(task_id, None)
        )
        return record

    async def _execute(
        self,
        record: TaskRecord,
        job: Callable[[Callable[[Any], None]], Awaitable[dict[str, Any]]],
    ) -> None:
        record.status = "running"
        record.updated_at = time.time()
        self._persist(record)
        metrics.active_tasks.set((), self._running_count())

        from .progress import ProgressTranslator

        translator = ProgressTranslator(
            web_search_available=self.settings.web_search_available
        )

        def on_notification(notification: Any) -> None:
            from .streaming import _iter_events

            changed = False
            for event in _iter_events(translator.consume(notification)):
                if len(record.progress) < 200:
                    record.progress.append(event)
                    changed = True
            # Throttle progress persistence: at most once a second.
            now = time.time()
            if changed and now - getattr(record, "_last_progress_saved", 0.0) >= 1.0:
                record._last_progress_saved = now  # type: ignore[attr-defined]
                self._persist(record)

        try:
            result = await job(on_notification)
        except asyncio.CancelledError:
            if record.status != "cancelled":
                record.status = "cancelled"
                record.updated_at = time.time()
                self._persist(record)
                metrics.tasks_total.inc((record.status,))
            metrics.active_tasks.set((), self._running_count())
            raise
        except Exception as exc:
            if record.status == "cancelled":
                # A cancel won the race; never overwrite the terminal state.
                metrics.active_tasks.set((), self._running_count())
                return
            record.status = "failed"
            record.error = str(exc) or exc.__class__.__name__
        else:
            if record.status == "cancelled":
                # The job finished after cancel() already fixed the terminal state.
                metrics.active_tasks.set((), self._running_count())
                return
            record.status = "completed"
            record.result = result

        record.updated_at = time.time()
        self._persist(record)
        metrics.tasks_total.inc((record.status,))
        metrics.active_tasks.set((), self._running_count())

    def _running_count(self) -> int:
        return sum(1 for r in self._records.values() if r.status in ("pending", "running"))

    def get(self, task_id: str) -> TaskRecord | None:
        record = self._records.get(task_id)
        if record is not None:
            self._cleanup_expired()
            return record
        row = get_db(self.settings).execute(
            "SELECT * FROM tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        record = TaskRecord(
            task_id=row["task_id"],
            session_id=row["session_id"],
            status=row["status"],
            message=row["message"] or "",
            roadbook_format=row["roadbook_format"] or "both",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            result=_loads(row["result"]),
            error=row["error"],
            progress=_loads(row["progress"]) or [],
        )
        self._records[task_id] = record
        return record

    def cancel(self, task_id: str) -> TaskRecord | None:
        record = self._records.get(task_id)
        if record is None:
            return None
        if record.status in ("completed", "failed", "cancelled"):
            return record
        task = self._running.get(record.task_id)
        if task is not None:
            task.cancel()
        record.status = "cancelled"
        record.updated_at = time.time()
        self._persist(record)
        metrics.tasks_total.inc(("cancelled",))
        return record

    def recover_interrupted(self) -> int:
        conn = get_db(self.settings)
        rows = conn.execute(
            "SELECT task_id FROM tasks WHERE status IN ('pending','running')"
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE tasks SET status='failed', error='服务重启导致任务中断',"
                " updated_at=? WHERE task_id=?",
                (time.time(), row["task_id"]),
            )
        conn.commit()
        return len(rows)

    def _cleanup_expired(self) -> None:
        ttl = self.settings.task_ttl_seconds
        cutoff = time.time() - ttl
        expired = [
            task_id
            for task_id, record in self._records.items()
            if record.status in ("completed", "failed", "cancelled")
            and record.updated_at < cutoff
        ]
        for task_id in expired:
            self._records.pop(task_id, None)
            self._running.pop(task_id, None)
        if expired:
            conn = get_db(self.settings)
            conn.executemany(
                "DELETE FROM tasks WHERE task_id=?",
                [(task_id,) for task_id in expired],
            )
            conn.commit()

    def _persist(self, record: TaskRecord) -> None:
        conn = get_db(self.settings)
        conn.execute(
            "INSERT INTO tasks (task_id, session_id, status, message, roadbook_format,"
            " created_at, updated_at, result, error, progress)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(task_id) DO UPDATE SET status=excluded.status,"
            " updated_at=excluded.updated_at, result=excluded.result, error=excluded.error,"
            " session_id=excluded.session_id, progress=excluded.progress",
            (
                record.task_id,
                record.session_id,
                record.status,
                record.message,
                record.roadbook_format,
                record.created_at,
                record.updated_at,
                _dumps(record.result),
                record.error,
                _dumps(record.progress) if record.progress else None,
            ),
        )
        conn.commit()


def _dumps(value: Any) -> str | None:
    import json

    return json.dumps(value, ensure_ascii=False) if value is not None else None


def _loads(value: str | None) -> Any:
    import json

    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


_manager: TaskManager | None = None


def get_task_manager(settings: Settings) -> TaskManager:
    global _manager
    if _manager is None:
        _manager = TaskManager(settings)
    return _manager


def reset_task_manager() -> None:
    global _manager
    _manager = None
