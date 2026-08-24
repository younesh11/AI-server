"""
Chat REPL for the offline-chat reference engine.

    python cli.py                          chat against the local high-level pack
    python cli.py --level low_reading_level
    python cli.py --pack /path/to/pack.json
    python cli.py --topic <id> --base http://localhost:8000   fetch a pack via the wrapper
    python cli.py --test                   run the regression suite

Type a question and press enter. Ctrl-D or "quit" to exit.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request

from pack import Pack
from persona import ChatState, load_persona, load_intents
from chat import Engine

DATA = "../app/data"


def fetch_pack(base: str, topic: str, level: str) -> str:
    url = f"{base.rstrip('/')}/offline-ai/topics/{topic}/pack?readingLevel={level}"
    with urllib.request.urlopen(url, timeout=120) as resp:
        if resp.status != 200:
            raise SystemExit(f"pack fetch failed: HTTP {resp.status}")
        return resp.read().decode("utf-8")


def load(args) -> Pack:
    if args.pack:
        return Pack.load_file(args.pack, verify=not args.no_verify)
    if args.topic:
        raw = fetch_pack(args.base, args.topic, args.level)
        print(f"[fetched pack from {args.base} - {len(raw)} bytes]")
        return Pack.load_text(raw, verify=not args.no_verify)
    return Pack.load_file(f"{DATA}/pack-{args.level}.json", verify=not args.no_verify)


def main() -> None:
    ap = argparse.ArgumentParser(description="Offline chat reference engine")
    ap.add_argument("--level", default="high_reading_level",
                    choices=["low_reading_level", "mid_reading_level", "high_reading_level"])
    ap.add_argument("--pack", help="path to a pack JSON file")
    ap.add_argument("--topic", help="topic id to fetch via the wrapper")
    ap.add_argument("--base", default="http://localhost:8000", help="wrapper base url")
    ap.add_argument("--name", default="Amina", help="student name")
    ap.add_argument("--no-verify", action="store_true", help="skip checksum verification")
    ap.add_argument("--test", action="store_true", help="run the regression suite and exit")
    args = ap.parse_args()

    if args.test:
        import tests
        sys.exit(0 if tests.run() else 1)

    pack = load(args)
    print(f"[loaded] {pack.topicTitle} ({pack.readingLevel}) - "
          f"{len(pack.documents)} docs, {len(pack.answerable)} answerable, {len(pack.nodes)} nodes")

    state = ChatState(student_name=args.name, topic_title=pack.topicTitle)
    persona = load_persona(f"{DATA}/persona-en.json", state)
    intents = load_intents(f"{DATA}/intents-en.json")
    eng = Engine(pack, persona, intents, state)

    greet = eng.handle("hi")
    _render(greet)

    while True:
        try:
            msg = input("\nyou › ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye!")
            break
        if not msg:
            continue
        if msg.lower() in ("quit", "exit", ":q"):
            print("bye!")
            break
        _render(eng.handle(msg))


def _render(reply) -> None:
    print(f"\nNova › {reply.text}")
    if reply.chips:
        print("        chips: " + "  ·  ".join(reply.chips))
    if reply.debug:
        print(f"        \033[90m[{reply.debug}]\033[0m")


if __name__ == "__main__":
    main()
