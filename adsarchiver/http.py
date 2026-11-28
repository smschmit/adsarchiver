"""Shared HTTP session with retries and a simple rate limiter."""
from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class RateLimiter:
    def __init__(self, per_second: float):
        self.min_interval = 1.0 / per_second if per_second else 0
        self._last = 0.0

    def wait(self):
        now = time.monotonic()
        delta = now - self._last
        if delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last = time.monotonic()


def request(session: requests.Session, method: str, url: str, *, limiter: RateLimiter | None = None,
            attempts: int = 4, timeout: float = 60, **kw) -> requests.Response:
    """Send a request, retrying network errors, 429 and 5xx. Raises on final failure."""
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        if limiter:
            limiter.wait()
        try:
            r = session.request(method, url, timeout=timeout, **kw)
        except requests.RequestException as e:
            last_exc = e
            log.warning("%s %s failed (%s), attempt %d/%d", method, url.split("?")[0], type(e).__name__, attempt, attempts)
        else:
            if r.status_code not in RETRY_STATUS:
                if r.status_code >= 400:
                    raise HTTPError(r)
                return r
            last_exc = HTTPError(r)
            wait = float(r.headers.get("Retry-After") or 0)
            log.warning("%s %s -> %d, attempt %d/%d", method, url.split("?")[0], r.status_code, attempt, attempts)
            if wait:
                time.sleep(min(wait, 60))
                continue
        time.sleep(min(2 ** attempt, 30))
    assert last_exc
    raise last_exc


class HTTPError(RuntimeError):
    def __init__(self, r: requests.Response):
        body = r.text[:500] if r.text else ""
        super().__init__(f"{r.request.method} {r.url.split('?')[0]} -> {r.status_code}: {body}")
        self.response = r
        self.status_code = r.status_code
