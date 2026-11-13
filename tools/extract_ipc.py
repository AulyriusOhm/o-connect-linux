#!/usr/bin/env python3
"""Extrait les canaux IPC / bus du main process officiel.

Sortie :
  official/main/enums.tsv          : module, objet exporte, membre, valeur
  official/main/ipc-channels.tsv   : sens, canal resolu, expression d'origine, module, offset

usage: extract_ipc.py [--print]
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from split_webpack import find_bundle_array, top_level_spans

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = os.path.join(ROOT, "official", "asar", "background.js")
OUT = os.path.join(ROOT, "official", "main")

ALIAS_RE = re.compile(r'([A-Za-z_$][\w$]*)=n\((\d+)\)')
EXPORT_RE = re.compile(r'n\.d\(t,"([^"]+)",\(function\(\)\{return ([A-Za-z_$][\w$]*)\}\)\)')
PAIR_RE = re.compile(r'(?:"([^"]+)"|\b([A-Za-z_$][\w$]*)\b):("(?:[^"\\]|\\.)*"|!?\d+(?:\.\d+)?(?:e\d+)?)')


def module_bodies(src):
    start = find_bundle_array(src)
    return [(i, src[a:b], a) for i, (a, b) in enumerate(top_level_spans(src, start))]


def parse_objects(body):
    objs = {}
    for m in re.finditer(r'(?:const |var |let )?([A-Za-z_$][\w$]*)=\{', body):
        name, i, depth = m.group(1), m.end() - 1, 0
        while i < len(body):
            ch = body[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        chunk = body[m.end():i]
        if "{" in chunk or len(chunk) > 6000:
            continue
        pairs = PAIR_RE.findall(chunk)
        if len(pairs) < 2:
            continue
        vals = {}
        for key, ident, val in pairs:
            k = key or ident
            if not re.fullmatch(r"[A-Z_0-9$]+", k):
                continue
            if val.startswith('"'):
                vals[k] = val[1:-1]
            else:
                vals[k] = val
        if len(vals) >= 2:
            objs[name] = vals
    return objs


def main():
    src = open(BUNDLE, encoding="utf-8", errors="surrogateescape").read()
    mods = module_bodies(src)
    aliases, exports, enums = {}, {}, {}
    for idx, body, _ in mods:
        aliases[idx] = {m[0]: int(m[1]) for m in ALIAS_RE.findall(body)}
        exports[idx] = {m[0]: m[1] for m in EXPORT_RE.findall(body)}
        objs = parse_objects(body)
        if objs:
            enums[idx] = objs

    def resolve(idx, expr):
        parts = expr.split(".")
        if len(parts) < 3:
            return None, None
        alias, export_name, member = parts[0], parts[1], parts[2]
        mid = aliases.get(idx, {}).get(alias)
        if mid is None:
            return None, None
        var = exports.get(mid, {}).get(export_name)
        if var is None:
            return None, None
        obj = enums.get(mid, {}).get(var)
        if not obj or member not in obj:
            return None, f"{export_name}.{member}"
        return obj[member], f"{export_name}.{member}"

    rows, enum_rows = [], []
    for mid, objs in enums.items():
        for var, kv in objs.items():
            exp = [e for e, v in exports[mid].items() if v == var]
            for k, v in kv.items():
                enum_rows.append((mid, exp[0] if exp else var, k, v))

    for idx, body, base in mods:
        for m in re.finditer(r'ipcMain\.(on|handle|once)\("([^"]+)"', body):
            rows.append(("ipcMain." + m.group(1), m.group(2), m.group(0), idx, base + m.start()))
        for m in re.finditer(r'ipcMain\.(on|handle|once)\(([A-Za-z_$][\w$.]+)', body):
            val, exp = resolve(idx, m.group(2))
            if val:
                rows.append(("ipcMain." + m.group(1), val, exp, idx, base + m.start()))
        for m in re.finditer(r'ipcRenderer\.(on|once|send|invoke|sendSync)\("([^"]+)"', body):
            rows.append(("ipcRenderer." + m.group(1), m.group(2), m.group(0), idx, base + m.start()))
        for m in re.finditer(r'webContents\.send\("([^"]+)"', body):
            rows.append(("webContents.send", m.group(1), m.group(0), idx, base + m.start()))
        for m in re.finditer(r'([A-Za-z_$][\w$]*)\.a\.(on|emit)\(([A-Za-z_$][\w$.]+),', body):
            if aliases.get(idx, {}).get(m.group(1)) != 1:
                continue
            val, exp = resolve(idx, m.group(3))
            if val:
                kind = "bus.on (renderer->main)" if m.group(2) == "on" else "bus.emit (main->renderer)"
                rows.append((kind, val, exp, idx, base + m.start()))
        for m in re.finditer(r'\.register\(([A-Za-z_$][\w$]*\.[A-Za-z_$][\w$]*\.[A-Z_0-9$]+),', body):
            val, exp = resolve(idx, m.group(1))
            if val:
                rows.append(("service.register", val, exp, idx, base + m.start()))

    seen, uniq = set(), []
    for r in rows:
        key = (r[0], r[1])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "enums.tsv"), "w", encoding="utf-8") as fh:
        fh.write("module\tobjet\tmembre\tvaleur\n")
        for r in sorted(enum_rows):
            fh.write("\t".join(str(x) for x in r) + "\n")
    with open(os.path.join(OUT, "ipc-channels.tsv"), "w", encoding="utf-8") as fh:
        fh.write("sens\tcanal\texpression\tmodule\toffset\n")
        for r in sorted(uniq):
            fh.write("\t".join(str(x) for x in r) + "\n")

    from collections import Counter
    kind = Counter(r[0] for r in uniq)
    print(f"canaux uniques: {len(uniq)}")
    for k, v in sorted(kind.items()):
        print(f"  {k}: {v}")
    print(f"enums: {len(enum_rows)} entrees -> official/main/enums.tsv")
    print("-> official/main/ipc-channels.tsv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
