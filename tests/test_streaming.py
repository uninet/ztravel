from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from app.services.streaming import event_stream


async def _drain(response: Any) -> list[str]:
    out: list[str] = []
    async for chunk in response.body_iterator:
        out.append(chunk)
    return out


def test_event_stream_invokes_on_interrupt_on_cancel():
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def run_coro(on_notification):
            started.set()
            await release.wait()  # never completes -> run interrupted
            return {"ok": True}

        interrupted = asyncio.Event()

        async def on_interrupt():
            interrupted.set()

        response = event_stream(run_coro, lambda r: {"ok": True}, on_interrupt=on_interrupt)
        task = asyncio.create_task(_drain(response))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await asyncio.wait_for(interrupted.wait(), timeout=2)
        assert interrupted.is_set()

    asyncio.run(scenario())


def test_event_stream_does_not_invoke_on_interrupt_after_result():
    async def scenario() -> None:
        async def run_coro(on_notification):
            return {"ok": True}

        interrupted = False

        async def on_interrupt():
            nonlocal interrupted
            interrupted = True

        response = event_stream(run_coro, lambda r: {"ok": True}, on_interrupt=on_interrupt)
        out = await _drain(response)
        assert any("event: result" in chunk for chunk in out)
        assert interrupted is False

    asyncio.run(scenario())
