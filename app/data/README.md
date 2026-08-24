# Offline AI packs — "Building fair AI: Ethics by design" 

#you need to change teacher name on personal based on teacher name from lesson

Exactly what `GET /offline-ai/topics/{topicId}/pack?readingLevel={level}` returns.
Rebuilt from the production dev database because the backend isn't deployed yet —
byte-identical to the API response, and verified by decoding each one through the
Flutter client's real `OfflineAiPack.decode`.

Topic: `d4fb4d34-023f-421d-8761-ace599d53b6e`

| File | Reading level | Documents | Size |
|---|---|---|---|
| `pack-low_reading_level.json`  | `low_reading_level`  | 51 | ~480 KB |
| `pack-mid_reading_level.json`  | `mid_reading_level`  | 51 | ~480 KB |
| `pack-high_reading_level.json` | `high_reading_level` | 51 | ~480 KB |

**One pack = one reading level.** They are separate API calls and separate
downloads; there is no combined pack. Same lesson, differently written.

## Mocking the API

```
GET /offline-ai/topics/{topicId}/pack?readingLevel=high_reading_level
    -> the contents of pack-high_reading_level.json, verbatim
```

The client also calls these before the pack, which you may need to stub:

```
GET  /offline-ai/topics/{topicId}/readiness?readingLevel=...   -> is a current pack ready
POST /offline-ai/topics/{topicId}/generations                  -> ask the server to build one
GET  /offline-ai/generations/{generationId}                    -> poll build progress
GET  /offline-ai/models/query-embedding/manifest               -> where to fetch MiniLM
```

## ⚠️ The checksum is verified on decode

`packChecksumSha256` = `sha256(JSON.stringify(checksumPayload))` where
`checksumPayload` is exactly:

```
{ generationId, topicId, readingLevel, contentVersion,
  retrievalSchemaVersion, model, index, documents }
```

**Key order matters**, and so does number formatting — the hash is over the
serialized string. If you re-serialize these files (pretty-print, reorder keys,
round floats) the checksum will no longer match and a strict client will reject
the pack. Serve the bytes as-is.

## What's inside

**`documents[]` — 51 retrieval units.** Not just prose; every activity type is
represented:

| sourceType | n | |
|---|---|---|
| `activity_hint` | 11 | hints for in-lesson activities |
| `paragraph` | 10 | the teaching text, split into chunks |
| `authored_question_answer` | 6 | teacher-written Q&A |
| `keyword_definition` | 5 | glossary terms |
| `career_connection` | 5 | how the topic maps to jobs |
| `plenary_question` | 5 | review prompts — **`canAnswer: false`** |
| `learning_objective` | 3 | what the lesson is for |
| `activity_explanation` | 2 | worked explanations |
| `correct_sequence` | 2 | ordering-activity answers |
| `correct_matching_pairs` | 1 | matching-activity answers |
| `completed_fill_blanks` | 1 | fill-in-the-blank answers |

Per document: `embedding` (384 floats, MiniLM-L6-v2, mean-pooled, L2-normalised),
`text`, `questionText`/`answerText`, `citation` (topic + section title),
`chunkIndex`/`chunkCount` for multi-chunk paragraphs, `lessonSectionId`,
`priority`, `intents`, and `canAnswer`.

**Respect `canAnswer: false`.** Plenary questions have no answer — showing one as
if it were an answer is a bug we already hit.

**`index`** — 35 PageIndex nodes: a topic root and its lesson sections, each
listing its `documentIds`. Used for hierarchy-aware routing.

**`model`** — the embedding contract. Any query vector must come from
`sentence-transformers/all-MiniLM-L6-v2`, 384 dims, mean pooling, L2 normalised,
or scores are meaningless. The client rejects mismatched dimensions outright.

## Two things worth knowing before optimising

**Embeddings are 84% of the payload** (~420 KB of ~500 KB). They're only usable
if you can embed the *query* on-device. With lexical-only retrieval (BM25 +
phrase + hierarchy) they're dead weight and can be stripped, taking a pack to
roughly 25 KB.

**Retrieval is not a relevance guarantee.** Measured on real packs, off-topic and
jailbreak probes still retrieve context at 0.32–0.44 grounding, against 0.46–1.00
for genuine questions. Don't treat "retrieval returned something" as "the
question was in scope".
