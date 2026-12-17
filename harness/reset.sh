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
mkdir -p "$APP/resources/app" "$APP/resources/assets" "$APP/app_process/cast_service"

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
cat > "$APP/app_process/cast_service/phoneCast.exe" <<'SHIM'
#!/usr/bin/env bash
# HARNESS ONLY - stand-in for the Windows Qt binary app_process/cast_service/phoneCast.exe.
# Un cast-service permanent répond déjà sur la socket IPC (docs/CAST-E2E.md §6) :
# rester vivant pour l'UI au lieu de lancer une 2e instance qui échouerait.
IPC="${CAST_IPC_SOCKET:-/tmp/oplus-cast-ipc}"
if [ -S "$IPC" ] && python3 -c 'import socket,sys
s=socket.socket(socket.AF_UNIX); s.settimeout(0.2)
try: s.connect(sys.argv[1])
except OSError: sys.exit(1)
finally: s.close()' "$IPC" 2>/dev/null; then
  exec sleep 2147483647
fi
cd "$(dirname "$0")/../../../../src/cast-service" || exit 1
exec python3 -m main "$@"
SHIM
chmod +x "$APP/app_process/cast_service/phoneCast.exe" harness/run.sh

node harness/patches/apply.js
node harness/patches/verify.js
echo "harness/app rebuilt"
