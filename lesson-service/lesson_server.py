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

from lesson_pack import build_pack, parse_embeddings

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

        # any 2xx is a success - their API uses 200 and 201 interchangeably
        if not (200 <= r.status_code < 300):
            raise HTTPException(
                502, f"upstream login failed ({r.status_code}): {r.text[:300]}")

        try:
            payload = r.json()
        except Exception:
            raise HTTPException(502, f"login returned non-JSON: {r.text[:300]}")

        # their API can return a 2xx with success:false, so trust the flag
        if isinstance(payload, dict) and payload.get("success") is False:
            raise HTTPException(
                502, f"login rejected: {payload.get('message', 'unknown reason')}")

        body = payload.get("data") or {}

        # a student who has never changed their generated password comes back
        # with needsPasswordChange and a short-lived token that cannot read content
        if _find_flag(payload, "needsPasswordChange"):
            raise HTTPException(
                502, "this account still needs a password change - "
                     "reset it once via /auth/resetGeneratedPassword, then retry")

        token = _find_token(payload)
        if not token:
            raise HTTPException(
                502, "login succeeded but no token found anywhere in the response. "
                     f"top-level keys: {sorted(payload.keys()) if isinstance(payload, dict) else type(payload).__name__}. "
                     "Call GET /debug/login to see the raw body.")

        self.token = token
        self.fetched_at = time.time()
        return token

    async def headers(self, client: httpx.AsyncClient) -> dict:
        if not self.token:
            await self.login(client)
        return {"Authorization": f"Bearer {self.token}"}


session = Session()


def _find_token(obj: Any) -> str | None:
    """Walk the response for the first token-looking key, whatever the envelope."""
    keys = ("accessToken", "access_token", "token", "jwt", "idToken")
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k in keys:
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


async def upstream_get(path: str, params: dict | None = None) -> Any:
    """GET with auth, retrying once after a fresh login on 401."""
    async with httpx.AsyncClient(timeout=45) as client:
        headers = await session.headers(client)
        r = await client.get(f"{UPSTREAM}{path}", params=params, headers=headers)

        if r.status_code in (401, 403):
            await session.login(client)
            headers = await session.headers(client)
            r = await client.get(f"{UPSTREAM}{path}", params=params, headers=headers)

        if not (200 <= r.status_code < 300):
            raise HTTPException(
                502, f"upstream {path} -> {r.status_code}: {r.text[:300]}")

        data = r.json()
        if isinstance(data, dict) and data.get("success") is False:
            raise HTTPException(
                502, f"upstream {path} rejected: {data.get('message', 'unknown')}")
        return data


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

    # section-level vectors, if the backend has generated them for this topic.
    # Missing embeddings are not fatal - the client falls back to keyword search.
    embeddings = {}
    try:
        rows = await upstream_get(f"/content/topics/{topic_id}/embeddings",
                                  params={"readingLevel": readingLevel})
        embeddings = parse_embeddings(rows)
    except HTTPException as e:
        print(f"[pack] no embeddings for {topic_id}: {e.detail}")

    pack = build_pack(topic, readingLevel, embeddings)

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


@app.get("/lesson/topics/{topic_id}/embeddings")
async def raw_embeddings(topic_id: str,
                         readingLevel: str = Query("high_reading_level")):
    """What the backend actually has - useful for checking coverage and dims."""
    rows = await upstream_get(f"/content/topics/{topic_id}/embeddings",
                              params={"readingLevel": readingLevel})
    parsed = parse_embeddings(rows)
    chunks = [c for lst in parsed.values() for c in lst]
    dims = {len(c["vector"]) for c in chunks}
    return {
        "topicId": topic_id,
        "readingLevel": readingLevel,
        "rowsReturned": len(rows) if isinstance(rows, list) else 0,
        "sectionContents": len(parsed),
        "chunksParsed": len(chunks),
        "chunksPerContent": {cid: len(lst) for cid, lst in parsed.items()},
        "dimensions": sorted(dims),
        "sampleTextSource": chunks[0]["textSource"][:200] if chunks else None,
    }


@app.get("/debug/sections/{topic_id}")
async def debug_sections(topic_id: str,
                         readingLevel: str = Query("high_reading_level")):
    """
    How distinguishable are the section vectors from each other?

    Section-level routing can only work if sections sit apart in the vector
    space. If every pair is ~0.95 similar, dense routing will be just as
    ambiguous as the lexical version was, and document-first search is the
    better design.
    """
    pack = await get_lesson_pack(topic_id, readingLevel)
    secs = [s for s in pack["sections"] if "embedding" in s]
    total_chunks = sum(len(s.get("chunks", [])) for s in pack["sections"])

    if len(secs) < 2:
        return {"error": "need at least two sections with embeddings",
                "sectionsWithEmbedding": len(secs)}

    def cos(a, b):
        return sum(x * y for x, y in zip(a, b))

    pairs = []
    for i in range(len(secs)):
        for j in range(i + 1, len(secs)):
            pairs.append({
                "a": secs[i]["title"], "b": secs[j]["title"],
                "similarity": round(cos(secs[i]["embedding"], secs[j]["embedding"]), 4),
            })
    pairs.sort(key=lambda p: -p["similarity"])

    sims = [p["similarity"] for p in pairs]
    mean = sum(sims) / len(sims)

    if mean > 0.90:
        verdict = ("Sections are nearly identical in vector space. Section-level "
                   "routing will not discriminate - use document-first search.")
    elif mean > 0.75:
        verdict = ("Sections overlap heavily. Routing will work for distinctive "
                   "questions but tie often - always search the top two.")
    else:
        verdict = "Sections are well separated. Section-first routing should work."

    return {
        "topicTitle": pack["topicTitle"],
        "sectionsWithEmbedding": len(secs),
        "routingChunks": total_chunks,
        "meanPairwiseSimilarity": round(mean, 4),
        "min": min(sims), "max": max(sims),
        "verdict": verdict,
        "mostSimilarPairs": pairs[:3],
        "leastSimilarPairs": pairs[-3:],
    }


@app.get("/debug/embeddings-raw/{topic_id}")
async def debug_embeddings_raw(topic_id: str,
                               readingLevel: str = Query("high_reading_level")):
    """Why some rows fail to parse - shape, nulls, chunking, duplicates."""
    rows = await upstream_get(f"/content/topics/{topic_id}/embeddings",
                              params={"readingLevel": readingLevel})
    if not isinstance(rows, list):
        return {"error": "expected a list", "got": type(rows).__name__}

    report = []
    for r in rows:
        emb = r.get("embedding")
        report.append({
            "sectionContentId": r.get("sectionContentId"),
            "chunkIndex": r.get("chunkIndex"),
            "embeddingType": type(emb).__name__,
            "embeddingEmpty": emb in (None, "", []),
            "modelName": r.get("modelName"),
            "textSourceStart": (r.get("textSource") or "")[:70],
        })

    ids = [r.get("sectionContentId") for r in rows]
    return {
        "rows": len(rows),
        "uniqueSectionContentIds": len(set(i for i in ids if i)),
        "nullEmbeddings": sum(1 for r in report if r["embeddingEmpty"]),
        "detail": report,
    }


@app.get("/debug/login")
async def debug_login():
    """Raw login response, so a shape mismatch is visible instead of guessed at."""
    if not EMAIL or not PASSWORD:
        return {"error": "set OIEDU_EMAIL and OIEDU_PASSWORD"}

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{UPSTREAM}/auth/login",
                              json={"email": EMAIL, "password": PASSWORD})
        try:
            body = r.json()
        except Exception:
            body = {"_raw": r.text[:2000]}

    # never echo the token itself
    def redact(o):
        if isinstance(o, dict):
            return {k: ("<token len %d>" % len(v)) if isinstance(v, str) and len(v) > 40 else redact(v)
                    for k, v in o.items()}
        if isinstance(o, list):
            return [redact(x) for x in o]
        return o

    return {
        "url": f"{UPSTREAM}/auth/login",
        "email": EMAIL,
        "status": r.status_code,
        "tokenFound": bool(_find_token(body)),
        "needsPasswordChange": _find_flag(body, "needsPasswordChange"),
        "body": redact(body),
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