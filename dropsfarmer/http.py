"""HTTP plumbing on top of curl_cffi, with retries so one hiccup doesn't kill the farm."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any

from curl_cffi import AsyncSession
from curl_cffi.requests.exceptions import RequestException

log = logging.getLogger("dropsfarmer.http")

RETRY_STATUSES = {429, 500, 502, 503, 504, 520, 521, 522, 524}


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: str = ""):
        super().__init__(f"HTTP {status} for {url}: {body[:200]}")
        self.status = status
        self.url = url
        self.body = body


class Http:
    """Thin async client. `impersonate` makes Cloudflare think we're a real browser."""

    def __init__(self, *, impersonate: str | None = None, headers: dict[str, str] | None = None,
                 timeout: float = 20.0, proxy: str | None = None):
        self.impersonate = impersonate
        self.base_headers = dict(headers or {})
        self.timeout = timeout
        self.proxy = proxy or None
        self._session: AsyncSession | None = None

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            kwargs: dict[str, Any] = {"timeout": self.timeout}
            if self.impersonate:
                kwargs["impersonate"] = self.impersonate
            if self.proxy:
                kwargs["proxy"] = self.proxy
            self._session = AsyncSession(**kwargs)
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            try:
                await self._session.close()
            finally:
                self._session = None

    async def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                      retries: int = 4, ok_statuses: tuple[int, ...] | None = None, **kwargs: Any):
        """Send a request, retrying network errors and 429/5xx with exponential backoff.

        Raises HttpError for any other non-2xx status (unless listed in ok_statuses).
        """
        merged = {**self.base_headers, **(headers or {})}
        delay = 2.0
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = await self.session.request(method, url, headers=merged, **kwargs)
            except RequestException as exc:  # DNS, reset, timeout...
                last_exc = exc
                log.debug("%s %s failed (%s), attempt %d", method, url, exc, attempt + 1)
            else:
                if ok_statuses and resp.status_code in ok_statuses:
                    return resp
                if 200 <= resp.status_code < 300:
                    return resp
                if resp.status_code not in RETRY_STATUSES or attempt == retries:
                    raise HttpError(resp.status_code, url, _safe_text(resp))
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                last_exc = HttpError(resp.status_code, url, _safe_text(resp))
                log.debug("%s %s -> %s, retrying", method, url, resp.status_code)
            if attempt < retries:
                await asyncio.sleep(delay + random.uniform(0, 1))
                delay = min(delay * 2, 60)
        assert last_exc is not None
        raise last_exc

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        resp = await self.request("GET", url, **kwargs)
        return parse_json(resp)

    async def post_json(self, url: str, **kwargs: Any) -> Any:
        resp = await self.request("POST", url, **kwargs)
        return parse_json(resp)


def _safe_text(resp: Any) -> str:
    try:
        return resp.text or ""
    except Exception:  # pragma: no cover - binary garbage
        return ""


def parse_json(resp: Any) -> Any:
    text = _safe_text(resp)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        snippet = text[:200].replace("\n", " ")
        if "cloudflare" in text.lower() or "<html" in text.lower():
            raise HttpError(resp.status_code, str(resp.url),
                            "Got an HTML page instead of JSON (Cloudflare challenge?)") from exc
        raise HttpError(resp.status_code, str(resp.url), f"Invalid JSON: {snippet}") from exc
