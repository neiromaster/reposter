import asyncio

import pytest

from src.reposter.utils.async_utils import sleep_cancelable


@pytest.mark.asyncio
async def test_sleep_cancelable_without_shutdown_event():
    calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        calls.append(seconds)

    await sleep_cancelable(12.5, shutdown_event=None, sleep=fake_sleep)

    assert calls == [12.5]


@pytest.mark.asyncio
async def test_sleep_cancelable_skips_non_positive_delay():
    calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        calls.append(seconds)

    await sleep_cancelable(0, shutdown_event=asyncio.Event(), sleep=fake_sleep)
    await sleep_cancelable(-1, shutdown_event=asyncio.Event(), sleep=fake_sleep)

    assert calls == []


@pytest.mark.asyncio
async def test_sleep_cancelable_raises_when_shutdown_already_set():
    shutdown_event = asyncio.Event()
    shutdown_event.set()
    calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        calls.append(seconds)

    with pytest.raises(asyncio.CancelledError):
        await sleep_cancelable(10, shutdown_event=shutdown_event, sleep=fake_sleep)

    assert calls == []


@pytest.mark.asyncio
async def test_sleep_cancelable_wakes_when_shutdown_is_requested():
    shutdown_event = asyncio.Event()
    sleep_started = asyncio.Event()
    never = asyncio.Event()

    async def fake_sleep(seconds: float) -> None:
        sleep_started.set()
        await never.wait()

    task = asyncio.create_task(sleep_cancelable(60, shutdown_event=shutdown_event, sleep=fake_sleep))
    await sleep_started.wait()
    shutdown_event.set()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_sleep_cancelable_propagates_sleep_error():
    async def fake_sleep(seconds: float) -> None:
        raise ValueError("sleep failed")

    with pytest.raises(ValueError, match="sleep failed"):
        await sleep_cancelable(1, shutdown_event=asyncio.Event(), sleep=fake_sleep)
