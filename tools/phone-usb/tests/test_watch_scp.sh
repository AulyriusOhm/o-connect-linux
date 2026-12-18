#!/usr/bin/env bash
# Test de watch_scp.sh : log dsp synthétique + faux adb pour le logcat téléphone.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
FAKE="$HERE/fake_adb.sh"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

DSP="$TMP/dsp.log"
PHONE_LOG="$TMP/logcat.txt"
PHONE_NEW="$TMP/logcat_new.txt"
OUT="$TMP/out"

cat >"$DSP" <<'EOF'
2026-12-18 10:15:19,874 INFO dsp [scp] SCP-CONNECTED ('192.168.42.16', 51400)
2026-12-18 10:15:19,948 INFO dsp [scp] SCP SYNC keyType=2 -> réponse (écho keyType, deviceType=6, DeepPurple)
2026-12-18 10:15:20,001 INFO dsp [scp] SCP OOBKEY_FINISHED nonce=deadbeef
2026-12-18 10:15:20,050 INFO dsp [scp] SCP SYNC_SECURE de 'AA0000000002' ksc=b"..." -> réponse (id 9F0928687F48)
2026-12-18 10:15:20,100 INFO dsp [epi] [192.168.42.16:46888] EPI-CONNECTED
2026-12-18 10:15:20,200 INFO dsp [epi] [192.168.42.16:46888] TL HEARTBEAT 16005 heart_data_query t=1 n=1
2026-12-18 10:15:20,300 INFO dsp [sdp] SDP ANNOUNCE envoyé à 192.168.42.16:10150
2026-12-18 10:15:20,400 INFO dsp [epi] [192.168.42.16:46888] SESSION-CONNECTEE device=AA0000000002 name='OnePlus' ip=192.168.42.16
2026-12-18 10:15:20,401 INFO dsp connect_callback onConnected device=AA0000000002 addr=192.168.42.16
2026-12-18 10:15:21,000 INFO dsp [scp] SCP DISCONNECT seq=1 code=None raison=None
EOF

cat >"$PHONE_LOG" <<'EOF'
12-18 10:15:19.900  1264  2741 I PTC.CONN.ScpAddressing: scp, register payload receiver for *(8)5.16
12-18 10:15:19.950  1264  2741 I PTC.CONN.LanNetworking-fusiontrack: keyType: 2
12-18 10:15:19.960  1264  2741 I PTC.SCP.Client: RealScpClient handshake start
12-18 10:15:19.970  1264  2741 W PTC.SCP.OobKey: ScpOobKey build errorNum=255
12-18 10:15:20.000  1264  2741 I PTC.SCP.Client: key type not match， change to ukey2
12-18 10:15:20.020  9999  9999 I PTC.DISC.BleDiscover: bruit découverte à ignorer
12-18 10:15:20.100  1264  2741 E PTC.SCP.Client: ScpException 2509 key type not match
EOF

cat >"$PHONE_NEW" <<'EOF'
12-18 10:16:00.000  1264  2741 I PTC.SCP.Client: SCP SYNC_SECURE auth ok
EOF

PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
ko() { FAIL=$((FAIL + 1)); printf '  FAIL %s\n' "$1"; }
check_rc() {
  if [ "$1" = "$2" ]; then ok "$3 (rc=$1)"; else ko "$3 (rc=$1 attendu $2)"; fi
}
check_contains() {
  if printf '%s\n' "$1" | grep -qF -- "$2"; then ok "$3"; else ko "$3 ('$2' absent)"; fi
}
check_not_contains() {
  if printf '%s\n' "$1" | grep -qF -- "$2"; then ko "$3 ('$2' présent)"; else ok "$3"; fi
}
check_count() {
  if [ "$1" = "$2" ]; then ok "$3 ($1 lignes)"; else ko "$3 ($1 lignes, attendu $2)"; fi
}

echo "== watch_scp : instantané dsp seul (--once --no-phone) =="
out=$(env ADB=/nonexistent/adb "$ROOT/watch_scp.sh" --once --no-phone --no-color --log "$DSP" -n 40)
rc=$?
check_rc "$rc" 0 "once dsp rc"
check_contains "$out" "[dsp] " "préfixe [dsp]"
check_contains "$out" "SCP-CONNECTED" "SCP-CONNECTED"
check_contains "$out" "SCP SYNC keyType=2" "SCP SYNC keyType=2"
check_contains "$out" "OOBKEY_FINISHED" "OOBKEY_FINISHED"
check_contains "$out" "SYNC_SECURE" "SYNC_SECURE"
check_contains "$out" "SESSION-CONNECTEE" "SESSION-CONNECTEE"
check_contains "$out" "connect_callback onConnected" "connect_callback onConnected"
check_not_contains "$out" "TL HEARTBEAT" "TL HEARTBEAT exclu"
check_not_contains "$out" "SDP ANNOUNCE" "SDP ANNOUNCE exclu"

echo "== watch_scp : --once -n limite + --sdp =="
out=$(env ADB=/nonexistent/adb "$ROOT/watch_scp.sh" --once --no-phone --no-color --log "$DSP" -n 3)
check_count "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" 3 "3 dernières lignes dsp"
check_contains "$out" "SCP DISCONNECT" "dernière = DISCONNECT"
out=$(env ADB=/nonexistent/adb "$ROOT/watch_scp.sh" --once --no-phone --no-color --sdp --log "$DSP" -n 40)
check_contains "$out" "SDP ANNOUNCE" "--sdp inclut SDP"

echo "== watch_scp : suivi avec durée + nouvelle ligne =="
: >"$OUT"
(sleep 0.4; echo "2026-12-18 10:16:00,000 INFO dsp [scp] SCP-CONNECTED ('192.168.42.16', 5555)" >>"$DSP") &
env ADB=/nonexistent/adb "$ROOT/watch_scp.sh" --no-phone --no-color --log "$DSP" --duration 1 -n 0 >"$OUT" 2>/dev/null
rc=$?
wait
check_rc "$rc" 0 "suivi durée 1s rc"
out=$(cat "$OUT")
check_contains "$out" "192.168.42.16', 5555" "nouvelle ligne dsp captée en suivi"

echo "== watch_scp : logcat téléphone (faux adb) =="
out=$(env ADB="$FAKE" PHONE_SERIAL=TEST FAKE_LOGCAT="$PHONE_LOG" FAKE_LOGCAT_NEW="$PHONE_NEW" \
  "$ROOT/watch_scp.sh" --once --no-color --log "$DSP" --serial TEST -n 40)
rc=$?
check_rc "$rc" 0 "once dsp+tél rc"
check_contains "$out" "[tel] " "préfixe [tel]"
check_contains "$out" "PTC.CONN.ScpAddressing" "tag PTC.CONN capté"
check_contains "$out" "keyType: 2" "keyType téléphone capté"
check_contains "$out" "ScpOobKey" "OOBKEY téléphone capté"
check_contains "$out" "key type not match" "bascule ukey2 téléphone captée"
check_contains "$out" "2509" "code 2509 capté"
check_not_contains "$out" "BleDiscover" "bruit non pertinent exclu"

echo "== watch_scp : suivi mixte dsp+tél avec durée =="
: >"$OUT"
env ADB="$FAKE" PHONE_SERIAL=TEST FAKE_LOGCAT="$PHONE_LOG" FAKE_LOGCAT_NEW="$PHONE_NEW" \
  "$ROOT/watch_scp.sh" --no-color --log "$DSP" --serial TEST -n 0 --duration 1 >"$OUT" 2>/dev/null
rc=$?
check_rc "$rc" 0 "suivi mixte rc"
out=$(cat "$OUT")
check_contains "$out" "[tel] " "ligne téléphone en suivi"
check_contains "$out" "SYNC_SECURE auth ok" "nouvelle ligne téléphone captée"

echo "== watch_scp : --phone exige adb =="
env ADB=/nonexistent/adb "$ROOT/watch_scp.sh" --once --phone --log "$DSP" >"$OUT" 2>&1
check_rc "$?" 1 "--phone sans adb -> rc 1"

echo "== watch_scp : --help =="
"$ROOT/watch_scp.sh" --help >"$OUT" 2>&1
check_rc "$?" 0 "--help"

printf '\nwatch_scp: %d ok, %d échec(s)\n' "$PASS" "$FAIL"
[ "$FAIL" = 0 ]
