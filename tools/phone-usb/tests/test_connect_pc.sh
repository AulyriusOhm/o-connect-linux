#!/usr/bin/env bash
# Test de connect_pc.sh sans téléphone ni adb réel : faux adb (tests/fake_adb.sh)
# qui enregistre les commandes et sert les fixtures uiautomator selon une machine à états.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
FAKE="$HERE/fake_adb.sh"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

LOG="$TMP/adb.log"
TAPS="$TMP/taps.log"
STATE="$TMP/state"
UI="$TMP/ui.xml"
OUT="$TMP/out"
SHOTS="$TMP/shots"

PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
ko() { FAIL=$((FAIL + 1)); printf '  FAIL %s\n' "$1"; }
check_rc() {
  if [ "$1" = "$2" ]; then ok "$3 (rc=$1)"; else ko "$3 (rc=$1 attendu $2)"; fi
}
check_eq() {
  if [ "$1" = "$2" ]; then ok "$3"; else ko "$3 ('$1' != '$2')"; fi
}
check_contains() {
  if grep -qF -- "$2" "$1" 2>/dev/null; then ok "$3"; else ko "$3 ('$2' absent de $(basename "$1"))"; fi
}
check_not_contains() {
  if grep -qF -- "$2" "$1" 2>/dev/null; then ko "$3 ('$2' présent dans $(basename "$1"))"; else ok "$3"; fi
}

reset_case() {
  echo "${1:-devices}" >"$STATE"
  : >"$LOG"
  : >"$TAPS"
  rm -f "$UI" "$OUT"
  rm -rf "$SHOTS"
}

run_connect() {
  env ADB="$FAKE" PHONE_SERIAL=TEST PHONE_UI_DUMP="$UI" PHONE_SHOT_DIR="$SHOTS" \
    PHONE_POST_WAIT=0 PHONE_DEVICE_TEXT=DeepPurple \
    FAKE_ADB_LOG="$LOG" FAKE_ADB_TAPS="$TAPS" FAKE_ADB_STATE="$STATE" \
    FAKE_ADB_FIXTURES="$HERE/fixtures" \
    "$@" >"$OUT" 2>&1
  RC=$?
}

TAPS_EXPECTED=$'input tap 980 795\ninput tap 1046 1992'

echo "== cas 1 : séquence complète (UI + wake + observation) =="
reset_case devices
run_connect "$ROOT/connect_pc.sh" --launch-wait 0 --detail-wait 3
check_rc "$RC" 0 "séquence complète"
check_contains "$LOG" "shell am start -n com.heytap.mydevices/com.oplus.mydevices.deviceui.devicecard.DeviceCardHomeActivity" "lancement DeviceCardHomeActivity"
check_contains "$LOG" "shell input keyevent KEYCODE_WAKEUP" "réveil"
check_contains "$LOG" "shell wm dismiss-keyguard" "dismiss-keyguard"
check_eq "$(cat "$TAPS")" "$TAPS_EXPECTED" "taps carte puis Connecter"
check_contains "$OUT" "activité :" "activité post-clic affichée"
check_contains "$OUT" "UnifyPanelActivity" "activité UnifyPanelActivity"
check_contains "$OUT" "textes affichés" "textes post-clic affichés"
check_contains "$OUT" "Non connecté" "texte de l'écran affiché"
check_contains "$OUT" "capture :" "capture annoncée"
if ls "$SHOTS"/connect_*.png >/dev/null 2>&1; then ok "fichier capture créé"; else ko "fichier capture absent"; fi

echo "== cas 2 : --coords sans uiautomator pour les taps =="
reset_case devices
run_connect "$ROOT/connect_pc.sh" --coords --no-wake --launch-wait 0 --detail-wait 3
check_rc "$RC" 0 "mode --coords"
check_contains "$OUT" "tap carte « DeepPurple » (coordonnées) -> (980,795)" "carte tapée aux coordonnées"
check_contains "$OUT" "tap « Connecter » (coordonnées) -> (1046,1992)" "Connecter tapé aux coordonnées"
check_not_contains "$OUT" "(uiautomator)" "aucun tap localisé par uiautomator"
check_not_contains "$LOG" "KEYCODE_WAKEUP" "--no-wake respecté"
check_eq "$(cat "$TAPS")" "$TAPS_EXPECTED" "taps aux coordonnées"

echo "== cas 3 : --detail =="
reset_case detail
run_connect "$ROOT/connect_pc.sh" --detail --no-wake --detail-wait 3
check_rc "$RC" 0 "mode --detail"
check_not_contains "$LOG" "am start" "pas de relance de MyDevices"
check_eq "$(cat "$TAPS")" "input tap 1046 1992" "tap Connecter seul"

echo "== cas 4 : --reset =="
reset_case devices
run_connect "$ROOT/connect_pc.sh" --reset --coords --no-wake --launch-wait 0 --detail-wait 3
check_rc "$RC" 0 "mode --reset"
check_contains "$LOG" "shell am force-stop com.heytap.mydevices" "force-stop mydevices"
check_contains "$LOG" "shell am force-stop com.oplus.linker" "force-stop linker"
check_not_contains "$LOG" "force-stop com.oplus.cast" "ne tue pas com.oplus.cast"

echo "== cas 5 : feuille Instructions (découverte expirée) =="
reset_case devices
run_connect env FAKE_DETAIL_MODE=instructions "$ROOT/connect_pc.sh" --no-wake --launch-wait 0 --detail-wait 3
check_rc "$RC" 3 "code 3 Instructions"
check_eq "$(cat "$TAPS")" "input tap 980 795" "pas de tap Connecter"
check_contains "$OUT" "Instructions" "message explicite"

echo "== cas 6 : repli coordonnées si uiautomator échoue =="
reset_case devices
run_connect env FAKE_UI_FAIL=1 "$ROOT/connect_pc.sh" --no-wake --launch-wait 0 --detail-wait 3
check_rc "$RC" 0 "repli coordonnées"
check_eq "$(cat "$TAPS")" "$TAPS_EXPECTED" "taps de repli"
check_contains "$OUT" "repli coordonnées" "avertissement repli"

echo "== cas 7 : lancement déjà sur la page détail -> carte sautée =="
reset_case detail
run_connect "$ROOT/connect_pc.sh" --no-wake --launch-wait 0 --detail-wait 3
check_rc "$RC" 0 "lancement sur detail"
check_eq "$(cat "$TAPS")" "input tap 1046 1992" "carte sautée, Connecter seul"
check_contains "$OUT" "carte sautée" "message carte sautée"

echo "== cas 8 : capture en échec -> rc reste 0 (tap effectué) =="
reset_case detail
run_connect env FAKE_SCREENCAP_FAIL=1 "$ROOT/connect_pc.sh" --detail --no-wake --detail-wait 3
check_rc "$RC" 0 "capture en échec non bloquante"
check_contains "$OUT" "capture impossible" "avertissement capture"

echo "== cas 9 : --capture et --no-capture =="
reset_case detail
run_connect "$ROOT/connect_pc.sh" --detail --no-wake --detail-wait 3 --capture "$TMP/custom.png"
check_rc "$RC" 0 "--capture"
if [ -s "$TMP/custom.png" ]; then ok "capture custom créée"; else ko "capture custom absente"; fi
reset_case detail
run_connect "$ROOT/connect_pc.sh" --detail --no-wake --detail-wait 3 --no-capture
check_rc "$RC" 0 "--no-capture"
check_not_contains "$OUT" "capture :" "aucune capture demandée"

echo "== cas 10 : aide et option inconnue (sans adb) =="
env ADB=/nonexistent/adb "$ROOT/connect_pc.sh" --help >"$OUT" 2>&1
check_rc "$?" 0 "--help"
env ADB=/nonexistent/adb "$ROOT/connect_pc.sh" --bogus >"$OUT" 2>&1
check_rc "$?" 1 "option inconnue"

printf '\nconnect_pc: %d ok, %d échec(s)\n' "$PASS" "$FAIL"
[ "$FAIL" = 0 ]
