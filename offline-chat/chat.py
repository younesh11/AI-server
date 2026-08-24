"""
The chat engine - orchestrates the conversation layer over the §6 retrieval core.

Mirrors the existing client's ChatController.Handle: safety first, then conversational
intent, then follow-ups (explain-more / confusion escalation), then meta, then retrieval
with diversity and a topic-summary fallback. Answers are always verbatim pack text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pack import Pack, Document, SourceType
from retrieval import Retriever, tokenize
from answer import (choose_answer, detect_meta, overview_answer, objectives_answer,
                    explain_more, didnt_get_it, body, excerpt, GROUNDING_MIN)
import persona as P

SERVE_GROUNDING = 0.45     # "confident enough" bar for diversity + fallback decisions
_HEADINGS = re.compile(r"^\s*(teaching content|key points|story version)\s*", re.I)


def clean(text: str) -> str:
    """Strip the authored heading prefixes the backend leaves in paragraph text."""
    return _HEADINGS.sub("", text or "").strip()


@dataclass
class Reply:
    text: str
    chips: list[str] = field(default_factory=list)
    debug: str = ""


class Engine:
    def __init__(self, pack: Pack, persona: P.Persona, router: P.IntentRouter,
                 state: P.ChatState):
        self.pack = pack
        self.persona = persona
        self.router = router
        self.state = state
        self.retriever = Retriever(pack)
        self.vocab = set()
        for d in pack.answerable:
            self.vocab.update(tokenize(" ".join(x for x in (d.text, d.questionText, d.answerText) if x)))

    # ---- starters / chips ----
    @staticmethod
    def _pick_questions(docs, n) -> list[str]:
        """Dedupe, and prefer entries that are actual questions (end with '?')."""
        seen, uniq = set(), []
        for d in docs:
            q = (d.questionText or "").strip()
            if q and q not in seen:
                seen.add(q)
                uniq.append(q)
        questions = [q for q in uniq if q.endswith("?")]
        return (questions + [q for q in uniq if not q.endswith("?")])[:n]

    def starters(self, n=3) -> list[str]:
        return self._pick_questions(
            (d for d in self.pack.documents if d.sourceType == SourceType.AUTHORED_QA), n)

    def section_starters(self, section_id, n=3) -> list[str]:
        qs = self._pick_questions(
            (d for d in self.pack.by_section.get(section_id, [])
             if d.sourceType == SourceType.AUTHORED_QA), n)
        return qs or self.starters(n)

    def suggestions(self) -> list[str]:
        fresh = [q for q in self.starters(6) if q not in self.state.asked_starters]
        return fresh[:3] or self.starters(3)

    # ---- main entry ----
    def handle(self, raw: str) -> Reply:
        self.state.turns_since_topic += 1

        # 1. safety, always first
        hit = self.router.check_safety(raw)
        if hit != P.NONE:
            return Reply(self.persona.safety_response(hit), debug=f"SAFETY {hit}")

        # 2. meta questions answered from structure
        meta = detect_meta(raw)
        if meta == "overview":
            a = overview_answer(self.pack)
            return self._with_chips(Reply(a.text, debug="overview"))
        if meta == "objectives":
            a = objectives_answer(self.pack)
            if a.kind != "none":
                return self._with_chips(Reply(a.text, debug="objectives"))

        # 3. conversational intent
        intent = self.router.classify(raw, self.state, self.vocab)

        if intent == P.EMPTY:
            return self._with_chips(Reply(self.persona.line("empty"), debug="empty"))
        if intent == P.GREETING:
            return self._with_chips(Reply(self.persona.greeting(), debug="greeting"),
                                    self.starters(3))
        if intent == P.HOWAREYOU:
            return self._with_chips(Reply(self.persona.line("howAreYou")))
        if intent in (P.WHOAREYOU, P.AREYOUREAL):
            key = "areYouReal" if intent == P.AREYOUREAL and self.persona.p.get("areYouReal") else "whoAreYou"
            return self._with_chips(Reply(self.persona.line(key)))
        if intent == P.OFFTOPIC:
            return self._with_chips(Reply(self.persona.line("offTopic")))
        if intent == P.THANKS:
            return self._with_chips(Reply(self.persona.line("thanks")))
        if intent == P.ACK:
            return self._with_chips(Reply(self.persona.line("keepGoing")))
        if intent == P.GOODBYE:
            return self._with_chips(Reply(self.persona.line("goodbye")))

        if intent in (P.CONFUSION, P.SIMPLER):
            if self.state.follow_up_valid:
                return self._with_chips(self.simplify())
            return self._with_chips(Reply(self.persona.line("confusedNoTopic")))

        if intent == P.REPEAT:
            if self.state.follow_up_valid and self.state.current_doc:
                return self._with_chips(Reply(clean(body(self.state.current_doc)), debug="repeat"))
            return self._with_chips(Reply(self.persona.line("empty")))

        if intent in (P.FOLLOWUP, P.EXAMPLE):
            if self.state.follow_up_valid:
                return self._with_chips(self.advance())
            return self.answer_question(raw)

        # default: a real question
        return self.answer_question(raw)

    # ---- retrieval path ----
    def answer_question(self, raw: str) -> Reply:
        self.state.question_count += 1
        ranked, intent = self.retriever.rank_all(raw)
        shown = self.state.shown_doc_ids

        # [diversity] demote already-shown docs, but only when a fresh, confident
        # alternative actually exists - never trade a good answer for a weaker-newer one
        if any(s.doc.id not in shown and s.grounding >= SERVE_GROUNDING for s in ranked):
            ranked = sorted(ranked, key=lambda s: -(s.score * 0.6 if s.doc.id in shown else s.score))

        a = choose_answer(self.pack, ranked, set(tokenize(raw)), shown, intent)

        # [topic-summary fallback] nothing confident -> the section's own summary + chips
        if a.kind == "none" or (a.doc and self._needs_fallback(a, ranked)):
            fb = self.topic_summary(ranked)
            if fb is not None:
                return fb
        if a.kind == "none":
            return self._with_chips(Reply(self.persona.line("notInLesson"), debug="redirect"))

        if a.doc is not None:
            self.state.set_topic(a.doc, a.doc.lessonSectionId)
        sec = self.pack.node_by_id.get(a.doc.nodeId) if a.doc else None
        pointer = ("\n\n" + self.persona.section_pointer(sec.title)) if sec and sec.title else ""
        return self._with_chips(Reply(clean(a.text) + pointer, debug=a.reason))

    @staticmethod
    def _needs_fallback(a, ranked) -> bool:
        top = ranked[0] if ranked else None
        if top is None:
            return True
        cleaned = clean(a.text)
        return top.grounding < SERVE_GROUNDING or len(cleaned) < 60

    def topic_summary(self, ranked) -> Reply | None:
        if not ranked:
            return None
        section_id = ranked[0].doc.lessonSectionId
        if not section_id:
            return None
        chips = self.section_starters(section_id, 3)
        # summary = first substantial paragraph in the section
        paras = [d for d in self.pack.by_section.get(section_id, [])
                 if d.sourceType in (SourceType.PARAGRAPH, SourceType.ACTIVITY_EXPLANATION)]
        summary = ""
        for d in paras:
            c = clean(body(d))
            if len(c) >= 60:
                summary = excerpt(c)
                self.state.set_topic(d, section_id)
                break
        if not summary:
            return None
        self.state.shown_section_ids.add(section_id)
        sec = self.pack.node_by_id.get(paras[0].nodeId) if paras else None
        pointer = ("\n\n" + self.persona.section_pointer(sec.title)) if sec and sec.title else ""
        return self._with_chips(Reply(summary + pointer, debug="topic-summary"), chips)

    # ---- confusion escalation: hint -> definition -> section ----
    def simplify(self) -> Reply:
        self.state.confusion_on_current += 1
        lead = self.persona.line("encourageConfused") + "\n\n"
        current = self.state.current_doc
        section_id = current.lessonSectionId if current else None
        shown = self.state.shown_doc_ids

        alt = None
        if self.state.confusion_on_current == 1 and section_id:
            alt = next((d for d in self.pack.by_section.get(section_id, [])
                        if d.sourceType == SourceType.ACTIVITY_HINT and d.id not in shown), None)
        if alt is None and self.state.confusion_on_current <= 2:
            alt = didnt_get_it(self.pack, current, shown)

        if alt is not None:
            self.state.set_topic(alt, alt.lessonSectionId)
            prefix = "Here's a hint: " if alt.sourceType == SourceType.ACTIVITY_HINT else ""
            return Reply(lead + prefix + clean(body(alt)), debug="simplify")

        sec = self.pack.node_by_id.get(current.nodeId) if current else None
        title = sec.title if sec else "this"
        return Reply(lead + f"Let's go back over \"{title}\" together - it explains this step by step.",
                     debug="simplify-section")

    # ---- explain more: next chunk, then rest of section ----
    def advance(self) -> Reply:
        nxt = explain_more(self.pack, self.state.current_doc, self.state.shown_doc_ids)
        if nxt is None:
            return Reply(self.persona.line("topicExhausted"), debug="exhausted")
        self.state.set_topic(nxt, nxt.lessonSectionId)
        sec = self.pack.node_by_id.get(nxt.nodeId)
        pointer = ("\n\n" + self.persona.section_pointer(sec.title)) if sec and sec.title else ""
        return Reply(clean(body(nxt)) + pointer, debug="advance")

    # ---- helper ----
    def _with_chips(self, reply: Reply, chips=None) -> Reply:
        reply.chips = chips if chips is not None else self.suggestions()
        return reply
