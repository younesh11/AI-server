"""
Turns a topic from the content API into the pack shape the Unity client reads.

    GET /api/v1/content/topics/{topicId}?reading_level=high_reading_level
        -> lessonSections[] -> sectionContents[] -> paragraphDeltaJson + activities

One reading level at a time - the content API already filters, and mixing
levels in one pack would mean the wrong wording for the student.

The Quill Delta is the interesting part: its bold headings are semantic labels
that map straight onto our three answer styles.

    "Teaching content"  -> standard   (the default answer)
    "Key points"        -> simple     ("I don't understand", first time)
    "Story version"     -> example    ("give me an example", or second confusion)

The lesson author wrote all three. We just have to split on the headings.
"""

from __future__ import annotations
import json
import re
from typing import Any


# ---------------------------------------------------------------------------
# Quill Delta
# ---------------------------------------------------------------------------

# headings we recognise, lowercased, in the order they usually appear
KNOWN_HEADINGS = {
    "teaching content": "standard",
    "key points":       "simple",
    "story version":    "example",
}


def parse_delta(delta_json: str | None) -> dict:
    """
    Split a Quill Delta into its labelled parts.

    Returns:
        {
          "standard": "...", "simple": "...", "example": "...",
          "images":   ["images/abc.png"],
          "bullets":  ["...", "..."],       # from list-attributed inserts
          "full":     "everything, flattened"
        }
    """
    out = {"standard": "", "simple": "", "example": "",
           "images": [], "bullets": [], "full": ""}
    if not delta_json:
        return out

    try:
        ops = json.loads(delta_json)
    except (json.JSONDecodeError, TypeError):
        return out
    if not isinstance(ops, list):
        return out

    current = None          # which style bucket we're filling
    buffers: dict[str, list[str]] = {"standard": [], "simple": [], "example": []}
    preamble: list[str] = []

    for op in ops:
        ins = op.get("insert")
        attrs = op.get("attributes") or {}

        # embedded image
        if isinstance(ins, dict):
            if "image" in ins:
                out["images"].append(ins["image"])
            continue
        if not isinstance(ins, str):
            continue

        text = ins

        # a bold, short run that matches a known heading switches the bucket
        if attrs.get("bold"):
            key = _normalise_heading(text)
            if key in KNOWN_HEADINGS:
                current = KNOWN_HEADINGS[key]
                continue
            # some other bold run - keep it as content

        if attrs.get("list"):
            for line in _split_lines(text):
                out["bullets"].append(line)

        (buffers[current] if current else preamble).append(text)

    for style in buffers:
        out[style] = _tidy(" ".join(buffers[style]))

    # if the author never used headings, everything becomes the standard answer
    if not any(out[s] for s in ("standard", "simple", "example")):
        out["standard"] = _tidy(" ".join(preamble))

    out["full"] = _tidy(" ".join(preamble + [out["standard"], out["simple"], out["example"]]))
    return out


def _normalise_heading(s: str) -> str:
    return re.sub(r"[^a-z ]", "", s.lower()).strip()


def _split_lines(s: str) -> list[str]:
    return [ln.strip() for ln in s.split("\n") if ln.strip()]


def _tidy(s: str) -> str:
    s = s.replace("\\\\", " ")           # stray escapes from the editor
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def strip_lead_in(text: str) -> str:
    """Drop scaffolding like 'So, the key points for this section are:'."""
    return re.sub(
        r"^\s*(so,?\s*)?(the\s+)?key points( for this section)?( are)?\s*:?\s*",
        "", text, flags=re.I).strip()


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

def _doc(**kw) -> dict:
    """One retrieval unit. Mirrors the offline pack's document shape."""
    base = {
        "id": kw["id"],
        "sectionId": kw["sectionId"],
        "contentId": kw.get("contentId"),   # links the doc to its embedded chunk
        "sectionTitle": kw.get("sectionTitle", ""),
        "sectionIndex": kw.get("sectionIndex", 0),
        "sourceType": kw["sourceType"],
        "intents": kw.get("intents", ["answer"]),
        "priority": kw["priority"],
        "canAnswer": kw.get("canAnswer", True),
        "questionText": kw.get("questionText"),
        "answerText": kw.get("answerText"),
        "text": kw.get("text", ""),
        "style": kw.get("style"),
        "activityUiId": kw.get("activityUiId"),
    }
    return base


def documents_for_content(content: dict, section: dict) -> list[dict]:
    """Every answerable unit inside one sectionContent."""
    sid   = section["id"]
    stitle = (section.get("title") or "").strip()
    sidx  = section.get("sectionIndex", 0)
    cid   = content["id"]
    docs: list[dict] = []

    def add(**kw):
        docs.append(_doc(sectionId=sid, sectionTitle=stitle, sectionIndex=sidx,
                         contentId=cid, **kw))

    # ---- the teaching text, split into the three styles ----
    parts = parse_delta(content.get("paragraphDeltaJson"))

    if parts["standard"]:
        add(id=f"{cid}:teaching", sourceType="teaching_content",
            intents=["answer", "explain"], priority=70,
            text=parts["standard"], style="standard")

    if parts["simple"]:
        add(id=f"{cid}:keypoints", sourceType="key_points",
            intents=["answer", "explain", "review"], priority=75,
            text=strip_lead_in(parts["simple"]), style="simple")

    if parts["example"]:
        add(id=f"{cid}:story", sourceType="story_version",
            intents=["explain"], priority=60,
            text=parts["example"], style="example")

    # ---- authored Q&A: the highest-quality answers in the lesson ----
    for q in content.get("openQuestions") or []:
        if not (q.get("question") or "").strip():
            continue
        ans = (q.get("answer") or "").strip()
        if ans:
            add(id=f"{cid}:oq:{q.get('uiId')}", sourceType="authored_question_answer",
                intents=["answer"], priority=100,
                questionText=q["question"], answerText=ans,
                text=f"{q['question']} {ans}", activityUiId=q.get("uiId"))
        if (q.get("hint") or "").strip():
            add(id=f"{cid}:oq:{q.get('uiId')}:hint", sourceType="activity_hint",
                intents=["hint"], priority=88,
                questionText=q["question"], answerText=q["hint"].strip(),
                text=f"{q['question']} {q['hint']}", activityUiId=q.get("uiId"))

    # ---- MCQ: the correct option is a fact worth answering with ----
    for m in content.get("mcqs") or []:
        correct = next((o.get("textValue") for o in m.get("options") or []
                        if o.get("uiId") == m.get("correctOptionUiId")), None)
        if m.get("question") and correct:
            add(id=f"{cid}:mcq:{m.get('uiId')}", sourceType="mcq_answer",
                intents=["answer", "review"], priority=90,
                questionText=m["question"], answerText=correct.strip(),
                text=f"{m['question']} {correct}", activityUiId=m.get("uiId"))

    # ---- true/false: the hint is usually a full explanation ----
    for t in content.get("trueFalseQuestions") or []:
        correct = next((o.get("label") for o in t.get("options") or []
                        if o.get("isCorrect")), None)
        expl = (t.get("explanation") or t.get("hint") or "").strip()
        if t.get("question") and correct:
            answer = f"{correct}." + (f" {expl}" if expl else "")
            add(id=f"{cid}:tf:{t.get('uiId')}", sourceType="true_false_answer",
                intents=["answer", "explain"], priority=86,
                questionText=t["question"], answerText=answer,
                text=f"{t['question']} {answer}", activityUiId=t.get("uiId"))

    # ---- matching pairs: each pair is a compact fact ----
    for mf in content.get("matchFollowingQuestions") or []:
        pairs = mf.get("pairs") or []
        if not pairs:
            continue
        lines = [f"{(p.get('leftText') or '').strip()} {(p.get('rightText') or '').strip()}".strip()
                 for p in pairs]
        add(id=f"{cid}:match:{mf.get('uiId')}", sourceType="correct_matching_pairs",
            intents=["answer", "review"], priority=84,
            questionText=mf.get("question"), answerText="\n".join(lines),
            text=" ".join(lines), activityUiId=mf.get("uiId"))

    # ---- ordering: the sequence is the answer ----
    for oq in content.get("orderingQuestions") or []:
        items = sorted(oq.get("items") or [], key=lambda i: i.get("correctPosition", 0))
        if not items:
            continue
        seq = [f"{i.get('correctPosition')}. {(i.get('textValue') or '').strip()}" for i in items]
        add(id=f"{cid}:order:{oq.get('uiId')}", sourceType="correct_sequence",
            intents=["answer", "review"], priority=82,
            questionText=oq.get("question"), answerText="\n".join(seq),
            text=" ".join(i.get("textValue") or "" for i in items),
            activityUiId=oq.get("uiId"))

    # ---- fill in the blanks: completing it produces a clean statement ----
    for fb in content.get("fillInBlanksQuestions") or []:
        segs = fb.get("segments") or []
        if not segs:
            continue
        filled = "".join(
            (s.get("value") or "") if s.get("type") == "text" else (s.get("correctAnswer") or "")
            for s in segs)
        filled = _tidy(filled)
        if filled:
            add(id=f"{cid}:blanks:{fb.get('uiId')}", sourceType="completed_fill_blanks",
                intents=["answer", "review"], priority=80,
                answerText=filled, text=filled, activityUiId=fb.get("uiId"))

    # ---- word quest: vocabulary only, never an answer on its own ----
    for wq in content.get("wordQuestQuestions") or []:
        words = wq.get("words") or []
        if words:
            add(id=f"{cid}:words:{wq.get('uiId')}", sourceType="key_vocabulary",
                intents=["define"], priority=50, canAnswer=False,
                text=" ".join(words), activityUiId=wq.get("uiId"))

    return docs


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------

def parse_embeddings(rows: Any) -> dict[str, list[dict]]:
    """
    GET /content/topics/{id}/embeddings?readingLevel=...

    One row per (sectionContent, chunk). A section's content is split into
    chunks - typically chunk 0 is the teaching text and chunk 1 carries the
    key points - so BOTH must be kept. Keying only on sectionContentId would
    let the later chunk overwrite the earlier one and throw away half the
    routing signal.

    The vector arrives as a JSON *string*, so it is parsed twice.

    Returns { sectionContentId: [ {chunkIndex, vector, textSource}, ... ] }
    """
    out: dict[str, list[dict]] = {}
    if not isinstance(rows, list):
        return out

    for row in rows:
        cid = row.get("sectionContentId")
        raw = row.get("embedding")
        if not cid or raw is None:
            continue

        vec = raw
        if isinstance(raw, str):
            try:
                vec = json.loads(raw)
            except json.JSONDecodeError:
                continue

        if not (isinstance(vec, list) and vec
                and all(isinstance(x, (int, float)) for x in vec)):
            continue

        out.setdefault(cid, []).append({
            "chunkIndex": row.get("chunkIndex") or 0,
            "vector": [float(x) for x in vec],
            "textSource": row.get("textSource") or "",
        })

    for cid in out:
        out[cid].sort(key=lambda c: c["chunkIndex"])

    return out


def l2_normalise(v: list[float]) -> list[float]:
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v] if n > 1e-8 else v


# ---------------------------------------------------------------------------
# Topic -> pack
# ---------------------------------------------------------------------------

def build_pack(topic: dict, reading_level: str,
               embeddings: dict[str, list[float]] | None = None) -> dict:
    """
    One topic + one reading level -> one pack.

    The tree is section -> content, which is real structure from the source
    rather than something we inferred, so hierarchical routing can rely on it.
    """
    sections_out = []
    documents = []

    for section in sorted(topic.get("lessonSections") or [],
                          key=lambda s: s.get("sectionIndex", 0)):
        contents = [c for c in (section.get("sectionContents") or [])
                    if not reading_level or c.get("readingLevel") in (None, reading_level)]
        if not contents:
            continue

        sec_docs = []
        sec_chunks = []          # every embedded chunk in this section
        for content in contents:
            sec_docs.extend(documents_for_content(content, section))
            if embeddings:
                for chunk in embeddings.get(content.get("id"), []):
                    sec_chunks.append({
                        "contentId": content.get("id"),
                        "chunkIndex": chunk["chunkIndex"],
                        "vector": chunk["vector"],
                        "preview": chunk["textSource"][:160],
                    })

        if not sec_docs:
            continue

        documents.extend(sec_docs)

        # the section summary is what section-level routing matches against.
        # key points first (they are the author's own summary), then teaching text.
        summary = ""
        for d in sec_docs:
            if d["sourceType"] == "key_points":
                summary = d["text"]
                break
        if not summary:
            for d in sec_docs:
                if d["sourceType"] == "teaching_content":
                    summary = d["text"][:400]
                    break

        entry = {
            "id": section["id"],
            "title": (section.get("title") or "").strip(),
            "index": section.get("sectionIndex", 0),
            "summary": summary,
            "documentIds": [d["id"] for d in sec_docs],
        }

        # Routing matches against every chunk, then maps the winner back to its
        # section. Finer-grained than one vector per section, and it costs
        # nothing - a topic has a couple of dozen chunks at most.
        if sec_chunks:
            entry["chunks"] = [
                {"contentId": c["contentId"], "chunkIndex": c["chunkIndex"],
                 "vector": l2_normalise(c["vector"]), "preview": c["preview"]}
                for c in sec_chunks
            ]

            # a single averaged vector as well, for callers that want one
            dims = len(sec_chunks[0]["vector"])
            if all(len(c["vector"]) == dims for c in sec_chunks):
                mean = [sum(c["vector"][i] for c in sec_chunks) / len(sec_chunks)
                        for i in range(dims)]
                entry["embedding"] = l2_normalise(mean)

        sections_out.append(entry)

    return {
        "packSchemaVersion": 2,
        "source": "content-api",
        "topicId": topic.get("id"),
        "topicTitle": (topic.get("title") or "").strip(),
        "subject": topic.get("subject"),
        "readingLevel": reading_level,
        "updatedAt": topic.get("updatedAt"),
        "sections": sections_out,
        "documents": documents,
        "model": {
            "id": "sentence-transformers/all-MiniLM-L6-v2",
            "dimensions": 384,
            "pooling": "mean",
            "normalization": "l2",
        },
        "stats": {
            "sections": len(sections_out),
            "documents": len(documents),
            "answerable": sum(1 for d in documents if d["canAnswer"]),
            "sectionsWithEmbedding": sum(1 for s in sections_out if "embedding" in s),
            "routingChunks": sum(len(s.get("chunks", [])) for s in sections_out),
            "embeddingDims": next((len(s["embedding"]) for s in sections_out
                                   if "embedding" in s), None),
        },
    }