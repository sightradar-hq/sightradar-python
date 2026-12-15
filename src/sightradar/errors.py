"""Exception types raised by the SightRadar client."""

from __future__ import annotations

from typing import Any, Optional, Tuple


class SightRadarError(Exception):
    """Base error for all non-2xx API responses and transport failures.

    Attributes:
        message: Human-readable error message (from the API ``error`` field when
            present). It may change; branch on ``error_code`` instead.
        status_code: HTTP status code, or ``None`` for transport-level failures.
        error_code: The gateway's stable error code, read from ``error_code``,
            else ``error_detail.code``, else a top-level ``code``. ``None`` when
            the response carried none, and for transport-level failures.
        docs_url: ``error_detail.docs_url`` from the response, when present.
    """

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
        docs_url: Optional[str] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.docs_url = docs_url

    def __str__(self) -> str:  # pragma: no cover - trivial
        if self.status_code is not None:
            return f"[{self.status_code}] {self.message}"
        return self.message


class AuthenticationError(SightRadarError):
    """Raised on 401 — the API key is missing, malformed, or revoked."""


class InsufficientCreditsError(SightRadarError):
    """Raised on 402 — the wallet does not have enough credits for the operation."""


class NotFoundError(SightRadarError):
    """Raised on 404 — the collection, key, or resource does not exist.

    Check ``error_code`` to tell cases apart, e.g. ``photo_not_found`` from a
    photo restore.
    """


class RateLimitError(SightRadarError):
    """Raised on 429 — too many requests; back off and retry."""


def _non_empty_str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def error_details_from_body(body: Any) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(error_code, docs_url)`` from a parsed error body.

    The code comes from ``error_code``, then ``error_detail.code``, then a
    top-level ``code`` (two 409s use that field).
    """
    if not isinstance(body, dict):
        return None, None
    detail = body.get("error_detail")
    if not isinstance(detail, dict):
        detail = {}
    code = (
        _non_empty_str(body.get("error_code"))
        or _non_empty_str(detail.get("code"))
        or _non_empty_str(body.get("code"))
    )
    return code, _non_empty_str(detail.get("docs_url"))


def error_for_status(
    status_code: int,
    message: str,
    error_code: Optional[str] = None,
    docs_url: Optional[str] = None,
) -> SightRadarError:
    """Map an HTTP status to the most specific error subclass."""
    if status_code == 401:
        cls: type = AuthenticationError
    elif status_code == 402:
        cls = InsufficientCreditsError
    elif status_code == 404:
        cls = NotFoundError
    elif status_code == 429:
        cls = RateLimitError
    else:
        cls = SightRadarError
    return cls(message, status_code, error_code=error_code, docs_url=docs_url)
