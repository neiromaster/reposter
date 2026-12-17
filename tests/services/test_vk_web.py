from __future__ import annotations

from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import cast
from urllib.parse import parse_qsl

import httpx
import pytest
import respx

from src.reposter.exceptions import VKApiError
from src.reposter.services.vk_web import (
    CALL_INTERVAL_SECONDS,
    VK_API_BASE,
    VK_API_VERSION,
    VK_APP_ID,
    VK_LOGIN_URL,
    VK_USER_AGENT,
    VKWebClient,
)


class FakeCookieSource:
    def __init__(self) -> None:
        self.cookie_header = "remixsid=secret-cookie; foo=bar"
        self.cookies_reads = 0
        self.refresh_calls = 0

    async def get_cookie_header(self) -> str:
        self.cookies_reads += 1
        return self.cookie_header

    async def refresh(self) -> None:
        self.refresh_calls += 1


@pytest.fixture
def source() -> FakeCookieSource:
    return FakeCookieSource()


@pytest.fixture
def time_control() -> SimpleNamespace:
    now = [1000.0]
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    return SimpleNamespace(now=now, sleeps=sleeps, sleep=sleep)


@pytest.fixture
async def client(source: FakeCookieSource, time_control: SimpleNamespace) -> AsyncGenerator[VKWebClient, None]:
    web_client = VKWebClient(source, now=lambda: time_control.now[0], sleep=time_control.sleep)
    yield web_client
    await web_client.close()


def form_of(request: httpx.Request) -> dict[str, str]:
    return dict(parse_qsl(request.content.decode()))


def mock_mint(token: str = "tok-1", expires: int = 3600) -> respx.Route:
    return respx.post(VK_LOGIN_URL).respond(
        json={"type": "okay", "data": {"access_token": token, "expires": expires, "user_id": 1}}
    )


def mock_api(method: str = "wall.get", payload: dict[str, object] | None = None) -> respx.Route:
    return respx.post(f"{VK_API_BASE}/{method}").respond(
        json={"response": payload if payload is not None else {"items": []}}
    )


@pytest.mark.asyncio
@respx.mock
async def test_mint_request_shape(client: VKWebClient, source: FakeCookieSource):
    mint_route = mock_mint()
    mock_api()

    await client.call("wall.get", {"owner_id": "-12345"})

    assert mint_route.call_count == 1
    mint_request = cast(httpx.Request, mint_route.calls[0].request)  # type: ignore[reportUnknownMemberType]
    assert str(mint_request.url) == "https://login.vk.ru/?act=web_token"
    assert form_of(mint_request) == {"version": "1", "app_id": VK_APP_ID}
    assert mint_request.headers["Cookie"] == source.cookie_header
    assert mint_request.headers["Origin"] == "https://vk.ru"
    assert mint_request.headers["Referer"] == "https://vk.ru/"
    assert mint_request.headers["User-Agent"] == VK_USER_AGENT


@pytest.mark.asyncio
@respx.mock
async def test_token_cached(client: VKWebClient):
    mint_route = mock_mint()
    api_route = mock_api()

    await client.call("wall.get")
    await client.call("wall.get")

    assert mint_route.call_count == 1
    assert api_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_token_reminted_before_expiry(client: VKWebClient, time_control: SimpleNamespace):
    mint_route = mock_mint()
    mock_api()

    await client.call("wall.get")
    time_control.now[0] = 1000.0 + 3539.0
    await client.call("wall.get")
    assert mint_route.call_count == 1

    time_control.now[0] = 1000.0 + 3540.0
    await client.call("wall.get")
    assert mint_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_empty_expires_defaults_to_hour(client: VKWebClient, time_control: SimpleNamespace):
    mint_route = mock_mint(expires=0)
    mock_api()

    await client.call("wall.get")
    time_control.now[0] = 1000.0 + 3539.0
    await client.call("wall.get")
    assert mint_route.call_count == 1

    time_control.now[0] = 1000.0 + 3540.0
    await client.call("wall.get")
    assert mint_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_api_call_shape(client: VKWebClient):
    mock_mint()
    api_route = mock_api("wall.get", {"items": [{"id": 1}]})

    result = await client.call("wall.get", {"owner_id": "-12345", "count": "5"})

    assert result == {"items": [{"id": 1}]}
    request = cast(httpx.Request, api_route.calls[0].request)  # type: ignore[reportUnknownMemberType]
    assert request.url.path == "/method/wall.get"
    assert request.url.params["v"] == VK_API_VERSION
    assert request.url.params["client_id"] == VK_APP_ID
    assert request.headers["Authorization"] == "Bearer tok-1"
    assert request.headers["Origin"] == "https://vk.ru"
    assert request.headers["Referer"] == "https://vk.ru/"
    assert request.headers["User-Agent"] == VK_USER_AGENT
    assert form_of(request) == {
        "owner_id": "-12345",
        "count": "5",
        "access_token": "tok-1",
    }


@pytest.mark.asyncio
@respx.mock
async def test_vk_error_raises_vk_api_error(client: VKWebClient):
    mock_mint()
    respx.post(f"{VK_API_BASE}/wall.get").respond(json={"error": {"error_code": 15, "error_msg": "Access denied"}})

    with pytest.raises(VKApiError) as exc_info:
        await client.call("wall.get")

    assert exc_info.value.code == 15
    message = str(exc_info.value)
    assert "wall.get" in message
    assert "15" in message
    assert "Access denied" in message


@pytest.mark.asyncio
@respx.mock
async def test_http_500_is_http_status_error(client: VKWebClient):
    mock_mint()
    respx.post(f"{VK_API_BASE}/wall.get").respond(status_code=500)

    with pytest.raises(httpx.HTTPStatusError):
        await client.call("wall.get")


@pytest.mark.asyncio
@respx.mock
async def test_network_error_propagates(client: VKWebClient):
    mock_mint()
    respx.post(f"{VK_API_BASE}/wall.get").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(httpx.ConnectError):
        await client.call("wall.get")


@pytest.mark.asyncio
@respx.mock
async def test_throttle_between_all_posts(client: VKWebClient, time_control: SimpleNamespace):
    mock_mint()
    mock_api()

    await client.call("wall.get")

    assert len(time_control.sleeps) == 1
    assert time_control.sleeps[0] == pytest.approx(CALL_INTERVAL_SECONDS)


@pytest.mark.asyncio
@respx.mock
async def test_health_check_ok_and_cached(client: VKWebClient, source: FakeCookieSource):
    mint_route = mock_mint()

    first = await client.health_check()
    second = await client.health_check()

    assert first == {"status": "ok"}
    assert second == {"status": "ok"}
    assert mint_route.call_count == 1
    assert source.refresh_calls == 0


@pytest.mark.asyncio
@respx.mock
async def test_health_check_mint_error_does_not_refresh(client: VKWebClient, source: FakeCookieSource):
    respx.post(VK_LOGIN_URL).respond(json={"type": "error"})

    result = await client.health_check()

    assert result["status"] == "error"
    assert "message" in result
    assert source.refresh_calls == 0
