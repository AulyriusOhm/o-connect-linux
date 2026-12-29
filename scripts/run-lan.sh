#!/usr/bin/env bash
# Pile PC Linux O+ Connect sur la LAN réelle de l'émulateur ColorOS
# (hôte 192.168.42.1 sur ocbr0 <-> téléphone 192.168.42.10).
#
#   ./scripts/run-lan.sh                # pile complète : identité cast-service -> dsp-service -> UI officielle
#   ./scripts/run-lan.sh --daemon       # idem, détachée de la session shell (survit à la fin du lanceur)
#   ./scripts/run-lan.sh --stack-only   # cast-service + dsp-service + rc-service vivants, sans Electron (débogage protocole)
#   ./scripts/run-lan.sh --stop         # arrêt groupé de la pile
#   ./scripts/run-lan.sh --status       # pids, ports, identité, dernières lignes utiles des logs
#   ./scripts/run-lan.sh --show         # réaffiche la fenêtre de l'UI vivante (2e instance -> second-instance)
#
# Env (surcharges) :
#   OC_LAN_HOST_IP=192.168.42.1     IP du PC sur la LAN (DSP_LOCAL_IP, CAST_SERVER_IP, VIRTUAL_IP SDP)
#   OC_LAN_PHONE_IP=192.168.42.10   IP du téléphone (cible des ANNOUNCE SDP TCP:10150)
#   OC_LAN_LOG_DIR=/tmp/oc-lan      logs et pidfiles
#   OC_LAN_AUTO_ACCEPT=1            accepte sans confirmation (défaut : Zenity, refus après 20 s)
#   OC_ELECTRON_NO_SANDBOX=1        désactive explicitement la sandbox Chromium (déconseillé)
#   OC_LAN_DEVICE_TYPE=6            deviceType annoncé (DT: 6 = SYNERGY_PC, valeur du legacy validé)
#   OC_LAN_GST=1                    source scripts/oc_gst_env.sh (GstWebRTC/GstSdp locaux) ; 0 pour ne pas le faire
#   OC_LAN_DURATION=0               durée totale en secondes (0 = jusqu'à SIGINT/--stop)
#   HARNESS_EXIT_MS=0                durée d'un run Electron (0 = UI sans limite, défaut ; la boucle relance si >0)
#   OC_LAN_LOOP=1                   relance l'UI officielle quand elle sort (1) ; sinon un seul run
#   OC_TRAY=0                       désactive l'icône tray de l'app (fermer la fenêtre = arrière-plan muet)
#   OC_NATIVE_FRAME=0               désactive le cadre natif Linux de la fenêtre principale (boutons réduire/agrandir/fermer)
#   OC_QUIT_MARKER=...              marqueur écrit par l'app sur « Quitter » (défaut $LOG_DIR/ui-quit)
#   WFD_SINK_EMBED=1                miroir 14.x dans un conteneur X11 calé sur l'app (0=fenêtre autonome)
#   WFD_SINK_EMBED_TITLE='O+ Connect' titre exact de la fenêtre app suivie
#
# Ordre de démarrage (imposé) :
#   1. cast-service : publie l'identité ODMF /tmp/oplus-cast-identity.json (lue par le moteur
#      dsp au moment de rsp_odmf_key), écoute 0.0.0.0:7236, émet cast_service_enable.
#      En mode complet il est ARRÊTÉ ensuite : c'est l'UI officielle qui possède le processus
#      (elle spawne phoneCast.exe -> src/cast-service au moment du cast et teste la collision
#      de socket d'événements). Les fichiers pem/id/json persistent, la clé publiée est
#      identique quand l'UI relance cast-service.
#   2. dsp-service (vrai DspEngine) : SDP 10150 / SCP 10152 / EPI 46888,47888,48888 sur
#      0.0.0.0, ANNOUNCE TCP vers 192.168.42.10:10150 toutes les OC_LAN_ANNOUNCE_INTERVAL s.
#      Lancé ici (HARNESS_NO_DSP=1) pour survivre aux relances de l'UI.
#   2bis. rc-service : HTTP /tmp/dsprc-ipc + /tmp/dsprcui-ipc (35 + 1 routes UI 16.0.33,
#      scope=5) et événements /tmp/dsprc-event + /tmp/dsprcui-event. Sans lui, les RPC
#      remote control de l'UI échouent en ECONNREFUSED/ENOENT.
#   3. UI officielle 16.0.33 (Electron + harnais, DISPLAY=:0, HARNESS_LOG dans oc-lan/).
#      On ne passe pas par harness/run.sh : son kill_leftovers tuerait cast-service et
#      dsp-service et il efface les sockets d'événements ; on rejoue ses gardes ici
#      (copie de harness-main.js, sandbox Chromium, balayage des Electron reliquats, timeout dur).
#
# Cycle de vie de l'app (UI officielle) :
#   fermer la fenêtre (bouton X) = arrière-plan (l'app reste vivante, icône tray + menu
#   Ouvrir/Quitter, le miroir continue) ; Quitter (menu tray ou bouton Quitter de l'UI) =
#   nettoyage officiel (close_and_quit_program) puis arrêt groupé de la pile via le marqueur
#   OC_QUIT_MARKER, lu ici : ce script arrête cast/dsp/rc/auto-accept/Electron et se termine ;
#   --show réaffiche la fenêtre cachée ; OC_TRAY=0 désactive l'icône tray.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || exit 1

MODE=full
case "${1:-}" in
  --stack-only) MODE=stack ;;
  --daemon)     MODE=daemon ;;
  --stop)       MODE=stop ;;
  --status)     MODE=status ;;
  --show)       MODE=show ;;
  -h|--help)    sed -n '2,49p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "")           ;;
  *)            echo "option inconnue : $1 (--stack-only | --stop | --status | --show)" >&2; exit 2 ;;
esac

HOST_IP="${OC_LAN_HOST_IP:-192.168.42.1}"
PHONE_IP="${OC_LAN_PHONE_IP:-192.168.42.10}"
LOG_DIR="${OC_LAN_LOG_DIR:-/tmp/oc-lan}"
DURATION="${OC_LAN_DURATION:-0}"
EXIT_MS="${HARNESS_EXIT_MS:-0}"
LOOP="${OC_LAN_LOOP:-1}"
ANNOUNCE_INTERVAL="${OC_LAN_ANNOUNCE_INTERVAL:-10}"

# Profils OAF/Capex annoncés au téléphone 17.x (sans eux : « CAPEX-RESPONSE (0 service) »
# et aucun service découvert). Surchargeable par DSP_CAPEX_PROFILES (env ou ~/.config/oconnect/env).
OC_CAPEX_PROFILES_DEFAULT='[{"app":"com.oplus.pc","friendly":"0689A6EC3591BB5BFA21CD4B7FF8106E","agents":[{"agent_id":4097,"profile_id":"app:fileservice","version":256,"role":4,"timeout":10},{"agent_id":4098,"profile_id":"app:fileservice","version":256,"role":5,"timeout":10},{"agent_id":4099,"profile_id":"app:clipboardservice","version":256,"role":4,"timeout":10},{"agent_id":4100,"profile_id":"app:clipboardservice","version":256,"role":5,"timeout":10},{"agent_id":4101,"profile_id":"app:clipboardfileservice","version":256,"role":4,"timeout":10},{"agent_id":4102,"profile_id":"app:clipboardfileservice","version":256,"role":5,"timeout":10},{"agent_id":4103,"profile_id":"app:inputservice","version":256,"role":4,"timeout":10},{"agent_id":4104,"profile_id":"com.oplus.pantaconnect.globaldevice.discovery","version":256,"role":4,"timeout":10}]}]'
export DSP_CAPEX_PROFILES="${DSP_CAPEX_PROFILES:-$OC_CAPEX_PROFILES_DEFAULT}"

# --- env LAN hérité par dsp-service, cast-service et l'UI -------------------
export DSP_LOCAL_IP="$HOST_IP"
export DSP_CONNECT_AUTH=1 OC_LAN_REQUIRE_CONSENT=1
export DSP_HOST="0.0.0.0"
export DSP_DEVICE_TYPE="${OC_LAN_DEVICE_TYPE:-6}"   # SYNERGY_PC (DT: 6), legacy sdp_responder
export DSP_ANNOUNCE_TARGETS="$PHONE_IP"
export DSP_ANNOUNCE_PORT="${DSP_ANNOUNCE_PORT:-10150}"
export DSP_ANNOUNCE_INTERVAL="$ANNOUNCE_INTERVAL"
export CAST_SERVER_IP="$HOST_IP"
export CAST_SIGNALING_HOST="0.0.0.0"
export CAST_SIGNALING_PORT="${CAST_SIGNALING_PORT:-7236}"
# sockets IPC/événements : surchargeables pour un run isolé ; verrou de propriétaire unique cast-service
export CAST_IPC_SOCKET="${CAST_IPC_SOCKET:-/tmp/oplus-cast-ipc}"
export CAST_EVENT_SOCKET="${CAST_EVENT_SOCKET:-/tmp/oplus-cast-event}"
export DSP_IPC_SOCKET="${DSP_IPC_SOCKET:-/tmp/oplus-dsp-ipc}"
export DSP_EVENT_SOCKET="${DSP_EVENT_SOCKET:-/tmp/oplus-dsp-event}"
export RC_IPC_SOCKET="${RC_IPC_SOCKET:-/tmp/dsprc-ipc}"
export RCUI_IPC_SOCKET="${RCUI_IPC_SOCKET:-/tmp/dsprcui-ipc}"
export RC_EVENT_SOCKET="${RC_EVENT_SOCKET:-/tmp/dsprc-event}"
export RCUI_EVENT_SOCKET="${RCUI_EVENT_SOCKET:-/tmp/dsprcui-event}"
export RC_HISTORY_PATH="${RC_HISTORY_PATH:-$HOME/.local/state/oplus-connect/rc-history.json}"
export RC_FILE_QUEUE_PATH="${RC_FILE_QUEUE_PATH:-$HOME/.local/state/oplus-connect/rc-file-queue.json}"
export CAST_OWNER_LOCK="${CAST_OWNER_LOCK:-$CAST_IPC_SOCKET.lock}"
IDENTITY_JSON="${CAST_IDENTITY_PUBLISH:-/tmp/oplus-cast-identity.json}"
# Ne jamais envoyer une demande de consentement vers un DISPLAY deviné.
consent_display=${DISPLAY:-}
# DISPLAY : ne pas forcer :0 sur une session Wayland sans X11/XWayland (m12).
if [ -z "${DISPLAY:-}" ]; then
  for _oc_x in 0 1 2 3; do
    if [ -S "/tmp/.X11-unix/X$_oc_x" ]; then
      export DISPLAY=":$_oc_x"
      break
    fi
  done
  unset _oc_x
fi
if [ -z "${DISPLAY:-}" ] && [ "${XDG_SESSION_TYPE:-}" != "wayland" ]; then
  export DISPLAY=":0"
fi
if [ -z "${DISPLAY:-}" ]; then
  printf '[run-lan] AVERTISSEMENT : aucun DISPLAY ni socket X11 (session Wayland ?) — UI Electron possiblement invisible\n' >&2
fi
# GStreamer GL : fenêtre X11 réelle pour glimagesink (sinon backend Wayland/EGL invisible pour xwininfo)
export GST_GL_WINDOW="${GST_GL_WINDOW:-x11}"
# Miroir 14.x embarqué dans un conteneur X11 sans décoration calé sur l'app « O+ Connect »
export WFD_SINK_EMBED="${WFD_SINK_EMBED:-1}"
export WFD_SINK_EMBED_TITLE="${WFD_SINK_EMBED_TITLE:-O+ Connect}"

mkdir -p "$LOG_DIR"
ELECTRON="${OC_ELECTRON:-$ROOT/node_modules/.bin/electron}"
electron_args=()
if [ "${OC_ELECTRON_NO_SANDBOX:-0}" = 1 ]; then
  electron_args+=(--no-sandbox)
  echo '[run-lan] ATTENTION : sandbox Chromium désactivée' >&2
fi
QUIT_MARKER="${OC_QUIT_MARKER:-$LOG_DIR/ui-quit}"
export OC_QUIT_MARKER="$QUIT_MARKER"

say() { printf '[run-lan %s] %s\n' "$(date +%H:%M:%S)" "$*"; }

pid_alive() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }

stop_pidfile() {
  local f="$1" pid i
  [ -f "$f" ] || return 0
  pid=$(cat "$f" 2>/dev/null || true)
  [ -n "$pid" ] || { rm -f "$f"; return 0; }
  if pid_alive "$pid"; then
    kill -TERM "$pid" 2>/dev/null
    for i in $(seq 1 30); do pid_alive "$pid" || break; sleep 0.1; done
    pid_alive "$pid" && kill -KILL "$pid" 2>/dev/null
  fi
  rm -f "$f"
}

kill_scoped_electrons() {
  local pid cwd cmdline pids="" i
  for pid in $(pgrep -f "[n]ode_modules/electron/dist/electron|[e]lectron/electron" 2>/dev/null); do
    cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null)
    case "$cmdline" in
      *"$ROOT/harness/app"*) pids="$pids $pid" ;;
      *) [ "$cwd" = "$ROOT" ] && pids="$pids $pid" ;;
    esac
  done
  [ -n "$pids" ] || return 0
  # SIGTERM d'abord (l'application quitte proprement et tue ses enfants), SIGKILL ensuite (m11).
  for pid in $pids; do kill -TERM "$pid" 2>/dev/null; done
  for i in $(seq 1 20); do
    local alive=0
    for pid in $pids; do pid_alive "$pid" && alive=1; done
    [ "$alive" = 0 ] && break
    sleep 0.1
  done
  for pid in $pids; do pid_alive "$pid" && kill -KILL "$pid" 2>/dev/null; done
  kill_orphan_keepalives
}

kill_orphan_keepalives() {  # /bin/sleep 2147483647 orphelins (parent pid 1) lancés par le harnais
  local pid ppid cwd
  for pid in $(pgrep -f '^/bin/sleep 2147483647$' 2>/dev/null); do
    ppid=$(awk '{print $4}' "/proc/$pid/stat" 2>/dev/null)
    [ "$ppid" = 1 ] || continue
    cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)
    case "$cwd" in "$ROOT"|"$ROOT"/*) kill -KILL "$pid" 2>/dev/null ;; esac
  done
}

port_holder() {  # port_holder <port> : processus (pid/cmd) qui écoute ce port TCP
  ss -tlnp 2>/dev/null | grep -E "[:.]$1[[:space:]]" | awk '{print $NF}' | paste -sd, - || true
}

kill_worktree_services() {
  local pid cwd
  for pid in $(pgrep -f "python3 -m main" 2>/dev/null); do
    cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null)
    case "$cwd" in
      "$ROOT"/src/cast-service|"$ROOT"/src/dsp-service|"$ROOT"/src/rc-service) kill -9 "$pid" 2>/dev/null ;;
    esac
  done
}

stop_all() {
  # ordre inverse du démarrage : UI, puis cast-service, puis dsp-service
  stop_pidfile "$LOG_DIR/electron.pid"
  kill_scoped_electrons
  stop_pidfile "$LOG_DIR/cast-service.pid"
  stop_pidfile "$LOG_DIR/dsp-service.pid"
  stop_pidfile "$LOG_DIR/rc-service.pid"
  stop_pidfile "$LOG_DIR/auto-accept.pid"
  kill_worktree_services
  rm -f "$LOG_DIR/run-lan.pid" "$QUIT_MARKER"
}

stop_all_if_owner() {  # le trap EXIT/TERM n'agit que si ce processus possède run-lan.pid
  local owner
  owner=$(cat "$LOG_DIR/run-lan.pid" 2>/dev/null || true)
  [ "$owner" = "$$" ] || return 0
  stop_all
}

wait_file() {  # wait_file <chemin> <secondes>
  local path="$1" secs="${2:-20}" i
  for i in $(seq 1 $((secs * 10))); do
    [ -e "$path" ] && return 0
    sleep 0.1
  done
  return 1
}

wait_gone() {  # wait_gone <chemin> <secondes>
  local path="$1" secs="${2:-10}" i
  for i in $(seq 1 $((secs * 10))); do
    [ -e "$path" ] || return 0
    sleep 0.1
  done
  return 1
}

wait_tcp() {  # wait_tcp <port> <secondes>
  local port="$1" secs="${2:-20}" i
  for i in $(seq 1 $((secs * 10))); do
    python3 -c 'import socket,sys; s=socket.create_connection(("127.0.0.1",int(sys.argv[1])),0.3); s.close()' "$port" 2>/dev/null && return 0
    sleep 0.1
  done
  return 1
}

wait_log() {  # wait_log <fichier> <motif grep -F> <secondes>
  local file="$1" pat="$2" secs="${3:-20}" i
  for i in $(seq 1 $((secs * 10))); do
    grep -qF -- "$pat" "$file" 2>/dev/null && return 0
    sleep 0.1
  done
  return 1
}

tcp_bound() {  # tcp_bound <port> : le port est-il en écoute (ss)
  ss -tln 2>/dev/null | grep -qE "[:.]$1[[:space:]]"
}

# appelle /tmp/oplus-cast-event et vérifie que cast_service_enable est rejoué
cast_enable_replayed() {
  python3 - <<'PY' 2>/dev/null
import json, os, socket, sys
sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
sock.settimeout(3)
sock.connect(os.environ.get("CAST_EVENT_SOCKET", "/tmp/oplus-cast-event"))
data = b""
while b"\n" not in data:
    chunk = sock.recv(4096)
    if not chunk:
        break
    data += chunk
line = data.split(b"\n")[0].decode("utf-8", "replace")
try:
    ev = json.loads(line)
except ValueError:
    sys.exit(1)
print(ev.get("event", ""))
sys.exit(0 if ev.get("event") == "cast_service_enable" else 1)
PY
}

identity_ok() {
  python3 - <<'PY' 2>/dev/null
import json, os, sys
try:
    with open(os.environ.get("CAST_IDENTITY_PUBLISH", "/tmp/oplus-cast-identity.json"), encoding="utf-8") as fh:
        obj = json.load(fh)
except (OSError, ValueError) as exc:
    print(f"illisible: {exc}")
    sys.exit(1)
missing = [k for k in ("id", "public_key", "timestamp", "auth_version") if not obj.get(k)]
if missing:
    print("champs manquants: " + ",".join(missing))
    sys.exit(1)
print(f"id={obj['id']} public_key={obj['public_key'][:32]}… auth_version={obj['auth_version']}")
PY
}

status() {
  local pid
  say "mode LAN : PC=$HOST_IP téléphone=$PHONE_IP log_dir=$LOG_DIR"
  for name in dsp-service rc-service cast-service electron; do
    f="$LOG_DIR/$name.pid"
    if [ -f "$f" ] && pid_alive "$(cat "$f" 2>/dev/null)"; then
      say "  $name : pid $(cat "$f") (vivant)"
    else
      say "  $name : arrêté"
    fi
  done
  for pid in $(pgrep -f "python3 -m main" 2>/dev/null); do
    say "  python3 -m main : pid $pid cwd=$(readlink /proc/$pid/cwd 2>/dev/null)"
  done
  say "  udp 10150 : $(ss -uln 2>/dev/null | grep -E '[:.]10150[[:space:]]' | awk '{print $4}' | paste -sd, - || true)$([ -n "$(ss -uln 2>/dev/null | grep -E '[:.]10150[[:space:]]')" ] || echo FERMÉ)"
  local p
  for p in 10150 10152 46888 47888 48888 7236 8080; do
    if ss -tln 2>/dev/null | grep -qE "[:.]$p[[:space:]]"; then
      say "  port $p : $(ss -tln | grep -E "[:.]$p[[:space:]]" | awk '{print $4}' | paste -sd, -)"
    else
      say "  port $p : FERMÉ"
    fi
  done
  say "  cast-service port $CAST_SIGNALING_PORT : tenu par $(port_holder "$CAST_SIGNALING_PORT")"
  local lockstate="libre (aucun propriétaire)"
  if [ -e "$CAST_OWNER_LOCK" ] && ! flock -n "$CAST_OWNER_LOCK" -c true 2>/dev/null; then
    lockstate="TENU (propriétaire unique actif)"
  fi
  say "  verrou propriétaire cast-service $CAST_OWNER_LOCK : $lockstate"
  say "  identité ODMF : $(identity_ok 2>&1 | head -1)"
  say "  sockets : $(ls "$DSP_IPC_SOCKET" "$DSP_EVENT_SOCKET" "$CAST_IPC_SOCKET" "$CAST_EVENT_SOCKET" "$RC_IPC_SOCKET" "$RCUI_IPC_SOCKET" "$RC_EVENT_SOCKET" "$RCUI_EVENT_SOCKET" 2>/dev/null | paste -sd' ' -)"
  if [ -f "$LOG_DIR/dsp-service.log" ]; then
    say "  dsp : $(grep -c 'SDP ANNOUNCE envoyé' "$LOG_DIR/dsp-service.log" 2>/dev/null) ANNOUNCE envoyé(s), $(grep -c 'SDP QUERY' "$LOG_DIR/dsp-service.log" 2>/dev/null) QUERY reçue(s)"
    grep -E 'SDP (ANNOUNCE|QUERY)|CAST |moteur protocole prêt|\[epi\]' "$LOG_DIR/dsp-service.log" 2>/dev/null | tail -n 8 | sed 's/^/    /'
  fi
  for f in "$LOG_DIR/cast-service.log" "$LOG_DIR/rc-service.log" "$LOG_DIR/harness-internal.log"; do
    [ -f "$f" ] && say "  $(basename "$f") : $(wc -l < "$f") lignes"
  done
  [ -f "$LOG_DIR/rc-service.log" ] && tail -n 2 "$LOG_DIR/rc-service.log" | sed 's/^/    /'
  [ -f "$LOG_DIR/cast-service.log" ] && tail -n 4 "$LOG_DIR/cast-service.log" | sed 's/^/    /'
  [ -f "$LOG_DIR/harness-internal.log" ] && grep -E 'WINDOW did-finish-load|UNCAUGHT|REJECTION|SPAWN.*phoneCast|SELF-EXIT' "$LOG_DIR/harness-internal.log" | tail -n 6 | sed 's/^/    /'
  return 0
}

if [ "$MODE" = show ]; then
  pid=$(cat "$LOG_DIR/electron.pid" 2>/dev/null || true)
  if [ -z "$pid" ] || ! pid_alive "$pid"; then
    say "aucune UI vivante ($LOG_DIR/electron.pid absent ou pid mort) — lancer ./scripts/run-lan.sh --daemon d'abord"
    exit 1
  fi
  say "réaffichage de la fenêtre (2e instance Electron -> second-instance, UI pid $pid)"
  HARNESS_NO_DSP=1 HARNESS_EXIT_MS=15000 timeout 12 "$ELECTRON" "${electron_args[@]}" "$ROOT/harness/app/resources/app" >/dev/null 2>&1 || true
  say "réaffichage demandé"
  exit 0
fi

if [ "$MODE" = stop ]; then
  say "arrêt groupé"
  if [ -f "$LOG_DIR/run-lan.pid" ]; then
    pid=$(cat "$LOG_DIR/run-lan.pid" 2>/dev/null || true)
    if [ -n "$pid" ] && [ "$pid" != "$$" ] && pid_alive "$pid"; then
      kill -TERM "$pid" 2>/dev/null
      for i in $(seq 1 50); do pid_alive "$pid" || break; sleep 0.1; done
      pid_alive "$pid" && kill -KILL "$pid" 2>/dev/null
    fi
  fi
  stop_all
  say "arrêté"
  exit 0
fi

if [ "$MODE" = status ]; then
  status
  exit 0
fi

if [ "$MODE" = daemon ]; then
  if [ -f "$LOG_DIR/run-lan.pid" ] && pid_alive "$(cat "$LOG_DIR/run-lan.pid" 2>/dev/null)"; then
    say "déjà en cours (pid $(cat "$LOG_DIR/run-lan.pid")) — ./scripts/run-lan.sh --stop d'abord"
    exit 1
  fi
  rm -f "$LOG_DIR/run-lan.pid"
  : >> "$LOG_DIR/run-lan.log"
  setsid bash "$0" < /dev/null >> "$LOG_DIR/run-lan.log" 2>&1 &
  child=$!
  for _ in $(seq 1 300); do
    if [ -f "$LOG_DIR/run-lan.pid" ]; then
      pid=$(cat "$LOG_DIR/run-lan.pid" 2>/dev/null || true)
      if [ -n "$pid" ] && pid_alive "$pid"; then
        say "pile lancée en arrière-plan (pid $pid, logs $LOG_DIR/)"
        exit 0
      fi
    fi
    pid_alive "$child" || break
    sleep 0.1
  done
  say "ÉCHEC du lancement en arrière-plan, voir $LOG_DIR/run-lan.log"
  tail -n 15 "$LOG_DIR/run-lan.log"
  exit 1
fi

rotate_logs() {  # au-delà de OC_LAN_LOG_MAX_MB (défaut 20) : une seule archive (.1)
  local max_mb="${OC_LAN_LOG_MAX_MB:-20}" f
  case "$max_mb" in ''|*[!0-9]*) max_mb=20 ;; esac
  for f in harness.log harness-internal.log cast-service.log dsp-service.log rc-service.log auto-accept.log; do
    [ -f "$LOG_DIR/$f" ] || continue
    if [ "$(stat -c %s "$LOG_DIR/$f" 2>/dev/null || echo 0)" -gt $((max_mb * 1048576)) ]; then
      mv -f "$LOG_DIR/$f" "$LOG_DIR/$f.1" && say "journal $f > ${max_mb} Mo : archivé en $f.1"
    fi
  done
}

# ---------------------------------------------------------------- démarrage
stop_all
rotate_logs
echo $$ > "$LOG_DIR/run-lan.pid"
trap 'say "signal reçu, arrêt groupé"; stop_all_if_owner; exit 0' INT TERM
trap 'stop_all_if_owner' EXIT

required=("$ROOT/scripts/auto-accept.py")
if [ "$MODE" != stack ]; then
  required+=("$ROOT/harness/app/resources/app/harness-main.js"
             "$ROOT/harness/app/app_process/cast_service/phoneCast.exe" "$ELECTRON")
fi
for argv in "${required[@]}"; do
  [ -e "$argv" ] || { say "manquant : $argv (lancer harness/reset.sh)"; exit 1; }
done

say "pile LAN : PC=$HOST_IP -> téléphone=$PHONE_IP (logs $LOG_DIR)"
say "env : DSP_LOCAL_IP=$DSP_LOCAL_IP DSP_DEVICE_TYPE=$DSP_DEVICE_TYPE DSP_ANNOUNCE_TARGETS=$DSP_ANNOUNCE_TARGETS CAST_SERVER_IP=$CAST_SERVER_IP CAST_SIGNALING_HOST=$CAST_SIGNALING_HOST"

# --- 1. env GStreamer (GstWebRTC/GstSdp + plugins nice/de265/x264 du préfixe local) ---
# Indispensable au chemin média réel de cast-service, y compris quand c'est l'UI qui le
# spawne (phoneCast.exe hérite de l'env d'Electron, donc de celui-ci).
if [ "${OC_LAN_GST:-1}" = 1 ] && [ -f "$ROOT/scripts/oc_gst_env.sh" ]; then
  # shellcheck disable=SC1091
  source "$ROOT/scripts/oc_gst_env.sh"
  _oc_typ="${GI_TYPELIB_PATH:-}"
  _oc_gst_ok=ABSENT
  _oc_multi="${OC_GST_MULTIARCH:-$(dpkg-architecture -qDEB_HOST_MULTIARCH 2>/dev/null || gcc -dumpmachine 2>/dev/null || echo x86_64-linux-gnu)}"
  _oc_var_ifs="$IFS"
  if [ -n "$_oc_typ" ]; then
    IFS=':'
    for _oc_d in $_oc_typ; do
      [ -f "$_oc_d/GstWebRTC-1.0.typelib" ] && _oc_gst_ok=ok
    done
    IFS="$_oc_var_ifs"
  else
    for _oc_d in "/usr/lib/$_oc_multi/girepository-1.0" /usr/lib64/girepository-1.0 /usr/lib/girepository-1.0; do
      [ -f "$_oc_d/GstWebRTC-1.0.typelib" ] && _oc_gst_ok=ok
    done
  fi
  say "env GStreamer : GstWebRTC=$_oc_gst_ok plugins=${GST_PLUGIN_PATH:-}"
  unset _oc_typ _oc_gst_ok _oc_multi _oc_var_ifs _oc_d
fi

# --- 2. nettoyage des reliquats ---------------------------------------------
kill_scoped_electrons
kill_worktree_services
sleep 0.5
rm -f "$DSP_IPC_SOCKET" "$DSP_EVENT_SOCKET" "$CAST_IPC_SOCKET" "$CAST_EVENT_SOCKET" \
      "$RC_IPC_SOCKET" "$RCUI_IPC_SOCKET" "$RC_EVENT_SOCKET" "$RCUI_EVENT_SOCKET"

# --- 3. cast-service : identité ODMF + signalisation 7236 -------------------
# Propriétaire unique : le processus qui tient le verrou $CAST_OWNER_LOCK possède le socket
# IPC et le port de signalisation. Un 2e lancement (UI/phoneCast.exe) réutilise le socket.
if [ -e "$CAST_OWNER_LOCK" ] && ! flock -n "$CAST_OWNER_LOCK" -c true 2>/dev/null; then
  say "ÉCHEC cast-service : verrou $CAST_OWNER_LOCK déjà tenu par $(port_holder "$CAST_SIGNALING_PORT")"
  exit 1
fi
printf '===== %s cast-service (identité ODMF, signalisation %s) =====\n' "$(date -Is)" "$CAST_SIGNALING_PORT" >> "$LOG_DIR/cast-service.log"
(
  cd "$ROOT/src/cast-service" || exit 1
  exec 9>"$CAST_OWNER_LOCK"
  flock -n 9 || { echo "$(date -Is) cast-service: verrou $CAST_OWNER_LOCK déjà tenu, refus de démarrer un doublon" >&2; exit 3; }
  exec python3 -m main
) >> "$LOG_DIR/cast-service.log" 2>&1 &
echo $! > "$LOG_DIR/cast-service.pid"
if ! wait_file "$CAST_EVENT_SOCKET" 20 || ! wait_tcp "$CAST_SIGNALING_PORT" 20 || ! wait_file "$IDENTITY_JSON" 20; then
  say "ÉCHEC cast-service : socket événements / port $CAST_SIGNALING_PORT / identité absents"
  tail -n 20 "$LOG_DIR/cast-service.log" >&2
  exit 1
fi
say "cast-service prêt : port $CAST_SIGNALING_PORT tenu par $(port_holder "$CAST_SIGNALING_PORT"), verrou $CAST_OWNER_LOCK, identité $(identity_ok)"
if ev=$(cast_enable_replayed); then
  say "cast-service : événement rejoué sur /tmp/oplus-cast-event : $ev"
else
  say "AVERTISSEMENT cast-service : cast_service_enable non rejoué sur /tmp/oplus-cast-event"
fi
# cast-service reste actif dans tous les modes : le téléphone 17.x se connecte
# directement à 7236 après rsp_odmf_key (il n'envoie jamais phone_start_mirror,
# contrairement à la génération 16.0.33 dont l'UI spawne phoneCast.exe).
say "cast-service laissé actif : 7236 en écoute (signalisation ODMF)"

# --- 4. dsp-service : SDP/SCP/EPI + ANNOUNCE vers le téléphone --------------
printf '===== %s dsp-service (PC=%s téléphone=%s) =====\n' "$(date -Is)" "$HOST_IP" "$PHONE_IP" >> "$LOG_DIR/dsp-service.log"
( cd "$ROOT/src/dsp-service" && exec python3 -m main ) >> "$LOG_DIR/dsp-service.log" 2>&1 &
echo $! > "$LOG_DIR/dsp-service.pid"
if ! wait_file "$DSP_EVENT_SOCKET" 20 || ! wait_file "$DSP_IPC_SOCKET" 20; then
  say "ÉCHEC dsp-service : sockets IPC/événements absents"
  tail -n 30 "$LOG_DIR/dsp-service.log" >&2
  exit 1
fi
# S'abonner avant les attentes réseau : les demandes ne sont pas rejouées.
printf '===== %s consentement =====\n' "$(date -Is)" >> "$LOG_DIR/auto-accept.log"
DISPLAY="$consent_display" python3 -u "$ROOT/scripts/auto-accept.py" >> "$LOG_DIR/auto-accept.log" 2>&1 &
echo $! > "$LOG_DIR/auto-accept.pid"
if [ "${OC_LAN_AUTO_ACCEPT:-0}" = 1 ]; then
  say 'ATTENTION : acceptation automatique des connexions activée'
else
  say 'confirmation Zenity requise (sans interface ou après 20 s : refus)'
fi
for p in 10150 10152 46888 47888 48888 8080; do
  if wait_tcp "$p" 15; then
    say "dsp-service : port $p en écoute ($(ss -tln | grep -E "[:.]$p[[:space:]]" | awk '{print $4}' | paste -sd, -))"
  else
    say "ÉCHEC dsp-service : port $p fermé"
    tail -n 30 "$LOG_DIR/dsp-service.log" >&2
    exit 1
  fi
done
if ! wait_tcp 8080 15; then
  say "AVERTISSEMENT : port 8080 (canal B wss Synergy) fermé — transferts de fichiers et key_events du canal B indisponibles"
fi
if wait_log "$LOG_DIR/dsp-service.log" "SDP ANNOUNCE envoyé à $PHONE_IP:10150" 15; then
  say "ANNOUNCE SDP parti vers $PHONE_IP:10150 (toutes les ${ANNOUNCE_INTERVAL}s)"
else
  say "AVERTISSEMENT : aucun ANNOUNCE vers $PHONE_IP:10150 pour l'instant (téléphone injoignable ? relance auto)"
  grep -E 'SDP ANNOUNCE' "$LOG_DIR/dsp-service.log" | tail -n 3 | sed 's/^/    /'
fi

# --- 4bis. rc-service : remote control local (dsprc-ipc / dsprcui-ipc + événements) ---
# Les 27 routes scope=5 appelées par l'UI 16.0.33 (lock_screen, set_audio, historique,
# send_file, permissions, data_trans_session…) et /set_privacy_screen_user sur rcui.
# Le WS cloud OPPO n'étant pas joignable sans compte, le service répond localement :
# actions hôte réelles (loginctl, systemd-inhibit, wpctl/pactl, /etc/os-release),
# historique/transferts persistés, stubs typés pour le reste.
printf '===== %s rc-service (ipc=%s rcui=%s) =====\n' "$(date -Is)" "$RC_IPC_SOCKET" "$RCUI_IPC_SOCKET" >> "$LOG_DIR/rc-service.log"
( cd "$ROOT/src/rc-service" && exec python3 -m main ) >> "$LOG_DIR/rc-service.log" 2>&1 &
echo $! > "$LOG_DIR/rc-service.pid"
if ! wait_file "$RC_IPC_SOCKET" 20 || ! wait_file "$RCUI_IPC_SOCKET" 20 \
   || ! wait_file "$RC_EVENT_SOCKET" 20 || ! wait_file "$RCUI_EVENT_SOCKET" 20; then
  say "ÉCHEC rc-service : sockets $RC_IPC_SOCKET / $RCUI_IPC_SOCKET / $RC_EVENT_SOCKET / $RCUI_EVENT_SOCKET absents"
  tail -n 30 "$LOG_DIR/rc-service.log" >&2
  exit 1
fi
say "rc-service prêt : IPC $RC_IPC_SOCKET + $RCUI_IPC_SOCKET, événements $RC_EVENT_SOCKET + $RCUI_EVENT_SOCKET (dry_run=${RC_DRY_RUN:-0})"

START_TS=$(date +%s)
elapsed() { echo $(( $(date +%s) - START_TS )); }

if [ "$MODE" = stack ]; then
  say "mode stack seule : cast-service + dsp-service + rc-service vivants (Ctrl-C ou --stop pour arrêter)"
  while :; do
    sleep 1
    [ "$DURATION" -gt 0 ] && [ "$(elapsed)" -ge "$DURATION" ] && break
    pid_alive "$(cat "$LOG_DIR/dsp-service.pid" 2>/dev/null)" || { say "dsp-service est mort"; exit 1; }
    pid_alive "$(cat "$LOG_DIR/rc-service.pid" 2>/dev/null)" || { say "rc-service est mort"; exit 1; }
  done
  say "durée atteinte (${DURATION}s), arrêt groupé"
  exit 0
fi

# --- 5. UI officielle 16.0.33 sous harnais Electron -------------------------
if [ -f "$ROOT/harness/harness-main.js" ] && ! cmp -s "$ROOT/harness/harness-main.js" "$ROOT/harness/app/resources/app/harness-main.js" 2>/dev/null; then
  cp -p "$ROOT/harness/harness-main.js" "$ROOT/harness/app/resources/app/harness-main.js" 2>/dev/null \
    || say "AVERTISSEMENT : harness-main.js non copiable (installation en lecture seule ?)"
fi
# phoneCast.exe est généré par harness/reset.sh : il prend le verrou $CAST_OWNER_LOCK (ou
# réutilise le socket du propriétaire existant) et journalise stdout/stderr dans OC_CAST_LOG.
[ -x "$ROOT/harness/app/app_process/cast_service/phoneCast.exe" ] || { say "manquant : phoneCast.exe (lancer harness/reset.sh)"; exit 1; }
export OC_CAST_LOG="$LOG_DIR/cast-service.log"
export HARNESS_NO_DSP=1 HARNESS_EXIT_MS="$EXIT_MS" HARNESS_LOG="$LOG_DIR/harness-internal.log"
HARD=$(( EXIT_MS / 1000 + 40 ))

while :; do
  kill_scoped_electrons
  sleep 0.5
  printf '===== %s UI officielle (HARNESS_EXIT_MS=%s DISPLAY=%s) =====\n' "$(date -Is)" "$EXIT_MS" "${DISPLAY:-}" >> "$LOG_DIR/harness.log"
  rm -f "$QUIT_MARKER"
  say "lancement UI officielle (run borné ${EXIT_MS}ms)"
  if [ "$EXIT_MS" -gt 0 ]; then
    timeout "$HARD" "$ELECTRON" "${electron_args[@]}" "$ROOT/harness/app/resources/app" >> "$LOG_DIR/harness.log" 2>&1 &
  else
    "$ELECTRON" "${electron_args[@]}" "$ROOT/harness/app/resources/app" >> "$LOG_DIR/harness.log" 2>&1 &
  fi
  echo $! > "$LOG_DIR/electron.pid"
  wait "$(cat "$LOG_DIR/electron.pid")"
  rc=$?
  rm -f "$LOG_DIR/electron.pid"
  say "UI sortie (code $rc) — $(grep -cE 'UNCAUGHT|REJECTION' "$HARNESS_LOG" 2>/dev/null) UNCAUGHT/REJECTION cumulés, $(grep -c 'WINDOW did-finish-load' "$HARNESS_LOG" 2>/dev/null) fenêtre(s) chargée(s)"
  grep -E 'onAgentFound|phoneCast|SELF-EXIT' "$HARNESS_LOG" 2>/dev/null | tail -n 3 | sed 's/^/    /'
  if [ "$rc" != 0 ] && grep -Eiq 'No usable sandbox|SUID sandbox helper|Running as root without --no-sandbox|Failed to move to new namespace' <(tail -n 15 "$LOG_DIR/harness.log"); then
    say 'ÉCHEC sandbox Chromium : vérifier les espaces de noms utilisateur et les permissions Electron'
    exit "$rc"
  fi
  if [ -f "$QUIT_MARKER" ]; then
    say "quit demandé depuis l'application ($(head -n 1 "$QUIT_MARKER" 2>/dev/null)) — arrêt groupé"
    break
  fi

  [ "$DURATION" -gt 0 ] && [ "$(elapsed)" -ge "$DURATION" ] && break
  [ "$LOOP" = 1 ] || break
  sleep 2
done

say "fin de run, arrêt groupé"
exit 0
