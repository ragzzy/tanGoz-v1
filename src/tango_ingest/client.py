"""Tango API access built on the official tango-python SDK.

The SDK's ``TangoClient`` supplies authentication (``X-API-KEY`` from the argument or
``TANGO_API_KEY``), the base URL, the HTTP session and the exception types. Its typed ``list_*``
methods convert values (dates, decimals) into Python objects and validate shapes against the
SDK's models, but the raw zone must keep the API's JSON exactly. So this module sends GET
requests through the SDK's own HTTP session and returns the parsed JSON untouched.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlparse

import httpx
import tango
from tango import (
    TangoAPIError,
    TangoAuthError,
    TangoClient,
    TangoNotFoundError,
    TangoRateLimitError,
    TangoValidationError,
)

from . import __version__
from .limiter import Limiter, QuotaExhausted, rate_limit_info

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 10


class TierRequired(TangoAPIError):
    """HTTP 403 with code ``tier_required``: the account's plan does not include this endpoint."""


class RetriesExhausted(TangoAPIError):
    """Transient errors persisted through every retry."""


@dataclass
class Page:
    results: list[Any]
    count: int | None
    count_type: str | None
    next_params: dict[str, str] | None
    url: str


def next_params(next_url: str | None) -> dict[str, str] | None:
    """Query parameters of the API's ``next`` link (page number or cursor included)."""
    if not next_url:
        return None
    return dict(parse_qsl(urlparse(next_url).query, keep_blank_values=True))


def to_page(data: Any, url: str, count_type: str | None) -> Page:
    if isinstance(data, list):
        return Page(data, len(data), "exact", None, url)
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return Page(
            results=data["results"],
            count=data.get("count"),
            count_type=count_type,
            next_params=next_params(data.get("next")),
            url=url,
        )
    # A single object, such as SLED coverage.
    return Page([data], 1, "exact", None, url)


def _body(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json() if response.content else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _is_tier_gate(body: dict[str, Any]) -> bool:
    parts = (body, body.get("detail"))
    return any(isinstance(part, dict) and part.get("code") == "tier_required" for part in parts)


def raise_for_status(response: httpx.Response) -> None:
    """Map an error response to the SDK's exception types (plus TierRequired)."""
    status = response.status_code
    if response.is_success:
        return
    body = _body(response)
    detail = body.get("detail") if isinstance(body.get("detail"), str) else None
    if status == 401:
        raise TangoAuthError("Invalid API key or authentication required", status, body)
    if status == 403 and _is_tier_gate(body):
        raise TierRequired(f"Plan tier required: {body}", status, body)
    if status == 403:
        raise TangoAuthError(detail or "Forbidden", status, body)
    if status == 404:
        raise TangoNotFoundError("Resource not found", status, body)
    if status == 400:
        raise TangoValidationError(f"Invalid request parameters: {detail or body}", status, body)
    if status == 429:
        raise TangoRateLimitError(detail or "Rate limit exceeded", status, body)
    raise TangoAPIError(f"API request failed with status {status}: {detail or ''}".strip(), status, body)


class TangoGateway:
    """GET-only access to the Tango API with pacing, retries and quota protection."""

    def __init__(
        self,
        api_key: str | None,
        base_url: str,
        limiter: Limiter,
        *,
        max_wait_seconds: int = 120,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.sdk = TangoClient(
            api_key=api_key,
            base_url=base_url,
            user_agent=f"tango-ingest/{__version__} tango-python/{tango.__version__}",
        )
        if not self.sdk.api_key:
            log.warning("TANGO_API_KEY is not set; most endpoints will refuse the request")
        headers = dict(self.sdk.client.headers)
        # Long, fully shaped pages can take a while to build server-side.
        self.sdk.client = httpx.Client(headers=headers, timeout=httpx.Timeout(120.0, connect=15.0), transport=transport)
        self.limiter = limiter
        self.max_wait_seconds = max_wait_seconds
        self._sleep = sleep
        self.requests = 0
        self.retries = 0  # requests repeated after a network error, 5xx or burst 429
        self.throttled = 0  # 429 responses

    @property
    def base_url(self) -> str:
        return self.sdk.base_url

    def url(self, path: str) -> str:
        return urljoin(f"{self.sdk.base_url}/", path.lstrip("/"))

    def _backoff(self, attempt: int) -> float:
        return min(2**attempt, 60) * random.uniform(0.5, 1.5)

    def get(self, path: str, params: dict[str, Any] | None = None) -> tuple[Any, httpx.Headers]:
        """One GET with the plan's retry policy. Returns (json, headers)."""
        url = self.url(path)
        last_error: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            self.limiter.acquire()
            try:
                response = self.sdk.client.get(url, params=params)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                wait = self._backoff(attempt)
                log.warning("network error on %s (%s); retry in %.1fs", path, exc, wait)
                self.retries += 1
                self._sleep(wait)
                continue
            self.requests += 1
            self.limiter.observe(rate_limit_info(response.headers))

            if response.status_code == 429:
                self.throttled += 1
                err = TangoRateLimitError("rate limited", 429, _body(response))
                wait = err.wait_in_seconds
                if wait is None and self.limiter.info is not None:
                    wait = self.limiter.info.reset
                if err.limit_type == "daily" or (wait is not None and wait > 3600):
                    raise QuotaExhausted(err.detail or "daily quota exhausted", wait_seconds=wait)
                wait = min(wait or self._backoff(attempt), self.max_wait_seconds)
                log.warning("burst limit hit on %s; waiting %ss", path, wait)
                self.retries += 1
                self._sleep(wait)
                last_error = err
                continue
            if response.status_code >= 500:
                wait = self._backoff(attempt)
                log.warning("HTTP %s on %s; retry in %.1fs", response.status_code, path, wait)
                last_error = TangoAPIError(f"HTTP {response.status_code}", response.status_code)
                self.retries += 1
                self._sleep(wait)
                continue

            raise_for_status(response)
            data = response.json() if response.content else {}
            return data, response.headers
        raise RetriesExhausted(f"{path}: gave up after {MAX_ATTEMPTS} attempts ({last_error})")

    def get_page(self, path: str, params: dict[str, Any] | None = None) -> Page:
        data, headers = self.get(path, params)
        count_type = headers.get("X-Results-CountType")
        return to_page(data, self.url(path), count_type.lower() if count_type else None)

    def version(self) -> dict[str, Any]:
        """``GET /api/version/``: costs one request and refreshes the quota headers."""
        data, _ = self.get("/api/version/")
        return data if isinstance(data, dict) else {"version": data}
