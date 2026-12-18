#!/usr/bin/env bash
# Pile PC O+ Connect (dsp-service + cast-service + Electron 16.0.33) calée sur la LAN Wi-Fi
# du vrai téléphone : PC 192.168.42.71 <-> téléphone 192.168.42.16, logs /tmp/oc-lan.
# Enveloppe scripts/run-lan.sh (--daemon / --stop / --status) avec l'env LAN Wi-Fi,
# attend que le moteur soit prêt (SDP/SCP/EPI/7236) puis affiche le statut.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib/adb.sh
. "$HERE/lib/adb.sh"

usage() {
  cat <<'EOF'
Usage: pc_stack_wifi.sh [start|stop|restart|status] [options]

Modes :
  start      (défaut) arrête la pile existante puis lance run-lan.sh --daemon (pile complète)
             et attend « moteur protocole prêt » (SDP/SCP/EPI/7236) avant d'afficher le statut
  restart    arrêt puis démarrage complet avec attente + statut
  stop       arrête la pile (run-lan.sh --stop)
  status     config Wi-Fi, IP locale, ping téléphone et run-lan.sh --status

Options :
  --pc-ip IP       IP du PC sur le Wi-Fi (env OC_LAN_HOST_IP, sinon PC_WIFI_IP ; défaut 192.168.42.71)
  --phone-ip IP    IP du téléphone Wi-Fi (env OC_LAN_PHONE_IP, sinon PHONE_WIFI_IP ; défaut 192.168.42.16)
  --log-dir DIR    logs et pidfiles (env OC_LAN_LOG_DIR, défaut /tmp/oc-lan)
  --root DIR       racine du dépôt contenant scripts/run-lan.sh (env OC_REPO_ROOT)
  --stack-only     sans UI Electron (transmet --stack-only ; premier plan, sans attente)
  --foreground     premier plan (sans --daemon, sans attente)
  --no-stop        ne pas arrêter la pile existante avant start
  -h, --help

Env transmis à run-lan.sh : OC_LAN_HOST_IP, OC_LAN_PHONE_IP, OC_LAN_LOG_DIR,
OC_LAN_DEVICE_TYPE=6 (défaut), WFD_SINK_EMBED=1 (défaut).
Attente : OC_STACK_READY_TIMEOUT (défaut 30 s).
EOF
}

ROOT="${OC_REPO_ROOT:-$(cd "$HERE/../.." && pwd -P)}"
PC_IP="${OC_LAN_HOST_IP:-${PC_WIFI_IP:-192.168.42.71}}"
PHONE_IP="${OC_LAN_PHONE_IP:-${PHONE_WIFI_IP:-192.168.42.16}}"
LOG_DIR="${OC_LAN_LOG_DIR:-/tmp/oc-lan}"
READY_TIMEOUT="${OC_STACK_READY_TIMEOUT:-30}"
MODE=""
STACK_ONLY=0
FOREGROUND=0
NO_STOP=0

need_arg() {
  [ "$#" -ge 2 ] || phone_fail 1 "$1 attend une valeur"
}

while [ $# -gt 0 ]; do
  case "$1" in
    start|stop|restart|status)
      [ -z "$MODE" ] || phone_fail 1 "mode déjà donné ($MODE) : $1"
      MODE=$1
      shift
      ;;
    --pc-ip) need_arg "$@"; PC_IP=$2; shift 2 ;;
    --pc-ip=*) PC_IP=${1#*=}; shift ;;
    --phone-ip) need_arg "$@"; PHONE_IP=$2; shift 2 ;;
    --phone-ip=*) PHONE_IP=${1#*=}; shift ;;
    --log-dir) need_arg "$@"; LOG_DIR=$2; shift 2 ;;
    --log-dir=*) LOG_DIR=${1#*=}; shift ;;
    --root) need_arg "$@"; ROOT=$2; shift 2 ;;
    --root=*) ROOT=${1#*=}; shift ;;
    --stack-only) STACK_ONLY=1; shift ;;
    --foreground) FOREGROUND=1; shift ;;
    --no-stop) NO_STOP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) phone_say "option inconnue: $1" >&2; usage >&2; exit 1 ;;
  esac
done
: "${MODE:=start}"

for ip in "$PC_IP" "$PHONE_IP"; do
  [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || phone_fail 1 "IP invalide : '$ip'"
done
[[ "$READY_TIMEOUT" =~ ^[0-9]+$ ]] || phone_fail 1 "OC_STACK_READY_TIMEOUT invalide : '$READY_TIMEOUT'"

RUN="$ROOT/scripts/run-lan.sh"
[ -f "$RUN" ] || phone_fail 1 "introuvable : $RUN (option --root ou OC_REPO_ROOT)"

export OC_LAN_HOST_IP="$PC_IP"
export OC_LAN_PHONE_IP="$PHONE_IP"
export OC_LAN_LOG_DIR="$LOG_DIR"
: "${OC_LAN_DEVICE_TYPE:=6}"
: "${WFD_SINK_EMBED:=1}"
export OC_LAN_DEVICE_TYPE WFD_SINK_EMBED

ip_is_local() {
  ip -4 -o addr show 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | grep -qxF "$1"
}

dsp_log="$LOG_DIR/dsp-service.log"

dsp_start_lines() {
  if [ -f "$dsp_log" ]; then
    wc -l <"$dsp_log" 2>/dev/null | tr -d ' '
  else
    echo 0
  fi
}

engine_ready_since() { # <ligne_de_depart>
  local from="$1"
  [ -f "$dsp_log" ] || return 1
  tail -n +"$((from + 1))" "$dsp_log" 2>/dev/null | grep -q 'moteur protocole prêt'
}

dsp_pid_dead() {
  local pidfile="$LOG_DIR/dsp-service.pid" pid
  [ -f "$pidfile" ] || return 1
  pid=$(cat "$pidfile" 2>/dev/null)
  [ -n "$pid" ] || return 1
  ! kill -0 "$pid" 2>/dev/null
}

wait_engine_ready() { # <ligne_de_depart>
  local from="$1" waited=0 max
  max=$((READY_TIMEOUT * 4))
  while [ "$waited" -lt "$max" ]; do
    if engine_ready_since "$from"; then
      return 0
    fi
    if dsp_pid_dead; then
      phone_warn "dsp-service est mort pendant le démarrage"
      return 1
    fi
    sleep 0.25
    waited=$((waited + 1))
  done
  return 1
}

case "$MODE" in
  stop)
    phone_say "arrêt de la pile PC (logs $LOG_DIR)"
    exec bash "$RUN" --stop
    ;;
  status)
    if ip_is_local "$PC_IP"; then ip_state="locale OK"; else ip_state="ABSENTE des interfaces locales"; fi
    if ping -c1 -W1 "$PHONE_IP" >/dev/null 2>&1; then ping_state="joignable"; else ping_state="pas de réponse ping"; fi
    phone_say "config Wi-Fi : PC=$PC_IP ($ip_state) téléphone=$PHONE_IP ($ping_state) logs=$LOG_DIR"
    exec bash "$RUN" --status
    ;;
  start|restart)
    if [ "$MODE" = restart ] || [ "$NO_STOP" = 0 ]; then
      phone_say "arrêt de la pile existante (run-lan.sh --stop)"
      bash "$RUN" --stop || true
    fi
    if ! ip_is_local "$PC_IP"; then
      phone_warn "$PC_IP absente des interfaces locales — vérifier --pc-ip / l'interface Wi-Fi"
    fi
    if [ "$STACK_ONLY" = 1 ]; then
      phone_say "démarrage pile Wi-Fi stack-only (premier plan) PC=$PC_IP téléphone=$PHONE_IP logs=$LOG_DIR"
      exec bash "$RUN" --stack-only
    fi
    if [ "$FOREGROUND" = 1 ]; then
      phone_say "démarrage pile Wi-Fi (premier plan) PC=$PC_IP téléphone=$PHONE_IP logs=$LOG_DIR"
      exec bash "$RUN"
    fi
    lines_before=$(dsp_start_lines)
    phone_say "démarrage pile Wi-Fi (daemon) PC=$PC_IP téléphone=$PHONE_IP logs=$LOG_DIR"
    bash "$RUN" --daemon
    rc=$?
    if [ "$rc" != 0 ]; then
      phone_say "échec du lancement (run-lan.sh --daemon rc=$rc) — voir $LOG_DIR/run-lan.log" >&2
      exit "$rc"
    fi
    if wait_engine_ready "$lines_before"; then
      phone_say "moteur prêt (SDP/SCP/EPI/7236) — logs $LOG_DIR"
      ready_rc=0
    else
      phone_warn "moteur non prêt après ${READY_TIMEOUT}s — logs $dsp_log et $LOG_DIR/run-lan.log"
      tail -n 12 "$dsp_log" 2>/dev/null | sed 's/^/    /' >&2 || true
      ready_rc=1
    fi
    phone_say "statut :"
    bash "$RUN" --status
    if [ "$ready_rc" = 0 ]; then
      phone_say "suite : tools/phone-usb/connect_pc.sh puis tools/phone-usb/watch_scp.sh"
    fi
    exit "$ready_rc"
    ;;
esac
