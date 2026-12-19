#!/usr/bin/env bash
# HARNESS ONLY - selftest isolé du nettoyage UI OPPO (compte/cloud) + item tray « Mettre à jour ».
#   bash harness/ui-cleanup-selftest.sh
#
# Vérifie : injection UI cleanup dans la fenêtre principale (logs UI cleanup / UI cleanup masqués),
# contrôle DOM via hook OC_TEST_UI_MS + OC_TEST_UI_FORCE_LOGIN (route #/home, entrées OPPO/IA/notes/maj
# masquées, éléments cœur présents, #/login redirigé), 0 UNCAUGHT/REJECTION, et le hook de mise à jour
# (OC_UPDATE_BIN + OC_TEST_UPDATE_MS -> UPDATE spawn <bin> install).
# Isolation : dossier temp par test (HARNESS_USER_DATA avec config.json minimal, sockets, logs),
# HARNESS_NO_DSP=1. Ne touche jamais une pile live, ne lance jamais run-lan.sh, ne tue que ses propres
# pids (jamais de pkill par motif).
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
ELECTRON="$ROOT/node_modules/.bin/electron"
APP="$ROOT/harness/app/resources/app"

[ -x "$ELECTRON" ] || { echo "electron absent: $ELECTRON (node_modules manquant)"; exit 1; }
[ -f "$APP/harness-main.js" ] || { echo "harness/app absent: lancer bash harness/reset.sh d'abord"; exit 1; }

TMP=$(mktemp -d "${TMPDIR:-/tmp}/oc-ui-cleanup-XXXXXX") || exit 1
CHECKS=0
FAILS=0
PIDS=""

cleanup() {
  local p i
  for p in $PIDS; do kill -TERM "$p" 2>/dev/null || true; done
  for i in $(seq 1 30); do
    local alive=0
    for p in $PIDS; do kill -0 "$p" 2>/dev/null && alive=1; done
    [ "$alive" = 0 ] && break
    sleep 0.1
  done
  for p in $PIDS; do kill -KILL "$p" 2>/dev/null || true; done
  rm -rf "$TMP"
}
trap cleanup EXIT

cp -p "$ROOT/harness/harness-main.js" "$APP/harness-main.js" || { echo "copie harness-main.js impossible"; exit 1; }

ok() { CHECKS=$((CHECKS + 1)); printf '  ok   %s\n' "$*"; }
fail() { CHECKS=$((CHECKS + 1)); FAILS=$((FAILS + 1)); printf '  FAIL %s\n' "$*"; }
check_log() { # check_log <fichier> <motif littéral> <libellé>
  if grep -qF -- "$2" "$1" 2>/dev/null; then ok "$3"; else fail "$3 (motif '$2' absent de $1)"; fi
}

iso_env() { # iso_env <dir> [VAR=VAL ...]
  local dir="$1"; shift
  env HARNESS_USER_DATA="$dir/userdata" HARNESS_LOG="$dir/internal.log" \
      HARNESS_NO_DSP=1 HARNESS_EXIT_MS=0 DISPLAY="${DISPLAY:-:0}" \
      DSP_IPC_SOCKET="$dir/dsp-ipc" DSP_EVENT_SOCKET="$dir/dsp-event" \
      CAST_IPC_SOCKET="$dir/cast-ipc" CAST_EVENT_SOCKET="$dir/cast-event" \
      RC_IPC_SOCKET="$dir/rc-ipc" RCUI_IPC_SOCKET="$dir/rcui-ipc" \
      RC_EVENT_SOCKET="$dir/rc-event" RCUI_EVENT_SOCKET="$dir/rcui-event" "$@"
}

run_iso() { # run_iso <dir> <timeout_s> [VAR=VAL ...] ; avant-plan, renvoie le code de sortie
  local dir="$1" tmo="$2"; shift 2
  mkdir -p "$dir"
  iso_env "$dir" "$@" timeout "$tmo" "$ELECTRON" --no-sandbox "$APP" >> "$dir/out.log" 2>&1
}

write_fixture() { # write_fixture <dir> : userData minimal (aucune donnée du profil réel)
  local dir="$1"
  mkdir -p "$dir/userdata" "$dir/downloads" "$dir/pics" "$dir/files"
  cat > "$dir/userdata/config.json" <<EOF
{
  "firstpath": true,
  "checkagreement": true,
  "firstToHome": true,
  "login_state": 0,
  "platform": "linux",
  "devicesList": [],
  "connectedDeviceHistoryList": [],
  "CurrentConnectedDevice": null,
  "downloadPath": "$dir/downloads",
  "downloadPicPath": "$dir/pics",
  "path": "$dir/files",
  "castScreenSettings": {},
  "deviceId": "dsp-service"
}
EOF
}

echo "== 1. nettoyage UI OPPO (compte / IA / notes / maj / feedback) + route #/login =="
D="$TMP/t1"
write_fixture "$D"
run_iso "$D" 35 HARNESS_EXIT_MS=14000 OC_TEST_UI_MS=1500 OC_TEST_UI_FORCE_LOGIN=1
RC=$?
[ "$RC" = 0 ] && ok "sortie code 0 (rc=$RC)" || fail "sortie code 0 attendue, rc=$RC"
LOG="$D/internal.log"
check_log "$LOG" "UI cleanup installé" "injection UI cleanup journalisée"
if grep -qE 'UI cleanup masqués=[0-9]+ compte=[0-9]+ ia=[0-9]+ notes=[0-9]+ maj=[0-9]+ feedback=[0-9]+ route_login=[0-9]+' "$LOG" 2>/dev/null; then
  ok "compteurs UI cleanup masqués avec détail des catégories"
else
  fail "ligne 'UI cleanup masqués=<n> compte=… ia=… notes=… maj=… feedback=… route_login=…' absente de $LOG"
fi
check_log "$LOG" '"route":"#/home"' "route finale #/home"
check_log "$LOG" '"forbidden_visible":[]' "aucun texte interdit visible (Se connecter / Compte actuel / Remarques / Mettre à jour / placeholder IA)"
check_log "$LOG" '"step1_hidden":true' "#step1 masqué"
check_log "$LOG" '"aiSearchInput_hidden":true' ".aiSearchInput masqué"
check_log "$LOG" '"xiaobu_hidden":true' ".xiaobuIcon masqué"
check_log "$LOG" '"core_sidebar":true' "sidebar présente"
check_log "$LOG" '"core_devices":true' "zone Appareils/Connexion présente"
check_log "$LOG" '"core_connect":true' "bouton Connecter présent"
check_log "$LOG" '"login_forced":true' "navigation #/login forcée par le hook"
check_log "$LOG" '"login_redirect":"#/home"' "#/login redirigé vers #/home"
check_log "$LOG" '"login_view_hidden":true' "vue login masquée"
check_log "$LOG" '"pass":true' "contrôle DOM UI SELFTEST pass"
check_log "$LOG" "UI SELFTEST OK" "UI SELFTEST OK"
if grep -qF "UI SELFTEST FAIL" "$LOG" 2>/dev/null; then fail "UI SELFTEST FAIL présent"; else ok "aucun UI SELFTEST FAIL"; fi
if grep -qE '^(UNCAUGHT|REJECTION) ' "$LOG" 2>/dev/null; then
  fail "UNCAUGHT/REJECTION détecté: $(grep -E '^(UNCAUGHT|REJECTION) ' "$LOG" | head -2 | tr '\n' ' ')"
else
  ok "0 UNCAUGHT / REJECTION"
fi

echo "== 2. item tray « Mettre à jour » : OC_UPDATE_BIN + OC_TEST_UPDATE_MS =="
D="$TMP/t2"
write_fixture "$D"
STUB="$TMP/upd/oconnect-update"
MARK="$TMP/upd/called.txt"
mkdir -p "$TMP/upd"
cat > "$STUB" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$MARK"
EOF
chmod +x "$STUB"
run_iso "$D" 30 HARNESS_EXIT_MS=9000 OC_UPDATE_BIN="$STUB" OC_TEST_UPDATE_MS=1500
RC=$?
[ "$RC" = 0 ] && ok "sortie code 0 (rc=$RC)" || fail "sortie code 0 attendue, rc=$RC"
LOG2="$D/internal.log"
check_log "$LOG2" "TRAY créé" "tray créé"
check_log "$LOG2" "UPDATE spawn $STUB install" "log UPDATE spawn <bin> install"
if [ -f "$MARK" ] && [ "$(tr -d '\r' < "$MARK")" = "install" ]; then
  ok "stub updater appelé avec argv=install"
else
  fail "stub updater attendu avec argv=install (marqueur $MARK: $(cat "$MARK" 2>/dev/null || echo absent))"
fi

if [ "$FAILS" = 0 ]; then
  echo "SELF-CHECK UI CLEANUP OK ($CHECKS vérifications)"
  exit 0
fi
echo "SELF-CHECK UI CLEANUP ECHEC ($FAILS échec(s) / $CHECKS vérifications)"
exit 1
