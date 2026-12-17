#!/usr/bin/env bash
# Émulateur ColorOS 16 (192.168.42.10:5555) + pile PC O+ Connect : amène tout à un état
# qui fonctionne (découverte LAN PTC sur eth0 -> connexion SCP/EPI/TL -> wss 8080 ->
# start_mirror -> miroir HeyCast 14.x/RTSP 7236 affiché dans « OpenGL renderer »).
#
#   ./scripts/oc-emulator-up.sh              # répare l'émulateur si besoin, démarre la pile PC
#                                            # si besoin, trigger PTC + cast, attend le miroir
#   ./scripts/oc-emulator-up.sh --check      # diagnostic seulement (aucune modification)
#   ./scripts/oc-emulator-up.sh --no-pc      # ne touche pas à la pile PC (déjà lancée à part)
#
# Env : OC_PHONE_SERIAL=192.168.42.10:5555   émulateur (adb)
#       OC_LAN_HOST_IP=192.168.42.1          IP PC sur la LAN
#       OC_HOLD_MS=3600000                   maintien du helper PTC (1 h par défaut)
#       OC_PTC_TRIES=4                       essais du broadcast PTC (la 1re échoue en auth EPI)
#       OC_PTC_WAIT=18                       attente SESSION-CONNECTEE/onConnected par essai (s)
#       OC_CAST_DELAY=8                      délai entre PTC connecté et trigger cast (s)
#       OC_WAIT=60                           attente max de la 1re trame décodée (s)
#       ADB=~ /Android/Sdk/platform-tools/adb
#
# Contexte (cf docs/HEYCAST-WFD-14.md §5, docs/REVERSE-LAN-16.md §6) : l'émulateur tourne en
# 14.x (OPSynergy 14.10.90, Screencast 14.0.004) avec le plugin pcc patché (dev.trigger.near),
# le Screencast patché SPS/PPS et l'AccessoryFramework PATCHÉ eth0 signé v3 (LanDiscover sur
# eth0, md5 99158fb877cbf9667879841f4cb78240) monté en bind sur /my_stock/priv-app/
# AccessoryFramework/AccessoryFramework.apk. L'AF stock GSI n'est PLUS restauré : sans le
# patch eth0 le QUERY PTC part sur wlan0 10.99.0.2 et le PC ne reçoit rien.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || exit 1

ADB="${ADB:-$HOME/Android/Sdk/platform-tools/adb}"
SERIAL="${OC_PHONE_SERIAL:-192.168.42.10:5555}"
HOST_IP="${OC_LAN_HOST_IP:-192.168.42.1}"
HOLD_MS="${OC_HOLD_MS:-3600000}"
PTC_TRIES="${OC_PTC_TRIES:-4}"
PTC_WAIT="${OC_PTC_WAIT:-18}"
CAST_DELAY="${OC_CAST_DELAY:-8}"
WAIT_S="${OC_WAIT:-60}"
LOG_DIR="${OC_LAN_LOG_DIR:-/tmp/oc-lan}"
CAST_IP="$HOST_IP"; CAST_MAC="${OC_CAST_MAC:-AABBCCDDEEFF}"
CAST_DEV_ID="${OC_CAST_DEV_ID:-9F0928687F48}"; CAST_DEV_NAME="${OC_CAST_DEV_NAME:-DeepPurple}"

MODE=full; RESTART_CAST=0; STOP_CAST=0
case "${1:-}" in
  --check) MODE=check ;;
  --no-pc) MODE=no-pc ;;
  --restart-cast) RESTART_CAST=1 ;;
  --stop-cast) STOP_CAST=1 ;;
  '' ) ;;
  -h|--help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "option inconnue : $1 (--check | --no-pc | --restart-cast | --stop-cast)" >&2; exit 2 ;;
esac

A=("$ADB" -s "$SERIAL")
sh_phone() { timeout 30 "${A[@]}" shell "$@" 2>&1; }
say() { printf '[oc-up %s] %s\n' "$(date +%T)" "$*"; }
die() { say "ERREUR: $*" >&2; exit 1; }

# Empreintes attendues de l'émulateur 14.x qui marche (cf docs/HEYCAST-WFD-14.md).
MD5_AF_ETH0=99158fb877cbf9667879841f4cb78240           # AF patché eth0 signé v3 (LanDiscover eth0, 65680211 o)
MD5_SCREENCAST_PATCHED=31860f3c9e87dcbda9e2cde6af8d6e25 # SPS/PPS forcés sur les IDR
MD5_PCC_PATCHED=b08805ed4c59c390b222a756dcfcb016        # plugin pcc (dev.trigger.near, tour 18)
AF_DIR=/my_stock/priv-app/AccessoryFramework
AF_STOCK_APK=AccessoryFramework.apk
AF_ETH0_APK="$ROOT/tools/emulator/AccessoryFramework-eth0-signed.apk"
AF_ETH0_PHONE=/data/local/tmp/AF-eth0.apk
SCREENCAST=/system/system_ext/priv-app/Screencast/Screencast.apk
SCREENCAST_PATCHED=/data/local/tmp/castfix/Screencast_patched.apk
PCC_NEW=/data/local/tmp/pcc_plugin_patched4.apk
PCC_DIR=/data/user/0/com.oplus.linker/files/ShadowPluginManager/UnpackedPlugin/SynergyPluginManager/70045dbd497bdadaa7f97739d710a3c7/plugin-70045dbd497bdadaa7f97739d710a3c7.zip
PCC_PLUGIN=$PCC_DIR/opsynergy_plugin_pcconnection-oppo-pall-export-aall-plugin-release.apk
TRIG_APK="$ROOT/tools/emulator/ptctrigger.apk"

"${A[@]}" get-state >/dev/null 2>&1 || die "émulateur $SERIAL injoignable ($ADB)"
"${A[@]}" root >/dev/null 2>&1 || true

# --stop-cast : ferme le miroir embarqué (le conteneur « O+ Connect mirror » recouvre la
# fenêtre de l'app, la libère) sans toucher à la pile PC ni à la session PTC.
if [ "$STOP_CAST" = 1 ]; then
  N=$(pgrep -f 'src/cast-service/heycast/wfd_sink[.]py' | wc -l)
  pkill -f 'src/cast-service/heycast/wfd_sink[.]py' 2>/dev/null || true
  sleep 1
  say "miroir arrêté ($N récepteur(s) WFD tué(s)) — l'UI O+ Connect est de nouveau visible"
  exit 0
fi

# ---------------------------------------------------------------- diagnostic
af_ok() { sh_phone pm path com.heytap.accessory | grep -q '^package:'; }
af_md5() { sh_phone md5sum "$AF_DIR/$AF_STOCK_APK" | awk '{print $1}'; }
af_state() {
  af_ok || { echo ABSENT; return; }
  [ "$(af_md5)" = "$MD5_AF_ETH0" ] && echo patché-eth0 || echo STOCK
}
linker_ver() { sh_phone dumpsys package com.oplus.linker | sed -n 's/.*versionName=\([^ ]*\).*/\1/p' | head -1; }
cast_ver() { sh_phone dumpsys package com.oplus.cast | sed -n 's/.*versionName=\([^ ]*\).*/\1/p' | head -1; }
screencast_md5() { sh_phone md5sum "$SCREENCAST" | awk '{print $1}'; }
screencast_mounted() { sh_phone grep -cE "^[^ ]+ $SCREENCAST " /proc/mounts; }
pcc_md5() { sh_phone md5sum "$PCC_PLUGIN" | awk '{print $1}'; }
trig_installed() { sh_phone pm path dev.swarm.ptc.trig | grep -q '^package:'; }

AF_ST=$(af_state)
say "émulateur $SERIAL : AF=$AF_ST ($(af_md5)) linker=$(linker_ver) cast=$(cast_ver) screencast=$( [ "$(screencast_md5)" = "$MD5_SCREENCAST_PATCHED" ] && echo patché || echo STOCK) pcc=$( [ "$(pcc_md5)" = "$MD5_PCC_PATCHED" ] && echo patché || echo STOCK) helper=$(trig_installed && echo ok || echo ABSENT)"
if [ "$MODE" = check ]; then
  [ "$AF_ST" = patché-eth0 ] || say "AF attendu : patché-eth0 md5 $MD5_AF_ETH0 (relancer sans --check pour monter le bind) — AF stock = LAN PTC cassé"
  exit 0
fi

# ---------------------------------------------------------------- 1. AF patché eth0 signé
# La découverte LAN PTC exige l'AccessoryFramework PATCHÉ eth0 signé v3 (AndroidMultiLanServer /
# LanDiscover sur eth0) : sans lui le QUERY part sur wlan0 10.99.0.2 et le PC ne reçoit rien.
# On ne restaure JAMAIS l'AF stock : on compare le md5 du fichier visible à MD5_AF_ETH0 et on
# (re)monte le bind /data/local/tmp/AF-eth0.apk -> AF_DIR/AccessoryFramework.apk + reboot framework.
if [ "$AF_ST" != patché-eth0 ]; then
  [ -f "$AF_ETH0_APK" ] || die "AF patché eth0 absent ($AF_ETH0_APK)"
  LOCAL_AF_MD5=$(md5sum "$AF_ETH0_APK" | awk '{print $1}')
  [ "$LOCAL_AF_MD5" = "$MD5_AF_ETH0" ] || die "AF patché eth0 local corrompu : md5 $LOCAL_AF_MD5 != $MD5_AF_ETH0"
  say "AccessoryFramework : $AF_ST (md5 $(af_md5)) -> bind du patché eth0 signé (md5 $MD5_AF_ETH0)"
  if [ "$(sh_phone md5sum "$AF_ETH0_PHONE" | awk '{print $1}')" != "$MD5_AF_ETH0" ]; then
    say "push $AF_ETH0_APK -> $AF_ETH0_PHONE"
    "${A[@]}" push "$AF_ETH0_APK" "$AF_ETH0_PHONE" >/dev/null || die "push $AF_ETH0_PHONE échoué"
  fi
  sh_phone "umount -l '$AF_DIR/$AF_STOCK_APK' 2>/dev/null; [ -e '$AF_DIR/$AF_STOCK_APK' ] || : > '$AF_DIR/$AF_STOCK_APK'; mount --bind '$AF_ETH0_PHONE' '$AF_DIR/$AF_STOCK_APK'; chmod 644 '$AF_DIR/$AF_STOCK_APK'; chcon u:object_r:system_file:s0 '$AF_DIR/$AF_STOCK_APK'" >/dev/null
  [ "$(af_md5)" = "$MD5_AF_ETH0" ] || die "montage AF patché eth0 échoué (visible md5=$(af_md5))"
  say "purge package_cache AccessoryFramework-* + kill -9 system_server (rechargement du framework patché)"
  sh_phone "rm -f /data/system/package_cache/*/AccessoryFramework-* 2>/dev/null; kill -9 \$(pidof system_server); echo killed" >/dev/null
  for i in $(seq 1 75); do
    sleep 4
    af_ok && break
  done
  af_ok || die "com.heytap.accessory absent du PMS après redémarrage du framework (AF visible md5=$(af_md5))"
  AF_ST=$(af_state)
  [ "$AF_ST" = patché-eth0 ] || die "AF visible inattendu après redémarrage : $AF_ST ($(af_md5))"
  say "AccessoryFramework patché eth0 scanné : $(sh_phone pm path com.heytap.accessory)"
fi

# ---------------------------------------------------------------- 2. versions 14.x
LV=$(linker_ver); CV=$(cast_ver)
case "$LV" in 14.*) ;; *) die "com.oplus.linker=$LV (attendu 14.10.90) : un bind d'APK 17.x traîne ? (grep -E 'OPSynergy|HeyCast|MyDevices' /proc/mounts)" ;; esac
case "$CV" in 14.*) ;; *) die "com.oplus.cast=$CV (attendu 14.0.004)" ;; esac

# ---------------------------------------------------------------- 3. Screencast patché SPS/PPS
# Sans le patch, le flux H.264 n'a pas de SPS/PPS accrochés aux IDR (pas d'image décodée).
if [ "$(screencast_md5)" != "$MD5_SCREENCAST_PATCHED" ]; then
  [ "$(sh_phone md5sum "$SCREENCAST_PATCHED" | awk '{print $1}')" = "$MD5_SCREENCAST_PATCHED" ] \
    || die "Screencast patché absent ($SCREENCAST_PATCHED)"
  say "montage du Screencast patché sur $SCREENCAST"
  sh_phone "umount -l '$SCREENCAST' 2>/dev/null; mount --bind '$SCREENCAST_PATCHED' '$SCREENCAST'"
  [ "$(screencast_md5)" = "$MD5_SCREENCAST_PATCHED" ] || die "montage Screencast patché échoué"
  sh_phone "am force-stop com.oplus.cast" >/dev/null
fi

# ---------------------------------------------------------------- 4. plugin pcc patché
# Sans le plugin patché : pas de SynergyEngine -> le wss 8080 ne reçoit jamais start_mirror.
if [ "$(pcc_md5)" != "$MD5_PCC_PATCHED" ]; then
  [ "$(sh_phone md5sum "$PCC_NEW" | awk '{print $1}')" = "$MD5_PCC_PATCHED" ] \
    || die "plugin pcc patché absent ($PCC_NEW)"
  say "remplacement du plugin pcc par le patché (tour 18) + purge oat"
  sh_phone "set -e; cp '$PCC_NEW' '$PCC_PLUGIN.new'; chown u0_a283:u0_a283 '$PCC_PLUGIN.new'; chmod 400 '$PCC_PLUGIN.new'; mv '$PCC_PLUGIN.new' '$PCC_PLUGIN'; rm -rf '$PCC_DIR/oat'; am force-stop com.oplus.linker"
fi

# ---------------------------------------------------------------- 5. autorisations + helper
sh_phone "for p in com.oplus.cast com.oplus.linker com.android.shell; do appops set \$p PROJECT_MEDIA allow; done; settings put secure authentication_state 1" >/dev/null
if ! trig_installed; then
  [ -f "$TRIG_APK" ] || die "helper PTC absent ($TRIG_APK)"
  "${A[@]}" install -r "$TRIG_APK" >/dev/null || die "installation du helper PTC échouée"
fi

# ---------------------------------------------------------------- 6. pile PC
pc_alive() { [ -f "$LOG_DIR/dsp-service.pid" ] && kill -0 "$(cat "$LOG_DIR/dsp-service.pid")" 2>/dev/null; }
if [ "$MODE" != no-pc ] && ! pc_alive; then
  say "pile PC absente : ./scripts/run-lan.sh --daemon"
  ./scripts/run-lan.sh --daemon || die "run-lan.sh --daemon échoué"
  sleep 2
fi
[ "$MODE" = no-pc ] || pc_alive || die "dsp-service ne tourne pas"
say "pile PC : $(./scripts/run-lan.sh --status 2>&1 | grep -E 'dsp-service :|cast-service :|electron :' | tr '\n' ' ')"

# ---------------------------------------------------------------- 6b. miroir déjà actif
wfd_alive() { pgrep -f 'heycast/wfd_sink.py' >/dev/null 2>&1; }
window_px() { DISPLAY=:0 xwininfo -root -tree 2>/dev/null | grep -E '"OpenGL renderer"' | grep -v mutter | head -1 | sed -n 's/.*  \([0-9]\+\)x\([0-9]\+\)+.*/\1x\2/p'; }
mirror_active() {
  local w; w=$(window_px)
  [ -n "$w" ] && [ "$w" != "1x1" ] && wfd_alive
}
if mirror_active; then
  if [ "$RESTART_CAST" != 1 ]; then
    say "miroir déjà actif (wfd_sink + fenêtre $(window_px)) — rien à faire"
    exit 0
  fi
  say "--restart-cast : arrêt du récepteur WFD en cours"
  pkill -f 'heycast/wfd_sink.py' 2>/dev/null || true
  sleep 3
fi

# ---------------------------------------------------------------- 7. trigger PTC + cast
LOG_START=$(( $(wc -l < "$LOG_DIR/dsp-service.log" 2>/dev/null || echo 0) + 1 ))
new_log() { tail -n +"$LOG_START" "$LOG_DIR/dsp-service.log" 2>/dev/null; }
ptc_connected() { new_log | grep -aqE 'connect_callback onConnected|SESSION-CONNECTEE'; }
say "trigger PTC (découverte LAN eth0 + connexion globale, hold ${HOLD_MS}ms, max $PTC_TRIES essais)"
PTC_OK=0
for try in $(seq 1 "$PTC_TRIES"); do
  sh_phone "am force-stop dev.swarm.ptc.trig; am broadcast -n dev.swarm.ptc.trig/.TriggerReceiver -a dev.swarm.ptc.trig.TRIGGER --ei duration 15000 --ei holdMs $HOLD_MS --es connect global --es connectType WLAN" >/dev/null
  for i in $(seq 1 "$PTC_WAIT"); do
    sleep 1
    if ptc_connected; then PTC_OK=1; break; fi
  done
  if [ "$PTC_OK" = 1 ]; then
    say "PTC connecté à l'essai $try/$PTC_TRIES : $(new_log | grep -aE 'SESSION-CONNECTEE|connect_callback onConnected' | tail -1 | cut -c1-160)"
    break
  fi
  say "PTC essai $try/$PTC_TRIES : ni SESSION-CONNECTEE ni connect_callback onConnected (auth EPI refusée côté tél ?) — nouvel essai"
  sleep 2
done
[ "$PTC_OK" = 1 ] || die "PTC non connecté après ${PTC_TRIES} essais (voir $LOG_DIR/dsp-service.log)"
sleep "$CAST_DELAY"
say "trigger cast Synergy (wss://$CAST_IP:8080 -> RTSP tél:7236)"
sh_phone "am startservice -n com.oplus.linker/.synergy.castengine.engine.pc.PcCastEngineService -a dev.trigger.near --es OAFBackGroundScanRemoteIP '$CAST_IP' --es OAFBackGroundScanRemoteMAC '$CAST_MAC' --es OAFBackGroundScanDeviceID '$CAST_DEV_ID' --ei OAFBackGroundScanDeviceType 6 --es OAFBackGroundScanKSCDeviceName '$CAST_DEV_NAME'" >/dev/null

# ---------------------------------------------------------------- 8. preuve
DEADLINE=$(( $(date +%s) + WAIT_S ))
FRAME=0
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if new_log | grep -aqE '\[wfd\] PREMI[EÈ]RE TRAME DÉCODÉE .*\(H(264|265)\)'; then
    FRAME=1; break
  fi
  if mirror_active; then FRAME=1; break; fi
  sleep 2
done
new_log | grep -aE 'start_mirror reçu|\[wfd\] (connecté|SETUP ok|branche|PREMI[EÈ]RE TRAME|récepteur déjà)' | tail -8 | cut -c1-170
[ "$FRAME" = 1 ] || die "pas de trame vidéo décodée dans les ${WAIT_S}s (voir $LOG_DIR/dsp-service.log)"
say "miroir actif : fenêtre « OpenGL renderer » ($(window_px)) — session maintenue ${HOLD_MS} ms"
say "terminé — session maintenue ${HOLD_MS} ms ; stop pile PC : ./scripts/run-lan.sh --stop"
