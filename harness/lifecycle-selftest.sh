#!/usr/bin/env bash
# HARNESS ONLY - selftest isolé du cycle de vie de l'app PC Linux (harnais 16.0.33).
#   bash harness/lifecycle-selftest.sh
#
# Vérifie : fermer la fenêtre = arrière-plan (hide + icône tray), Quitter = nettoyage
# officiel + marqueur OC_QUIT_MARKER, OC_TRAY=0, second-instance réaffiche la fenêtre cachée,
# cadre natif de la fenêtre principale (boutons réduire/agrandir/fermer).
# Prérequis : harness/app construit (bash harness/reset.sh), DISPLAY accessible (défaut :0),
# wmctrl et xprop disponibles.
# Isolation : un dossier temp par test (HARNESS_USER_DATA, sockets, logs, marqueur), aucun
# service lancé (HARNESS_NO_DSP=1). Ne touche jamais une pile live, ne lance jamais run-lan.sh
# et ne tue que les pids Electron qu'il a lui-même lancés (jamais de pkill par motif).
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
ELECTRON="$ROOT/node_modules/.bin/electron"
APP="$ROOT/harness/app/resources/app"

[ -x "$ELECTRON" ] || { echo "electron absent: $ELECTRON (node_modules manquant)"; exit 1; }
[ -f "$APP/harness-main.js" ] || { echo "harness/app absent: lancer bash harness/reset.sh d'abord"; exit 1; }
command -v wmctrl >/dev/null || { echo "wmctrl requis"; exit 1; }
command -v xprop >/dev/null || { echo "xprop requis"; exit 1; }

TMP=$(mktemp -d "${TMPDIR:-/tmp}/oc-lifecycle-XXXXXX") || exit 1
CHECKS=0
FAILS=0
PIDS=""
STARTED_PID=""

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
check_log_re() { # check_log_re <fichier> <regex> <libellé>
  if grep -qE -- "$2" "$1" 2>/dev/null; then ok "$3"; else fail "$3 (motif /$2/ absent de $1)"; fi
}
check_marker() { # check_marker <dir>
  if [ -f "$1/ui-quit" ] && grep -qE '^quit pid=[0-9]+ code=0 ' "$1/ui-quit"; then
    ok "marqueur ui-quit écrit (code=0)"
  else
    fail "marqueur ui-quit attendu dans $1/ui-quit (absent ou invalide)"
  fi
}

iso_env() { # iso_env <dir> [VAR=VAL ...] ; préfixe env isolé commun (sans lancement)
  local dir="$1"; shift
  env HARNESS_USER_DATA="$dir/userdata" HARNESS_LOG="$dir/internal.log" \
      HARNESS_NO_DSP=1 HARNESS_EXIT_MS=0 DISPLAY="${DISPLAY:-:0}" \
      DSP_IPC_SOCKET="$dir/dsp-ipc" DSP_EVENT_SOCKET="$dir/dsp-event" \
      CAST_IPC_SOCKET="$dir/cast-ipc" CAST_EVENT_SOCKET="$dir/cast-event" \
      RC_IPC_SOCKET="$dir/rc-ipc" RCUI_IPC_SOCKET="$dir/rcui-ipc" \
      RC_EVENT_SOCKET="$dir/rc-event" RCUI_EVENT_SOCKET="$dir/rcui-event" \
      OC_QUIT_MARKER="$dir/ui-quit" "$@"
}

run_iso() { # run_iso <dir> <timeout_s> [VAR=VAL ...] ; avant-plan, renvoie le code de sortie
  local dir="$1" tmo="$2"; shift 2
  mkdir -p "$dir"
  iso_env "$dir" "$@" timeout "$tmo" "$ELECTRON" --no-sandbox "$APP" >> "$dir/out.log" 2>&1
}

start_iso() { # start_iso <dir> [VAR=VAL ...] ; arrière-plan, renseigne STARTED_PID
  local dir="$1"; shift
  mkdir -p "$dir"
  iso_env "$dir" "$@" "$ELECTRON" --no-sandbox "$APP" >> "$dir/out.log" 2>&1 < /dev/null &
  STARTED_PID=$!
  PIDS="$PIDS $STARTED_PID"
}

echo "== 1. fermer -> arrière-plan (tray), puis Quitter -> marqueur =="
D="$TMP/t1"
run_iso "$D" 25 OC_TEST_CLOSE_MS=3000 OC_TEST_QUIT_MS=6500
RC=$?
[ "$RC" = 0 ] && ok "sortie code 0 (rc=$RC)" || fail "sortie code 0 attendue, rc=$RC"
check_log "$D/internal.log" "TRAY créé" "tray créé"
check_log "$D/internal.log" "TEST close fenêtre" "hook de fermeture déclenché"
check_log_re "$D/internal.log" 'WINDOW hidden win#[0-9]+' "fermer la fenêtre la cache (arrière-plan)"
check_log "$D/internal.log" "QUIT demandé (test)" "Quitter demandé"
check_log "$D/internal.log" "QUIT marker écrit" "marqueur écrit (log)"
check_log "$D/internal.log" "PROCESS exit code=0" "processus sorti code 0"
check_marker "$D"

echo "== 2. Quitter sans fermer la fenêtre =="
D="$TMP/t2"
run_iso "$D" 25 OC_TEST_QUIT_MS=3500
RC=$?
[ "$RC" = 0 ] && ok "sortie code 0 (rc=$RC)" || fail "sortie code 0 attendue, rc=$RC"
check_log "$D/internal.log" "TRAY créé" "tray créé"
check_log "$D/internal.log" "QUIT demandé (test)" "Quitter demandé"
check_marker "$D"

echo "== 3. OC_TRAY=0 (sans icône tray) : Quitter fonctionne quand même =="
D="$TMP/t3"
run_iso "$D" 25 OC_TRAY=0 OC_TEST_QUIT_MS=3500
RC=$?
[ "$RC" = 0 ] && ok "sortie code 0 (rc=$RC)" || fail "sortie code 0 attendue, rc=$RC"
check_log "$D/internal.log" "TRAY désactivé (OC_TRAY=0)" "tray désactivé"
check_marker "$D"

echo "== 4. second-instance réaffiche la fenêtre cachée =="
D="$TMP/t4"
start_iso "$D" OC_TEST_CLOSE_MS=3000
PID=$STARTED_PID
hidden=0
for i in $(seq 1 60); do
  grep -qE 'WINDOW hidden win#[0-9]+' "$D/internal.log" 2>/dev/null && { hidden=1; break; }
  sleep 0.25
done
[ "$hidden" = 1 ] && ok "fenêtre cachée après fermeture" || fail "fenêtre cachée attendue (WINDOW hidden) dans $D/internal.log"
if kill -0 "$PID" 2>/dev/null; then ok "primaire vivant en arrière-plan"; else fail "primaire vivant attendu (pid $PID)"; fi
shows_before=$(grep -cE 'WINDOW show win#[0-9]+' "$D/internal.log" 2>/dev/null || true)
run_iso "$D" 25 OC_TEST_CLOSE_MS=3000 HARNESS_EXIT_MS=8000
RC2=$?
[ "$RC2" = 0 ] && ok "2e instance sortie code 0 (rc=$RC2)" || fail "2e instance code 0 attendue, rc=$RC2"
shown=0
for i in $(seq 1 20); do
  shows_now=$(grep -cE 'WINDOW show win#[0-9]+' "$D/internal.log" 2>/dev/null || true)
  [ "${shows_now:-0}" -gt "$shows_before" ] && { shown=1; break; }
  sleep 0.25
done
[ "$shown" = 1 ] && ok "second-instance réaffiche la fenêtre (WINDOW show win#)" || fail "WINDOW show win# attendu dans le log du primaire après second-instance"
if kill -0 "$PID" 2>/dev/null; then ok "primaire toujours vivant après second-instance"; else fail "primaire vivant attendu après second-instance"; fi
kill -TERM "$PID" 2>/dev/null || true
for i in $(seq 1 50); do kill -0 "$PID" 2>/dev/null || break; sleep 0.1; done
if kill -0 "$PID" 2>/dev/null; then
  fail "primaire non arrêté par SIGTERM (pid $PID)"
  kill -KILL "$PID" 2>/dev/null || true
else
  ok "primaire arrêté par SIGTERM (pid exact)"
fi

echo "== 5. cadre natif de la fenêtre principale (réduire / agrandir / fermer) =="
D="$TMP/t5"
DISPLAY="${DISPLAY:-:0}" wmctrl -l > "$TMP/t5-before.txt" 2>/dev/null || true
start_iso "$D" HARNESS_EXIT_MS=6000
PID5=$STARTED_PID
loaded=0
for i in $(seq 1 80); do
  grep -qE 'WINDOW did-finish-load win#[0-9]+' "$D/internal.log" 2>/dev/null && { loaded=1; break; }
  sleep 0.25
done
[ "$loaded" = 1 ] && ok "fenêtre principale chargée" || fail "fenêtre principale chargée attendue dans $D/internal.log"
check_log "$D/internal.log" "WINDOW frame natif forcé (main)" "cadre natif forcé sur la fenêtre principale"
wid=""
for i in $(seq 1 20); do
  wid=$(DISPLAY="${DISPLAY:-:0}" wmctrl -l 2>/dev/null | comm -13 <(sort "$TMP/t5-before.txt") - | awk '/O\+ Connect$/ {print $1}' | head -1)
  [ -n "$wid" ] && break
  sleep 0.25
done
if [ -n "$wid" ]; then
  hints=$(DISPLAY="${DISPLAY:-:0}" xprop -id "$wid" _MOTIF_WM_HINTS 2>/dev/null || true)
  case "$hints" in
    *"= 0x2, 0x0, 0x1"*) ok "décorations natives demandées (boutons réduire/agrandir/fermer)" ;;
    *) fail "_MOTIF_WM_HINTS attendu avec décorations=1, obtenu: $hints" ;;
  esac
else
  fail "fenêtre X de la fenêtre principale introuvable (wmctrl)"
fi
wait "$PID5" 2>/dev/null
RC5=$?
[ "$RC5" = 0 ] && ok "sortie code 0 (rc=$RC5)" || fail "sortie code 0 attendue, rc=$RC5"

if [ "$FAILS" = 0 ]; then
  echo "SELF-CHECK LIFECYCLE OK ($CHECKS vérifications)"
  exit 0
fi
echo "SELF-CHECK LIFECYCLE ECHEC ($FAILS échec(s) / $CHECKS vérifications)"
exit 1
