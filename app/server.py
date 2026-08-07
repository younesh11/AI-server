"""
Mock of the offline-AI pack API.

Serves the pack bytes VERBATIM - never re-serialises - because
packChecksumSha256 is computed over the exact JSON string. Pretty-printing,
key reordering or float rounding would invalidate it.

    pip install fastapi uvicorn
    uvicorn server:app --host 0.0.0.0 --port 8000 --reload

Put the pack files next to this script in ./packs/
"""

from pathlib import Path
from datetime import datetime, timezone
import json
import os
import uuid

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

def _find_pack_dir() -> Path:
    """PACK_DIR env var wins; otherwise look for the usual folder names."""
    if os.getenv("PACK_DIR"):
        return Path(os.environ["PACK_DIR"]).expanduser().resolve()

    here = Path(__file__).parent
    for candidate in (here / "data", here / "packs", here):
        if (candidate / "manifest.json").exists():
            return candidate
    return here / "data"          # nothing found - report this path in the error


PACK_DIR = _find_pack_dir()
print(f"[pack-api] serving packs from: {PACK_DIR}")

app = FastAPI(title="Offline AI Pack API (mock)")

# Unity Editor / WebGL will send preflight requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

READING_LEVELS = {"low_reading_level", "mid_reading_level", "high_reading_level"}

# in-memory record of "generation" jobs so the client's poll loop has something to talk to
_generations: dict[str, dict] = {}


def _manifest() -> dict:
    path = PACK_DIR / "manifest.json"
    if not path.exists():
        raise HTTPException(500, f"manifest.json not found in {PACK_DIR}")
    return json.loads(path.read_text())


def _pack_path(reading_level: str) -> Path:
    return PACK_DIR / f"pack-{reading_level}.json"


def _pack_entry(reading_level: str) -> dict | None:
    for p in _manifest().get("packs", []):
        if p["readingLevel"] == reading_level:
            return p
    return None


# ---------------------------------------------------------------------------
# The endpoint that matters
# ---------------------------------------------------------------------------
@app.get("/offline-ai/topics/{topic_id}/pack")
def get_pack(topic_id: str, readingLevel: str = Query(...)):
    if readingLevel not in READING_LEVELS:
        raise HTTPException(400, f"unknown readingLevel: {readingLevel}")

    path = _pack_path(readingLevel)
    if not path.exists():
        raise HTTPException(404, f"no pack for {readingLevel}")

    raw = path.read_bytes()          # verbatim - do NOT json.loads/dumps

    entry = _pack_entry(readingLevel) or {}
    headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(raw)),
        "X-Pack-Checksum": entry.get("packChecksumSha256", ""),
        "Cache-Control": "public, max-age=86400",
    }
    return Response(content=raw, media_type="application/json", headers=headers)


# ---------------------------------------------------------------------------
# Supporting endpoints the client calls first
# ---------------------------------------------------------------------------
@app.get("/offline-ai/topics/{topic_id}/readiness")
def readiness(topic_id: str, readingLevel: str = Query(...)):
    entry = _pack_entry(readingLevel)
    ready = entry is not None and _pack_path(readingLevel).exists()
    return {
        "topicId": topic_id,
        "readingLevel": readingLevel,
        "ready": ready,
        "packChecksumSha256": (entry or {}).get("packChecksumSha256"),
        "bytes": (entry or {}).get("bytes"),
        "documents": (entry or {}).get("documents"),
        "contentVersion": _manifest().get("contentVersion"),
    }


@app.post("/offline-ai/topics/{topic_id}/generations")
def create_generation(topic_id: str, body: dict | None = None):
    gid = str(uuid.uuid4())
    _generations[gid] = {
        "generationId": gid,
        "topicId": topic_id,
        "readingLevel": (body or {}).get("readingLevel", "high_reading_level"),
        "status": "completed",          # mock: packs already exist
        "progress": 1.0,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    return _generations[gid]


@app.get("/offline-ai/generations/{generation_id}")
def get_generation(generation_id: str):
    gen = _generations.get(generation_id)
    if not gen:
        raise HTTPException(404, "unknown generation")
    return gen


# ---------------------------------------------------------------------------
# Persona + intents - the chat's voice, shipped as data not code
# ---------------------------------------------------------------------------
@app.get("/offline-ai/persona")
def get_persona(language: str = Query("en")):
    path = PACK_DIR / f"persona-{language}.json"
    if not path.exists():
        raise HTTPException(404, f"no persona for language '{language}'")
    return Response(content=path.read_bytes(), media_type="application/json",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/offline-ai/intents")
def get_intents(language: str = Query("en")):
    path = PACK_DIR / f"intents-{language}.json"
    if not path.exists():
        raise HTTPException(404, f"no intents for language '{language}'")
    return Response(content=path.read_bytes(), media_type="application/json",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/offline-ai/languages")
def list_languages():
    langs = sorted({p.stem.split("-", 1)[1] for p in PACK_DIR.glob("persona-*.json")})
    return {"languages": langs}


EMBED_MODEL_FILENAME = "all-MiniLM-L6-v2-Q4_K_M.gguf"


def _embed_model_path():
    """Accept either the canonical name or the lowercase HF download name."""
    for name in (EMBED_MODEL_FILENAME, "all-minilm-l6-v2-q4_k_m.gguf"):
        p = PACK_DIR / name
        if p.exists():
            return p
    return None


@app.get("/offline-ai/models/query-embedding/artifact")
def embedding_artifact():
    path = _embed_model_path()
    if path is None:
        raise HTTPException(404, f"embedding model not found in {PACK_DIR}")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=EMBED_MODEL_FILENAME,
        headers={"Cache-Control": "public, max-age=31536000"},
    )


@app.get("/offline-ai/models/query-embedding/manifest")
def embedding_manifest():
    """Where the client fetches MiniLM from. Point url at wherever you host it."""
    return {
        "id": "sentence-transformers/all-MiniLM-L6-v2",
        "artifactFilename": "all-MiniLM-L6-v2-Q4_K_M.gguf",
        "quantization": "Q4_K_M",
        "dimensions": 384,
        "pooling": "mean",
        "normalization": "l2",
        "checksumSha256":
            "d065497b3699fb74be7645e43029a78dc2c34c4203e931c03954765d9d83d20f",
        "url": "/offline-ai/models/query-embedding/artifact",
        "bytes": (_embed_model_path().stat().st_size if _embed_model_path() else None),
        "available": _embed_model_path() is not None,
    }


# ---------------------------------------------------------------------------
# On-device answer LLM (LFM2) - downloaded once, exactly like the embedder
# ---------------------------------------------------------------------------
ANSWER_MODEL_FILENAME = "LFM2.5-230M-Q4_K_M.gguf"
ANSWER_MODEL_SHA256 = \
    "02e773bbba1c58f9f4fe98ae02bedbaa2a788d953d123de12021e5e205cc5041"


def _answer_model_path():
    """Accept the canonical name or its lowercase variant."""
    for name in (ANSWER_MODEL_FILENAME, ANSWER_MODEL_FILENAME.lower()):
        p = PACK_DIR / name
        if p.exists():
            return p
    return None


@app.get("/offline-ai/models/answer-llm/artifact")
def answer_artifact():
    path = _answer_model_path()
    if path is None:
        raise HTTPException(404, f"answer model not found in {PACK_DIR}")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=ANSWER_MODEL_FILENAME,
        headers={"Cache-Control": "public, max-age=31536000"},
    )


@app.get("/offline-ai/models/answer-llm/manifest")
def answer_manifest():
    """Where the client fetches the LFM2 answer model from."""
    path = _answer_model_path()
    return {
        "id": "LiquidAI/LFM2.5-230M",
        "artifactFilename": ANSWER_MODEL_FILENAME,
        "quantization": "Q4_K_M",
        "contextLength": 4096,
        "checksumSha256": ANSWER_MODEL_SHA256,
        "url": "/offline-ai/models/answer-llm/artifact",
        "bytes": (path.stat().st_size if path else None),
        "available": path is not None,
    }


@app.get("/offline-ai/topics")
def list_topics():
    m = _manifest()
    return {
        "topics": [{
            "topicId": m.get("topicId"),
            "topicTitle": m.get("topicTitle"),
            "readingLevels": [p["readingLevel"] for p in m.get("packs", [])],
        }]
    }


@app.get("/health")
def health():
    return {
        "ok": True,
        "packsFound":    sorted(p.name for p in PACK_DIR.glob("pack-*.json")),
        "personasFound": sorted(p.name for p in PACK_DIR.glob("persona-*.json")),
        "intentsFound":  sorted(p.name for p in PACK_DIR.glob("intents-*.json")),
        "embedModel":    (_embed_model_path().name if _embed_model_path() else None),
        "answerModel":   (_answer_model_path().name if _answer_model_path() else None),
    }
