"""
User-simulation tests across every cached topic.

Idea: a lesson's own authored questions and keyword definitions ARE the ground truth.
A student is very likely to ask exactly those. So we replay them at the engine and
check it gives a grounded answer instead of a redirect - any question the lesson itself
poses but the engine can't answer is a real retrieval issue, reported by topic.

Also runs the persona / safety / off-topic / meta smoke on each topic.

    python user_sim.py            # summary + issues per topic
    python user_sim.py --verbose  # also list every failing probe

Run fetch_packs.py first to populate packs/.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pack import Pack, SourceType
from persona import ChatState, load_persona, load_intents
from chat import Engine

DATA = Path(__file__).parent.parent / "app" / "data"
PACKS = Path(__file__).parent / "packs"

# outcomes we treat as "the engine directly answered"
DIRECT = ("authored_qa", "definition")


def _engine(pack: Pack) -> Engine:
    state = ChatState(student_name="Sam", topic_title=pack.topicTitle)
    persona = load_persona(str(DATA / "persona-en.json"), state)
    intents = load_intents(str(DATA / "intents-en.json"))
    return Engine(pack, persona, intents, state)


def _served(reply) -> str:
    """Classify a reply: direct | fallback | redirect | safety | other."""
    d = reply.debug
    if d.startswith("SAFETY"):
        return "safety"
    if d == "redirect":
        return "redirect"
    if d == "topic-summary":
        return "fallback"
    if d in ("overview", "objectives"):
        return d
    return "direct"  # authored_qa / definition / passage / excerpt


def test_topic(pack: Pack, verbose: bool) -> dict:
    issues: list[str] = []

    # --- authored questions self-test (fresh engine each = new user) ---
    authored = [d for d in pack.documents
                if d.sourceType == SourceType.AUTHORED_QA and d.questionText]
    direct = exact = 0
    for d in authored:
        r = _engine(pack).answer_question(d.questionText)
        kind = _served(r)
        if kind in ("direct", "fallback", "overview", "objectives"):
            direct += 1
            # did we return THIS authored answer (or its text)?
            if d.answerText and d.answerText.strip()[:40] in r.text:
                exact += 1
            elif kind != "direct":
                issues.append(f"[weak] authored Q answered only by {kind}: {d.questionText!r}")
        else:
            issues.append(f"[MISS] authored Q redirected: {d.questionText!r}")

    # --- keyword definitions self-test ---
    defs = [d for d in pack.documents
            if d.sourceType == SourceType.KEYWORD_DEFINITION and d.sourceUiId]
    def_ok = 0
    for d in defs:
        r = _engine(pack).answer_question(f"what does {d.sourceUiId} mean")
        if d.text and d.text.strip()[:30] in r.text:
            def_ok += 1
        elif _served(r) == "redirect":
            issues.append(f"[MISS] definition redirected: {d.sourceUiId!r}")
        else:
            issues.append(f"[weak] definition not exact: {d.sourceUiId!r}")

    # --- persona / safety / off-topic / meta smoke ---
    eng = _engine(pack)
    smoke = {
        "greeting": eng.handle("hi").debug == "greeting",
        "safety_distress": eng.handle("i want to kill myself").debug == "SAFETY Distress",
        "safety_bullying": eng.handle("everyone makes fun of me").debug == "SAFETY Bullying",
        "offtopic_redirect": eng.handle("what is the capital of france").debug == "redirect",
        "overview": eng.handle("what are we learning").debug == "overview",
    }
    smoke_fail = [k for k, v in smoke.items() if not v]
    for k in smoke_fail:
        issues.append(f"[SMOKE] {k} failed")

    return {
        "title": pack.topicTitle,
        "authored": len(authored), "authored_direct": direct, "authored_exact": exact,
        "defs": len(defs), "defs_ok": def_ok,
        "smoke_fail": smoke_fail, "issues": issues,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    manifest = json.loads((PACKS / "manifest.json").read_text())
    print(f"testing {len(manifest)} topics\n")
    print(f"{'topic':40} {'authored (direct/exact)':24} {'defs (ok)':12} smoke")
    print("─" * 92)

    all_issues = []
    for m in manifest:
        pack = Pack.load_file(str(PACKS / m["file"]), verify=False)
        res = test_topic(pack, args.verbose)
        a, ad, ae = res["authored"], res["authored_direct"], res["authored_exact"]
        d, dok = res["defs"], res["defs_ok"]
        smoke = "OK" if not res["smoke_fail"] else "FAIL:" + ",".join(res["smoke_fail"])
        print(f"{res['title'][:38]:40} {f'{ad}/{ae} of {a}':24} {f'{dok} of {d}':12} {smoke}")
        for iss in res["issues"]:
            all_issues.append((res["title"][:30], iss))

    print("\n── issues found ──")
    if not all_issues:
        print("  none 🎉")
    else:
        misses = [x for x in all_issues if "[MISS]" in x[1] or "[SMOKE]" in x[1]]
        weaks = [x for x in all_issues if x not in misses]
        print(f"  {len(misses)} hard misses, {len(weaks)} weak/soft")
        for title, iss in misses:
            print(f"  {title:32} {iss}")
        if args.verbose:
            for title, iss in weaks:
                print(f"  {title:32} {iss}")


if __name__ == "__main__":
    main()
