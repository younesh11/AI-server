"""
Fetch every assigned topic's pack from the backend and cache it under packs/, so the
user-simulation tests can run offline and repeatably. Generates a pack first if the
topic has never been built (409 -> POST generation -> poll -> download).

    OIEDU_EMAIL=... OIEDU_PASSWORD=... python fetch_packs.py [--level high_reading_level]

Credentials come from the environment; nothing is written to disk but the packs.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request
import urllib.error
from pathlib import Path

BASE = os.getenv("OIEDU_BASE", "https://d17au5u0ma5gfz.cloudfront.net/api/v1").rstrip("/")
EMAIL = os.getenv("OIEDU_EMAIL", "")
PASSWORD = os.getenv("OIEDU_PASSWORD", "")
PACKS = Path(__file__).parent / "packs"


def _req(method, path, token=None, body=None, timeout=120):
    url = f"{BASE}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _find_token(obj):
    stack = [obj]
    while stack:
        c = stack.pop()
        if isinstance(c, dict):
            for k in ("accessToken", "access_token", "token", "jwt", "idToken"):
                v = c.get(k)
                if isinstance(v, str) and len(v) > 20:
                    return v
            stack += list(c.values())
        elif isinstance(c, list):
            stack += c
    return None


def login() -> str:
    if not EMAIL or not PASSWORD:
        raise SystemExit("set OIEDU_EMAIL and OIEDU_PASSWORD")
    st, body = _req("POST", "/auth/login", body={"email": EMAIL, "password": PASSWORD})
    tok = _find_token(json.loads(body))
    if not tok:
        raise SystemExit(f"login failed ({st})")
    return tok


def topics(token) -> list[dict]:
    st, body = _req("GET", "/content/topics", token)
    data = json.loads(body)
    data = data.get("data", data) if isinstance(data, dict) else data
    return data if isinstance(data, list) else data.get("data", [])


def ensure_pack(token, topic_id, level) -> str | None:
    st, body = _req("GET", f"/offline-ai/topics/{topic_id}/pack?readingLevel={level}", token)
    if st == 200:
        return body
    if st != 409:
        print(f"    pack -> HTTP {st}")
        return None
    # generate
    st, body = _req("POST", f"/offline-ai/topics/{topic_id}/generations", token,
                    body={"readingLevel": level})
    gen = json.loads(body).get("data", {})
    gid = gen.get("generationId")
    print(f"    409 -> generating {gid} ...", end="", flush=True)
    for _ in range(60):
        if gen.get("status") == "ready" and gen.get("active"):
            break
        if gen.get("status") == "failed":
            print(" failed"); return None
        time.sleep(2)
        _, gb = _req("GET", f"/offline-ai/generations/{gid}", token)
        gen = json.loads(gb).get("data", {})
    print(" ready")
    st, body = _req("GET", f"/offline-ai/topics/{topic_id}/pack?readingLevel={level}", token)
    return body if st == 200 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", default="high_reading_level")
    args = ap.parse_args()
    PACKS.mkdir(exist_ok=True)

    token = login()
    ts = topics(token)
    print(f"{len(ts)} assigned topics\n")
    manifest = []
    for t in ts:
        tid, title = t.get("id"), t.get("title")
        print(f"• {title}  ({tid})")
        raw = ensure_pack(token, tid, args.level)
        if not raw:
            print("    SKIPPED (no pack)")
            continue
        path = PACKS / f"{tid}__{args.level}.json"
        path.write_text(raw, encoding="utf-8")
        manifest.append({"topicId": tid, "title": title, "level": args.level, "file": path.name,
                         "bytes": len(raw)})
        print(f"    saved {path.name} ({len(raw)} bytes)")
    (PACKS / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"\ncached {len(manifest)} packs -> {PACKS}")


if __name__ == "__main__":
    main()
