# Offline AI Pack API (retrieval / extractive chat)

Integration reference for building lesson chat on a new client.

Field names, types, and required/optional status are exact — the client rejects a
response that violates them. Sample *values* are illustrative.

---

## 1. How the chat works

**The backend does not answer questions.** It compiles a lesson into an *offline AI
pack*: a signed JSON bundle of pre-chunked, pre-embedded lesson documents plus a
PageIndex tree. The client downloads the pack once per topic + reading level, caches
it, and then answers every learner question **locally** by ranking documents in that
pack and returning authored text verbatim.

That makes the answers extractive: no text is generated, so nothing can be
hallucinated, and chat keeps working with no network.

Optionally, a device that passes a capability tier can also download a
query-embedding model (adds vector ranking and the off-topic gate) and a small
generative model (rephrases grounded extracts). Neither is required — retrieval
works lexically without them.

---

## 2. Base URL and transport

| Environment | Base URL |
| --- | --- |
| Release | `https://d17au5u0ma5gfz.cloudfront.net/api/v1` |
| Local dev | `http://127.0.0.1:8006/api/v1` (`http://10.0.2.2:8006/api/v1` from an Android emulator) |

Every request:

```
Content-Type: application/json
Accept: application/json
Authorization: Bearer <accessToken>
```

Transport settings worth mirroring:

- Connect 15 s, send 15 s, receive 30 s — except the pack download, which needs a
  **120 s** receive timeout.
- Retry with backoff `2^attempt - 1` seconds, max 3 retries, and only for
  connect/send/receive timeouts, connection errors, and HTTP >= 500. Never retry a
  409 — it is a real outcome, not a failure.

### Response envelope

Responses may be either `{ "data": { ... } }` or the bare object. Unwrap `data`
when present. Examples below show the enveloped form.

### Error shape

Read the message from, in order: `message` as a validation array
(`[{"field": "...", "errors": ["..."]}]`), `error.message`, `message`, `error`.
An optional integer `retryAfterSeconds` at the top level should be honoured.

---

## 3. Endpoints

### 3.1 `GET /offline-ai/topics/{topicId}/pack` — download the pack

The main call. Everything else is orchestration around it.

**Query**

| Param | Required | Values |
| --- | --- | --- |
| `readingLevel` | yes | `low_reading_level` \| `mid_reading_level` \| `high_reading_level` |

**Headers**

```
If-None-Match: "sha256-<packChecksumSha256 of the cached copy>"
```

**Three valid outcomes — do not treat any of them as an error:**

| Status | Meaning | Action |
| --- | --- | --- |
| `200` | Pack body follows | Verify checksum, store, use |
| `304` | Cached copy is current | Use cache as-is |
| `409` | No current pack exists for this topic + reading level | Trigger generation (3.2) and poll (3.3) |

Read the 200 body as **raw text**, not as a parsed object — the checksum is computed
over exact JSON bytes. Full schema in §4.

### 3.2 `POST /offline-ai/topics/{topicId}/generations` — build a pack

Sent **only** after a 409. It asks the backend to compile the lesson: chunk it, embed
each chunk, build the PageIndex tree, sign the bundle. A 409 means either the topic
was never packed, or its content changed and the existing pack is stale.

Generation is client-triggered, so the backend must be idempotent and dedupe
concurrent requests — many devices opening the same new topic will all post within
seconds of each other.

**Request**

```json
{ "readingLevel": "low_reading_level" }
```

**Response**

```json
{
  "data": {
    "generationId": "11111111-1111-4111-8111-111111111111",
    "topicId": "topic-1",
    "readingLevel": "low_reading_level",
    "contentVersion": "aaaaaaaa…64 hex chars",
    "status": "pending",
    "active": false,
    "expectedDocumentCount": 42,
    "embeddedDocumentCount": 0,
    "error": null
  }
}
```

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `generationId` | string | yes | non-empty |
| `topicId` | string | yes | non-empty |
| `readingLevel` | string | yes | one of the three levels |
| `contentVersion` | string | yes | **must** match `^[0-9a-f]{64}$` |
| `status` | string | yes | `ready` and `failed` are the two to act on |
| `active` | bool | yes | ready **and** active = usable |
| `expectedDocumentCount` | int | yes | progress denominator |
| `embeddedDocumentCount` | int | yes | progress numerator |
| `error` | string\|null | no | show to the user when `status == "failed"` |

Ready: `status == "ready" && active == true`. Failed: `status == "failed"`.

### 3.3 `GET /offline-ai/generations/{generationId}` — poll

Returns the same object as 3.2. Poll every **2 s**, up to **60 attempts** (2 min),
then give up with "generation is still in progress".

### 3.4 `GET /offline-ai/topics/{topicId}/readiness` — is a pack available?

Query: `readingLevel` (same enum). Informational — the happy path skips it and goes
straight to 3.1.

```json
{
  "data": {
    "topicId": "topic-1",
    "readingLevel": "low_reading_level",
    "ready": true,
    "currentContentVersion": "aaaaaaaa…64 hex chars",
    "activeGenerationIsCurrent": true,
    "activeGeneration": { /* generation object, or null */ },
    "latestGeneration": { /* generation object, or null */ }
  }
}
```

`topicId`, `readingLevel`, `ready`, `currentContentVersion` (sha-256 hex) and
`activeGenerationIsCurrent` are required; both generation objects are nullable.

### 3.5 `GET /offline-ai/models/query-embedding/manifest` — optional vector ranking

Needed only for cosine ranking and the off-topic gate.

```json
{
  "data": {
    "schemaVersion": 1,
    "runtime": "onnxruntime",
    "modelId": "sentence-transformers/all-MiniLM-L6-v2",
    "dimensions": 384,
    "maxSequenceTokens": 256,
    "pooling": "mean",
    "normalization": "l2",
    "compatibleDocumentModelChecksumSha256": "d065497b…",
    "artifact": {
      "filename": "all-MiniLM-L6-v2.onnx",
      "downloadUrl": "https://…/all-MiniLM-L6-v2.onnx",
      "sizeBytes": 90876543,
      "checksumSha256": "…64 hex…"
    },
    "tokenizer": {
      "filename": "vocab.txt",
      "downloadUrl": "https://…/vocab.txt",
      "sizeBytes": 231508,
      "checksumSha256": "…64 hex…"
    }
  }
}
```

Reject the manifest unless: `schemaVersion == 1`, `runtime == "onnxruntime"`,
`dimensions == 384`, `pooling == "mean"`, `normalization == "l2"`,
`3 <= maxSequenceTokens <= 512`. Artifact filenames must contain no `/` or `\`;
URLs must be absolute http(s); `sizeBytes > 0`; checksums are 64-hex sha-256 and
must be verified after download.

Query embeddings must be produced exactly the way the pack's document embeddings
were: WordPiece tokenisation, mean pooling, L2 normalisation. A mismatched pipeline
silently ruins ranking rather than failing loudly.

### 3.6 `GET /offline-ai/models/generative/manifest` — optional on-device LLM

Only for devices that pass the capability tier check; irrelevant to extractive chat.

```json
{
  "data": {
    "schemaVersion": 1,
    "runtime": "llama.cpp",
    "models": [
      {
        "tier": 2,
        "modelId": "qwen2.5-1.5b-instruct",
        "architecture": "qwen2",
        "quantization": "Q4_K_M",
        "nativeContextTokens": 32768,
        "recommendedContextTokens": 2048,
        "minimumFreeMemoryMb": 1400,
        "promptFormat": {
          "systemPrefix": "<|im_start|>system\n",
          "userPrefix": "<|im_end|>\n<|im_start|>user\n",
          "assistantPrefix": "<|im_end|>\n<|im_start|>assistant\n",
          "stopStrings": ["<|im_end|>"]
        },
        "artifact": {
          "filename": "qwen2.5-1.5b-instruct-q4_k_m.gguf",
          "downloadUrl": "https://…/qwen2.5-1.5b-instruct-q4_k_m.gguf",
          "sizeBytes": 1073741824,
          "checksumSha256": "…64 hex…"
        }
      }
    ]
  }
}
```

Enforced: `runtime == "llama.cpp"`, `tier >= 2`, non-empty `models`,
`recommendedContextTokens <= nativeContextTokens`, positive `minimumFreeMemoryMb`,
at least one stop string, https-only artifact URLs, safe filenames (no `/`, `\`,
`..`). Pick the highest `tier` that is `<= deviceTier`; a null result (device below
every entry) is the normal low-tier case, not an error.

---

## 4. The pack schema

```json
{
  "packSchemaVersion": 1,
  "generationId": "11111111-1111-4111-8111-111111111111",
  "topicId": "topic-1",
  "readingLevel": "low_reading_level",
  "contentVersion": "aaaa…64 hex…",
  "retrievalSchemaVersion": 1,
  "model": {
    "id": "sentence-transformers/all-MiniLM-L6-v2",
    "revision": "artifact-sha256:d065497b3699fb74be7645e43029a78dc2c34c4203e931c03954765d9d83d20f",
    "artifactFilename": "all-MiniLM-L6-v2-Q4_K_M.gguf",
    "quantization": "Q4_K_M",
    "dimensions": 384,
    "checksumSha256": "d065497b3699fb74be7645e43029a78dc2c34c4203e931c03954765d9d83d20f",
    "pooling": "mean",
    "normalization": "l2"
  },
  "index": {
    "rootNodeId": "root",
    "nodes": [
      {
        "id": "root",
        "parentId": null,
        "kind": "topic",
        "sourceId": "topic-1",
        "title": "Computer Networks",
        "order": 0,
        "childNodeIds": ["section"],
        "documentIds": []
      },
      {
        "id": "section",
        "parentId": "root",
        "kind": "lesson_section",
        "sourceId": "section-1",
        "title": "Network basics",
        "order": 0,
        "childNodeIds": [],
        "documentIds": ["1111…64 hex…", "2222…64 hex…"]
      }
    ]
  },
  "documents": [
    {
      "id": "1111…64 hex…",
      "nodeId": "section",
      "sourceType": "authored_question_answer",
      "intents": ["answer", "explain"],
      "authority": "authored",
      "priority": 80,
      "canAnswer": true,
      "lessonSectionId": "section-1",
      "sectionContentId": "content-1",
      "sourceEntityId": "qa-1",
      "sourceUiId": null,
      "activityType": null,
      "questionText": "What is a computer network?",
      "answerText": "A computer network is a group of connected devices.",
      "text": "Question: What is a computer network? Answer: A computer network is a group of connected devices.",
      "chunkIndex": 0,
      "chunkCount": 1,
      "contentHash": "…64 hex…",
      "embedding": [0.0123, -0.0456, "… exactly 384 finite floats …"],
      "citation": {
        "topicTitle": "Computer Networks",
        "sectionTitle": "Network basics",
        "sectionIndex": 0,
        "activityType": null,
        "activityUiId": null
      }
    }
  ],
  "topicTitle": "Computer Networks",
  "createdAt": "2026-08-02T00:00:00.000Z",
  "packChecksumSha256": "…64 hex…"
}
```

### 4.1 Top level

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `packSchemaVersion` | int | yes | must equal `1` |
| `retrievalSchemaVersion` | int | yes | must equal `1` |
| `generationId` | string | yes | non-empty |
| `topicId` | string | yes | must equal the requested topic |
| `topicTitle` | string | yes | non-empty |
| `readingLevel` | string | yes | must equal the requested level |
| `contentVersion` | string | yes | sha-256 hex |
| `createdAt` | string\|null | no | ISO-8601, parsed to UTC |
| `packChecksumSha256` | string | yes | sha-256 hex, see §4.5 |
| `model` | object | yes | §4.2 |
| `index` | object | yes | §4.3 |
| `documents` | array | yes | non-empty, §4.4 |

### 4.2 `model` — the embedding model that produced the document vectors

All fields required: `id`, `revision`, `artifactFilename`, `quantization`,
`dimensions` (**must be 384**), `checksumSha256` (**must equal**
`d065497b3699fb74be7645e43029a78dc2c34c4203e931c03954765d9d83d20f` — reject packs
embedded with any other artifact), `pooling` (`mean`), `normalization` (`l2`).

### 4.3 `index` — the PageIndex tree

`rootNodeId` plus `nodes[]`. Each node: `id`, `parentId` (nullable), `kind`
(`topic` | `lesson_section` | …), `sourceId`, `title`, `order` (int),
`childNodeIds[]`, `documentIds[]`.

Structural rules to enforce: non-empty `nodes`, unique ids, `rootNodeId` present,
every `parentId` and every child id resolvable.

### 4.4 `documents[]`

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string | yes | sha-256 hex, unique in the pack |
| `nodeId` | string | yes | must resolve to a node in `index` |
| `sourceType` | string | yes | see table below |
| `intents` | string[] | yes | `answer`, `explain`, `hint`, `review`, `navigate`, `define` |
| `authority` | string | yes | provenance label, e.g. `authored` |
| `priority` | int | yes | clamped to 0–100 in ranking |
| `canAnswer` | bool | yes | `false` = may be retrieved as context, never shown as an answer |
| `lessonSectionId` | string\|null | no | drives "explain more" within a section |
| `sectionContentId` | string\|null | no | |
| `sourceEntityId` | string | yes | groups the chunks of one paragraph |
| `sourceUiId` | string\|null | no | for `keyword_definition` this is the human-readable term |
| `activityType` | string\|null | no | |
| `questionText` | string\|null | no | authored question, used for question-similarity |
| `answerText` | string\|null | no | the verbatim text shown as the extractive answer |
| `text` | string | yes | full searchable text of the chunk |
| `chunkIndex` / `chunkCount` | int | yes | ordering within `sourceEntityId` |
| `contentHash` | string | yes | sha-256 hex |
| `embedding` | float[] | yes | **exactly 384** finite values, L2-normalised |
| `citation` | object | yes | §4.4.1 |

Empty strings in optional string fields are normalised to `null`.

`sourceType` values the retrieval logic treats specially:

| `sourceType` | Role |
| --- | --- |
| `authored_question_answer` | Returned verbatim when the learner's question matches `questionText` |
| `keyword_definition` | Glossary entry; `sourceUiId` is the term |
| `paragraph` | Lesson prose; a valid "explain more" target |
| `activity_explanation` | Also a valid "explain more" target |
| `activity_hint` | Only surfaced under the `hint` intent |
| `learning_objective` | Scaffolding — held back unless directly asked for |
| `career_connection` | Scaffolding — same treatment |

#### 4.4.1 `citation`

`topicTitle` (required), `sectionTitle` (string\|null), `sectionIndex` (int\|null),
`activityType` (string\|null), `activityUiId` (string\|null).

### 4.5 Checksum verification (do not skip)

The pack is self-verifying. Recompute and compare against `packChecksumSha256`,
and refuse the pack on mismatch:

1. Build an object with **exactly these keys in this order**:
   `generationId`, `topicId`, `readingLevel`, `contentVersion`,
   `retrievalSchemaVersion`, `model`, `index`, `documents`
   — each value taken verbatim from the parsed pack.
2. Serialise to JSON with no added whitespace, preserving the original key order of
   nested objects and the original array order.
3. `sha256(utf8(json))`, hex, lowercase.

This is byte-sensitive. A plain `JsonSerializer` round-trip in C# will **not**
reproduce it: numbers must serialise exactly as received (notably the 384 floats per
document), key order must be preserved, and no spaces may be inserted. Parse into an
order-preserving DOM (`JsonDocument` / `JObject`) and re-serialise the raw tokens, or
have the backend expose the checksum payload directly. Validate this against a real
pack before building anything on top of it.

`packChecksumSha256` is also the ETag value: send it back as
`If-None-Match: "sha256-<value>"` to get a `304`.

---

## 5. Client flow

```
prepare(topicId, readingLevel):
  cached = localStore.read(topicId, readingLevel)          # stage: checkingCache

  try:                                                      # stage: checkingReadiness
    res = GET /offline-ai/topics/{topicId}/pack?readingLevel=…
          with If-None-Match when cached exists
  catch network error:
    if cached: return cached (currentVersionConfirmed = false)   # offline, still usable
    else: rethrow

  if res.status == 304:
     if !cached: error "server confirmed a pack we don't have"
     return cached (currentVersionConfirmed = true)

  if res.status == 200:
     pack = decodeAndVerify(res.bodyText)
     assert pack.topicId == topicId and pack.readingLevel == readingLevel
     if pack.packChecksumSha256 != cached?.packChecksumSha256: localStore.write(pack)
     return pack

  if res.status == 409:                                     # stage: generating
     gen = POST /offline-ai/topics/{topicId}/generations {readingLevel}
     while !(gen.status == "ready" && gen.active):
        if gen.status == "failed": error gen.error
        if attempts++ >= 60: error "still generating"
        sleep 2s
        gen = GET /offline-ai/generations/{gen.generationId}
                                                            # stage: downloading
     pack = GET …/pack (as above, no If-None-Match)
     assert pack.topicId, pack.readingLevel, pack.generationId == gen.generationId,
            pack.contentVersion == gen.contentVersion
     localStore.write(pack); return pack
```

Deduplicate concurrent `prepare` calls per `topicId::readingLevel` — keep a map of
in-flight operations so a screen rebuild cannot start a second download.

Stages worth surfacing in the UI: `checkingCache`, `checkingReadiness`,
`generating`, `downloading`, `ready`, `cachedOffline`.

---

## 6. Answering a question from the pack

**Tokenisation.** Lowercase, match `[\p{L}\p{N}]+`, drop tokens of length <= 1 and
stopwords, then light plural folding: length <= 3 unchanged; `…ies` → `…y` (when
length > 4); `…ss` unchanged; otherwise strip a trailing `s`. Document tokens come
from `questionText + answerText + text` joined. Section titles are deliberately
excluded — they repeat the topic's terms in every chunk and flatten the scores.

**Intent** is detected on the *raw* query, before stopword removal:
`hint`/`clue` → `hint`; `define`/`meaning`/(`what` + `is`/`are`) → `define`;
`explain`/`why`/`how` → `explain`; `review`/`recap`/`summary`/`summarize` → `review`;
`where`/`section` → `navigate`; otherwise `answer`.

**Per-document score.**

```
bm25            = Okapi BM25 (k1 = 1.2, b = 0.75, idf = ln(1 + (N - df + 0.5)/(df + 0.5)))
normalizedBm25  = bm25 <= 0 ? 0 : bm25 / (bm25 + 1)
coverage        = |queryTokens ∩ docTokens| / |queryTokens|
phrase          = |queryBigrams ∩ docBigrams| / |queryBigrams|   (falls back to coverage)
lexical         = 0.40*normalizedBm25 + 0.35*coverage + 0.25*phrase
vector          = (cosine(queryEmbedding, doc.embedding) + 1) / 2      (0 when no embedding)
hierarchy       = best title-token overlap walking up the index tree, decayed 0.9^depth
questionMatch   = token F1 vs doc.questionText, raised to 1.0 by a "<query> is …"
                  definition sentence, or by an exact keyword-term hit
intentBoost     = doc.intents.contains(intent) ? 1 : 0
priority        = clamp(doc.priority, 0, 100) / 100

lexical-only:  score = 0.60*lexical + 0.10*hierarchy + 0.15*questionMatch + 0.10*intentBoost + 0.05*priority
with vectors:  score = 0.32*lexical + 0.36*vector + 0.09*hierarchy + 0.12*questionMatch + 0.07*intentBoost + 0.04*priority
```

Drop scores <= 0. Sort by score desc, then `priority` desc, then `id` asc. Take the
top `limit` (default 5).

**Grounding** (used for display gating, not ranking):
`max(lexical, questionMatch, clamp(vector*2 - 1, 0, 1))`.

**Choosing the answer.**

1. The best `authored_question_answer` whose `questionScore >= 0.72` wins outright;
   its `answerText` is the answer.
2. Otherwise, if the query — after stopword removal — is *exactly* one
   `keyword_definition`'s `sourceUiId` token set, return that definition.
3. Otherwise walk the ranked evidence and take the first *displayable* match,
   skipping any that:
   - has `canAnswer == false`;
   - has `grounding < 0.2`;
   - is an `authored_question_answer` with `questionScore < 0.6` — never show an
     authored answer to a question the learner did not ask;
   - is a scaffolding type (`learning_objective`, `career_connection`) with
     `questionScore < 0.5` — hold the first such match aside and use it only if
     nothing better survives.

   If nothing survives, tell the learner the lesson does not cover it. Do not show
   a weak match.
4. For a prose fallback, show a sentence-aligned excerpt (capped at ~320 characters)
   rather than the raw chunk.
5. "Explain more" continues from the same `sourceEntityId` by `chunkIndex`, then
   through the same `lessonSectionId` in authoring order, restricted to `paragraph`
   and `activity_explanation`. "I didn't get it" instead looks for a
   `keyword_definition` whose term is fully named in the subject.

**Dedicated meta answers**, checked before ranking: lesson-overview questions ("what
are we learning?") are answered from the section titles in `index`, and "learning
objectives" questions list every `learning_objective` document in authoring order.

**Off-topic gate** (needs query embeddings): build a scope profile from the pack's
`topicTitle`, section titles, `keyword_definition` terms, and `learning_objective`
texts; embed each entry; a question is on-subject when its **max** cosine against any
profile entry is `>= 0.25`. With no profile, admit everything — a broken gate must
never start refusing every question.

---

## 7. Integration checklist

- [ ] `GET …/pack` with `If-None-Match`; handle 200 / 304 / 409 as three distinct
      outcomes, not as success/failure.
- [ ] Verify `packChecksumSha256` before trusting a pack (§4.5) — prove your JSON
      re-serialisation matches against a real pack early.
- [ ] Persist the raw pack JSON per `topicId` + `readingLevel`; serve from cache when
      offline.
- [ ] Enforce the schema invariants: 384 dimensions, both schema versions == 1, the
      embedding model checksum, node/document referential integrity.
- [ ] Implement §6 ranking, or start lexical-only and add vectors later — the score
      blend already has a no-embedding branch.
- [ ] Only ever display `answerText` / `text` verbatim from the pack. The extractive
      path must not generate prose.
- [ ] Respect `canAnswer == false`: retrievable as context, never shown as an answer.
