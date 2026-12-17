"""Custom exceptions for the application."""

from typing import Final

# VK API errors meaning the request was throttled and may succeed after a pause.
VK_RATE_LIMIT_ERROR_CODES: Final[frozenset[int]] = frozenset({6, 9, 29})


class PostProcessingError(Exception):
    """Custom exception for errors during post processing."""

    pass


class SkipPostException(Exception):
    """Custom exception to indicate that a post should be skipped."""

    pass


class TelegramManagerError(Exception):
    """Custom exception for errors during Telegram processing."""

    pass


class VKApiError(Exception):
    """Custom exception for errors returned by the VK API."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class VKCookieError(Exception):
    """Raised when VK cookies cannot be obtained from a cookie source."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class VKSessionExpiredError(Exception):
    """Raised when the VK cookies no longer yield a working web session."""

    pass


class BoostyPublicationError(Exception):
    """Custom exception for errors during Boosty post creation."""

    pass
