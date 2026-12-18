#!/usr/bin/env python3
"""Parse un dump uiautomator (XML) : localise des nœuds par texte/content-desc.

Usage :
  uiauto.py center FICHIER XML MOTIF [--near X,Y] [--clickable-only] [--exact]
      -> affiche "x y" (centre du nœud) ; code 0 trouvé, 1 introuvable, 2 erreur.
  uiauto.py list FICHIER [MOTIF]
      -> liste les nœuds (bounds, clickable, text, content-desc), pour débogage.
"""
import argparse
import re
import sys
import xml.etree.ElementTree as ET

BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def parse_bounds(raw):
    match = BOUNDS_RE.fullmatch((raw or "").strip())
    if not match:
        return None
    x1, y1, x2, y2 = (int(value) for value in match.groups())
    if x2 < x1 or y2 < y1:
        return None
    return x1, y1, x2, y2


def center(bounds):
    x1, y1, x2, y2 = bounds
    return (x1 + x2) // 2, (y1 + y2) // 2


def load_nodes(path):
    try:
        tree = ET.parse(path)
    except OSError as exc:
        raise ValueError(f"fichier illisible: {exc}") from exc
    except ET.ParseError as exc:
        raise ValueError(f"XML illisible: {exc}") from exc
    return list(tree.getroot().iter("node"))


def node_matches(node, regex, exact):
    for attr in ("text", "content-desc"):
        value = (node.get(attr) or "").strip()
        if not value:
            continue
        if regex.fullmatch(value) if exact else regex.search(value):
            return True
    return False


def parse_near(raw):
    if raw is None:
        return None
    parts = raw.split(",")
    if len(parts) != 2:
        raise ValueError("--near attend X,Y")
    return int(parts[0]), int(parts[1])


def cmd_center(args):
    nodes = load_nodes(args.file)
    regex = re.compile(args.pattern, re.IGNORECASE)
    near = parse_near(args.near)
    candidates = []
    for index, node in enumerate(nodes):
        if args.clickable_only and node.get("clickable") != "true":
            continue
        if not node_matches(node, regex, args.exact):
            continue
        bounds = parse_bounds(node.get("bounds"))
        if bounds is None:
            continue
        cx, cy = center(bounds)
        rank = (cx - near[0]) ** 2 + (cy - near[1]) ** 2 if near else index
        candidates.append((rank, index, cx, cy))
    if not candidates:
        print(f"uiauto: aucun nœud « {args.pattern} »", file=sys.stderr)
        return 1
    candidates.sort()
    _, _, cx, cy = candidates[0]
    print(f"{cx} {cy}")
    return 0


def cmd_list(args):
    nodes = load_nodes(args.file)
    pattern = re.compile(args.pattern, re.IGNORECASE) if args.pattern else None
    for node in nodes:
        text = (node.get("text") or "").replace("\n", " ")
        desc = (node.get("content-desc") or "").replace("\n", " ")
        if pattern and not (pattern.search(text) or pattern.search(desc)):
            continue
        bounds = node.get("bounds") or "?"
        print(
            f"{bounds} clickable={node.get('clickable', '?')} "
            f"text={text!r} desc={desc!r}"
        )
    return 0


def cmd_texts(args):
    nodes = load_nodes(args.file)
    seen = set()
    for node in nodes:
        bounds = node.get("bounds") or "?"
        for attr, prefix in (("text", ""), ("content-desc", "[desc] ")):
            value = (node.get(attr) or "").replace("\n", " ").strip()
            if not value:
                continue
            line = f"{bounds} {prefix}{value}"
            if line in seen:
                continue
            seen.add(line)
            print(line)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="uiauto.py",
        description="Localise des nœuds d'un dump uiautomator (XML).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    center_parser = sub.add_parser("center", help="affiche 'x y' du nœud le plus proche")
    center_parser.add_argument("file")
    center_parser.add_argument("pattern")
    center_parser.add_argument("--clickable-only", action="store_true")
    center_parser.add_argument("--near", metavar="X,Y")
    center_parser.add_argument("--exact", action="store_true")
    center_parser.set_defaults(func=cmd_center)

    list_parser = sub.add_parser("list", help="liste les nœuds correspondants")
    list_parser.add_argument("file")
    list_parser.add_argument("pattern", nargs="?")
    list_parser.set_defaults(func=cmd_list)

    texts_parser = sub.add_parser("texts", help="affiche les textes/descriptions visibles")
    texts_parser.add_argument("file")
    texts_parser.set_defaults(func=cmd_texts)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, re.error) as exc:
        print(f"uiauto: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
