"""Universal Contacts shared HTTP client base class.

Every provider that makes outbound HTTP calls subclasses RetryingHTTPClient.
No provider constructs httpx.Client directly.

Usage:
    class ExampleClient(RetryingHTTPClient):
        def __init__(self, config: Config, secrets: SecretStore):
            super().__init__("https://api.example.com", config, secrets)

        def _auth_headers(self) -> dict[str, str]:
            return {"Authorization": f"Bearer {self._secrets.get('EXAMPLE_TOKEN')}"}

        def fetch(self) -> httpx.Response:
            return self._request("GET", "/v1/thing")
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from universal_contacts.schemas.errors import ProviderError

logger = logging.getLogger("universal_contacts.http")

# Token bucket rate limiter state — per instance
_RETRY_BACKOFF_BASE = 2.0  # seconds, doubles each retry

# HTTP statuses that are transient and worth retrying (in addition to
# connection-level httpx.RequestError): 429 Too Many Requests + any 5xx.
_RETRYABLE_STATUSES = frozenset({429})


def _is_retryable_status(status_code: int) -> bool:
    """Return True for HTTP statuses worth retrying (429 + 5xx)."""
    return status_code in _RETRYABLE_STATUSES or status_code >= 500


def _parse_retry_after(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header into a delay in seconds.

    Honors the integer delta-seconds form (what rate-limit APIs send). The rarer
    HTTP-date form returns None so the caller falls back to exponential backoff —
    this keeps the keystone clear of a wall-clock ``datetime.now()`` read.
    """
    if not value:
        return None
    stripped = value.strip()
    if stripped.isdigit():
        return float(stripped)
    return None


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    """Backoff for a retryable *status* response: Retry-After if present, else exponential."""
    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
    if retry_after is not None:
        return retry_after
    return float(_RETRY_BACKOFF_BASE ** (attempt + 1))


def safe_error_fields(exc: BaseException) -> dict[str, Any]:
    """Log-safe description of a failed request: the error class and, if any, the status.

    An exception's text is never logged. ``httpx`` puts the request URL in it, and a lookup
    URL carries the phone number or address being looked up.
    """
    fields: dict[str, Any] = {"error_type": type(exc).__name__}
    if isinstance(exc, httpx.HTTPStatusError):
        fields["status"] = exc.response.status_code
    return fields


class RetryingHTTPClient:
    """Base class for all Universal Contacts outbound HTTP clients.

    Subclasses implement only _auth_headers() — structured logging, retry,
    timeout, and rate limiting are handled here.
    """

    def __init__(
        self,
        base_url: str,
        config: Any,  # Config — avoid circular import
        secrets: Any,  # SecretStore Protocol
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._config = config
        self._secrets = secrets
        self._timeout = getattr(config.http, "timeout_seconds", 30)
        self._max_retries = getattr(config.http, "max_retries", 3)
        self._rate_limit = getattr(config.http, "rate_limit_per_second", None)
        self._token_bucket_tokens: float = 1.0
        self._token_bucket_last: float = time.monotonic()

    def _auth_headers(self) -> dict[str, str]:
        """Return authentication headers. Override in subclasses."""
        return {}

    def _build_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        headers.update(self._auth_headers())
        return headers

    def _enforce_rate_limit(self) -> None:
        """Apply token-bucket rate limiting if configured."""
        if self._rate_limit is None:
            return
        now = time.monotonic()
        elapsed = now - self._token_bucket_last
        self._token_bucket_tokens = min(
            1.0,
            self._token_bucket_tokens + elapsed * self._rate_limit,
        )
        self._token_bucket_last = now
        if self._token_bucket_tokens < 1.0:
            wait = (1.0 - self._token_bucket_tokens) / self._rate_limit
            logger.debug("rate_limit_wait", extra={"wait_seconds": round(wait, 3)})
            time.sleep(wait)
            self._token_bucket_tokens = 0.0
        else:
            self._token_bucket_tokens -= 1.0

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Execute an HTTP request with retry and structured logging.

        Retries on connection-level ``httpx.RequestError`` and on transient HTTP
        *status* responses (429 + 5xx), honoring a ``Retry-After`` header when
        present, capped by ``max_retries``. Non-retryable statuses (other 4xx) are
        returned unchanged so callers can inspect them (e.g. map a 404 to "no
        record"). Exhausting retries raises ``ProviderError``.
        """
        url = self._base_url + path
        # Logs and errors name the host only: the path and query can carry a contact's value.
        host = httpx.URL(url).host
        headers = self._build_headers()
        extra_headers = kwargs.pop("headers", {})
        headers.update(extra_headers)

        self._enforce_rate_limit()

        last_exc: Exception | None = None
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.request(
                        method,
                        url,
                        headers=headers,
                        **kwargs,
                    )
            except httpx.RequestError as exc:
                last_exc = exc
                logger.warning(
                    "http request error",
                    extra={"method": method, "host": host, "attempt": attempt + 1}
                    | safe_error_fields(exc),
                )
                if attempt < self._max_retries:
                    time.sleep(_RETRY_BACKOFF_BASE ** (attempt + 1))
                    continue
                break

            log_level = logging.WARNING if response.status_code >= 400 else logging.DEBUG
            logger.log(
                log_level,
                "http %s",
                response.status_code,
                extra={
                    "http.method": method,
                    "http.host": host,
                    "http.status": response.status_code,
                },
            )
            if _is_retryable_status(response.status_code):
                last_status = response.status_code
                if attempt >= self._max_retries:
                    break  # retries exhausted on a transient status → raise below
                delay = _retry_delay(response, attempt)
                logger.debug(
                    "retry",
                    extra={
                        "method": method,
                        "host": host,
                        "attempt": attempt + 1,
                        "status": response.status_code,
                        "backoff_seconds": delay,
                    },
                )
                time.sleep(delay)
                continue

            return response

        details: dict[str, Any] = {
            "step": "http_request",
            "method": method,
            "host": host,
            "retries": self._max_retries,
            "user_action": "Check the network connection and the provider's status, then retry.",
        }
        if last_exc is not None:
            msg = f"HTTP {method} to {host} failed after {self._max_retries} retries"
            raise ProviderError(msg, details=details | safe_error_fields(last_exc)) from last_exc
        msg = f"HTTP {method} to {host} returned {last_status} after {self._max_retries} retries"
        raise ProviderError(msg, details=details | {"status": last_status})
