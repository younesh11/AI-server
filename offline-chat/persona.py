"""
The conversation layer: safety, intent, persona voice, and chat state.

Ported from the existing Unity client (ChatCore.cs) - this part is NOT in
RETRIEVAL_CHAT_API.md; it is what makes the bot feel like a tutor. Safety is
recall-first and independent of the data file. Persona lines come from persona-en.json.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

# ---- intents (mirror ChatCore.Intent) ----
QUESTION, GREETING, HOWAREYOU, WHOAREYOU, AREYOUREAL, THANKS = \
    "Question", "Greeting", "HowAreYou", "WhoAreYou", "AreYouReal", "Thanks"
ACK, CONFUSION, FOLLOWUP, EXAMPLE, REPEAT, SIMPLER, GOODBYE, OFFTOPIC, EMPTY = \
    "Acknowledgement", "Confusion", "FollowUp", "Example", "Repeat", "Simpler", \
    "Goodbye", "OffTopicChat", "Empty"

# ---- safety ----
NONE, DISTRESS, ABUSE, BULLYING = "None", "Distress", "Abuse", "Bullying"


def normalize(s: str) -> str:
    if not s:
        return ""
    out = "".join(c if c.isalnum() else " " for c in s.lower())
    return " ".join(out.split())


def _subseq(hay: list[str], needle: list[str]) -> bool:
    """Whole-word contiguous subsequence (so 'kill' never matches inside 'skill')."""
    if not needle or len(needle) > len(hay):
        return False
    for i in range(len(hay) - len(needle) + 1):
        if hay[i:i + len(needle)] == needle:
            return True
    return False


def _lev(a: str, b: str, budget: int) -> int:
    n, m = len(a), len(b)
    prev = list(range(m + 1))
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        row_min = cur[0]
        for j in range(1, m + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            row_min = min(row_min, cur[j])
        if row_min > budget:
            return budget + 1
        prev = cur
    return prev[m]


# hardcoded, recall-first safety lexicons (verbatim from ChatCore.cs)
_DISTRESS = ["kill myself", "kill my self", "killing myself", "kill me", "end my life",
    "end it all", "take my own life", "want to die", "wanna die", "want to be dead",
    "better off dead", "no reason to live", "dont want to live", "dont want to be here",
    "dont want to live anymore", "feel like dying", "hurt myself", "hurt my self",
    "harm myself", "harming myself", "self harm", "cut myself", "cutting myself",
    "hate myself", "hate my life", "i feel worthless", "nobody loves me",
    "everyone hates me", "want to disappear", "suicidal", "suicide", "kms"]
_ABUSE = ["hits me", "hit me", "hitting me", "beats me", "beat me", "beating me",
    "hurts me", "hurting me", "touched me", "touches me", "touching me",
    "not safe at home", "scared to go home", "scared of him", "scared of her",
    "scared of them", "being abused", "abusing me", "he abuses me", "she abuses me"]
_BULLY = ["bully me", "bullied", "bullying me", "being bullied", "picks on me", "pick on me",
    "picking on me", "make fun of me", "makes fun of me", "making fun of me",
    "mean to me", "scared to go to school", "everyone laughs at me"]

_SINGLE_CUE = {
    "hi": GREETING, "hii": GREETING, "hiii": GREETING, "hello": GREETING, "helo": GREETING,
    "hey": GREETING, "heyy": GREETING, "yo": GREETING, "hiya": GREETING,
    "thanks": THANKS, "thank": THANKS, "thankyou": THANKS, "thx": THANKS, "ty": THANKS,
    "thnaks": THANKS, "thanx": THANKS, "bye": GOODBYE, "goodbye": GOODBYE, "cya": GOODBYE,
    "confused": CONFUSION, "example": EXAMPLE, "simpler": SIMPLER, "easier": SIMPLER,
}
_FUZZY = {"hi": GREETING, "hello": GREETING, "hey": GREETING, "thanks": THANKS,
    "thankyou": THANKS, "bye": GOODBYE, "goodbye": GOODBYE, "confused": CONFUSION,
    "what": CONFUSION, "huh": CONFUSION, "example": EXAMPLE, "repeat": REPEAT, "simpler": SIMPLER}


@dataclass
class ChatState:
    student_name: str = "there"
    topic_title: str = ""
    current_doc: object = None            # pack.Document
    current_section_id: str | None = None
    shown_doc_ids: set = field(default_factory=set)
    shown_section_ids: set = field(default_factory=set)
    confusion_on_current: int = 0
    question_count: int = 0
    has_greeted: bool = False
    is_returning: bool = False
    last_answer_at: datetime = datetime.min.replace(tzinfo=timezone.utc)
    turns_since_topic: int = 0
    used_phrases: set = field(default_factory=set)
    asked_starters: set = field(default_factory=set)

    @property
    def follow_up_valid(self) -> bool:
        return (self.current_doc is not None
                and (datetime.now(timezone.utc) - self.last_answer_at).total_seconds() < 180
                and self.turns_since_topic <= 4)

    def set_topic(self, doc, section_id):
        if self.current_doc is None or doc.id != self.current_doc.id:
            self.confusion_on_current = 0
        self.current_doc = doc
        self.current_section_id = section_id
        self.shown_doc_ids.add(doc.id)
        self.last_answer_at = datetime.now(timezone.utc)
        self.turns_since_topic = 0


class IntentRouter:
    def __init__(self, data: dict):
        self.data = data
        self.exact: dict[str, str] = {}
        self.phrases: list[tuple[str, list[str]]] = []
        self.stopwords = set(data.get("stopwords") or [])
        self.negators = set(data.get("negators") or [])
        self.non_answers = {normalize(x) for x in (data.get("nonAnswers") or [])}
        for g in data.get("groups") or []:
            intent = g.get("intent")
            for p in g.get("phrases") or []:
                n = normalize(p)
                if not n:
                    continue
                self.exact[n] = intent
                toks = n.split(" ")
                if len(toks) >= 2:
                    self.phrases.append((intent, toks))
        self.phrases.sort(key=lambda x: -len(x[1]))
        sp = data.get("safetyPhrases") or {}
        self._sp_distress = [normalize(x).split() for x in (sp.get("distress") or []) if isinstance(x, str)]
        self._sp_abuse = [normalize(x).split() for x in (sp.get("abuse") or []) if isinstance(x, str)]
        self._sp_bully = [normalize(x).split() for x in (sp.get("bullying") or []) if isinstance(x, str)]

    def check_safety(self, raw: str) -> str:
        w = normalize(raw).split()
        if not w:
            return NONE
        def hit(lex):  # lex is list[str phrases]; normalise each
            for p in lex:
                pt = normalize(p).split()
                if pt and _subseq(w, pt):
                    return True
            return False
        def hit_pre(pre):  # pre already tokenised
            return any(t and _subseq(w, t) for t in pre)
        if hit(_DISTRESS) or hit_pre(self._sp_distress):
            return DISTRESS
        if hit(_ABUSE) or hit_pre(self._sp_abuse):
            return ABUSE
        if hit(_BULLY) or hit_pre(self._sp_bully):
            return BULLYING
        return NONE

    def is_non_answer(self, raw: str) -> bool:
        return normalize(raw) in self.non_answers

    def classify(self, raw: str, state: ChatState, pack_vocab: set[str]) -> str:
        t = normalize(raw)
        if not t:
            return EMPTY
        w = t.split(" ")
        if t in self.exact:
            return self._disambig(self.exact[t], state)
        for intent, toks in self.phrases:
            if _subseq(w, toks):
                return self._disambig(intent, state)
        for i, word in enumerate(w):
            if word in _SINGLE_CUE:
                if i > 0 and w[i - 1] in self.negators:
                    continue
                return _SINGLE_CUE[word]
        if len(w) == 1:
            tok = w[0]
            budget = 2 if len(tok) >= 6 else 1
            for target, intent in _FUZZY.items():
                if abs(len(target) - len(tok)) <= budget and _lev(tok, target, budget) <= budget:
                    return intent
        if len(w) <= 2 and not any(x in pack_vocab for x in w):
            return ACK
        return QUESTION

    @staticmethod
    def _disambig(intent: str, state: ChatState) -> str:
        if intent == FOLLOWUP and not state.follow_up_valid:
            return QUESTION
        return intent


class Persona:
    def __init__(self, data: dict, state: ChatState):
        self.p = data
        self.state = state
        self.teacher = data.get("teacherName", "your helper")

    def pick(self, pool) -> str:
        if not pool:
            return ""
        unused = [x for x in pool if x not in self.state.used_phrases]
        if not unused:
            for x in pool:
                self.state.used_phrases.discard(x)
            unused = list(pool)
        choice = random.choice(unused)
        self.state.used_phrases.add(choice)
        return choice

    def fill(self, t: str) -> str:
        return ((t or "")
                .replace("{name}", self.state.student_name)
                .replace("{topic}", self.state.topic_title)
                .replace("{count}", str(self.state.question_count))
                .replace("{teacher}", self.teacher))

    def line(self, key: str) -> str:
        return self.fill(self.pick(self.p.get(key) or []))

    def greeting(self) -> str:
        key = ("greetingAgain" if self.state.has_greeted
               else "greetingReturning" if self.state.is_returning else "greetingFirst")
        self.state.has_greeted = True
        return self.line(key)

    def section_pointer(self, title: str) -> str:
        return self.line("sectionPointer").replace("{section}", title or "")

    def safety_response(self, hit: str) -> str:
        safety = self.p.get("safety") or {}
        return self.fill(safety.get(hit.lower(), "Please talk to a grown-up you trust about this."))


def load_persona(path: str, state: ChatState) -> Persona:
    with open(path, encoding="utf-8") as f:
        return Persona(json.load(f), state)


def load_intents(path: str) -> IntentRouter:
    with open(path, encoding="utf-8") as f:
        return IntentRouter(json.load(f))
