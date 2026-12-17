"""Async helpers shared by managers and executors."""

from __future__ import annotations

import asyncio
from asyncio import CancelledError, Event
from collections.abc import Awaitable, Callable
from typing import Any


async def sleep_cancelable(
    seconds: float,
    *,
    shutdown_event: Event | None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Sleep for `seconds`, raising CancelledError as soon as shutdown is requested."""
    if shutdown_event and shutdown_event.is_set():
        raise CancelledError("Shutdown requested")
    if seconds <= 0:
        return
    if shutdown_event is None:
        await sleep(seconds)
        return

    async def _do_sleep() -> None:
        await sleep(seconds)

    sleep_task: asyncio.Task[None] = asyncio.create_task(_do_sleep())
    shutdown_task: asyncio.Task[bool] = asyncio.create_task(shutdown_event.wait())
    tasks: set[asyncio.Task[Any]] = {sleep_task, shutdown_task}
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if shutdown_task in done:
            raise CancelledError("Shutdown requested")
        sleep_task.result()
    finally:
        for task in (sleep_task, shutdown_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(sleep_task, shutdown_task, return_exceptions=True)
