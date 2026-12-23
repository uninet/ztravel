from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import anyio.to_thread

from ..config import Settings, compose_system_prompt

if TYPE_CHECKING:
    from deepseek_harness import DeepSeekHarness, Notification, RunResult


logger = logging.getLogger(__name__)


class SessionLimitError(RuntimeError):
    """Raised when accepting a new session would exceed the configured cap."""


class RuntimeClosedError(RuntimeError):
    """Raised when a worker has been closed and must not be reused."""


@dataclass(slots=True)
class WorkerSpec:
    namespace: str
    profile: str
    patch: Path
    system_prompt: str


class SessionWorker:
    """One isolated DeepSeek Harness subprocess for one API session."""

    def __init__(self, settings: Settings, spec: WorkerSpec, session_id: str) -> None:
        self.settings = settings
        self.spec = spec
        self.session_id = session_id
        self.lock = asyncio.Lock()
        self.last_used_at = time.monotonic()
        self.created_at = time.time()
        self._interrupted = False
        self._harness: DeepSeekHarness | None = None

    def _workspace(self) -> Path:
        workspace = self.settings.dsh_workspace / self.spec.namespace / self.session_id
        workspace.mkdir(parents=True, exist_ok=True)
        return workspace.resolve()

    def _dsh_home(self) -> Path:
        home = self.settings.dsh_home / self.spec.namespace
        home.mkdir(parents=True, exist_ok=True)
        return home.resolve()

    def _create_harness(self) -> DeepSeekHarness:
        from deepseek_harness import DeepSeekHarnessConfig

        config = DeepSeekHarnessConfig(
            provider="deepseek-official",
            model=self.settings.dsh_model,
            reasoning_effort=self.settings.dsh_reasoning_effort or None,
            max_tokens=self.settings.dsh_max_tokens,
            cwd=str(self._workspace()),
            dsh_home=str(self._dsh_home()),
            profile=self.spec.profile,
            patches=(str(self.spec.patch.resolve()),),
            base_url=self.settings.deepseek_base_url,
            api_key=self.settings.deepseek_api_key or None,
            env={
                "DSH_PERMISSION_MODE": self.settings.dsh_permission_mode,
                "DSH_SYSTEM_PROMPT": self.spec.system_prompt,
                "DSH_SKILL_ROOT": str(self.settings.travel_skill_root.resolve()),
            },
            initialize_timeout_seconds=self.settings.dsh_initialize_timeout_seconds,
            request_timeout_seconds=self.settings.dsh_request_timeout_seconds,
        )
        from deepseek_harness import DeepSeekHarness

        return DeepSeekHarness(config)

    def _purge_persisted_session(self) -> None:
        """Remove on-disk state of this session left by a crashed runtime.

        When a runtime dies while a prompt is still in flight, the persisted
        session stays marked as active forever; any new runtime then rejects
        prompts for it with "session already exists". The state is unrecoverable
        (that runtime is gone), so purging is the only way to reuse the id.
        """
        sessions_root = self.settings.dsh_home / self.spec.namespace / "sessions"
        if not sessions_root.exists():
            return
        for session_dir in sessions_root.glob(f"**/{self.session_id}"):
            if session_dir.is_dir():
                logger.warning(
                    "Purging persisted session state for %s at %s",
                    self.session_id,
                    session_dir,
                )
                shutil.rmtree(session_dir, ignore_errors=True)

    def _run_sync(
        self,
        content: str,
        on_notification: Callable[[Notification], None] | None = None,
    ) -> RunResult:
        if self._interrupted:
            # A previous run was cancelled while the sync Harness call may still
            # have been in flight; the old runtime can no longer be trusted for
            # this session. Drop it so the next request starts a fresh runtime
            # instead of colliding with "session already exists".
            logger.warning("Dropping interrupted harness for session %s", self.session_id)
            self._harness = None
            self._interrupted = False

        from deepseek_harness.errors import JsonRpcError

        last_error: Exception | None = None
        for attempt in range(2):
            if self._harness is None:
                self._harness = self._create_harness()
            try:
                return self._harness.run(
                    content,
                    session_id=self.session_id,
                    on_notification=on_notification,
                )
            except JsonRpcError as exc:
                # A fresh runtime that loads a persisted session whose prompt
                # never completed rejects it with "session already exists".
                # Purge the poisoned on-disk state and retry once.
                if "already exists" in str(exc).lower() and attempt == 0:
                    self._purge_persisted_session()
                    self._harness = None
                    last_error = exc
                    continue
                raise
        assert last_error is not None
        raise last_error

    async def run(
        self,
        content: str,
        *,
        on_notification: Callable[[Notification], None] | None = None,
    ) -> RunResult:
        """Run one turn while serializing access to the underlying Harness session."""

        if self.lock.locked():
            raise RuntimeClosedError("Session worker is already running")
        async with self.lock:
            self.last_used_at = time.monotonic()
            try:
                return await anyio.to_thread.run_sync(
                    self._run_sync,
                    content,
                    on_notification,
                )
            except asyncio.CancelledError:
                self._interrupted = True
                self.last_used_at = time.monotonic()
                raise
            except BaseException:
                self.last_used_at = time.monotonic()
                raise

    @property
    def is_busy(self) -> bool:
        return self.lock.locked()

    @property
    def idle_seconds(self) -> float:
        return time.monotonic() - self.last_used_at

    async def close(self) -> None:
        harness = self._harness
        self._harness = None
        if harness is None:
            return
        await anyio.to_thread.run_sync(harness.close)


class RuntimeManager:
    """Create, reuse, and clean up isolated Harness sessions."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._workers: dict[tuple[str, str], SessionWorker] = {}
        self._closed = False

    @property
    def active_session_count(self) -> int:
        return len(self._workers)

    def _ensure_dirs(self, namespace: str) -> None:
        (self.settings.dsh_home / namespace).mkdir(parents=True, exist_ok=True)
        (self.settings.dsh_workspace / namespace).mkdir(parents=True, exist_ok=True)

    def _spec(self, namespace: str) -> WorkerSpec:
        if namespace != "travel":
            raise ValueError(f"Unsupported runtime namespace: {namespace}")
        return WorkerSpec(
            namespace=namespace,
            profile="sdk",
            patch=self.settings.travel_patch,
            system_prompt=compose_system_prompt(self.settings),
        )

    def get_worker(self, namespace: str, session_id: str) -> SessionWorker:
        if self._closed:
            raise RuntimeClosedError("Runtime manager is closed")
        key = (namespace, session_id)
        worker = self._workers.get(key)
        if worker is not None:
            return worker

        self._ensure_dirs(namespace)
        if len(self._workers) >= self.settings.dsh_max_active_sessions:
            raise SessionLimitError(
                "Active session limit reached",
            )

        worker = SessionWorker(self.settings, self._spec(namespace), session_id)
        self._workers[key] = worker
        return worker

    async def close_session(self, namespace: str, session_id: str) -> None:
        worker = self._workers.pop((namespace, session_id), None)
        if worker is not None:
            await worker.close()

    async def close_idle_sessions(self) -> int:
        if self._closed:
            return 0
        ttl = self.settings.dsh_session_idle_ttl_seconds
        expired = [
            key
            for key, worker in self._workers.items()
            if not worker.is_busy and worker.idle_seconds >= ttl
        ]
        for key in expired:
            await self.close_session(*key)
        return len(expired)

    async def idle_reaper(self, interval_seconds: float = 30.0) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(interval_seconds)
                await self.close_idle_sessions()
        except asyncio.CancelledError:
            raise

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        workers = list(self._workers.values())
        self._workers.clear()
        for worker in workers:
            with contextlib.suppress(Exception):
                await worker.close()


_manager: RuntimeManager | None = None


def init_runtime_manager(settings: Settings) -> RuntimeManager:
    global _manager
    _manager = RuntimeManager(settings)
    return _manager


def get_runtime_manager() -> RuntimeManager:
    if _manager is None:
        raise RuntimeError("Runtime manager is not initialized")
    return _manager


async def close_runtime_manager() -> None:
    global _manager
    if _manager is not None:
        await _manager.close()
        _manager = None
