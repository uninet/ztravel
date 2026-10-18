from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..deps import normalized_session_id, require_api_token, runtime_manager
from ..runtime.manager import RuntimeManager, SessionLimitError
from ..schemas.travel import TravelTurnRequest, TravelTurnResponse
from ..services import guardrails, metrics
from ..services.breaker import CircuitOpenError
from ..services.ratelimit import get_limiter
from ..services.tasks import get_task_manager
from ..services.travel_agent import TravelOutputError, phase_literal, run_travel_turn
from ..services.usage import record_turn_usage

router = APIRouter(dependencies=[Depends(require_api_token)])


async def _rate_limit(request: Request) -> None:
    limiter = get_limiter()
    key = request.client.host if request.client else "unknown"
    if not limiter.allow(key):
        metrics.rate_limited_total.inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="请求过于频繁，请稍后重试",
            headers={"Retry-After": "60"},
        )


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
    elif request.roadbook_format == "markdown":
        roadbook = None

    return TravelTurnResponse(
        session_id=session_id,
        message=envelope.assistant_message,
        phase=phase_literal(envelope.phase),
        roadbook_format=request.roadbook_format,
        roadbook=roadbook,
        roadbook_markdown=roadbook_markdown,
        warnings=envelope.warnings,
    )


async def _execute_turn(
    manager: RuntimeManager,
    session_id: str,
    request: TravelTurnRequest,
    on_notification=None,
) -> TravelTurnResponse:
    worker = manager.get_worker("travel", session_id)
    try:
        envelope = await run_travel_turn(worker, request.message, on_notification=on_notification)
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
    record_turn_usage(manager.settings, session_id, None, envelope.usage)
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
    dependencies=[Depends(_rate_limit)],
)
async def create_travel_turn(
    request: TravelTurnRequest,
    manager: RuntimeManager = Depends(runtime_manager),
) -> TravelTurnResponse:
    _check_length(request, manager)
    _guard_message(request)
    session_id = normalized_session_id(request.session_id)
    try:
        return await _execute_turn(manager, session_id, request)
    except (SessionLimitError, CircuitOpenError, TravelOutputError, TimeoutError) as exc:
        raise _http_error(exc) from exc
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post(
    "/v1/travel-itinerary/turns/stream",
    dependencies=[Depends(_rate_limit)],
)
async def stream_travel_turn(
    request: TravelTurnRequest,
    manager: RuntimeManager = Depends(runtime_manager),
):
    _check_length(request, manager)
    _guard_message(request)
    session_id = normalized_session_id(request.session_id)
    get_task_manager(manager.settings)  # ensure initialized

    from ..services.streaming import event_stream

    async def run_coro(on_notification):
        return await _execute_turn(manager, session_id, request, on_notification)

    return event_stream(
        run_coro,
        lambda response: response.model_dump(exclude_none=True),
        on_interrupt=lambda: manager.close_session("travel", session_id),
    )


@router.post(
    "/v1/travel-itinerary/turns/async",
    dependencies=[Depends(_rate_limit)],
)
async def create_async_travel_turn(
    request: TravelTurnRequest,
    manager: RuntimeManager = Depends(runtime_manager),
):
    _check_length(request, manager)
    _guard_message(request)
    session_id = normalized_session_id(request.session_id)
    task_manager = get_task_manager(manager.settings)

    async def job(on_notification) -> dict[str, object]:
        response = await _execute_turn(manager, session_id, request, on_notification)
        return response.model_dump(exclude_none=True)

    try:
        record = task_manager.submit(session_id, request.message, request.roadbook_format, job)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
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
):
    record = get_task_manager(manager.settings).get(task_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return record.public()


@router.post("/v1/travel-itinerary/tasks/{task_id}/cancel")
async def cancel_async_turn(
    task_id: str,
    manager: RuntimeManager = Depends(runtime_manager),
):
    task_manager = get_task_manager(manager.settings)
    record = task_manager.cancel(task_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    if record.status not in ("cancelled",):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Task is already {record.status}",
        )
    if record.session_id:
        await manager.close_session("travel", record.session_id)
    return {"task_id": record.task_id, "status": record.status, "cancelled": True}
