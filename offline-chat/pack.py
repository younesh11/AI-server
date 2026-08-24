"""
v1 offline-AI pack: load, verify, and index.

Reference implementation for the Unity client - mirror this logic in C#. Schema and
rules are from RETRIEVAL_CHAT_API.md §4.

The one subtle part is the checksum (§4.5). The pack is delivered pretty-printed, but
`packChecksumSha256` is computed over a MINIFIED form - insignificant whitespace
removed - of just eight top-level fields, in a fixed order, with the string and number
bytes left EXACTLY as received. Re-serialising (re-escaping a string, reformatting a
float, reordering keys) changes the bytes and breaks the hash. So we never rebuild the
JSON from parsed values; we minify the raw text and slice the fields out of it.

    C# equivalent: strip whitespace outside strings, pull the eight top-level fields'
    raw token text in order, concatenate as {"k":<raw>,...}, SHA-256, lowercase hex.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

# §4.5 - exactly these keys, in this order, form the checksum payload
CHECKSUM_KEYS = [
    "generationId", "topicId", "readingLevel", "contentVersion",
    "retrievalSchemaVersion", "model", "index", "documents",
]

# §4.2 - packs embedded with any other artifact are rejected
EMBED_MODEL_CHECKSUM = "d065497b3699fb74be7645e43029a78dc2c34c4203e931c03954765d9d83d20f"
DIMENSIONS = 384
SUPPORTED_SCHEMA = 1

_DECODER = json.JSONDecoder()


# ---------------------------------------------------------------------------
# Checksum (§4.5)
# ---------------------------------------------------------------------------
def minify_json(s: str) -> str:
    """Remove insignificant whitespace, leaving everything inside strings untouched."""
    out: list[str] = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif ch in " \t\r\n":
            continue
        else:
            out.append(ch)
    return "".join(out)


def _top_level_spans(s: str) -> dict[str, tuple[int, int]]:
    """Byte spans of each top-level field's value in a JSON object string."""
    i = s.index("{") + 1
    spans: dict[str, tuple[int, int]] = {}
    n = len(s)
    while i < n:
        while i < n and s[i] in " \t\r\n,":
            i += 1
        if i < n and s[i] == "}":
            break
        key, i = _DECODER.raw_decode(s, i)
        while i < n and s[i] in " \t\r\n":
            i += 1
        assert s[i] == ":", f"expected ':' at {i}"
        i += 1
        while i < n and s[i] in " \t\r\n":
            i += 1
        start = i
        _, i = _DECODER.raw_decode(s, i)
        spans[key] = (start, i)
    return spans


def compute_pack_checksum(raw_text: str) -> str:
    """SHA-256 (lowercase hex) of the §4.5 payload built from the raw pack text."""
    mini = minify_json(raw_text)
    spans = _top_level_spans(mini)
    missing = [k for k in CHECKSUM_KEYS if k not in spans]
    if missing:
        raise ValueError(f"pack is missing checksum fields: {missing}")
    payload = "{" + ",".join(
        json.dumps(k) + ":" + mini[a:b] for k, (a, b) in ((k, spans[k]) for k in CHECKSUM_KEYS)
    ) + "}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
@dataclass
class Citation:
    topicTitle: str
    sectionTitle: str | None = None
    sectionIndex: int | None = None
    activityType: str | None = None
    activityUiId: str | None = None


@dataclass
class Document:
    id: str
    nodeId: str
    sourceType: str
    intents: list[str]
    authority: str
    priority: int
    canAnswer: bool
    sourceEntityId: str
    text: str
    chunkIndex: int
    chunkCount: int
    contentHash: str
    embedding: list[float]
    citation: Citation
    lessonSectionId: str | None = None
    sectionContentId: str | None = None
    sourceUiId: str | None = None
    activityType: str | None = None
    questionText: str | None = None
    answerText: str | None = None

    @staticmethod
    def from_dict(d: dict) -> "Document":
        def norm(v):  # §4.4 - empty optional strings normalise to None
            return None if isinstance(v, str) and v == "" else v
        return Document(
            id=d["id"], nodeId=d["nodeId"], sourceType=d["sourceType"],
            intents=list(d.get("intents") or []), authority=d["authority"],
            priority=int(d["priority"]), canAnswer=bool(d["canAnswer"]),
            sourceEntityId=d["sourceEntityId"], text=d.get("text") or "",
            chunkIndex=int(d["chunkIndex"]), chunkCount=int(d["chunkCount"]),
            contentHash=d["contentHash"], embedding=list(d.get("embedding") or []),
            citation=Citation(**{k: d.get("citation", {}).get(k) for k in
                                 ("topicTitle", "sectionTitle", "sectionIndex",
                                  "activityType", "activityUiId")}),
            lessonSectionId=norm(d.get("lessonSectionId")),
            sectionContentId=norm(d.get("sectionContentId")),
            sourceUiId=norm(d.get("sourceUiId")),
            activityType=norm(d.get("activityType")),
            questionText=norm(d.get("questionText")),
            answerText=norm(d.get("answerText")),
        )


@dataclass
class Node:
    id: str
    parentId: str | None
    kind: str
    sourceId: str
    title: str
    order: int
    childNodeIds: list[str]
    documentIds: list[str]


# §4.4 - source types the retrieval logic treats specially
class SourceType:
    AUTHORED_QA = "authored_question_answer"
    KEYWORD_DEFINITION = "keyword_definition"
    PARAGRAPH = "paragraph"
    ACTIVITY_EXPLANATION = "activity_explanation"
    ACTIVITY_HINT = "activity_hint"
    LEARNING_OBJECTIVE = "learning_objective"
    CAREER_CONNECTION = "career_connection"


SCAFFOLDING = {SourceType.LEARNING_OBJECTIVE, SourceType.CAREER_CONNECTION}


class PackError(Exception):
    pass


# ---------------------------------------------------------------------------
# Pack
# ---------------------------------------------------------------------------
class Pack:
    def __init__(self, data: dict, raw_text: str | None = None):
        self.raw = data
        self.topicId: str = data["topicId"]
        self.topicTitle: str = data.get("topicTitle") or ""
        self.readingLevel: str = data["readingLevel"]
        self.generationId: str = data.get("generationId")
        self.contentVersion: str = data.get("contentVersion")
        self.model: dict = data.get("model") or {}

        self.documents: list[Document] = [Document.from_dict(d) for d in data["documents"]]
        self.nodes: list[Node] = [
            Node(id=n["id"], parentId=n.get("parentId"), kind=n.get("kind"),
                 sourceId=n.get("sourceId"), title=n.get("title") or "",
                 order=int(n.get("order", 0)), childNodeIds=list(n.get("childNodeIds") or []),
                 documentIds=list(n.get("documentIds") or []))
            for n in (data.get("index") or {}).get("nodes") or []
        ]
        self.rootNodeId: str = (data.get("index") or {}).get("rootNodeId")

        # lookups
        self.by_id: dict[str, Document] = {d.id: d for d in self.documents}
        self.node_by_id: dict[str, Node] = {n.id: n for n in self.nodes}
        self.by_node: dict[str, list[Document]] = {}
        self.by_source_entity: dict[str, list[Document]] = {}
        self.by_section: dict[str, list[Document]] = {}
        for d in self.documents:
            self.by_node.setdefault(d.nodeId, []).append(d)
            self.by_source_entity.setdefault(d.sourceEntityId, []).append(d)
            if d.lessonSectionId:
                self.by_section.setdefault(d.lessonSectionId, []).append(d)
        for lst in self.by_source_entity.values():
            lst.sort(key=lambda x: x.chunkIndex)

    # -- referential + schema invariants (§4.1-4.4, §7) --
    def validate(self) -> None:
        if self.raw.get("packSchemaVersion") != SUPPORTED_SCHEMA:
            raise PackError(f"packSchemaVersion must be {SUPPORTED_SCHEMA}")
        if self.raw.get("retrievalSchemaVersion") != SUPPORTED_SCHEMA:
            raise PackError(f"retrievalSchemaVersion must be {SUPPORTED_SCHEMA}")
        if self.model.get("dimensions") != DIMENSIONS:
            raise PackError(f"embedding dimensions must be {DIMENSIONS}")
        if self.model.get("checksumSha256") != EMBED_MODEL_CHECKSUM:
            raise PackError("pack embedded with an unexpected embedding model")
        if not self.documents:
            raise PackError("pack has no documents")
        if not self.nodes:
            raise PackError("pack index has no nodes")
        if self.rootNodeId not in self.node_by_id:
            raise PackError("rootNodeId does not resolve to a node")

        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise PackError("duplicate node ids")
        for n in self.nodes:
            if n.parentId is not None and n.parentId not in self.node_by_id:
                raise PackError(f"node {n.id} has unresolvable parentId {n.parentId}")
            for c in n.childNodeIds:
                if c not in self.node_by_id:
                    raise PackError(f"node {n.id} has unresolvable child {c}")
        for d in self.documents:
            if d.nodeId not in self.node_by_id:
                raise PackError(f"document {d.id} nodeId {d.nodeId} does not resolve")
            if len(d.embedding) not in (0, DIMENSIONS):
                raise PackError(f"document {d.id} embedding is not {DIMENSIONS} dims")

    # -- hierarchy: node id -> path of node titles from itself up to the root --
    def ancestor_titles(self, node_id: str) -> list[str]:
        titles: list[str] = []
        seen: set[str] = set()
        cur = self.node_by_id.get(node_id)
        while cur and cur.id not in seen:
            seen.add(cur.id)
            if cur.title:
                titles.append(cur.title)
            cur = self.node_by_id.get(cur.parentId) if cur.parentId else None
        return titles

    @property
    def answerable(self) -> list[Document]:
        return [d for d in self.documents if d.canAnswer]

    # -- loading --
    @classmethod
    def load_text(cls, raw_text: str, *, verify: bool = True) -> "Pack":
        data = json.loads(raw_text)
        if isinstance(data, dict) and set(data.keys()) == {"data"}:
            data = data["data"]
        if verify:
            stored = data.get("packChecksumSha256")
            computed = compute_pack_checksum(raw_text if raw_text.lstrip().startswith("{")
                                             else json.dumps(data))
            if stored and computed != stored:
                raise PackError(f"pack checksum mismatch: computed {computed} != stored {stored}")
        pack = cls(data, raw_text)
        pack.validate()
        return pack

    @classmethod
    def load_file(cls, path: str, *, verify: bool = True) -> "Pack":
        with open(path, "r", encoding="utf-8") as f:
            return cls.load_text(f.read(), verify=verify)
