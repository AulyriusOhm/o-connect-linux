#!/usr/bin/env bash
# Auto-test du paquetage O+ Connect Linux.
#
#   bash packaging/selftest.sh [--no-deb|--no-rpm] [--no-boot]
#
# Valide dist/ (paquets + update.json + SHA256SUMS), l'extraction,
# le lanceur depuis le staging extrait et un boot isolé de l'app (aucun service,
# ports ni sockets réels : tout est redirigé vers un dossier temporaire).
set -uo pipefail

cd "$(dirname "$0")/.."
ROOT=$PWD
DIST="$ROOT/dist"
VERSION=$(tr -d '[:space:]' < packaging/VERSION)

DEB_CHECK=1 RPM_CHECK=1 BOOT=1
TMP=""
die() { echo "selftest: $*" >&2; exit 1; }
for arg in "$@"; do
  case "$arg" in
    --no-deb) DEB_CHECK=0 ;;
    --no-rpm) RPM_CHECK=0 ;;
    --no-boot) BOOT=0 ;;
    *) die "option inconnue : $arg" ;;
  esac
done
(( DEB_CHECK || RPM_CHECK )) || die 'aucun format sélectionné'
tools=(python3 sha256sum)
if (( DEB_CHECK )); then tools+=(dpkg-deb); fi
if (( RPM_CHECK )); then tools+=(rpm rpm2cpio cpio); fi
if (( BOOT )); then tools+=(timeout); fi
for tool in "${tools[@]}"; do
  command -v "$tool" >/dev/null || die "$tool introuvable"
done

CHECKS=0
FAILS=0
SMOKE_PID=""

ok() { CHECKS=$((CHECKS + 1)); printf '  ok   %s\n' "$*"; }
ko() { CHECKS=$((CHECKS + 1)); FAILS=$((FAILS + 1)); printf '  FAIL %s\n' "$*" >&2; }

cleanup() {
  if [ -n "$SMOKE_PID" ]; then
    kill -TERM "$SMOKE_PID" 2>/dev/null || true
    sleep 0.5
    kill -KILL "$SMOKE_PID" 2>/dev/null || true
  fi
  [ -n "${TMP:-}" ] && rm -rf "$TMP"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

MANIFEST="$DIST/update.json"
[ -f "$MANIFEST" ] || { echo "selftest: $MANIFEST absent (lancer bash packaging/build.sh)" >&2; exit 1; }
FULL_VERSION=$(python3 - "$MANIFEST" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding='utf-8'))['version'])
PY
) || { echo "selftest: manifest illisible" >&2; exit 1; }
DEB="$DIST/oconnect_${FULL_VERSION}_amd64.deb"
RPM="$DIST/oconnect-${FULL_VERSION}.x86_64.rpm"
if (( ! DEB_CHECK )); then DEB=""; fi
if (( ! RPM_CHECK )); then RPM=""; fi
for package in "$DEB" "$RPM"; do
  [[ -z $package || -f $package ]] || die "$package absent"
done

TMP=$(mktemp -d "${TMPDIR:-/tmp}/oconnect-selftest-XXXXXX") || exit 1

echo "== 1. dist/ : manifeste update.json + SHA256SUMS =="
py_checks() {
  local line
  while IFS= read -r line; do
    case "$line" in
      "OK "*) ok "${line#OK }" ;;
      "KO "*) ko "${line#KO }" ;;
      '') ;;
      *) printf '  %s\n' "$line" ;;
    esac
  done
}

python3 - "$DIST" "$MANIFEST" "$VERSION" "$DEB" "$RPM" > "$TMP/manifest-checks.txt" <<'PY'
import datetime, hashlib, json, os, sys

dist, manifest_path, upstream, deb, rpm = sys.argv[1:6]

def emitted(ok, msg):
    print(('OK ' if ok else 'KO ') + msg)

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()

try:
    m = json.load(open(manifest_path, encoding='utf-8'))
except Exception as exc:
    emitted(False, 'update.json illisible: %s' % exc)
    sys.exit(0)

emitted(m.get('schema') == 1, 'schema update.json == 1')
ver = m.get('version', '')
okver = isinstance(ver, str) and ver.startswith(upstream + '-') and ver[len(upstream) + 1:].isdigit()
emitted(okver, 'version manifeste %r cohérente avec packaging/VERSION=%s' % (ver, upstream))
pub = m.get('published', '')
okpub = False
try:
    datetime.datetime.strptime(pub, '%Y-%m-%dT%H:%M:%SZ')
    okpub = True
except Exception:
    pass
emitted(okpub, 'published ISO UTC: %r' % pub)
emitted(isinstance(m.get('notes'), str) and len(m.get('notes', '')) > 0, 'notes présentes')

pkgs = m.get('packages') or {}
expected = {k: p for k, p in [('deb', deb), ('rpm', rpm)] if p}
emitted(set(pkgs) == set(expected), 'formats attendus : ' + ', '.join(expected))
for kind, path in expected.items():
    entry = pkgs.get(kind) or {}
    url = entry.get('url', '')
    base = os.path.basename(url)
    emitted(base == os.path.basename(path), 'url %s -> %s' % (kind, url))
    emitted(entry.get('size') == os.path.getsize(path), 'size %s == %d' % (kind, os.path.getsize(path)))
    emitted(entry.get('sha256') == sha256(path), 'sha256 %s == %s' % (kind, sha256(path)))

sums_path = os.path.join(dist, 'SHA256SUMS')
if not os.path.isfile(sums_path):
    emitted(False, 'SHA256SUMS présent')
else:
    emitted(True, 'SHA256SUMS présent')
    sums = {}
    for line in open(sums_path, encoding='utf-8'):
        line = line.strip()
        if not line:
            continue
        digest, name = line.split(None, 1)
        sums[name.strip()] = digest
    for name in ['update.json', *map(os.path.basename, expected.values())]:
        path = os.path.join(dist, name)
        emitted(name in sums and sums[name] == sha256(path), 'SHA256SUMS %s' % name)
PY
[ $? -eq 0 ] || die 'échec du contrôle du manifeste'
py_checks < "$TMP/manifest-checks.txt"
if (cd "$DIST" && sha256sum -c SHA256SUMS >/dev/null 2>&1); then
  ok "sha256sum -c SHA256SUMS"
else
  ko "sha256sum -c SHA256SUMS"
fi

(( FAILS == 0 )) || die 'intégrité invalide, extraction refusée'
if (( DEB_CHECK )); then
echo "== 2. paquet DEB : métadonnées et contenu =="
dpkg-deb -I "$DEB" > "$TMP/deb-info.txt" 2>&1
grep -qx ' Package: oconnect' "$TMP/deb-info.txt" && ok "deb Package: oconnect" || ko "deb Package: oconnect"
grep -qx " Version: $FULL_VERSION" "$TMP/deb-info.txt" && ok "deb Version: $FULL_VERSION" || ko "deb Version: $FULL_VERSION"
grep -qx ' Architecture: amd64' "$TMP/deb-info.txt" && ok "deb Architecture: amd64" || ko "deb Architecture: amd64"
grep -q 'Maintainer: O+ Connect Linux <oconnect@lanro.eu>' "$TMP/deb-info.txt" \
  && ok "deb Maintainer" || ko "deb Maintainer"
grep -q 'O+ Connect Linux — miroir d.écran et contrôle PC/téléphone' "$TMP/deb-info.txt" \
  && ok "deb Description" || ko "deb Description"
DEPENDS_LINE=$(grep ' Depends:' "$TMP/deb-info.txt" || true)
for dep in 'python3 (>= 3.10)' 'python3-gi' 'python3-cryptography' 'gir1.2-gstreamer-1.0' \
           'gir1.2-gst-plugins-bad-1.0' 'gstreamer1.0-nice' 'gstreamer1.0-gl' 'xclip' \
           'libnotify-bin' 'systemd' 'zenity' 'gpgv' 'libgtk-3-0t64 | libgtk-3-0' 'libasound2t64 | libasound2' \
           'polkitd | policykit-1'; do
  case "$DEPENDS_LINE" in
    *"$dep"*) ok "deb Depends contient $dep" ;;
    *) ko "deb Depends contient $dep" ;;
  esac
done

dpkg-deb -c "$DEB" > "$TMP/deb-list.txt" 2>&1
deb_has() {
  awk -v want="$1" '{
    p = $6
    sub(/\/$/, "", p)
    if ($7 == "->") p = p " " $7 " " $8
    if (p == want) found = 1
  } END { exit(found ? 0 : 1) }' "$TMP/deb-list.txt"
}
while IFS= read -r path; do
  [ -n "$path" ] || continue
  if deb_has "./$path"; then ok "deb chemin $path"; else ko "deb chemin $path"; fi
done <<'EOF'
opt/oconnect/bin/oconnect
opt/oconnect/bin/oconnect-update
opt/oconnect/electron/electron
opt/oconnect/harness/harness-main.js
opt/oconnect/harness/shims/neon-bridge/index.js
opt/oconnect/harness/app/resources/app/harness-main.js
opt/oconnect/harness/app/resources/assets/icon/icon.ico
opt/oconnect/harness/app/app_process/cast_service/phoneCast.exe
opt/oconnect/share/VERSION
opt/oconnect/scripts/run-lan.sh
opt/oconnect/scripts/oc_gst_env.sh
opt/oconnect/tools/oc_gst_bootstrap.sh
opt/oconnect/scripts/auto-accept.py
opt/oconnect/src/cast-service/main.py
opt/oconnect/src/cast-service/heycast/wfd_sink.py
opt/oconnect/src/cast-service/emulator_trigger.py
opt/oconnect/src/cast-service/synergy_trigger.py
opt/oconnect/src/dsp-service/main.py
opt/oconnect/src/rc-service/main.py
usr/bin/oconnect -> /opt/oconnect/bin/oconnect
usr/bin/oconnect-update -> /opt/oconnect/bin/oconnect-update
usr/share/applications/oconnect.desktop
usr/share/icons/hicolor/256x256/apps/oconnect.png
usr/lib/systemd/user/oconnect-update.service
usr/lib/systemd/user/oconnect-update.timer
etc/oconnect/update.conf
etc/oconnect/env
opt/oconnect/harness/app/cast-service/output
EOF
if grep -qE 'selftest[^/]*\.(py|js)|__pycache__|\.pyc' "$TMP/deb-list.txt"; then
  ko "deb sans selftest*.py/selftest*.js/__pycache__/*.pyc"
else
  ok "deb sans selftest*.py/selftest*.js/__pycache__/*.pyc"
fi

fi
if (( RPM_CHECK )); then
echo "== 3. paquet RPM : métadonnées et contenu =="
meta=$(rpm -qp --qf '%{NAME} %{VERSION}-%{RELEASE} %{ARCH} %{LICENSE} %{URL}' "$RPM") || die 'rpm -qp'
[[ $meta == "oconnect $FULL_VERSION x86_64 Proprietary https://git.lanro.eu/Roman/o-connect" ]] \
  && ok 'rpm métadonnées' || ko "rpm métadonnées : $meta"
rpm -qlp "$RPM" > "$TMP/rpm-list.txt" || die 'rpm -qlp'
rpm -qp --requires "$RPM" > "$TMP/rpm-requires.txt" || die 'rpm --requires'
for dep in zenity /usr/bin/gpgv; do
  grep -qxF "$dep" "$TMP/rpm-requires.txt" && ok "rpm Requires $dep" || ko "rpm Requires $dep"
done
while IFS= read -r path; do
  [ -n "$path" ] || continue
  if grep -qxF -- "$path" "$TMP/rpm-list.txt"; then ok "rpm chemin $path"; else ko "rpm chemin $path"; fi
done <<'EOF'
/opt/oconnect/bin/oconnect
/opt/oconnect/bin/oconnect-update
/opt/oconnect/electron/electron
/opt/oconnect/harness/app/resources/app/harness-main.js
/opt/oconnect/share/VERSION
/opt/oconnect/scripts/run-lan.sh
/opt/oconnect/tools/oc_gst_bootstrap.sh
/opt/oconnect/src/cast-service/heycast/wfd_sink.py
/opt/oconnect/src/dsp-service/main.py
/usr/bin/oconnect
/usr/bin/oconnect-update
/usr/share/applications/oconnect.desktop
/usr/share/icons/hicolor/256x256/apps/oconnect.png
/usr/lib/systemd/user/oconnect-update.service
/usr/lib/systemd/user/oconnect-update.timer
/etc/oconnect/update.conf
/etc/oconnect/env
EOF
if grep -qE 'selftest[^/]*\.(py|js)|__pycache__|\.pyc' "$TMP/rpm-list.txt"; then
  ko "rpm sans selftest*.py/selftest*.js/__pycache__/*.pyc"
else
  ok "rpm sans selftest*.py/selftest*.js/__pycache__/*.pyc"
fi

fi
for package in "$DEB" "$RPM"; do
  [[ -n $package ]] || continue
  echo "== 4. extraction et lanceur : $package =="
  STAGE="$TMP/stage-${package##*.}"
  mkdir -p "$STAGE" || die 'mkdir staging'
  if [[ $package == "$RPM" ]]; then
    (cd "$STAGE" && rpm2cpio "$RPM" | cpio -idm --no-absolute-filenames --no-preserve-owner) || die 'extraction RPM'
  else
    dpkg-deb -x "$DEB" "$STAGE" || die 'extraction DEB'
  fi

[ "$(cat "$STAGE/opt/oconnect/share/VERSION" 2>/dev/null)" = "$FULL_VERSION" ] \
  && ok "share/VERSION == $FULL_VERSION" || ko "share/VERSION == $FULL_VERSION"
[ -x "$STAGE/opt/oconnect/bin/oconnect" ] && ok "bin/oconnect exécutable" || ko "bin/oconnect exécutable"
[ -x "$STAGE/opt/oconnect/bin/oconnect-update" ] && ok "bin/oconnect-update exécutable" || ko "bin/oconnect-update exécutable"
[ -x "$STAGE/opt/oconnect/electron/electron" ] && ok "electron/electron exécutable" || ko "electron/electron exécutable"

ISO_HOME="$STAGE/home-test"
mkdir -p "$ISO_HOME"
launcher() {
  env HOME="$ISO_HOME" XDG_CONFIG_HOME="$ISO_HOME/.config" XDG_STATE_HOME="$ISO_HOME/.local/state" \
      PATH="$PATH" "$STAGE/opt/oconnect/bin/oconnect" "$@"
}
out=$(launcher version 2>&1)
rc=$?
[ "$rc" = 0 ] && [ "$out" = "O+ Connect Linux $FULL_VERSION" ] \
  && ok "oconnect version == O+ Connect Linux $FULL_VERSION" \
  || ko "oconnect version (rc=$rc, sortie=$out)"
out=$(launcher --version 2>&1)
rc=$?
[ "$rc" = 0 ] && [ "$out" = "O+ Connect Linux $FULL_VERSION" ] \
  && ok "oconnect --version" || ko "oconnect --version (rc=$rc)"
launcher help > "$TMP/help.txt" 2>&1
rc=$?
[ "$rc" = 0 ] && grep -q '^Usage : oconnect' "$TMP/help.txt" \
  && ok "oconnect help code 0" || ko "oconnect help (rc=$rc)"
launcher --help >/dev/null 2>&1
rc=$?
[ "$rc" = 0 ] && ok "oconnect --help code 0" || ko "oconnect --help (rc=$rc)"
launcher commande-inexistante >/dev/null 2>&1
rc=$?
[ "$rc" = 2 ] && ok "oconnect commande inconnue -> code 2" || ko "oconnect commande inconnue -> code 2 (rc=$rc)"

AUTOSTART="$ISO_HOME/.config/autostart/oconnect.desktop"
out=$(launcher autostart status 2>&1)
rc=$?
[ "$rc" = 0 ] && printf '%s\n' "$out" | grep -qx 'Démarrage automatique : désactivé' \
  && printf '%s\n' "$out" | grep -qxF "Fichier : $AUTOSTART" \
  && ok "autostart status (désactivé + chemin)" \
  || ko "autostart status désactivé (rc=$rc, sortie=$out)"
out=$(launcher autostart 2>&1)
rc=$?
[ "$rc" = 0 ] && printf '%s\n' "$out" | grep -qx 'Démarrage automatique : désactivé' \
  && ok "autostart sans argument == status" \
  || ko "autostart sans argument (rc=$rc, sortie=$out)"
out=$(launcher autostart on 2>&1)
rc=$?
[ "$rc" = 0 ] && [ -f "$AUTOSTART" ] \
  && ok "autostart on crée $AUTOSTART" \
  || ko "autostart on (rc=$rc, sortie=$out)"
for line in 'Type=Application' 'Name=O+ Connect' 'Exec=oconnect start' \
            'Icon=oconnect' 'Terminal=false' 'X-GNOME-Autostart-enabled=true'; do
  if [ -f "$AUTOSTART" ] && grep -qxF -- "$line" "$AUTOSTART"; then
    ok "autostart contenu : $line"
  else
    ko "autostart contenu : $line"
  fi
done
[ -f "$AUTOSTART" ] && grep -q '^Comment=.' "$AUTOSTART" \
  && ok "autostart contenu : Comment" || ko "autostart contenu : Comment"
APP_DESKTOP="$STAGE/usr/share/applications/oconnect.desktop"
align_ok=0
if [ -f "$AUTOSTART" ] && [ -f "$APP_DESKTOP" ]; then
  align_ok=1
  for key in Type Name Comment Icon Terminal; do
    if [ "$(grep -m1 "^$key=" "$AUTOSTART" 2>/dev/null)" != \
         "$(grep -m1 "^$key=" "$APP_DESKTOP" 2>/dev/null)" ]; then
      align_ok=0
    fi
  done
  [ "$(grep -m1 '^Exec=' "$AUTOSTART" 2>/dev/null)" = 'Exec=oconnect start' ] \
    && [ "$(grep -m1 '^Exec=' "$APP_DESKTOP" 2>/dev/null)" = 'Exec=oconnect' ] \
    || align_ok=0
fi
[ "$align_ok" = 1 ] \
  && ok "autostart aligné sur l'entrée d'application (champs communs, Exec=oconnect start)" \
  || ko "autostart alignement entrée application"
[ "$(stat -c %a "$AUTOSTART" 2>/dev/null)" = 644 ] \
  && ok "autostart fichier mode 644" || ko "autostart fichier mode 644"
cp -f "$AUTOSTART" "$TMP/autostart-before" 2>/dev/null || true
out=$(launcher autostart on 2>&1)
rc=$?
[ "$rc" = 0 ] && cmp -s "$TMP/autostart-before" "$AUTOSTART" \
  && ok "autostart on idempotent" || ko "autostart on idempotent (rc=$rc, sortie=$out)"
out=$(launcher autostart status 2>&1)
rc=$?
[ "$rc" = 0 ] && printf '%s\n' "$out" | grep -qx 'Démarrage automatique : activé' \
  && printf '%s\n' "$out" | grep -qxF "Fichier : $AUTOSTART" \
  && ok "autostart status (activé + chemin)" \
  || ko "autostart status activé (rc=$rc, sortie=$out)"
out=$(launcher --autostart --status 2>&1)
rc=$?
[ "$rc" = 0 ] && printf '%s\n' "$out" | grep -qx 'Démarrage automatique : activé' \
  && ok "oconnect --autostart --status" \
  || ko "oconnect --autostart --status (rc=$rc, sortie=$out)"
out=$(launcher autostart off 2>&1)
rc=$?
[ "$rc" = 0 ] && [ ! -e "$AUTOSTART" ] \
  && ok "autostart off supprime le fichier" \
  || ko "autostart off (rc=$rc, sortie=$out)"
out=$(launcher autostart off 2>&1)
rc=$?
[ "$rc" = 0 ] && [ ! -e "$AUTOSTART" ] \
  && ok "autostart off idempotent" \
  || ko "autostart off idempotent (rc=$rc, sortie=$out)"
out=$(launcher autostart status 2>&1)
rc=$?
[ "$rc" = 0 ] && printf '%s\n' "$out" | grep -qx 'Démarrage automatique : désactivé' \
  && printf '%s\n' "$out" | grep -qxF "Fichier : $AUTOSTART" \
  && ok "autostart status après off (désactivé)" \
  || ko "autostart status après off (rc=$rc, sortie=$out)"
launcher autostart argument-inconnu >/dev/null 2>&1
rc=$?
[ "$rc" = 2 ] && ok "oconnect autostart inconnu -> code 2" \
  || ko "oconnect autostart inconnu -> code 2 (rc=$rc)"

if head -n 3 "$STAGE/opt/oconnect/bin/oconnect-update" | grep -q 'PLACEHOLDER'; then
  printf '  info bin/oconnect-update factice (tâche T5 non fusionnée) : --help non testé\n'
else
  "$STAGE/opt/oconnect/bin/oconnect-update" --help >/dev/null 2>&1
  rc=$?
  [ "$rc" = 0 ] && ok "bin/oconnect-update --help code 0" || ko "bin/oconnect-update --help code 0 (rc=$rc)"
  printf 'UPDATE_URL=\n' > "$TMP/empty-update.conf"
  out=$(env HOME="$ISO_HOME" XDG_CONFIG_HOME="$ISO_HOME/.config" XDG_STATE_HOME="$ISO_HOME/.local/state" \
        OC_UPDATE_CONFIG="$TMP/empty-update.conf" OC_UPDATE_STATE_DIR="$TMP/update-state" OC_UPDATE_URL='' \
        "$STAGE/opt/oconnect/bin/oconnect" --update check 2>&1)
  rc=$?
  [ "$rc" = 0 ] && printf '%s' "$out" | grep -q 'non configur' \
    && ok "oconnect --update check (non configuré, rc 0)" \
    || ko "oconnect --update check (rc=$rc, sortie=$out)"
fi

if [ -f "$STAGE/usr/share/applications/oconnect.desktop" ]; then
  if command -v desktop-file-validate >/dev/null 2>&1; then
    if desktop-file-validate "$STAGE/usr/share/applications/oconnect.desktop" >/dev/null 2>&1; then
      ok "desktop-file-validate"
    else
      ko "desktop-file-validate"
    fi
  fi
  grep -qx 'Name=O+ Connect' "$STAGE/usr/share/applications/oconnect.desktop" \
    && grep -qx 'Exec=oconnect' "$STAGE/usr/share/applications/oconnect.desktop" \
    && grep -qx 'Icon=oconnect' "$STAGE/usr/share/applications/oconnect.desktop" \
    && grep -qx 'Terminal=false' "$STAGE/usr/share/applications/oconnect.desktop" \
    && grep -qx 'Categories=Network;Utility;' "$STAGE/usr/share/applications/oconnect.desktop" \
    && grep -qx 'StartupNotify=true' "$STAGE/usr/share/applications/oconnect.desktop" \
    && ok "desktop entry (Name/Exec/Icon/Terminal/Categories/StartupNotify)" \
    || ko "desktop entry"
fi

if [ "$(head -c 8 "$STAGE/usr/share/icons/hicolor/256x256/apps/oconnect.png" 2>/dev/null | od -An -tx1 | tr -d ' \n')" = "89504e470d0a1a0a" ]; then
  ok "icône PNG valide (signature)"
else
  ko "icône PNG valide (signature)"
fi

grep -q '^ExecStart=/usr/bin/oconnect-update check --quiet$' "$STAGE/usr/lib/systemd/user/oconnect-update.service" \
  && grep -q '^Type=oneshot$' "$STAGE/usr/lib/systemd/user/oconnect-update.service" \
  && ok "unité service oconnect-update" || ko "unité service oconnect-update"
grep -q '^OnBootSec=2min$' "$STAGE/usr/lib/systemd/user/oconnect-update.timer" \
  && grep -q '^OnUnitActiveSec=24h$' "$STAGE/usr/lib/systemd/user/oconnect-update.timer" \
  && grep -q '^WantedBy=timers.target$' "$STAGE/usr/lib/systemd/user/oconnect-update.timer" \
  && ! grep -q '^Persistent=' "$STAGE/usr/lib/systemd/user/oconnect-update.timer" \
  && ok "unité timer oconnect-update" || ko "unité timer oconnect-update"

grep -q '^UPDATE_URL=https://git.lanro.eu/Roman/o-connect/releases/download/latest/update.json$' "$STAGE/etc/oconnect/update.conf" \
  && ok "update.conf UPDATE_URL" || ko "update.conf UPDATE_URL"
grep -q '^DSP_CAPEX_PROFILES=' "$STAGE/etc/oconnect/env" \
  && ok "env DSP_CAPEX_PROFILES par défaut" || ko "env DSP_CAPEX_PROFILES par défaut"

if (( ! BOOT )); then echo 'Boot Electron désactivé (--no-boot)'; continue; fi
echo "== 5. boot isolé de l'app extraite (Electron + harnais, sans services) =="
RUN="$TMP/run-${package##*.}"
mkdir -p "$RUN/userdata" "$RUN/home"
DISPLAY_VAL="${DISPLAY:-:0}"
electron_args=()
if [[ ${OC_ELECTRON_NO_SANDBOX:-0} == 1 ]]; then
  echo 'ATTENTION : sandbox Chromium désactivée explicitement' >&2
  electron_args+=(--no-sandbox)
fi
env HOME="$RUN/home" XDG_CONFIG_HOME="$RUN/home/.config" XDG_STATE_HOME="$RUN/home/.local/state" \
  DISPLAY="$DISPLAY_VAL" \
  HARNESS_NO_DSP=1 HARNESS_EXIT_MS=5000 \
  HARNESS_USER_DATA="$RUN/userdata" HARNESS_LOG="$RUN/harness-internal.log" \
  DSP_IPC_SOCKET="$RUN/dsp-ipc" DSP_EVENT_SOCKET="$RUN/dsp-event" \
  CAST_IPC_SOCKET="$RUN/cast-ipc" CAST_EVENT_SOCKET="$RUN/cast-event" \
  CAST_OWNER_LOCK="$RUN/cast.lock" CAST_IDENTITY_PUBLISH="$RUN/identity.json" \
  RC_IPC_SOCKET="$RUN/rc-ipc" RCUI_IPC_SOCKET="$RUN/rcui-ipc" \
  RC_EVENT_SOCKET="$RUN/rc-event" RCUI_EVENT_SOCKET="$RUN/rcui-event" \
  OC_QUIT_MARKER="$RUN/ui-quit" \
  timeout --kill-after=5 60 "$STAGE/opt/oconnect/electron/electron" "${electron_args[@]}" "$STAGE/opt/oconnect/harness/app/resources/app" \
  > "$RUN/electron.out" 2>&1 &
SMOKE_PID=$!
wait "$SMOKE_PID"
SMOKE_RC=$?
SMOKE_PID=""
[ "$SMOKE_RC" = 0 ] && ok "boot isolé sortie code 0" || ko "boot isolé sortie code 0 (rc=$SMOKE_RC)"
LOG="$RUN/harness-internal.log"
for motif in 'TRAY créé' 'WINDOW did-finish-load' 'WINDOW frame natif forcé'; do
  if grep -qF -- "$motif" "$LOG" 2>/dev/null; then
    ok "log isolé contient « $motif »"
  else
    ko "log isolé contient « $motif » (absent de $LOG)"
  fi
done

done
if [ "$FAILS" -eq 0 ]; then
  echo "SELF-CHECK PACKAGING OK ($CHECKS vérifications)"
  exit 0
fi
echo "SELF-CHECK PACKAGING ÉCHEC ($FAILS échec(s) / $CHECKS vérifications)" >&2
exit 1
