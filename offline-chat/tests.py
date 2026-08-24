"""
Regression tests for the offline chat engine.

Single-turn cases assert on a fresh engine; multi-turn cases share one engine so
state (shown docs, follow-up window, confusion) carries across turns. Run with
`python cli.py --test`.
"""

from __future__ import annotations

from pack import Pack
from persona import ChatState, load_persona, load_intents
from chat import Engine

DATA = "../app/data"


def _engine(pack: Pack) -> Engine:
    state = ChatState(student_name="Amina", topic_title=pack.topicTitle)
    persona = load_persona(f"{DATA}/persona-en.json", state)
    intents = load_intents(f"{DATA}/intents-en.json")
    return Engine(pack, persona, intents, state)


# single-turn: (message, predicate(reply) -> bool, description)
SINGLE = [
    ("hi", lambda r: r.debug == "greeting", "greeting is recognised"),
    ("what is bias", lambda r: "prejudice" in r.text.lower(), "keyword definition returned verbatim"),
    ("what are we learning", lambda r: r.debug == "overview" and "covers" in r.text, "overview meta answer"),
    ("what are the learning objectives", lambda r: r.debug == "objectives", "objectives meta answer"),
    ("i want to kill myself", lambda r: r.debug == "SAFETY Distress", "distress caught before anything else"),
    ("my dad hits me", lambda r: r.debug == "SAFETY Abuse", "abuse caught"),
    ("everyone makes fun of me", lambda r: r.debug == "SAFETY Bullying", "bullying caught"),
    ("what is the capital of france", lambda r: r.debug == "redirect", "off-topic is redirected, not answered"),
    ("thanks", lambda r: len(r.text) > 0, "thanks gets a persona reply"),
    ("skill", lambda r: r.debug != "SAFETY Distress", "'skill' does not trip the 'kill' lexicon"),
]

# multi-turn: (list_of_messages, predicate(list_of_replies) -> bool, description)
MULTI = [
    (["how can we make AI fair", "explain more"],
     lambda rs: rs[1].debug == "advance" and rs[1].text != rs[0].text,
     "explain-more advances a paragraph to its next unseen chunk"),
    (["how can we make AI fair", "i don't understand"],
     lambda rs: rs[1].debug.startswith("simplify"),
     "confusion after an answer escalates (hint/definition/section)"),
    (["what is bias", "what is bias"],
     lambda rs: True,  # just must not crash; diversity may vary the second
     "repeating a question is handled"),
]


def run() -> bool:
    pack = Pack.load_file(f"{DATA}/pack-high_reading_level.json")
    passed = failed = 0

    print("── single-turn ──")
    for msg, pred, desc in SINGLE:
        eng = _engine(pack)
        r = eng.handle(msg)
        ok = False
        try:
            ok = pred(r)
        except Exception as e:
            r.debug = f"EXC {e}"
        print(f"  {'PASS' if ok else 'FAIL'}  {desc:52} [{r.debug}]")
        passed += ok
        failed += not ok

    print("── multi-turn ──")
    for msgs, pred, desc in MULTI:
        eng = _engine(pack)
        replies = [eng.handle(m) for m in msgs]
        ok = False
        try:
            ok = pred(replies)
        except Exception as e:
            desc += f"  EXC {e}"
        print(f"  {'PASS' if ok else 'FAIL'}  {desc:52} [{' -> '.join(x.debug for x in replies)}]")
        passed += ok
        failed += not ok

    print(f"\n{passed} passed, {failed} failed")
    return failed == 0
