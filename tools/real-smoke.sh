#!/usr/bin/env bash
# Smoke test réel O+ Connect : pile PC Linux <-> téléphone OnePlus Android 17 (OPSynergy 17.x).
#
# À lancer quand le téléphone est rebranché (USB débogage + même Wi-Fi que le PC) :
#   1. ./harness/reset.sh (sauf --skip-reset) : reconstruit harness/app + applique/verifie les patchs ;
#   2. ./scripts/run-lan.sh --daemon avec OC_LAN_HOST_IP/OC_LAN_PHONE_IP/OC_LAN_LOG_DIR ;
#   3. attend le moteur dsp-service (« moteur protocole prêt ») puis l'UI (fenêtre chargée) ;
#   4. pilote le téléphone via tools/phone-usb/connect_pc.sh (sauf --no-connect) ;
#   5. vérifie les jalons dans les logs (SCP/SYNC/UKEY2/SESSION-CONNECTEE/onConnected,
#      switchStatus, bouton cast, 0 ECONNREFUSED, 0 erreur UI mineure, 0 UNCAUGHT) ;
#   6. rapport OK/FAIL par jalon, code de sortie 0 si tout est vert, 1 sinon (arrêt de la pile sauf --keep).
#
# --dry-run : ni adb réel ni pile réelle — faux adb (tools/phone-usb/tests/fake_adb.sh) +
# journaux synthétiques ; vérifie aussi qu'un ECONNREFUSED est bien signalé FAIL.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
# shellcheck source=../tools/phone-usb/lib.sh
. "$ROOT/tools/phone-usb/lib.sh"

DRY_RUN=0
SKIP_RESET=0
SKIP_STACK=0
NO_CONNECT=0
KEEP=0
PC_IP="${OC_LAN_HOST_IP:-192.168.42.71}"
PHONE_IP="${OC_LAN_PHONE_IP:-192.168.42.16}"
LOG_DIR="${OC_LAN_LOG_DIR:-/tmp/oc-lan}"
UI_LOG_DIR="${OC_UI_LOG_DIR:-$HOME/.config/O+Connect/devicespace}"
READY_TIMEOUT="${OC_STACK_READY_TIMEOUT:-40}"
UI_READY_TIMEOUT="${OC_UI_READY_TIMEOUT:-30}"
WAIT_TIMEOUT="${REAL_SMOKE_TIMEOUT:-90}"
SETTLE="${REAL_SMOKE_SETTLE:-3}"
TMP_SMOKE=""

usage() {
  cat <<'EOF'
Usage: tools/real-smoke.sh [options]

Options :
  --dry-run              ni adb réel ni pile : faux adb + journaux synthétiques (auto-test du script)
  --skip-reset           ne pas lancer ./harness/reset.sh (patchs déjà appliqués)
  --skip-stack           ne pas (re)lancer la pile (elle doit être déjà up : ./scripts/run-lan.sh --daemon)
  --no-connect           ne pas piloter le téléphone (connect_pc.sh) ; vérifie seulement les jalons
  --keep                 laisser la pile en route à la fin (défaut : ./scripts/run-lan.sh --stop)
  --pc-ip IP             IP du PC sur le Wi-Fi (env OC_LAN_HOST_IP, défaut 192.168.42.71)
  --phone-ip IP          IP du téléphone (env OC_LAN_PHONE_IP, défaut 192.168.42.16)
  --serial SERIAL        série adb (env PHONE_SERIAL, défaut DEMO000000000001)
  --log-dir DIR          logs de la pile (env OC_LAN_LOG_DIR, défaut /tmp/oc-lan)
  --ui-log-dir DIR       logs officiels UI 16.0.33 (env OC_UI_LOG_DIR, défaut ~/.config/O+Connect/devicespace)
  --timeout S            attente max des jalons après connexion (env REAL_SMOKE_TIMEOUT, défaut 90)
  --settle S             re-évaluation après tous les jalons OK (env REAL_SMOKE_SETTLE, défaut 3)
  -h, --help

Jalons vérifiés (préfixe dsp-service.log / logs officiels main+render / harness-internal.log) :
  SDP_ANNOUNCE, SDP_QUERY, SCP_CONNECTED, SCP_SYNC_KEYTYPE (keyType=2), SCP_UKEY2,
  SCP_SYNC_SECURE, EPI_CONNECTED, EPI_AUTH_CONFIRM, TL_HELLO, SESSION_CONNECTEE,
  ONCONNECTED_DSP, ONCONNECTED_UI, SWITCHSTATUS_UI, CAST_BUTTON_UI (result:true),
  ECONNREFUSED_COUNT=0 (main+render), NO_UI_MINOR_ERRORS=0 (render), NO_UNCAUGHT=0 (harness).

Codes de sortie : 0 tous les jalons OK ; 1 échec (jalons, pile, prérequis) ; 2 argument ;
                  3 « Instructions » affiché sur le téléphone (connect_pc.sh).
EOF
}

need_arg() {
  [ "$#" -ge 2 ] || phone_fail 2 "$1 attend une valeur"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --skip-reset) SKIP_RESET=1; shift ;;
    --skip-stack) SKIP_STACK=1; shift ;;
    --no-connect) NO_CONNECT=1; shift ;;
    --keep) KEEP=1; shift ;;
    --pc-ip) need_arg "$@"; PC_IP=$2; shift 2 ;;
    --pc-ip=*) PC_IP=${1#*=}; shift ;;
    --phone-ip) need_arg "$@"; PHONE_IP=$2; shift 2 ;;
    --phone-ip=*) PHONE_IP=${1#*=}; shift ;;
    --serial) need_arg "$@"; PHONE_SERIAL=$2; shift 2 ;;
    --serial=*) PHONE_SERIAL=${1#*=}; shift ;;
    --log-dir) need_arg "$@"; LOG_DIR=$2; shift 2 ;;
    --log-dir=*) LOG_DIR=${1#*=}; shift ;;
    --ui-log-dir) need_arg "$@"; UI_LOG_DIR=$2; shift 2 ;;
    --ui-log-dir=*) UI_LOG_DIR=${1#*=}; shift ;;
    --timeout) need_arg "$@"; WAIT_TIMEOUT=$2; shift 2 ;;
    --timeout=*) WAIT_TIMEOUT=${1#*=}; shift ;;
    --settle) need_arg "$@"; SETTLE=$2; shift 2 ;;
    --settle=*) SETTLE=${1#*=}; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "option inconnue : $1" >&2; usage >&2; exit 2 ;;
  esac
done

for v in "$READY_TIMEOUT" "$UI_READY_TIMEOUT" "$WAIT_TIMEOUT" "$SETTLE"; do
  [[ "$v" =~ ^[0-9]+$ ]] || phone_fail 2 "valeur numérique invalide : '$v'"
done
for ip in "$PC_IP" "$PHONE_IP"; do
  [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || phone_fail 2 "IP invalide : '$ip'"
done

say() { printf '[real-smoke %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { say "AVERTISSEMENT: $*" >&2; }

cleanup() {
  [ -n "$TMP_SMOKE" ] && rm -rf "$TMP_SMOKE"
}
trap cleanup EXIT

# ---------------------------------------------------------------- jalons
# Format : "NOM;fichier;regex" (fichier ∈ dsp|main|render|harness).
MILESTONES=(
  "SDP_ANNOUNCE;dsp;SDP ANNOUNCE envoyé"
  "SDP_QUERY;dsp;SDP QUERY"
  "SCP_CONNECTED;dsp;SCP-CONNECTED"
  "SCP_SYNC_KEYTYPE;dsp;SCP SYNC keyType=2"
  "SCP_UKEY2;dsp;SCP UKEY2 terminé"
  "SCP_SYNC_SECURE;dsp;SYNC_SECURE"
  "EPI_CONNECTED;dsp;EPI-CONNECTED"
  "EPI_AUTH_CONFIRM;dsp;auth EPI/ksc CONFIRM"
  "TL_HELLO;dsp;TL SEND HELLO"
  "SESSION_CONNECTEE;dsp;SESSION-CONNECTEE"
  "ONCONNECTED_DSP;dsp;connect_callback onConnected"
  "ONCONNECTED_UI;main;\"event\":\"onConnected\""
  "SWITCHSTATUS_UI;main;switchStatus callback"
  "CAST_BUTTON_UI;main;getHaveShowCastButton.*result:true"
)
# Jalons « zéro occurrence » : "NOM;fichiers séparés par ,;regex".
ZERO_MILESTONES=(
  "ECONNREFUSED_COUNT;main,render;ECONNREFUSED"
  "NO_UI_MINOR_ERRORS;render;getWifiSSID error|FM_MINI_FailureMessage|IDBObjectStore"
  "NO_UNCAUGHT;harness;UNCAUGHT|REJECTION"
)

DSP_LOG=""; MAIN_LOG=""; RENDER_LOG=""; HARNESS_LOG=""
DSP_START=0; MAIN_START=0; RENDER_START=0; HARNESS_START=0
REPORT=()
FAIL=0

line_count() {
  if [ -f "$1" ]; then wc -l <"$1" 2>/dev/null | tr -d ' '; else echo 0; fi
}

since() { # since <fichier> <ligne_de_depart>
  [ -f "$1" ] || return 0
  tail -n +$(( $2 + 1 )) "$1" 2>/dev/null
}

resolve_ui_logs() {
  MAIN_LOG=$(ls -t "$UI_LOG_DIR"/*_main.log 2>/dev/null | head -n 1)
  RENDER_LOG=$(ls -t "$UI_LOG_DIR"/*_render.log 2>/dev/null | head -n 1)
}

snapshot_logs() {
  resolve_ui_logs
  DSP_LOG="$LOG_DIR/dsp-service.log"
  HARNESS_LOG="$LOG_DIR/harness-internal.log"
  DSP_START=$(line_count "$DSP_LOG")
  MAIN_START=$(line_count "$MAIN_LOG")
  RENDER_START=$(line_count "$RENDER_LOG")
  HARNESS_START=$(line_count "$HARNESS_LOG")
}

log_for_key() {
  case "$1" in
    dsp) printf '%s\n' "$DSP_LOG" ;;
    main) printf '%s\n' "$MAIN_LOG" ;;
    render) printf '%s\n' "$RENDER_LOG" ;;
    harness) printf '%s\n' "$HARNESS_LOG" ;;
    *) printf '\n' ;;
  esac
}

start_for_key() {
  case "$1" in
    dsp) printf '%s\n' "$DSP_START" ;;
    main) printf '%s\n' "$MAIN_START" ;;
    render) printf '%s\n' "$RENDER_START" ;;
    harness) printf '%s\n' "$HARNESS_START" ;;
    *) printf '0\n' ;;
  esac
}

evaluate_logs() {
  REPORT=()
  FAIL=0
  local entry name key pat file start hits f keys p total
  for entry in "${MILESTONES[@]}"; do
    IFS=';' read -r name key pat <<<"$entry"
    file=$(log_for_key "$key")
    start=$(start_for_key "$key")
    if [ ! -f "$file" ]; then
      REPORT+=("FAIL $name (fichier absent : ${file:-$key})")
      FAIL=$((FAIL + 1))
      continue
    fi
    hits=$(since "$file" "$start" | grep -cE -- "$pat" || true)
    if [ "${hits:-0}" -gt 0 ]; then
      REPORT+=("OK   $name ($hits)")
    else
      REPORT+=("FAIL $name (motif absent : $pat)")
      FAIL=$((FAIL + 1))
    fi
  done
  for entry in "${ZERO_MILESTONES[@]}"; do
    IFS=';' read -r name keys pat <<<"$entry"
    total=0
    IFS=',' read -r -a key_list <<<"$keys"
    for f in "${key_list[@]}"; do
      file=$(log_for_key "$f" | tr -d '\n')
      start=$(start_for_key "$f" | tr -d '\n')
      [ -f "$file" ] || continue
      hits=$(since "$file" "$start" | grep -cE -- "$pat" || true)
      total=$((total + ${hits:-0}))
    done
    if [ "$total" -eq 0 ]; then
      REPORT+=("OK   $name (0)")
    else
      REPORT+=("FAIL $name ($total occurrence(s), attendu 0 : $pat)")
      FAIL=$((FAIL + 1))
    fi
  done
}

print_report() {
  local line
  for line in "${REPORT[@]}"; do
    printf '  %s\n' "$line"
  done
  local ok=$(( ${#REPORT[@]} - FAIL ))
  say "${ok}/${#REPORT[@]} jalons OK, $FAIL FAIL"
}

# -------------------------------------------------------- préparation pile
wait_engine_ready() {
  local waited=0
  while [ "$waited" -lt $((READY_TIMEOUT * 4)) ]; do
    if [ -f "$LOG_DIR/dsp-service.log" ] &&
       grep -qF 'moteur protocole prêt' "$LOG_DIR/dsp-service.log"; then
      return 0
    fi
    if [ -f "$LOG_DIR/run-lan.pid" ] && ! kill -0 "$(cat "$LOG_DIR/run-lan.pid" 2>/dev/null)" 2>/dev/null; then
      return 1
    fi
    sleep 0.25
    waited=$((waited + 1))
  done
  return 1
}

wait_ui_loaded() {
  local waited=0
  while [ "$waited" -lt "$UI_READY_TIMEOUT" ]; do
    if [ -f "$LOG_DIR/harness-internal.log" ] &&
       grep -qF 'WINDOW did-finish-load' "$LOG_DIR/harness-internal.log"; then
      return 0
    fi
    sleep 0.5
    waited=$((waited + 1))
  done
  return 1
}

wait_milestones() {
  local waited=0 done=0
  while [ "$waited" -lt "$WAIT_TIMEOUT" ]; do
    evaluate_logs
    if [ "$FAIL" -eq 0 ]; then
      done=1
      break
    fi
    sleep 2
    waited=$((waited + 2))
  done
  if [ "$done" -eq 1 ] && [ "$SETTLE" -gt 0 ]; then
    sleep "$SETTLE"
    evaluate_logs
  fi
}

# ------------------------------------------------------------ dry-run
dry_run() {
  TMP_SMOKE=$(mktemp -d)
  local tmp="$TMP_SMOKE" logs="$TMP_SMOKE/logs" ui="$TMP_SMOKE/ui" ui_bad="$TMP_SMOKE/ui_bad"
  mkdir -p "$logs" "$ui" "$ui_bad"

  # snapshots à zéro (= début de run réel) sur les journaux synthétiques
  cat >"$logs/dsp-service.log" <<'LOG'
[16.0.33] SDP QUERY de 192.168.42.16:5353
[dsp] SDP ANNOUNCE envoyé à 192.168.42.16:10150
[scp] SCP-CONNECTED ('192.168.42.16', 35558)
[scp] SCP SYNC keyType=2 -> réponse keyType=1
[scp] UKEY2_INIT (136 o.) -> SERVER_INIT (116 o.)
[scp] SCP UKEY2 terminé key=949359af7512493c…
[scp] SCP SYNC_SECURE de 'AA0000000001' -> réponse
[epi] EPI-CONNECTED 192.168.42.16:46888
[epi] AUTH_CONFIRM ver=2 -> auth EPI/ksc CONFIRMÉE
[tl] TL SEND HELLO (179B JSON) t=2
[tl] SESSION-CONNECTEE device=AA0000000001 name='OPPO Demo' ip=192.168.42.16
[dsp] connect_callback onConnected device=AA0000000001 addr=192.168.42.16
LOG
  cat >"$logs/harness-internal.log" <<'LOG'
[HARNESS] WINDOW did-finish-load win#1
[HARNESS] WINDOW did-finish-load win#2
LOG
  cat >"$ui/2026-12-18_main.log" <<'LOG'
[16.0.33][info] [CONNECTION_MAIN] callbackRes is: {"event":"onConnected","data":{"device_id":"AA0000000001"}}
[16.0.33][info] [CONNECTION_MAIN] switchStatus callback {"CastAbility":1000}
[16.0.33][info] [FM_TRANSFORM_COMMON] common getHaveShowCastButton compareVersions obj: >> {...} ,result:true
LOG
  cat >"$ui/2026-12-18_render.log" <<'LOG'
[16.0.33][info] [home/index.vue] 我获取到了手机数据
LOG
  cp "$ui/2026-12-18_main.log" "$ui_bad/2026-12-18_main.log"
  cp "$ui/2026-12-18_render.log" "$ui_bad/2026-12-18_render.log"
  echo '[16.0.33][error] [HTTP_REQUEST] connect ECONNREFUSED 127.0.0.1:80' >>"$ui_bad/2026-12-18_render.log"

  LOG_DIR="$logs"
  UI_LOG_DIR="$ui"
  resolve_ui_logs
  DSP_LOG="$logs/dsp-service.log"
  HARNESS_LOG="$logs/harness-internal.log"
  DSP_START=0; MAIN_START=0; RENDER_START=0; HARNESS_START=0

  # 1) étape téléphone : connect_pc.sh avec faux adb (aucun adb réel)
  local taps="$tmp/taps.log" fake_log="$tmp/adb.log" rc
  : >"$taps"; : >"$fake_log"
  ADB="$ROOT/tools/phone-usb/tests/fake_adb.sh" PHONE_SERIAL=TEST \
    PHONE_UI_DUMP="$tmp/ui.xml" PHONE_SHOT_DIR="$tmp/shots" PHONE_POST_WAIT=0 \
    FAKE_ADB_LOG="$fake_log" FAKE_ADB_TAPS="$taps" FAKE_ADB_STATE="$tmp/state" \
    FAKE_ADB_FIXTURES="$ROOT/tools/phone-usb/tests/fixtures" \
    "$ROOT/tools/phone-usb/connect_pc.sh" --no-capture --launch-wait 0 --detail-wait 3 \
    >"$tmp/connect.out" 2>&1
  rc=$?
  if [ "$rc" -eq 0 ] && grep -qF 'input tap 1046 1992' "$taps"; then
    say "  OK   FAKE_ADB_CONNECT (connect_pc.sh rc=0, tap Connecter (1046,1992) envoyé)"
  else
    say "  FAIL FAKE_ADB_CONNECT (rc=$rc)"
    sed 's/^/    /' "$tmp/connect.out" | tail -n 12
    return 1
  fi

  # 2) évaluation positive : tous les jalons doivent être OK
  evaluate_logs
  print_report
  if [ "$FAIL" -ne 0 ]; then
    say "DRY-RUN ÉCHEC : $FAIL jalon(s) en FAIL sur le jeu de logs sain"
    return 1
  fi

  # 3) évaluation négative : un ECONNREFUSED doit être détecté FAIL
  UI_LOG_DIR="$ui_bad"
  resolve_ui_logs
  MAIN_START=0; RENDER_START=0
  evaluate_logs
  local line bad=0
  for line in "${REPORT[@]}"; do
    case "$line" in
      "FAIL ECONNREFUSED_COUNT"*) bad=$((bad + 1)) ;;
    esac
  done
  if [ "$bad" -eq 1 ]; then
    say "  OK   DETECTION_ECHEC (ECONNREFUSED_COUNT FAIL attendu)"
  else
    say "  FAIL DETECTION_ECHEC (ECONNREFUSED_COUNT non signalé)"
    print_report
    return 1
  fi
  say "DRY-RUN OK (faux adb + logs synthétiques, aucun adb réel, aucune pile lancée)"
  return 0
}

if [ "$DRY_RUN" -eq 1 ]; then
  dry_run
  exit $?
fi

# ------------------------------------------------------------ run réel
say "démarrage : PC=$PC_IP téléphone=$PHONE_IP serial=$PHONE_SERIAL logs=$LOG_DIR logs_ui=$UI_LOG_DIR"

if [ "$NO_CONNECT" -eq 0 ]; then
  phone_check || exit 1
fi

if [ "$SKIP_RESET" -eq 0 ]; then
  say "harness/reset.sh (patchs 16.0.33)"
  (cd "$ROOT" && ./harness/reset.sh) || phone_fail 1 "harness/reset.sh en échec"
fi

if [ "$SKIP_STACK" -eq 0 ]; then
  say "démarrage de la pile (run-lan.sh --daemon)"
  (cd "$ROOT" && OC_LAN_HOST_IP="$PC_IP" OC_LAN_PHONE_IP="$PHONE_IP" \
      OC_LAN_LOG_DIR="$LOG_DIR" ./scripts/run-lan.sh --daemon) ||
    phone_fail 1 "run-lan.sh --daemon en échec (voir $LOG_DIR/run-lan.log)"
  if ! wait_engine_ready; then
    say "ÉCHEC : moteur dsp-service non prêt après ${READY_TIMEOUT}s"
    tail -n 20 "$LOG_DIR/dsp-service.log" 2>/dev/null | sed 's/^/    /' >&2
    phone_fail 1 "moteur non prêt"
  fi
  say "moteur prêt (dsp-service SDP/SCP/EPI en écoute)"
fi

if wait_ui_loaded; then
  say "UI officielle chargée (fenêtre did-finish-load)"
else
  warn "aucune fenêtre UI chargée dans ${UI_READY_TIMEOUT}s ($LOG_DIR/harness-internal.log)"
fi

snapshot_logs
say "snapshots logs : dsp=$DSP_START main=$MAIN_START render=$RENDER_START harness=$HARNESS_START"

if [ "$NO_CONNECT" -eq 0 ]; then
  say "pilotage téléphone (tools/phone-usb/connect_pc.sh)"
  PHONE_SHOT_DIR="${PHONE_SHOT_DIR:-$LOG_DIR/shots}" \
    "$ROOT/tools/phone-usb/connect_pc.sh"
  rc=$?
  case "$rc" in
    0) ;;
    3)
      say "ÉCHEC côté téléphone : feuille « Instructions » affichée (PC non découvert) — relancer la découverte"
      exit 3
      ;;
    *)
      phone_fail 1 "connect_pc.sh a échoué (code $rc)"
      ;;
  esac
fi

say "attente des jalons (max ${WAIT_TIMEOUT}s)"
wait_milestones
print_report

if [ "$KEEP" -eq 0 ] && [ "$SKIP_STACK" -eq 0 ]; then
  say "arrêt de la pile (run-lan.sh --stop)"
  (cd "$ROOT" && OC_LAN_LOG_DIR="$LOG_DIR" ./scripts/run-lan.sh --stop) >/dev/null 2>&1 || true
elif [ "$KEEP" -eq 1 ]; then
  say "pile laissée en route (--keep) : ./scripts/run-lan.sh --stop pour l'arrêter"
fi

if [ "$FAIL" -eq 0 ]; then
  say "REAL-SMOKE OK"
  exit 0
fi
say "REAL-SMOKE ÉCHEC : $FAIL jalon(s) en FAIL"
say "indices : $LOG_DIR/dsp-service.log, $LOG_DIR/harness-internal.log, $UI_LOG_DIR/*_main.log, $UI_LOG_DIR/*_render.log"
exit 1
