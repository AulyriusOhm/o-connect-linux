#!/usr/bin/env python3
"""Decoupe official/asar/background.js (bundle webpack « tableau ») en modules.

Sortie : <out>/modules/<index>.js + <out>/modules-index.tsv
Verifie que les tranches se reassemblent a l'identique.
"""
import os
import sys

KEYWORDS_REGEX = {
    "return", "typeof", "instanceof", "in", "of", "new", "delete", "void",
    "case", "do", "else", "yield", "await", "throw",
}
REGEX_PREV = set("(,=:[!&|?{};+-*%~^<>")


def find_bundle_array(src):
    pos = src.find("}([function(")
    if pos >= 0:
        return pos + 2
    pos = src.find("}([")
    if pos < 0:
        raise SystemExit("ancre '}([' introuvable")
    return pos + 2


def top_level_spans(src, start):
    spans = []
    i = start
    n = len(src)
    depth = 0
    mode = "code"
    pstack = []
    quote = None
    line_comment = False
    block_comment = False
    regex = False
    regex_class = False
    prev_sig = ""
    elem_start = None
    while i < n:
        ch = src[i]
        if mode == "code":
            if line_comment:
                if ch == "\n":
                    line_comment = False
                i += 1
                continue
            if block_comment:
                if ch == "*" and i + 1 < n and src[i + 1] == "/":
                    block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if regex:
                if ch == "\\":
                    i += 2
                    continue
                if ch == "[":
                    regex_class = True
                elif ch == "]":
                    regex_class = False
                elif ch == "/" and not regex_class:
                    regex = False
                i += 1
                continue
            if ch == "/":
                nxt = src[i + 1] if i + 1 < n else ""
                if nxt == "/":
                    line_comment = True
                    i += 2
                    continue
                if nxt == "*":
                    block_comment = True
                    i += 2
                    continue
                if prev_sig == "" or prev_sig in REGEX_PREV or prev_sig in KEYWORDS_REGEX:
                    regex = True
                    regex_class = False
                    i += 1
                    continue
            if ch in "\"'":
                quote = ch
                i += 1
                continue
            if ch == "`":
                mode = "tpl"
                i += 1
                continue
            if ch in "([{":
                depth += 1
                pstack.append(ch)
                prev_sig = ch
                i += 1
                continue
            if ch in ")]}":
                depth -= 1
                opened = pstack.pop() if pstack else ""
                if opened == "interp":
                    mode = "tpl"
                if opened == "[" and depth == 1:
                    if elem_start is not None:
                        spans.append((elem_start, i))
                    elif spans and spans[-1][0] == spans[-1][1]:
                        spans.pop()
                    elem_start = None
                    i += 1
                    break
                prev_sig = ch
                i += 1
                continue
            if depth == 1:
                if elem_start is None:
                    if not ch.isspace() and ch != ",":
                        elem_start = i
                    elif ch == ",":
                        spans.append((i, i))
                elif ch == ",":
                    spans.append((elem_start, i))
                    elem_start = None
            if not ch.isspace():
                prev_sig = ch
                if ch.isalnum() or ch in "_$":
                    j = i
                    while j > 0 and (src[j - 1].isalnum() or src[j - 1] in "_$"):
                        j -= 1
                    word = src[j:i + 1]
                    if word in KEYWORDS_REGEX:
                        prev_sig = word
            i += 1
            continue
        # mode == "tpl"
        if ch == "\\":
            i += 2
            continue
        if ch == "`":
            mode = "code"
            i += 1
            continue
        if ch == "$" and i + 1 < n and src[i + 1] == "{":
            depth += 1
            pstack.append("interp")
            mode = "code"
            i += 2
            continue
        i += 1
    return spans


def main():
    if len(sys.argv) < 3:
        print("usage: split_webpack.py <bundle.js> <outdir>", file=sys.stderr)
        return 2
    bundle, outdir = sys.argv[1], sys.argv[2]
    src = open(bundle, encoding="utf-8", errors="surrogateescape").read()
    start = find_bundle_array(src)
    spans = top_level_spans(src, start)
    moddir = os.path.join(outdir, "modules")
    os.makedirs(moddir, exist_ok=True)
    index_path = os.path.join(outdir, "modules-index.tsv")
    total = 0
    with open(index_path, "w", encoding="utf-8") as index:
        index.write("index\tpath\tbytes\toffset\thead\n")
        for idx, (a, b) in enumerate(spans):
            body = src[a:b]
            with open(os.path.join(moddir, f"{idx:04d}.js"), "w", encoding="utf-8",
                      errors="surrogateescape") as fh:
                fh.write(body)
            total += len(body)
            index.write(f"{idx}\tmodules/{idx:04d}.js\t{len(body)}\t{a}\t"
                        f"{body[:120].replace(chr(10), ' ')}\n")
    rebuilt = ",".join(src[a:b] for a, b in spans)
    original = src[spans[0][0]:spans[-1][1]]
    print(f"modules: {len(spans)} | {total / 1e6:.2f} Mo | reassemblage identique: {rebuilt == original}")
    print(f"-> {moddir}")
    print(f"-> {index_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
