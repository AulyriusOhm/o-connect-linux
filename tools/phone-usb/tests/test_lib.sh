#!/usr/bin/env bash
# Test de la lib (lib.sh / lib/adb.sh) avec le faux adb : phone_top_activity,
# phone_dump_texts, phone_tap_text, phone_screen_capture.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

export ADB="$HERE/fake_adb.sh"
export PHONE_SERIAL=TEST
export PHONE_UI_DUMP="$TMP/ui.xml"
export FAKE_ADB_LOG="$TMP/adb.log"
export FAKE_ADB_TAPS="$TMP/taps.log"
export FAKE_ADB_STATE="$TMP/state"
export FAKE_ADB_FIXTURES="$HERE/fixtures"

# shellcheck source=../lib.sh
. "$ROOT/lib.sh"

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
  if printf '%s\n' "$1" | grep -qF -- "$2"; then ok "$3"; else ko "$3 ('$2' absent)"; fi
}

echo "== lib : phone_top_activity / phone_dump_texts =="
echo devices >"$FAKE_ADB_STATE"
: >"$FAKE_ADB_TAPS"
act=$(phone_top_activity)
check_contains "$act" "DeviceCardHomeActivity" "phone_top_activity = DeviceCardHomeActivity"

texts=$(phone_dump_texts "$TMP/dump.xml")
check_rc "$?" 0 "phone_dump_texts rc"
check_contains "$texts" "DeepPurple" "texte DeepPurple listé"
check_contains "$texts" "Ajouter un appareil" "texte Ajouter un appareil listé"
check_contains "$texts" "[desc]" "content-desc listé"
if [ -s "$TMP/dump.xml" ]; then ok "dump XML écrit"; else ko "dump XML absent"; fi

echo "== lib : phone_tap_text (uiautomator puis repli coordonnées) =="
echo devices >"$FAKE_ADB_STATE"
: >"$FAKE_ADB_TAPS"
if phone_tap_text "DeepPurple" --near 980,795 --fallback 980,795; then
  ok "phone_tap_text DeepPurple rc=0"
else
  ko "phone_tap_text DeepPurple rc!=0"
fi
check_eq "$PHONE_TAP_X $PHONE_TAP_Y" "980 795" "coordonnées uiautomator"
check_eq "$PHONE_TAP_SRC" "uiautomator" "source uiautomator"
check_contains "$(cat "$FAKE_ADB_TAPS")" "input tap 980 795" "tap 980 795 émis"
check_contains "$(phone_top_activity)" "UnifyPanelActivity" "état passé sur détail"

echo devices >"$FAKE_ADB_STATE"
: >"$FAKE_ADB_TAPS"
if phone_tap_text "IntrouvableXYZ" --near 980,795 --fallback 123,456; then
  ok "phone_tap_text repli rc=0"
else
  ko "phone_tap_text repli rc!=0"
fi
check_eq "$PHONE_TAP_X $PHONE_TAP_Y" "123 456" "coordonnées de repli"
check_eq "$PHONE_TAP_SRC" "coordonnées" "source coordonnées"
check_contains "$(cat "$FAKE_ADB_TAPS")" "input tap 123 456" "tap de repli émis"

if phone_tap_text "IntrouvableXYZ" --near 980,795; then
  ko "phone_tap_text sans repli devrait échouer"
else
  ok "phone_tap_text introuvable rc=1"
fi

echo "== lib : phone_screen_capture =="
echo detail >"$FAKE_ADB_STATE"
if phone_screen_capture "$TMP/shot.png"; then
  ok "phone_screen_capture rc=0"
else
  ko "phone_screen_capture rc!=0"
fi
check_contains "$(cat "$TMP/shot.png" 2>/dev/null)" "fake-screencap" "contenu PNG factice écrit"

if FAKE_SCREENCAP_FAIL=1 phone_screen_capture "$TMP/shot2.png"; then
  ko "phone_screen_capture échec devrait renvoyer !=0"
else
  ok "phone_screen_capture échec rc=1"
fi
if [ ! -e "$TMP/shot2.png" ]; then ok "fichier vide supprimé"; else ko "fichier vide laissé"; fi

printf '\nlib phone-usb: %d ok, %d échec(s)\n' "$PASS" "$FAIL"
[ "$FAIL" = 0 ]
