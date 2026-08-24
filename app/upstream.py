"""
Authenticated proxy to the real content/retrieval backend.

The Unity client talks only to this wrapper: it never logs in, never sends a Bearer
token, never sees the upstream host. This module owns the session - it logs in once
with the service account, reuses the token, and refreshes it on a 401/403 - and
forwards requests with the transport rules from RETRIEVAL_CHAT_API.md §2 (15 s
connect/send, 30 s read, 120 s for the pack, retry with 2^attempt-1 backoff on
timeouts/connection errors/5xx, never on a 409).

Credentials come from the environment and are never logged or returned.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx
from fastapi import HTTPException

UPSTREAM = os.getenv("OIEDU_BASE", "https://d17au5u0ma5gfz.cloudfront.net/api/v1").rstrip("/")
EMAIL = os.getenv("OIEDU_EMAIL", "")
PASSWORD = os.getenv("OIEDU_PASSWORD", "")

# §2 transport
CONNECT_TIMEOUT = 15.0
SEND_TIMEOUT = 15.0
READ_TIMEOUT = 30.0
PACK_READ_TIMEOUT = 120.0
MAX_RETRIES = 3
RETRYABLE_STATUS = {500, 502, 503, 504}

_TOKEN_KEYS = ("accessToken", "access_token", "token", "jwt", "idToken")


def _find_token(obj: Any) -> str | None:
    """First token-looking value anywhere in the login response, whatever the envelope."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k in _TOKEN_KEYS:
                v = cur.get(k)
                if isinstance(v, str) and len(v) > 20:
                    return v
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def _find_flag(obj: Any, name: str) -> bool:
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if cur.get(name) is True:
                return True
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return False


class Session:
    """One shared upstream token, reused and refreshed on demand."""

    def __init__(self) -> None:
        self.token: str | None = None
        self.fetched_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def authenticated(self) -> bool:
        return self.token is not None

    async def login(self, client: httpx.AsyncClient) -> str:
        if not EMAIL or not PASSWORD:
            raise HTTPException(500, "server is missing OIEDU_EMAIL / OIEDU_PASSWORD")

        async with self._lock:
            r = await client.post(
                f"{UPSTREAM}/auth/login",
                json={"email": EMAIL, "password": PASSWORD},
                timeout=httpx.Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT,
                                      write=SEND_TIMEOUT, pool=CONNECT_TIMEOUT),
            )

            # the backend uses 200 and 201 interchangeably for success
            if not (200 <= r.status_code < 300):
                raise HTTPException(502, f"upstream login failed ({r.status_code})")

            try:
                payload = r.json()
            except Exception:
                raise HTTPException(502, "upstream login returned non-JSON")

            if isinstance(payload, dict) and payload.get("success") is False:
                raise HTTPException(502, f"login rejected: {payload.get('message', 'unknown reason')}")

            if _find_flag(payload, "needsPasswordChange"):
                raise HTTPException(502, "service account still needs a password change")

            token = _find_token(payload)
            if not token:
                raise HTTPException(502, "login succeeded but no token was found in the response")

            self.token = token
            self.fetched_at = time.time()
            return token

    async def headers(self, client: httpx.AsyncClient) -> dict:
        if not self.token:
            await self.login(client)
        return {"Authorization": f"Bearer {self.token}"}

    def invalidate(self) -> None:
        self.token = None


session = Session()


async def proxy(
    path: str,
    *,
    method: str = "GET",
    params: dict | None = None,
    req_headers: dict | None = None,
    json_body: Any = None,
    read_timeout: float = READ_TIMEOUT,
) -> httpx.Response:
    """
    Forward one request upstream with auth, returning the raw httpx.Response so the
    caller can pass status/body/ETag straight through. Retries per §2; refreshes the
    token once on 401/403. Never retries a 409 (it is a real outcome).
    """
    timeout = httpx.Timeout(connect=CONNECT_TIMEOUT, read=read_timeout,
                            write=SEND_TIMEOUT, pool=CONNECT_TIMEOUT)
    url = f"{UPSTREAM}{path}"
    tried_relogin = False
    last_error: Exception | None = None

    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(MAX_RETRIES + 1):
            if attempt:
                await asyncio.sleep(2 ** attempt - 1)  # §2 backoff: 1, 3, 7 s

            try:
                headers = await session.headers(client)
                if req_headers:
                    headers.update({k: v for k, v in req_headers.items() if v is not None})
                r = await client.request(method, url, params=params, headers=headers, json=json_body)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout,
                    httpx.WriteTimeout, httpx.PoolTimeout) as e:
                last_error = e
                continue  # retryable transport error

            # one token refresh, not counted against the retry budget
            if r.status_code in (401, 403) and not tried_relogin:
                tried_relogin = True
                session.invalidate()
                await session.login(client)
                try:
                    headers = await session.headers(client)
                    if req_headers:
                        headers.update({k: v for k, v in req_headers.items() if v is not None})
                    r = await client.request(method, url, params=params, headers=headers, json=json_body)
                except (httpx.ConnectError, httpx.TimeoutException) as e:
                    last_error = e
                    continue

            if r.status_code in RETRYABLE_STATUS and attempt < MAX_RETRIES:
                last_error = None
                continue

            return r

    raise HTTPException(504, f"upstream unreachable after {MAX_RETRIES} retries: {last_error}")
