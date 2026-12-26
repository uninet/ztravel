from __future__ import annotations

import asyncio
import hashlib
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..config import Settings
from ..deps import (
    current_settings,
    normalized_session_id,
    require_api_token,
    runtime_manager,
    session_owner,
)
from ..runtime.manager import RuntimeManager, SessionLimitError
from ..schemas.travel import TravelTurnRequest, TravelTurnResponse
from ..services import guardrails, metrics
from ..services.breaker import CircuitOpenError
from ..services.ratelimit import get_limiter
from ..services.session_store import claim_session_owner, session_owner_of
from ..services.tasks import TaskRecord, get_task_manager
from ..services.travel_agent import TravelOutputError, phase_literal, run_travel_turn
from ..services.usage import record_turn_usage

router = APIRouter(dependencies=[Depends(require_api_token)])


def _rate_limit(request: Request, session_id: str | None = None) -> None:
    """Rate limit per calling token, not per socket address.

    Behind a reverse proxy (and especially inside Docker with port mapping) the
    client address is the gateway for every caller, so IP-keyed limits collapse
    to one global bucket. Keying on a digest of the bearer token keeps
    multi-token deployments independent; a session id (when supplied) further
    splits one token's traffic so a single chatty session cannot starve the rest.
    """
    limiter = get_limiter()
    authorization = request.headers.get("authorization", "")
    # Hash the canonical credential (same normalization require_api_token uses)
    # so header spelling variants of the same token share one bucket.
    token = authorization.removeprefix("Bearer ").strip()
    if token:
        token_key = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    else:
        token_key = "anonymous"
    host = request.client.host if request.client else "unknown"
    scope = "-"
    if session_id:
        try:
            # Canonical UUID so uppercase/braced spellings of one session
            # cannot mint fresh buckets.
            scope = str(uuid.UUID(session_id))
        except (ValueError, AttributeError, TypeError):
            scope = session_id[:64]
    key = f"{token_key}:{host}:{scope}"
    if not limiter.allow(key):
        metrics.rate_limited_total.inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="请求过于频繁，请稍后重试",
            headers={"Retry-After": "60"},
        )


def _ensure_owner_header(settings: Settings, owner: str | None) -> None:
    if settings.session_owner_required and owner is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Session-Owner is required",
        )


def _authorize_task(settings: Settings, record: TaskRecord, owner: str | None) -> None:
    """Enforce task ownership the same way history endpoints do.

    A task inherits the owner bound to its session on first use; in a
    multi-tenant deployment (DSH_SESSION_OWNER_REQUIRED=true) the header is
    mandatory and a different owner sees the task as not found.
    """
    _ensure_owner_header(settings, owner)
    if owner is None:
        return
    bound = (
        session_owner_of(settings, "travel", record.session_id)
        if record.session_id
        else None
    )
    if bound != owner:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Task not found",
        )


def _claim_session(manager: RuntimeManager, session_id: str, owner: str | None) -> None:
    try:
        claim_session_owner(manager.settings, "travel", session_id, owner)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


def _guard_message(request: TravelTurnRequest) -> None:
    reason = guardrails.check_input(request.message)
    if reason is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=reason,
        )


def _check_length(request: TravelTurnRequest, manager: RuntimeManager) -> None:
    if len(request.message) > manager.settings.max_input_chars:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="message exceeds MAX_INPUT_CHARS",
        )


def _roadbook_response(
    session_id: str,
    request: TravelTurnRequest,
    envelope,
) -> TravelTurnResponse:
    roadbook = envelope.roadbook
    roadbook_markdown = envelope.roadbook_markdown
    if request.roadbook_format == "json":
        roadbook_markdown = None
        if (
            envelope.phase == "delivered"
            and roadbook is None
            and not getattr(envelope, "structured_days", None)
        ):
            # A 200 with neither representation would be indistinguishable
            # from "nothing to deliver"; a delivered turn must carry usable
            # structured data when JSON was requested.
            raise TravelOutputError(
                "structured roadbook is unavailable for roadbook_format=json"
            )
    elif request.roadbook_format == "markdown":
        roadbook = None

    return TravelTurnResponse(
        session_id=session_id,
        message=envelope.assistant_message,
        phase=phase_literal(envelope.phase),
        roadbook_format=request.roadbook_format,
        roadbook=roadbook,
        roadbook_markdown=roadbook_markdown,
        structured_days=getattr(envelope, "structured_days", None),
        warnings=envelope.warnings,
    )


async def _execute_turn(
    manager: RuntimeManager,
    session_id: str,
    request: TravelTurnRequest,
    on_notification=None,
    *,
    task_id: str | None = None,
) -> TravelTurnResponse:
    worker = manager.get_worker("travel", session_id)
    try:
        envelope = await run_travel_turn(worker, request.message, on_notification=on_notification)
    except asyncio.CancelledError:
        # The caller cancelled the turn: release the worker only after the run
        # has actually unwound, never while it is still executing.
        await manager.close_session("travel", session_id)
        raise
    except CircuitOpenError:
        raise
    except SessionLimitError:
        raise
    except TravelOutputError:
        await manager.close_session("travel", session_id)
        raise
    except TimeoutError:
        await manager.close_session("travel", session_id)
        raise
    except Exception:
        await manager.close_session("travel", session_id)
        raise
    record_turn_usage(manager.settings, session_id, task_id, envelope.usage)
    return _roadbook_response(session_id, request, envelope)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SessionLimitError):
        return HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
    if isinstance(exc, CircuitOpenError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if isinstance(exc, TravelOutputError):
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Travel planner returned an invalid API envelope",
        )
    if isinstance(exc, TimeoutError):
        return HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="DeepSeek Harness request timed out",
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="DeepSeek Harness request failed",
    )


@router.post(
    "/v1/travel-itinerary/turns",
    response_model=TravelTurnResponse,
    response_model_exclude_none=True,
)
async def create_travel_turn(
    request: TravelTurnRequest,
    http_request: Request,
    manager: RuntimeManager = Depends(runtime_manager),
    owner: str | None = Depends(session_owner),
) -> TravelTurnResponse:
    _rate_limit(http_request, request.session_id)
    _check_length(request, manager)
    _guard_message(request)
    session_id = normalized_session_id(request.session_id)
    _claim_session(manager, session_id, owner)
    try:
        return await _execute_turn(manager, session_id, request)
    except (SessionLimitError, CircuitOpenError, TravelOutputError, TimeoutError) as exc:
        raise _http_error(exc) from exc
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/v1/travel-itinerary/turns/stream")
async def stream_travel_turn(
    request: TravelTurnRequest,
    http_request: Request,
    manager: RuntimeManager = Depends(runtime_manager),
    owner: str | None = Depends(session_owner),
):
    _rate_limit(http_request, request.session_id)
    _check_length(request, manager)
    _guard_message(request)
    session_id = normalized_session_id(request.session_id)
    _claim_session(manager, session_id, owner)
    get_task_manager(manager.settings)  # ensure initialized

    from ..services.streaming import event_stream

    async def run_coro(on_notification):
        return await _execute_turn(manager, session_id, request, on_notification)

    return event_stream(
        run_coro,
        lambda response: response.model_dump(exclude_none=True),
        on_interrupt=lambda: manager.close_session("travel", session_id),
        web_search_available=manager.settings.web_search_available,
    )


@router.post("/v1/travel-itinerary/turns/async")
async def create_async_travel_turn(
    request: TravelTurnRequest,
    http_request: Request,
    manager: RuntimeManager = Depends(runtime_manager),
    owner: str | None = Depends(session_owner),
):
    _rate_limit(http_request, request.session_id)
    _check_length(request, manager)
    _guard_message(request)
    session_id = normalized_session_id(request.session_id)
    _claim_session(manager, session_id, owner)
    task_manager = get_task_manager(manager.settings)
    holder: dict[str, str | None] = {"task_id": None}

    async def job(on_notification) -> dict[str, object]:
        try:
            response = await _execute_turn(
                manager,
                session_id,
                request,
                on_notification,
                task_id=holder["task_id"],
            )
        except Exception as exc:
            # Poll responses expose record.error; never surface raw exception
            # text (paths, upstream endpoints) - map it exactly like the sync
            # route does for HTTP error details.
            raise RuntimeError(str(_http_error(exc).detail)) from exc
        return response.model_dump(exclude_none=True)

    try:
        record = task_manager.submit(session_id, request.message, request.roadbook_format, job)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    holder["task_id"] = record.task_id
    return {
        "task_id": record.task_id,
        "status": record.status,
        "session_id": session_id,
        "poll_url": f"/v1/travel-itinerary/tasks/{record.task_id}",
    }


@router.get("/v1/travel-itinerary/tasks/{task_id}")
async def get_async_turn(
    task_id: str,
    manager: RuntimeManager = Depends(runtime_manager),
    settings: Settings = Depends(current_settings),
    owner: str | None = Depends(session_owner),
):
    _ensure_owner_header(settings, owner)
    record = get_task_manager(manager.settings).get(task_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    _authorize_task(settings, record, owner)
    return record.public()


@router.post("/v1/travel-itinerary/tasks/{task_id}/cancel")
async def cancel_async_turn(
    task_id: str,
    manager: RuntimeManager = Depends(runtime_manager),
    settings: Settings = Depends(current_settings),
    owner: str | None = Depends(session_owner),
):
    task_manager = get_task_manager(manager.settings)
    _ensure_owner_header(settings, owner)
    existing = task_manager.get(task_id)
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    # Authorize before cancel() mutates the record.
    _authorize_task(settings, existing, owner)
    record = task_manager.cancel(task_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    if record.status not in ("cancelled",):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Task is already {record.status}",
        )
    # The worker is closed by _execute_turn when the cancelled coroutine is
    # actually unwound; closing it here would tear down a worker still in use.
    return {"task_id": record.task_id, "status": record.status, "cancelled": True}
