"""
Query processing and the §6 scoring blend.

Reference implementation of RETRIEVAL_CHAT_API.md §6 - tokenisation, intent detection,
and per-document scoring. Lexical-only by default (works with no query embedder); pass
a query vector to enable the dense branch. Pure Python, no numpy, so it maps cleanly to
C#.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from pack import Document, Pack, SourceType

# §6 tokenisation
_TOKEN_RE = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)  # runs of letters, or runs of digits
STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "to", "of",
    "in", "on", "at", "for", "with", "and", "or", "but", "if", "then", "that", "this",
    "these", "those", "it", "its", "as", "by", "from", "can", "could", "would", "should",
    "do", "does", "did", "have", "has", "had", "i", "you", "we", "they", "he", "she",
    "what", "how", "why", "when", "where", "which", "who", "me", "my", "our", "your",
}

# §6 BM25
K1 = 1.2
B = 0.75


def _fold(tok: str) -> str:
    """Light plural folding (§6)."""
    if len(tok) <= 3:
        return tok
    if tok.endswith("ies") and len(tok) > 4:
        return tok[:-3] + "y"
    if tok.endswith("ss"):
        return tok
    if tok.endswith("s"):
        return tok[:-1]
    return tok


def tokenize(text: str) -> list[str]:
    if not text:
        return []
    out = []
    for m in _TOKEN_RE.findall(text.lower()):
        if len(m) <= 1 or m in STOPWORDS:
            continue
        out.append(_fold(m))
    return out


def bigrams(tokens: list[str]) -> set[tuple[str, str]]:
    return {(tokens[i], tokens[i + 1]) for i in range(len(tokens) - 1)}


def detect_intent(raw_query: str) -> str:
    """On the RAW query, before stopword removal (§6)."""
    q = raw_query.lower()
    if "hint" in q or "clue" in q:
        return "hint"
    if "define" in q or "meaning" in q or ("what" in q and (" is" in q or " are" in q)):
        return "define"
    if "explain" in q or "why" in q or "how" in q:
        return "explain"
    if "review" in q or "recap" in q or "summary" in q or "summarize" in q or "summarise" in q:
        return "review"
    if "where" in q or "section" in q:
        return "navigate"
    return "answer"


# ---------------------------------------------------------------------------
@dataclass
class Scored:
    doc: Document
    score: float
    lexical: float
    vector: float
    hierarchy: float
    question_match: float
    intent_boost: float
    priority: float
    coverage: float
    grounding: float


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))  # both are L2-normalised


class Retriever:
    """Builds BM25 statistics over the whole pack once, then scores queries."""

    def __init__(self, pack: Pack):
        self.pack = pack
        self.doc_tokens: dict[str, list[str]] = {}
        self.doc_bigrams: dict[str, set] = {}
        self.df: dict[str, int] = {}
        total_len = 0

        for d in pack.documents:
            # §6: document tokens = questionText + answerText + text (titles excluded)
            joined = " ".join(x for x in (d.questionText, d.answerText, d.text) if x)
            toks = tokenize(joined)
            self.doc_tokens[d.id] = toks
            self.doc_bigrams[d.id] = bigrams(toks)
            total_len += len(toks)
            for t in set(toks):
                self.df[t] = self.df.get(t, 0) + 1

        self.n = max(1, len(pack.documents))
        self.avg_len = total_len / self.n
        self.idf = {t: math.log(1 + (self.n - df + 0.5) / (df + 0.5)) for t, df in self.df.items()}

    def _bm25(self, doc_id: str, q_tokens: list[str]) -> float:
        toks = self.doc_tokens[doc_id]
        if not toks:
            return 0.0
        tf: dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        dl = len(toks)
        s = 0.0
        for qt in set(q_tokens):
            if qt not in tf:
                continue
            idf = self.idf.get(qt, 0.0)
            f = tf[qt]
            s += idf * (f * (K1 + 1)) / (f + K1 * (1 - B + B * dl / self.avg_len))
        return s

    def _hierarchy(self, doc: Document, q_set: set[str]) -> float:
        """Best title-token overlap walking up the tree, decayed 0.9^depth (§6)."""
        if not q_set:
            return 0.0
        best = 0.0
        for depth, title in enumerate(self.pack.ancestor_titles(doc.nodeId)):
            tt = set(tokenize(title))
            if not tt:
                continue
            overlap = len(q_set & tt) / len(q_set)
            best = max(best, overlap * (0.9 ** depth))
        return best

    def _question_match(self, doc: Document, raw_query: str, q_tokens: list[str], q_set: set[str]) -> float:
        """Token F1 vs questionText, raised to 1.0 by a definition sentence or exact term (§6)."""
        score = 0.0
        if doc.questionText:
            dt = set(tokenize(doc.questionText))
            if dt and q_set:
                inter = len(q_set & dt)
                if inter:
                    score = 2 * inter / (len(q_set) + len(dt))
        # exact keyword-definition term hit
        if doc.sourceType == SourceType.KEYWORD_DEFINITION and doc.sourceUiId:
            if q_set and q_set == set(tokenize(doc.sourceUiId)):
                return 1.0
        # "<query> is ..." definition sentence inside the doc text
        if q_tokens and doc.text:
            phrase = " ".join(q_tokens)
            low = " ".join(tokenize(doc.text))
            if f"{phrase} is" in low or f"{phrase} are" in low:
                return 1.0
        return score

    def score(self, raw_query: str, query_vector: list[float] | None = None,
              limit: int = 5) -> list[Scored]:
        intent = detect_intent(raw_query)
        q_tokens = tokenize(raw_query)
        q_set = set(q_tokens)
        q_bigrams = bigrams(q_tokens)
        has_vec = query_vector is not None

        results: list[Scored] = []
        for d in self.pack.documents:
            bm = self._bm25(d.id, q_tokens)
            norm_bm = 0.0 if bm <= 0 else bm / (bm + 1)

            coverage = (len(q_set & set(self.doc_tokens[d.id])) / len(q_set)) if q_set else 0.0

            if q_bigrams:
                db = self.doc_bigrams[d.id]
                phrase = len(q_bigrams & db) / len(q_bigrams)
            else:
                phrase = coverage  # §6 fallback

            lexical = 0.40 * norm_bm + 0.35 * coverage + 0.25 * phrase
            vector = ((_cosine(query_vector, d.embedding) + 1) / 2) if (has_vec and d.embedding) else 0.0
            hierarchy = self._hierarchy(d, q_set)
            qmatch = self._question_match(d, raw_query, q_tokens, q_set)
            intent_boost = 1.0 if intent in d.intents else 0.0
            priority = max(0, min(100, d.priority)) / 100

            if has_vec:
                score = (0.32 * lexical + 0.36 * vector + 0.09 * hierarchy
                         + 0.12 * qmatch + 0.07 * intent_boost + 0.04 * priority)
            else:
                score = (0.60 * lexical + 0.10 * hierarchy + 0.15 * qmatch
                         + 0.10 * intent_boost + 0.05 * priority)

            if score <= 0:
                continue

            grounding = max(lexical, qmatch, max(0.0, min(1.0, vector * 2 - 1)))
            results.append(Scored(
                doc=d, score=score, lexical=lexical, vector=vector, hierarchy=hierarchy,
                question_match=qmatch, intent_boost=intent_boost, priority=priority,
                coverage=coverage, grounding=grounding,
            ))

        # §6 sort: score desc, then priority desc, then id asc
        results.sort(key=lambda r: (-r.score, -r.doc.priority, r.doc.id))
        return results[:limit], intent

    # convenience: full ranked list (no limit) for the answer-selection ladder
    def rank_all(self, raw_query: str, query_vector: list[float] | None = None):
        return self.score(raw_query, query_vector, limit=10_000)
