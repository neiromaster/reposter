# type: ignore[reportPrivateUsage]
import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx
import tenacity
from pydantic import HttpUrl

from src.reposter.config.settings import AppConfig, FloodControlConfig, Settings
from src.reposter.exceptions import VKApiError, VKTokenistError
from src.reposter.managers.vk_manager import CALL_INTERVAL_SECONDS, VKManager
from src.reposter.models import Post, VKAPIResponseDict


@pytest.fixture
def settings() -> Settings:
    mock_settings = MagicMock(spec=Settings)
    mock_settings.vk_tokenist_url = "http://tokenist.test"
    mock_settings.vk_tokenist_key = "test_key"
    mock_settings.app = AppConfig()
    return mock_settings


def token_payload(access_token: str = "fetched-token") -> dict[str, object]:
    return {
        "access_token": access_token,
        "expires_at": "2099-01-01T00:00:00Z",
        "user_id": 1,
        "updated_at": "2026-01-01T00:00:00Z",
    }


def mock_token_route(access_token: str = "fetched-token") -> respx.Route:
    return respx.get("http://tokenist.test/token").respond(json=token_payload(access_token))


def mock_token_sequence(*tokens: str) -> respx.Route:
    return respx.get("http://tokenist.test/token").mock(
        side_effect=[httpx.Response(200, json=token_payload(t)) for t in tokens]
    )


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
async def vk_manager(sleeps: list[float]) -> AsyncGenerator[VKManager, None]:
    now = [1000.0]

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    manager = VKManager(sleep=fake_sleep, now=lambda: now[0])
    shutdown_event = asyncio.Event()
    manager.set_shutdown_event(shutdown_event)
    yield manager
    if manager._initialized:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_setup_reinitializes_if_already_initialized(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    old_client = vk_manager._client

    await vk_manager.setup(settings)

    assert vk_manager._client is not None
    assert vk_manager._client != old_client  # новый клиент создан
    assert vk_manager._initialized


@pytest.mark.asyncio
async def test_update_config_calls_setup_if_not_initialized(vk_manager: VKManager, settings: Settings):
    with patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup:
        await vk_manager.update_config(settings)
        mock_setup.assert_awaited_once_with(settings)


@pytest.mark.asyncio
async def test_update_config_restarts_if_token_changed(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)

    settings.vk_tokenist_key = "new_key"
    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_awaited_once()
        mock_setup.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_config_does_nothing_if_token_same(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_not_awaited()
        mock_setup.assert_not_awaited()


@pytest.mark.asyncio
async def test_shutdown_closes_client(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_client = vk_manager._client
    if mock_client:
        mock_client.aclose = AsyncMock()

    await vk_manager.shutdown()

    assert not vk_manager._initialized
    if mock_client:
        cast(AsyncMock, mock_client.aclose).assert_awaited_once()


async def test_should_retry_respects_shutdown(vk_manager: VKManager):
    cast(asyncio.Event, vk_manager._shutdown_event).set()
    retry_state = MagicMock()
    result = await vk_manager._should_retry(retry_state)
    assert result is False


@pytest.mark.asyncio
async def test_should_retry_ignores_cancelled_error(vk_manager: VKManager):
    retry_state = MagicMock()
    retry_state.outcome.exception.return_value = asyncio.CancelledError()

    result = await vk_manager._should_retry(retry_state)
    assert result is False


@pytest.mark.asyncio
async def test_should_retry_accepts_http_errors(vk_manager: VKManager):
    retry_state = MagicMock()
    retry_state.outcome.exception.return_value = httpx.RequestError("mock")

    result = await vk_manager._should_retry(retry_state)
    assert result is True


@pytest.mark.asyncio
@respx.mock
async def test_download_file_success(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)

    url = HttpUrl("https://example.com/test.jpg")
    content = b"fake image content"

    respx.get(str(url)).respond(content=content)

    result = await vk_manager.download_file(url, tmp_path)

    assert result is not None
    assert result.name == "test.jpg"
    assert result.read_bytes() == content


@pytest.mark.asyncio
@respx.mock
async def test_download_file_invalid_url(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)

    url = HttpUrl("https://example.com/")  # no path

    result = await vk_manager.download_file(url, tmp_path)

    assert result is None


@pytest.mark.asyncio
@respx.mock
async def test_download_file_interrupted(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)

    url = HttpUrl("https://example.com/test.jpg")

    # Simulate cancellation during download
    async def _streaming_side_effect(*args: object, **kwargs: object):
        raise asyncio.CancelledError("Simulated cancellation")

    route = respx.get(str(url))
    route.mock(side_effect=_streaming_side_effect)

    with pytest.raises(asyncio.CancelledError):
        await vk_manager.download_file(url, tmp_path)

    # Ensure no partial file remains
    assert not (tmp_path / "test.jpg").exists()


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_success(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_token_route()

    mock_response_all: VKAPIResponseDict = {
        "response": {
            "count": 1,
            "items": [
                {
                    "id": 123,
                    "owner_id": -12345,
                    "from_id": -12345,
                    "text": "Hello world",
                    "date": 1700000000,
                    "attachments": [],
                }
            ],
        }
    }
    mock_response_donut: VKAPIResponseDict = {"response": {"count": 0, "items": []}}

    def side_effect(request: httpx.Request):
        if request.url.params.get("filter") == "donut":
            return httpx.Response(json=cast(dict[str, object], mock_response_donut), status_code=200)
        if request.url.params.get("filter") == "all":
            return httpx.Response(json=cast(dict[str, object], mock_response_all), status_code=200)
        return httpx.Response(status_code=404)

    route = respx.get("https://api.vk.ru/method/wall.get").mock(side_effect=side_effect)

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert isinstance(posts[0], Post)
    assert posts[0].text == "Hello world"
    assert route.calls[0].request.headers["Authorization"] == "Bearer fetched-token"
    assert "access_token" not in route.calls[0].request.url.params


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_with_dont_filter(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_token_route()

    mock_response: VKAPIResponseDict = {"response": {"count": 0, "items": []}}
    route = respx.get("https://api.vk.ru/method/wall.get").respond(json=cast(dict[str, object], mock_response))

    await vk_manager.get_vk_wall("example", page_size=5, post_source="donut", last_post_id=None)

    # Check that 'filter=donut' was passed
    request: httpx.Request = route.calls[0].request  # type: ignore
    assert "filter" in request.url.params  # type: ignore
    assert request.url.params["filter"] == "donut"  # type: ignore


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_api_error(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_token_route()

    error_response = {"error": {"error_code": 3, "error_msg": "Access denied"}}

    respx.get("https://api.vk.ru/method/wall.get").respond(json=error_response)

    with pytest.raises(VKApiError, match="Access denied"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_empty_response(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_token_route()

    respx.get("https://api.vk.ru/method/wall.get").respond(json={})

    with pytest.raises(ValueError, match="VK API response is empty or invalid"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)


@pytest.mark.asyncio
async def test_get_vk_wall_not_initialized(vk_manager: VKManager):
    with pytest.raises(tenacity.RetryError):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)


@pytest.mark.asyncio
async def test_download_file_not_initialized(vk_manager: VKManager):
    url = HttpUrl("https://example.com/test.jpg")
    with pytest.raises(tenacity.RetryError):
        await vk_manager.download_file(url, Path("/tmp"))


@pytest.mark.asyncio
@respx.mock
async def test_download_file_http_error_triggers_retry(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)

    url = HttpUrl("https://example.com/test.jpg")
    route = respx.get(str(url))

    # Fail twice, then succeed
    route.side_effect = [
        httpx.RequestError("Connection failed"),
        httpx.HTTPStatusError("500 Server Error", request=MagicMock(), response=MagicMock(status_code=500)),
        httpx.Response(200, content=b"success"),
    ]

    result = await vk_manager.download_file(url, tmp_path)

    assert result is not None
    assert route.call_count == 3


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_with_user_token_and_mixed_posts(vk_manager: VKManager, settings: Settings):
    """
    Tests that wall posts are correctly filtered when fetched with a user token
    and there's a mix of regular and donut posts.
    """
    await vk_manager.setup(settings)
    mock_token_route()

    mock_response_all: VKAPIResponseDict = {
        "response": {
            "count": 2,
            "items": [
                {
                    "id": 123,
                    "owner_id": -12345,
                    "from_id": -12345,
                    "text": "Regular Post",
                    "date": 1700000000,
                    "attachments": [],
                    "donut": {"is_donut": False},
                },
                {
                    "id": 456,
                    "owner_id": -12345,
                    "from_id": -12345,
                    "text": "Donut Post",
                    "date": 1700000001,
                    "attachments": [],
                    "donut": {"is_donut": True},
                },
            ],
        }
    }

    respx.get("https://api.vk.ru/method/wall.get").respond(json=cast(dict[str, object], mock_response_all))

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert posts[0].id == 123
    assert posts[0].text == "Regular Post"


@pytest.mark.asyncio
async def test_async_with_support(settings: Settings):
    manager = VKManager()
    with patch.object(manager, "shutdown", new_callable=AsyncMock) as mock_shutdown:
        async with manager as mgr:
            await mgr.setup(settings)
            assert mgr is manager
            assert mgr._initialized
        mock_shutdown.assert_awaited_once()


@pytest.mark.asyncio
@respx.mock
async def test_download_file_generic_exception(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)

    url = HttpUrl("https://example.com/test.jpg")

    # Simulate a generic exception during download
    async def _streaming_side_effect(*args: object, **kwargs: object):
        raise RuntimeError("Simulated generic error")

    route = respx.get(str(url))
    route.mock(side_effect=_streaming_side_effect)

    with pytest.raises(tenacity.RetryError):
        await vk_manager.download_file(url, tmp_path)

    # Ensure no partial file remains
    assert not (tmp_path / "test.jpg").exists()


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_pagination_safety_break(
    vk_manager: VKManager, settings: Settings, capsys: pytest.CaptureFixture
):
    """
    Tests that the pagination loop in get_vk_wall breaks due to the safety limit.
    """
    await vk_manager.setup(settings)
    mock_token_route()

    # Mock the VK API to always return a page of posts for "all" filter
    mock_response_all: VKAPIResponseDict = {
        "response": {
            "count": 100,  # Indicate there are more posts
            "items": [
                {
                    "id": i,
                    "owner_id": -12345,
                    "from_id": -12345,
                    "text": f"Post {i}",
                    "date": 1700000000 + i,
                    "attachments": [],
                }
                for i in range(1, 101)
            ],
        }
    }
    # Mock the VK API to always return an empty page for "donut" filter
    mock_response_donut: VKAPIResponseDict = {"response": {"count": 0, "items": []}}

    def side_effect(request: httpx.Request):
        if request.url.params.get("filter") == "donut":
            return httpx.Response(json=cast(dict[str, object], mock_response_donut), status_code=200)
        if request.url.params.get("filter") == "all":
            return httpx.Response(json=cast(dict[str, object], mock_response_all), status_code=200)
        return httpx.Response(status_code=404)  # Should not happen in this test

    respx.get("https://api.vk.ru/method/wall.get").mock(side_effect=side_effect)

    page_size = 100
    last_post_id = 0  # Ensure the loop doesn't stop by finding an old post

    posts = await vk_manager.get_vk_wall("example", page_size=page_size, post_source="wall", last_post_id=last_post_id)

    # The safety break is at offset > 2000, which means 21 pages of 100 posts.
    # So, it should fetch 21 pages, resulting in 2100 posts.
    assert len(posts) == 2100

    # Check that the warning message was logged
    captured = capsys.readouterr()
    assert "Достигнут лимит пагинации (offset=2100)" in captured.out


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_link_attachment_without_description(vk_manager: VKManager, settings: Settings):
    """
    Tests that link attachments without description are handled correctly.
    This reproduces the bug where VK API returns link attachments with only 'url' field.
    """
    await vk_manager.setup(settings)
    mock_token_route()

    mock_response: VKAPIResponseDict = {
        "response": {
            "count": 1,
            "items": [
                {
                    "id": 123,
                    "owner_id": -12345,
                    "from_id": -12345,
                    "text": "Post with link",
                    "date": 1700000000,
                    "attachments": [
                        {
                            "type": "link",
                            "link": {
                                "title": "Example Link",
                                "url": "https://vk.ru/im",
                                # Note: no 'description' field - this is the bug scenario
                            },
                        }
                    ],
                }
            ],
        }
    }

    respx.get("https://api.vk.ru/method/wall.get").respond(json=cast(dict[str, object], mock_response))

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert posts[0].id == 123
    assert len(posts[0].attachments) == 1
    assert posts[0].attachments[0].link is not None
    assert posts[0].attachments[0].link.title == "Example Link"
    assert posts[0].attachments[0].link.description is None  # Should be None, not required


def wall_response(*texts: str) -> VKAPIResponseDict:
    return {
        "response": {
            "count": len(texts),
            "items": [
                {
                    "id": 123 + i,
                    "owner_id": -12345,
                    "from_id": -12345,
                    "text": text,
                    "date": 1700000000 + i,
                    "attachments": [],
                }
                for i, text in enumerate(texts)
            ],
        }
    }


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_uses_tokenist_token_for_donut_and_wall(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    token_route = mock_token_route()
    empty: VKAPIResponseDict = {"response": {"count": 0, "items": []}}
    vk_route = respx.get("https://api.vk.ru/method/wall.get").respond(json=cast(dict[str, object], empty))

    await vk_manager.get_vk_wall("example", page_size=5, post_source="donut", last_post_id=None)
    await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert token_route.call_count == 1
    assert vk_route.call_count == 2
    donut_params = vk_route.calls[0].request.url.params
    wall_params = vk_route.calls[1].request.url.params
    assert "access_token" not in donut_params
    assert donut_params["filter"] == "donut"
    assert vk_route.calls[0].request.headers["Authorization"] == "Bearer fetched-token"
    assert "access_token" not in wall_params
    assert wall_params["filter"] == "all"
    assert vk_route.calls[1].request.headers["Authorization"] == "Bearer fetched-token"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_reloads_token_once_on_error_code_5(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    token_route = mock_token_sequence("tok1", "tok2")
    vk_route = respx.get("https://api.vk.ru/method/wall.get").mock(
        side_effect=[
            httpx.Response(200, json={"error": {"error_code": 5, "error_msg": "Access denied"}}),
            httpx.Response(200, json=cast(dict[str, object], wall_response("Hello"))),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert posts[0].text == "Hello"
    assert token_route.call_count == 2
    assert vk_route.call_count == 2
    assert vk_route.calls[1].request.headers["Authorization"] == "Bearer tok2"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_reloads_token_once_on_http_401(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    token_route = mock_token_sequence("tok1", "tok2")
    vk_route = respx.get("https://api.vk.ru/method/wall.get").mock(
        side_effect=[
            httpx.Response(401, json={"error": {"error_code": 5, "error_msg": "Unauthorized"}}),
            httpx.Response(200, json=cast(dict[str, object], wall_response("Hello"))),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert posts[0].text == "Hello"
    assert token_route.call_count == 2
    assert vk_route.call_count == 2
    assert vk_route.calls[1].request.headers["Authorization"] == "Bearer tok2"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_auth_error_retried_only_once(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_token_sequence("tok1", "tok2")
    vk_route = respx.get("https://api.vk.ru/method/wall.get").mock(
        side_effect=[
            httpx.Response(200, json={"error": {"error_code": 5, "error_msg": "Access denied"}}),
            httpx.Response(200, json={"error": {"error_code": 5, "error_msg": "Access denied"}}),
        ]
    )

    with pytest.raises(VKApiError, match="Access denied"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert vk_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_http_401_retried_only_once(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mock_token_sequence("tok1", "tok2")
    vk_route = respx.get("https://api.vk.ru/method/wall.get").mock(
        side_effect=[httpx.Response(401), httpx.Response(401)]
    )

    with pytest.raises(VKApiError):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert vk_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_tokenist_auth_required_not_retried(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    token_route = respx.get("http://tokenist.test/token").respond(
        503, json={"status": "auth_required", "message": "login needed"}
    )
    vk_route = respx.get("https://api.vk.ru/method/wall.get").respond(
        json=cast(dict[str, object], wall_response("Hello"))
    )

    with pytest.raises(VKTokenistError, match="login needed"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert vk_route.call_count == 0
    assert token_route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_health_check_uses_tokenist_healthz(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    health_route = respx.get("http://tokenist.test/healthz").respond(json={"status": "ok"})
    vk_route = respx.get("https://api.vk.ru/method/wall.get")

    result = await vk_manager.health_check()

    assert result == {"status": "ok"}
    assert health_route.call_count == 1
    assert vk_route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_health_check_error_on_tokenist_unavailable(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    respx.get("http://tokenist.test/healthz").respond(503, json={"status": "unavailable", "message": "refresh failed"})

    result = await vk_manager.health_check()

    assert result["status"] == "error"
    assert "refresh failed" in result["message"]


@pytest.mark.asyncio
async def test_health_check_not_initialized(vk_manager: VKManager):
    result = await vk_manager.health_check()

    assert result["status"] == "error"


@pytest.mark.asyncio
async def test_shutdown_closes_tokenist_client(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    tokenist = vk_manager._token_client
    assert tokenist is not None

    await vk_manager.shutdown()

    assert tokenist._client.is_closed
    assert vk_manager._token_client is None


@pytest.mark.asyncio
async def test_should_retry_respects_tokenist_error_retryable(vk_manager: VKManager):
    retryable_state = MagicMock()
    retryable_state.outcome.exception.return_value = VKTokenistError("unavailable", retryable=True)
    non_retryable_state = MagicMock()
    non_retryable_state.outcome.exception.return_value = VKTokenistError("auth_required", retryable=False)

    assert await vk_manager._should_retry(retryable_state) is True
    assert await vk_manager._should_retry(non_retryable_state) is False


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_tokenist_bad_key_not_retried(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    token_route = respx.get("http://tokenist.test/token").respond(401, json={"error": "unauthorized"})
    vk_route = respx.get("https://api.vk.ru/method/wall.get").respond(
        json=cast(dict[str, object], wall_response("Hello"))
    )

    with pytest.raises(VKTokenistError, match="VK_TOKENIST_KEY"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert vk_route.call_count == 0
    assert token_route.call_count == 1


def flood_response(code: int = 9, message: str = "Flood control") -> dict[str, object]:
    return {"error": {"error_code": code, "error_msg": message}}


@pytest.mark.asyncio
async def test_update_config_applies_flood_config_without_restart(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=2, initial_delay_seconds=3, max_delay_seconds=7)
    )

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)

    mock_shutdown.assert_not_awaited()
    mock_setup.assert_not_awaited()
    assert vk_manager._flood_config.max_attempts == 2
    assert vk_manager._flood_config.initial_delay_seconds == 3
    assert vk_manager._flood_config.max_delay_seconds == 7


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_retries_flood_control_with_exponential_backoff(
    vk_manager: VKManager, settings: Settings, sleeps: list[float]
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=4, initial_delay_seconds=10, max_delay_seconds=25)
    )
    await vk_manager.setup(settings)
    mock_token_route()
    route = respx.get("https://api.vk.ru/method/wall.get").mock(
        side_effect=[
            httpx.Response(200, json=flood_response()),
            httpx.Response(200, json=flood_response()),
            httpx.Response(200, json=flood_response()),
            httpx.Response(200, json=cast(dict[str, object], wall_response("Hello"))),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert posts[0].text == "Hello"
    assert route.call_count == 4
    assert sleeps == [10.0, 20.0, 25.0]


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_raises_after_flood_control_attempts_exhausted(
    vk_manager: VKManager, settings: Settings, sleeps: list[float]
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=3, initial_delay_seconds=10, max_delay_seconds=100)
    )
    await vk_manager.setup(settings)
    mock_token_route()
    route = respx.get("https://api.vk.ru/method/wall.get").respond(json=flood_response())

    with pytest.raises(VKApiError, match="Flood control") as exc_info:
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert exc_info.value.code == 9
    assert route.call_count == 3
    assert sleeps == [10.0, 20.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [6, 29])
@respx.mock
async def test_get_vk_wall_retries_other_rate_limit_codes(
    vk_manager: VKManager, settings: Settings, sleeps: list[float], code: int
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=2, initial_delay_seconds=5, max_delay_seconds=10)
    )
    await vk_manager.setup(settings)
    mock_token_route()
    route = respx.get("https://api.vk.ru/method/wall.get").mock(
        side_effect=[
            httpx.Response(200, json=flood_response(code=code, message="Too many requests")),
            httpx.Response(200, json=cast(dict[str, object], wall_response("Hello"))),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert route.call_count == 2
    assert sleeps == [5.0]


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_does_not_retry_non_rate_limit_error(vk_manager: VKManager, settings: Settings):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=5, initial_delay_seconds=5, max_delay_seconds=10)
    )
    await vk_manager.setup(settings)
    mock_token_route()
    route = respx.get("https://api.vk.ru/method/wall.get").respond(json=flood_response(code=3, message="Access denied"))

    with pytest.raises(VKApiError, match="Access denied") as exc_info:
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert exc_info.value.code == 3
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_flood_control_backoff_stops_on_shutdown(settings: Settings):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=3, initial_delay_seconds=5, max_delay_seconds=10)
    )
    shutdown_event = asyncio.Event()
    sleeps: list[float] = []
    now = [1000.0]

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds
        shutdown_event.set()

    manager = VKManager(sleep=fake_sleep, now=lambda: now[0])
    manager.set_shutdown_event(shutdown_event)
    await manager.setup(settings)
    try:
        mock_token_route()
        route = respx.get("https://api.vk.ru/method/wall.get").respond(json=flood_response())

        with pytest.raises(asyncio.CancelledError):
            await manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

        assert route.call_count == 1
        assert sleeps == [5.0]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@respx.mock
async def test_vk_requests_are_paced(vk_manager: VKManager, settings: Settings, sleeps: list[float]):
    await vk_manager.setup(settings)
    mock_token_route()
    empty: VKAPIResponseDict = {"response": {"count": 0, "items": []}}
    route = respx.get("https://api.vk.ru/method/wall.get").respond(json=cast(dict[str, object], empty))

    await vk_manager.get_vk_wall("example", page_size=5, post_source="donut", last_post_id=None)
    await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert route.call_count == 2
    assert sleeps == [CALL_INTERVAL_SECONDS]
