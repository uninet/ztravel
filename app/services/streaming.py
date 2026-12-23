from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from fastapi.responses import StreamingResponse

from .progress import ProgressTranslator


logger = logging.getLogger(__name__)


T = TypeVar("T")


def sse_event(event: str, payload: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _iter_events(translated: Any):
    """Flatten the translator output (dict, list of dicts, or None)."""
    if translated is None:
        return ()
    if isinstance(translated, list):
        return translated
    return (translated,)


def event_stream(
    run_coro: Callable[[Callable[[Any], None] | None], Awaitable[T]],
    result_payload: Callable[[T], dict[str, Any]],
    *,
    on_interrupt: Callable[[], Awaitable[Any] | Any] | None = None,
    web_search_available: bool | None = None,
) -> StreamingResponse:
    """Stream translated progress events over SSE, then a final result.

    ``on_interrupt`` is invoked when the stream ends without delivering a normal
    ``result`` (client disconnect, cancellation, or a run error). Callers use it
    to close the underlying Harness session so an in-flight run never poisons a
    ``session_id`` for later requests ("session already exists").
    """

    async def generator() -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        notifications: asyncio.Queue[Any] = asyncio.Queue()
        translator = ProgressTranslator(web_search_available=web_search_available)
        delivered_result = False

        def on_notification(notification: Any) -> None:
            loop.call_soon_threadsafe(notifications.put_nowait, notification)

        run_task = asyncio.create_task(run_coro(on_notification))

        get_task: asyncio.Task[Any] | None = None
        try:
            while True:
                get_task = asyncio.create_task(notifications.get())
                done, _ = await asyncio.wait(
                    {get_task, run_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if get_task in done:
                    notification = get_task.result()
                    for event in _iter_events(translator.consume(notification)):
                        yield sse_event("progress", event)

                if run_task in done:
                    # Drain any notifications already queued when the run ended.
                    while not notifications.empty():
                        notification = notifications.get_nowait()
                        for event in _iter_events(translator.consume(notification)):
                            yield sse_event("progress", event)
                    result = run_task.result()
                    yield sse_event("result", result_payload(result))
                    delivered_result = True
                    break
        except Exception as exc:
            delivered_result = False
            # Never forward internal exception text (paths, endpoints, SDK
            # messages) to the client; keep the detail in server logs only.
            logger.warning("travel stream failed: %s", exc, exc_info=True)
            yield sse_event(
                "error",
                {"code": "STREAM_FAILED", "message": "生成过程出现异常，请稍后重试"},
            )
        finally:
            if get_task is not None:
                get_task.cancel()
            if not run_task.done():
                run_task.cancel()

            if on_interrupt is not None and not delivered_result:
                try:
                    result = on_interrupt()
                    if inspect.isawaitable(result):
                        # Fire-and-forget so generator teardown never blocks on the
                        # close; the session is torn down in the background.
                        task = asyncio.create_task(result)
                        task.add_done_callback(
                            lambda t: None if t.cancelled() or t.exception() is None
                            else logger.warning(
                                "on_interrupt hook failed", exc_info=t.exception()
                            )
                        )
                except Exception:
                    logger.exception("on_interrupt hook failed")

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
