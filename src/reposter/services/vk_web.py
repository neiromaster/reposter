"""VK web-session client: mints a web token from cookies and calls web.api.vk.ru."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

import httpx

from ..exceptions import VKApiError, VKSessionExpiredError
from ..utils.vk_cookies import VKCookieSource

VK_APP_ID = "6287487"
VK_API_VERSION = "5.289"
VK_LOGIN_URL = "https://login.vk.ru/?act=web_token"
VK_API_BASE = "https://web.api.vk.ru/method"
VK_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:141.0) Gecko/20100101 Firefox/141.0"
CALL_INTERVAL_SECONDS = 0.35
TOKEN_REFRESH_AHEAD_SECONDS = 60.0
AUTH_ERROR_CODES = frozenset({5, 1114, 1116, 1117})

_DEFAULT_EXPIRES_SECONDS = 3600.0
_ORIGIN = "https://vk.ru"
_REFERER = "https://vk.ru/"


class VKWebClient:
    """Calls VK web API methods with a short-lived token minted from cookies."""

    def __init__(
        self,
        source: VKCookieSource,
        *,
        now: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._source = source
        self._now = now
        self._sleep = sleep
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        self._lock = asyncio.Lock()
        self._token: str | None = None
        self._token_expiry: float = 0.0
        self._last_call: float | None = None

    async def close(self) -> None:
        await self._http.aclose()

    async def _post_locked(
        self,
        url: str,
        *,
        form: Mapping[str, str],
        headers: Mapping[str, str],
    ) -> httpx.Response:
        if self._last_call is not None:
            wait = CALL_INTERVAL_SECONDS - (self._now() - self._last_call)
            if wait > 0:
                await self._sleep(wait)
        self._last_call = self._now()
        return await self._http.post(url, data=dict(form), headers=dict(headers))

    async def _mint_locked(self) -> str:
        cookie_header = await self._source.get_cookie_header()
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": VK_USER_AGENT,
            "Cookie": cookie_header,
            "Origin": _ORIGIN,
            "Referer": _REFERER,
        }
        resp = await self._post_locked(
            VK_LOGIN_URL,
            form={"version": "1", "app_id": VK_APP_ID},
            headers=headers,
        )
        if resp.status_code in (401, 403):
            raise VKSessionExpiredError(f"VK отклонил сессию при минте web-токена (HTTP {resp.status_code})")
        resp.raise_for_status()

        try:
            raw: Any = resp.json()
        except ValueError as exc:
            raise httpx.DecodingError("VK: некорректный ответ при минте web-токена") from exc
        payload = cast(dict[str, Any], raw) if isinstance(raw, dict) else None
        data_raw = payload.get("data") if payload is not None else None
        data = cast(dict[str, Any], data_raw) if isinstance(data_raw, dict) else {}
        access_token = cast(object, data.get("access_token"))
        if payload is None or payload.get("type") != "okay" or not isinstance(access_token, str) or not access_token:
            raise VKSessionExpiredError("VK отклонил сессию при минте web-токена")

        expires = cast(object, data.get("expires"))
        expires_seconds = (
            float(expires) if isinstance(expires, (int, float)) and expires > 0 else _DEFAULT_EXPIRES_SECONDS
        )
        self._token = access_token
        self._token_expiry = self._now() + expires_seconds
        return access_token

    async def _ensure_token_locked(self, *, force: bool = False) -> str:
        if not force and self._token is not None and self._now() < self._token_expiry - TOKEN_REFRESH_AHEAD_SECONDS:
            return self._token
        return await self._mint_locked()

    async def _api_post_locked(self, method: str, params: Mapping[str, str] | None, token: str) -> tuple[str, Any]:
        form = dict(params or {})
        form["access_token"] = token
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": VK_USER_AGENT,
            "Origin": _ORIGIN,
            "Referer": _REFERER,
            "Authorization": f"Bearer {token}",
        }
        url = f"{VK_API_BASE}/{method}?v={VK_API_VERSION}&client_id={VK_APP_ID}"
        resp = await self._post_locked(url, form=form, headers=headers)
        if resp.status_code in (401, 403):
            return "auth", None
        resp.raise_for_status()
        try:
            raw: Any = resp.json()
        except ValueError as exc:
            raise httpx.DecodingError(f"{method}: некорректный ответ VK") from exc
        envelope = cast(dict[str, Any], raw) if isinstance(raw, dict) else None
        if envelope is None:
            raise VKApiError(f"{method}: некорректный ответ VK")
        error_raw = envelope.get("error")
        if isinstance(error_raw, dict):
            error = cast(dict[str, Any], error_raw)
            code = self._parse_error_code(cast(object, error.get("error_code")))
            if code is None:
                raise VKApiError(f"{method}: неизвестный ответ VK", code=None)
            message = str(error.get("error_msg", ""))
            if code in AUTH_ERROR_CODES:
                return "auth", None
            raise VKApiError(f"{method}: код {code}: {message}", code=code)
        return "ok", envelope.get("response")

    @staticmethod
    def _parse_error_code(value: object) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                return None
        return None

    async def _ensure_token_with_refresh_locked(self, force: bool, refreshed: bool) -> tuple[str, bool]:
        try:
            return await self._ensure_token_locked(force=force), refreshed
        except VKSessionExpiredError:
            if refreshed:
                raise
            await self._source.refresh()
            return await self._ensure_token_locked(force=True), True

    async def call(self, method: str, params: Mapping[str, str] | None = None) -> Any:
        """Calls a VK web API method and returns its ``response`` value."""
        async with self._lock:
            token, refreshed = await self._ensure_token_with_refresh_locked(False, False)
            outcome, data = await self._api_post_locked(method, params, token)
            if outcome == "auth":
                self._token = None
                token, refreshed = await self._ensure_token_with_refresh_locked(True, refreshed)
                outcome, data = await self._api_post_locked(method, params, token)
            if outcome == "auth" and not refreshed:
                self._token = None
                await self._source.refresh()
                refreshed = True
                token = await self._ensure_token_locked(force=True)
                outcome, data = await self._api_post_locked(method, params, token)
            if outcome == "auth":
                self._token = None
                raise VKSessionExpiredError(f"{method}: сессия VK истекла")
            return data

    async def health_check(self) -> dict[str, Any]:
        """Checks that a VK web token can be obtained from the cookies."""
        async with self._lock:
            try:
                await self._ensure_token_locked()
            except Exception as exc:
                self._token = None
                self._token_expiry = 0.0
                return {"status": "error", "message": str(exc)}
            return {"status": "ok"}
