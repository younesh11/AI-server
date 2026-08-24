# Offline AI Tutor — Architecture (simple, step-wise)

A learner chats with a lesson. The device answers **offline** from a downloaded lesson
**pack** — it ranks the pack's authored text and shows it verbatim. Nothing is generated,
so nothing can be made up, and chat works with no network.

---

## The two parts

1. **The wrapper** (server) — gets the pack to the device. Handles login + the real backend.
2. **The on-device chat** (client) — answers questions locally from the cached pack.

```
 Unity client ──download pack once──▶ Wrapper (:8000) ──Bearer──▶ Real backend (cloud)
      │                                (auto-login)
      └── cache pack, then answer every question OFFLINE (no network)
```

---

## Step-wise flow

### A. Get the pack (once per topic + reading level)
1. Client asks the **wrapper** for the topic's pack. No login, no token — the client stays simple.
2. Wrapper **auto-logs in** to the real backend, forwards the request with a Bearer token.
3. Backend returns one of: **200** (pack), **304** (your cached copy is current), **409** (needs building → wrapper triggers a build, client polls until ready).
4. Client **verifies the checksum** and **caches the raw pack** on the device.

### B. Load the pack (on device)
5. Parse the pack: a flat list of **documents** (each with text + a 384-number embedding) and a **PageIndex tree** (topic ▸ section ▸ content).
6. Build lookups + BM25 word statistics once.

### C. Answer a question (offline, per message)
7. **Safety check first** — self-harm / abuse / bullying → a caring response, always.
8. **Small talk?** greetings / thanks / "who are you" → persona voice.
9. **Follow-up?** "explain more" / "I'm confused" → continue on the current section.
10. **Meta?** "what are we learning" / "objectives" → answer from the section titles.
11. Otherwise **retrieve**: score every document, gate, and pick the answer (see below).
12. Reply = **authored text + suggestion chips**; remember what was shown.

### D. Retrieval core (step 11, the §6 algorithm)
1. Detect **intent** (answer / explain / define / hint / review / navigate).
2. **Tokenize** the query (lowercase, drop stopwords, light plural folding) + make word-pairs.
3. (optional) **Embed** the query into 384 numbers.
4. **Score every document** with one blend:
   `lexical (BM25 + word overlap + phrase) + vector (cosine) + hierarchy (title overlap up the tree) + question-match + intent + priority`.
5. **Grounding gate** — is the best hit actually good enough to show?
6. **Selection ladder** — matching authored Q&A wins → exact definition → best displayable passage → short prose excerpt → else "the lesson doesn't cover that."
7. **Diversity** — prefer passages the learner hasn't seen yet.

---

## The conversation layer (rides on top of retrieval)

Kept from the existing client, adapted to the new pack:

- **Confusion escalation:** hint → simpler (definition) → point at the section.
- **Explain more:** next chunk of the same content, then the rest of the section.
- **Diversity:** don't repeat passages already shown.
- **Topic-summary + chips:** if nothing is confident, give the section summary and offer that section's questions as tappable chips.
- **State remembered per chat:** current doc, current section, shown documents, confusion count, a short follow-up window.

---

## Tech used

| Layer | Tech |
|---|---|
| **Wrapper** (`app/`) | Python · FastAPI · httpx · uvicorn |
| **Real backend** | cloud service (theirs) — login + assigned lessons + pack build |
| **Pack format** | JSON · SHA-256 checksum · MiniLM 384-dim embeddings |
| **Reference chat engine** (`offline-chat/`) | Python (pure stdlib for lexical; `sentence-transformers` optional for dense) — the testable spec + validation |
| **Unity client** (built by the Unity dev) | C# · Unity 6 · UnityWebRequest · TextMeshPro |
| **On-device embedding model** | `all-MiniLM-L6-v2` (GGUF) via LLMUnity / llama.cpp |
| **On-device answer model** (optional) | `LFM2.5-230M` (GGUF) — grounded rephrasing only |

---

## Who builds what

- **Us:** the wrapper (done) + the Python reference chat engine (this folder) + the handoff docs.
- **Unity developer:** the C# client, implementing this same flow against the wrapper, using
  `RETRIEVAL_CHAT_API.md` (schema + retrieval spec) and this engine as the reference.

---

## Repo map

```
app/                 the wrapper (:8000) — auth proxy + local chat assets
offline-chat/        the Python reference chat engine
  pack.py            load + verify (checksum) + index the v1 pack        [Phase A ✓]
  retrieval.py       tokenize, intent, §6 scoring                        [Phase B ✓]
  answer.py          selection ladder, meta answers, continuations       [Phase C ✓]
  persona.py         persona voice + safety + conversation state         [Phase D ✓]
  chat.py            engine: conversation layer over §6 retrieval        [Phase D ✓]
  tests.py           regression suite (13 cases)                         [Phase E ✓]
  cli.py             chat REPL (--test to run the suite)                 [Phase E ✓]
RETRIEVAL_CHAT_API.md  the integration contract for the Unity dev
```
