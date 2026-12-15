# type: ignore[reportPrivateUsage]
import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import httpx
import pytest
import respx

from src.reposter.exceptions import VKTokenistError
from src.reposter.services.vk_tokenist import VKTokenistClient


@pytest.fixture
async def client() -> AsyncGenerator[VKTokenistClient, None]:
    tokenist = VKTokenistClient("http://tokenist.test/", "secret-key")
    yield tokenist
    await tokenist.close()


def token_response(access_token: str = "tok1", expires_at: str = "2099-01-01T00:00:00Z") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "access_token": access_token,
            "expires_at": expires_at,
            "user_id": 1,
            "updated_at": "2026-01-01T00:00:00Z",
        },
    )


@pytest.mark.asyncio
@respx.mock
async def test_get_token_fetches_and_caches_until_expiry(client: VKTokenistClient):
    route = respx.get("http://tokenist.test/token").respond(json=token_response().json())

    first = await client.get_token()
    second = await client.get_token()

    assert first == "tok1"
    assert second == "tok1"
    assert route.call_count == 1
    assert route.calls[0].request.headers["Authorization"] == "Bearer secret-key"


@pytest.mark.asyncio
@respx.mock
async def test_get_token_refetches_after_expiry(client: VKTokenistClient):
    route = respx.get("http://tokenist.test/token").respond(
        json=token_response(expires_at="2020-01-01T00:00:00Z").json()
    )

    await client.get_token()
    await client.get_token()

    assert route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_get_token_accepts_timezone_offset(client: VKTokenistClient):
    route = respx.get("http://tokenist.test/token").respond(
        json=token_response(expires_at="2099-01-01T00:00:00+03:00").json()
    )

    assert await client.get_token() == "tok1"
    assert await client.get_token() == "tok1"
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_get_token_rejects_naive_expires_at(client: VKTokenistClient):
    respx.get("http://tokenist.test/token").respond(json=token_response(expires_at="2099-01-01T00:00:00").json())

    with pytest.raises(VKTokenistError):
        await client.get_token()


@pytest.mark.asyncio
@respx.mock
async def test_get_token_refreshes_at_expiry_boundary(client: VKTokenistClient, monkeypatch: pytest.MonkeyPatch):
    fixed_now = datetime(2099, 1, 1, tzinfo=UTC)
    monkeypatch.setattr("src.reposter.services.vk_tokenist._utcnow", lambda: fixed_now)
    route = respx.get("http://tokenist.test/token").respond(
        json=token_response(expires_at="2099-01-01T00:00:00Z").json()
    )

    await client.get_token()
    await client.get_token()

    assert route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_get_token_force_bypasses_cache(client: VKTokenistClient):
    route = respx.get("http://tokenist.test/token").mock(side_effect=[token_response("tok1"), token_response("tok2")])

    assert await client.get_token() == "tok1"
    assert await client.get_token(force=True) == "tok2"
    assert route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_get_token_coalesces_concurrent_calls(client: VKTokenistClient):
    async def slow_response(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        return token_response()

    route = respx.get("http://tokenist.test/token").mock(side_effect=slow_response)

    results = await asyncio.gather(client.get_token(), client.get_token())

    assert results == ["tok1", "tok1"]
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_get_token_auth_required_not_retryable(client: VKTokenistClient):
    respx.get("http://tokenist.test/token").respond(503, json={"status": "auth_required", "message": "login needed"})

    with pytest.raises(VKTokenistError) as exc_info:
        await client.get_token()

    assert exc_info.value.retryable is False
    assert "login needed" in str(exc_info.value)


@pytest.mark.asyncio
@respx.mock
async def test_get_token_unavailable_retryable(client: VKTokenistClient):
    respx.get("http://tokenist.test/token").respond(503, json={"status": "unavailable", "message": "refresh failed"})

    with pytest.raises(VKTokenistError) as exc_info:
        await client.get_token()

    assert exc_info.value.retryable is True


@pytest.mark.asyncio
@respx.mock
async def test_get_token_starting_retryable(client: VKTokenistClient):
    respx.get("http://tokenist.test/token").respond(503, json={"status": "starting", "message": "init"})

    with pytest.raises(VKTokenistError) as exc_info:
        await client.get_token()

    assert exc_info.value.retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403])
@respx.mock
async def test_get_token_bad_key_not_retryable(client: VKTokenistClient, status_code: int):
    respx.get("http://tokenist.test/token").respond(status_code, json={"error": "unauthorized"})

    with pytest.raises(VKTokenistError) as exc_info:
        await client.get_token()

    assert exc_info.value.retryable is False
    assert "VK_TOKENIST_KEY" in str(exc_info.value)


@pytest.mark.asyncio
@respx.mock
async def test_get_token_failed_forced_refresh_clears_cache(client: VKTokenistClient):
    route = respx.get("http://tokenist.test/token").mock(
        side_effect=[
            token_response("tok1"),
            httpx.Response(503, json={"status": "unavailable", "message": "refresh failed"}),
            token_response("tok3"),
        ]
    )

    assert await client.get_token() == "tok1"
    with pytest.raises(VKTokenistError):
        await client.get_token(force=True)
    assert await client.get_token() == "tok3"
    assert route.call_count == 3


@pytest.mark.asyncio
@respx.mock
async def test_get_token_network_error_retryable(client: VKTokenistClient):
    respx.get("http://tokenist.test/token").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(VKTokenistError) as exc_info:
        await client.get_token()

    assert exc_info.value.retryable is True


@pytest.mark.asyncio
@respx.mock
async def test_health_check_ok(client: VKTokenistClient):
    route = respx.get("http://tokenist.test/healthz").respond(json={"status": "ok"})

    assert await client.health_check() == {"status": "ok"}
    assert "Authorization" not in route.calls[0].request.headers


@pytest.mark.asyncio
@respx.mock
async def test_health_check_503(client: VKTokenistClient):
    respx.get("http://tokenist.test/healthz").respond(503, json={"status": "unavailable", "message": "refresh failed"})

    result = await client.health_check()

    assert result["status"] == "error"
    assert "refresh failed" in result["message"]


@pytest.mark.asyncio
@respx.mock
async def test_health_check_network_error(client: VKTokenistClient):
    respx.get("http://tokenist.test/healthz").mock(side_effect=httpx.ConnectError("boom"))

    result = await client.health_check()

    assert result["status"] == "error"
    assert "boom" in result["message"]
