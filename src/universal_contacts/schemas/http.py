"""Universal Contacts shared HTTP client base class.

Every provider that makes outbound HTTP calls subclasses RetryingHTTPClient.
No provider constructs httpx.Client directly.

Usage:
    class GoogleCalendarClient(RetryingHTTPClient):
        def __init__(self, config: Config, secrets: SecretStore):
            super().__init__("https://www.googleapis.com", config, secrets)

        def _auth_headers(self) -> dict[str, str]:
            token = self._secrets.get("GOOGLE_CALENDAR_OAUTH_TOKEN")
            return {"Authorization": f"Bearer {token}"}
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.observability import current_correlation_id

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


class FileStoreError(ProviderError):
    """FileStore access error."""


class RetryingHTTPClient:
    """Base class for all Universal Contacts outbound HTTP clients.

    Subclasses implement only _auth_headers() — OTel tracing, structured
    logging, retry, timeout, rate limiting, and correlation ID propagation
    are handled here.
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
        correlation_id = current_correlation_id()
        if correlation_id:
            headers["X-Correlation-ID"] = correlation_id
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
        """Execute an HTTP request with retry, OTel, and structured logging.

        Retries on connection-level ``httpx.RequestError`` and on transient HTTP
        *status* responses (429 + 5xx), honoring a ``Retry-After`` header when
        present, capped by ``max_retries``. Non-retryable statuses (other 4xx) are
        returned unchanged so callers can inspect them (e.g. map a 404 to "no
        record"). Exhausting retries raises ``ProviderError``.
        """
        url = self._base_url + path
        headers = self._build_headers()
        extra_headers = kwargs.pop("headers", {})
        headers.update(extra_headers)

        self._enforce_rate_limit()

        last_exc: Exception | None = None
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            span_ctx = _start_span(f"http.{method} {path}", method, url)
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
                    extra={"method": method, "url": url, "error": str(exc)},
                )
                _end_span(span_ctx, None, exc)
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
                    "http.url": url,
                    "http.status": response.status_code,
                },
            )
            _end_span(span_ctx, response.status_code)

            if _is_retryable_status(response.status_code):
                last_status = response.status_code
                if attempt >= self._max_retries:
                    break  # retries exhausted on a transient status → raise below
                delay = _retry_delay(response, attempt)
                logger.debug(
                    "retry",
                    extra={
                        "method": method,
                        "url": url,
                        "attempt": attempt + 1,
                        "status": response.status_code,
                        "backoff_seconds": delay,
                    },
                )
                time.sleep(delay)
                continue

            return response

        if last_exc is not None:
            msg = f"HTTP {method} {url} failed after {self._max_retries} retries"
            raise ProviderError(msg) from last_exc
        msg = f"HTTP {method} {url} returned {last_status} after {self._max_retries} retries"
        raise ProviderError(msg)

    def request_once(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """One request to an ABSOLUTE ``url`` — no retry, no status-raise, response returned as-is.

        The single sanctioned home of httpx construction (E033) still owns the socket; this variant
        exists for callers that must inspect a transient/redirect status THEMSELVES rather than let
        the shared retry loop swallow it — e.g. Microsoft Graph delta sync, which reads ``410 Gone``
        (follow the ``Location`` full-delta) and honors ``Retry-After`` on ``429`` with its OWN
        injected sleeper (deterministic tests). ``url`` is absolute (a Graph ``@odata.nextLink`` /
        ``deltaLink`` is a full URL); auth + correlation headers are still attached.
        """
        headers = self._build_headers()
        headers.update(kwargs.pop("headers", {}))
        self._enforce_rate_limit()
        span_ctx = _start_span(f"http.{method} {url}", method, url)
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.request(method, url, headers=headers, **kwargs)
        except httpx.RequestError as exc:
            _end_span(span_ctx, None, exc)
            raise ProviderError(f"HTTP {method} {url} failed: {exc}") from exc
        _end_span(span_ctx, response.status_code)
        return response

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self._request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self._request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> httpx.Response:
        return self._request("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs: Any) -> httpx.Response:
        return self._request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return self._request("DELETE", path, **kwargs)

    # Async variants
    async def aget(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self._arequest("GET", path, **kwargs)

    async def apost(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self._arequest("POST", path, **kwargs)

    async def aput(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self._arequest("PUT", path, **kwargs)

    async def apatch(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self._arequest("PATCH", path, **kwargs)

    async def adelete(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self._arequest("DELETE", path, **kwargs)

    async def _arequest(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Async HTTP request with the same OTel/logging/retry behaviour.

        Mirrors ``_request``: retries on ``httpx.RequestError`` and on transient
        HTTP status responses (429 + 5xx) with ``Retry-After`` awareness, returns
        non-retryable statuses unchanged, and raises ``ProviderError`` on exhaustion.
        """
        import asyncio

        url = self._base_url + path
        headers = self._build_headers()
        extra_headers = kwargs.pop("headers", {})
        headers.update(extra_headers)

        last_exc: Exception | None = None
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.request(method, url, headers=headers, **kwargs)
            except httpx.RequestError as exc:
                last_exc = exc
                logger.warning(
                    "async http request error",
                    extra={"method": method, "url": url, "error": str(exc)},
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(_RETRY_BACKOFF_BASE ** (attempt + 1))
                    continue
                break

            log_level = logging.WARNING if response.status_code >= 400 else logging.DEBUG
            logger.log(
                log_level,
                "async http %s",
                response.status_code,
                extra={
                    "http.method": method,
                    "http.url": url,
                    "http.status": response.status_code,
                },
            )

            if _is_retryable_status(response.status_code):
                last_status = response.status_code
                if attempt >= self._max_retries:
                    break  # retries exhausted on a transient status → raise below
                await asyncio.sleep(_retry_delay(response, attempt))
                continue

            return response

        if last_exc is not None:
            msg = f"Async HTTP {method} {url} failed after {self._max_retries} retries"
            raise ProviderError(msg) from last_exc
        msg = f"Async HTTP {method} {url} returned {last_status} after {self._max_retries} retries"
        raise ProviderError(msg)


def _start_span(name: str, method: str, url: str) -> Any:
    """Start an OTel span. Returns span context or None."""
    try:
        from opentelemetry import trace

        tracer = trace.get_tracer("universal_contacts.http")
        correlation_id = current_correlation_id()
        span = tracer.start_span(
            name,
            attributes={
                "http.method": method,
                "http.url": url,
                "universal_contacts.correlation_id": correlation_id or "",
            },
        )
        return span
    except (ImportError, Exception):
        return None


def _end_span(span: Any, status_code: int | None, exc: Exception | None = None) -> None:
    """End an OTel span with status."""
    if span is None:
        return
    try:
        from opentelemetry.trace import StatusCode

        if exc is not None:
            span.set_status(StatusCode.ERROR, str(exc))
        elif status_code is not None:
            span.set_attribute("http.status_code", status_code)
            if status_code >= 400:
                span.set_status(StatusCode.ERROR, f"HTTP {status_code}")
        span.end()
    except (ImportError, Exception):
        pass
