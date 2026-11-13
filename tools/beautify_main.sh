#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ASAR="$ROOT/official/asar"
OUT="$ROOT/official/main"
INDENT="${INDENT:-2}"
WRAP="${WRAP:-0}"
BEAUTIFY="npx --yes js-beautify"

mkdir -p "$OUT"

beautify() {
  local src="$1" dst="$2"
  $BEAUTIFY -f "$src" -o "$dst" -s "$INDENT" -w "$WRAP" -n -q
}

echo "[1/4] background.js -> official/main/beautified.js"
beautify "$ASAR/background.js" "$OUT/beautified.js"

echo "[2/4] 0.background.js -> official/main/chunk-0.beautified.js"
beautify "$ASAR/0.background.js" "$OUT/chunk-0.beautified.js"

echo "[3/4] decoupage webpack -> official/main/modules/"
python3 "$ROOT/tools/split_webpack.py" "$ASAR/background.js" "$OUT"

if [ "${1:-}" = "--with-modules" ]; then
  echo "[4/4] js-beautify des modules (parallele)"
  find "$OUT/modules" -name '*.js' -print0 |
    xargs -0 -P "$(nproc)" -I{} $BEAUTIFY -f {} -o {} -s "$INDENT" -w "$WRAP" -n -q
else
  echo "[4/4] modules laisses minifies (relancer avec --with-modules pour les embellir)"
fi

echo "termine:"
ls -la "$OUT"
