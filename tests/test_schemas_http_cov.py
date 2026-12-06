"""Behaviour of the shared ``RetryingHTTPClient`` (retry, backoff, rate limit, auth headers).

The HTTP boundary (``httpx.Client``) and ``time.sleep`` are faked; no network is touched.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Self

import httpx
import pytest

from universal_contacts.schemas import http as http_mod
from universal_contacts.schemas.config import HTTPConfig
from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.http import RetryingHTTPClient


class _Script:
    """Scripted ``httpx.Client`` replacement: each step is a status/headers pair or an exception."""

    def __init__(self, steps: list[Any]) -> None:
        self.steps = steps
        self.calls: list[dict[str, Any]] = []

    def factory(self, **_: object) -> _Script:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> bool:
        return False

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        status, headers = step
        return httpx.Response(status, headers=headers, request=httpx.Request(method, url))


class _AuthClient(RetryingHTTPClient):
    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer tok"}


def _client(
    script: _Script,
    monkeypatch: pytest.MonkeyPatch,
    *,
    max_retries: int = 2,
    rate_limit: float | None = None,
    cls: type[RetryingHTTPClient] = RetryingHTTPClient,
) -> tuple[RetryingHTTPClient, list[float]]:
    sleeps: list[float] = []
    monkeypatch.setattr(http_mod.httpx, "Client", script.factory)
    monkeypatch.setattr(http_mod.time, "sleep", sleeps.append)
    config = SimpleNamespace(
        http=HTTPConfig(
            timeout_seconds=5, max_retries=max_retries, rate_limit_per_second=rate_limit
        )
    )
    return cls("https://api.example.com/", config, secrets=None), sleeps


@pytest.mark.unit
def test_success_attaches_auth_and_caller_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _Script([(200, {})])
    client, sleeps = _client(script, monkeypatch, cls=_AuthClient)
    response = client._request("GET", "/v1/x", headers={"X-Extra": "1"})
    assert response.status_code == 200
    assert script.calls[0]["url"] == "https://api.example.com/v1/x"
    assert script.calls[0]["headers"] == {"Authorization": "Bearer tok", "X-Extra": "1"}
    assert sleeps == []


@pytest.mark.unit
def test_non_retryable_4xx_is_returned_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _Script([(404, {})])
    client, sleeps = _client(script, monkeypatch)
    assert client._request("GET", "/missing").status_code == 404
    assert len(script.calls) == 1
    assert sleeps == []


@pytest.mark.unit
def test_5xx_without_retry_after_backs_off_exponentially_then_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script([(503, {}), (500, {"Retry-After": "soon"}), (502, {})])
    client, sleeps = _client(script, monkeypatch, max_retries=2)
    with pytest.raises(ProviderError, match="returned 502 after 2 retries"):
        client._request("POST", "/x")
    # No / non-numeric Retry-After → exponential backoff 2**1, 2**2.
    assert sleeps == [2.0, 4.0]
    assert len(script.calls) == 3


@pytest.mark.unit
def test_429_honors_numeric_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _Script([(429, {"Retry-After": " 7 "}), (200, {})])
    client, sleeps = _client(script, monkeypatch)
    assert client._request("GET", "/x").status_code == 200
    assert sleeps == [7.0]


@pytest.mark.unit
def test_connection_errors_retry_then_raise_provider_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    req = httpx.Request("GET", "https://api.example.com/x")
    script = _Script([httpx.ConnectError("down", request=req)] * 2)
    client, sleeps = _client(script, monkeypatch, max_retries=1)
    with pytest.raises(ProviderError, match="failed after 1 retries") as info:
        client._request("GET", "/x")
    assert isinstance(info.value.__cause__, httpx.ConnectError)
    assert sleeps == [2.0]


@pytest.mark.unit
def test_connection_error_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    req = httpx.Request("GET", "https://api.example.com/x")
    script = _Script([httpx.ReadTimeout("slow", request=req), (200, {})])
    client, sleeps = _client(script, monkeypatch)
    assert client._request("GET", "/x").status_code == 200
    assert sleeps == [2.0]


@pytest.mark.unit
def test_rate_limit_spends_full_bucket_then_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _Script([(200, {}), (200, {})])
    client, sleeps = _client(script, monkeypatch, rate_limit=1.0)
    # First call: the bucket starts full (1 token) → spent, no wait.
    client._request("GET", "/a")
    assert sleeps == []
    # Immediately again at 1 token/s: the bucket has refilled only a sliver → wait ~1s.
    client._request("GET", "/b")
    assert len(sleeps) == 1
    assert 0.5 < sleeps[0] <= 1.0
    assert client._token_bucket_tokens == 0.0


@pytest.mark.unit
def test_negative_max_retries_fails_closed_without_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script([])
    client, _ = _client(script, monkeypatch, max_retries=-1)
    with pytest.raises(ProviderError, match="returned None"):
        client._request("GET", "/x")
    assert script.calls == []
