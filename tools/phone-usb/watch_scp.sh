#!/usr/bin/env bash
# Suit le handshake SCP/EPI/session : log dsp-service + logcat du téléphone
# (PTC.SCP / PTC.CONN / keyType / OOBKEY / auth / 2509) pendant N secondes ou en continu.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib/adb.sh
. "$HERE/lib/adb.sh"

DEFAULT_FILTER='\[scp\]|\[epi\]|connect_callback|SESSION-CONNECTEE|rsp_odmf_key'
DEFAULT_EXCLUDE='TL HEARTBEAT'
DEFAULT_PHONE_FILTER='PTC\.SCP|PTC\.CONN\.Scp|ScpAddressing|ScpClient|ScpServer|ScpOobKey|ScpUKey2|ScpSync|RealScp|keyType|key type|OOBKEY|OobKey|UKEY2|Ukey2|SYNC_SECURE|SyncSecure|2509|2508|2545|2560|Authenticate|AUTH_'
PHONE_SNAPSHOT_TAIL=800

usage() {
  cat <<'EOF'
Usage: watch_scp.sh [durée_s] [options]

Suit le handshake SCP (SYNC keyType, messages 3/4/5/6/7, SYNC_SECURE, DISCONNECT) :
  - log dsp-service (défaut /tmp/oc-lan/dsp-service.log), préfixe [dsp]
  - logcat du téléphone (adb -s <série> logcat), préfixe [tel]
Chaque ligne est préfixée et colorée (vert = connecté/OK, jaune = étapes, rouge = échec).

Options :
  --log FICHIER       log dsp (env DSP_LOG, sinon $OC_LAN_LOG_DIR/dsp-service.log)
  -n N, --lines N     lignes pertinentes déjà présentes à afficher (défaut 40)
  --once, --check     affiche les N dernières lignes dsp + tél pertinentes et sort
  --follow            suit en continu (défaut)
  --from-start        en suivi, relit tout le log dsp filtré depuis le début
  -t S, --timeout S, --duration S   suit pendant S secondes puis sort (positionnel accepté)
  --sdp               inclut les lignes [sdp] (SDP QUERY/ANNOUNCE)
  --filter REGEX      remplace le filtre dsp (grep -E)
  --exclude REGEX     remplace les exclusions dsp (défaut : 'TL HEARTBEAT')
  --no-exclude        n'exclut rien côté dsp
  --phone             exige le logcat téléphone (erreur si adb/téléphone absent)
  --no-phone          désactive le logcat téléphone
  --serial SERIAL     série adb (env PHONE_SERIAL)
  --phone-filter REGEX  filtre logcat (défaut : PTC.SCP/PTC.CONN.Sc*/keyType/OOBKEY/UKEY2/SYNC_SECURE/2509/2508/2545/2560/auth)
  --color / --no-color  force ou coupe la couleur (défaut : auto si terminal)
  -h, --help

Marqueurs dsp : SCP-CONNECTED, SCP SYNC keyType=…, SCP OOBKEY_FINISHED,
SCP UKEY2 terminé, SCP SYNC_SECURE, SCP DISCONNECT, EPI-CONNECTED, SESSION-CONNECTEE,
connect_callback onConnected.
Marqueurs tél : keyType: 2, key type not match…, ScpOobKey/ndsf, 2509/2508/2545/2560,
ScpAddressing, SYNC_SECURE, Authenticate.

Exemples :
  ./watch_scp.sh 25                 # suit dsp + tél pendant 25 s
  ./watch_scp.sh --once -n 30       # instantané dsp + tél
  ./watch_scp.sh --timeout 20 --sdp # 20 s avec les SDP QUERY/ANNOUNCE
  ./watch_scp.sh --no-phone 10      # côté PC seulement
EOF
}

LOG="${DSP_LOG:-${OC_LAN_LOG_DIR:-/tmp/oc-lan}/dsp-service.log}"
LINES=40
ONCE=0
FROM_START=0
INCLUDE_SDP=0
TIMEOUT=0
FILTER=""
EXCLUDE="$DEFAULT_EXCLUDE"
PHONE_MODE=auto
PHONE_FILTER="$DEFAULT_PHONE_FILTER"
COLOR=auto
WAIT_LOG="${WATCH_SCP_WAIT_LOG:-15}"

need_arg() {
  [ "$#" -ge 2 ] || phone_fail 1 "$1 attend une valeur"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --log) need_arg "$@"; LOG=$2; shift 2 ;;
    --log=*) LOG=${1#*=}; shift ;;
    -n|--lines) need_arg "$@"; LINES=$2; shift 2 ;;
    --lines=*) LINES=${1#*=}; shift ;;
    --once|--check) ONCE=1; shift ;;
    --follow) ONCE=0; shift ;;
    --from-start) FROM_START=1; shift ;;
    -t|--timeout|--duration) need_arg "$@"; TIMEOUT=$2; shift 2 ;;
    --timeout=*|--duration=*) TIMEOUT=${1#*=}; shift ;;
    --sdp) INCLUDE_SDP=1; shift ;;
    --filter) need_arg "$@"; FILTER=$2; shift 2 ;;
    --filter=*) FILTER=${1#*=}; shift ;;
    --exclude) need_arg "$@"; EXCLUDE=$2; shift 2 ;;
    --exclude=*) EXCLUDE=${1#*=}; shift ;;
    --no-exclude) EXCLUDE=""; shift ;;
    --phone) PHONE_MODE=yes; shift ;;
    --no-phone) PHONE_MODE=no; shift ;;
    --serial) need_arg "$@"; PHONE_SERIAL=$2; shift 2 ;;
    --serial=*) PHONE_SERIAL=${1#*=}; shift ;;
    --phone-filter) need_arg "$@"; PHONE_FILTER=$2; shift 2 ;;
    --phone-filter=*) PHONE_FILTER=${1#*=}; shift ;;
    --color) COLOR=always; shift ;;
    --no-color) COLOR=never; shift ;;
    -h|--help) usage; exit 0 ;;
    [0-9]*) [[ "$1" =~ ^[0-9]+$ ]] || phone_fail 1 "durée invalide : '$1'"; TIMEOUT=$1; shift ;;
    *) phone_say "option inconnue: $1" >&2; usage >&2; exit 1 ;;
  esac
done

[[ "$LINES" =~ ^[0-9]+$ ]] || phone_fail 1 "--lines invalide : '$LINES'"
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || phone_fail 1 "--timeout invalide : '$TIMEOUT'"
[[ "$WAIT_LOG" =~ ^[0-9]+$ ]] || WAIT_LOG=15

filter="${FILTER:-$DEFAULT_FILTER}"
if [ "$INCLUDE_SDP" = 1 ]; then
  filter="($filter)|\[sdp\]"
fi

color_on=0
case "$COLOR" in
  always) color_on=1 ;;
  never) color_on=0 ;;
  auto) [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && color_on=1 ;;
esac

colorize_labeled() { # <label> : préfixe + coloration par mot-clé, flush par ligne
  local label="$1"
  awk -v label="$label" -v on="$color_on" '
    {
      line = $0
      if (on == 1) {
        if (line ~ /SCP DISCONNECT|DISCONNECT|AUTHFAIL|auth fail|erreur|échec|ECHEC|illisible|inattendu|impossible|error|Error|2509|2508|2545|2560/) {
          printf "%s\033[31m%s\033[0m\n", label, line; fflush(); next
        }
        if (line ~ /SCP-CONNECTED|EPI-CONNECTED|SYNC_SECURE|OOBKEY_FINISHED|UKEY2 terminé|onConnected|SESSION-CONNECTEE|key type not match/) {
          printf "%s\033[32m%s\033[0m\n", label, line; fflush(); next
        }
        if (line ~ /SCP SYNC|UKEY2_INIT|OOBKEY|keyType|key type|connect_callback|rsp_odmf_key|msgType/) {
          printf "%s\033[33m%s\033[0m\n", label, line; fflush(); next
        }
      }
      printf "%s%s\n", label, line; fflush()
    }
  '
}

exclude_snapshot() {
  if [ -n "$EXCLUDE" ]; then grep -v -E -- "$EXCLUDE"; else cat; fi
}

exclude_stream() {
  if [ -n "$EXCLUDE" ]; then grep -v -E --line-buffered -- "$EXCLUDE"; else cat; fi
}

phone_snapshot() { # <n> : dernières lignes logcat filtrées (instantané non destructif)
  local n="$1"
  timeout 10 "$ADB" -s "$PHONE_SERIAL" logcat -d -v time -t "$PHONE_SNAPSHOT_TAIL" 2>/dev/null |
    grep -E -- "$PHONE_FILTER" |
    exclude_snapshot |
    tail -n "$n" |
    colorize_labeled "[tel] "
}

stream_dsp() {
  local tail_args=()
  if [ "$FROM_START" = 1 ]; then
    tail_args=(-n +1 -F "$LOG")
  else
    tail_args=(-n 0 -F "$LOG")
  fi
  if [ "$TIMEOUT" -gt 0 ]; then
    timeout "$TIMEOUT" tail "${tail_args[@]}" 2>/dev/null |
      grep --line-buffered -E -- "$filter" |
      exclude_stream |
      colorize_labeled "[dsp] "
  else
    tail "${tail_args[@]}" 2>/dev/null |
      grep --line-buffered -E -- "$filter" |
      exclude_stream |
      colorize_labeled "[dsp] "
  fi
}

stream_phone() {
  if [ "$TIMEOUT" -gt 0 ]; then
    timeout "$TIMEOUT" "$ADB" -s "$PHONE_SERIAL" logcat -v time -T 1 2>/dev/null |
      grep --line-buffered -E -- "$PHONE_FILTER" |
      colorize_labeled "[tel] "
  else
    "$ADB" -s "$PHONE_SERIAL" logcat -v time -T 1 2>/dev/null |
      grep --line-buffered -E -- "$PHONE_FILTER" |
      colorize_labeled "[tel] "
  fi
}

# --- disponibilité du logcat téléphone -------------------------------------
PHONE_ON=0
phone_why=""
if [ "$PHONE_MODE" != no ]; then
  if [ ! -x "$ADB" ] && ! command -v "$ADB" >/dev/null 2>&1; then
    phone_why="adb introuvable ($ADB)"
  else
    st=$(timeout 5 "$ADB" -s "$PHONE_SERIAL" get-state 2>&1) || st="${st:-échec adb}"
    if [ "$st" = "device" ]; then
      PHONE_ON=1
    else
      phone_why="téléphone $PHONE_SERIAL injoignable (get-state=$st)"
    fi
  fi
  if [ "$PHONE_ON" = 0 ]; then
    if [ "$PHONE_MODE" = yes ]; then
      phone_fail 1 "logcat téléphone demandé mais $phone_why"
    fi
    printf '[watch-scp] logcat téléphone désactivé : %s\n' "$phone_why" >&2
  fi
fi

if [ ! -f "$LOG" ]; then
  if [ "$ONCE" = 1 ]; then
    phone_fail 1 "log introuvable : $LOG (option --log, DSP_LOG ou OC_LAN_LOG_DIR)"
  fi
  printf '[watch-scp] attente du log %s (max %ss)…\n' "$LOG" "$WAIT_LOG" >&2
  i=0
  while [ ! -f "$LOG" ] && [ "$i" -lt $((WAIT_LOG * 4)) ]; do
    sleep 0.25
    i=$((i + 1))
  done
  [ -f "$LOG" ] || phone_fail 1 "log toujours absent après ${WAIT_LOG}s : $LOG"
fi

# --- mode instantané ---------------------------------------------------------
if [ "$ONCE" = 1 ]; then
  grep -E -- "$filter" "$LOG" | exclude_snapshot | tail -n "$LINES" | colorize_labeled "[dsp] "
  if [ "$PHONE_ON" = 1 ]; then
    phone_snapshot "$LINES"
  fi
  exit 0
fi

# --- mode suivi --------------------------------------------------------------
printf '[watch-scp] dsp : %s\n' "$LOG" >&2
if [ "$PHONE_ON" = 1 ]; then
  printf '[watch-scp] tél : adb -s %s logcat (filtre: %s)\n' "$PHONE_SERIAL" "$PHONE_FILTER" >&2
fi
if [ "$TIMEOUT" -gt 0 ]; then
  printf '[watch-scp] durée : %ss — Ctrl-C pour arrêter plus tôt\n' "$TIMEOUT" >&2
else
  printf '[watch-scp] suivi continu — Ctrl-C pour arrêter\n' >&2
fi

DSP_PID=""
PHONE_PID=""
cleanup() {
  [ -n "$DSP_PID" ] && kill "$DSP_PID" 2>/dev/null || true
  [ -n "$PHONE_PID" ] && kill "$PHONE_PID" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 0' INT TERM

if [ "$FROM_START" = 0 ] && [ "$LINES" -gt 0 ]; then
  grep -E -- "$filter" "$LOG" | exclude_snapshot | tail -n "$LINES" | colorize_labeled "[dsp] "
  if [ "$PHONE_ON" = 1 ]; then
    phone_snapshot "$LINES"
  fi
fi

stream_dsp &
DSP_PID=$!
if [ "$PHONE_ON" = 1 ]; then
  stream_phone &
  PHONE_PID=$!
fi

wait "$DSP_PID" 2>/dev/null || true
if [ -n "$PHONE_PID" ]; then
  wait "$PHONE_PID" 2>/dev/null || true
fi
exit 0
