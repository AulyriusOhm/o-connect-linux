#!/usr/bin/env bash
# Construit les paquets DEB et RPM autonomes d'O+ Connect Linux dans dist/.
#
#   bash packaging/build.sh [--release N] [--no-deb] [--no-rpm] [--notes "..."] [--base-url URL]
#
# Prérequis : node_modules/electron/dist/electron, harness/app construit
# (bash harness/reset.sh), scripts/oconnect-update exécutable, dpkg-deb et rpmbuild.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$PWD

VERSION=$(tr -d '[:space:]' < packaging/VERSION)
RELEASE=1
BUILD_DEB=1
BUILD_RPM=1
RPM_SIGN_KEY=""
NOTES=""
BASE_URL=""

usage() {
  cat <<'EOF'
Usage : bash packaging/build.sh [options]

  --release N        numéro de release du paquet (défaut 1)
  --no-deb           ne pas construire le paquet .deb
  --no-rpm           ne pas construire le paquet .rpm
  --rpm-sign-key FPR signer le RPM avec cette empreinte OpenPGP (40 ou 64 hex)
  --notes "..."      notes de version intégrées à dist/update.json
  --base-url URL     préfixe des URL de paquets dans dist/update.json
  --version          refusée : la version amont est fixée par packaging/VERSION
EOF
}

die() { echo "build.sh: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --release) [ $# -ge 2 ] || die "--release attend un entier"; RELEASE=$2; shift 2 ;;
    --no-deb)  BUILD_DEB=0; shift ;;
    --no-rpm)  BUILD_RPM=0; shift ;;
    --rpm-sign-key)
      [[ ${2:-} =~ ^([[:xdigit:]]{40}|[[:xdigit:]]{64})$ ]] || die 'empreinte OpenPGP invalide'
      RPM_SIGN_KEY=$2; shift 2 ;;
    --notes)   [ $# -ge 2 ] || die "--notes attend un texte"; NOTES=$2; shift 2 ;;
    --base-url) [ $# -ge 2 ] || die "--base-url attend une URL"; BASE_URL=$2; shift 2 ;;
    --version) die "--version refusée : la version amont est fixée par packaging/VERSION=$VERSION" ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "option inconnue : $1" ;;
  esac
done

case "$RELEASE" in
  ''|*[!0-9]*|0) die "--release doit être un entier positif (reçu: $RELEASE)" ;;
esac
[ "$BUILD_DEB" = 1 ] || [ "$BUILD_RPM" = 1 ] || die "--no-deb et --no-rpm exclusifs : rien à construire"

FULL_VERSION="$VERSION-$RELEASE"
MAINTAINER="O+ Connect Linux <oconnect@lanro.eu>"
SUMMARY="O+ Connect Linux — miroir d'écran et contrôle PC/téléphone (portage Linux non officiel de l'app 16.0.33)"

# --- prérequis ---------------------------------------------------------------
tools=(node python3)
if (( BUILD_DEB )); then tools+=(dpkg-deb); fi
if (( BUILD_RPM )); then tools+=(rpmbuild); fi
if [[ -n $RPM_SIGN_KEY ]]; then
  (( BUILD_RPM )) || die '--rpm-sign-key incompatible avec --no-rpm'
  tools+=(rpmsign)
fi
for tool in "${tools[@]}"; do
  command -v "$tool" >/dev/null || die "$tool introuvable"
done
[ -d official/asar ] || die 'manquant : official/asar (extraction officielle requise pour verify.js)'
[ -f node_modules/electron/dist/electron ] || die "manquant : node_modules/electron/dist/electron (npm install)"
[ -f harness/app/resources/app/harness-main.js ] || die "manquant : harness/app (lancer bash harness/reset.sh)"
[ -f harness/app/app_process/cast_service/phoneCast.exe ] || die "manquant : harness/app/app_process/cast_service/phoneCast.exe (lancer bash harness/reset.sh)"
[ -f scripts/oconnect-update ] && [ -x scripts/oconnect-update ] || die "scripts/oconnect-update absent ou non exécutable (fourni par la tâche de mise à jour)"
[ -s harness/shims/desktop/logo.png ] || die 'manquant ou vide : harness/shims/desktop/logo.png'

# --- harness : synchronise le loader puis vérifie les patches ----------------
cp -p harness/harness-main.js harness/app/resources/app/harness-main.js
mkdir -p build
if ! node harness/patches/verify.js > build/verify.log 2>&1; then
  tail -n 20 build/verify.log >&2
  die "harness/patches/verify.js en échec (harness/app désynchronisé ou patch manquant)"
fi
echo "[build] verify.js OK"

# --- staging build/root ------------------------------------------------------
rm -rf build/root build/deb build/rpm
mkdir -p build/root/opt/oconnect/bin build/root/opt/oconnect/share build/root/opt/oconnect/electron \
         build/root/opt/oconnect/harness/shims build/root/opt/oconnect/harness/app \
         build/root/opt/oconnect/src build/root/opt/oconnect/scripts build/root/opt/oconnect/tools \
         build/root/usr/bin build/root/usr/share/applications \
         build/root/usr/share/icons/hicolor/256x256/apps build/root/usr/share/doc/oconnect \
         build/root/usr/lib/systemd/user build/root/etc/oconnect
STAGE=build/root/opt/oconnect

install -m 755 packaging/bin/oconnect "$STAGE/bin/oconnect"
install -m 755 scripts/oconnect-update "$STAGE/bin/oconnect-update"
printf '%s\n' "$FULL_VERSION" > "$STAGE/share/VERSION"

cp -a node_modules/electron/dist/. "$STAGE/electron/"
chmod 0755 "$STAGE/electron/electron" "$STAGE/electron/chrome-sandbox" "$STAGE/electron/chrome_crashpad_handler"
[ -x "$STAGE/electron/electron" ] || die "binaire electron absent du staging"

install -m 644 harness/harness-main.js "$STAGE/harness/harness-main.js"
cp -a harness/shims/. "$STAGE/harness/shims/"
install -Dm644 node_modules/qrcode-generator/dist/qrcode.js "$STAGE/node_modules/qrcode-generator/index.js"
find "$STAGE/harness/shims" -type f -name 'selftest*.js' -delete
cp -a harness/app/. "$STAGE/harness/app/"
find "$STAGE/harness/app" -type d -name logs -prune -exec rm -rf {} +
find "$STAGE/harness/app" -type f -name '*.log' -delete
# L'app officielle liste ce dossier au démarrage (enregistrements) : sans lui, ENOENT dans les logs (m13).
mkdir -p "$STAGE/harness/app/cast-service/output"

for d in cast-service dsp-service rc-service; do
  tar -C src -cf - --exclude='__pycache__' --exclude='*.pyc' --exclude='selftest*.py' "$d" \
    | tar -C "$STAGE/src" -xf -
done

install -m 755 scripts/run-lan.sh "$STAGE/scripts/run-lan.sh"
install -m 755 scripts/auto-accept.py "$STAGE/scripts/auto-accept.py"
install -m 644 scripts/oc_gst_env.sh "$STAGE/scripts/oc_gst_env.sh"
install -m 755 tools/oc_gst_bootstrap.sh "$STAGE/tools/oc_gst_bootstrap.sh"

ln -sfn /opt/oconnect/bin/oconnect build/root/usr/bin/oconnect
ln -sfn /opt/oconnect/bin/oconnect-update build/root/usr/bin/oconnect-update
install -m 644 packaging/oconnect.desktop build/root/usr/share/applications/oconnect.desktop
install -m 644 packaging/systemd/oconnect-update.service build/root/usr/lib/systemd/user/oconnect-update.service
install -m 644 packaging/systemd/oconnect-update.timer build/root/usr/lib/systemd/user/oconnect-update.timer
install -m 644 packaging/update.conf build/root/etc/oconnect/update.conf
install -m 644 packaging/env build/root/etc/oconnect/env
install -m 644 packaging/copyright build/root/usr/share/doc/oconnect/copyright

install -m 644 harness/shims/desktop/logo.png build/root/usr/share/icons/hicolor/256x256/apps/oconnect.png

mkdir -p dist
rm -f dist/update.json dist/update.json.asc dist/SHA256SUMS dist/oconnect_*.deb dist/oconnect-*.rpm
echo "[build] staging prêt ($(du -sh build/root | cut -f1))"

DEB_FILE="oconnect_${FULL_VERSION}_amd64.deb"
RPM_FILE="oconnect-${FULL_VERSION}.x86_64.rpm"

# --- DEB ---------------------------------------------------------------------
if [ "$BUILD_DEB" = 1 ]; then
  cp -a build/root build/deb
  mkdir -p build/deb/DEBIAN

  DEPENDS="libgtk-3-0t64 | libgtk-3-0, libnss3, libnspr4, libasound2t64 | libasound2, libgbm1, libdrm2, libxss1, libxtst6, libxcomposite1, libxdamage1, libxfixes3, libxrandr2, libxkbcommon0, libatk1.0-0t64 | libatk1.0-0, libatk-bridge2.0-0t64 | libatk-bridge2.0-0, libatspi2.0-0t64 | libatspi2.0-0, libcups2t64 | libcups2, libpango-1.0-0, libpangocairo-1.0-0, libcairo2, libgdk-pixbuf-2.0-0, libexpat1, libuuid1, libglib2.0-0t64 | libglib2.0-0, libdbus-1-3, libfontconfig1, libfreetype6, libepoxy0, libwayland-client0, libx11-6, libxcb1, libxext6, libxi6, libxcursor1"
  DEPENDS="$DEPENDS, python3 (>= 3.10), python3-gi, python3-cryptography, gir1.2-gstreamer-1.0, gir1.2-gst-plugins-base-1.0, gir1.2-gst-plugins-bad-1.0, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, gstreamer1.0-plugins-bad, gstreamer1.0-nice, gstreamer1.0-gl, xclip, polkitd | policykit-1, libnotify-bin, systemd, zenity, gpgv"
  INSTALLED_SIZE=$(du -sk --exclude=DEBIAN build/deb | cut -f1)

  cat > build/deb/DEBIAN/control <<EOF
Package: oconnect
Version: $FULL_VERSION
Section: net
Priority: optional
Architecture: amd64
Maintainer: $MAINTAINER
Installed-Size: $INSTALLED_SIZE
Depends: $DEPENDS
Recommends: adb | android-tools-adb, ffmpeg
Description: $SUMMARY
 Portage Linux non officiel de l'application O+ Connect 16.0.33 : miroir d'écran
 et contrôle du PC depuis le téléphone. Interface officielle exécutée sous
 Electron embarqué (aucun Node.js requis), services Python cast/dsp/rc.
EOF
  printf '/etc/oconnect/update.conf\n/etc/oconnect/env\n' > build/deb/DEBIAN/conffiles

  cat > build/deb/DEBIAN/postinst <<'EOF'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications || true; fi
  if command -v gtk-update-icon-cache >/dev/null 2>&1; then gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true; fi
  systemctl --global enable oconnect-update.timer >/dev/null 2>&1 || true
fi
exit 0
EOF
  cat > build/deb/DEBIAN/prerm <<'EOF'
#!/bin/sh
set -e
if [ "$1" = remove ]; then
  systemctl --global disable oconnect-update.timer >/dev/null 2>&1 || true
fi
exit 0
EOF
  cat > build/deb/DEBIAN/postrm <<'EOF'
#!/bin/sh
set -e
case "$1" in
  remove|purge)
    systemctl --global disable oconnect-update.timer >/dev/null 2>&1 || true
    if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications || true; fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true; fi
    ;;
esac
exit 0
EOF
  chmod 0644 build/deb/DEBIAN/control build/deb/DEBIAN/conffiles
  chmod 0755 build/deb/DEBIAN/postinst build/deb/DEBIAN/prerm build/deb/DEBIAN/postrm

  (cd build/deb && find . -type f ! -path './DEBIAN/*' ! -path './etc/oconnect/update.conf' ! -path './etc/oconnect/env' -printf '%P\0' \
    | sort -z | xargs -0 md5sum > DEBIAN/md5sums)
  chmod 0644 build/deb/DEBIAN/md5sums

  dpkg-deb --build --root-owner-group build/deb "dist/$DEB_FILE" >/dev/null
  echo "[build] dist/$DEB_FILE ($(du -h "dist/$DEB_FILE" | cut -f1))"
fi

# --- RPM ---------------------------------------------------------------------
if [ "$BUILD_RPM" = 1 ]; then
  mkdir -p build/rpm/BUILD build/rpm/BUILDROOT build/rpm/RPMS build/rpm/SOURCES build/rpm/SPECS build/rpm/SRPMS
  CHANGELOG_DATE=$(LC_ALL=C date -u '+%a %b %d %Y')
  RPM_REQUIRES="python3
python3-gobject
python3-cryptography
gstreamer1
gstreamer1-plugins-base
gstreamer1-plugins-good
gstreamer1-plugins-bad-free
libnice-gstreamer1
xclip
polkit
systemd
libnotify
zenity
/usr/bin/gpgv
gtk3
nss
alsa-lib
mesa-libgbm
libdrm
libXScrnSaver
libXtst
libXcomposite
libXdamage
libXfixes
libXrandr
libxkbcommon
at-spi2-atk
at-spi2-core
cups-libs
pango
cairo
gdk-pixbuf2
expat
libuuid"
  RPM_REQUIRES_LINES=$(printf '%s\n' "$RPM_REQUIRES" | sed 's/^/Requires:       /')

  cat > build/rpm/oconnect.spec <<EOF
%global debug_package %{nil}
%define __os_install_post %{nil}
%define _build_id_links none
%global oc_root $ROOT/build/root

Name:           oconnect
Version:        $VERSION
Release:        $RELEASE
Summary:        $SUMMARY
License:        Proprietary
URL:            https://git.lanro.eu/Roman/o-connect
BuildArch:      x86_64
AutoReqProv:    no

$RPM_REQUIRES_LINES
Recommends:     android-tools
Recommends:     /usr/bin/ffmpeg

%description
Portage Linux non officiel de l'application O+ Connect 16.0.33 : miroir d'écran
et contrôle du PC depuis le téléphone. Interface officielle exécutée sous
Electron embarqué (aucun Node.js requis), services Python cast/dsp/rc.

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}
cp -a "%{oc_root}/." "%{buildroot}/"

%post
systemctl --global enable oconnect-update.timer >/dev/null 2>&1 || true
if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true; fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then gtk-update-icon-cache -q -t /usr/share/icons/hicolor >/dev/null 2>&1 || true; fi

%postun
if [ "\$1" -eq 0 ]; then
  systemctl --global disable oconnect-update.timer >/dev/null 2>&1 || true
  if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true; fi
  if command -v gtk-update-icon-cache >/dev/null 2>&1; then gtk-update-icon-cache -q -t /usr/share/icons/hicolor >/dev/null 2>&1 || true; fi
fi

%files
/opt/oconnect/bin/oconnect
/opt/oconnect/bin/oconnect-update
/opt/oconnect/share/VERSION
/opt/oconnect/electron
/opt/oconnect/node_modules/qrcode-generator
/opt/oconnect/harness
/opt/oconnect/src
/opt/oconnect/scripts
/opt/oconnect/tools/oc_gst_bootstrap.sh
/usr/bin/oconnect
/usr/bin/oconnect-update
/usr/share/applications/oconnect.desktop
/usr/share/icons/hicolor/256x256/apps/oconnect.png
/usr/share/doc/oconnect/copyright
/usr/lib/systemd/user/oconnect-update.service
/usr/lib/systemd/user/oconnect-update.timer
%config(noreplace) /etc/oconnect/update.conf
%config(noreplace) /etc/oconnect/env

%changelog
* $CHANGELOG_DATE $MAINTAINER - $FULL_VERSION
- Paquet initial : O+ Connect Linux $VERSION (portage Linux non officiel)
EOF

  # RPM 6 source un script généré sans citer le chemin : éviter les espaces dans _topdir.
  rpm_top=$(mktemp -d /var/tmp/oconnect-rpm.XXXXXXXX)
  trap 'rm -rf -- "$rpm_top"' EXIT
  rpmbuild -bb --target x86_64 --define "_topdir $rpm_top" build/rpm/oconnect.spec > build/rpm/rpmbuild.log 2>&1 \
    || { tail -n 30 build/rpm/rpmbuild.log >&2; die "rpmbuild en échec (voir build/rpm/rpmbuild.log)"; }
  built_rpm="$rpm_top/RPMS/x86_64/$RPM_FILE"
  if [[ -n $RPM_SIGN_KEY ]]; then
    rpmsign --define "_openpgp_sign_id $RPM_SIGN_KEY" --define "_gpg_name $RPM_SIGN_KEY" \
      --addsign "$built_rpm" || die 'signature RPM impossible'
  fi
  cp -f "$built_rpm" "dist/$RPM_FILE"
  echo "[build] dist/$RPM_FILE ($(du -h "dist/$RPM_FILE" | cut -f1))"
fi

# --- manifest update.json + SHA256SUMS --------------------------------------
python3 - "$ROOT/dist" "$FULL_VERSION" "$NOTES" "$BASE_URL" <<'PY'
import datetime, hashlib, json, os, sys

dist, full_version, notes, base_url = sys.argv[1:5]
candidates = {
    'deb': 'oconnect_%s_amd64.deb' % full_version,
    'rpm': 'oconnect-%s.x86_64.rpm' % full_version,
}

def info(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest(), os.path.getsize(path)

packages = {}
for kind, name in candidates.items():
    path = os.path.join(dist, name)
    if not os.path.isfile(path):
        continue
    digest, size = info(path)
    url = name if not base_url else base_url.rstrip('/') + '/' + name
    packages[kind] = {'url': url, 'sha256': digest, 'size': size}

if not packages:
    sys.exit('aucun paquet construit dans ' + dist)

if not notes:
    notes = 'O+ Connect Linux ' + full_version
manifest = {
    'schema': 1,
    'version': full_version,
    'published': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    'notes': notes,
    'packages': packages,
}
with open(os.path.join(dist, 'update.json'), 'w', encoding='utf-8') as fh:
    json.dump(manifest, fh, ensure_ascii=False, indent=2)
    fh.write('\n')

sums = []
for name in sorted(os.listdir(dist)):
    path = os.path.join(dist, name)
    if name == 'SHA256SUMS' or not os.path.isfile(path):
        continue
    digest, _ = info(path)
    sums.append('%s  %s\n' % (digest, name))
with open(os.path.join(dist, 'SHA256SUMS'), 'w', encoding='utf-8') as fh:
    fh.writelines(sums)

print('[build] dist/update.json (%s)' % ', '.join(sorted(packages)))
print('[build] dist/SHA256SUMS')
for kind in sorted(packages):
    p = packages[kind]
    print('  %s: %s (%d octets, sha256 %s)' % (kind, p['url'], p['size'], p['sha256'][:16] + '...'))
PY
