"""
The retrieval / extractive-chat surface the Unity client consumes (RETRIEVAL_CHAT_API.md
§3.1-3.4), served as an authenticating proxy over the real backend.

The client sends no credentials and no Bearer token - this wrapper logs in with the
service account (see upstream.py) and forwards each request, passing the upstream
status and body straight through:

    GET  /offline-ai/topics                       assigned lessons for the account
    GET  /offline-ai/topics/{id}/pack             200 (raw bytes) / 304 / 409, ETag preserved
    POST /offline-ai/topics/{id}/generations      build a pack (after a 409)
    GET  /offline-ai/generations/{generationId}   poll a generation
    GET  /offline-ai/topics/{id}/readiness        is a pack available?

The pack body is passed through byte-for-byte - the checksum is over the exact JSON,
so it must never be re-serialised - and the upstream ETag ("sha256-<checksum>") is
forwarded so If-None-Match / 304 keeps working end to end.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from upstream import proxy, session, UPSTREAM, PACK_READ_TIMEOUT

READING_LEVELS = {"low_reading_level", "mid_reading_level", "high_reading_level"}


def _validate_level(level: str) -> None:
    if level not in READING_LEVELS:
        raise HTTPException(400, f"unknown readingLevel: {level!r}")


def _json_or_502(r) -> object:
    try:
        return r.json()
    except Exception:
        raise HTTPException(502, "upstream returned a non-JSON response")


def _unwrap(payload: object) -> object:
    """Responses may be `{data: ...}` or bare - hand back the inner object."""
    if isinstance(payload, dict) and set(payload.keys()) <= {"data", "total", "message"} \
            and "data" in payload:
        return payload["data"]
    return payload


def build_router() -> APIRouter:
    router = APIRouter()

    # ---- assigned topics (discovery) ----------------------------------------
    @router.get("/offline-ai/topics")
    async def list_topics():
        """The lessons assigned to the service account - the client's topic picker."""
        r = await proxy("/content/topics")
        if not (200 <= r.status_code < 300):
            raise HTTPException(502, f"upstream /content/topics -> {r.status_code}")
        data = _unwrap(_json_or_502(r))
        topics = data if isinstance(data, list) else (data.get("data") or [])
        return {"topics": [
            {"topicId": t.get("id"), "topicTitle": t.get("title"),
             "subject": t.get("subject"), "language": t.get("language"),
             "updatedAt": t.get("updatedAt")}
            for t in topics
        ]}

    # ---- 3.1  GET pack -------------------------------------------------------
    @router.get("/offline-ai/topics/{topic_id}/pack")
    async def get_pack(topic_id: str, request: Request, readingLevel: str = Query(...)):
        _validate_level(readingLevel)

        inm = request.headers.get("if-none-match")
        r = await proxy(
            f"/offline-ai/topics/{topic_id}/pack",
            params={"readingLevel": readingLevel},
            req_headers={"If-None-Match": inm} if inm else None,
            read_timeout=PACK_READ_TIMEOUT,
        )

        etag = r.headers.get("etag")
        cache_headers = {"Cache-Control": "no-cache"}
        if etag:
            # present the strong `"sha256-<checksum>"` form the spec documents
            cache_headers["ETag"] = etag[2:] if etag.startswith("W/") else etag

        if r.status_code == 304:
            return Response(status_code=304, headers=cache_headers)
        if r.status_code == 409:
            raise HTTPException(409, "no current pack for this topic and reading level")
        if not (200 <= r.status_code < 300):
            raise HTTPException(502, f"upstream pack -> {r.status_code}")

        raw = r.content  # verbatim bytes - never json.loads/dumps
        cache_headers["Content-Length"] = str(len(raw))
        return Response(content=raw, media_type="application/json", headers=cache_headers)

    # ---- 3.2  POST generations ----------------------------------------------
    @router.post("/offline-ai/topics/{topic_id}/generations")
    async def create_generation(topic_id: str, body: dict = Body(default={})):
        level = (body or {}).get("readingLevel")
        if not level:
            raise HTTPException(400, "body must include readingLevel")
        _validate_level(level)

        r = await proxy(
            f"/offline-ai/topics/{topic_id}/generations",
            method="POST",
            json_body={"readingLevel": level},
        )
        if not (200 <= r.status_code < 300):
            raise HTTPException(502, f"upstream generations -> {r.status_code}")
        return {"data": _unwrap(_json_or_502(r))}

    # ---- 3.3  GET generation (poll) -----------------------------------------
    @router.get("/offline-ai/generations/{generation_id}")
    async def get_generation(generation_id: str):
        r = await proxy(f"/offline-ai/generations/{generation_id}")
        if r.status_code == 404:
            raise HTTPException(404, "unknown generation")
        if not (200 <= r.status_code < 300):
            raise HTTPException(502, f"upstream generation -> {r.status_code}")
        return {"data": _unwrap(_json_or_502(r))}

    # ---- 3.4  GET readiness --------------------------------------------------
    @router.get("/offline-ai/topics/{topic_id}/readiness")
    async def readiness(topic_id: str, readingLevel: str = Query(...)):
        _validate_level(readingLevel)
        r = await proxy(
            f"/offline-ai/topics/{topic_id}/readiness",
            params={"readingLevel": readingLevel},
        )
        if not (200 <= r.status_code < 300):
            raise HTTPException(502, f"upstream readiness -> {r.status_code}")
        return {"data": _unwrap(_json_or_502(r))}

    return router


def spec_error_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    """Errors in the shape §2 describes: a top-level `message` the client reads."""
    content: dict = {"message": exc.detail}
    headers = getattr(exc, "headers", None) or {}
    if "Retry-After" in headers:
        try:
            content["retryAfterSeconds"] = int(headers["Retry-After"])
        except (TypeError, ValueError):
            pass
    return JSONResponse(status_code=exc.status_code, content=content, headers=headers or None)
