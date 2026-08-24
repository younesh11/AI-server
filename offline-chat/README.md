# offline-chat — reference chat engine

A runnable, testable Python reference of the on-device offline chat. It loads a v1
pack, verifies it, and answers questions locally with the RETRIEVAL_CHAT_API.md §6
retrieval algorithm plus the tutor conversation layer (persona, safety, confusion
escalation, explain-more, diversity, topic-summary chips).

This is the **executable spec** for the Unity developer — the C# client should behave
the same way. See `ARCHITECTURE.md` for the step-wise design.

## Run it

Pure standard library — no install needed.

```bash
cd offline-chat

python cli.py                       # chat against the local high-level pack (app/data)
python cli.py --level low_reading_level
python cli.py --pack /path/to/pack.json
python cli.py --topic <id> --base http://localhost:8000   # fetch a pack via the wrapper
python cli.py --test                # run the regression suite
```

Type a question and press enter; `quit` or Ctrl-D to exit. Each reply prints the
answer, suggestion chips, and a debug tag showing which path fired.

## Files

| File | Role | Spec |
|---|---|---|
| `pack.py` | load, verify checksum (§4.5), index the pack | §4 |
| `retrieval.py` | tokenize, intent, scoring blend | §6 |
| `answer.py` | selection ladder, meta answers, continuations | §6 / §6.5 |
| `persona.py` | safety lexicon, intent router, persona voice, chat state | (not in the doc — from the existing client) |
| `chat.py` | the engine: conversation layer over the retrieval core | — |
| `cli.py` / `tests.py` | REPL + regression suite | — |

## Notes for the C# port

- **Checksum (§4.5):** minify the raw pack text (drop whitespace *outside* strings),
  take the eight fields (`generationId, topicId, readingLevel, contentVersion,
  retrievalSchemaVersion, model, index, documents`) verbatim, SHA-256. Never
  re-serialise strings or numbers — see `pack.compute_pack_checksum`.
- **Embeddings:** this reference runs **lexical-only** (§6's no-vector weights). The
  dense branch is wired (`Retriever.score(query_vector=…)`); on device, embed the query
  with the GGUF MiniLM and pass the vector in. Gate dense on a parity check.
- **Safety & persona** are ported from the existing Unity client and are *not* in the
  API doc — keep them; they are what makes it a tutor.
