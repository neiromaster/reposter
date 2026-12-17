# type: ignore[reportPrivateUsage]
import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qsl

import httpx
import pytest
import respx
import tenacity
from pydantic import HttpUrl

from src.reposter.config.settings import (
    AppConfig,
    CookiesViaSshConfig,
    DownloaderConfig,
    FloodControlConfig,
    Settings,
)
from src.reposter.exceptions import VKApiError, VKCookieError, VKSessionExpiredError
from src.reposter.managers.vk_manager import VKManager
from src.reposter.models import Post

MINT_URL = "https://login.vk.ru/?act=web_token"
API_BASE = "https://web.api.vk.ru/method"
RESOLVE_URL = f"{API_BASE}/utils.resolveScreenName"
WALL_URL = f"{API_BASE}/wall.get"


class FakeCookieSource:
    def __init__(self) -> None:
        self.refresh_calls = 0

    async def get_cookie_header(self) -> str:
        return "remixsid=test-cookie"

    async def refresh(self) -> None:
        self.refresh_calls += 1


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    mock_settings = MagicMock(spec=Settings)
    mock_settings.app = AppConfig()
    mock_settings.downloader = DownloaderConfig(
        cookies_from_browser="firefox:default-release-1",
        output_path=tmp_path / "downloads",
    )
    return mock_settings


@pytest.fixture
def cookie_source() -> FakeCookieSource:
    return FakeCookieSource()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
async def vk_manager(cookie_source: FakeCookieSource, sleeps: list[float]) -> AsyncGenerator[VKManager, None]:
    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    manager = VKManager(sleep=fake_sleep)
    manager.set_shutdown_event(asyncio.Event())
    with patch("src.reposter.managers.vk_manager.build_vk_cookie_source", return_value=cookie_source):
        yield manager
        if manager._initialized:
            await manager.shutdown()


def request_at(route: respx.Route, index: int = 0) -> httpx.Request:
    return cast(httpx.Request, route.calls[index].request)  # type: ignore[reportUnknownMemberType]


def form_of(request: httpx.Request) -> dict[str, str]:
    return dict(parse_qsl(request.content.decode()))


def mint_route(token: str = "web-token", expires: int = 3600) -> respx.Route:
    return respx.post(MINT_URL).respond(
        json={"type": "okay", "data": {"access_token": token, "expires": expires, "user_id": 1}}
    )


def resolve_route(object_id: int = 12345, object_type: str = "group") -> respx.Route:
    return respx.post(RESOLVE_URL).respond(json={"response": {"object_id": object_id, "type": object_type}})


def wall_route(items: list[dict[str, Any]] | None = None, count: int | None = None) -> respx.Route:
    payload_items = items or []
    return respx.post(WALL_URL).respond(
        json={"response": {"count": len(payload_items) if count is None else count, "items": payload_items}}
    )


def flood_response(code: int = 9, message: str = "Flood control") -> httpx.Response:
    return httpx.Response(200, json={"error": {"error_code": code, "error_msg": message}})


def post_item(post_id: int, text: str = "Hello", *, is_donut: bool = False) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": post_id,
        "owner_id": -12345,
        "from_id": -12345,
        "text": text,
        "date": 1700000000 + post_id,
        "attachments": [],
    }
    if is_donut:
        item["donut"] = {"is_donut": True}
    return item


@pytest.mark.asyncio
async def test_setup_initializes_clients(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)

    old_web_client = vk_manager._web_client
    old_client = vk_manager._client
    assert old_web_client is not None
    assert old_client is not None
    assert vk_manager._initialized

    await vk_manager.setup(settings)

    assert vk_manager._web_client is not None
    assert vk_manager._client is not None
    assert vk_manager._web_client is not old_web_client
    assert vk_manager._client is not old_client


@pytest.mark.asyncio
async def test_update_config_calls_setup_if_not_initialized(vk_manager: VKManager, settings: Settings):
    with patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup:
        await vk_manager.update_config(settings)
        mock_setup.assert_awaited_once_with(settings)


@pytest.mark.asyncio
async def test_update_config_does_nothing_if_cookie_config_same(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_not_awaited()
        mock_setup.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_config_restarts_if_cookies_from_browser_changed(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    settings.downloader.cookies_from_browser = "firefox:other"

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_awaited_once()
        mock_setup.assert_awaited_once_with(settings)


@pytest.mark.asyncio
async def test_update_config_restarts_if_ssh_changed(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    settings.downloader.cookies_via_ssh = CookiesViaSshConfig(
        enabled=True, host="192.0.2.10", user="vasya", profile="default-release"
    )

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_awaited_once()
        mock_setup.assert_awaited_once_with(settings)


@pytest.mark.asyncio
async def test_update_config_restarts_if_restart_wait_changed(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    settings.downloader.browser_restart_wait_seconds = 99

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_awaited_once()
        mock_setup.assert_awaited_once_with(settings)


@pytest.mark.asyncio
async def test_update_config_applies_flood_config_without_restart(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    old_web_client = vk_manager._web_client
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=2, initial_delay_seconds=1.0, max_delay_seconds=1.0)
    )

    with (
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_not_awaited()
        mock_setup.assert_not_awaited()

    assert vk_manager._flood_config.max_attempts == 2
    assert vk_manager._flood_config.initial_delay_seconds == 1.0
    assert vk_manager._web_client is old_web_client


@pytest.mark.asyncio
async def test_update_config_invalid_cookie_spec_keeps_old_client(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    old_web_client = vk_manager._web_client
    old_cookie_source = vk_manager._cookie_source
    settings.downloader.cookies_from_browser = "chrome:Default"

    with (
        patch(
            "src.reposter.managers.vk_manager.build_vk_cookie_source",
            side_effect=VKCookieError("Для VK нужны куки Firefox", retryable=False),
        ),
        patch.object(vk_manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
        patch.object(vk_manager, "setup", new_callable=AsyncMock) as mock_setup,
    ):
        await vk_manager.update_config(settings)
        mock_shutdown.assert_not_awaited()
        mock_setup.assert_not_awaited()

    assert vk_manager._initialized
    assert vk_manager._web_client is old_web_client
    assert vk_manager._cookie_source is old_cookie_source


@pytest.mark.asyncio
async def test_shutdown_closes_clients(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    web_client = vk_manager._web_client
    download_client = vk_manager._client
    assert web_client is not None
    assert download_client is not None

    await vk_manager.shutdown()

    assert not vk_manager._initialized
    assert vk_manager._web_client is None
    assert web_client._http.is_closed
    assert download_client.is_closed


@pytest.mark.asyncio
async def test_should_retry_shutdown_and_cancelled(vk_manager: VKManager):
    retry_state = MagicMock()
    retry_state.outcome.exception.return_value = httpx.RequestError("mock")
    cast(asyncio.Event, vk_manager._shutdown_event).set()
    assert await vk_manager._should_retry(retry_state) is False

    retry_state.outcome.exception.return_value = asyncio.CancelledError()
    assert await vk_manager._should_retry(retry_state) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (VKApiError("api"), False),
        (VKSessionExpiredError("expired"), False),
        (VKCookieError("config", retryable=False), False),
        (VKCookieError("ssh", retryable=True), True),
        (httpx.RequestError("net"), True),
        (RuntimeError("runtime"), True),
    ],
)
async def test_should_retry_classifies_exceptions(vk_manager: VKManager, exception: Exception, expected: bool):
    retry_state = MagicMock()
    retry_state.outcome.exception.return_value = exception
    assert await vk_manager._should_retry(retry_state) is expected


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
    url = HttpUrl("https://example.com/")
    assert await vk_manager.download_file(url, tmp_path) is None


@pytest.mark.asyncio
@respx.mock
async def test_download_file_interrupted(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)
    url = HttpUrl("https://example.com/test.jpg")

    async def _streaming_side_effect(*args: object, **kwargs: object):
        raise asyncio.CancelledError("Simulated cancellation")

    route = respx.get(str(url))
    route.mock(side_effect=_streaming_side_effect)

    with pytest.raises(asyncio.CancelledError):
        await vk_manager.download_file(url, tmp_path)
    assert not (tmp_path / "test.jpg").exists()


@pytest.mark.asyncio
@respx.mock
async def test_download_file_http_error_triggers_retry(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)
    url = HttpUrl("https://example.com/test.jpg")
    route = respx.get(str(url))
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
async def test_download_file_generic_exception(vk_manager: VKManager, settings: Settings, tmp_path: Path):
    await vk_manager.setup(settings)
    url = HttpUrl("https://example.com/test.jpg")

    async def _streaming_side_effect(*args: object, **kwargs: object):
        raise RuntimeError("Simulated generic error")

    respx.get(str(url)).mock(side_effect=_streaming_side_effect)
    with pytest.raises(tenacity.RetryError):
        await vk_manager.download_file(url, tmp_path)
    assert not (tmp_path / "test.jpg").exists()


@pytest.mark.asyncio
async def test_get_vk_wall_not_initialized(vk_manager: VKManager):
    with pytest.raises(tenacity.RetryError):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_success(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint = mint_route()
    resolve = resolve_route()
    wall = wall_route([post_item(123, "Hello world")])

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert len(posts) == 1
    assert isinstance(posts[0], Post)
    assert posts[0].text == "Hello world"
    assert mint.call_count == 1
    assert resolve.call_count == 1
    assert form_of(request_at(resolve)) == {"screen_name": "example", "access_token": "web-token"}
    wall_req = request_at(wall)
    wall_form = form_of(wall_req)
    assert wall_form["owner_id"] == "-12345"
    assert wall_form["filter"] == "all"
    assert wall_form["count"] == "5"
    assert wall_form["offset"] == "0"
    assert "domain" not in wall_form
    assert wall_req.headers["Authorization"] == "Bearer web-token"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_donut_filter(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = wall_route([])

    await vk_manager.get_vk_wall("example", page_size=5, post_source="donut", last_post_id=None)

    assert form_of(request_at(wall))["filter"] == "donut"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_filters_donut_posts_in_wall_source(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall_route([post_item(1, "Regular"), post_item(2, "Donut", is_donut=True)])

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert [post.id for post in posts] == [1]
    assert posts[0].text == "Regular"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_numeric_positive_domain(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    wall = wall_route([])

    await vk_manager.get_vk_wall("12345", page_size=5, post_source="wall", last_post_id=None)

    assert form_of(request_at(wall))["owner_id"] == "-12345"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_numeric_negative_domain(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    wall = wall_route([])

    await vk_manager.get_vk_wall("-12345", page_size=5, post_source="wall", last_post_id=None)

    assert form_of(request_at(wall))["owner_id"] == "-12345"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_strips_at_sign_in_domain(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve = resolve_route()
    wall_route([])

    await vk_manager.get_vk_wall("@example", page_size=5, post_source="wall", last_post_id=None)

    assert form_of(request_at(resolve))["screen_name"] == "example"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_user_domain_uses_positive_owner_id(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route(object_id=777, object_type="user")
    wall = wall_route([])

    await vk_manager.get_vk_wall("durov", page_size=5, post_source="wall", last_post_id=None)

    assert form_of(request_at(wall))["owner_id"] == "777"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_unexpected_resolve_type_raises(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route(object_type="event")
    wall = wall_route([])

    with pytest.raises(VKApiError, match="неожиданный тип"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)
    assert wall.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_empty_resolve_response_raises(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    respx.post(RESOLVE_URL).respond(json={"response": []})
    wall = wall_route([])

    with pytest.raises(VKApiError, match="пустой ответ"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)
    assert wall.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_pagination_stops_at_last_post_id(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    page1 = httpx.Response(200, json={"response": {"count": 4, "items": [post_item(105), post_item(104)]}})
    page2 = httpx.Response(200, json={"response": {"count": 4, "items": [post_item(103), post_item(102)]}})
    wall = respx.post(WALL_URL).mock(side_effect=[page1, page2])

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=103)

    assert [post.id for post in posts] == [105, 104]
    assert wall.call_count == 2
    assert form_of(request_at(wall, 0))["offset"] == "0"
    assert form_of(request_at(wall, 1))["offset"] == "5"


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_pagination_safety_break(
    vk_manager: VKManager, settings: Settings, capsys: pytest.CaptureFixture[str]
):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    items = [post_item(i) for i in range(1, 101)]
    wall = wall_route(items, count=100)

    posts = await vk_manager.get_vk_wall("example", page_size=100, post_source="wall", last_post_id=0)

    assert len(posts) == 2100
    assert wall.call_count == 21
    captured = capsys.readouterr()
    assert "Достигнут лимит пагинации (offset=2100)" in captured.out


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_empty_response_raises(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).respond(json={})

    with pytest.raises(ValueError, match="VK API response is empty or invalid"):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)
    assert wall.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_retries_non_json_response(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).mock(
        side_effect=[
            httpx.Response(200, text="<html>anti-ddos</html>"),
            httpx.Response(200, json={"response": {"count": 1, "items": [post_item(1)]}}),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert [post.id for post in posts] == [1]
    assert wall.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_api_error_not_retried(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).respond(json={"error": {"error_code": 15, "error_msg": "Access denied"}})

    with pytest.raises(VKApiError, match="Access denied") as exc_info:
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert exc_info.value.code == 15
    assert wall.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_retries_flood_control_with_exponential_backoff(
    vk_manager: VKManager, settings: Settings, sleeps: list[float]
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=4, initial_delay_seconds=10.0, max_delay_seconds=25.0)
    )
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).mock(
        side_effect=[
            flood_response(),
            flood_response(),
            flood_response(),
            httpx.Response(200, json={"response": {"count": 1, "items": [post_item(1)]}}),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert [post.id for post in posts] == [1]
    assert wall.call_count == 4
    assert sleeps == [10.0, 20.0, 25.0]


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_retries_flood_control_on_resolve(
    vk_manager: VKManager, settings: Settings, sleeps: list[float]
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=2, initial_delay_seconds=12.0, max_delay_seconds=12.0)
    )
    await vk_manager.setup(settings)
    mint_route()
    resolve = respx.post(RESOLVE_URL).mock(
        side_effect=[
            flood_response(),
            httpx.Response(200, json={"response": {"object_id": 12345, "type": "group"}}),
        ]
    )
    wall_route([])

    await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert resolve.call_count == 2
    assert sleeps == [12.0]


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_flood_control_exhausted_raises_vk_api_error(
    vk_manager: VKManager, settings: Settings, sleeps: list[float]
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=3, initial_delay_seconds=10.0, max_delay_seconds=20.0)
    )
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).respond(json={"error": {"error_code": 9, "error_msg": "Flood control"}})

    with pytest.raises(VKApiError, match="Flood control") as exc_info:
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert exc_info.value.code == 9
    assert wall.call_count == 3
    assert sleeps == [10.0, 20.0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "message"),
    [
        (6, "Too many requests per second"),
        (29, "Rate limit reached"),
    ],
)
@respx.mock
async def test_get_vk_wall_retries_other_rate_limit_codes(
    vk_manager: VKManager,
    settings: Settings,
    sleeps: list[float],
    code: int,
    message: str,
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=2, initial_delay_seconds=1.0, max_delay_seconds=1.0)
    )
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).mock(
        side_effect=[
            flood_response(code, message),
            httpx.Response(200, json={"response": {"count": 1, "items": [post_item(1)]}}),
        ]
    )

    posts = await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert [post.id for post in posts] == [1]
    assert wall.call_count == 2
    assert sleeps == [1.0]


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_flood_retry_stops_on_shutdown(
    vk_manager: VKManager, settings: Settings, sleeps: list[float]
):
    settings.app = AppConfig(
        flood_control=FloodControlConfig(max_attempts=3, initial_delay_seconds=5.0, max_delay_seconds=5.0)
    )
    shutdown_event = cast(asyncio.Event, vk_manager._shutdown_event)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        shutdown_event.set()

    vk_manager._sleep = fake_sleep
    await vk_manager.setup(settings)
    mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).respond(json={"error": {"error_code": 9, "error_msg": "Flood control"}})

    with pytest.raises(asyncio.CancelledError):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert wall.call_count == 1
    assert sleeps == [5.0]


@pytest.mark.asyncio
@respx.mock
async def test_get_vk_wall_session_expired_not_retried(
    vk_manager: VKManager, settings: Settings, cookie_source: FakeCookieSource
):
    await vk_manager.setup(settings)
    mint = mint_route()
    resolve_route()
    wall = respx.post(WALL_URL).respond(json={"error": {"error_code": 5, "error_msg": "Access denied"}})

    with pytest.raises(VKSessionExpiredError):
        await vk_manager.get_vk_wall("example", page_size=5, post_source="wall", last_post_id=None)

    assert cookie_source.refresh_calls == 1
    assert mint.call_count == 3
    assert wall.call_count == 3


@pytest.mark.asyncio
async def test_health_check_delegates_to_web_client(vk_manager: VKManager, settings: Settings):
    await vk_manager.setup(settings)
    assert vk_manager._web_client is not None
    with patch.object(vk_manager._web_client, "health_check", new_callable=AsyncMock) as mock_health:
        mock_health.return_value = {"status": "ok"}
        result = await vk_manager.health_check()
    assert result == {"status": "ok"}
    mock_health.assert_awaited_once()


@pytest.mark.asyncio
async def test_health_check_not_initialized(vk_manager: VKManager):
    result = await vk_manager.health_check()
    assert result["status"] == "error"


@pytest.mark.asyncio
async def test_async_with_support(settings: Settings):
    manager = VKManager()
    with (
        patch("src.reposter.managers.vk_manager.build_vk_cookie_source", return_value=FakeCookieSource()),
        patch.object(manager, "shutdown", new_callable=AsyncMock) as mock_shutdown,
    ):
        async with manager as mgr:
            await mgr.setup(settings)
            assert mgr is manager
            assert mgr._initialized
    mock_shutdown.assert_awaited_once()
