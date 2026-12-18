#!/usr/bin/env bash
# Rejoue la connexion O+ Connect sur le vrai téléphone (OnePlus Android 17 / OPSynergy 17.x).
# Séquence : réveil/déverrouillage -> lance « Mes appareils » (DeviceCardHomeActivity de
# com.heytap.mydevices) -> tape la carte « DeepPurple » (~980,795 sur 1272x2772) -> attend
# UnifyPanelActivity (com.oplus.linker) -> tape « Connecter » (~1046,1992).
# Par défaut localise les contrôles par uiautomator (repli sur les coordonnées).
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib/adb.sh
. "$HERE/lib/adb.sh"

usage() {
  cat <<'EOF'
Usage: connect_pc.sh [options]

Rejoue « Mes appareils -> carte DeepPurple -> Connecter » sur le téléphone via adb.
Coordonnées par défaut : écran 1272x2772, carte (980,795), bouton Connecter (1046,1992).

Options :
  --serial SERIAL        série adb (env PHONE_SERIAL, défaut DEMO000000000001)
  --detail               déjà sur la page détail : saute le lancement et la carte
  --no-launch            ne lance pas MyDevices (reste sur l'écran courant pour la carte)
  --coords               ignore uiautomator, tape directement les coordonnées
  --reset                force-stop com.heytap.mydevices + com.oplus.linker avant de lancer
                         (jamais com.oplus.cast : ne pas tuer le cast en cours)
  --no-wake              ne pas réveiller/déverrouiller l'écran
  --card-x N --card-y N        coordonnées de repli de la carte (env PHONE_CARD_X/Y)
  --connect-x N --connect-y N  coordonnées de repli de « Connecter » (env PHONE_CONNECT_X/Y)
  --device-text REGEX    texte de la carte à chercher (défaut DeepPurple)
  --connect-text REGEX   texte du bouton (défaut ^(Connecter|Connect|连接|连接设备|Conectar|Conecte|接続)$)
  --instructions-text REGEX  texte signalant la feuille « Instructions » (30 s expirées)
  --launch-wait S        attente après lancement de MyDevices (défaut 1.2)
  --detail-wait S        attente max de UnifyPanelActivity après la carte (défaut 6)
  --post-wait S          observation après le tap « Connecter » (défaut 1.5)
  --capture FICHIER      capture PNG après le clic (défaut $PHONE_SHOT_DIR/connect_<heure>.png)
  --no-capture           ne pas faire de capture
  -h, --help

Codes de sortie : 0 clics envoyés ; 1 argument/environnement ; 2 échec adb ;
                  3 bouton « Connecter » remplacé par « Instructions » (non découvert).

Exemples :
  ./connect_pc.sh                     # séquence complète (UI + repli coordonnées)
  ./connect_pc.sh --detail            # déjà sur UnifyPanelActivity -> tape Connecter
  ./connect_pc.sh --coords --reset    # reset apps puis taps aux coordonnées
EOF
}

DETAIL_ONLY=0
NO_LAUNCH=0
COORDS_ONLY=0
DO_RESET=0
DO_WAKE=1
LAUNCH_WAIT="${PHONE_LAUNCH_WAIT:-1.2}"
DETAIL_WAIT="${PHONE_DETAIL_WAIT:-6}"
POST_WAIT="${PHONE_POST_WAIT:-1.5}"
CAPTURE="${PHONE_CAPTURE:-}"
NO_CAPTURE=0

need_arg() {
  [ "$#" -ge 2 ] || phone_fail 1 "$1 attend une valeur"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --serial) need_arg "$@"; PHONE_SERIAL=$2; shift 2 ;;
    --card-x) need_arg "$@"; PHONE_CARD_X=$2; shift 2 ;;
    --card-y) need_arg "$@"; PHONE_CARD_Y=$2; shift 2 ;;
    --connect-x) need_arg "$@"; PHONE_CONNECT_X=$2; shift 2 ;;
    --connect-y) need_arg "$@"; PHONE_CONNECT_Y=$2; shift 2 ;;
    --device-text) need_arg "$@"; PHONE_DEVICE_TEXT=$2; shift 2 ;;
    --connect-text) need_arg "$@"; PHONE_CONNECT_TEXT=$2; shift 2 ;;
    --instructions-text) need_arg "$@"; PHONE_INSTRUCTIONS_TEXT=$2; shift 2 ;;
    --launch-wait) need_arg "$@"; LAUNCH_WAIT=$2; shift 2 ;;
    --detail-wait) need_arg "$@"; DETAIL_WAIT=$2; shift 2 ;;
    --post-wait) need_arg "$@"; POST_WAIT=$2; shift 2 ;;
    --capture) need_arg "$@"; CAPTURE=$2; shift 2 ;;
    --no-capture) NO_CAPTURE=1; shift ;;
    --detail) DETAIL_ONLY=1; shift ;;
    --no-launch) NO_LAUNCH=1; shift ;;
    --coords) COORDS_ONLY=1; shift ;;
    --reset) DO_RESET=1; shift ;;
    --no-wake) DO_WAKE=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) phone_say "option inconnue: $1" >&2; usage >&2; exit 1 ;;
  esac
done

for var in PHONE_CARD_X PHONE_CARD_Y PHONE_CONNECT_X PHONE_CONNECT_Y; do
  [[ "${!var}" =~ ^[0-9]+$ ]] || phone_fail 1 "$var invalide : '${!var}'"
done
[[ "$LAUNCH_WAIT" =~ ^[0-9]+([.][0-9]+)?$ ]] || phone_fail 1 "--launch-wait invalide : '$LAUNCH_WAIT'"
[[ "$DETAIL_WAIT" =~ ^[0-9]+$ ]] || phone_fail 1 "--detail-wait invalide : '$DETAIL_WAIT'"
[[ "$POST_WAIT" =~ ^[0-9]+([.][0-9]+)?$ ]] || phone_fail 1 "--post-wait invalide : '$POST_WAIT'"

phone_check

if [ "$DO_WAKE" = 1 ]; then
  phone_say "réveil / déverrouillage si nécessaire"
  phone_wake
fi

if [ "$DO_RESET" = 1 ]; then
  phone_say "reset : force-stop $MYDEVICES_PKG et $LINKER_PKG (pas com.oplus.cast)"
  phone_sh am force-stop "$MYDEVICES_PKG" >/dev/null 2>&1 || true
  phone_sh am force-stop "$LINKER_PKG" >/dev/null 2>&1 || true
  sleep 0.8
fi

if [ "$DETAIL_ONLY" = 0 ]; then
  SKIP_CARD=0
  if [ "$NO_LAUNCH" = 0 ]; then
    phone_say "lancement « Mes appareils » ($MYDEVICES_ACTIVITY)"
    phone_launch_mydevices || phone_fail 2 "impossible de lancer $MYDEVICES_PKG"
    if ! phone_wait_focus "DeviceCardHomeActivity|$UNIFY_ACTIVITY_RE" "$DETAIL_WAIT"; then
      phone_warn "DeviceCardHomeActivity/UnifyPanelActivity non vue dans le focus ($(phone_focus)) — poursuite"
    fi
    sleep "$LAUNCH_WAIT"
    cur_focus=$(phone_focus)
    if printf '%s' "$cur_focus" | grep -qE "$UNIFY_ACTIVITY_RE" &&
      ! printf '%s' "$cur_focus" | grep -qE 'DeviceCardHomeActivity'; then
      phone_say "UnifyPanelActivity déjà au premier plan — carte sautée"
      SKIP_CARD=1
    fi
  fi

  if [ "$SKIP_CARD" = 0 ]; then
    card_x=$PHONE_CARD_X
    card_y=$PHONE_CARD_Y
    card_src="coordonnées"
    if [ "$COORDS_ONLY" = 0 ]; then
      if phone_ui_dump "$PHONE_UI_DUMP"; then
        if xy=$(phone_ui_center "$PHONE_UI_DUMP" "$PHONE_DEVICE_TEXT" --near "${PHONE_CARD_X},${PHONE_CARD_Y}") &&
          [[ "$xy" =~ ^[0-9]+\ [0-9]+$ ]]; then
          card_x=${xy% *}
          card_y=${xy#* }
          card_src="uiautomator"
        else
          phone_warn "carte « $PHONE_DEVICE_TEXT » non localisée dans l'UI — repli coordonnées ($card_x,$card_y)"
        fi
      else
        phone_warn "uiautomator dump impossible — repli coordonnées ($card_x,$card_y)"
      fi
    fi
    phone_say "tap carte « $PHONE_DEVICE_TEXT » ($card_src) -> ($card_x,$card_y)"
    phone_tap "$card_x" "$card_y"

    if phone_wait_focus "$UNIFY_ACTIVITY_RE" "$DETAIL_WAIT"; then
      phone_say "page détail ouverte : $(phone_focus)"
    else
      phone_warn "UnifyPanelActivity non vue dans le focus ($(phone_focus)) — tentative sur « Connecter » quand même"
    fi
  fi
else
  phone_say "mode --detail : carte sautée, clic direct sur « Connecter »"
fi

btn_x=$PHONE_CONNECT_X
btn_y=$PHONE_CONNECT_Y
btn_src="coordonnées"
if [ "$COORDS_ONLY" = 0 ]; then
  if phone_ui_dump "$PHONE_UI_DUMP"; then
    if xy=$(phone_ui_center "$PHONE_UI_DUMP" "$PHONE_CONNECT_TEXT" --near "${PHONE_CONNECT_X},${PHONE_CONNECT_Y}") &&
      [[ "$xy" =~ ^[0-9]+\ [0-9]+$ ]]; then
      btn_x=${xy% *}
      btn_y=${xy#* }
      btn_src="uiautomator"
    else
      if xy=$(phone_ui_center "$PHONE_UI_DUMP" "$PHONE_INSTRUCTIONS_TEXT" --near "${PHONE_CONNECT_X},${PHONE_CONNECT_Y}") &&
        [[ "$xy" =~ ^[0-9]+\ [0-9]+$ ]]; then
        phone_fail 3 "bouton « Connecter » absent : l'écran affiche « Instructions » (appareil non découvert ou fenêtre de 30 s expirée) — relancer avec --reset puis retaper vite"
      fi
      phone_warn "bouton « Connecter » non localisé dans l'UI — repli coordonnées ($btn_x,$btn_y)"
    fi
  else
    phone_warn "uiautomator dump impossible — repli coordonnées pour « Connecter » ($btn_x,$btn_y)"
  fi
fi

phone_say "tap « Connecter » ($btn_src) -> ($btn_x,$btn_y)"
phone_tap "$btn_x" "$btn_y"
sleep 0.4
phone_say "clic envoyé — focus : $(phone_focus)"

# Observation post-clic : activité, textes affichés, capture. Ne change pas le code de
# sortie (0 = tap « Connecter » effectué), les échecs d'observation sont seulement signalés.
phone_say "observation post-clic (${POST_WAIT}s)…"
sleep "$POST_WAIT"
phone_say "activité : $(phone_top_activity)"
if texts_file=$(mktemp 2>/dev/null) && phone_dump_texts "$PHONE_UI_DUMP" >"$texts_file" 2>/dev/null; then
  total=$(wc -l <"$texts_file" 2>/dev/null || echo 0)
  phone_say "textes affichés ($total) :"
  sed -n '1,40s/^/    /p' "$texts_file"
  [ "$total" -gt 40 ] && phone_say "  … ($total lignes, extrait 40)"
  rm -f "$texts_file"
else
  [ -n "${texts_file:-}" ] && rm -f "$texts_file"
  phone_warn "dump des textes impossible après le clic"
fi
if [ "$NO_CAPTURE" = 0 ]; then
  if [ -z "$CAPTURE" ]; then
    CAPTURE="$PHONE_SHOT_DIR/connect_$(date +%Y%m%d_%H%M%S).png"
  fi
  if phone_screen_capture "$CAPTURE"; then
    phone_say "capture : $CAPTURE"
  else
    phone_warn "capture impossible : $CAPTURE"
  fi
fi
phone_say "suite : tools/phone-usb/watch_scp.sh (dsp + logcat téléphone) pour suivre SCP/OOBKEY/EPI/TL"
exit 0
