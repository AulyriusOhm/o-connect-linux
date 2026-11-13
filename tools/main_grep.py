#!/usr/bin/env python3
"""Recherche dans official/asar/background.js avec offsets et contexte.

usage:
  main_grep.py <regex> [-C 200] [-n 20] [-i]
  main_grep.py --module 1234        # affiche official/main/modules/1234.js
  main_grep.py --offset 664924      # situe un offset (module + extrait)
"""
import argparse
import bisect
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = os.path.join(ROOT, "official", "asar", "background.js")
INDEX = os.path.join(ROOT, "official", "main", "modules-index.tsv")
MODULES = os.path.join(ROOT, "official", "main", "modules")


def load_index():
    starts, ids = [], []
    if not os.path.exists(INDEX):
        return starts, ids
    with open(INDEX, encoding="utf-8") as fh:
        next(fh)
        for line in fh:
            idx, path, size, off, head = line.rstrip("\n").split("\t", 4)
            starts.append(int(off))
            ids.append(int(idx))
    return starts, ids


def module_of(starts, ids, offset):
    if not starts:
        return None
    i = bisect.bisect_right(starts, offset) - 1
    return ids[i] if i >= 0 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pattern", nargs="?")
    ap.add_argument("-C", "--context", type=int, default=120)
    ap.add_argument("-n", "--limit", type=int, default=20)
    ap.add_argument("-i", "--ignore-case", action="store_true")
    ap.add_argument("--module", type=int)
    ap.add_argument("--offset", type=int)
    args = ap.parse_args()

    starts, ids = load_index()
    if args.module is not None:
        path = os.path.join(MODULES, f"{args.module:04d}.js")
        sys.stdout.write(open(path, encoding="utf-8", errors="surrogateescape").read())
        return 0
    src = open(BUNDLE, encoding="utf-8", errors="surrogateescape").read()
    if args.offset is not None:
        mod = module_of(starts, ids, args.offset)
        print(f"offset {args.offset} -> module {mod}")
        print(repr(src[max(0, args.offset - args.context):args.offset + args.context]))
        return 0
    if not args.pattern:
        ap.error("pattern requis")
    flags = re.IGNORECASE if args.ignore_case else 0
    ms = list(re.finditer(args.pattern, src, flags))
    print(f"### {args.pattern} : {len(ms)} hits")
    for m in ms[:args.limit]:
        mod = module_of(starts, ids, m.start())
        s = max(0, m.start() - args.context)
        e = min(len(src), m.end() + args.context)
        print(f"\n@{m.start()} (mod {mod}) ::: {src[s:e]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
