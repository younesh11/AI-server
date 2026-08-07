# AI Teacher — backend services

Two small FastAPI services that feed the offline AI‑Teacher Unity client.

| Service | Port | Role |
|---|---|---|
| **`app/`** | **8000** | Mock **offline‑AI pack API** — serves lesson packs, persona, intents, and the two on‑device models (embedding + answer LLM). This is the endpoint the Unity client talks to. |
| **`lesson-service/`** | **8001** | **Live lesson builder** — logs into the OIEdu content API, converts a topic into a retrieval **pack** (sections, documents, embeddings). |

> Model weights (`*.gguf`) and virtual‑envs are **not** committed (they're large / downloadable). See [Models](#models).

---

## Requirements

- Python 3.10+
- `pip install fastapi "uvicorn[standard]" httpx`

---

## 1. `app/` — pack API (port 8000)

```bash
cd app
pip install fastapi "uvicorn[standard]"
uvicorn server:app --host 0.0.0.0 --port 8000 --reload
```

Serves the files in `app/data/` (packs, persona, intents, models).

**Endpoints**

| Method & path | What it returns |
|---|---|
| `GET /health` | status + which packs / models are present |
| `GET /offline-ai/topics` | the topic(s) in the manifest |
| `GET /offline-ai/topics/{topicId}/readiness?readingLevel=` | cheap "is the pack ready" probe |
| `GET /offline-ai/topics/{topicId}/pack?readingLevel=` | **the pack** (served verbatim so the checksum holds) |
| `POST /offline-ai/topics/{topicId}/generations` | mock generation job (returns `completed`) |
| `GET /offline-ai/generations/{id}` | poll a generation job |
| `GET /offline-ai/persona?language=en` | the chat's voice |
| `GET /offline-ai/intents?language=en` | intent phrases |
| `GET /offline-ai/languages` | available persona languages |
| `GET /offline-ai/models/query-embedding/manifest` · `/artifact` | MiniLM embedding model (manifest + download) |
| `GET /offline-ai/models/answer-llm/manifest` · `/artifact` | LFM2.5‑230M answer model (manifest + download) |

**Try it**
```bash
curl localhost:8000/health
curl localhost:8000/offline-ai/models/answer-llm/manifest
curl "localhost:8000/offline-ai/topics/TOPIC_ID/pack?readingLevel=high_reading_level"
```

`readingLevel` ∈ `low_reading_level` · `mid_reading_level` · `high_reading_level`.
Override the data folder with `PACK_DIR=/path uvicorn server:app ...`.

---

## 2. `lesson-service/` — live pack builder (port 8001)

Needs OIEdu content‑API credentials (set as env vars — never hard‑code them).

```bash
cd lesson-service
pip install -r requirements.txt

export OIEDU_EMAIL="you@example.com"
export OIEDU_PASSWORD="your-password"
# optional: export OIEDU_BASE="https://dashboard-api.oiedu.co.uk/api/v1"

uvicorn lesson_server:app --host 0.0.0.0 --port 8001 --reload
```

**Endpoints**

| Method & path | What it returns |
|---|---|
| `GET /health` | upstream URL, auth state, cache |
| `GET /lesson/topics` | every topic this account can open |
| `GET /lesson/courses` | topics grouped by org / course |
| `GET /lesson/topics/{id}/readiness?readingLevel=` | probe before downloading the pack |
| `GET /lesson/topics/{id}/sections?readingLevel=` | the section tree (titles + summaries) |
| `GET /lesson/topics/{id}/pack?readingLevel=` | **the built pack** (sections, documents, embeddings) |
| `GET /lesson/topics/{id}/embeddings?readingLevel=` | embedding coverage / dims |
| `GET /debug/sections/{id}` | how separable the section vectors are |
| `GET /debug/embeddings-raw/{id}` | why rows fail to parse |
| `GET /debug/login` | raw (redacted) login response |

Add `?refresh=true` to bypass the 5‑minute cache.

**Try it**
```bash
curl localhost:8001/health
curl localhost:8001/lesson/topics
curl "localhost:8001/lesson/topics/TOPIC_ID/pack?readingLevel=high_reading_level"
```

> Note: embeddings currently exist only for `high_reading_level` on the dev backend; low/mid packs build fine but come back without vectors (the client falls back to keyword search).

---

## Models

Downloaded once by the client from the `app` endpoints above; keep the `.gguf` files in `app/data/`.

```bash
cd app/data

# Embedding model (MiniLM, ~21MB)
curl -L -o all-MiniLM-L6-v2-Q4_K_M.gguf \
  "https://huggingface.co/dsouza889/all-MiniLM-L6-v2-Q4_K_M-GGUF/resolve/main/all-minilm-l6-v2-q4_k_m.gguf"

# Answer LLM (LFM2.5-230M, ~146MB)
curl -L -o LFM2.5-230M-Q4_K_M.gguf \
  "https://huggingface.co/unsloth/LFM2.5-230M-GGUF/resolve/main/LFM2.5-230M-Q4_K_M.gguf"
```

If a model file is missing, its `manifest` reports `available: false` and `/health` omits it — the client then skips that feature gracefully.

---

## Notes

- Both services enable permissive CORS for the Unity Editor / device.
- `lesson-service` logs in once and reuses the token, retrying on 401/403.
- Packs are cached 5 minutes per `(topic, readingLevel)`.
