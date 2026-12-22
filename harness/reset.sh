#!/usr/bin/env bash
# HARNESS ONLY - rebuild harness/app from the read-only official extraction, then re-apply the patches.
# Never writes to official/. Use after a `git clean` or when the copy drifts. Idempotent.
set -eu
cd "$(dirname "$0")/.." || exit 1

OFFICIAL_SRC=/home/user/Documents/perso/developpement/oconnect_linux/official/asar
WINE_APP="/home/user/.wine/drive_c/Program Files/O+Connect"

if [ ! -f official/asar/background.js ]; then
  mkdir -p official
  [ -d "$OFFICIAL_SRC" ] || { echo "official/asar introuvable (ni local ni $OFFICIAL_SRC)"; exit 1; }
  ln -sfn "$OFFICIAL_SRC" official/asar
fi

APP=harness/app
rm -rf "$APP"
mkdir -p "$APP/resources/app" "$APP/resources/assets" "$APP/app_process/cast_service" "$APP/cast-service/output"

cp -a official/asar/. "$APP/resources/app/"

# Windows N-API addon kept for trace only (harness-main.js intercepts the dlopen).
if [ -f "$WINE_APP/resources/app.asar.unpacked/index.node" ]; then
  cp -a "$WINE_APP/resources/app.asar.unpacked/index.node" "$APP/resources/app/index.node"
fi
if [ -d "$WINE_APP/resources/assets" ]; then
  cp -a "$WINE_APP/resources/assets/." "$APP/resources/assets/"
fi

# "main" points at background.js in the official package.json: load the harness loader instead.
node -e '
const fs = require("fs");
const p = "harness/app/resources/app/package.json";
const j = JSON.parse(fs.readFileSync(p, "utf8"));
j.main = "harness-main.js";
fs.writeFileSync(p, JSON.stringify(j, null, 2));
'

cp -a harness/harness-main.js "$APP/resources/app/harness-main.js"

# phoneCast.exe -> real cast-service (src/cast-service, python3 -m main <argv...>).
# Un seul propriétaire à la fois (flock sur $CAST_OWNER_LOCK) : le socket IPC et le port 7236
# appartiennent au processus qui tient le verrou ; un 2e lancement (UI) réutilise le socket
# existant et reste vivant pour l'UI, sans jamais prendre /tmp/oplus-cast-event.
cat > "$APP/app_process/cast_service/phoneCast.exe" <<'SHIM'
#!/usr/bin/env bash
# HARNESS ONLY - stand-in for the Windows Qt binary app_process/cast_service/phoneCast.exe.
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$DIR/../../../.." && pwd)
IPC="${CAST_IPC_SOCKET:-/tmp/oplus-cast-ipc}"
LOCK="${CAST_OWNER_LOCK:-$IPC.lock}"
LOG="${OC_CAST_LOG:-$ROOT/harness/logs/cast-service.log}"
mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
say() { printf '%s phoneCast.exe[%s] %s\n' "$(date -Is)" "$$" "$*" >> "$LOG"; }
exec 9>"$LOCK" || { say "verrou $LOCK non ouvrable"; exit 1; }
if ! flock -n 9; then
  say "propriétaire unique déjà actif ($LOCK) -> réutilisation de $IPC, keepalive (argv: $*)"
  for _ in $(seq 1 50); do [ -S "$IPC" ] && break; sleep 0.1; done
  if [ ! -S "$IPC" ]; then
    say "ERREUR: verrou $LOCK tenu mais socket $IPC absente"
    exit 3
  fi
  _oc_ppid=$PPID
  while kill -0 "$_oc_ppid" 2>/dev/null; do sleep 2; done
  exit 0
fi
say "verrou acquis ($LOCK) -> démarrage cast-service (argv: $*)"
cd "$ROOT/src/cast-service" || { say "src/cast-service introuvable"; exit 1; }
exec python3 -m main "$@" >> "$LOG" 2>&1
SHIM
chmod +x "$APP/app_process/cast_service/phoneCast.exe" harness/run.sh

node harness/patches/apply.js
node harness/patches/verify.js
echo "harness/app rebuilt"
