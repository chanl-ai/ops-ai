"""The errors a plugin function raises, each mapped by the service onto the gateway's failure codes, so a plugin's
failure reads as any tool's: an expired or revoked sign-in becomes "needs reconnect", a vendor's limit RATE_LIMITED."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


class PluginError(Exception):
    code = "PLUGIN_FAILED"


class NeedsReconnect(PluginError):
    code = "AUTH_EXPIRED"


class RateLimited(PluginError):
    """The system's rate limit was reached; `retry_after_s` is the wait its Retry-After named, when it named one."""

    code = "RATE_LIMITED"

    def __init__(self, message: str = "", retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


def retry_after_s(headers: Mapping[str, str], now: datetime | None = None) -> float | None:
    """The seconds a Retry-After header names, given as seconds or as an HTTP date; None when it names neither."""
    named = next((v for k, v in headers.items() if k.lower() == "retry-after"), "").strip()
    if not named:
        return None
    try:
        seconds = float(named)
    except ValueError:
        try:
            until = parsedate_to_datetime(named)
        except ValueError:
            return None
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        seconds = (until - (now or datetime.now(UTC))).total_seconds()
    return max(0.0, seconds) if math.isfinite(seconds) else None


class EgressDenied(PluginError):
    code = "EGRESS_DENIED"


class DeadlineExceeded(PluginError):
    code = "TIMEOUT"


class BadInput(PluginError):
    code = "INVALID_INPUT"


class NotFound(PluginError):
    """The item is gone at its source (a page answering 404 or 410)."""

    code = "NOT_FOUND"


class TooLarge(PluginError):
    """An answer larger than the service reads for one request (its byte cap): refused while it was read."""

    code = "RESPONSE_TOO_LARGE"


class Refused(PluginError):
    """The system answered with success, and its answer says the call failed (the manifest's `error_when`)."""

    code = "UPSTREAM_ERROR"
