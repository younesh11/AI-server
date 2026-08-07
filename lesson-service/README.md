# Lesson service

Turns the live content API into packs the Unity client reads.
**One reading level per pack** - the content API already filters by level, and
mixing them would give the student the wrong wording.

## Run

```bash
pip install -r requirements.txt

export OIEDU_EMAIL=studentsixteen@yopmail.com
export OIEDU_PASSWORD=random123

uvicorn lesson_server:app --host 0.0.0.0 --port 8001 --reload
```

Check it:
```bash
curl localhost:8001/health
curl localhost:8001/lesson/topics
```

## Endpoints

| Route | Returns |
|---|---|
| `GET /lesson/topics` | every topic this student can open |
| `GET /lesson/courses` | topics grouped by org and course |
| `GET /lesson/topics/{id}/readiness?readingLevel=` | cheap probe before downloading |
| `GET /lesson/topics/{id}/sections?readingLevel=` | just the tree - titles + summaries |
| `GET /lesson/topics/{id}/pack?readingLevel=` | **the pack** |
| `GET /health` | upstream, auth state, cache |

Add `?refresh=true` to bypass the 5-minute cache.

## What the converter does

### Quill Delta -> three answer styles

The bold headings in `paragraphDeltaJson` are semantic labels, not decoration:

| Heading in the lesson | Style | The chat uses it for |
|---|---|---|
| **Teaching content** | `standard` | the default answer |
| **Key points** | `simple` | "I don't understand", first time |
| **Story version** | `example` | "give me an example" |

The lesson author wrote all three. Nothing is generated.

### Activities become answers

Most of the answerable content is locked inside activities. Each type is
unpacked into a retrieval document:

| Source | Becomes | Priority |
|---|---|---|
| `openQuestions` (question + answer) | authored Q&A | 100 |
| `mcqs` (correct option) | mcq_answer | 90 |
| `openQuestions.hint` | activity_hint | 88 |
| `trueFalseQuestions` (+ its hint, usually a full explanation) | true_false_answer | 86 |
| `matchFollowingQuestions` | correct_matching_pairs | 84 |
| `orderingQuestions` | correct_sequence | 82 |
| `fillInBlanksQuestions` (completed) | completed_fill_blanks | 80 |
| Key points | key_points | 75 |
| Teaching content | teaching_content | 70 |
| Story version | story_version | 60 |
| `wordQuestQuestions` | key_vocabulary, **canAnswer: false** | 50 |

One section of one real lesson produced **11 documents, 10 answerable**.

### Section summaries, for free

Each section gets a `summary` taken from its Key Points - the author's own
summary of that section. This is the routing signal hierarchical search needs,
and it costs no extra authoring.

```json
"sections": [
  { "id": "...", "index": 0, "title": "What is Artificial Intelligence (AI)?",
    "summary": "AI allows machines to mimic human intelligence...",
    "documentIds": ["...", "..."] }
]
```

## Auth

Logs in once, reuses the token, retries once on a 401.

⚠️ If the account still has `needsPasswordChange: true`, login returns a
short-lived token that cannot read content. Reset the password once via
`/auth/resetGeneratedPassword`, then use the account normally. The service
detects this and says so rather than failing obscurely.

## Notes

- Packs are cached for 5 minutes per (topic, readingLevel).
- No embeddings are included. The client embeds the query on-device and can
  embed section summaries at load time for section-level routing.
- `key_vocabulary` is marked `canAnswer: false` - a word list is not an answer.
