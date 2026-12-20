from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, cast

import httpx
from pydantic import BaseModel, ValidationError

from ..exceptions import VKTokenistError


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _TokenResponse(BaseModel):
    access_token: str
    expires_at: datetime


class VKTokenistClient:
    def __init__(self, base_url: str, api_key: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0))
        self._lock = asyncio.Lock()
        self._access_token: str | None = None
        self._expires_at: datetime | None = None

    async def get_token(self, *, force: bool = False) -> str:
        async with self._lock:
            if (
                not force
                and self._access_token is not None
                and self._expires_at is not None
                and _utcnow() < self._expires_at
            ):
                return self._access_token
            return await self._fetch_token()

    async def _fetch_token(self) -> str:
        self._access_token = None
        self._expires_at = None
        try:
            resp = await self._client.get(
                f"{self._base_url}/token",
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except httpx.HTTPError as e:
            raise VKTokenistError(f"vk-tokenist request failed: {e}") from e

        if resp.status_code == 200:
            try:
                data = _TokenResponse.model_validate(resp.json())
            except (ValidationError, ValueError) as e:
                raise VKTokenistError(f"vk-tokenist returned invalid token response: {e}") from e
            if data.expires_at.tzinfo is None or data.expires_at.utcoffset() is None:
                raise VKTokenistError("vk-tokenist returned expires_at without timezone")
            self._access_token = data.access_token
            self._expires_at = data.expires_at
            return data.access_token

        if resp.status_code in (401, 403):
            raise VKTokenistError(
                f"vk-tokenist rejected VK_TOKENIST_KEY (HTTP {resp.status_code}); check VK_TOKENIST_KEY",
                retryable=False,
            )

        if resp.status_code == 503:
            status, message = self._parse_error(resp)
            raise VKTokenistError(
                f"vk-tokenist {status}: {message}",
                retryable=status != "auth_required",
            )

        raise VKTokenistError(f"vk-tokenist returned unexpected HTTP {resp.status_code}")

    @staticmethod
    def _parse_error(resp: httpx.Response) -> tuple[str, str]:
        try:
            raw: Any = resp.json()
        except ValueError:
            return "unknown", f"HTTP {resp.status_code}"
        if not isinstance(raw, dict):
            return "unknown", f"HTTP {resp.status_code}"
        data = cast(dict[str, Any], raw)
        status = str(data.get("status", "unknown"))
        message = str(data.get("message", f"HTTP {resp.status_code}"))
        return status, message

    async def health_check(self) -> dict[str, Any]:
        try:
            resp = await self._client.get(f"{self._base_url}/healthz")
        except Exception as e:
            return {"status": "error", "message": str(e)}

        if resp.status_code == 200:
            return {"status": "ok"}

        status, message = self._parse_error(resp)
        return {"status": "error", "message": f"{status}: {message}"}

    async def close(self) -> None:
        if not self._client.is_closed:
            await self._client.aclose()
