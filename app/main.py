from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from .config import get_settings
from .deps import require_api_token
from .routes import health, history, travel, usage
from .runtime.manager import close_runtime_manager, get_runtime_manager, init_runtime_manager
from .services import metrics
from .services.breaker import reset_breaker
from .services.db import reset_db
from .services.ratelimit import reset_limiter
from .services.tasks import get_task_manager

logger = logging.getLogger(__name__)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _configure_logging() -> None:
    settings = get_settings()
    handler = logging.StreamHandler()
    if settings.log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def _endpoint_label(request: Request) -> str:
    route = request.scope.get("route")
    if route is not None and hasattr(route, "path"):
        return route.path
    return request.url.path


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    _configure_logging()
    manager = init_runtime_manager(settings)
    reaper = asyncio.create_task(manager.idle_reaper())
    task_manager = get_task_manager(settings)
    recovered = task_manager.recover_interrupted()
    if recovered:
        logger.info("Marked %s interrupted async tasks as failed", recovered)
    logger.info("DeepSeek Harness API service started")
    try:
        yield
    finally:
        reaper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reaper
        await close_runtime_manager()
        logger.info("DeepSeek Harness API service stopped")


app = FastAPI(
    title="DeepSeek Harness API",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Session-Owner"],
)


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    start = time.monotonic()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        endpoint = _endpoint_label(request)
        duration = time.monotonic() - start
        metrics.requests_total.inc((endpoint, request.method, str(status_code)))
        metrics.request_duration.observe((endpoint,), duration)


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(
        Path(__file__).resolve().parent.parent / "web" / "index.html",
        media_type="text/html",
    )


@app.get(
    "/internal/active-sessions",
    include_in_schema=False,
    dependencies=[Depends(require_api_token)],
)
async def internal_active_sessions() -> dict[str, int]:
    manager = get_runtime_manager()
    count = manager.active_session_count
    metrics.active_sessions.set((), count)
    return {"active_sessions": count}


app.include_router(health.router)
app.include_router(travel.router)
app.include_router(history.router)
app.include_router(usage.router)
