from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import cast
from urllib.parse import parse_qsl

import httpx
import pytest
import respx

from src.reposter.exceptions import VKApiError, VKCookieError, VKSessionExpiredError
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
        self.refresh_error: Exception | None = None

    async def get_cookie_header(self) -> str:
        self.cookies_reads += 1
        return self.cookie_header

    async def refresh(self) -> None:
        self.refresh_calls += 1
        if self.refresh_error is not None:
            raise self.refresh_error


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
@pytest.mark.parametrize("expires", [0, -5])
async def test_nonpositive_expires_defaults_to_hour(client: VKWebClient, time_control: SimpleNamespace, expires: int):
    mint_route = mock_mint(expires=expires)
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
@pytest.mark.parametrize("error_code", ["abc", None])
async def test_malformed_error_code_raises_vk_api_error(client: VKWebClient, error_code: object):
    mock_mint()
    respx.post(f"{VK_API_BASE}/wall.get").respond(json={"error": {"error_code": error_code, "error_msg": "weird"}})

    with pytest.raises(VKApiError) as exc_info:
        await client.call("wall.get")

    assert exc_info.value.code is None
    assert "wall.get" in str(exc_info.value)
    assert "weird" not in str(exc_info.value)


@pytest.mark.asyncio
@respx.mock
async def test_captcha_error_code_14_is_vk_api_error(client: VKWebClient, source: FakeCookieSource):
    mint_route = mock_mint()
    api_route = respx.post(f"{VK_API_BASE}/wall.get").respond(
        json={"error": {"error_code": 14, "error_msg": "Captcha needed"}}
    )

    with pytest.raises(VKApiError) as exc_info:
        await client.call("wall.get")

    assert exc_info.value.code == 14
    assert "Captcha needed" in str(exc_info.value)
    assert mint_route.call_count == 1
    assert api_route.call_count == 1
    assert source.refresh_calls == 0


@pytest.mark.asyncio
@respx.mock
async def test_non_json_mint_response_raises_retryable_decoding_error(client: VKWebClient, source: FakeCookieSource):
    respx.post(VK_LOGIN_URL).respond(200, text="<html>anti-ddos</html>")

    with pytest.raises(httpx.DecodingError) as exc_info:
        await client.call("wall.get")

    assert "anti-ddos" not in str(exc_info.value)
    assert source.refresh_calls == 0


@pytest.mark.asyncio
@respx.mock
async def test_non_json_api_response_raises_retryable_decoding_error(client: VKWebClient, source: FakeCookieSource):
    mock_mint()
    respx.post(f"{VK_API_BASE}/wall.get").respond(200, text="<html>anti-ddos</html>")

    with pytest.raises(httpx.DecodingError) as exc_info:
        await client.call("wall.get")

    assert "wall.get" in str(exc_info.value)
    assert "anti-ddos" not in str(exc_info.value)
    assert source.refresh_calls == 0


@pytest.mark.asyncio
@respx.mock
async def test_mint_http_500_is_http_status_error(client: VKWebClient, source: FakeCookieSource):
    respx.post(VK_LOGIN_URL).respond(500)

    with pytest.raises(httpx.HTTPStatusError):
        await client.call("wall.get")

    assert source.refresh_calls == 0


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
async def test_throttle_between_api_calls(client: VKWebClient, time_control: SimpleNamespace):
    mock_mint()
    mock_api()

    await client.call("wall.get")
    await client.call("wall.get")

    assert len(time_control.sleeps) == 2
    assert all(sleep == pytest.approx(CALL_INTERVAL_SECONDS) for sleep in time_control.sleeps)


@pytest.mark.asyncio
@respx.mock
async def test_api_calls_are_throttled_to_once_per_second(client: VKWebClient, time_control: SimpleNamespace):
    mock_mint()
    mock_api("wall.get")
    mock_api("utils.resolveScreenName")

    await client.call("wall.get")
    await client.call("utils.resolveScreenName")

    assert len(time_control.sleeps) == 2
    assert all(sleep == pytest.approx(1.0) for sleep in time_control.sleeps)


@pytest.mark.asyncio
@respx.mock
async def test_concurrent_calls_serialize_and_mint_once(
    client: VKWebClient, source: FakeCookieSource, time_control: SimpleNamespace
):
    mint_route = mock_mint()
    api_route = mock_api()

    results = await asyncio.gather(*(client.call("wall.get", {"n": str(i)}) for i in range(8)))

    assert len(results) == 8
    assert mint_route.call_count == 1
    assert api_route.call_count == 8
    assert source.cookies_reads == 1
    assert len(time_control.sleeps) == 8
    assert all(sleep == pytest.approx(CALL_INTERVAL_SECONDS) for sleep in time_control.sleeps)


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


def mint_response(token: str = "tok-1", expires: int = 3600) -> httpx.Response:
    return httpx.Response(
        200,
        json={"type": "okay", "data": {"access_token": token, "expires": expires, "user_id": 1}},
    )


def mint_rejected() -> httpx.Response:
    return httpx.Response(200, json={"type": "error"})


def api_response(payload: object | None = None) -> httpx.Response:
    return httpx.Response(200, json={"response": {"ok": True} if payload is None else payload})


def api_error(code: int, message: str = "auth failed") -> httpx.Response:
    return httpx.Response(200, json={"error": {"error_code": code, "error_msg": message}})


def request_at(route: respx.Route, index: int) -> httpx.Request:
    return cast(httpx.Request, route.calls[index].request)  # type: ignore[reportUnknownMemberType]


@pytest.mark.asyncio
@respx.mock
async def test_auth_code_remints_once(client: VKWebClient, source: FakeCookieSource):
    mint_route = respx.post(VK_LOGIN_URL).mock(side_effect=[mint_response("t1"), mint_response("t2")])
    api_route = respx.post(f"{VK_API_BASE}/wall.get").mock(side_effect=[api_error(5), api_response({"x": 1})])

    result = await client.call("wall.get")

    assert result == {"x": 1}
    assert mint_route.call_count == 2
    assert api_route.call_count == 2
    assert source.cookies_reads == 2
    assert source.refresh_calls == 0
    assert request_at(mint_route, 0).headers["Cookie"] == source.cookie_header
    assert request_at(api_route, 0).headers["Authorization"] == "Bearer t1"
    assert request_at(api_route, 1).headers["Authorization"] == "Bearer t2"


@pytest.mark.asyncio
@respx.mock
async def test_auth_code_twice_refreshes_once_then_retries(client: VKWebClient, source: FakeCookieSource):
    mint_route = respx.post(VK_LOGIN_URL).mock(
        side_effect=[mint_response("t1"), mint_response("t2"), mint_response("t3")]
    )
    api_route = respx.post(f"{VK_API_BASE}/wall.get").mock(
        side_effect=[api_error(5), api_error(1114), api_response({"ok": True})]
    )

    result = await client.call("wall.get")

    assert result == {"ok": True}
    assert source.refresh_calls == 1
    assert mint_route.call_count == 3
    assert api_route.call_count == 3
    assert source.cookies_reads == 3
    assert request_at(api_route, 2).headers["Authorization"] == "Bearer t3"


@pytest.mark.asyncio
@respx.mock
async def test_auth_error_after_refresh_raises_session_expired(client: VKWebClient, source: FakeCookieSource):
    mint_route = respx.post(VK_LOGIN_URL).mock(
        side_effect=[mint_response("t1"), mint_response("t2"), mint_response("t3"), mint_response("t4")]
    )
    api_route = respx.post(f"{VK_API_BASE}/wall.get").mock(
        side_effect=[api_error(1116), api_error(1116), api_error(1116), api_response({"ok": True})]
    )

    with pytest.raises(VKSessionExpiredError) as exc_info:
        await client.call("wall.get")

    assert source.refresh_calls == 1
    assert mint_route.call_count == 3
    assert api_route.call_count == 3
    assert "secret-cookie" not in str(exc_info.value)
    assert "t1" not in str(exc_info.value)

    result = await client.call("wall.get")
    assert result == {"ok": True}
    assert mint_route.call_count == 4
    assert api_route.call_count == 4


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("status", [401, 403])
async def test_http_401_and_403_api_trigger_auth_path(client: VKWebClient, source: FakeCookieSource, status: int):
    mint_route = respx.post(VK_LOGIN_URL).mock(side_effect=[mint_response("t1"), mint_response("t2")])
    api_route = respx.post(f"{VK_API_BASE}/wall.get").mock(
        side_effect=[httpx.Response(status), api_response({"ok": True})]
    )

    result = await client.call("wall.get")

    assert result == {"ok": True}
    assert mint_route.call_count == 2
    assert api_route.call_count == 2
    assert source.refresh_calls == 0


@pytest.mark.asyncio
@respx.mock
async def test_mint_rejection_refreshes_and_remints(client: VKWebClient, source: FakeCookieSource):
    mint_route = respx.post(VK_LOGIN_URL).mock(side_effect=[mint_rejected(), mint_response("t2")])
    api_route = respx.post(f"{VK_API_BASE}/wall.get").respond(json={"response": {"ok": True}})

    result = await client.call("wall.get")

    assert result == {"ok": True}
    assert source.refresh_calls == 1
    assert mint_route.call_count == 2
    assert request_at(api_route, 0).headers["Authorization"] == "Bearer t2"
    assert form_of(request_at(api_route, 0))["access_token"] == "t2"


@pytest.mark.asyncio
@respx.mock
async def test_mint_http_401_refreshes(client: VKWebClient, source: FakeCookieSource):
    mint_route = respx.post(VK_LOGIN_URL).mock(side_effect=[httpx.Response(401), mint_response("t2")])
    respx.post(f"{VK_API_BASE}/wall.get").respond(json={"response": {"ok": True}})

    result = await client.call("wall.get")

    assert result == {"ok": True}
    assert source.refresh_calls == 1
    assert mint_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_refresh_failure_propagates_retryable_cookie_error(client: VKWebClient, source: FakeCookieSource):
    source.refresh_error = VKCookieError("ssh down", retryable=True)
    respx.post(VK_LOGIN_URL).respond(json={"type": "okay", "data": {"access_token": "t1", "expires": 3600}})
    respx.post(f"{VK_API_BASE}/wall.get").mock(side_effect=[api_error(5), api_error(5)])

    with pytest.raises(VKCookieError) as exc_info:
        await client.call("wall.get")

    assert exc_info.value.retryable is True
    assert "ssh down" in str(exc_info.value)
    assert "secret-cookie" not in str(exc_info.value)
    assert "t1" not in str(exc_info.value)
    assert source.refresh_calls == 1


@pytest.mark.asyncio
@respx.mock
async def test_mint_rejection_after_refresh_raises_session_expired(client: VKWebClient, source: FakeCookieSource):
    respx.post(VK_LOGIN_URL).mock(side_effect=[mint_rejected(), mint_rejected()])
    api_route = respx.post(f"{VK_API_BASE}/wall.get").respond(json={"response": {"ok": True}})

    with pytest.raises(VKSessionExpiredError):
        await client.call("wall.get")

    assert source.refresh_calls == 1
    assert source.cookies_reads == 2
    assert api_route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_health_check_does_not_refresh_on_mint_failure(client: VKWebClient, source: FakeCookieSource):
    respx.post(VK_LOGIN_URL).respond(json={"type": "error"})

    result = await client.health_check()

    assert result["status"] == "error"
    assert "message" in result
    assert source.refresh_calls == 0
