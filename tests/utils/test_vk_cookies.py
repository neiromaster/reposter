import sqlite3
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from src.reposter.config.settings import CookiesViaSshConfig, DownloaderConfig
from src.reposter.exceptions import VKCookieError, VKSessionExpiredError
from src.reposter.utils import browser as browser_module
from src.reposter.utils import vk_cookies as vk_cookies_module
from src.reposter.utils.browser import ResolvedFirefoxProfile
from src.reposter.utils.ssh_cookies import CookieFetchError, CookieRow
from src.reposter.utils.vk_cookies import (
    LocalFirefoxCookies,
    SshCookieSource,
    build_vk_cookie_header,
    build_vk_cookie_source,
    is_vk_host,
)


def make_row(
    host: str,
    name: str,
    value: str,
    *,
    path: str = "/",
    secure: bool = True,
    http_only: bool = True,
    expiry: int = 0,
) -> CookieRow:
    return CookieRow(host=host, path=path, secure=secure, http_only=http_only, expiry=expiry, name=name, value=value)


def create_cookie_db(profile_dir: Path) -> Path:
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "cookies.sqlite"
    now = int(time.time())
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "CREATE TABLE moz_cookies ("
            "id INTEGER PRIMARY KEY, host TEXT, path TEXT, isSecure INTEGER, isHttpOnly INTEGER, "
            "expiry INTEGER, name TEXT, value TEXT)"
        )
        rows = [
            (".vk.ru", "/", 1, 1, now + 3600, "remixsid", "secret-remix"),
            ("vk.com", "/", 1, 1, now + 3600, "foo", "bar"),
            ("example.com", "/", 1, 0, now + 3600, "bar", "evil"),
            (".vk.ru", "/", 1, 0, 1, "stale", "old"),
            (".vk.ru", "/", 1, 1, 0, "session_cookie", "sess"),
        ]
        connection.executemany(
            "INSERT INTO moz_cookies (host, path, isSecure, isHttpOnly, expiry, name, value) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()
    return db_path


def make_config(profile_dir: Path, cookies_from_browser: str | None = None) -> DownloaderConfig:
    return DownloaderConfig(
        cookies_from_browser=cookies_from_browser or f"firefox:{profile_dir}",
        output_path=profile_dir.parent / "downloads",
    )


class TestIsVkHost:
    @pytest.mark.parametrize(
        "host",
        [".vk.ru", "login.vk.ru", "web.api.vk.ru", "vk.com", ".vk.com"],
    )
    def test_vk_hosts(self, host: str):
        assert is_vk_host(host) is True

    @pytest.mark.parametrize(
        "host",
        ["notvk.ru", "vk.ru.evil.com", "example.com", "vk.com.evil"],
    )
    def test_non_vk_hosts(self, host: str):
        assert is_vk_host(host) is False


class TestBuildVkCookieHeader:
    def test_filters_hosts_and_joins(self):
        rows = [
            make_row(".vk.ru", "remixsid", "remix"),
            make_row("example.com", "bar", "evil"),
            make_row(".vk.com", "foo", "bar"),
        ]
        assert build_vk_cookie_header(rows) == "remixsid=remix; foo=bar"

    def test_missing_remixsid_raises_without_values(self):
        rows = [make_row(".vk.ru", "secret", "top-secret-value")]
        with pytest.raises(VKSessionExpiredError) as exc_info:
            build_vk_cookie_header(rows)
        assert "remixsid" in str(exc_info.value)
        assert "top-secret-value" not in str(exc_info.value)


class TestLocalFirefoxCookies:
    @pytest.mark.asyncio
    async def test_reads_vk_cookies_from_profile_db(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        create_cookie_db(profile_dir)
        monkeypatch.setattr(browser_module, "_firefox_profiles_ini_paths", lambda: ())
        source = LocalFirefoxCookies(make_config(profile_dir))

        header = await source.get_cookie_header()

        assert "remixsid=secret-remix" in header
        assert "foo=bar" in header
        assert "session_cookie=sess" in header
        assert "bar=evil" not in header
        assert "stale=old" not in header

    @pytest.mark.asyncio
    async def test_non_firefox_browser_rejected(self, tmp_path: Path):
        source = LocalFirefoxCookies(make_config(tmp_path, cookies_from_browser="chrome:Default"))
        with pytest.raises(VKCookieError) as exc_info:
            await source.get_cookie_header()
        assert exc_info.value.retryable is False
        assert "Firefox" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_profile_less_firefox_uses_default(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        create_cookie_db(profile_dir)
        monkeypatch.setattr(
            vk_cookies_module,
            "resolve_default_firefox_profile",
            lambda: ResolvedFirefoxProfile(profile_dir, "default", True),
        )
        source = LocalFirefoxCookies(make_config(tmp_path, cookies_from_browser="firefox"))

        header = await source.get_cookie_header()

        assert header == "remixsid=secret-remix; foo=bar; session_cookie=sess"

    @pytest.mark.asyncio
    async def test_default_profile_missing_rejected(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(vk_cookies_module, "resolve_default_firefox_profile", lambda: None)
        source = LocalFirefoxCookies(make_config(tmp_path, cookies_from_browser="firefox"))
        with pytest.raises(VKCookieError) as exc_info:
            await source.get_cookie_header()
        assert exc_info.value.retryable is False

    @pytest.mark.asyncio
    async def test_missing_cookie_db_is_not_retryable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        profile_dir.mkdir()
        monkeypatch.setattr(browser_module, "_firefox_profiles_ini_paths", lambda: ())
        source = LocalFirefoxCookies(make_config(profile_dir))
        with pytest.raises(VKCookieError) as exc_info:
            await source.get_cookie_header()
        assert exc_info.value.retryable is False

    @pytest.mark.asyncio
    async def test_corrupt_cookie_db_is_retryable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        profile_dir.mkdir()
        (profile_dir / "cookies.sqlite").write_bytes(b"not a database")
        monkeypatch.setattr(browser_module, "_firefox_profiles_ini_paths", lambda: ())
        source = LocalFirefoxCookies(make_config(profile_dir))
        with pytest.raises(VKCookieError) as exc_info:
            await source.get_cookie_header()
        assert exc_info.value.retryable is True

    @pytest.mark.asyncio
    async def test_reads_cookies_while_db_is_exclusively_locked(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        db_path = create_cookie_db(profile_dir)
        monkeypatch.setattr(browser_module, "_firefox_profiles_ini_paths", lambda: ())
        lock = sqlite3.connect(db_path)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            source = LocalFirefoxCookies(make_config(profile_dir))
            header = await source.get_cookie_header()
        finally:
            lock.rollback()
            lock.close()

        assert "remixsid=secret-remix" in header

    @pytest.mark.asyncio
    async def test_reads_cookies_from_wal_and_shm_copy(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        profile_dir.mkdir()
        db_path = profile_dir / "cookies.sqlite"
        connection = sqlite3.connect(db_path)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA wal_autocheckpoint=0")
            connection.execute(
                "CREATE TABLE moz_cookies ("
                "id INTEGER PRIMARY KEY, host TEXT, path TEXT, isSecure INTEGER, isHttpOnly INTEGER, "
                "expiry INTEGER, name TEXT, value TEXT)"
            )
            connection.execute(
                "INSERT INTO moz_cookies (host, path, isSecure, isHttpOnly, expiry, name, value) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (".vk.ru", "/", 1, 1, int(time.time()) + 3600, "remixsid", "wal-remix"),
            )
            connection.commit()
            assert (profile_dir / "cookies.sqlite-wal").is_file()
            assert (profile_dir / "cookies.sqlite-shm").is_file()
            monkeypatch.setattr(browser_module, "_firefox_profiles_ini_paths", lambda: ())
            source = LocalFirefoxCookies(make_config(profile_dir))

            header = await source.get_cookie_header()
        finally:
            connection.close()

        assert header == "remixsid=wal-remix"

    @pytest.mark.asyncio
    async def test_refresh_restarts_browser(self, tmp_path: Path):
        config = make_config(tmp_path)
        source = LocalFirefoxCookies(config)
        with patch.object(vk_cookies_module, "restart_browser", new_callable=AsyncMock) as mock_restart:
            await source.refresh()
        mock_restart.assert_awaited_once_with(config)

    @pytest.mark.asyncio
    async def test_temp_copy_removed_and_source_db_untouched(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        profile_dir = tmp_path / "Profile"
        db_path = create_cookie_db(profile_dir)
        before = db_path.read_bytes()
        copy_dir = tmp_path / "copy"
        copy_dir.mkdir()
        monkeypatch.setattr(vk_cookies_module.tempfile, "mkdtemp", lambda prefix="": str(copy_dir))
        monkeypatch.setattr(browser_module, "_firefox_profiles_ini_paths", lambda: ())
        source = LocalFirefoxCookies(make_config(profile_dir))

        await source.get_cookie_header()

        assert db_path.read_bytes() == before
        assert not copy_dir.exists()


def _ssh_cfg(enabled: bool = True) -> CookiesViaSshConfig:
    return CookiesViaSshConfig(enabled=enabled, host="192.0.2.10", user="vasya", profile="default-release")


class TestSshCookieSource:
    @pytest.mark.asyncio
    async def test_builds_header_from_ssh_rows(self):
        rows = [
            make_row(".vk.ru", "remixsid", "remix"),
            make_row("example.com", "bar", "evil"),
            make_row("vk.com", "foo", "bar"),
        ]
        source = SshCookieSource(_ssh_cfg(), wait_seconds=5)
        with patch.object(vk_cookies_module, "fetch_cookie_rows_via_ssh", AsyncMock(return_value=rows)):
            header = await source.get_cookie_header()
        assert header == "remixsid=remix; foo=bar"

    @pytest.mark.asyncio
    async def test_empty_rows_raise_session_expired(self):
        source = SshCookieSource(_ssh_cfg(), wait_seconds=5)
        with (
            patch.object(vk_cookies_module, "fetch_cookie_rows_via_ssh", AsyncMock(return_value=[])),
            pytest.raises(VKSessionExpiredError),
        ):
            await source.get_cookie_header()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("retryable", [False, True])
    async def test_cookie_fetch_error_maps_retryable(self, retryable: bool):
        error = CookieFetchError("boom", retryable=retryable)
        source = SshCookieSource(_ssh_cfg(), wait_seconds=5)
        with (
            patch.object(vk_cookies_module, "fetch_cookie_rows_via_ssh", AsyncMock(side_effect=error)),
            pytest.raises(VKCookieError) as exc_info,
        ):
            await source.get_cookie_header()
        assert exc_info.value.retryable is retryable

    @pytest.mark.asyncio
    async def test_refresh_opens_tab_and_sleeps(self):
        cfg = _ssh_cfg()
        source = SshCookieSource(cfg, wait_seconds=7)
        with (
            patch.object(vk_cookies_module, "open_vk_tab_via_ssh", AsyncMock()) as mock_open,
            patch("src.reposter.utils.vk_cookies.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        ):
            await source.refresh()
        mock_open.assert_awaited_once_with(cfg)
        mock_sleep.assert_awaited_once_with(7)

    @pytest.mark.asyncio
    async def test_refresh_failure_does_not_sleep(self):
        source = SshCookieSource(_ssh_cfg(), wait_seconds=7)
        with (
            patch.object(
                vk_cookies_module,
                "open_vk_tab_via_ssh",
                AsyncMock(side_effect=CookieFetchError("ssh down")),
            ),
            patch("src.reposter.utils.vk_cookies.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
            pytest.raises(VKCookieError) as exc_info,
        ):
            await source.refresh()
        assert exc_info.value.retryable is True
        mock_sleep.assert_not_awaited()


class TestBuildVkCookieSource:
    def test_ssh_wins_over_local(self, tmp_path: Path):
        config = DownloaderConfig(
            cookies_from_browser="firefox:profile",
            cookies_via_ssh=_ssh_cfg(),
            output_path=tmp_path / "out",
        )
        assert isinstance(build_vk_cookie_source(config), SshCookieSource)

    def test_ssh_disabled_local_firefox(self, tmp_path: Path):
        config = DownloaderConfig(cookies_from_browser="firefox:profile", output_path=tmp_path / "out")
        assert isinstance(build_vk_cookie_source(config), LocalFirefoxCookies)

    def test_chrome_rejected(self, tmp_path: Path):
        config = DownloaderConfig(cookies_from_browser="chrome:Default", output_path=tmp_path / "out")
        with pytest.raises(VKCookieError) as exc_info:
            build_vk_cookie_source(config)
        assert exc_info.value.retryable is False

    def test_deprecated_browser_firefox_fallback(self, tmp_path: Path):
        config = DownloaderConfig(browser="firefox", output_path=tmp_path / "out")
        assert isinstance(build_vk_cookie_source(config), LocalFirefoxCookies)
