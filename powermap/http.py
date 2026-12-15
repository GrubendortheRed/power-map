"""Small HTTP helper with retries and polite rate limiting."""
from __future__ import annotations

import time

import requests

USER_AGENT = "power-map research client (non-commercial)"

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT
_last_call: dict[str, float] = {}


def request(method: str, url: str, *, min_interval: float = 0.5, retries: int = 4, **kwargs):
    host = url.split("/")[2]
    wait = _last_call.get(host, 0) + min_interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    for attempt in range(retries):
        _last_call[host] = time.monotonic()
        resp = _session.request(method, url, timeout=60, **kwargs)
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(min(60, 2 ** attempt * 5))
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()
    return resp.json()


def get(url: str, **kwargs):
    return request("GET", url, **kwargs)


def post(url: str, **kwargs):
    return request("POST", url, **kwargs)
