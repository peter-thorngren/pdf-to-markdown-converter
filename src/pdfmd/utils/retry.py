"""Retry with exponential backoff and jitter for transient failures."""

from __future__ import annotations

import random
import socket
import ssl
import time
from collections.abc import Callable
from typing import TypeVar

from pdfmd.utils.logging import get_logger

T = TypeVar("T")
log = get_logger("retry")

RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})
RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "backendError"})


def http_status_of(exc: BaseException) -> int | None:
    """Return the HTTP status of a googleapiclient ``HttpError`` (duck-typed)."""
    resp = getattr(exc, "resp", None)
    status = getattr(resp, "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def error_reason_of(exc: BaseException) -> str | None:
    """Best-effort extraction of the Google API error reason string."""
    details = getattr(exc, "error_details", None)
    if isinstance(details, list):
        for item in details:
            if isinstance(item, dict) and item.get("reason"):
                return str(item["reason"])
    reason = getattr(exc, "reason", None)
    return str(reason) if reason else None


def is_transient(exc: BaseException) -> bool:
    """Decide whether an exception is worth retrying."""
    if isinstance(exc, (ConnectionError, TimeoutError, socket.timeout, socket.gaierror)):
        return True
    if isinstance(exc, ssl.SSLError):
        return True
    status = http_status_of(exc)
    if status is not None:
        if status in RETRYABLE_HTTP_STATUS:
            return True
        if status == 403:
            reason = error_reason_of(exc) or str(exc)
            return any(r in reason for r in RATE_LIMIT_REASONS)
        return False
    # httplib2 raises ServerNotFoundError / generic OSError subclasses on outages.
    return type(exc).__name__ in {
        "ServerNotFoundError",
        "RemoteDisconnected",
        "IncompleteRead",
        "TransportError",  # google-auth: network failure while refreshing the token
    }


def retry_call[T](
    func: Callable[[], T],
    *,
    max_attempts: int = 5,
    base_delay: float = 1.0,
    max_delay: float = 32.0,
    sleep: Callable[[float], None] = time.sleep,
    description: str = "operation",
) -> T:
    """Call ``func`` retrying transient failures with exponential backoff.

    Delay before attempt ``n`` (1-based, n>1) is ``min(max_delay, base * 2**(n-2))``
    plus up to 10% random jitter. Non-transient errors are re-raised immediately.
    """
    attempt = 1
    while True:
        try:
            return func()
        except Exception as exc:
            if attempt >= max_attempts or not is_transient(exc):
                raise
            delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            delay += random.uniform(0, delay * 0.1)  # noqa: S311 - jitter, not crypto
            log.warning(
                "%s failed (%s); retrying in %.1fs (attempt %d/%d)",
                description,
                type(exc).__name__,
                delay,
                attempt + 1,
                max_attempts,
            )
            sleep(delay)
            attempt += 1
