# AI Teacher — backend wrapper

The **`app/`** service (port **8000**) is the single backend the Unity client talks to.
It is an **authenticating proxy**: the client sends no credentials and no Bearer token —
the wrapper logs in with the service account, forwards each request to the real content
backend, and passes the response straight back. It also serves the chat's own assets
(persona, intents, and the two on‑device model files) locally.

> The goal is to make the Unity side trivial: **one base URL, no auth, packs verbatim.**
> The client only implements UI + the on‑device retrieval described in
> [`RETRIEVAL_CHAT_API.md`](RETRIEVAL_CHAT_API.md).

| Piece | Role |
|---|---|
| **`app/`** (:8000) | Auth proxy over the backend (topics, pack, generations, readiness) **+** local persona / intents / model manifests. **This is what Unity talks to.** |
| `lesson-service/` (:8001) | Legacy v2 pack builder. Superseded by the proxy; kept for reference only. |

Model weights (`*.gguf`) and virtual‑envs are **not** committed (large / downloadable).
See [Models](#models).

---

## Run it

```bash
cd app
pip install -r requirements.txt

# service-account credentials (never hard-coded / committed - provided separately)
export OIEDU_EMAIL="you@example.com"
export OIEDU_PASSWORD="your-password"
# optional override (defaults to the release backend):
# export OIEDU_BASE="https://d17au5u0ma5gfz.cloudfront.net/api/v1"

uvicorn server:app --host 0.0.0.0 --port 8000 --reload
```

Check it:
```bash
curl localhost:8000/health              # upstream + auth state
curl localhost:8000/offline-ai/topics   # the lessons assigned to the account
```

> A phone/device needs your machine's LAN IP, e.g. `http://192.168.1.42:8000`.

---

## Endpoints the client uses

**Retrieval API** — proxied to the backend, behave exactly as
[`RETRIEVAL_CHAT_API.md`](RETRIEVAL_CHAT_API.md) §3 describes:

| Method & path | Returns |
|---|---|
| `GET /offline-ai/topics` | the lessons **assigned** to the account (topic picker) |
| `GET /offline-ai/topics/{id}/pack?readingLevel=` | the v1 pack — **200** (verbatim bytes) / **304** (with `If-None-Match`) / **409** (needs generation) |
| `POST /offline-ai/topics/{id}/generations` | build a pack after a 409 |
| `GET /offline-ai/generations/{id}` | poll a generation |
| `GET /offline-ai/topics/{id}/readiness?readingLevel=` | is a pack available? |

**Chat assets** — served locally by this app:

| Method & path | Returns |
|---|---|
| `GET /offline-ai/persona?language=en` | the teacher's voice |
| `GET /offline-ai/intents?language=en` | intent phrases + safety lexicon seed |
| `GET /offline-ai/languages` | available persona languages |
| `GET /offline-ai/models/query-embedding/manifest` · `/artifact` | MiniLM embedding model (GGUF) |
| `GET /offline-ai/models/answer-llm/manifest` · `/artifact` | LFM2.5‑230M answer model (GGUF) |
| `GET /health` | upstream URL, credential + auth state, local assets present |

`readingLevel` ∈ `low_reading_level` · `mid_reading_level` · `high_reading_level`.

Notes for the client:
- **Read the pack body as raw text** and verify `packChecksumSha256` (§4.5) before trusting it.
- Send `If-None-Match: "sha256-<cached checksum>"` to get a **304**; treat **409** as
  "trigger generation, then poll", not as an error.
- The embedding manifest is **GGUF‑shaped** (not the ONNX form in §3.5) — parity, not the
  runtime, guarantees ranking. See the reference client's parity gate.

---

## Handoff to the Unity developer

- **Integration contract:** [`RETRIEVAL_CHAT_API.md`](RETRIEVAL_CHAT_API.md) — the pack
  schema (§4), checksum (§4.5), the 200/304/409 + generation flow (§5), and the on‑device
  ranking / answer‑selection algorithm (§6).
- **Reference implementation:** the `ai-teacher` Unity project, branch
  `backup/current-pipeline` — a full working client (persona, safety lexicon, intent
  routing, hybrid retrieval, optional on‑device LLM). It targets the earlier v2 pack shape,
  so use it as a behavioural reference and re‑point its data layer at the v1 schema above.

---

## Models

Downloaded once by the client from the `app` endpoints above; keep the `.gguf` files in
`app/data/`.

```bash
cd app/data

# Embedding model (MiniLM, ~21MB)
curl -L -o all-MiniLM-L6-v2-Q4_K_M.gguf \
  "https://huggingface.co/dsouza889/all-MiniLM-L6-v2-Q4_K_M-GGUF/resolve/main/all-minilm-l6-v2-q4_k_m.gguf"

# Answer LLM (LFM2.5-230M, ~146MB)
curl -L -o LFM2.5-230M-Q4_K_M.gguf \
  "https://huggingface.co/unsloth/LFM2.5-230M-GGUF/resolve/main/LFM2.5-230M-Q4_K_M.gguf"
```

If a model file is missing its `manifest` reports `available: false` and `/health` omits it —
the client then skips that feature gracefully.

---

## Notes

- Permissive CORS for the Unity Editor / device.
- The wrapper logs in once, reuses the token, and refreshes it on a 401/403.
- Transport mirrors the spec (§2): 15 s connect/send, 30 s read (120 s for the pack),
  retry with `2^attempt − 1` backoff on timeouts / connection errors / 5xx — never on a 409.
- Credentials are read from the environment and are never logged or returned.
