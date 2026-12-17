"""VK cookie sources for the web session: header building and local Firefox."""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from ..config.settings import DownloaderConfig
from ..exceptions import VKCookieError, VKSessionExpiredError
from .browser import resolve_default_firefox_profile, resolve_firefox_profile
from .browser_restart import restart_browser
from .ssh_cookies import CookieRow


def is_vk_host(host: str) -> bool:
    """True for vk.ru/vk.com and their subdomains (leading dot stripped)."""
    normalized = host.removeprefix(".")
    return (
        normalized == "vk.ru"
        or normalized.endswith(".vk.ru")
        or normalized == "vk.com"
        or normalized.endswith(".vk.com")
    )


def build_vk_cookie_header(rows: Iterable[CookieRow]) -> str:
    """Builds the VK ``Cookie`` header from cookie rows; requires ``remixsid``."""
    pairs: list[str] = []
    has_remixsid = False
    for row in rows:
        if not is_vk_host(row.host):
            continue
        if row.name == "remixsid":
            has_remixsid = True
        pairs.append(f"{row.name}={row.value}")
    if not has_remixsid:
        raise VKSessionExpiredError("в куках Firefox нет remixsid — войдите в VK в профиле Firefox")
    return "; ".join(pairs)


class VKCookieSource(Protocol):
    """Provides a fresh VK Cookie header and can refresh the underlying browser."""

    async def get_cookie_header(self) -> str: ...

    async def refresh(self) -> None: ...


def _read_profile_cookies(profile_path: Path) -> list[CookieRow]:
    """Reads unexpired cookies from a copy of the profile's cookies.sqlite."""
    db_path = profile_path / "cookies.sqlite"
    if not db_path.is_file():
        raise VKCookieError(f"Не найден файл cookies.sqlite в профиле Firefox {profile_path}", retryable=False)

    temp_dir = Path(tempfile.mkdtemp(prefix="reposter-vk-cookies-"))
    try:
        try:
            for name in ("cookies.sqlite", "cookies.sqlite-wal", "cookies.sqlite-shm"):
                source = profile_path / name
                if not source.is_file():
                    continue
                target = temp_dir / name
                shutil.copyfile(source, target)
                os.chmod(target, 0o600)
        except OSError as e:
            raise VKCookieError(f"Не удалось скопировать cookies.sqlite: {e}", retryable=True) from e

        try:
            connection = sqlite3.connect(temp_dir / "cookies.sqlite")
            try:
                rows = connection.execute(
                    "SELECT host, path, isSecure, isHttpOnly, expiry, name, value FROM moz_cookies "
                    "WHERE expiry = 0 OR expiry > ? ORDER BY id",
                    (int(time.time()),),
                ).fetchall()
            finally:
                connection.close()
        except sqlite3.Error as e:
            raise VKCookieError(f"Не удалось прочитать cookies.sqlite: {e}", retryable=True) from e

        return [
            CookieRow(
                host=row[0],
                path=row[1],
                secure=bool(row[2]),
                http_only=bool(row[3]),
                expiry=row[4],
                name=row[5],
                value=row[6],
            )
            for row in rows
        ]
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


class LocalFirefoxCookies:
    """Reads VK cookies from the local Firefox profile configured for downloader."""

    def __init__(self, config: DownloaderConfig) -> None:
        self._config = config

    async def get_cookie_header(self) -> str:
        spec = self._config.cookie_spec
        if spec.browser != "firefox":
            raise VKCookieError(
                "Для VK нужны куки Firefox (cookies_from_browser: firefox:<профиль>)",
                retryable=False,
            )
        if spec.profile is not None:
            resolved = resolve_firefox_profile(spec.profile)
        else:
            resolved = resolve_default_firefox_profile()
        if resolved is None:
            raise VKCookieError(f"Профиль Firefox {spec.profile!r} не найден в profiles.ini", retryable=False)

        rows = await asyncio.to_thread(_read_profile_cookies, resolved.path)
        return build_vk_cookie_header(rows)

    async def refresh(self) -> None:
        await restart_browser(self._config)
