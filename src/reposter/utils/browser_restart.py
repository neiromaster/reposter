"""Restarts the configured browser (or only the target Firefox profile) to refresh cookies."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Callable

import psutil

from ..config.settings import DownloaderConfig
from .browser import (
    ResolvedFirefoxProfile,
    close_process_tree_gracefully,
    is_firefox_main_process,
    matches_firefox_profile_argv,
    resolve_firefox_profile,
)
from .log import log

BROWSER_EXECUTABLES = (
    {
        "firefox": "firefox.exe",
        "chrome": "chrome.exe",
        "edge": "msedge.exe",
    }
    if sys.platform == "win32"
    else {
        "firefox": "firefox",
        "chrome": "google-chrome",
        "edge": "microsoft-edge",
    }
)


def _warn_if_still_running(proc: psutil.Process) -> None:
    """Warns when a browser process survived the graceful close (e.g. elevated Firefox)."""
    try:
        alive = proc.is_running()
    except psutil.Error:
        return
    if alive:
        log(f"⚠️ Процесс {proc.pid} не удалось закрыть — возможно, браузер запущен от администратора.", indent=4)


async def _collect_browser_processes(executable: str, predicate: Callable[[list[str]], bool]) -> list[psutil.Process]:
    """Finds browser processes by executable name whose command line satisfies the predicate."""

    def _collect() -> list[psutil.Process]:
        matched: list[psutil.Process] = []
        for proc in psutil.process_iter(["name"]):
            if proc.info["name"] != executable:
                continue
            try:
                argv = proc.cmdline()
            except psutil.Error:
                continue
            if predicate(argv):
                matched.append(proc)
        return matched

    return await asyncio.to_thread(_collect)


async def _restart_whole_browser(config: DownloaderConfig, executable: str) -> None:
    for proc in await _collect_browser_processes(executable, lambda _argv: True):
        await asyncio.to_thread(close_process_tree_gracefully, proc)
        _warn_if_still_running(proc)

    await asyncio.to_thread(subprocess.Popen, [executable])
    await asyncio.sleep(config.browser_restart_wait_seconds)

    for proc in await _collect_browser_processes(executable, lambda _argv: True):
        await asyncio.to_thread(close_process_tree_gracefully, proc)
        _warn_if_still_running(proc)


async def _restart_firefox_profile(config: DownloaderConfig, executable: str, resolved: ResolvedFirefoxProfile) -> None:
    def _is_target(argv: list[str]) -> bool:
        return is_firefox_main_process(argv) and matches_firefox_profile_argv(argv, resolved)

    exe_path: str | None = None
    for proc in await _collect_browser_processes(executable, _is_target):
        if exe_path is None:
            try:
                exe_path = await asyncio.to_thread(proc.exe)
            except (psutil.Error, OSError):
                exe_path = None
        await asyncio.to_thread(close_process_tree_gracefully, proc)
        _warn_if_still_running(proc)

    launch_args = [exe_path or executable, "--profile", str(resolved.path), "--allow-downgrade"]
    await asyncio.to_thread(subprocess.Popen, launch_args)
    await asyncio.sleep(config.browser_restart_wait_seconds)

    for proc in await _collect_browser_processes(executable, _is_target):
        await asyncio.to_thread(close_process_tree_gracefully, proc)
        _warn_if_still_running(proc)


async def restart_browser(config: DownloaderConfig) -> None:
    """Restarts the browser — only the target Firefox profile when one is configured."""
    spec = config.cookie_spec
    executable = BROWSER_EXECUTABLES.get(spec.browser)
    if not executable:
        log(f"⚠️ Браузер {spec.browser} не поддерживается для перезапуска.", indent=4)
        return

    resolved: ResolvedFirefoxProfile | None = None
    if spec.browser == "firefox" and spec.profile is not None:
        resolved = resolve_firefox_profile(spec.profile)
        if resolved is None:
            msg = f"⚠️ Профиль Firefox {spec.profile!r} не найден в profiles.ini — перезапускаю весь браузер."
            log(msg, indent=4)

    target = f"{spec.browser} (профиль {resolved.name or resolved.path.name})" if resolved else spec.browser
    log(f"🔄 Перезапускаю {target} для обновления cookie...", indent=4)

    if resolved is not None:
        await _restart_firefox_profile(config, executable, resolved)
    else:
        await _restart_whole_browser(config, executable)

    log("✅ Перезапуск завершен.", indent=4)
