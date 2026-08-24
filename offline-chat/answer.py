"""
Turning ranked evidence into the answer (RETRIEVAL_CHAT_API.md §6).

The selection ladder, the meta answers checked before ranking, the off-topic gate, and
the §6.5 continuation primitives ("explain more" / "I didn't get it"). Text is only ever
shown verbatim from the pack - nothing here generates prose.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pack import Document, Pack, SourceType, SCAFFOLDING
from retrieval import Retriever, Scored, tokenize

# §6 thresholds
AUTHORED_WIN = 0.72        # authored Q&A this close to the question wins outright
AUTHORED_MIN = 0.60        # never show an authored answer below this question-match
SCAFFOLD_MIN = 0.50        # scaffolding held aside below this
GROUNDING_MIN = 0.20       # below this, not displayable
EXCERPT_CAP = 320          # prose fallback length


@dataclass
class Answer:
    text: str
    kind: str                      # authored_qa | definition | passage | excerpt | overview | objectives | none
    doc: Document | None = None
    reason: str = ""
    chips: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------
def body(doc: Document) -> str:
    """The verbatim text to show for a document."""
    if doc.answerText:
        return doc.answerText
    return doc.text or ""


_SENT = re.compile(r"[^.!?]+[.!?]?", re.S)


def excerpt(text: str, cap: int = EXCERPT_CAP) -> str:
    """Sentence-aligned excerpt capped near `cap` chars (§6.4)."""
    text = (text or "").strip()
    if len(text) <= cap:
        return text
    out = ""
    for m in _SENT.finditer(text):
        s = m.group().strip()
        if not s:
            continue
        if out and len(out) + 1 + len(s) > cap:
            break
        out = s if not out else out + " " + s
    return out or text[:cap].rsplit(" ", 1)[0]


# ---------------------------------------------------------------------------
# Selection ladder (§6)
# ---------------------------------------------------------------------------
def choose_answer(pack: Pack, ranked: list[Scored], q_set: set[str],
                  shown: set[str] | None = None, intent: str | None = None) -> Answer:
    shown = shown or set()

    # 1. a matching authored Q&A wins outright
    for s in ranked:
        if s.doc.sourceType == SourceType.AUTHORED_QA and s.question_match >= AUTHORED_WIN:
            return Answer(body(s.doc), "authored_qa", s.doc,
                          f"authored_qa qm={s.question_match:.2f}>=0.72")

    # 2. query is exactly one keyword_definition's term
    exact = [d for d in pack.documents
             if d.sourceType == SourceType.KEYWORD_DEFINITION and d.sourceUiId
             and set(tokenize(d.sourceUiId)) == q_set and q_set]
    if len(exact) == 1:
        return Answer(body(exact[0]), "definition", exact[0], "exact keyword term")

    # 3. first displayable match, with skip rules
    held_scaffold: Scored | None = None
    for s in ranked:
        d = s.doc
        if not d.canAnswer:
            continue
        # hints only surface under the hint intent (§4.4) - never as a primary answer
        if d.sourceType == SourceType.ACTIVITY_HINT and intent != "hint":
            continue
        if s.grounding < GROUNDING_MIN:
            continue
        if d.sourceType == SourceType.AUTHORED_QA and s.question_match < AUTHORED_MIN:
            continue
        if d.sourceType in SCAFFOLDING and s.question_match < SCAFFOLD_MIN:
            if held_scaffold is None:
                held_scaffold = s
            continue
        return _display(s, "passage")

    # 4. nothing strong - fall back to the best scaffolding we held aside
    if held_scaffold is not None:
        return _display(held_scaffold, "passage")

    # 5. honestly, the lesson doesn't cover it
    return Answer("", "none", None, "no displayable match")


def _display(s: Scored, kind: str) -> Answer:
    d = s.doc
    # prose types read better as a sentence-aligned excerpt than the raw chunk
    if d.sourceType in (SourceType.PARAGRAPH, SourceType.ACTIVITY_EXPLANATION):
        return Answer(excerpt(body(d)), "excerpt", d,
                      f"{d.sourceType} g={s.grounding:.2f} score={s.score:.2f}")
    return Answer(body(d), kind, d, f"{d.sourceType} g={s.grounding:.2f} score={s.score:.2f}")


# ---------------------------------------------------------------------------
# Meta answers (checked BEFORE ranking, §6)
# ---------------------------------------------------------------------------
_OVERVIEW_CUES = ("what are we learning", "what are we studying", "what will i learn",
                  "what do we learn", "what am i learning", "what is this lesson",
                  "what is this topic", "what is this about", "whats this about",
                  "what is this lesson about", "lesson overview", "overview")
_OBJECTIVE_CUES = ("learning objective", "objectives", "what should i know",
                   "what are the goals", "learning goals")


def _norm(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", raw.lower())).strip()


def section_titles(pack: Pack) -> list[str]:
    secs = [n for n in pack.nodes if n.kind == "lesson_section"]
    secs.sort(key=lambda n: n.order)
    # de-dupe while preserving order
    seen, out = set(), []
    for n in secs:
        if n.title and n.title not in seen:
            seen.add(n.title)
            out.append(n.title)
    return out


def overview_answer(pack: Pack) -> Answer:
    titles = section_titles(pack)
    listing = "\n".join("• " + t for t in titles)
    text = (f"Right now we're learning about {pack.topicTitle}. Here's what it covers:\n\n"
            f"{listing}\n\nAsk me about any of these and I'll explain it.")
    return Answer(text, "overview", None, "overview meta")


def objectives_answer(pack: Pack) -> Answer:
    objs = [d for d in pack.documents if d.sourceType == SourceType.LEARNING_OBJECTIVE]
    objs.sort(key=lambda d: (d.citation.sectionIndex or 0, d.chunkIndex))
    if not objs:
        return Answer("", "none", None, "no objectives in pack")
    listing = "\n".join("• " + (d.text or "").strip() for d in objs)
    return Answer("Here's what this lesson is aiming for:\n\n" + listing, "objectives", None,
                  "objectives meta")


def detect_meta(raw: str) -> str | None:
    t = _norm(raw)
    if any(c in t for c in _OBJECTIVE_CUES):
        return "objectives"
    if any(c in t for c in _OVERVIEW_CUES):
        return "overview"
    return None


# ---------------------------------------------------------------------------
# Off-topic gate (§6, needs query embeddings)
# ---------------------------------------------------------------------------
def is_off_topic(query_vector, scope_vectors, threshold: float = 0.25) -> bool:
    """On-subject when max cosine vs the topic scope profile >= threshold. With no
    profile (or no query vector) admit everything - a broken gate must never start
    refusing every question."""
    if not query_vector or not scope_vectors:
        return False
    best = max(sum(x * y for x, y in zip(query_vector, v)) for v in scope_vectors)
    return best < threshold


# ---------------------------------------------------------------------------
# Continuations (§6.5)
# ---------------------------------------------------------------------------
_CONTINUE_TYPES = (SourceType.PARAGRAPH, SourceType.ACTIVITY_EXPLANATION)


def explain_more(pack: Pack, current: Document, shown: set[str]) -> Document | None:
    """Next chunk of the same paragraph, then the rest of the section in authoring order."""
    if current is None:
        return None
    # same sourceEntityId, next chunkIndex
    siblings = pack.by_source_entity.get(current.sourceEntityId, [])
    for d in siblings:
        if d.chunkIndex > current.chunkIndex and d.id not in shown:
            return d
    # then through the same lessonSectionId, restricted to paragraph/activity_explanation
    if current.lessonSectionId:
        sect = sorted(pack.by_section.get(current.lessonSectionId, []),
                      key=lambda d: (d.chunkIndex,))
        for d in sect:
            if d.id not in shown and d.sourceType in _CONTINUE_TYPES and d.canAnswer:
                return d
    return None


def didnt_get_it(pack: Pack, current: Document, shown: set[str]) -> Document | None:
    """Look for a keyword_definition whose term is named in the current section/subject."""
    if current is None:
        return None
    # definitions in the same section first
    candidates = []
    if current.lessonSectionId:
        candidates = [d for d in pack.by_section.get(current.lessonSectionId, [])
                      if d.sourceType == SourceType.KEYWORD_DEFINITION]
    if not candidates:
        candidates = [d for d in pack.documents if d.sourceType == SourceType.KEYWORD_DEFINITION]
    for d in candidates:
        term = (d.sourceUiId or "").lower()
        if d.id in shown:
            continue
        if term and term in (current.text or "").lower():
            return d
    # otherwise any unseen definition from the section
    for d in candidates:
        if d.id not in shown:
            return d
    return None
