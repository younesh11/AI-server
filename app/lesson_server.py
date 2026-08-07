"""
Lesson service - turns the live content API into packs the Unity client reads.

    pip install fastapi uvicorn httpx
    export OIEDU_EMAIL=studentsixteen@yopmail.com
    export OIEDU_PASSWORD=random123
    uvicorn lesson_server:app --host 0.0.0.0 --port 8001 --reload

One reading level per pack. The content API already filters by level, and
mixing levels would give the student the wrong wording.
"""

from __future__ import annotations

import os
import time
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from lesson_pack import build_pack

UPSTREAM = os.getenv("OIEDU_BASE", "https://dashboard-api.oiedu.co.uk/api/v1")
EMAIL    = os.getenv("OIEDU_EMAIL", "")
PASSWORD = os.getenv("OIEDU_PASSWORD", "")

READING_LEVELS = {"low_reading_level", "mid_reading_level", "high_reading_level"}

app = FastAPI(title="Lesson pack service")
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])


# ---------------------------------------------------------------------------
# Auth - one token, reused, refreshed on 401
# ---------------------------------------------------------------------------
class Session:
    def __init__(self):
        self.token: str | None = None
        self.fetched_at: float = 0.0

    async def login(self, client: httpx.AsyncClient) -> str:
        if not EMAIL or not PASSWORD:
            raise HTTPException(500, "set OIEDU_EMAIL and OIEDU_PASSWORD")

        r = await client.post(f"{UPSTREAM}/auth/login",
                              json={"email": EMAIL, "password": PASSWORD})
        if r.status_code != 200:
            raise HTTPException(502, f"upstream login failed ({r.status_code})")

        body = r.json().get("data") or {}

        # a student who has never changed their generated password comes back
        # with needsPasswordChange and a short-lived token that cannot read content
        if (body.get("user") or {}).get("needsPasswordChange"):
            raise HTTPException(
                502, "this account still needs a password change - "
                     "reset it once via /auth/resetGeneratedPassword, then retry")

        token = body.get("accessToken") or body.get("token")
        if not token:
            raise HTTPException(502, "login succeeded but returned no accessToken")

        self.token = token
        self.fetched_at = time.time()
        return token

    async def headers(self, client: httpx.AsyncClient) -> dict:
        if not self.token:
            await self.login(client)
        return {"Authorization": f"Bearer {self.token}"}


session = Session()


async def upstream_get(path: str, params: dict | None = None) -> Any:
    """GET with auth, retrying once after a fresh login on 401."""
    async with httpx.AsyncClient(timeout=45) as client:
        headers = await session.headers(client)
        r = await client.get(f"{UPSTREAM}{path}", params=params, headers=headers)

        if r.status_code == 401:
            await session.login(client)
            headers = await session.headers(client)
            r = await client.get(f"{UPSTREAM}{path}", params=params, headers=headers)

        if r.status_code != 200:
            raise HTTPException(502, f"upstream {path} -> {r.status_code}")
        return r.json()


# ---------------------------------------------------------------------------
# Cache - packs only change when the lesson does
# ---------------------------------------------------------------------------
_cache: dict[str, tuple[float, dict]] = {}
CACHE_TTL = 300


def cached(key: str) -> dict | None:
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    return None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/lesson/topics")
async def list_topics():
    """Everything the logged-in student can open."""
    data = await upstream_get("/content/topics")
    return {
        "topics": [
            {"id": t.get("id"), "title": t.get("title"),
             "subject": t.get("subject"), "updatedAt": t.get("updatedAt")}
            for t in (data.get("data") or [])
        ],
        "total": data.get("total"),
    }


@app.get("/lesson/courses")
async def list_courses():
    """Topics grouped by organisation and course."""
    return await upstream_get("/content/courses-topic")


@app.get("/lesson/topics/{topic_id}/pack")
async def get_lesson_pack(
    topic_id: str,
    readingLevel: str = Query("high_reading_level"),
    refresh: bool = Query(False),
):
    """
    The endpoint the Unity client calls.

    Fetches the topic at one reading level, parses the Quill deltas into
    standard / simple / example answers, pulls answers out of every activity
    type, and returns a section-structured pack.
    """
    if readingLevel not in READING_LEVELS:
        raise HTTPException(400, f"unknown readingLevel: {readingLevel}")

    key = f"{topic_id}:{readingLevel}"
    if not refresh:
        hit = cached(key)
        if hit:
            return hit

    topic = await upstream_get(f"/content/topics/{topic_id}",
                               params={"reading_level": readingLevel})

    pack = build_pack(topic, readingLevel)

    if pack["stats"]["documents"] == 0:
        raise HTTPException(
            404, f"topic has no content at {readingLevel} - try another level")

    _cache[key] = (time.time(), pack)
    return pack


@app.get("/lesson/topics/{topic_id}/readiness")
async def readiness(topic_id: str, readingLevel: str = Query("high_reading_level")):
    """Cheap probe so the client can decide before downloading the whole pack."""
    try:
        pack = await get_lesson_pack(topic_id, readingLevel)
    except HTTPException as e:
        return {"topicId": topic_id, "readingLevel": readingLevel,
                "ready": False, "reason": e.detail}
    return {
        "topicId": topic_id,
        "readingLevel": readingLevel,
        "ready": True,
        "topicTitle": pack["topicTitle"],
        "sections": pack["stats"]["sections"],
        "documents": pack["stats"]["documents"],
        "answerable": pack["stats"]["answerable"],
        "updatedAt": pack.get("updatedAt"),
    }


@app.get("/lesson/topics/{topic_id}/sections")
async def sections_only(topic_id: str,
                        readingLevel: str = Query("high_reading_level")):
    """Just the tree - titles and summaries, no document bodies."""
    pack = await get_lesson_pack(topic_id, readingLevel)
    return {
        "topicId": pack["topicId"],
        "topicTitle": pack["topicTitle"],
        "sections": [
            {"id": s["id"], "index": s["index"], "title": s["title"],
             "summary": s["summary"], "documentCount": len(s["documentIds"])}
            for s in pack["sections"]
        ],
    }


@app.get("/health")
async def health():
    return {
        "ok": True,
        "upstream": UPSTREAM,
        "credentials": bool(EMAIL and PASSWORD),
        "authenticated": session.token is not None,
        "cached": list(_cache.keys()),
    }