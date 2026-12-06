"""HTTP-JSON boundary for the paid (Tier-3) phone-enrichment providers.

Routes every outbound call through a :class:`~universal_contacts.schemas.http.RetryingHTTPClient`
subclass so retry, timeout, HTTP 429/5xx backoff (with ``Retry-After``), rate
limiting, OTel spans, and ``X-Correlation-ID`` propagation come from the one
canonical home (RZI-014) instead of a hand-built ``httpx.Client``. The free
``LocalHeuristicsProvider`` never imports this module.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from universal_contacts.schemas.config import HTTPConfig
from universal_contacts.schemas.http import RetryingHTTPClient

#: Phone-enrichment vendors answer a simple GET-JSON. A 10s timeout matches the
#: prior boundary; the shared client supplies retry/backoff for 429/5xx so no
#: provider re-rolls its own schedule.
_PHONE_HTTP_CONFIG = SimpleNamespace(http=HTTPConfig(timeout_seconds=10))


class PhoneEnrichmentHTTPClient(RetryingHTTPClient):
    """Shared outbound client for the paid phone-enrichment vendors.

    The vendors differ in host and auth shape (Bearer header, basic-auth tuple,
    or api-key query param), so the full URL and per-call auth are passed to
    :meth:`get_json` rather than baked into a fixed base URL / ``_auth_headers``.
    Retry/timeout/backoff/OTel/correlation-id all come from ``RetryingHTTPClient``.
    """

    def __init__(self) -> None:
        super().__init__(base_url="", config=_PHONE_HTTP_CONFIG, secrets=None)

    def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        auth: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        """Perform a GET and return parsed JSON.

        429/5xx are retried by the shared client (raising ``ProviderError`` on
        exhaustion). A non-retryable non-2xx raises ``httpx.HTTPStatusError`` via
        ``raise_for_status`` so callers can map it to "no record" / ``None``.
        """
        response = self._request("GET", url, headers=headers or {}, params=params, auth=auth)
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return data
