from __future__ import annotations

import asyncio
from asyncio import Event
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import TracebackType
from typing import Any, cast, final

import anyio
import httpx
from pydantic import HttpUrl
from tenacity import (
    RetryCallState,
    RetryError,
    retry,
    stop_after_attempt,
    wait_exponential,
)

from ..config.settings import FloodControlConfig, Settings
from ..exceptions import VK_RATE_LIMIT_ERROR_CODES, VKApiError, VKCookieError, VKSessionExpiredError
from ..interfaces.base_manager import BaseManager
from ..models import Post, WallGetResponse
from ..services.vk_web import VKWebClient
from ..utils.async_utils import sleep_cancelable
from ..utils.log import log
from ..utils.vk_cookies import VKCookieSource, build_vk_cookie_source


class VKManager(BaseManager):
    def __init__(self, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        super().__init__()
        self._initialized: bool = False
        self._cookie_source: VKCookieSource | None = None
        self._web_client: VKWebClient | None = None
        self._cookie_config: tuple[object, ...] | None = None
        self._client: httpx.AsyncClient | None = None
        self._sleep = sleep
        self._flood_config = FloodControlConfig()

    def set_shutdown_event(self, event: Event) -> None:
        """Sets the shutdown event from the AppManager."""
        super().set_shutdown_event(event)

    @staticmethod
    def _cookie_config_snapshot(settings: Settings) -> tuple[object, ...]:
        downloader = settings.downloader
        return (
            downloader.cookies_from_browser,
            downloader.browser,
            downloader.cookies_via_ssh.model_dump(),
            downloader.browser_restart_wait_seconds,
        )

    async def setup(self, settings: Settings) -> None:
        """Initializes the VK user manager and the HTTP client."""
        if self._initialized:
            log("🌐 [VK] Клиент уже запущен. Перезапуск...", indent=1)
            await self.shutdown()

        log("🌐 [VK] Запуск...", indent=1)

        self._cookie_source = build_vk_cookie_source(settings.downloader)
        self._web_client = VKWebClient(self._cookie_source)
        self._cookie_config = self._cookie_config_snapshot(settings)
        self._flood_config = settings.app.flood_control.model_copy(deep=True)

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            http2=True,
            headers={"User-Agent": "Reposter/1.0"},
            follow_redirects=True,
        )
        self._initialized = True
        log("🌐 [VK] Готов к работе.", indent=1)

    async def update_config(self, settings: Settings) -> None:
        """Handles configuration updates."""
        if not self._initialized:
            await self.setup(settings)
            return

        self._flood_config = settings.app.flood_control.model_copy(deep=True)

        if self._cookie_config == self._cookie_config_snapshot(settings):
            log("🌐 [VK] Конфигурация обновлена, без изменений.", indent=1)
            return

        log("🌐 [VK] Конфигурация изменилась, перезапуск...", indent=1)
        try:
            build_vk_cookie_source(settings.downloader)
        except Exception as e:
            log(
                f"⚠️ [VK] Не удалось применить новую конфигурацию кук: {e}. Оставляю прежнюю.",
                indent=1,
            )
            return
        await self.shutdown()
        await self.setup(settings)

    async def shutdown(self) -> None:
        """Initiates shutdown and closes the client."""
        if not self._initialized:
            return
        log("🌐 [VK] Завершение работы...", indent=1)
        if self._web_client is not None:
            await self._web_client.close()
            self._web_client = None
        self._cookie_source = None
        self._cookie_config = None
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._initialized = False
        log("🌐 [VK] Остановлен.", indent=1)

    async def __aenter__(self) -> VKManager:
        """Enter the async context manager."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Exit the async context manager and shutdown the client."""
        await self.shutdown()

    @final
    async def _should_retry(self, retry_state: RetryCallState) -> bool:
        """Return True if the exception is retryable and shutdown is not requested."""
        if self._shutdown_event and self._shutdown_event.is_set():
            return False

        if not retry_state.outcome:
            return False
        exc = retry_state.outcome.exception()

        if isinstance(exc, (VKApiError, VKSessionExpiredError)):
            return False

        if isinstance(exc, VKCookieError):
            return exc.retryable

        if isinstance(exc, asyncio.CancelledError):
            return False
        return isinstance(exc, (httpx.RequestError | httpx.HTTPStatusError | RuntimeError))

    @final
    async def _before_sleep(self, retry_state: RetryCallState) -> None:
        """Log before sleeping."""
        if retry_state.outcome and retry_state.next_action:
            log(
                f"❌ [VK] Ошибка: {retry_state.outcome.exception()}. "
                f"Повтор через {retry_state.next_action.sleep:.2f} c...",
                indent=1,
            )

    async def _call_vk(self, method: str, params: dict[str, Any]) -> Any:
        """Calls a VK API method, backing off exponentially on rate-limit/flood-control errors."""
        if self._web_client is None:
            raise RuntimeError("Client not initialized. Call setup() first.")

        flood_config = self._flood_config
        attempt = 1
        while True:
            try:
                return await self._web_client.call(method, params)
            except VKApiError as exc:
                if exc.code not in VK_RATE_LIMIT_ERROR_CODES:
                    raise
                if self._shutdown_event and self._shutdown_event.is_set():
                    raise asyncio.CancelledError("Shutdown requested") from exc
                if attempt >= flood_config.max_attempts:
                    log(
                        f"❌ [VK] {method}: запрос не выполнен после {attempt} попыток "
                        f"из-за ограничения запросов VK: {exc}",
                        indent=1,
                    )
                    raise
                delay = min(
                    flood_config.initial_delay_seconds * (2 ** (attempt - 1)),
                    flood_config.max_delay_seconds,
                )
                log(
                    f"⏳ [VK] {method}: {exc}. Ограничение запросов VK — жду {delay:.2f} c "
                    f"(попытка {attempt + 1}/{flood_config.max_attempts})...",
                    indent=1,
                )
                await sleep_cancelable(delay, shutdown_event=self._shutdown_event, sleep=self._sleep)
                self._check_shutdown()
                attempt += 1

    async def download_file(self, url: HttpUrl, download_path: Path) -> Path | None:
        """Downloads a file from a given URL with retries and saves it."""

        @retry(
            wait=wait_exponential(multiplier=2, min=2, max=10),
            stop=stop_after_attempt(3),
            retry=self._should_retry,
            before_sleep=self._before_sleep,
            retry_error_cls=RetryError,
        )
        async def _download() -> Path | None:
            if self._client is None:
                raise RuntimeError("Client not initialized. Call setup() first.")
            if not url.path or url.path == "/":
                log(f"⚠️ [VK] URL не содержит пути для сохранения: {url}", indent=1)
                return None

            save_path = download_path / Path(url.path).name
            save_path.parent.mkdir(exist_ok=True, parents=True)

            try:
                async with self._client.stream("GET", str(url)) as resp:
                    resp.raise_for_status()
                    async with await anyio.open_file(save_path, "wb") as f:
                        async for chunk in resp.aiter_bytes():
                            self._check_shutdown()
                            await f.write(chunk)
                log(f"✅ [VK] Файл сохранён: {save_path.name}", indent=5)
                return save_path

            except asyncio.CancelledError:
                if save_path.exists():
                    save_path.unlink()
                log("⏹️ [VK] Загрузка файла прервана.", indent=1)
                raise

            except Exception:
                if save_path.exists():
                    save_path.unlink()
                raise

        return await _download()

    async def health_check(self) -> dict[str, Any]:
        """Checks that a VK web token can be minted from the configured cookies."""
        if not self._initialized or self._web_client is None:
            return {"status": "error", "message": "VKManager not initialized"}

        log("🩺 [VK] Проверка состояния VK web-сессии...", indent=1)
        try:
            result = await self._web_client.health_check()
        except Exception as e:
            log(f"🩺 [VK] Ошибка: {e}", indent=1)
            return {"status": "error", "message": str(e)}

        if result.get("status") == "ok":
            log("🩺 [VK] OK", indent=1)
        else:
            log(f"🩺 [VK] Ошибка: {result.get('message')}", indent=1)
        return result

    async def _resolve_owner_id(self, domain: str) -> int:
        """Resolves a VK domain to a wall owner_id (negative for groups)."""

        @retry(
            wait=wait_exponential(multiplier=2, min=2, max=10),
            stop=stop_after_attempt(3),
            retry=self._should_retry,
            before_sleep=self._before_sleep,
            retry_error_cls=RetryError,
        )
        async def _resolve() -> int:
            if self._web_client is None:
                raise RuntimeError("Client not initialized. Call setup() first.")

            raw_domain = domain.strip()
            if raw_domain.startswith("@"):
                raw_domain = raw_domain[1:]

            try:
                numeric = int(raw_domain)
            except ValueError:
                pass
            else:
                return numeric if numeric < 0 else -numeric

            response = await self._call_vk(
                "utils.resolveScreenName",
                {"screen_name": raw_domain},
            )
            if not isinstance(response, dict):
                raise VKApiError(f"utils.resolveScreenName({raw_domain}): пустой ответ")
            data = cast(dict[str, Any], response)
            object_id = data.get("object_id")
            object_type = data.get("type")
            if not isinstance(object_id, int) or isinstance(object_id, bool) or not isinstance(object_type, str):
                raise VKApiError(f"utils.resolveScreenName({raw_domain}): пустой ответ")
            if object_type == "group":
                return -object_id
            if object_type == "user":
                return object_id
            raise VKApiError(f"utils.resolveScreenName({raw_domain}): неожиданный тип {object_type}")

        return await _resolve()

    async def _request_wall_page(self, owner_id: int, params: dict[str, Any]) -> Any:
        """Requests one wall.get page through the web-session client."""
        if self._web_client is None:
            raise RuntimeError("Client not initialized. Call setup() first.")
        form = {**{str(key): str(value) for key, value in params.items()}, "owner_id": str(owner_id)}
        return await self._call_vk("wall.get", form)

    async def get_vk_wall(self, domain: str, page_size: int, post_source: str, last_post_id: int | None) -> list[Post]:
        """Requests posts from a VK wall (or Donut) with retry and cancellation."""
        owner_id = await self._resolve_owner_id(domain)

        @retry(
            wait=wait_exponential(multiplier=2, min=2, max=10),
            stop=stop_after_attempt(3),
            retry=self._should_retry,
            before_sleep=self._before_sleep,
            retry_error_cls=RetryError,
        )
        async def _get_wall_posts_page(params: dict[str, Any]) -> list[Post]:
            response_data = await self._request_wall_page(owner_id, params)
            if not response_data:
                raise ValueError("VK API response is empty or invalid.")

            return WallGetResponse.model_validate(response_data).items

        async def _get_all_new_posts(base_params: dict[str, Any]) -> list[Post]:
            all_new_posts: list[Post] = []
            offset = 0
            while True:
                self._check_shutdown()
                params = {**base_params, "offset": offset, "count": page_size}
                page_posts = await _get_wall_posts_page(params)

                if not page_posts:
                    break

                if last_post_id is None:
                    all_new_posts.extend(page_posts)
                    break

                found_old_post = False
                for post in page_posts:
                    if post.id <= last_post_id:
                        found_old_post = True
                    else:
                        all_new_posts.append(post)

                if found_old_post:
                    break

                offset += page_size

                if offset > 2000:
                    log(
                        f"⚠️ [VK] Достигнут лимит пагинации ({offset=}). Прерываю, чтобы избежать бесконечного цикла.",
                        indent=1,
                    )
                    break

            return [post for post in all_new_posts if last_post_id is None or post.id > last_post_id]

        if post_source == "donut":
            log(f"🔍 [VK] Собираю посты из VK Donut: {domain}...", indent=1)
            params = {"filter": "donut"}
            return await _get_all_new_posts(params)

        # post_source == "wall"
        log(f"🔍 [VK] Собираю посты со стены (с фильтрацией Donut): {domain}...", indent=1)
        params = {"filter": "all"}
        all_posts = await _get_all_new_posts(params)
        return [post for post in all_posts if not (post.donut and post.donut.is_donut)]
