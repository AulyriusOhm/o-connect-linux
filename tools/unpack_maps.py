#!/usr/bin/env python3
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASAR = os.path.join(ROOT, "official", "asar")
OUT = os.path.join(ROOT, "official", "src-recovered")


def safe(name):
    parts = [p for p in re.split(r"[/\\]", name) if p not in ("", ".", "..")]
    return os.path.join(*parts)


def main():
    total = 0
    written = 0
    for mapfile in sorted(glob.glob(os.path.join(ASAR, "**", "*.js.map"), recursive=True)):
        try:
            j = json.load(open(mapfile, encoding="utf-8"))
        except Exception as exc:
            print(f"SKIP {mapfile}: {exc}")
            continue
        sources = j.get("sources") or []
        contents = j.get("sourcesContent") or []
        bundle = os.path.relpath(mapfile, ASAR)[: -len(".js.map")]
        for src, body in zip(sources, contents):
            if not body:
                continue
            rel = safe(f"{bundle}__/{src}")
            path = os.path.join(OUT, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
            written += 1
            total += len(body)
    print(f"sources écrites: {written} | {total / 1e6:.1f} Mo -> {os.path.relpath(OUT, ROOT)}")


if __name__ == "__main__":
    main()
