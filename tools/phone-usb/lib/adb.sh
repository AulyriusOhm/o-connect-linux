# shellcheck shell=bash
# Lib commune tools/phone-usb : wrappers adb + aide uiautomator (sourceable).
# Rien n'est exécuté contre le téléphone à la source : tout passe par phone_check/phone_*.
# Les variables ci-dessous sont des valeurs par défaut surchargeables par l'environnement
# ou par les options des scripts (elles sont relues à chaque appel).

PHONE_USB_LIB=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PHONE_USB_ROOT=$(cd "$PHONE_USB_LIB/.." && pwd)

: "${PHONE_SERIAL:=DEMO000000000001}"
: "${ADB:=${HOME}/Android/Sdk/platform-tools/adb}"
: "${PHONE_ADB_TIMEOUT:=20}"
: "${PHONE_UI_DUMP:=/tmp/phone-usb-ui.xml}"
: "${PHONE_UI_REMOTE:=/data/local/tmp/phone_usb_ui.xml}"
: "${PHONE_SHOT_DIR:=/tmp/oc-lan/shots}"
: "${PHONE_SCREEN_W:=1272}"
: "${PHONE_SCREEN_H:=2772}"
: "${PHONE_DEVICE_TEXT:=${DSP_DEVICE_NAME:-${OCONNECT_DEVICE_NAME:-$(hostname)}}}"
: "${PHONE_CARD_X:=980}"
: "${PHONE_CARD_Y:=795}"
: "${PHONE_CONNECT_X:=1046}"
: "${PHONE_CONNECT_Y:=1992}"
: "${PHONE_CONNECT_TEXT:=^(Connecter|Connect|连接|连接设备|Conectar|Conecte|接続)$}"
: "${PHONE_INSTRUCTIONS_TEXT:=^(Instructions|Instruction|How to connect|使用说明|连接说明|如何连接)$}"
: "${MYDEVICES_PKG:=com.heytap.mydevices}"
: "${MYDEVICES_ACTIVITY:=com.heytap.mydevices/com.oplus.mydevices.deviceui.devicecard.DeviceCardHomeActivity}"
: "${LINKER_PKG:=com.oplus.linker}"
: "${UNIFY_ACTIVITY_RE:=UnifyPanelActivity}"

phone_say() { printf '[phone-usb %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
phone_warn() { phone_say "AVERTISSEMENT: $*" >&2; }
phone_fail() {
  local code="$1"
  shift
  phone_say "ERREUR: $*" >&2
  exit "$code"
}

phone_adb() { timeout "$PHONE_ADB_TIMEOUT" "$ADB" -s "$PHONE_SERIAL" "$@"; }
phone_sh() { timeout "$PHONE_ADB_TIMEOUT" "$ADB" -s "$PHONE_SERIAL" shell "$@"; }

phone_check() {
  if [ ! -x "$ADB" ] && ! command -v "$ADB" >/dev/null 2>&1; then
    phone_fail 1 "adb introuvable : $ADB (surcharger avec ADB=/chemin/adb)"
  fi
  local state
  state=$(timeout 10 "$ADB" -s "$PHONE_SERIAL" get-state 2>&1) ||
    phone_fail 1 "téléphone $PHONE_SERIAL injoignable via adb : ${state:-aucune réponse}"
  [ "$state" = "device" ] ||
    phone_fail 1 "adb -s $PHONE_SERIAL get-state = '$state' (attendu 'device')"
}

phone_focus() {
  local focus
  focus=$(phone_sh dumpsys window 2>/dev/null | sed -n 's/.*mCurrentFocus=//p' | head -n 1)
  if [ -z "$focus" ]; then
    focus=$(phone_sh dumpsys activity activities 2>/dev/null | sed -n 's/.*mResumedActivity: //p' | head -n 1)
  fi
  printf '%s\n' "$focus"
}

phone_wait_focus() {
  local pattern="$1" secs="${2:-6}" i n
  n=$((secs * 4))
  for ((i = 0; i < n; i++)); do
    if phone_focus 2>/dev/null | grep -qE -- "$pattern"; then
      return 0
    fi
    sleep 0.25
  done
  return 1
}

phone_keyguard_visible() {
  phone_sh dumpsys window 2>/dev/null |
    grep -qE 'mDreamingLockscreen=true|mShowingLockscreen=true|isStatusBarKeyguard=true|keyguardShowing=true|mKeyguardShowing=true'
}

phone_wake() {
  phone_sh input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
  sleep 0.3
  phone_sh wm dismiss-keyguard >/dev/null 2>&1 || true
  sleep 0.2
  if phone_keyguard_visible; then
    local x=$((PHONE_SCREEN_W / 2))
    phone_sh input swipe "$x" $((PHONE_SCREEN_H * 85 / 100)) "$x" $((PHONE_SCREEN_H * 25 / 100)) 250 >/dev/null 2>&1 || true
    sleep 0.5
  fi
}

phone_tap() {
  local x="$1" y="$2"
  [[ "$x" =~ ^[0-9]+$ && "$y" =~ ^[0-9]+$ ]] || phone_fail 1 "coordonnées invalides : '$x' '$y'"
  if ! phone_sh input tap "$x" "$y" >/dev/null 2>&1; then
    phone_fail 2 "échec adb input tap $x $y"
  fi
}

phone_launch_mydevices() {
  local out
  out=$(phone_sh am start -n "$MYDEVICES_ACTIVITY" 2>&1) || true
  if printf '%s\n' "$out" | grep -qE '^(Error|Exception)|Error type [0-9]+'; then
    phone_warn "am start $MYDEVICES_ACTIVITY en échec ($(printf '%s' "$out" | tr '\n' ' ')) — repli monkey LAUNCHER"
    phone_sh monkey -p "$MYDEVICES_PKG" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 || return 1
  fi
  return 0
}

phone_ui_dump() {
  local dest="${1:-$PHONE_UI_DUMP}" try
  for try in 1 2; do
    phone_sh uiautomator dump "$PHONE_UI_REMOTE" >/dev/null 2>&1 || true
    phone_adb exec-out cat "$PHONE_UI_REMOTE" >"$dest" 2>/dev/null || true
    if [ -s "$dest" ] && grep -q '<hierarchy' "$dest"; then
      return 0
    fi
    sleep 0.3
  done
  rm -f "$dest"
  return 1
}

phone_ui_center() {
  local xml="$1" pattern="$2"
  shift 2
  [ -f "$xml" ] || return 1
  python3 "$PHONE_USB_LIB/uiauto.py" center "$xml" "$pattern" "$@" 2>/dev/null
}

phone_screencap() {
  local dest="$1"
  phone_adb exec-out screencap -p >"$dest" 2>/dev/null
}

phone_screen_capture() {
  local dest="${1:-}" dir
  [ -n "$dest" ] || return 1
  dir=$(dirname "$dest")
  [ -d "$dir" ] || mkdir -p "$dir" 2>/dev/null || return 1
  if ! phone_adb exec-out screencap -p >"$dest" 2>/dev/null; then
    rm -f "$dest"
    return 1
  fi
  if [ ! -s "$dest" ]; then
    rm -f "$dest"
    return 1
  fi
  return 0
}

phone_top_activity() {
  local act
  act=$(phone_sh dumpsys activity activities 2>/dev/null |
    grep -m1 -E 'topResumedActivity=|mResumedActivity:' |
    sed 's/^[[:space:]]*//')
  [ -n "$act" ] || act=$(phone_focus)
  printf '%s\n' "$act"
}

phone_dump_texts() {
  local dest="${1:-$PHONE_UI_DUMP}"
  phone_ui_dump "$dest" || return 1
  python3 "$PHONE_USB_LIB/uiauto.py" texts "$dest"
}

PHONE_TAP_X=""
PHONE_TAP_Y=""
PHONE_TAP_SRC=""

phone_tap_text() {
  # phone_tap_text <regex> [--near X,Y] [--fallback X,Y] [--clickable-only] [--exact]
  # Tape le nœud uiautomator correspondant (le plus proche de --near), sinon le repli
  # --fallback. Renseigne PHONE_TAP_X/Y/SRC ; retourne 1 si introuvable.
  local pattern="${1:-}"
  [ -n "$pattern" ] || return 1
  shift || true
  local near="" fallback="" extra=() args=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --near) [ $# -ge 2 ] || return 1; near=$2; shift 2 ;;
      --fallback) [ $# -ge 2 ] || return 1; fallback=$2; shift 2 ;;
      --clickable-only|--exact) extra+=("$1"); shift ;;
      *) return 1 ;;
    esac
  done
  PHONE_TAP_X=""
  PHONE_TAP_Y=""
  PHONE_TAP_SRC=""
  local proximity=""
  if [ -n "$near" ]; then
    proximity=$near
  elif [ -n "$fallback" ]; then
    proximity=$fallback
  fi
  [ -n "$proximity" ] && args+=(--near "$proximity")
  [ "${#extra[@]}" -gt 0 ] && args+=("${extra[@]}")
  local xy="" x="" y="" src=""
  if phone_ui_dump "$PHONE_UI_DUMP"; then
    if xy=$(phone_ui_center "$PHONE_UI_DUMP" "$pattern" "${args[@]}") &&
      [[ "$xy" =~ ^[0-9]+\ [0-9]+$ ]]; then
      x=${xy% *}
      y=${xy#* }
      src="uiautomator"
    fi
  fi
  if [ -z "$x" ] && [ -n "$fallback" ]; then
    [[ "$fallback" =~ ^[0-9]+,[0-9]+$ ]] || return 1
    x=${fallback%,*}
    y=${fallback#*,}
    src="coordonnées"
  fi
  [ -n "$x" ] || return 1
  phone_tap "$x" "$y" || return 1
  PHONE_TAP_X=$x
  PHONE_TAP_Y=$y
  PHONE_TAP_SRC=$src
  phone_say "tap « $pattern » ($src) -> ($x,$y)"
  return 0
}
