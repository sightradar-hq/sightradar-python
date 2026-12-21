"""Exception types raised by the SightRadar client."""

from __future__ import annotations

from typing import Any, Optional


class SightRadarError(Exception):
    """Base error for all non-2xx API responses and transport failures
    (timeouts, dropped connections, DNS and TLS errors).

    Attributes:
        message: Human-readable error message (from the API ``error`` field when present).
        status_code: HTTP status code, or ``None`` for transport-level failures.
        code: The API's machine-readable ``error_code`` (for example
            ``"index_in_progress"`` or ``"already_indexed"``), when sent.
        docs_url: Link to this code on sightradar.com/docs/errors
            (``error_detail.docs_url``), when sent.
        retry_after: Seconds from the ``Retry-After`` header, when sent.
        body: The parsed JSON error body, when there was one.
    """

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        *,
        code: Optional[str] = None,
        retry_after: Optional[float] = None,
        body: Any = None,
        docs_url: Optional[str] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.docs_url = docs_url
        self.retry_after = retry_after
        self.body = body

    def __str__(self) -> str:  # pragma: no cover - trivial
        if self.status_code is not None:
            return f"[{self.status_code}] {self.message}"
        return self.message


class AuthenticationError(SightRadarError):
    """Raised on 401 — the API key is missing, malformed, or revoked."""


class InsufficientCreditsError(SightRadarError):
    """Raised on 402 — the wallet does not have enough credits for the operation."""


class NotFoundError(SightRadarError):
    """Raised on 404 — the collection, key, or resource does not exist."""


class RateLimitError(SightRadarError):
    """Raised on 429 — too many requests; back off and retry."""


def error_for_status(status_code: int, message: str, **extra: Any) -> SightRadarError:
    """Map an HTTP status to the most specific error subclass.

    ``extra`` may carry ``code``, ``docs_url``, ``retry_after`` and ``body``."""
    cls = {
        401: AuthenticationError,
        402: InsufficientCreditsError,
        404: NotFoundError,
        429: RateLimitError,
    }.get(status_code, SightRadarError)
    return cls(message, status_code, **extra)
